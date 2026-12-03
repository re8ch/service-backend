import base64
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import tempfile
import time

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


ROOT = Path(__file__).parents[1]
MODULE = ROOT / "clusters/re8ch/components/ai-operations/github_source_credentials.py"
spec = importlib.util.spec_from_file_location("github_source_credentials", MODULE)
source = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source)


def private_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode() if self.payload is not None else b""


def issuer(opener, clock=lambda: 1_800_000_000):
    return source.GitHubSourceIssuer(
        "1234",
        private_key(),
        {"tenants": {"re8ch": ["re8ch/mobile-device-remote-operations"]}},
        opener=opener,
        clock=clock,
    )


def test_mints_exact_repository_read_only_installation_token():
    requests = []
    expires = datetime.fromtimestamp(1_800_003_000, timezone.utc).isoformat().replace("+00:00", "Z")

    def opener(request, timeout):
        requests.append(request)
        if request.full_url.endswith("/installation"):
            return Response({"id": 55, "app_id": 1234})
        return Response({"token": "test-only-installation-token", "expires_at": expires})

    result = issuer(opener).mint("re8ch", "re8ch/mobile-device-remote-operations", 600)
    assert result["repository"] == "re8ch/mobile-device-remote-operations"
    assert result["expiresAt"] == 1_800_000_600
    assert result["tokenExpiresAt"] == 1_800_003_000
    assert result["installationRef"] == "github-installation://1234/55"
    assert result["grantedPermissions"] == ["contents:read"]
    assert requests[0].full_url.endswith("/repos/re8ch/mobile-device-remote-operations/installation")
    body = json.loads(requests[1].data)
    assert body == {"repositories": ["mobile-device-remote-operations"], "permissions": {"contents": "read"}}
    assert all("test-only-installation-token" not in request.full_url for request in requests)


@pytest.mark.parametrize(
    "tenant,repository",
    [("other", "re8ch/mobile-device-remote-operations"), ("re8ch", "re8ch/other")],
)
def test_denies_cross_tenant_and_cross_repository_before_github(tenant, repository):
    with pytest.raises(PermissionError):
        issuer(lambda *_a, **_k: pytest.fail("GitHub must not be called")).mint(tenant, repository)


@pytest.mark.parametrize("remaining", [30, 3601])
def test_rejects_expired_or_overlong_installation_token(remaining):
    expires = datetime.fromtimestamp(1_800_000_000 + remaining, timezone.utc).isoformat().replace("+00:00", "Z")
    replies = iter([Response({"id": 55, "app_id": 1234}), Response({"token": "test-only", "expires_at": expires})])
    with pytest.raises(PermissionError, match="short-lived"):
        issuer(lambda *_a, **_k: next(replies)).mint("re8ch", "re8ch/mobile-device-remote-operations")


def test_store_projects_token_through_stdin_and_returns_only_opaque_ref(monkeypatch):
    captured = {}

    class Result:
        returncode = 0

    def run(argv, **kwargs):
        captured["argv"] = argv
        captured["manifest"] = json.loads(kwargs["input"])
        return Result()

    monkeypatch.setattr(source.uuid, "uuid4", lambda: type("U", (), {"hex": "b" * 32})())
    store = source.GitHubSourceCredentialStore("credential-broker", runner=run)
    reference = store.put(
        "re8ch", "re8ch/mobile-device-remote-operations", "a" * 40, "runtime-image-build",
        "github-installation://1234/55", ["contents:read"], "test-only-token", 1600, 1000,
    )
    assert reference == "credential://github-source/re8ch/" + "b" * 32
    assert "test-only-token" not in " ".join(captured["argv"])
    assert captured["manifest"]["stringData"] == {"token": "test-only-token"}
    metadata = captured["manifest"]["metadata"]
    assert metadata["labels"]["credentials.re8ch.com/tenant"] == "re8ch"
    assert metadata["annotations"]["credentials.re8ch.com/repository"] == "re8ch/mobile-device-remote-operations"
    assert metadata["annotations"]["credentials.re8ch.com/revision"] == "a" * 40
    assert metadata["annotations"]["credentials.re8ch.com/purpose"] == "runtime-image-build"
    assert metadata["annotations"]["credentials.re8ch.com/granted-permissions"] == "contents:read"


def test_store_denies_cross_tenant_reference_before_secret_read():
    store = source.GitHubSourceCredentialStore(
        "credential-broker",
        runner=lambda *_a, **_k: pytest.fail("must not read another tenant's Secret"),
    )
    with pytest.raises(PermissionError):
        store.get("credential://github-source/other/" + "c" * 32, "re8ch")


def test_audit_is_non_secret_idempotent_and_repository_bound():
    path = Path(tempfile.mkdtemp()) / "audit.db"
    audit = source.SourceCredentialAudit(path)
    ref = "credential://github-source/re8ch/" + "d" * 32
    revision = "a" * 40
    first = audit.record("re8ch", "user-1", "issue", "re8ch/mobile-device-remote-operations", revision, "runtime-image-build", ref, "idem-12345678", int(time.time()) + 600)
    replay = audit.replay("re8ch", "issue", "idem-12345678", "re8ch/mobile-device-remote-operations", revision, "runtime-image-build")
    assert replay["operationId"] == first["operationId"]
    assert replay["idempotentReplay"] is True
    assert "token" not in json.dumps(audit.list("re8ch"))
    with pytest.raises(PermissionError, match="another source plan"):
        audit.replay("re8ch", "issue", "idem-12345678", "re8ch/other", revision, "runtime-image-build")


def test_audit_never_replays_an_expired_source_authorization():
    path = Path(tempfile.mkdtemp()) / "audit.db"
    audit = source.SourceCredentialAudit(path)
    revision = "a" * 40
    audit.record("re8ch", "user-1", "issue", "re8ch/mobile-device-remote-operations", revision,
                 "runtime-image-build", "credential://github-source/re8ch/" + "e" * 32,
                 "idem-expired-1", int(time.time()) - 1)
    with pytest.raises(PermissionError, match="expired"):
        audit.replay("re8ch", "issue", "idem-expired-1", "re8ch/mobile-device-remote-operations",
                     revision, "runtime-image-build")


def test_manifest_declares_policy_and_write_only_app_inputs_without_secret_values():
    documents = [item for item in yaml.safe_load_all((ROOT / "clusters/re8ch/components/ai-operations/platform.yaml").read_text()) if item]
    policy = next(item for item in documents if item["kind"] == "ConfigMap" and item["metadata"]["name"] == "github-source-credential-policy")
    assert json.loads(policy["data"]["policy.json"])["tenants"]["re8ch"] == ["re8ch/mobile-device-remote-operations"]
    deployment = next(item for item in documents if item["kind"] == "Deployment" and item["metadata"]["name"] == "harbor-credential-broker")
    env = {item["name"]: item for item in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["GITHUB_SOURCE_APP_ID"]["valueFrom"]["secretKeyRef"] == {"name": "github-source-app", "key": "app-id"}
    assert env["GITHUB_SOURCE_PRIVATE_KEY"]["valueFrom"]["secretKeyRef"] == {"name": "github-source-app", "key": "private-key"}
    role = next(item for item in documents if item["kind"] == "Role" and item["metadata"]["name"] == "credential-broker")
    assert "delete" in role["rules"][0]["verbs"]
    assert "stringData" not in json.dumps(documents)
