"""OIDC verification and the gateway HTTP service's authorization path."""

import base64
import importlib.util
import json
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

SPEC = importlib.util.spec_from_file_location(
    "agent_gateway_server", Path(__file__).resolve().parents[1] / "operations/agent-gateway/server.py")
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)
oidc = server.oidc

ISSUER = "https://dex.re8ch.com"
AUD = "re8ch-agent-gateway"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def jwk(key, kid):
    n = key.public_key().public_numbers()
    return {"kty": "RSA", "kid": kid, "n": b64(n.n.to_bytes(256, "big")), "e": b64(n.e.to_bytes(3, "big"))}


def fetch(url):
    if url.endswith("openid-configuration"):
        return {"issuer": ISSUER, "jwks_uri": f"{ISSUER}/keys"}
    return {"keys": [jwk(KEY, "k1")]}


def token(claims=None, key=KEY, kid="k1", alg="RS256"):
    body = {"iss": ISSUER, "aud": AUD, "sub": "agent-1", "exp": time.time() + 300, **(claims or {})}
    signing = b64(json.dumps({"alg": alg, "kid": kid}).encode()) + "." + b64(json.dumps(body).encode())
    sig = key.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing}.{b64(sig)}"


def verifier():
    return oidc.Verifier(ISSUER, AUD, fetch=fetch)


def test_valid_token_verifies():
    assert verifier().verify(token())["sub"] == "agent-1"


@pytest.mark.parametrize("bad", [
    token(key=OTHER),
    token(kid="k2"),
    token({"iss": "https://evil.example"}),
    token({"aud": "someone-else"}),
    token({"exp": time.time() - 3600}),
    token({"nbf": time.time() + 3600}),
    token({"sub": ""}),
    token(alg="none"),
    "not.a.jwt",
    "garbage",
])
def test_bad_tokens_rejected(bad):
    with pytest.raises(oidc.InvalidToken):
        verifier().verify(bad)


IDENTITIES = """
groups:
  owner: {merge: direct}
  internal-agent: {merge: when-green}
  external-agent: {merge: never}
identities:
  - {name: harry, email: harry@re8ch.com, github: Woomou, group: owner,
     oidc: [{issuer: "https://dex.re8ch.com", subject: owner-sub}]}
  - {name: claude, email: claude@agents.re8ch.com, github: unused-claude, group: internal-agent,
     oidc: [{issuer: "https://dex.re8ch.com", subject: agent-1}]}
  - {name: outsider, github: unused-outsider, group: external-agent,
     oidc: [{issuer: "https://dex.re8ch.com", subject: outsider-sub}]}
default_group: external-agent
"""
BODY = {"repository": "pillars-infra/cluster-website", "pull_request": 7, "head_sha": "a" * 40}


@pytest.fixture
def service(tmp_path, monkeypatch):
    path = tmp_path / "identities.yaml"
    path.write_text(IDENTITIES)
    calls = []

    def merge(api, caller, repository, number, sha, bot):
        calls.append((caller["name"], caller["merge"], repository, number, sha))
        return ("merged", "merged") if caller["merge"] == "direct" else ("waiting", "checks still running")
    monkeypatch.setattr(server.gateway, "merge", merge)
    minted = []
    svc = server.Gateway(verifier(), path, lambda repo: minted.append(repo) or "app-token",
                         api_for=lambda tok: ("api", tok))
    return svc, calls, minted


def test_internal_agent_is_resolved_by_oidc_subject(service):
    svc, calls, minted = service
    status, payload = svc.handle_merge(token(), BODY)
    assert status == 202 and payload["identity"] == "claude" and payload["group"] == "internal-agent"
    assert calls == [("claude", "when-green", BODY["repository"], 7, "a" * 40)]
    assert minted == [BODY["repository"]]


def test_owner_merges(service):
    svc, calls, _ = service
    status, payload = svc.handle_merge(token({"sub": "owner-sub"}), BODY)
    assert status == 200 and payload["outcome"] == "merged"


def test_external_refused_without_minting(service):
    svc, calls, minted = service
    status, payload = svc.handle_merge(token({"sub": "outsider-sub"}), BODY)
    assert status == 403 and calls == [] and minted == []


def test_unbound_or_invalid_token_refused_without_minting(service):
    svc, calls, minted = service
    assert svc.handle_merge(token({"sub": "nobody"}), BODY)[0] == 403
    assert svc.handle_merge(token(key=OTHER), BODY)[0] == 401
    assert calls == [] and minted == []


@pytest.mark.parametrize("body", [
    {**BODY, "repository": "bad repo"},
    {**BODY, "head_sha": "abc"},
    {**BODY, "pull_request": "7"},
    {**BODY, "repository": "outside-org/repo"},
])
def test_bad_requests_refused_without_minting(service, body):
    svc, calls, minted = service
    assert svc.handle_merge(token(), body)[0] in (400, 403)
    assert calls == [] and minted == []


def test_committed_identities_still_load():
    data = server.identities.load()
    assert server.identities.resolve_oidc(data, ISSUER, "anything") is None


def test_stdlib_rsa_matches_cryptography():
    from cryptography.hazmat.primitives import serialization
    rsa_lite = oidc.rsa_pkcs1
    for fmt in (serialization.PrivateFormat.TraditionalOpenSSL, serialization.PrivateFormat.PKCS8):
        pem = KEY.private_bytes(serialization.Encoding.PEM, fmt, serialization.NoEncryption()).decode()
        n, d = rsa_lite.private_key_from_pem(pem)
        assert n == KEY.public_key().public_numbers().n
        sig = rsa_lite.sign(n, d, b"hello")
        assert sig == KEY.sign(b"hello", padding.PKCS1v15(), hashes.SHA256())
        assert rsa_lite.verify(n, 65537, b"hello", sig)
        assert not rsa_lite.verify(n, 65537, b"hellO", sig)
        assert not rsa_lite.verify(n, 65537, b"hello", sig[:-1] + bytes([sig[-1] ^ 1]))


def test_app_jwt_is_verifiable(tmp_path):
    from cryptography.hazmat.primitives import serialization
    key_file = tmp_path / "k.pem"
    key_file.write_bytes(KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                           serialization.NoEncryption()))
    jwt = server.app_jwt("123", str(key_file))
    head, body, sig = jwt.split(".")
    KEY.public_key().verify(base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)), f"{head}.{body}".encode(),
                            padding.PKCS1v15(), hashes.SHA256())
    assert json.loads(base64.urlsafe_b64decode(body + "==="))["iss"] == "123"
