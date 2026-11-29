import importlib.util
import json
from copy import deepcopy
from pathlib import Path

import jsonschema
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gitops_intent_plan", ROOT / "operations/gitops-intent/plan.py")
plan_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(plan_module)

COMMIT = "a" * 40
REQUEST = {
    "apiVersion": "delivery.re8ch.com/gitops-plan-request/v1alpha1",
    "service": "api-conformance-runner",
    "environment": "sandbox",
    "source": {"repository": "re8ch/service-backend", "commit": COMMIT},
}
CONFIGMAP = b"""apiVersion: v1
kind: ConfigMap
metadata:
  name: api-conformance-runner-projection-contract
  namespace: api-conformance-runners
data:
  authority: flux-system-policy-boundary
"""


def schemas():
    for name in ("gitops-plan-request.schema.json", "gitops-plan-result.schema.json"):
        value = json.loads((ROOT / "schemas" / name).read_text())
        jsonschema.Draft202012Validator.check_schema(value)


def test_plan_is_deterministic_read_only_and_schema_valid():
    schemas()
    first = plan_module.build_plan(REQUEST, rendered=CONFIGMAP)
    second = plan_module.build_plan(deepcopy(REQUEST), rendered=CONFIGMAP)
    assert first == second
    assert first["planId"] == "pln_" + first["planDigest"].removeprefix("sha256:")[:24]
    assert first["target"] == {"clusterRef": "re8ch", "namespace": "api-conformance-runners"}
    assert first["compatibility"] == {"status": "compatible", "renderer": "kustomize",
                                      "deliveryBoundary": "cloud-ssa-release-contract"}
    assert first["mutatesRuntime"] is False
    assert "Runtime changes: no (plan only)" in plan_module.human(first)


@pytest.mark.parametrize(
    ("service", "environment", "message"),
    [("missing", "sandbox", "unknown service"),
     ("api-conformance-runner", "production", "unknown environment")],
)
def test_unknown_target_fails_closed(service, environment, message):
    request = deepcopy(REQUEST)
    request.update(service=service, environment=environment)
    with pytest.raises(ValueError, match=message):
        plan_module.build_plan(request, rendered=CONFIGMAP)


def contract_for(tmp_path, monkeypatch, *, resource, name, cluster="re8ch"):
    contract = yaml.safe_load((ROOT / "contracts/releases/api-conformance-runner-projection.yaml").read_text())
    contract["spec"]["target"]["cluster"] = cluster
    contract["spec"]["authorization"]["resources"] = [resource]
    contract["spec"]["authorization"]["objectNames"] = [name]
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(contract))
    monkeypatch.setattr(plan_module, "safe_repo_path", lambda *_args, **_kwargs: path)
    return contract


def test_missing_cluster_has_no_default(tmp_path, monkeypatch):
    contract_for(tmp_path, monkeypatch, resource="core/ConfigMap",
                 name="api-conformance-runner-projection-contract", cluster=None)
    with pytest.raises(ValueError, match="explicit target cluster"):
        plan_module.build_plan(REQUEST, rendered=CONFIGMAP)


def test_secret_payload_is_rejected(tmp_path, monkeypatch):
    contract_for(tmp_path, monkeypatch, resource="core/Secret", name="credential")
    rendered = b"apiVersion: v1\nkind: Secret\nmetadata: {name: credential, namespace: api-conformance-runners}\nstringData: {token: no}\n"
    with pytest.raises(ValueError, match="Secret payloads are forbidden"):
        plan_module.build_plan(REQUEST, rendered=rendered)


def test_undeclared_object_is_rejected():
    rendered = CONFIGMAP.replace(b"api-conformance-runner-projection-contract", b"not-reviewed")
    with pytest.raises(ValueError, match="undeclared object"):
        plan_module.build_plan(REQUEST, rendered=rendered)


def test_mutable_image_is_rejected(tmp_path, monkeypatch):
    contract_for(tmp_path, monkeypatch, resource="apps/Deployment", name="runner")
    rendered = b"""apiVersion: apps/v1
kind: Deployment
metadata: {name: runner, namespace: api-conformance-runners}
spec:
  selector: {matchLabels: {app: runner}}
  template:
    metadata: {labels: {app: runner}}
    spec:
      containers: [{name: runner, image: example.com/runner:latest}]
"""
    with pytest.raises(ValueError, match="mutable image"):
        plan_module.build_plan(REQUEST, rendered=rendered)
