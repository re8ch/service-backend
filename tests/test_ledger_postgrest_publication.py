import importlib.util
from pathlib import Path
import sys


ROOT = Path(__file__).parents[1]
MODULE_PATH = ROOT / "operations/releases/verify_ledger_postgrest_publication.py"
SPEC = importlib.util.spec_from_file_location("verify_ledger_postgrest_publication", MODULE_PATH)
VERIFY = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = VERIFY
SPEC.loader.exec_module(VERIFY)


def endpoint_slice(*, endpoints, annotations=None):
    return {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "metadata": {
            "name": "ledger-postgrest-rw-one",
            "labels": {"kubernetes.io/service-name": "ledger-postgrest-rw"},
            "annotations": annotations or {},
        },
        "endpoints": endpoints,
    }


def test_current_publication_has_no_unevidenced_endpoint():
    assert VERIFY.validate_endpoint_slices(VERIFY.documents(VERIFY.DEFAULT_MANIFEST)) == []
    ledger_slices = [
        item
        for item in VERIFY.documents(VERIFY.DEFAULT_MANIFEST)
        if item.get("kind") == "EndpointSlice"
        and item.get("metadata", {}).get("labels", {}).get("kubernetes.io/service-name")
        in VERIFY.SERVICE_NAMES
    ]
    assert ledger_slices == []


def test_combined_or_unevidenced_ready_endpoints_fail_closed():
    combined = endpoint_slice(
        endpoints=[
            {"addresses": ["10.0.0.1"], "conditions": {"ready": True}},
            {"addresses": ["10.0.0.2"], "conditions": {"ready": True}},
        ]
    )
    assert "exactly one endpoint" in " ".join(VERIFY.validate_endpoint_slices([combined]))

    unevidenced = endpoint_slice(
        endpoints=[{"addresses": ["10.0.0.1"], "conditions": {"ready": True}}]
    )
    errors = " ".join(VERIFY.validate_endpoint_slices([unevidenced]))
    assert "health contract" in errors
    assert "Issue comment" in errors
    assert "health-checked-at" in errors
    assert "does not match" in errors


def test_one_independently_evidenced_endpoint_is_accepted():
    item = endpoint_slice(
        endpoints=[{"addresses": ["10.0.0.1"], "conditions": {"ready": True}}],
        annotations={
            "ledger.re8ch.com/health-probe": VERIFY.PROBE_CONTRACT,
            "ledger.re8ch.com/health-evidence": (
                "https://github.com/re8ch/service-backend/issues/3907#issuecomment-123"
            ),
            "ledger.re8ch.com/health-checked-at": "2026-12-02T00:00:00Z",
            "ledger.re8ch.com/health-endpoint": "http://10.0.0.1:3080/ledger",
        },
    )
    assert VERIFY.validate_endpoint_slices([item]) == []
