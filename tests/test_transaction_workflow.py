import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('transaction_workflow', ROOT / 'operations/releases/transaction_workflow.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def env():
    return {'TRANSACTION_ID': 'txn_' + 'a'*64, 'TRANSACTION_DIGEST': 'sha256:'+'a'*64,
            'TRANSACTION_ATTEMPT_ID': 'attempt_'+'b'*64, 'RELEASE_MODE': 'publish',
            'REVIEWED_TAKEOVER': 'false', 'REUSE_DIGEST': 'sha256:'+'c'*64,
            'REUSE_SOURCE_COMMIT': 'd'*40}


def test_resume_cannot_change_mode_digest_or_takeover():
    assert module.validate(env())
    for key, value in [('RELEASE_MODE','reset'), ('REVIEWED_TAKEOVER','true'),
                       ('REUSE_DIGEST','latest'), ('TRANSACTION_DIGEST','sha256:'+'b'*64)]:
        with pytest.raises(ValueError):
            module.validate({**env(),key:value})
    assert module.validate({}) is None


def test_missing_executor_result_is_unknown_not_safe_retry(tmp_path):
    module.evidence({**env(), 'RUNNER_TEMP':str(tmp_path), 'GITHUB_RUN_ID':'123',
                     'GITHUB_RUN_ATTEMPT':'1', 'GITHUB_REPOSITORY':'re8ch/service-backend',
                     'GITHUB_SHA':'d'*40})
    value=json.loads((tmp_path/'transaction-evidence.json').read_text())
    assert value['outcome']=='unknown-before-executor-result'
    assert value['attemptId']==env()['TRANSACTION_ATTEMPT_ID']


def test_certified_reuse_has_read_only_job_before_protected_execute():
    workflow=yaml.safe_load((ROOT/'.github/workflows/main-domain-release.yml').read_text())
    jobs=workflow['jobs']
    reuse=jobs['verify-reuse']
    assert 'environment' not in reuse
    assert reuse['permissions']=={'contents':'read','packages':'read'}
    commands='\n'.join(s.get('run','') for s in reuse['steps'])
    assert 'cosign verify' in commands and '--certificate-github-workflow-sha' in commands
    assert 'cosign sign' not in commands and 'kustomize' not in commands
    assert 'verify-reuse' in jobs['execute']['needs']
    assert jobs['execute']['environment']=='${{ needs.validate.outputs.environment }}'
    assert "inputs.reuse_digest == ''" in jobs['compile-sign']['if']


def test_oidc_checkpoint_is_bound_to_digest_attempt_and_fixed_audience(tmp_path):
    import io
    calls=[]
    class Response(io.BytesIO):
        def __enter__(self):return self
        def __exit__(self,*args):self.close()
    def open_url(request,timeout):
        calls.append(request)
        return Response(json.dumps({'value':'fixture-oidc'} if len(calls)==1 else {'state':'Executing'}).encode())
    fixture={**env(),'RUNNER_TEMP':str(tmp_path),'ACTIONS_ID_TOKEN_REQUEST_URL':'https://token.actions.githubusercontent.com/request?version=1',
             'ACTIONS_ID_TOKEN_REQUEST_TOKEN':'fixture-request-token'}
    module.callback(fixture,'execute-start',open_url=open_url)
    assert 'audience=https%3A%2F%2Foperate.tools.re8ch.com%2Fv1%2Fgitops%2Ftransactions' in calls[0].full_url
    assert calls[1].full_url==module.AUDIENCE+'/'+env()['TRANSACTION_ID']+'/checkpoints'
    payload=json.loads(calls[1].data)
    assert payload=={'action':'execute-start','transactionDigest':env()['TRANSACTION_DIGEST'],'attemptId':env()['TRANSACTION_ATTEMPT_ID']}
    assert calls[1].headers['Authorization']=='Bearer fixture-oidc'
    assert 'fixture-oidc' not in str(payload)


def test_checkpoint_missing_result_never_claims_pre_mutation_failure(tmp_path):
    import io
    payloads=[]
    def open_url(request,timeout):
        if request.data:payloads.append(json.loads(request.data))
        return io.BytesIO(json.dumps({'value':'fixture-oidc'} if not request.data else {}).encode())
    fixture={**env(),'RUNNER_TEMP':str(tmp_path),'ACTIONS_ID_TOKEN_REQUEST_URL':'https://token.actions.githubusercontent.com/request',
             'ACTIONS_ID_TOKEN_REQUEST_TOKEN':'fixture-request-token'}
    module.callback(fixture,'result',open_url=open_url)
    assert payloads[-1]['outcome']=='partial-or-unknown'


def test_initial_publish_missing_reviewed_closure_is_explicit_not_fabricated(tmp_path):
    path=tmp_path/'contracts'
    path.mkdir()
    (path/'release.yaml').write_text('metadata: {name: sandbox}\n')
    fixture={'CONTRACT':'contracts/release.yaml'}
    assert module.registration_inputs(fixture,tmp_path) is None
    with pytest.raises(ValueError,match='reviewed release dependency closure is missing'):
        module.registration_inputs({**fixture,'TRANSACTION_REQUIRED':'true'},tmp_path)


def test_registration_resolves_reviewed_graph_after_final_oci_digest(tmp_path,monkeypatch):
    import sys
    sys.path.insert(0,str(ROOT/'operations/releases'))
    from dependency_closure import canonical,digest,KINDS
    contract={'metadata':{'name':'sandbox'},'spec':{'target':{'cluster':'re8ch','namespace':'sandbox'},
              'authorityDomain':'operations-ui','provenance':{'signer':'reviewed-signer','issuer':'https://token.actions.githubusercontent.com'}}}
    contract_dir=tmp_path/'contracts'
    contract_dir.mkdir()
    (contract_dir/'release.yaml').write_text(yaml.safe_dump(contract))
    nodes={}
    for kind in sorted(KINDS-{'contract'}):
        node={'id':kind,'kind':kind,'repository':'re8ch/service-backend','workflow':'.github/workflows/main-domain-release.yml',
              'revision':'d'*40,'valueDigest':'sha256:'+'b'*64,'dependencies':[]}
        nodes[digest(canonical(node))]=node
    root={'id':'contract','kind':'contract','repository':'re8ch/service-backend','workflow':'.github/workflows/main-domain-release.yml',
          'revision':'d'*40,'valueDigest':digest(canonical(contract)),'dependencies':sorted(nodes)}
    selected=digest(canonical(root));nodes[selected]=root
    scope={'organization':'admin','cluster':'re8ch','namespace':'sandbox','clusterBindingDigest':'sha256:'+'e'*64}
    graph={'selectedContract':selected,'nodes':nodes,'scope':scope,
           'consumerExpectation':{'descriptorEpoch':'sha256:'+'1'*64,'schemaHash':'b'*64,'tool':'sandbox_read'}}
    config=tmp_path/'operations/releases/transaction-closures'
    config.mkdir(parents=True)
    (config/'sandbox.json').write_text(json.dumps(graph))
    metadata=tmp_path/'bundle-metadata.json'
    metadata.write_text(json.dumps({'payloadDigest':'sha256:'+'f'*64,'inventory':['core/ConfigMap/sandbox/demo']}))
    fixture={'CONTRACT':'contracts/release.yaml','BUNDLE_METADATA':str(metadata),'OCI_REFERENCE':'oci://registry.example/sandbox',
             'OCI_DIGEST':'sha256:'+'c'*64,'GITHUB_SHA':'d'*40}
    module.validate_closure(fixture,tmp_path)
    value=module.registration_inputs(fixture,tmp_path)
    assert value['artifact']['reference']=='oci://registry.example/sandbox@sha256:'+'c'*64
    assert value['consumerExpectation']==graph['consumerExpectation']
    assert value['namespace']=='sandbox' and value['clusterBindingDigest']==scope['clusterBindingDigest']
    changed=module.registration_inputs({**fixture,'OCI_DIGEST':'sha256:'+'a'*64},tmp_path)
    assert changed['dependencyLockDigest']!=value['dependencyLockDigest']
    nodes[selected]['valueDigest']='sha256:'+'0'*64
    (config/'sandbox.json').write_text(json.dumps(graph))
    with pytest.raises(ValueError):module.registration_inputs(fixture,tmp_path)


def test_checked_in_sandbox_bundle_normal_registration_carries_consumer_contract(tmp_path):
    import io
    import sys
    sys.path.insert(0,str(ROOT/'operations/releases'))
    sys.path.insert(0,str(ROOT/'operations/gitops-intent'))
    from unified_bundle import compile_bundle, digest
    from cloud_operations import Store
    from transaction_api import ProtectedResumeDispatcher,WorkflowIntake
    fixture=ROOT/'tests/fixtures/release-transaction'
    contract_path='contracts/releases/main-domain/main-operations-ui-transaction-sandbox.yaml'
    contract=yaml.safe_load((fixture/contract_path).read_text())
    archive,manifest=compile_bundle(contract,(fixture/'render/resources.yaml').read_bytes())
    metadata=tmp_path/'bundle-metadata.json'
    metadata.write_text(json.dumps({**manifest,'payloadDigest':digest(archive)}))
    database=tmp_path/'journal.sqlite'
    Store(database).connection.close()
    dispatcher=ProtectedResumeDispatcher(fixture,None,lambda _: {'bindingDigest':'e'*64})
    intake=WorkflowIntake(database,dispatcher)
    claims={'repository_id':'1367237854','repository_owner_id':'283958313','workflow_ref':'re8ch/service-backend/.github/workflows/main-domain-release.yml@refs/heads/main','run_id':'123','run_attempt':'1','actor':'fixture-operator','environment':'release-executor-operations-ui',
            'workflow_ref':'re8ch/service-backend/.github/workflows/main-domain-release.yml@refs/heads/main',
            'sub':'repo:re8ch/service-backend:environment:release-executor-operations-ui'}
    received=[]
    def open_url(request,timeout):
        if request.data:
            body=json.loads(request.data);received.append(body)
            status,result=intake.request('/v1/gitops/transactions',body,claims)
            assert status==200
            return io.BytesIO(json.dumps(result).encode())
        return io.BytesIO(b'{"value":"fixture-verified-oidc"}')
    output=tmp_path/'github-output'
    values={'CONTRACT':contract_path,'BUNDLE_METADATA':str(metadata),'OCI_REFERENCE':'oci://ghcr.io/re8ch/service-backend-release/'+contract['metadata']['name'],
            'OCI_DIGEST':'sha256:'+'c'*64,'GITHUB_SHA':'d'*40,'GITHUB_OUTPUT':str(output),
            'ACTIONS_ID_TOKEN_REQUEST_URL':'https://token.actions.githubusercontent.com/request','ACTIONS_ID_TOKEN_REQUEST_TOKEN':'fixture-request-token'}
    module.validate_closure(values,fixture)
    module.register(values,root=fixture,open_url=open_url)
    assert received[0]['inputs']['consumerExpectation']['tool']=='transaction_sandbox_read'
    assert 'transaction-id=txn_' in output.read_text()
    # No observer is installed in this local registration fixture: never claim runtime readiness.
    journal=Store(database)
    state=json.loads(journal.connection.execute('SELECT body FROM release_transactions').fetchone()[0])
    assert state['state']=='Signed' and state['inputs']['consumerExpectation']==received[0]['inputs']['consumerExpectation']
    journal.connection.close()


def test_missing_or_mismatched_consumer_contract_blocks_registration(tmp_path):
    import sys,shutil
    sys.path.insert(0,str(ROOT/'operations/releases'))
    root=tmp_path/'fixture'
    shutil.copytree(ROOT/'tests/fixtures/release-transaction',root)
    name='main-operations-ui-transaction-sandbox'
    config=root/'operations/releases/transaction-closures'/f'{name}.json'
    values={'CONTRACT':f'contracts/releases/main-domain/{name}.yaml'}
    body=json.loads(config.read_text());body['consumerExpectation']['schemaHash']='0'*64
    config.write_text(json.dumps(body))
    with pytest.raises(ValueError,match='consumer-schema digest'):
        module.validate_closure(values,root)
    body.pop('consumerExpectation');config.write_text(json.dumps(body))
    with pytest.raises(ValueError):module.validate_closure(values,root)


def test_verify_polls_same_attempt_only_after_pending_acknowledgement():
    import io
    calls=[];ticks=[0.0]
    class Response(io.BytesIO):
        def __init__(self,status,body):super().__init__(json.dumps(body).encode());self.status=status
    def open_url(request,timeout):
        assert timeout==15
        calls.append(request)
        if len(calls)==1:return Response(200,{'value':'fixture-oidc'})
        return Response(202 if len(calls)==2 else 200,{'state':'Applied' if len(calls)==2 else 'ConsumerVerified'})
    values={**env(),'ACTIONS_ID_TOKEN_REQUEST_URL':'https://token.actions.githubusercontent.com/request',
            'ACTIONS_ID_TOKEN_REQUEST_TOKEN':'fixture-request-token'}
    module.callback(values,'verify',open_url=open_url,clock=lambda:ticks[0],sleep=lambda seconds:ticks.__setitem__(0,ticks[0]+seconds))
    assert len(calls)==3 and calls[1].data==calls[2].data
    assert json.loads(calls[1].data)=={'action':'verify','transactionDigest':env()['TRANSACTION_DIGEST']}
    assert ticks[0]==3


def test_reuse_registration_preserves_source_within_original_execute_gate_and_outside_writer_lock():
    workflow=yaml.safe_load((ROOT/'.github/workflows/unified-release.yml').read_text())['jobs']
    assert set(workflow)=={'validate','compile-sign','verify-reuse','execute'}
    execute=workflow['execute'];assert execute['environment']=='release-api-conformance'
    steps=execute['steps']
    recover=next(s for s in steps if s.get('name','').startswith('Recover registration'))
    assert "inputs.reuse_digest != ''" in recover['if'] and "inputs.transaction_id == ''" in recover['if']
    assert recover['env']['ARTIFACT_SOURCE_COMMIT']=='${{ inputs.reuse_source_commit }}'
    assert recover['env']['REGISTER_EXPORT_ENV']=='true'
    assert recover['run']=='python operations/releases/transaction_workflow.py register'
    pull=next(s for s in steps if s.get('name','').startswith('Verify and pull'))
    start=next(s for s in steps if s.get('name','').startswith('Bind protected'))
    writer=next(s for s in steps if s.get('name','').startswith('Pull signed digest'))
    assert steps.index(pull)<steps.index(recover)<steps.index(start)<steps.index(writer)
    assert pull['if']=="inputs.transaction_id == ''"
    reserved_pull=next(s for s in steps if s.get('name','').startswith('Verify and pull the exact immutable bundle for'))
    assert reserved_pull['if']=="inputs.transaction_id != ''" and steps.index(start)<steps.index(reserved_pull)<steps.index(writer)
    assert 'artifact pull' in pull['run'] and '--certificate-github-workflow-sha' in pull['run']
    assert pull['run'].index('install -d')<pull['run'].index('gitops artifact pull')
    assert 'gitops artifact pull "${OCI_REFERENCE}@${OCI_DIGEST}"' not in writer['run']
    assert 'cosign verify' not in writer['run']
    assert "env.TRANSACTION_ID != ''" in start['if']
    assert 'artifact compile' not in recover['run'] and 'cosign sign' not in recover['run']
    upload=next(s for s in workflow['compile-sign']['steps'] if 'actions/upload-artifact@' in s.get('uses',''))
    assert "steps.publish.outcome == 'success'" in upload['if'] and 'always()' in upload['if']
    assert 'transaction-registration-evidence.json' in upload['with']['path']


def test_registration_failure_retains_digest_phase_and_only_allowlisted_error(tmp_path,monkeypatch):
    import io,sys,urllib.error
    sys.path.insert(0,str(ROOT/'operations/releases'))
    inputs={'artifact':{'reference':'oci://ghcr.io/re8ch/service-backend-release/example@sha256:'+'a'*64,
                        'payloadDigest':'sha256:'+'b'*64,'sourceCommit':'c'*40}}
    monkeypatch.setattr(module,'registration_inputs',lambda env,root:inputs)
    calls=[]
    def open_url(request,timeout):
        calls.append(request)
        if len(calls)==1:return io.BytesIO(b'{"value":"PRIVATE_FIXTURE_TOKEN"}')
        raise urllib.error.HTTPError(request.full_url,400,'PRIVATE_FIXTURE_TOKEN',{},io.BytesIO(
            b'{"error":"invalid_transaction_request","detail":"PRIVATE_FIXTURE_TOKEN"}'))
    values={'RUNNER_TEMP':str(tmp_path),'GITHUB_OUTPUT':str(tmp_path/'output'),
            'ACTIONS_ID_TOKEN_REQUEST_URL':'https://token.actions.githubusercontent.com/request',
            'ACTIONS_ID_TOKEN_REQUEST_TOKEN':'PRIVATE_REQUEST_TOKEN'}
    with pytest.raises(ValueError) as error:module.register(values,open_url=open_url)
    evidence=(tmp_path/'transaction-registration-evidence.json').read_text()
    body=json.loads(evidence)
    assert body['registrationOutcome']=='unknown' and body['phase']=='submit-registration'
    assert body['httpStatus']==400 and body['code']=='invalid_transaction_request'
    assert body['transactionId'].startswith('txn_') and body['artifact']==inputs['artifact']
    assert 'httpStatus=400' in str(error.value) and 'submit-registration' in str(error.value)
    assert 'PRIVATE' not in str(error.value)+evidence and not (tmp_path/'output').exists()
    assert len(calls)==2  # No automatic retry after a possibly durable registration.


def test_registration_acknowledgement_must_match_exact_immutable_input(tmp_path,monkeypatch):
    import io,sys
    sys.path.insert(0,str(ROOT/'operations/releases'))
    from unified_bundle import canonical,digest
    inputs={'artifact':{'sourceCommit':'c'*40}}
    monkeypatch.setattr(module,'registration_inputs',lambda env,root:inputs)
    values={'RUNNER_TEMP':str(tmp_path),'GITHUB_OUTPUT':str(tmp_path/'output'),
            'ACTIONS_ID_TOKEN_REQUEST_URL':'https://token.actions.githubusercontent.com/request',
            'ACTIONS_ID_TOKEN_REQUEST_TOKEN':'fixture-request-token'}
    calls=[]
    def open_url(request,timeout):
        calls.append(request)
        return io.BytesIO(b'{"value":"fixture-token"}' if len(calls)==1 else json.dumps({
            'transactionId':'txn_'+'a'*64,'transactionDigest':'sha256:'+'a'*64}).encode())
    with pytest.raises(ValueError):module.register(values,open_url=open_url)
    evidence=json.loads((tmp_path/'transaction-registration-evidence.json').read_text())
    assert evidence['phase']=='validate-acknowledgement' and evidence['registrationOutcome']=='unknown'
    assert evidence['transactionDigest']==digest(canonical({'tenant':'admin','inputs':inputs}))


def test_recovery_source_overrides_workflow_commit_only_for_verified_artifact_metadata(tmp_path):
    import sys
    sys.path.insert(0,str(ROOT/'operations/releases'))
    fixture=ROOT/'tests/fixtures/release-transaction';name='main-operations-ui-transaction-sandbox'
    metadata=tmp_path/'metadata.json';metadata.write_text(json.dumps({'payloadDigest':'sha256:'+'a'*64,'inventory':[]}))
    values={'CONTRACT':'contracts/releases/main-domain/'+name+'.yaml','BUNDLE_METADATA':str(metadata),
            'OCI_REFERENCE':'oci://ghcr.io/re8ch/service-backend-release/'+name,'OCI_DIGEST':'sha256:'+'b'*64,
            'GITHUB_SHA':'c'*40,'ARTIFACT_SOURCE_COMMIT':'d'*40}
    assert module.registration_inputs(values,fixture)['artifact']['sourceCommit']=='d'*40
    with pytest.raises(ValueError):module.registration_inputs({**values,'ARTIFACT_SOURCE_COMMIT':'main'},fixture)


def test_oidc_failure_is_not_submitted_and_never_exposes_response_body(tmp_path,monkeypatch):
    import io,sys,urllib.error
    sys.path.insert(0,str(ROOT/'operations/releases'))
    monkeypatch.setattr(module,'registration_inputs',lambda env,root:{'artifact':{'sourceCommit':'a'*40}})
    def open_url(request,timeout):raise urllib.error.HTTPError(request.full_url,401,'PRIVATE',{},io.BytesIO(b'{"error":"PRIVATE"}'))
    with pytest.raises(ValueError) as error:module.register({'RUNNER_TEMP':str(tmp_path),
        'ACTIONS_ID_TOKEN_REQUEST_URL':'https://token.actions.githubusercontent.com/request','ACTIONS_ID_TOKEN_REQUEST_TOKEN':'PRIVATE'},open_url=open_url)
    evidence=(tmp_path/'transaction-registration-evidence.json').read_text();record=json.loads(evidence)
    assert record['registrationOutcome']=='not-submitted' and record['phase']=='request-oidc' and record['httpStatus']==401
    assert 'code' not in record and 'PRIVATE' not in evidence+str(error.value)


def test_recovered_registration_exports_only_exact_transaction_identity(tmp_path,monkeypatch):
    import io,sys
    sys.path.insert(0,str(ROOT/'operations/releases'))
    from unified_bundle import canonical,digest
    inputs={'artifact':{'sourceCommit':'a'*40}}
    monkeypatch.setattr(module,'registration_inputs',lambda env,root:inputs)
    expected=digest(canonical({'tenant':'admin','inputs':inputs}));tid='txn_'+expected[7:]
    def open_url(request,timeout):
        return io.BytesIO(json.dumps({'transactionId':tid,'transactionDigest':expected,'state':'Signed'} if request.data else {'value':'fixture-token'}).encode())
    values={'RUNNER_TEMP':str(tmp_path),'GITHUB_OUTPUT':str(tmp_path/'output'),'GITHUB_ENV':str(tmp_path/'env'),
            'REGISTER_EXPORT_ENV':'true','ACTIONS_ID_TOKEN_REQUEST_URL':'https://token.actions.githubusercontent.com/request',
            'ACTIONS_ID_TOKEN_REQUEST_TOKEN':'fixture-request-token'}
    module.register(values,open_url=open_url)
    assert (tmp_path/'env').read_text()=='TRANSACTION_ID='+tid+'\nTRANSACTION_DIGEST='+expected+'\n'
    evidence=json.loads((tmp_path/'transaction-registration-evidence.json').read_text())
    assert evidence['registrationOutcome']=='acknowledged' and evidence['state']=='Signed'
