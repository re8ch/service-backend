import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).parents[1]
BOOTSTRAP = ROOT / "operations/releases/tenant-platform-bootstrap/agent-session-custody"


def module():
    spec = importlib.util.spec_from_file_location("agent_custody_bootstrap", BOOTSTRAP / "bootstrap_service_credential.py")
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_custody_runtime_read_grants_are_exact_and_never_list_secrets():
    docs = list(yaml.safe_load_all((BOOTSTRAP / "resources.yaml").read_text()))
    assert [d["kind"] for d in docs] == ["Role", "RoleBinding", "Role", "RoleBinding"]
    assert docs[0]["rules"] == [{"apiGroups": ["tenancy.re8ch.com"], "resources": ["tenantserviceinstances"],
                                "resourceNames": json.loads((ROOT / "operations/releases/agent-runtime-metadata-read.json").read_text())["newRules"][0]["resourceNames"], "verbs": ["get"]}]
    assert docs[2]["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                                "resourceNames": ["cube-recovery-secret"], "verbs": ["get"]}]
    for binding in (docs[1], docs[3]):
        assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "tenant-api", "namespace": "tenant-infrastructure"}]


def test_custody_service_credential_is_created_only_through_private_stdin(monkeypatch, capsys):
    value = module()
    monkeypatch.setattr(value.sys, "argv", ["bootstrap", "--apply"])
    monkeypatch.setattr(value.secrets, "token_urlsafe", lambda _: "test-only-service-credential")
    calls = []

    def command(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=b"")

    monkeypatch.setattr(value, "command", command)
    value.main()
    creates = [(a, kw) for a, kw in calls if a[0] == "create"]
    assert len(creates) == 2
    objects = [json.loads(kw["input"]) for _, kw in creates]
    assert [(o["metadata"]["namespace"], o["metadata"]["name"]) for o in objects] == list(value.TARGETS)
    assert all(o["stringData"] == {"token": "test-only-service-credential"} for o in objects)
    assert all("test-only-service-credential" not in str(args) for args, _ in calls)
    assert "test-only-service-credential" not in capsys.readouterr().out


def test_custody_bootstrap_compensates_only_its_own_first_creation(monkeypatch):
    value = module()
    monkeypatch.setattr(value.sys, "argv", ["bootstrap", "--apply"])
    calls = []

    def command(args, **kwargs):
        calls.append(args)
        fail = args[0] == "create" and sum(a[0] == "create" for a in calls) == 2
        return SimpleNamespace(returncode=int(fail), stdout=b"")

    monkeypatch.setattr(value, "command", command)
    with pytest.raises(SystemExit, match="no credential output"):
        value.main()
    assert calls[-1] == ["delete", "secret", "agent-session-custody-service", "-n", "credential-broker"]


def test_auth_gateway_consumes_the_exact_new_service_projection():
    docs = list(yaml.safe_load_all((ROOT / "clusters/re8ch/components/auth/deployments/re8ch-auth-gateway.yaml").read_text()))
    container = docs[0]["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e for e in container["env"]}
    assert env["AGENT_SESSION_CUSTODY_URL"]["value"] == "https://tools.service.re8ch.com/internal/agent-session-custody"
    assert env["AGENT_SESSION_CUSTODY_SERVICE_TOKEN"]["valueFrom"]["secretKeyRef"] == {
        "name": "agent-session-custody-client", "key": "token"}
