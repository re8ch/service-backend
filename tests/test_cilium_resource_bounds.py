from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
VALUES = ROOT / "clusters/re8ch/components/cilium/values-migration.yaml"
OPERATIONS_VALUES = ROOT / "operations/network/manifests/cilium/values-migration.yaml"
R640_NODE_CONFIG = ROOT / "clusters/re8ch/components/cilium/r640-policy-update-budget.yaml"


def test_cilium_agent_bounds_identity_and_xds_churn():
    values = yaml.safe_load(VALUES.read_text())

    assert values["resources"] == {
        "requests": {"cpu": "500m"},
        "limits": {"cpu": "4"},
    }
    assert values["labels"] == r"!batch\.kubernetes\.io/job-name$ !job-name$"
    assert values["envoy"]["xdsMode"] == "split"
    assert "eventQueueSize" not in values["hubble"]


def test_r640_has_node_local_hubble_queue_capacity():
    node_config = yaml.safe_load(R640_NODE_CONFIG.read_text())

    assert node_config["spec"]["nodeSelector"]["matchLabels"] == {
        "kubernetes.io/hostname": "r640"
    }
    assert node_config["spec"]["defaults"]["hubble-event-queue-size"] == "32768"


def test_reviewed_cilium_values_copies_do_not_drift():
    assert VALUES.read_bytes() == OPERATIONS_VALUES.read_bytes()
