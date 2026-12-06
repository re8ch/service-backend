"""Verify short-lived native GitHub workflow identities for release checkpoints."""
import base64
import datetime as dt
import json
import re
import urllib.request

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ISSUER = 'https://token.actions.githubusercontent.com'
JWKS = ISSUER + '/.well-known/jwks'
AUDIENCE = 'https://operate.tools.re8ch.com/v1/gitops/transactions'
REPOSITORY_ID = '1367237854'
OWNER_ID = '283958313'
IMMUTABLE_SUBJECT_PREFIX = 'repo:re8ch@' + OWNER_ID + '/service-backend@' + REPOSITORY_ID
WORKFLOW = 're8ch/service-backend/.github/workflows/main-domain-release.yml@refs/heads/main'
WORKFLOWS = {WORKFLOW, 're8ch/service-backend/.github/workflows/unified-release.yml@refs/heads/main'}


def decode(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def verify(header, *, opener=urllib.request.urlopen, now=None):
    try:
        if not header.startswith('Bearer ') or len(header) > 32768:
            raise ValueError()
        raw = header[7:]
        protected, payload, signature = raw.split('.')
        algorithm = json.loads(decode(protected))
        claims = json.loads(decode(payload))
        if algorithm.get('alg') != 'RS256' or not isinstance(algorithm.get('kid'), str):
            raise ValueError()
        # The key URL is fixed, never a JWT-supplied jku/x5u URL.
        with opener(urllib.request.Request(JWKS, headers={'Accept': 'application/json'}), timeout=10) as response:
            keys = json.loads(response.read(256 * 1024))['keys']
        key, = [k for k in keys if k.get('kid') == algorithm['kid'] and k.get('kty') == 'RSA'
                and k.get('alg', 'RS256') == 'RS256' and k.get('use', 'sig') == 'sig']
        public = rsa.RSAPublicNumbers(int.from_bytes(decode(key['e']), 'big'),
                                     int.from_bytes(decode(key['n']), 'big')).public_key()
        public.verify(decode(signature), (protected + '.' + payload).encode(), padding.PKCS1v15(), hashes.SHA256())
        timestamp = (now or dt.datetime.now(dt.timezone.utc)).timestamp()
        if (claims.get('iss') != ISSUER or claims.get('aud') != AUDIENCE
                or claims.get('repository') != 're8ch/service-backend'
                or claims.get('repository_id') != REPOSITORY_ID or claims.get('repository_owner_id') != OWNER_ID
                or claims.get('workflow_ref') not in WORKFLOWS or claims.get('ref') != 'refs/heads/main'
                or not re.fullmatch('[0-9a-f]{40}', claims.get('sha', ''))
                or not str(claims.get('run_id', '')).isdigit()
                or not str(claims.get('run_attempt', '')).isdigit()
                or not isinstance(claims.get('actor'), str) or not claims['actor']
                or not claims.get('iat', timestamp + 1) <= timestamp < claims.get('exp', 0)
                or claims['exp'] - claims['iat'] > 3600
                or claims.get('nbf', 0) > timestamp):
            raise ValueError()
        return claims
    except Exception:
        raise ValueError('workflow identity verification failed') from None


def require_environment(claims, environment, workflow=None):
    if (workflow is not None and claims.get('workflow_ref') != 're8ch/service-backend/' + workflow + '@refs/heads/main'):
        raise ValueError('workflow identity does not match reviewed contract')
    subjects = {'repo:re8ch/service-backend:environment:' + environment,
                IMMUTABLE_SUBJECT_PREFIX + ':environment:' + environment}
    if (claims.get('repository_id') != REPOSITORY_ID or claims.get('repository_owner_id') != OWNER_ID
            or claims.get('environment') != environment or not isinstance(claims.get('sub'), str)
            or claims['sub'] not in subjects):
        raise ValueError('workflow protected environment does not match reviewed contract')
