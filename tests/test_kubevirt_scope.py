import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/releases"))
import kubevirt_scope as scope


def test_changed_asset_is_rejected_before_parsing(tmp_path):
    (tmp_path / "kubevirt-operator.yaml").write_bytes(b"not: [yaml")
    with pytest.raises(ValueError, match="unreviewed KubeVirt asset"):
        scope.read_assets(tmp_path)


def test_inventory_drift_fails_even_with_updated_source_digest(tmp_path, monkeypatch):
    for name in scope.LOCK["assets"]:
        raw = b"apiVersion: v1\nkind: Namespace\nmetadata: {name: unexpected}\n"
        (tmp_path / name).write_bytes(raw)
        monkeypatch.setitem(scope.LOCK["assets"], name, scope.digest(raw))
    with pytest.raises(ValueError, match="inventory"):
        scope.read_assets(tmp_path)


def test_placement_and_image_overrides():
    pod = {"containers": [{"image": "upstream:tag", "env": [
        {"name": "VIRT_OPERATOR_IMAGE", "value": "upstream:tag"},
        {"name": "KUBEVIRT_VERSION", "value": scope.LOCK["version"]},
    ]}]}
    deployment = {"spec": {"template": {"spec": pod}}}
    spec = {"configuration": {"developerConfiguration": {"featureGates": []}}}
    scope.constrain(deployment, {"spec": spec})
    operator, = pod["containers"]
    env = {e["name"]: e["value"] for e in operator["env"]}
    assert len(env) == len(operator["env"])
    assert env.pop("KUBEVIRT_VERSION") == scope.LOCK["version"]
    assert len(env) == 11 and env == scope.LOCK["images"]
    assert env["VIRT_OPERATOR_IMAGE"] == operator["image"]
    assert spec["uninstallStrategy"] == "BlockUninstallIfWorkloadsExist"
    assert pod["nodeSelector"]["re8ch.com.node-restriction.kubernetes.io/desktop-pilot"] == "enabled"
    for group in ("infra", "workloads", "synchronizationPlacement"):
        assert spec[group]["nodePlacement"]["nodeSelector"] == pod["nodeSelector"]
    developer = spec["configuration"]["developerConfiguration"]
    assert developer["nodeSelectors"] == pod["nodeSelector"]
    assert developer["useEmulation"] is False


def test_no_mutable_component_images(monkeypatch):
    monkeypatch.setitem(scope.LOCK["images"], "VIRT_HANDLER_IMAGE", "quay.io/kubevirt/virt-handler:latest")
    with pytest.raises(ValueError, match="unexpected KubeVirt image"):
        scope.constrain({}, {})
