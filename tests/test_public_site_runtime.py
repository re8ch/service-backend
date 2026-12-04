import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("public_site_runtime", ROOT / "operations/public-sites/runtime.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_plan_is_generated_from_all_reviewed_deployments():
    spec = MODULE.load_catalog()
    rows = MODULE.matrix(spec)
    assert len(rows) == 20
    assert {(row["site"], row["deployment"]) for row in rows} == {
        (site["id"], deployment["id"])
        for site in spec["sites"]
        for deployment in site["deployments"]
    }


def test_origin_receipt_binds_catalog_authority_revision_and_digest():
    spec = MODULE.load_catalog()
    _, deployment, _ = MODULE.select(spec, "anycam", "china")
    receipt = {
        "schemaVersion": 1,
        "site": "anycam",
        "deployment": "china",
        "status": "verified",
        "origin": deployment["origin"],
        "revision": "a" * 40,
        "artifactDigest": "sha256:" + "b" * 64,
        "entrypoint": {"path": "index.html", "sha256": "c" * 64},
        "verifiedAt": "2026-12-02T00:00:00Z",
    }
    result = MODULE.validate_origin_receipt(spec, "anycam", "china", receipt)
    assert result["layer"] == "origin"
    assert result["origin"] == deployment["origin"]


@pytest.mark.parametrize("mutation", ["origin", "revision", "artifactDigest", "entrypoint"])
def test_origin_receipt_rejects_unbound_evidence(mutation):
    spec = MODULE.load_catalog()
    _, deployment, _ = MODULE.select(spec, "anycam", "china")
    receipt = {
        "schemaVersion": 1,
        "site": "anycam",
        "deployment": "china",
        "status": "verified",
        "origin": deployment["origin"],
        "revision": "a" * 40,
        "artifactDigest": "sha256:" + "b" * 64,
        "entrypoint": {"path": "index.html", "sha256": "c" * 64},
    }
    replacements = {
        "origin": {"provider": "other", "resource": "wrong"},
        "revision": "short",
        "artifactDigest": "latest",
        "entrypoint": {"path": "index.html", "sha256": "short"},
    }
    receipt[mutation] = replacements[mutation]
    with pytest.raises(ValueError):
        MODULE.validate_origin_receipt(spec, "anycam", "china", receipt)
