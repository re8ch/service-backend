import base64
import datetime as dt
import io
import json
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/gitops-intent'))
from transaction_oidc import verify, require_environment, ISSUER, AUDIENCE, WORKFLOW, REPOSITORY_ID, OWNER_ID, IMMUTABLE_SUBJECT_PREFIX

NOW = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)


def enc(v):
    return base64.urlsafe_b64encode(v).decode().rstrip('=')


@pytest.fixture
def issuer():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    jwks = {'keys': [{'kid': 'test', 'kty': 'RSA', 'n': enc(numbers.n.to_bytes(256, 'big')),
                      'e': enc(numbers.e.to_bytes(3, 'big'))}]}
    claims = {'iss': ISSUER, 'aud': AUDIENCE, 'repository': 're8ch/service-backend',
              'repository_id': REPOSITORY_ID, 'repository_owner_id': OWNER_ID,
              'workflow_ref': WORKFLOW, 'ref': 'refs/heads/main', 'sha': 'a' * 40,
              'run_id': '123', 'run_attempt': '1', 'actor': 'operator',
              'iat': int(NOW.timestamp()) - 5, 'exp': int(NOW.timestamp()) + 300,
              'environment': 'release-executor-tenant-runtime',
              'sub': 'repo:re8ch/service-backend:environment:release-executor-tenant-runtime'}
    def token(change=None, alg='RS256'):
        header = enc(json.dumps({'alg': alg, 'kid': 'test'}).encode())
        payload = enc(json.dumps({**claims, **(change or {})}).encode())
        unsigned = header + '.' + payload
        return 'Bearer ' + unsigned + '.' + enc(key.sign(unsigned.encode(), padding.PKCS1v15(), hashes.SHA256()))
    def opener(request, **kwargs):
        assert request.full_url == ISSUER + '/.well-known/jwks'
        return io.BytesIO(json.dumps(jwks).encode())
    return token, opener


def test_native_github_identity_and_exact_environment(issuer):
    token, opener = issuer
    claims = verify(token(), opener=opener, now=NOW)
    require_environment(claims, 'release-executor-tenant-runtime')
    with pytest.raises(ValueError):
        require_environment(claims, 'release-executor-platform-root')


@pytest.mark.parametrize('change', [
    {'aud': 'another-api'}, {'repository': 'another/repository'},
    {'repository_id':'1367237855'}, {'repository_owner_id':'283958314'}, {'repository_id':None},
    {'workflow_ref': WORKFLOW.replace('main', 'feature')}, {'ref': 'refs/pull/1/merge'},
    {'exp': 0}, {'iat': int(NOW.timestamp()) + 60}, {'sha': 'mutable'},
])
def test_oidc_rejects_wrong_or_stale_binding(issuer, change):
    token, opener = issuer
    with pytest.raises(ValueError, match='identity verification failed'):
        verify(token(change), opener=opener, now=NOW)


def test_oidc_rejects_alg_none_and_corrupt_signature(issuer):
    token, opener = issuer
    with pytest.raises(ValueError):
        verify(token(alg='none'), opener=opener, now=NOW)
    raw = token()
    with pytest.raises(ValueError):
        verify(raw[:-8] + 'aaaaaaaa', opener=opener, now=NOW)


def test_unified_lane_is_explicit_and_cannot_claim_main_contract_environment(issuer):
    token, opener = issuer
    workflow = 're8ch/service-backend/.github/workflows/unified-release.yml@refs/heads/main'
    claims = verify(token({'workflow_ref': workflow, 'environment': 'release-api-conformance',
        'sub': 'repo:re8ch/service-backend:environment:release-api-conformance'}), opener=opener, now=NOW)
    require_environment(claims, 'release-api-conformance', '.github/workflows/unified-release.yml')
    with pytest.raises(ValueError, match='workflow identity'):
        require_environment(claims, 'release-api-conformance', '.github/workflows/main-domain-release.yml')


@pytest.mark.parametrize('environment,workflow', [
    ('release-api-conformance','re8ch/service-backend/.github/workflows/unified-release.yml@refs/heads/main'),
    ('release-executor-tenant-runtime',WORKFLOW),
])
def test_immutable_github_subject_keeps_exact_ids_environment_and_workflow(issuer,environment,workflow):
    token,opener=issuer
    claims=verify(token({'workflow_ref':workflow,'environment':environment,
        'sub':IMMUTABLE_SUBJECT_PREFIX+':environment:'+environment}),opener=opener,now=NOW)
    require_environment(claims,environment,workflow.split('re8ch/service-backend/',1)[1].split('@',1)[0])
    for changed in [dict(claims,sub=claims['sub'].replace(REPOSITORY_ID,'1367237855')),
                    dict(claims,sub=claims['sub'].replace(OWNER_ID,'283958314')),
                    dict(claims,repository_id='1367237855'),dict(claims,repository_owner_id='283958314'),
                    dict(claims,environment='other'),dict(claims,sub=IMMUTABLE_SUBJECT_PREFIX+':ref:refs/heads/main')]:
        with pytest.raises(ValueError):require_environment(changed,environment)
