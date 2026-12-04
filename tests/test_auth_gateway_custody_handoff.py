"""Exact non-force image-intent retirement, including real local SSA semantics."""
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import auth_gateway_custody_handoff as h


def fixture_object():
    p=h.policy()
    return {'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'re8ch-auth-gateway','namespace':'auth'},
            'spec':{'replicas':0,'selector':{'matchLabels':{'app':'custody-handoff-test'}},
                    'template':{'metadata':{'labels':{'app':'custody-handoff-test'}},'spec':{'containers':[
                        {'name':'gateway','image':p['oldImage'],'env':copy.deepcopy(p['custodyEnv']+p['preservedEnv']),
                         'readinessProbe':{'httpGet':{'path':'/healthz','port':8080}}}]}}}}


def synthetic():
    v=fixture_object();v['metadata'].update(uid='local-fixture-uid',resourceVersion='1')
    v['metadata']['managedFields']=[{'manager':h.OLD,'operation':'Apply','apiVersion':'apps/v1',
        'fieldsType':'FieldsV1','fieldsV1':copy.deepcopy(h.policy()['oldFieldsV1'])}]
    return v


def desired(v):
    d=copy.deepcopy(v);d['metadata']={k:d['metadata'][k] for k in ('name','namespace')}
    h.container(d)['image']='ghcr.io/re8ch/service-backend-auth-gateway@sha256:'+'a'*64
    return d


def test_fixed_prepared_policy_requires_original_receipt_verification():
    p=h.policy()
    assert type(p['retirement']['originRecordAndRetirementReviewed']) is bool
    assert p['retirement']['originRef'].endswith('3762#issuecomment-7302566853')
    assert p['retirement']['approvalRef'].endswith('/4317')
    assert not any(k in json.dumps(p) for k in ('resourceVersion','f419d7c0-'))


def test_share_preserves_existing_manager_intent_and_release_preserves_custody():
    v=synthetic();p=h.policy()
    existing={'f:spec':{'f:replicas':{},'f:template':{'f:spec':{'f:containers':{'k:{"name":"gateway"}':{
        'f:name':{},'f:readinessProbe':{}}}}}}}
    v['metadata']['managedFields'].append({'manager':h.NEW,'operation':'Apply','apiVersion':'apps/v1','fieldsType':'FieldsV1','fieldsV1':existing})
    share,manager=h.intent(v,'share',p)
    assert manager==h.NEW and share['spec']['replicas']==0
    assert h.container(share)['readinessProbe']==h.container(v)['readinessProbe']
    release,manager=h.intent(v,'release',p)
    assert manager==h.OLD and 'image' not in h.container(release)
    assert h.container(release)['env']==p['custodyEnv'] or sorted(h.container(release)['env'],key=lambda x:x['name'])==sorted(p['custodyEnv'],key=lambda x:x['name'])
    assert not {'status','managedFields'}.intersection(release['metadata'])


@pytest.mark.parametrize('change',['old-update','extra-old-field','third-image-owner','env-value','custody-reference','wrong-image','new-update'])
def test_unknown_ownership_or_value_drift_is_rejected(change):
    v=synthetic();p=h.policy()
    if change=='old-update':v['metadata']['managedFields'][0]['operation']='Update'
    elif change=='extra-old-field':v['metadata']['managedFields'][0]['fieldsV1']['f:spec']['f:replicas']={}
    elif change=='third-image-owner':v['metadata']['managedFields'].append({'manager':'other','fieldsV1':p['oldFieldsV1']})
    elif change=='env-value':h.container(v)['env'][-1]['value']='different'
    elif change=='custody-reference':h.container(v)['env'][0]={'name':'AGENT_SESSION_CUSTODY_SERVICE_TOKEN','valueFrom':{'secretKeyRef':{'name':'other','key':'token'}}}
    elif change=='wrong-image':h.container(v)['image']='wrong'
    else:v['metadata']['managedFields'].append({'manager':h.NEW,'operation':'Update','apiVersion':'apps/v1','fieldsType':'FieldsV1','fieldsV1':{}})
    with pytest.raises(ValueError):h.classify(v,p)


def test_signed_desired_must_preserve_actual_env():
    v=synthetic();d=desired(v);p=h.policy()
    assert h.validate_desired(d,p).endswith('a'*64)
    h.container(d)['env'][-1]['value']='old callback list'
    with pytest.raises(ValueError,match='rolls back'):h.validate_desired(d,p)


def test_unknown_receipt_blocks_before_any_executor_write(tmp_path,monkeypatch):
    p=h.policy();p['retirement']['originRecordAndRetirementReviewed']=False
    monkeypatch.setattr(h,'policy',lambda:p)
    class NoWrites:
        def __getattr__(self,name):raise AssertionError('must reject before any API request')
    with pytest.raises(ValueError,match='retirement review'):
        h.execute(NoWrites(),{},desired(synthetic()),tmp_path)


def test_workflow_is_default_off_gateway_only_and_stops_on_failed_handoff():
    import yaml
    w=yaml.safe_load((ROOT/'.github/workflows/auth-gateway-runtime-release.yml').read_text())
    inputs=w.get('on',w.get(True))['workflow_dispatch']['inputs']
    assert inputs['retire_custody_image_intent']['default'] is False
    text=(ROOT/'.github/workflows/auth-gateway-runtime-release.yml').read_text()
    assert '"$RETIRE_CUSTODY_IMAGE_INTENT" == true && "$TARGET" != gateway' in text
    assert text.index('auth_gateway_custody_handoff.py --objects')<text.index('force_args=()')
    assert '--force-conflicts' not in (ROOT/'operations/releases/auth_gateway_custody_handoff.py').read_text()


class Local(h.Executor):
    def __init__(self,config):
        super().__init__();self.config=config;self.writes=[];self.after_write=None;self.before_write=None
    def command(self,argv,stdin=None,timeout=60):
        assert argv[0]=='kubectl'
        cfg=json.loads(subprocess.run(['kubectl','--kubeconfig',self.config,'config','view','--minify','-o','json'],capture_output=True,text=True,check=True).stdout)
        assert cfg['current-context']=='kind-codex-4140-handoff'
        assert cfg['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
        mutation=argv[1]=='apply' and '--dry-run=server' not in argv and stdin
        value=json.loads(stdin) if mutation else None
        if mutation and value.get('kind')=='Deployment' and self.before_write:
            fn=self.before_write;self.before_write=None;fn()
        r=subprocess.run(['kubectl','--kubeconfig',self.config,*argv[1:]],input=stdin,capture_output=True,text=True,timeout=timeout)
        if r.returncode:raise subprocess.CalledProcessError(r.returncode,argv,r.stdout,r.stderr)
        if mutation and value.get('kind')=='Deployment':
            self.writes.append((argv,copy.deepcopy(value)))
            if self.after_write:self.after_write(len(self.writes))
        return r


@pytest.fixture
def real(monkeypatch):
    config=os.environ.get('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not config:pytest.skip('requires explicitly selected isolated loopback Kubernetes API')
    e=Local(config)
    e.command(['kubectl','apply','-f','-'],json.dumps({'apiVersion':'v1','kind':'Namespace','metadata':{'name':'auth'}}))
    for kind,name in [('deployment','re8ch-auth-gateway'),('configmap',h.JOURNAL)]:
        e.command(['kubectl','delete',kind,name,'-n','auth','--ignore-not-found','--wait=true','--timeout=30s'])
    v=fixture_object()
    # A different Update owner keeps precisely the two runtime callback/proxy values.
    e.apply([v], 'test-base',dry_run=False)
    old={'apiVersion':'apps/v1','kind':'Deployment','metadata':v['metadata'], 'spec':{'template':{'spec':{'containers':[
        {'name':'gateway','image':h.policy()['oldImage'],'env':h.policy()['custodyEnv']}]}}}}
    e.apply([old],h.OLD,dry_run=False)
    # Existing NEW ownership must survive the share; an image-only share would delete replicas/probe fields.
    new=copy.deepcopy(v);del h.container(new)['image'];h.container(new)['env']=h.policy()['preservedEnv']
    e.apply([new],h.NEW,dry_run=False)
    # test-base must not retain image ownership; exact normal API relinquish in the local fixture only.
    base=copy.deepcopy(v);del h.container(base)['image'];h.container(base)['env']=[]
    e.apply([base],'test-base',dry_run=False)
    patch={'spec':{'template':{'spec':{'containers':[{'name':'gateway','env':h.policy()['preservedEnv']}]}}}}
    e.command(['kubectl','patch','deployment','re8ch-auth-gateway','-n','auth','--type=strategic','--field-manager=kubectl-patch','-p',json.dumps(patch)])
    cm={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':h.JOURNAL,'namespace':'auth'},'data':{'accepted-state.json':'{"test":"preserve"}'}}
    e.apply([cm],h.NEW,dry_run=False)
    p=h.policy();p['retirement']['originRecordAndRetirementReviewed']=True
    p['retirement']['originBodySha256']=h.digest(b'Local synthetic receipt').removeprefix('sha256:')
    monkeypatch.setattr(h,'policy',lambda:copy.deepcopy(p));e.writes.clear()
    yield e
    e.after_write=None;e.before_write=None
    e.command(['kubectl','delete','deployment','re8ch-auth-gateway','-n','auth','--ignore-not-found','--wait=true','--timeout=30s'])
    e.command(['kubectl','delete','configmap',h.JOURNAL,'-n','auth','--ignore-not-found'])


def origin():
    return {'id':7302566853,'html_url':h.policy()['retirement']['originRef'],'body':'Local synthetic receipt'}


def plan(e):
    v=h.read(e);d=desired(fixture_object())
    return h.prepare(e,d,'b'*40,'sha256:'+'c'*64),d


def test_real_api_share_release_preserves_values_and_normal_image_change(real,tmp_path):
    e=real;before=h.read(e);p,d=plan(e)
    assert h.classify(before,h.policy())=='original'
    result=h.execute(e,p,d,tmp_path,origin())
    assert result['outcome']=='released' and len(e.writes)==2
    after=h.read(e)
    assert h.stable(before)==h.stable(after)
    assert h.unchanged_owners(before)==h.unchanged_owners(after)
    assert h.classify(after,h.policy())=='released'
    assert '--force-conflicts' not in ' '.join(a for argv,_ in e.writes for a in argv)
    cm=json.loads(e.command(['kubectl','get','configmap',h.JOURNAL,'-n','auth','-o','json']).stdout)
    assert json.loads(cm['data']['accepted-state.json'])=={'test':'preserve'}
    # Standard reviewed NEW apply changes only image, after old intent release.
    e.apply([d],h.NEW,dry_run=True);e.apply([d],h.NEW,dry_run=False)
    assert h.container(h.read(e))['image']==h.container(d)['image']
    old_intent=copy.deepcopy(e.writes[1][1]);h.container(old_intent)['image']=h.policy()['oldImage']
    old_intent['metadata'].pop('resourceVersion');old_intent['metadata'].pop('uid')
    # This is governance retirement, not a claim that future old writers cannot exist.
    # A later non-force legacy image write must conflict with the active NEW owner.
    with pytest.raises(subprocess.CalledProcessError):e.apply([old_intent],h.OLD,dry_run=False)


def test_real_api_unknown_after_share_recovers_by_readback_without_reapplying(real,tmp_path):
    e=real;p,d=plan(e)
    def interrupt(count):
        if count==1:raise TimeoutError('synthetic response lost after commit')
    e.after_write=interrupt
    with pytest.raises(TimeoutError):h.execute(e,p,d,tmp_path,origin())
    assert len(e.writes)==1 and h.classify(h.read(e),h.policy())=='shared'
    e.after_write=None
    assert h.execute(e,p,d,tmp_path,origin())['outcome']=='released'
    assert len(e.writes)==2


def test_real_api_unknown_without_effect_is_not_replayed(real,tmp_path):
    e=real;p,d=plan(e)
    e.before_write=lambda:(_ for _ in ()).throw(TimeoutError('synthetic request outcome unknown'))
    with pytest.raises(TimeoutError):h.execute(e,p,d,tmp_path,origin())
    assert not e.writes
    with pytest.raises(ValueError,match='no replay'):h.execute(e,p,d,tmp_path,origin())
    assert not e.writes


@pytest.mark.parametrize('change',['uid','spec','update-owner'])
def test_real_api_target_or_owner_drift_stops_before_effect(real,tmp_path,change):
    e=real;p,d=plan(e)
    if change=='uid':p['uid']='replaced'
    elif change=='spec':
        e.command(['kubectl','patch','deployment','re8ch-auth-gateway','-n','auth','--type=merge','-p','{"spec":{"minReadySeconds":1}}'])
    else:
        e.command(['kubectl','patch','deployment','re8ch-auth-gateway','-n','auth','--type=merge','--field-manager=kubectl-patch','-p','{"metadata":{"annotations":{"unreviewed":"true"}}}'])
    with pytest.raises(ValueError):h.execute(e,p,d,tmp_path,origin())
    assert not e.writes


def test_real_api_origin_record_mismatch_stops_before_writes(real,tmp_path):
    e=real;p,d=plan(e)
    receipt=origin();receipt['body']='changed original evidence'
    with pytest.raises(ValueError,match='reviewed evidence'):h.execute(e,p,d,tmp_path,receipt)
    assert not e.writes


def test_real_api_cas_race_does_not_overwrite_or_automatically_retry(real,tmp_path):
    e=real;p,d=plan(e)
    def race():
        e.command(['kubectl','patch','deployment','re8ch-auth-gateway','-n','auth','--type=merge',
                   '-p','{"spec":{"minReadySeconds":2}}'])
    e.before_write=race
    with pytest.raises(subprocess.CalledProcessError):h.execute(e,p,d,tmp_path,origin())
    assert not e.writes
    assert h.read(e)['spec']['minReadySeconds']==2
    with pytest.raises(ValueError):h.execute(e,p,d,tmp_path,origin())
    assert not e.writes


@pytest.mark.parametrize('state',[None,{'phase':'shared','pending':None,'outcome':'confirmed'},
    {'phase':'original','pending':{'stage':'share'},'outcome':'result_unknown'},
    {'phase':'released','pending':None,'outcome':'confirmed','identity':{'journalUID':'same'}}])
def test_normal_default_release_cannot_skip_unresolved_handoff(state):
    class Reader:
        def command(self,argv):
            assert argv[1]=='get'
            return subprocess.CompletedProcess(argv,0,json.dumps({'metadata':{'uid':'same'},
                'data':{} if state is None else {h.KEY:json.dumps(state)}}),'')
    allowed=state is None
    if allowed:assert h.guard_normal_release(Reader())['outcome']=='normal-release-allowed'
    else:
        with pytest.raises(ValueError,match='blocks normal'):h.guard_normal_release(Reader())


def test_share_new_manager_sidecar_only_preserves_live_container_order():
    v=synthetic();v['spec']['template']['spec']['containers'].append({'name':'sidecar','image':'test.invalid/sidecar'})
    v['metadata']['managedFields'].append({'manager':h.NEW,'operation':'Apply','apiVersion':'apps/v1','fieldsType':'FieldsV1',
        'fieldsV1':{'f:spec':{'f:template':{'f:spec':{'f:containers':{'k:{"name":"sidecar"}':{'f:name':{},'f:image':{}}}}}}}})
    payload,_=h.intent(v,'share',h.policy())
    assert [c['name'] for c in payload['spec']['template']['spec']['containers']]==['gateway','sidecar']


def test_prepare_rejects_signed_env_reordering_before_any_write():
    v=synthetic();d=desired(v);h.container(d)['env'].reverse()
    class Reader:
        def command(self,*args,**kwargs):return subprocess.CompletedProcess([],0,json.dumps(v),'')
    with pytest.raises(ValueError,match='beyond the image'):h.prepare(Reader(),d,'b'*40,'sha256:'+'c'*64)


@pytest.mark.parametrize('mutation',['env-order','default-field'])
def test_real_server_dryrun_prediction_is_checked_before_effect(real,tmp_path,mutation,monkeypatch):
    e=real;p,d=plan(e);saved=e.command
    def command(argv,*args,**kwargs):
        result=saved(argv,*args,**kwargs)
        if '--dry-run=server' in argv:
            body=json.loads(result.stdout)
            if mutation=='env-order':h.container(body)['env'].reverse()
            else:body['spec']['template']['spec']['terminationGracePeriodSeconds']=999
            return subprocess.CompletedProcess(argv,0,json.dumps(body),'')
        return result
    monkeypatch.setattr(e,'command',command)
    with pytest.raises(ValueError,match='dry-run predicts'):h.execute(e,p,d,tmp_path,origin())
    assert not e.writes and h.classify(h.read(e),h.policy())=='original'


def test_real_handoff_then_normal_reconcile_and_state_cas(real,tmp_path,monkeypatch):
    import yaml
    import operation_materialize as m
    from unified_bundle import compile_bundle
    e=real;p,d=plan(e);release='auth-gateway-runtime';state_root=tmp_path/'executor'
    import materialize_auth_gateway_handoff as overlay
    canonical=copy.deepcopy(d)
    for item in h.container(canonical)['env']:
        if item['name']=='NO_PROXY':item['value']+=overlay.DNS_HOSTS
    materialized,transition=overlay.materialize([canonical],target='gateway',retire=True)
    assert materialized==[d]
    d=materialized[0]
    contract_path=ROOT/'contracts/releases/auth-gateway-runtime.yaml'
    contract=yaml.safe_load(contract_path.read_text());archive,metadata=compile_bundle(contract,json.dumps(d).encode())
    overlay.verify_receipt({**transition,'payloadDigest':h.digest(archive)},archive,[canonical])
    original=json.loads(e.command(['kubectl','get','configmap',h.JOURNAL,'-n','auth','-o','json']).stdout)
    # Synthetic initial state has no accepted release yet, exactly the first-install case.
    e.command(['kubectl','patch','configmap',h.JOURNAL,'-n','auth','--type=merge','-p','{"data":{"accepted-state.json":null}}'])
    original=json.loads(e.command(['kubectl','get','configmap',h.JOURNAL,'-n','auth','-o','json']).stdout)
    old_path=tmp_path/'old-cm.json';old_path.write_text(json.dumps(original))
    m.hydrate(old_path,state_root,release)
    h.execute(e,p,d,tmp_path/'handoff',origin())
    fresh=json.loads(e.command(['kubectl','get','configmap',h.JOURNAL,'-n','auth','-o','json']).stdout)
    assert fresh['metadata']['resourceVersion']!=original['metadata']['resourceVersion']
    fresh_path=tmp_path/'fresh-cm.json';fresh_path.write_text(json.dumps(fresh))
    m.hydrate(fresh_path,state_root,release)
    bundle=tmp_path/'release.bundle';bundle.write_bytes(archive)
    meta_path=tmp_path/'metadata.json';meta_path.write_text(json.dumps({**metadata,'payloadDigest':h.digest(archive)}))
    for k,value in {'GITHUB_REPOSITORY':'re8ch/service-backend','GITHUB_REF':'refs/heads/main','GITHUB_SHA':'b'*40,'GITHUB_RUN_ID':'123'}.items():monkeypatch.setenv(k,value)
    operation_path=tmp_path/'operation.json'
    m.request(contract_path,meta_path,state_root,'oci://ghcr.io/re8ch/service-backend-release/'+release,h.digest(archive),operation_path)
    result=e.reconcile(contract,json.loads(operation_path.read_text()),bundle,state_root,verify_signature=False)
    assert result['outcome']=='healthy'
    result_path=tmp_path/'result.json';result_path.write_text(json.dumps(result))
    stale_patch=tmp_path/'stale-patch.json';m.state_patch(old_path,state_root,release,result_path,stale_patch)
    with pytest.raises(subprocess.CalledProcessError):
        e.command(['kubectl','patch','configmap',h.JOURNAL,'-n','auth','--type=merge','--patch-file',str(stale_patch)])
    patch=tmp_path/'fresh-patch.json';m.state_patch(fresh_path,state_root,release,result_path,patch)
    e.command(['kubectl','patch','configmap',h.JOURNAL,'-n','auth','--type=merge','--patch-file',str(patch)])
    persisted=json.loads(e.command(['kubectl','get','configmap',h.JOURNAL,'-n','auth','-o','json']).stdout)
    assert json.loads(persisted['data']['accepted-state.json'])['releaseId']==release
    assert json.loads(persisted['data']['last-result.json'])['outcome']=='healthy'
    assert json.loads(persisted['data'][h.KEY])['phase']=='released'


def test_real_normal_guard_binds_full_retirement_proof_and_actual_target(real,tmp_path,monkeypatch):
    e=real;p,d=plan(e);h.execute(e,p,d,tmp_path,origin())
    assert h.guard_normal_release(e)['outcome']=='normal-release-allowed'
    e.apply([d],h.NEW,dry_run=False)
    assert h.guard_normal_release(e)['outcome']=='normal-release-allowed'
    saved=h.read
    def replaced(executor):
        v=saved(executor);v['metadata']['uid']='replacement';return v
    monkeypatch.setattr(h,'read',replaced)
    with pytest.raises(ValueError,match='retired target'):h.guard_normal_release(e)


def test_workflow_refreshes_journal_cas_baseline_after_handoff():
    text=(ROOT/'.github/workflows/auth-gateway-runtime-release.yml').read_text()
    guard=text.index('--check-normal-release')
    fresh=text.index('kubectl get configmap "$STATE_CONFIGMAP"',guard)
    hydrate=text.index('operation_materialize.py hydrate',fresh)
    request=text.index('operation_materialize.py request',hydrate)
    assert guard<fresh<hydrate<request


def test_real_api_new_sidecar_only_share_keeps_complete_live_order(real,tmp_path):
    e=real;v=fixture_object()
    sidecar={'name':'sidecar','image':'test.invalid/sidecar'}
    v['spec']['template']['spec']['containers'].append(sidecar)
    # Existing fixture base owner retains live values while NEW changes its own
    # supported initial intent to sidecar only; no live image owner is added.
    del h.container(v)['image']
    e.apply([v],'test-base',dry_run=False)
    e.apply([{'apiVersion':'apps/v1','kind':'Deployment','metadata':v['metadata'],
              'spec':{'template':{'spec':{'containers':[sidecar]}}}}],h.NEW,dry_run=False)
    before=h.read(e);d=desired(before)
    p=h.prepare(e,d,'b'*40,'sha256:'+'c'*64)
    e.writes.clear()
    assert h.execute(e,p,d,tmp_path,origin())['outcome']=='released'
    assert h.stable(h.read(e))==h.stable(before)
    assert [c['name'] for c in h.read(e)['spec']['template']['spec']['containers']]==['gateway','sidecar']


def test_real_api_reversed_signed_env_is_rejected_without_effect(real):
    e=real;before=h.read(e);d=desired(before);h.container(d)['env'].reverse()
    with pytest.raises(ValueError,match='beyond the image'):h.prepare(e,d,'b'*40,'sha256:'+'c'*64)
    assert not e.writes and h.stable(h.read(e))==h.stable(before)


def canonical_overlay_input():
    import materialize_auth_gateway_handoff as overlay
    d=desired(fixture_object())
    for item in h.container(d)['env']:
        if item['name']=='NO_PROXY':item['value']+=overlay.DNS_HOSTS
    return [d]


@pytest.mark.parametrize('fault',['not-explicit','user-hub','other-object','proxy-extra','callback-drift','custody-drift','duplicate-proxy'])
def test_compiler_overlay_rejects_unreviewed_scope_or_canonical_drift(fault):
    import materialize_auth_gateway_handoff as overlay
    docs=canonical_overlay_input();target='gateway';retire=True
    env=h.container(docs[0])['env']
    if fault=='not-explicit':retire=False
    elif fault=='user-hub':target='user-hub'
    elif fault=='other-object':docs[0]['metadata']['name']='other'
    elif fault=='proxy-extra':next(x for x in env if x['name']=='NO_PROXY')['value']+=',unreviewed.invalid'
    elif fault=='callback-drift':next(x for x in env if x['name']=='AUTH_OIDC_STALWART_WEBUI_REDIRECT_URIS')['value']='changed'
    elif fault=='custody-drift':next(x for x in env if x['name']=='AGENT_SESSION_CUSTODY_URL')['value']='changed'
    else:env.append(copy.deepcopy(next(x for x in env if x['name']=='NO_PROXY')))
    with pytest.raises(ValueError):overlay.materialize(docs,target=target,retire=retire)


def test_compiler_overlay_changes_only_reviewed_proxy_value_and_binds_signed_payload():
    import materialize_auth_gateway_handoff as overlay
    from unified_bundle import compile_bundle
    import yaml
    canonical=canonical_overlay_input();rendered,receipt=overlay.materialize(canonical,target='gateway',retire=True)
    assert rendered==[desired(fixture_object())]
    assert canonical!=rendered
    contract=yaml.safe_load((ROOT/'contracts/releases/auth-gateway-runtime.yaml').read_text())
    archive,metadata=compile_bundle(contract,json.dumps(rendered[0]).encode())
    before=copy.deepcopy(metadata)
    full={**receipt,'payloadDigest':h.digest(archive)}
    assert overlay.verify_receipt(full,archive,canonical)==full
    assert metadata==before
    with pytest.raises(ValueError):overlay.verify_receipt({**full,'unreviewed':'extra'},archive,canonical)
    for field in ['canonicalInputSha256','transitionalOutputSha256','policySha256','payloadDigest']:
        bad={**full,field:'sha256:'+'0'*64}
        with pytest.raises(ValueError):overlay.verify_receipt(bad,archive,canonical)
    other=copy.deepcopy(canonical);other[0]['spec']['replicas']=99
    with pytest.raises(ValueError):overlay.verify_receipt(full,archive,other)
    canonical_archive,_=compile_bundle(contract,json.dumps(canonical[0]).encode())
    with pytest.raises(ValueError):overlay.verify_receipt(full,canonical_archive,canonical)


def test_transition_receipt_is_signed_with_bundle_and_verified_before_handoff():
    text=(ROOT/'.github/workflows/auth-gateway-runtime-release.yml').read_text()
    render=text.index('materialize_auth_gateway_handoff.py render')
    compile=text.index('python operations/releases/unified_bundle.py')
    finalize=text.index('materialize_auth_gateway_handoff.py finalize-receipt')
    copy_receipt=text.index('cp "$RUNNER_TEMP/custody-transition-receipt.json" "$RUNNER_TEMP/oci/"')
    sign=text.index('cosign sign --yes "$immutable"')
    verify=text.index('materialize_auth_gateway_handoff.py verify-receipt')
    handoff=text.index('auth_gateway_custody_handoff.py --objects')
    assert render<compile<finalize<copy_receipt<sign<verify<handoff


def test_real_compiler_cli_overlay_receipt_keeps_generic_metadata_bytes(tmp_path):
    import yaml
    canonical=tmp_path/'canonical.yaml';canonical.write_text(yaml.safe_dump_all(canonical_overlay_input()))
    rendered=tmp_path/'rendered.yaml';receipt=tmp_path/'custody-transition-receipt.json'
    helper=ROOT/'operations/releases/materialize_auth_gateway_handoff.py'
    subprocess.run([sys.executable,str(helper),'render','--target','gateway','--retire','--input',str(canonical),
                    '--output',str(rendered),'--receipt',str(receipt)],check=True,capture_output=True)
    bundle=tmp_path/'release.bundle'
    compiled=subprocess.run([sys.executable,str(ROOT/'operations/releases/unified_bundle.py'),
        '--contract',str(ROOT/'contracts/releases/auth-gateway-runtime.yaml'),'--rendered',str(rendered),
        '--output',str(bundle)],check=True,capture_output=True)
    metadata=tmp_path/'bundle-metadata.json';metadata.write_bytes(compiled.stdout)
    subprocess.run([sys.executable,str(helper),'finalize-receipt','--metadata',str(metadata),'--bundle',str(bundle),
                    '--receipt',str(receipt)],check=True,capture_output=True)
    assert metadata.read_bytes()==compiled.stdout
    subprocess.run([sys.executable,str(helper),'verify-receipt','--receipt',str(receipt),'--bundle',str(bundle),
                    '--canonical',str(canonical)],check=True,capture_output=True)


@pytest.mark.parametrize('fault',['unknown-action','missing-receipt'])
def test_compiler_overlay_cli_rejects_wrong_action_and_missing_receipt(tmp_path,fault):
    helper=ROOT/'operations/releases/materialize_auth_gateway_handoff.py'
    argv=['unreviewed-action'] if fault=='unknown-action' else ['verify-receipt','--receipt',str(tmp_path/'missing-receipt.json'),
        '--bundle',str(tmp_path/'release.bundle'),'--canonical',str(tmp_path/'canonical.yaml')]
    result=subprocess.run([sys.executable,str(helper),*argv],capture_output=True,text=True)
    assert result.returncode!=0 and not list(tmp_path.iterdir())


@pytest.mark.parametrize('actual,requested',[(True,False),(False,True),(True,True),(0,False),(False,0),('false',False),(False,'false'),(None,False)])
def test_host_network_default_is_exact_false_only(actual,requested):
    v=synthetic();d=desired(v)
    v['spec']['template']['spec']['hostNetwork']=actual
    d['spec']['template']['spec']['hostNetwork']=requested
    class Reader:
        def command(self,*args,**kwargs):return subprocess.CompletedProcess([],0,json.dumps(v),'')
    with pytest.raises(ValueError,match='non-host-network'):h.prepare(Reader(),d,'b'*40,'sha256:'+'c'*64)


@pytest.mark.parametrize('other_path',['pod-boolean','container-boolean'])
def test_host_network_default_does_not_normalize_other_absent_false(other_path):
    v=synthetic();d=desired(v);d['spec']['template']['spec']['hostNetwork']=False
    if other_path=='pod-boolean':d['spec']['template']['spec']['automountServiceAccountToken']=False
    else:h.container(d)['stdin']=False
    class Reader:
        def command(self,*args,**kwargs):return subprocess.CompletedProcess([],0,json.dumps(v),'')
    with pytest.raises(ValueError,match='beyond the image'):h.prepare(Reader(),d,'b'*40,'sha256:'+'c'*64)


def test_real_api_host_network_omitted_false_keeps_raw_hash_and_image_only_effect(real,tmp_path):
    e=real;before=h.read(e)
    assert 'hostNetwork' not in before['spec']['template']['spec']
    d=desired(fixture_object());d['spec']['template']['spec']['hostNetwork']=False
    p=h.prepare(e,d,'b'*40,'sha256:'+'c'*64)
    assert p['beforeHash']==h.stable(before)
    assert h.execute(e,p,d,tmp_path,origin())['outcome']=='released'
    e.apply([d],h.NEW,dry_run=True);e.apply([d],h.NEW,dry_run=False)
    after=h.read(e)
    assert 'hostNetwork' not in after['spec']['template']['spec']
    spec=copy.deepcopy(after['spec']);h.container({'spec':spec})['image']=h.policy()['oldImage']
    assert spec==before['spec']


def test_gateway_env_expansion_dependencies_do_not_depend_on_declared_order():
    import re
    import yaml
    path=ROOT/'clusters/re8ch/components/auth/deployments/re8ch-auth-gateway.yaml'
    env=yaml.safe_load(path.read_text())['spec']['template']['spec']['containers'][0]['env']
    names=[x['name'] for x in env]
    pattern=re.compile(r'(?<!\$)\$\(([A-Za-z_][A-Za-z0-9_]*)\)')
    references={x['name']:pattern.findall(x.get('value','')) for x in env if pattern.search(x.get('value',''))}
    assert references=={'MGR_RPC_RO_BASE_URL':['AUTH_POSTGREST_SERVICE_HOST','AUTH_POSTGREST_SERVICE_PORT_HTTP'],
                        'MGR_RPC_RW_BASE_URL':['AUTH_POSTGREST_SERVICE_HOST','AUTH_POSTGREST_SERVICE_PORT_HTTP']}
    assert sum(map(len,references.values()))==4
    assert not set(names).intersection(dep for refs in references.values() for dep in refs)
    # Kubelet v1.36.4 builds Service/EnvFrom mappings before evaluating Env.
    # Neither referenced name is assigned by this list, so both variable values
    # are independent of declaration position for any unchanged external map.
    # https://github.com/kubernetes/kubernetes/blob/v1.36.4/pkg/kubelet/kubelet_pods.go#L704-L788
    def evaluate(items,external):
        current={};result={}
        for item in items:
            if 'value' not in item:continue
            value=pattern.sub(lambda m:current.get(m[1],external.get(m[1],m[0])),item['value'])
            current[item['name']]=value
            if item['name'] in references:result[item['name']]=value
        return result
    for external in ({},{'AUTH_POSTGREST_SERVICE_HOST':'synthetic-service','AUTH_POSTGREST_SERVICE_PORT_HTTP':'3000'}):
        assert evaluate(env,external)==evaluate(list(reversed(env)),external)
