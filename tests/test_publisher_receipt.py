import base64
import copy
import json
import io
import contextlib
import sys
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import publisher_receipt as receipt

PROFILE='initial-projection-consumer'
DIGEST='sha256:'+'a'*64
REVISION='b'*40
RUN='123'


def run_record():
    return {'id':int(RUN),'repository':{'id':receipt.REPOSITORY_ID,'full_name':receipt.REPOSITORY},
            'head_repository':{'id':receipt.REPOSITORY_ID},'head_branch':'main','head_sha':REVISION,
            'display_title':'platform-root-bootstrap / '+PROFILE,'path':receipt.WORKFLOW,'event':'workflow_dispatch','status':'completed','conclusion':'success','run_attempt':1}


def predicate(tmp_path):
    (tmp_path/'publication.json').write_text(json.dumps(receipt.publication(PROFILE,DIGEST,REVISION,RUN,1)))
    return receipt.completed_predicate(run_record(),tmp_path)


@pytest.mark.parametrize('field,value',[('id',124),('head_sha','c'*40),('head_branch','feature'),
    ('path','.github/workflows/other.yml'),('event','pull_request'),('status','in_progress'),
    ('conclusion','failure'),('conclusion','cancelled'),('run_attempt',0),
    ('display_title','platform-root-bootstrap / auth-gateway-runtime-access'),
    ('repository',{'id':1,'full_name':receipt.REPOSITORY}),('head_repository',{'id':1})])
def test_run_authority_and_completion_are_checked(field,value,tmp_path):
    actual=run_record();actual[field]=value
    if field=='head_sha':
        predicate(tmp_path)
        with pytest.raises(ValueError):receipt.completed_predicate(actual,tmp_path)
    else:
        with pytest.raises(ValueError):receipt.validate_run(actual,RUN)


@pytest.mark.parametrize('field,value',[('profile','arbitrary'),('sourceRevision','c'*40),('publisherRun','124'),
    ('artifactDigest','latest'),('runAttempt',2),('ref','refs/heads/feature'),('repositoryId',1)])
def test_publication_must_match_authenticated_run(field,value,tmp_path):
    record=receipt.publication(PROFILE,DIGEST,REVISION,RUN,1);record[field]=value
    (tmp_path/'publication.json').write_text(json.dumps(record))
    with pytest.raises(ValueError):receipt.completed_predicate(run_record(),tmp_path)


def envelope(value,**changes):
    statement={'_type':'https://in-toto.io/Statement/v0.1','predicateType':receipt.TYPE,
               'subject':[{'name':receipt.REGISTRY+PROFILE,'digest':{'sha256':DIGEST[7:]}}],'predicate':value}
    statement.update(changes)
    return {'payload':base64.b64encode(json.dumps(statement).encode()).decode()}


def test_node_verifies_exact_attestation_without_github_api(tmp_path,monkeypatch):
    value=predicate(tmp_path);calls=[]
    monkeypatch.setattr(receipt,'github',lambda *_:pytest.fail('node must not call GitHub'))
    def command(argv,timeout):
        calls.append(argv)
        return SimpleNamespace(stdout=json.dumps([envelope(value)]))
    verified=receipt.verify_completed_receipt(PROFILE,DIGEST,REVISION,RUN,command)
    assert verified.pop("receiptPredicateDigest").startswith("sha256:")
    assert verified==value
    assert len(calls)==1 and calls[0][:2]==['cosign','verify-attestation']
    assert 'https://github.com/'+receipt.REPOSITORY+'/'+receipt.RECEIPT_WORKFLOW+'@refs/heads/main' in calls[0]
    assert receipt.ISSUER in calls[0] and calls[0][-1]==receipt.REGISTRY+PROFILE+'@'+DIGEST


@pytest.mark.parametrize('field,value',[('conclusion','failure'),('status','queued'),('profile','initial-journal-install'),
    ('sourceRevision','c'*40),('artifactDigest','sha256:'+'d'*64),('publisherRun','999'),
    ('ref','refs/heads/feature'),('headRepositoryId',1),('runAttempt',0),('receiptWorkflow',receipt.WORKFLOW)])
def test_node_rejects_wrong_completion_bindings(field,value,tmp_path):
    record=predicate(tmp_path);record[field]=value
    def command(*_,**__):return SimpleNamespace(stdout=json.dumps(envelope(record)))
    with pytest.raises(ValueError):receipt.verify_completed_receipt(PROFILE,DIGEST,REVISION,RUN,command)


@pytest.mark.parametrize('subject',[[{'name':receipt.REGISTRY+PROFILE,'digest':{'sha256':'d'*64}}],
    [{'name':'other.example/artifact','digest':{'sha256':DIGEST[7:]}}],[]])
def test_node_rejects_subject_mismatch(subject,tmp_path):
    value=predicate(tmp_path)
    def command(*_,**__):return SimpleNamespace(stdout=json.dumps(envelope(value,subject=subject)))
    with pytest.raises(ValueError):receipt.verify_completed_receipt(PROFILE,DIGEST,REVISION,RUN,command)


def test_evidence_filename_size_and_symlink_are_bounded(tmp_path):
    for name in ['other.json','publication.json']:
        file=tmp_path/name;file.write_text('x'*16385)
        with pytest.raises(ValueError):receipt.completed_predicate(run_record(),tmp_path)
        file.unlink()
    target=tmp_path.parent/'target.json';target.write_text('{}');(tmp_path/'publication.json').symlink_to(target)
    with pytest.raises(ValueError):receipt.completed_predicate(run_record(),tmp_path)


def claims():
    return json.dumps([{'critical':{'identity':{'docker-reference':receipt.REGISTRY+PROFILE},
                                  'image':{'docker-manifest-digest':DIGEST}}}])


@pytest.mark.parametrize('missing',[False,True])
def test_cached_payload_signs_only_when_source_signature_missing(missing):
    calls=[]
    def run(argv,**kwargs):
        calls.append(argv)
        if missing and len(calls)==1:return SimpleNamespace(returncode=1,stderr='no matching signatures',stdout='')
        return SimpleNamespace(returncode=0,stderr='',stdout=claims())
    receipt.ensure_source_signature(PROFILE,DIGEST,REVISION,run=run)
    assert sum(c[:2]==['cosign','sign'] for c in calls)==int(missing)
    assert '--certificate-github-workflow-sha' in calls[0] and REVISION in calls[0]
    assert all(c[-1]==receipt.REGISTRY+PROFILE+'@'+DIGEST for c in calls)


def test_signature_transport_failure_does_not_sign():
    calls=[]
    def run(argv,**kwargs):
        calls.append(argv);return SimpleNamespace(returncode=1,stderr='registry timeout',stdout='')
    with pytest.raises(ValueError,match='no signing attempted'):
        receipt.ensure_source_signature(PROFILE,DIGEST,REVISION,run=run)
    assert len(calls)==1


def test_authenticated_api_never_redirects_or_accepts_missing_token(monkeypatch):
    monkeypatch.delenv('GITHUB_TOKEN',raising=False)
    with pytest.raises(ValueError,match='authenticated'):receipt.github('/actions/runs/123')
    def open_url(request,timeout):
        assert request.full_url=='https://api.github.com/repos/re8ch/service-backend/actions/runs/123'
        assert request.get_header('Authorization')=='Bearer runner-only'
        return contextlib.closing(io.BytesIO(b'{"id":123}'))
    assert receipt.github('/actions/runs/123',token='runner-only',open_url=open_url)=={'id':123}
    # The network accessor is runner-only; node verifier has no token/API branch.
    assert 'urllib' not in receipt.verify_completed_receipt.__code__.co_names


def test_receipt_workflow_waits_for_completed_run_and_never_runs_producer_code():
    source=(ROOT/'.github/workflows/platform-root-publisher-receipt.yml').read_text()
    assert 'types: [completed]' in source and 'workflows: [platform-root-bootstrap]' in source
    assert 'actions: read' in source and 'ref: ${{ github.sha }}' in source
    assert 'head_sha' not in source and 'workflow_run.head_branch' not in source
    assert 'ensure-signature' not in source
    producer=(ROOT/'.github/workflows/platform-root-bootstrap.yml').read_text()
    assert 'publisher_receipt.py ensure-signature' in producer
    assert 'publisher_receipt.py publication' in producer
    assert 'platform-root-publication-${{ github.run_id }}-${{ github.run_attempt }}' in producer

@pytest.mark.parametrize('mutation',['expired','oversize','duplicate','missing'])
def test_select_requires_unique_live_small_exact_attempt_artifact(monkeypatch,tmp_path,mutation):
    artifact={'name':'platform-root-publication-123-1','expired':False,'size_in_bytes':1024,'workflow_run':{'id':123,'head_sha':REVISION,'repository_id':receipt.REPOSITORY_ID,'head_repository_id':receipt.REPOSITORY_ID}}
    artifacts=[artifact]
    if mutation=='expired':artifact['expired']=True
    if mutation=='oversize':artifact['size_in_bytes']=65537
    if mutation=='duplicate':artifacts.append(copy.deepcopy(artifact))
    if mutation=='missing':artifacts=[]
    monkeypatch.setattr(receipt,'github',lambda path:run_record() if path=='/actions/runs/123' else {'artifacts':artifacts})
    monkeypatch.setattr(sys,'argv',['receipt','select','--run',RUN,'--output',str(tmp_path/'run.json')])
    with pytest.raises(ValueError,match='structured publication'):receipt.main()
    assert not (tmp_path/'run.json').exists()


def test_select_stores_authenticated_snapshot_and_exact_attempt_artifact(monkeypatch,tmp_path,capsys):
    calls=[]
    def github(path):
        calls.append(path)
        if path=='/actions/runs/123':return run_record()
        return {'artifacts':[{'name':'platform-root-publication-123-1','expired':False,'size_in_bytes':1024,'workflow_run':{'id':123,'head_sha':REVISION,'repository_id':receipt.REPOSITORY_ID,'head_repository_id':receipt.REPOSITORY_ID}}]}
    monkeypatch.setattr(receipt,'github',github)
    monkeypatch.setattr(sys,'argv',['receipt','select','--run',RUN,'--output',str(tmp_path/'run.json')])
    receipt.main()
    assert capsys.readouterr().out=='artifact=platform-root-publication-123-1\n'
    assert json.loads((tmp_path/'run.json').read_text())==run_record()
    assert len(calls)==2


def test_missing_source_signature_requires_valid_original_before_signing():
    calls=[]
    def run(argv,**kwargs):
        calls.append(argv)
        if len(calls)==1:return SimpleNamespace(returncode=1,stderr='no matching signatures',stdout='')
        raise ValueError('no valid original signature')
    with pytest.raises(ValueError,match='original'):
        receipt.ensure_source_signature(PROFILE,DIGEST,REVISION,run=run)
    assert len(calls)==2 and all(c[:2]==['cosign','verify'] for c in calls)
    assert '--certificate-github-workflow-sha' not in calls[1]


@pytest.mark.parametrize('mismatch', [False, True])
def test_unsigned_recovery_compares_published_bytes_to_clean_source(monkeypatch, mismatch):
    import platform_root_initial
    import platform_root_bootstrap
    verified=[]
    monkeypatch.setattr(platform_root_initial, 'verified_source', lambda revision, run_id, **kw: verified.append(revision))
    def compile_payload(profile, output):
        output.mkdir()
        (output/'release.bundle').write_bytes(b'reviewed bundle')
        (output/'bundle-metadata.json').write_bytes(b'reviewed metadata')
    monkeypatch.setattr(platform_root_bootstrap, 'compile_profile', compile_payload)
    def pull(argv, **kw):
        assert argv[:3]==['gitops','artifact','pull']
        assert argv[3]=='oci://'+receipt.REGISTRY+PROFILE+'@'+DIGEST
        output=Path(argv[-1])
        (output/'release.bundle').write_bytes(b'different' if mismatch else b'reviewed bundle')
        (output/'bundle-metadata.json').write_bytes(b'reviewed metadata')
    if mismatch:
        with pytest.raises(ValueError, match='differs from clean source'):
            receipt.verify_unsigned_compiled_payload(PROFILE,DIGEST,REVISION,run=pull)
    else:
        receipt.verify_unsigned_compiled_payload(PROFILE,DIGEST,REVISION,run=pull)
    assert verified==[REVISION]


def test_first_signature_interruption_recovers_only_after_exact_payload_check(monkeypatch):
    calls=[]
    checked=[]
    monkeypatch.setattr(receipt,'verify_unsigned_compiled_payload',lambda *a,**kw:checked.append(a))
    def run(argv,**kwargs):
        calls.append(argv)
        if len(calls)==1:return SimpleNamespace(returncode=1,stderr='no matching signatures',stdout='')
        if len(calls)==2:raise subprocess.CalledProcessError(10,argv,stderr='no signatures found')
        assert checked==[(PROFILE,DIGEST,REVISION)]
        return SimpleNamespace(returncode=0,stderr='',stdout=claims())
    receipt.ensure_source_signature(PROFILE,DIGEST,REVISION,run=run)
    assert sum(c[:2]==['cosign','sign'] for c in calls)==1


def test_wrapped_original_verification_transport_failure_never_recovers(monkeypatch):
    calls=[]
    def forbidden(*a,**kw):
        pytest.fail('transport failure must not compile, pull or sign')
    monkeypatch.setattr(receipt,'verify_unsigned_compiled_payload',forbidden)
    def run(argv,**kwargs):
        calls.append(argv)
        if len(calls)==1:return SimpleNamespace(returncode=1,stderr='no matching signatures',stdout='')
        raise subprocess.CalledProcessError(10,argv,stderr='no matching signatures: Rekor request timeout')
    with pytest.raises(ValueError,match='original signature verification failed'):
        receipt.ensure_source_signature(PROFILE,DIGEST,REVISION,run=run)
    assert len(calls)==2 and all(c[:2]==['cosign','verify'] for c in calls)


@pytest.mark.parametrize('ordering',[(1,2),(2,1),(1,1,2),(2,1,2,3),(3,2,1,1)])
def test_receipt_choice_stable_under_shuffle_duplicates_and_later_attempts(tmp_path,ordering):
    first=predicate(tmp_path)
    def verify(attempts):
        records=[]
        for attempt in attempts:
            value={**first,'runAttempt':attempt}
            records.append(envelope(value))
        def command(*_,**__):return SimpleNamespace(stdout=json.dumps(records))
        return receipt.verify_completed_receipt(PROFILE,DIGEST,REVISION,RUN,command)
    original=verify([1])
    assert verify(ordering)==original
    assert original['runAttempt']==1


def test_run_title_profile_must_match_publication_even_for_other_allowed_initial(tmp_path):
    predicate(tmp_path)
    record=run_record();record['display_title']='platform-root-bootstrap / initial-journal-install'
    with pytest.raises(ValueError,match='publication proof'):
        receipt.completed_predicate(record,tmp_path)


def test_auto_receipt_selects_only_exact_initial_titles():
    import yaml
    workflow=yaml.safe_load((ROOT/'.github/workflows/platform-root-publisher-receipt.yml').read_text())
    gate=workflow['jobs']['attest']['if']
    assert 'github.event.workflow_run.display_title' in gate
    encoded=gate.split("fromJSON('",1)[1].split("')",1)[0]
    assert json.loads(encoded)==['platform-root-bootstrap / '+p for p in receipt.PROFILES]
    assert 'auth-gateway-runtime-access' not in encoded
    producer=yaml.safe_load((ROOT/'.github/workflows/platform-root-bootstrap.yml').read_text())
    assert producer['run-name']=='platform-root-bootstrap / ${{ inputs.profile }}'


def test_fixed_publication_cli_matches_signed_profiles():
    import platform_root_bootstrap as publisher
    import platform_root_initial as initial
    import platform_root_registry as registry
    profiles = set(publisher.PROFILES) | set(initial.PROFILES)
    assert set(publisher.PUBLICATION_PROFILES) == profiles
    assert set(registry.PUBLICATION_PROFILES) == profiles
    assert len(publisher.PUBLICATION_PROFILES) == len(profiles)


def test_registry_policy_only_for_current_completed_publication(tmp_path):
    branch = dict(name="main", protected=True, commit={
        "sha": REVISION, "commit": {"verification": {"verified": True}}})
    predicate(tmp_path)
    with pytest.raises(ValueError, match="protected main"):
        receipt.promotion_policy(run_record(), tmp_path, branch)
    profile = "initial-registry-promotion"
    record = run_record()
    record["display_title"] = "platform-root-bootstrap / " + profile
    (tmp_path / "publication.json").write_text(json.dumps(
        receipt.publication(profile, DIGEST, REVISION, RUN, 1)))
    actual = receipt.promotion_policy(record, tmp_path, branch)
    assert actual == {"apiVersion": "v1", "kind": "ConfigMap",
                      "metadata": {"name": "registry-promotion-policy", "namespace": "tenant-infrastructure"},
                      "data": {"policy.json": json.dumps({
                          "repository": "re8ch/service-backend",
                          "workflow": ".github/workflows/compocv-processor-promotion.yml",
                          "workflowSha": REVISION, "environment": "production"}, sort_keys=True)}}
    for changed in (dict(branch, protected=False), dict(branch, name="feature"),
                    dict(branch, commit={**branch["commit"], "sha": "0"*40}),
                    dict(branch, commit={"sha": REVISION})):
        with pytest.raises(ValueError, match="protected main"):
            receipt.promotion_policy(record, tmp_path, changed)
