"""Publication transport boundaries without credentials or external calls."""
import copy
import socket
import ssl
import urllib.error
from datetime import timedelta
import pytest
import yaml
from test_conformance_app_binding import controller
from test_conformance_orphan_recovery import target

@pytest.mark.parametrize('stage,error,category', [
    ('app_installation', urllib.error.URLError(TimeoutError('SECRET')), 'timeout'),
    ('app_token', urllib.error.URLError(socket.gaierror(-2, 'SECRET')), 'dns'),
    ('commit_lookup', urllib.error.URLError(ssl.SSLCertVerificationError('SECRET')), 'tls_verification'),
    ('dispatch', urllib.error.URLError(ConnectionRefusedError('SECRET')), 'transport'),
    ('dispatch', urllib.error.HTTPError('https://SECRET', 403, 'SECRET', None, None), 'http_rejected'),
])
def test_error_evidence_is_finite(controller, monkeypatch, stage, error, category):
    def fail(*a): raise error
    monkeypatch.setattr(controller, 'http_json', fail)
    with pytest.raises(controller.PublicationError) as caught:
        controller.publication_request(stage, 'https://api.github.com', 'synthetic')
    evidence = controller.publication_failure(caught.value)
    assert evidence['publicationStage'] == stage
    assert evidence['publicationErrorClass'] == category
    assert 'SECRET' not in str(evidence)


def retry_run(c):
    t = target(); t['spec']['repository'] = 're8ch/cloud-functions'
    r = {'metadata': {'name': 'original-run', 'resourceVersion': '7'}, 'spec': {
        'targetRef': 'target', 'mode': 'read', 'commit': t['spec']['commit'],
        'imageDigest': t['spec']['imageDigest'], 'publication': c.authority(t)}}
    report = c.failed_report(r)
    expires = c.timestamp(c.now() + timedelta(minutes=20))
    c.RESULT_BINDINGS = {'re8ch/cloud-functions': {'repositoryId': '1', 'ownerId': '2'}}
    r['status'] = {'phase': 'Failed', 'result': report, 'publication': 'blocked',
        'publicationStage': 'commit_lookup', 'publicationErrorClass': 'timeout',
        'publicationAttempts': 1, 'publicationLastAttemptAt': c.timestamp(c.now() - timedelta(minutes=2)),
        'delivery': c.delivery_record(r, report, c.RESULT_BINDINGS['re8ch/cloud-functions'], expires)}
    return r


def test_retry_only_same_receipt_without_case_or_target_write(controller, monkeypatch):
    c = controller; monkeypatch.setenv('RESULT_DELIVERY_MODE', 'oidc')
    r = retry_run(c); before = copy.deepcopy(r); patches = []; published = []
    monkeypatch.setattr(c, 'patch_status', lambda *a, **k: patches.append((a, k)))
    monkeypatch.setattr(c, 'publish', lambda *a: published.append(a))
    c.retry_publication(r)
    assert r == before
    assert published[0][1] == before['status']['result']
    assert published[0][0]['spec']['commit'] == before['spec']['commit']
    assert patches[0][1] == {'resource_version': '7'}
    assert all(p[0][0] == 'apiconformanceruns' for p in patches)
    assert all(not {'result', 'phase', 'delivery'} & set(p[0][2]) for p in patches)
    assert patches[-1][0][2]['publication'] == 'published'


@pytest.mark.parametrize('change', ['dispatch', 'tls', 'claimed', 'expired', 'budget', 'receipt', 'identity', 'inflight', 'no-rv'])
def test_uncertain_or_changed_receipt_never_retried(controller, monkeypatch, change):
    c = controller; monkeypatch.setenv('RESULT_DELIVERY_MODE', 'oidc'); r = retry_run(c)
    if change == 'dispatch': r['status']['publicationStage'] = 'dispatch'
    if change == 'tls': r['status']['publicationErrorClass'] = 'tls_verification'
    if change == 'claimed': r['status']['delivery']['claimed'] = True
    if change == 'expired': r['status']['delivery']['expiresAt'] = c.timestamp(c.now()-timedelta(seconds=1))
    if change == 'budget': r['status']['publicationAttempts'] = 3
    if change == 'receipt': r['status']['delivery']['report']['commit'] = 'd'*40
    if change == 'identity': r['spec']['commit'] = 'd'*40
    if change == 'inflight': r['status']['publication'] = 'in_flight'
    if change == 'no-rv': del r['metadata']['resourceVersion']
    monkeypatch.setattr(c, 'patch_status', lambda *a, **k: pytest.fail('must not write'))
    monkeypatch.setattr(c, 'publish', lambda *a: pytest.fail('must not republish'))
    c.retry_publication(r)


def test_stale_retry_cas_prevents_external_call(controller, monkeypatch):
    c = controller; monkeypatch.setenv('RESULT_DELIVERY_MODE', 'oidc'); r = retry_run(c)
    def conflict(*a, **k): raise urllib.error.HTTPError('fixture',409,'conflict',None,None)
    monkeypatch.setattr(c,'patch_status',conflict)
    monkeypatch.setattr(c,'publish',lambda *a:pytest.fail('CAS must precede publication'))
    with pytest.raises(urllib.error.HTTPError):c.retry_publication(r)


def test_proxy_policy_has_exact_live_endpoint_identity():
    from pathlib import Path
    docs=list(yaml.safe_load_all((Path(__file__).parents[1]/'operations/api-conformance/runtime.yaml').read_text()))
    policy=next(x for x in docs if x.get('kind')=='CiliumNetworkPolicy' and x['metadata']['name']=='api-conformance-controller')
    routes=[r for r in policy['spec']['egress'] if any(p['port']=='17893' for t in r.get('toPorts',[]) for p in t['ports'])]
    assert routes == [{'toEndpoints':[{'matchLabels':{'k8s:io.kubernetes.pod.namespace':'egress-fabric',
        'k8s:app.kubernetes.io/name':'identity-egress'}}], 'toPorts':[{'ports':[{'port':'17893','protocol':'TCP'}]}]}]


def test_real_publish_identifies_stage_before_dispatch(controller, monkeypatch):
    c=controller; monkeypatch.setenv('RESULT_DELIVERY_MODE','oidc'); r=retry_run(c)
    r['spec']['publication']['installationId']='456'
    calls=[]
    def request(url, token, method='GET', body=None):
        calls.append((url,method,body))
        if url.endswith('/installation'):return {'id':456,'app_id':123}
        if url.endswith('/access_tokens'):return {'token':'synthetic'}
        if '/commits/' in url:raise urllib.error.URLError(TimeoutError('sensitive'))
        pytest.fail('dispatch must not occur after failed commit lookup')
    monkeypatch.setattr(c,'http_json',request)
    with pytest.raises(c.PublicationError) as caught:c.publish(c.publication_target(r),r['status']['result'],0)
    assert caught.value.stage=='commit_lookup'
    assert len(calls)==3


def test_real_dispatch_timeout_is_unknown_and_never_automatically_repeated(controller, monkeypatch):
    c=controller;monkeypatch.setenv('RESULT_DELIVERY_MODE','oidc');r=retry_run(c)
    monkeypatch.setattr(c,'installation_token',lambda *a:'synthetic')
    calls=[]
    def request(url, token, method='GET', body=None):
        calls.append((url,body))
        if '/commits/' in url:return {'sha':r['spec']['commit']}
        if '/dispatches' in url:raise urllib.error.URLError(TimeoutError('sensitive'))
        pytest.fail('no post-dispatch side effect after unknown outcome')
    monkeypatch.setattr(c,'http_json',request)
    with pytest.raises(c.PublicationError) as caught:c.publish(c.publication_target(r),r['status']['result'],0)
    r['status'].update(c.publication_failure(caught.value))
    assert calls[-1][1]=={'ref':'main','inputs':{'run_id':'original-run'}}
    monkeypatch.setattr(c,'publish',lambda *a:pytest.fail('unknown dispatch cannot resend'))
    c.retry_publication(r)
