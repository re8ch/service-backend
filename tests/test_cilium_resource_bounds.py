from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
VALUES = ROOT / "clusters/re8ch/components/cilium/values-migration.yaml"
OPERATIONS_VALUES = ROOT / "operations/network/manifests/cilium/values-migration.yaml"


def test_cilium_agent_has_cpu_bounds_and_bounded_hubble_queue():
    values = yaml.safe_load(VALUES.read_text())

    assert values["resources"] == {
        "requests": {"cpu": "500m"},
        "limits": {"cpu": "4"},
    }
    assert values["hubble"]["eventQueueSize"] == "32768"


def test_reviewed_cilium_values_copies_do_not_drift():
    assert VALUES.read_bytes() == OPERATIONS_VALUES.read_bytes()
