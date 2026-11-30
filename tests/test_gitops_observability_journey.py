import importlib.util
import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "operations/gitops-observability-journey/journey.py"
SPEC = importlib.util.spec_from_file_location("gitops_observability_journey", SOURCE)
journey = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = journey
SPEC.loader.exec_module(journey)


def profile():
    return journey.load_profile()


def test_reviewed_profile_is_exact_and_schema_valid():
    value = profile()["spec"]
    assert value["authority"]["writer"] == "bounded-cloud-ssa"
    assert value["authority"]["repository"] == "siren-observer/observability-gitops"
    assert value["target"] == {"clusterRef": "re8ch", "namespace": "observability-system"}
    assert value["status"]["phases"] == ["accepted", "applied", "healthy"]
    assert value["rollback"] == {"target": "previous-healthy", "repeatFunctionalProbe": True}


def statuses(operation="op_forward", digest="sha256:new"):
    receipt = {"source": "cluster", "clusterRef": "re8ch", "operationId": operation,
               "observedDigest": digest, "bindingDigest": "sha256:binding", "observedAt": 42}
    return [{"phase": "accepted"}, {"phase": "applied"}, {"phase": "healthy", "receipt": receipt}]


def test_status_requires_ordered_runtime_phases_and_bound_receipt():
    evidence = journey.verify_stream(profile(), statuses(), "op_forward", "sha256:new")
    assert evidence["phases"] == ["accepted", "applied", "healthy"]
    wrong = statuses()
    wrong[-1]["receipt"]["clusterRef"] = "wrong"
    with pytest.raises(journey.JourneyError, match="target cluster"):
        journey.verify_stream(profile(), wrong, "op_forward", "sha256:new")
    with pytest.raises(journey.JourneyError, match="ordered phases"):
        journey.verify_stream(profile(), [statuses()[0], statuses()[-1]], "op_forward", "sha256:new")


class FakeMCP:
    instances = []

    def __init__(self, *_args):
        pass

    def call(self, method, params):
        if method == "tools/list":
            return {"tools": [{"name": "tenant-api-backend_service_instance_list"}]}
        assert params["name"] == "tenant-api-backend_service_instance_list"
        return {"structuredContent": {"instances": self.instances}}


def ready_instance(ref="service://sandbox/grafana-app"):
    return {"resourceRef": ref, "spec": {"serviceClass": "observability.grafana.v1"},
            "status": {"phase": "Ready"}}


def test_functional_probe_uses_tenant_read_and_fails_on_ambiguity(monkeypatch):
    monkeypatch.setattr(journey, "load_mcp_class", lambda: FakeMCP)
    FakeMCP.instances = [ready_instance()]
    result = journey.functional_probe(profile(), mcp_url="https://example.test/mcp", token="token", tenant="sandbox")
    assert result["status"] == "passed"
    assert result["resourceRef"] == "service://sandbox/grafana-app"
    FakeMCP.instances = [ready_instance(), ready_instance("service://sandbox/other")]
    with pytest.raises(journey.JourneyError, match="exactly one"):
        journey.functional_probe(profile(), mcp_url="https://example.test/mcp", token="token", tenant="sandbox")


def test_full_evidence_repeats_probe_after_previous_healthy_rollback(monkeypatch):
    streams = {
        "op_forward": statuses(),
        "op_rollback": statuses("op_rollback", "sha256:old"),
    }
    monkeypatch.setattr(journey, "status_stream", lambda _binary, operation: streams[operation])
    probes = []
    monkeypatch.setattr(journey, "functional_probe", lambda *_args, **_kwargs: probes.append(1) or {
        "status": "passed", "probe": "tenant-mcp/service_instance_list/observability.grafana.v1",
        "tenantRef": "sandbox", "resourceRef": "service://sandbox/grafana-app", "observedAt": 43,
    })
    monkeypatch.setenv("TENANT_ACCESS_TOKEN", "secret")
    monkeypatch.setenv("TENANT_REF", "sandbox")
    args = type("Args", (), {"profile": journey.PROFILE_PATH, "gitops_bin": "/gitops",
                              "operation": "op_forward", "digest": "sha256:new",
                              "rollback_operation": "op_rollback", "previous_healthy_digest": "sha256:old",
                              "mcp_url": "https://example.test/mcp"})
    value = journey.run(args)
    assert len(probes) == 2
    assert value["forward"]["digest"] == "sha256:new"
    assert value["rollback"]["digest"] == "sha256:old"
    assert "secret" not in json.dumps(value)
