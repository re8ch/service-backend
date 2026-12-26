import datetime
import hashlib
import http.client
import importlib
import json
from pathlib import Path
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "clusters/re8ch/components/ai-operations"))
    return importlib.import_module("eighti_invocation")


def request(g, tool="tool://8iops/agent-directory"):
    binding, scope = g.READS[tool]
    return {"subject": "00000000-0000-0000-0000-000000000001", "subjectToken": "fixture-user",
            "activeOrgRef": "8iops", "audience": g.AUDIENCE, "toolRef": tool,
            "bindingRef": binding, "scopes": [scope], "maxTtlSeconds": 300}


def test_no_listener_by_default(gateway, monkeypatch):
    monkeypatch.delenv("EIGHTI_INVOCATION_TLS_DIR", raising=False)
    monkeypatch.setattr(gateway, "TLSServer", lambda *_: pytest.fail("listener started"))
    gateway.start(None)


def test_installation_identity(gateway, monkeypatch):
    fields = ("issuer", "organization", "installation", "accountUID")
    identity = dict(zip(fields, gateway.INSTALLATION))
    identity["serviceSubject"] = "svc:" + hashlib.sha256(
        json.dumps(gateway.INSTALLATION, separators=(",", ":")).encode()).hexdigest()

    class Connection:
        status = 200

        def __init__(self, host, timeout):
            assert host == "auth-origin.re8ch.com" and timeout <= 6

        def request(self, method, path, body, headers):
            assert (method, path, body) == ("POST", "/internal/v1/installation/identity", b"")
            assert headers["Authorization"] == "Bearer fixture.projected.token"

        def getresponse(self):
            return self

        def read(self, size):
            return json.dumps(identity).encode()[:size]

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    gateway.verify_installation("Bearer fixture.projected.token")
    for field in identity:
        original, identity[field] = identity[field], "other"
        with pytest.raises(PermissionError):
            gateway.verify_installation("Bearer fixture.projected.token")
        identity[field] = original
    for Connection.status in [302, 403]:
        with pytest.raises(PermissionError):
            gateway.verify_installation("Bearer fixture.projected.token")


def certificate(directory):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=2))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    (directory / "tls.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / "tls.key").write_bytes(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return key


def test_tls_read_invocations(gateway, tmp_path, monkeypatch):
    source = importlib.import_module("invocation_token_issuer")
    certificate(tmp_path)
    # Only the owning identity, active organization and live binding authorities are simulated.
    signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ring = type("Keys", (), {"load": lambda self: ("test", {"test": signer})})()
    issuer = source.Issuer(issuer="https://tools.service.re8ch.com/invocation", key_ring=ring,
                           identity_user_url="user", identity_contexts_url="contexts",
                           binding_authority_url="binding", binding_authority_token="fixture")
    active = "8iops"
    authorized = True
    workload = True

    def dependency(url, **kwargs):
        if url in ("user", "contexts"):
            assert kwargs["headers"]["Authorization"] == "Bearer fixture-user"
        if url == "user":
            return {"id": request(gateway)["subject"]}
        if url == "contexts":
            return [{"tenant_ref": active, "is_active": True}]
        assert url == "binding"
        binding = kwargs["body"]["p_binding_ref"]
        if not authorized:
            return []
        tool, scope = next((k, s) for k, (b, s) in gateway.READS.items() if b == binding)
        return [{"binding_ref": binding, "tool_ref": tool, "active_org_ref": "8iops", "owner_org_ref": "8iops",
                 "provider_audience": gateway.AUDIENCE, "allowed_scopes": [scope], "max_ttl_seconds": 300}]

    def verify(header):
        if not workload or header != "Bearer projected":
            raise PermissionError

    monkeypatch.setattr(source, "_json_request", dependency)
    monkeypatch.setattr(gateway, "verify_installation", verify)
    server = gateway.TLSServer(("127.0.0.1", 0), tmp_path, lambda: issuer)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()

    def call(payload, path="/v1/invocation-tokens", extra=None):
        ctx = ssl.create_default_context(cafile=str(tmp_path / "tls.crt"))
        client = http.client.HTTPSConnection("localhost", server.server_port, context=ctx, timeout=4)
        try:
            client.request("POST", path, json.dumps(payload), {"Content-Type": "application/json",
                "Authorization": "Bearer projected", **(extra or {})})
            response = client.getresponse()
            raw = response.read()
            assert b"fixture-user" not in raw and b"projected" not in raw
            if response.status == 200:
                assert set(json.loads(raw)) == {"accessToken", "expiresIn", "scopes"}
            return response.status
        finally:
            client.close()

    try:
        for tool in gateway.READS:
            assert call(request(gateway, tool)) == 200
        # A second certificate replaces both mounted files. Only the new
        # certificate is trusted by the next client, without a server restart.
        certificate(tmp_path)
        payload = request(gateway)
        assert call(payload) == 200
        assert call(payload, "/v1/resolve-supabase") == 404
        assert call(payload, extra={"X-Tenant-Service-Token": "unused"}) == 403
        assert call(dict(payload, extra=True)) == 400
        for key, value in {"subject": "other", "activeOrgRef": "re8ch", "audience": "other", "bindingRef": "other",
                           "toolRef": "tool://8iops/write", "scopes": ["agents.write"], "maxTtlSeconds": 301}.items():
            assert call({**payload, key: value}) == 403
        active = "other"
        assert call(payload) == 403
        active, authorized = "8iops", False
        assert call(payload) in (403, 503)
        authorized, workload = True, False
        assert call(payload) == 403
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def test_consumer_binding_is_not_an_invocation_grant(gateway, monkeypatch):
    from unittest.mock import Mock
    issuer = Mock()
    pin = {"tenant": "buyer", "tool": "tool://8iops/agent-directory", "binding": "toolbind_"+"a"*32}
    req = dict(request(gateway), activeOrgRef="buyer", bindingRef=pin["binding"])
    for rows in ([], [pin, pin], [dict(pin, tenant="admin")],
                 [dict(pin, binding=gateway.READS[pin["tool"]][0])]):
        monkeypatch.setenv("EIGHTI_CONSUMER_READ_BINDINGS", json.dumps(rows))
        with pytest.raises(PermissionError):
            gateway.delegated_read(issuer, req)
    monkeypatch.setenv("EIGHTI_CONSUMER_READ_BINDINGS", json.dumps([pin]))
    for changes in ({"activeOrgRef": "other"}, {"toolRef": "tool://8iops/tool-catalog"},
                    {"bindingRef": gateway.READS[pin["tool"]][0]}, {"scopes": ["agents.write"]}):
        with pytest.raises(PermissionError):
            gateway.delegated_read(issuer, dict(req, **changes))
    issuer.issue.assert_not_called()
    claims = dict(sub=req["subject"], active_org_ref="buyer", owner_org_ref="8iops",
                  aud=gateway.AUDIENCE, tool_ref=pin["tool"], binding_ref=pin["binding"], scopes=req["scopes"])
    result = dict(expiresIn=30, accessToken="fixture", scopes=req["scopes"], claims=claims)
    for changes in ({"active_org_ref": "other"}, {"owner_org_ref": "buyer"}, {"binding_ref": "other"}):
        issuer.issue.return_value = dict(result, claims=dict(claims, **changes))
        with pytest.raises(PermissionError):
            gateway.delegated_read(issuer, req)
    issuer.issue.return_value = result
    assert gateway.delegated_read(issuer, req)["accessToken"] == "fixture"
