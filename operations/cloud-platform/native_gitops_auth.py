"""Fixed GoTrue CLI identity contract; native membership remains authoritative."""
from __future__ import annotations

import base64
import json
import math
import time
import urllib.request
import uuid

ISSUER = 'https://db-rw.re8ch.com/auth/v1'
CLIENT_ID = '2892bd14-c8f5-5c34-8eff-dddc446e55f5'
RESOURCE = 'https://operate.tools.re8ch.com/v1/gitops'
CALLBACK = 'http://127.0.0.1:43821/callback/gitops'
IDENTITY_RPC = 'https://db-rw.re8ch.com/identity/rest/v1/rpc/gitops_cli_identity'
ADMIN_GROUP = 're8ch:k8s-admins'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('native identity redirect rejected')


def claimed_issuer(token):
    """Routing hint only; it never establishes an authenticated identity."""
    try:
        if not isinstance(token, str) or len(token)>32768:
            return None
        encoded=token.split('.')[1]
        return json.loads(base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4))).get('iss')
    except Exception:
        return None


def token_claims(token, *, now=None):
    """Narrow an unverified token before the trusted signature/membership RPC."""
    try:
        if not isinstance(token, str) or len(token) > 32768 or any(c.isspace() for c in token):
            raise ValueError()
        parts = token.split('.')
        if len(parts) != 3:
            raise ValueError()
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + '=' * (-len(parts[1]) % 4)))
        audience = claims.get('aud')
        if isinstance(audience, str):
            audience = [audience]
        current = time.time() if now is None else now
        issued, expires = claims.get('iat'), claims.get('exp')
        if (claims.get('iss') != ISSUER or audience != ['authenticated']
                or claims.get('client_id') != CLIENT_ID or claims.get('resource_audience') != RESOURCE
                or claims.get('token_use') != 'access' or claims.get('role') != 'authenticated'
                or claims.get('is_anonymous') is not False
                or type(issued) not in (int, float) or type(expires) not in (int, float)
                or not math.isfinite(issued) or not math.isfinite(expires)
                or issued > current + 30 or expires <= current or not 0 < expires - issued <= 300
                or claims.get('nbf', 0) > current + 30):
            raise ValueError()
        uuid.UUID(claims['sub']); uuid.UUID(claims['session_id'])
        return claims
    except Exception:
        raise ValueError('native GitOps access token contract rejected') from None


def verify(token, *, opener=None, now=None):
    """One bounded request verifies signature, active OAuth session and live Admin.

    PostgREST uses the existing GoTrue verification JWKS; the definer RPC checks
    the signed issuer/client/resource/type and core.is_platform_admin, not user
    metadata or a role asserted by the caller. No positive membership is cached.
    """
    claims = token_claims(token, now=now)
    request = urllib.request.Request(IDENTITY_RPC, method='POST', data=b'{}', headers={
        'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
        'Accept': 'application/json', 'User-Agent': 'RE8CH-Cloud-Platform/1.0',
    })
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=5) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError()
        identity = json.loads(raw)
        if (not isinstance(identity, dict) or identity.get('platformAdmin') is not True
                or identity.get('subject') != claims['sub'] or identity.get('sessionId') != claims['session_id']
                or identity.get('issuer') != ISSUER or identity.get('clientId') != CLIENT_ID
                or identity.get('resource') != RESOURCE or identity.get('tokenUse') != 'access'):
            raise ValueError()
        return {'sub': identity['subject'], 'groups': [ADMIN_GROUP]}
    except Exception:
        raise ValueError('native GitOps identity or current Admin membership rejected') from None
