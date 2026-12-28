from pathlib import Path
import json
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/releases"))
import kubevirt_initial as kv
import platform_root_initial as initial


def test_fixed_inventory_and_lifecycle():
    assert set(kv.PROFILES) <= initial.CREATE_ONLY_PROFILES
    for profile in kv.PROFILES:
        assert initial.EXACT_APPROVALS[profile] == "issue://re8ch/service-backend/6065"
        spec = initial.contract(profile)["spec"]
        assert spec["authorization"]["forceConflictObjects"] == []
        assert spec["authorization"]["allowClusterScoped"] == (profile != kv.INSTALL)
        assert not spec["lifecycle"]["prune"]
        assert not spec["lifecycle"]["deletionAllowlist"]
    assert [s["name"] for s in initial.contract(kv.OPERATOR)["spec"]["lifecycle"]["stages"]] == [
        "cluster-rbac", "runtime", "health-acceptance"]
    docs = kv.objects(kv.OPERATOR)
    assert len(docs) == 6
    assert not any("aggregationRule" in d or any("aggregate-to-" in k for k in d["metadata"].get("labels", {}))
                   for d in docs)
    for binding in [d for d in docs if d["kind"].endswith("Binding")]:
        assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "kubevirt-operator", "namespace": "kubevirt"}]
    pod = docs[-1]["spec"]["template"]["spec"]
    selector = pod["nodeSelector"]
    assert selector[kv.PILOT] == "enabled"
    env = {e["name"]: e["value"] for e in pod["containers"][0]["env"] if e["name"].endswith("_IMAGE")}
    assert len(env) == 11 and all("@sha256:" in img for img in env.values())
    assert env["VIRT_OPERATOR_IMAGE"] == pod["containers"][0]["image"]
    spec = kv.objects(kv.INSTALL)[0]["spec"]
    for field in ("infra", "workloads", "synchronizationPlacement"):
        assert spec[field]["nodePlacement"]["nodeSelector"] == selector
    config = spec["configuration"]["developerConfiguration"]
    assert config["nodeSelectors"] == selector and config["useEmulation"] is False


def fake(items):
    def command(args):
        assert args[:2] == ["kubectl", "get"]
        return SimpleNamespace(stdout=json.dumps({"items": items}))
    return SimpleNamespace(command=command)


def test_exact_window_and_unique_node(tmp_path):
    node = {"metadata": {"uid": "uid", "labels": {kv.PILOT: "enabled", "kubernetes.io/os": "linux",
                                                "kubernetes.io/arch": "amd64"}},
            "spec": {}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
    with pytest.raises(ValueError, match="window"):
        kv.dependencies(None, kv.FOUNDATION, "wrong", tmp_path, None, None)
    with pytest.raises(ValueError, match="exactly one"):
        kv.pilot(fake([node, node]))
    assert kv.dependencies(fake([node]), kv.FOUNDATION, kv.WINDOW, tmp_path, None, None) == {"nodeUID": "uid"}
    with pytest.raises(FileNotFoundError):
        kv.dependencies(fake([node]), kv.OPERATOR, kv.WINDOW, tmp_path, None, None)
    node["spec"]["unschedulable"] = True
    with pytest.raises(ValueError, match="unavailable"):
        kv.pilot(fake([node]))


def test_prebound_operator_rejected():
    binding = {"metadata": {"namespace": "other"}, "roleRef": {"kind": "ClusterRole", "name": "kubevirt-operator"}}
    with pytest.raises(ValueError, match="already referenced"):
        kv.reject_existing_authority(fake([binding]))
    binding["roleRef"]["name"] = "other"
    binding["subjects"] = [{"kind": "ServiceAccount", "name": "kubevirt-operator", "namespace": "kubevirt"}]
    with pytest.raises(ValueError, match="already bound"):
        kv.reject_existing_authority(fake([binding]))
