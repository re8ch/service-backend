import hashlib
import hmac
import json
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
from github_diagnostics import admission, execute, github_hook

BINDINGS = {'org/repo': {('local', 'test')}}
REQUEST = dict(schema='github-job-diagnostics/v1',requestId='11111111-1111-4111-8111-111111111111',repository='org/repo',issue=4139,cluster='local',namespace='test',job='fast',jobUid='uid-1')


def test_signed_hook_admission_worker_reply():
    payload = {'repository':{'full_name':'org/repo'},'action':'created','issue':{'number':4139},'comment':{'user':{'id':123},'body':'/re8ch-diagnostics '+json.dumps(REQUEST)}}
    raw=json.dumps(payload).encode(); secret=b'local-test-secret'
    headers={'X-GitHub-Event':'issue_comment','X-GitHub-Delivery':REQUEST['requestId'],'X-Hub-Signature-256':'sha256='+hmac.new(secret,raw,hashlib.sha256).hexdigest()}
    intake=github_hook(raw,headers,secret,BINDINGS,lambda repo,actor: actor==123)
    review={'request':{'uid':'review-1','operation':'CREATE','object':{'spec':intake['request']}}}
    assert admission(review,BINDINGS)['response']['allowed']
    replies=[];audits=[]
    result=execute(REQUEST,BINDINGS,lambda *a:{'metadata':{'uid':'uid-1'}},lambda *a:[{'regarding':{'uid':'uid-1','namespace':'test'},'note':'SECRET SENTINEL'}],lambda *a:replies.append(a),lambda *a:audits.append(a))
    assert result=='observed' and audits
    assert 'SECRET SENTINEL' not in replies[0][-1]
    with pytest.raises(PermissionError):github_hook(raw,headers,secret,BINDINGS,lambda *a:False)
    headers['X-Hub-Signature-256']='invalid'
    with pytest.raises(PermissionError):github_hook(raw,headers,secret,BINDINGS,lambda *a:True)


def test_admission_rejects_arbitrary_args_and_scope():
    for patch in ({'argv':['get','secrets']},{'namespace':'other'}):
        request={**REQUEST,**patch}
        review={'request':{'uid':'x','operation':'CREATE','object':{'spec':request}}}
        assert not admission(review,BINDINGS)['response']['allowed']


def test_public_queries_resolve_only_private_profile_and_never_accept_raw_target():
    from github_diagnostics import resolve_public_request
    policy={'targets':[{'profile':'diagnostic-1',**{k:REQUEST[k] for k in ('cluster','namespace','job','jobUid')}}]}
    request=resolve_public_request({'profile':'diagnostic-1','requestId':REQUEST['requestId']},'org/repo',4139,policy)
    assert request==REQUEST
    with pytest.raises(ValueError):resolve_public_request(REQUEST,'org/repo',4139,policy)
    with pytest.raises(PermissionError):resolve_public_request({'profile':'unknown','requestId':REQUEST['requestId']},'org/repo',4139,policy)


def test_issue_hook_has_no_cluster_identity_and_observer_uses_trusted_main():
    import yaml
    root=Path(__file__).resolve().parents[1]
    hook=yaml.safe_load((root/'.github/workflows/github-diagnostics.yml').read_text())['jobs']['query']
    assert 'id-token' not in hook.get('permissions', {})
    assert 'environment' not in hook
    assert 'DIAGNOSTICS_BINDINGS' not in json.dumps(hook)
    observer=yaml.safe_load((root/'.github/workflows/node-contract-observer.yml').read_text())['jobs']['diagnostics']
    assert observer['environment']=='cluster-observation'
    assert "github.ref == 'refs/heads/main'" in observer['if']
    assert observer['permissions']['id-token']=='write'


def test_production_observer_carries_ca_without_tls_bypass():
    import yaml
    root=Path(__file__).resolve().parents[1]
    observer=yaml.safe_load((root/'.github/workflows/node-contract-observer.yml').read_text())['jobs']['diagnostics']
    query_step=next(s for s in observer['steps'] if 'DIAGNOSTIC_COMMENT' in s.get('env',{}))
    assert query_step['env']['KUBE_API_CA_PEM']=='${{ secrets.KUBE_API_CA_PEM }}'
    setup=(root/'operations/releases/github_diagnostics_kubeconfig.py').read_text()
    assert 'certificate-authority-data' in setup
    assert 'insecure-skip-tls-verify' not in setup
