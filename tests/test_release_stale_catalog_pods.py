from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
SOURCE = ROOT / "clusters/re8ch/components/ops/release-stale-catalog-pods.yaml"
STALE = {
    "re8ch-catalog-runtime-6555c5fffb-8gtlc",
    "re8ch-catalog-runtime-7885c67bf5-s7dlt",
}


def test_recovery_can_only_delete_the_two_observed_stale_pods():
    objects = [item for item in yaml.safe_load_all(SOURCE.read_text()) if item]
    role = next(item for item in objects if item["kind"] == "Role")
    assert role["rules"] == [{
        "apiGroups": [""],
        "resources": ["pods"],
        "resourceNames": sorted(STALE),
        "verbs": ["get", "delete"],
    }]

    job = next(item for item in objects if item["kind"] == "Job")
    pod_spec = job["spec"]["template"]["spec"]
    assert pod_spec["serviceAccountName"] == "release-stale-catalog-pods"
    assert pod_spec["nodeSelector"] == {"kubernetes.io/hostname": "r640"}
    container = pod_spec["containers"][0]
    assert container["image"].endswith("@sha256:59bafa07ff3a6d4b417e7633ddb9d79a9606ca98bf64bac080b3e65748669250")
    assert set(container["args"]) >= STALE | {"--force", "--grace-period=0", "--wait=true"}


def test_recovery_does_not_authorize_volume_or_workload_deletion():
    text = SOURCE.read_text()
    assert "persistentvolumeclaim" not in text.lower()
    assert "deployments" not in text.lower()
    assert "volumeattachments" not in text.lower()
