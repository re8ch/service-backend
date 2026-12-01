import copy
import importlib.util
import json
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_SITE_IDS = {
    "aesthete",
    "anycam",
    "anysiteonearth",
    "compocv",
    "ledger",
    "phonaid",
    "pillars-cloud",
    "re8ch",
    "siren",
    "strata-silica",
}


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validator = load_module("public_site_validator", ROOT / "operations/public-sites/validate.py")
quality = load_module("public_site_quality", ROOT / "operations/public-sites/quality.py")


def catalog():
    return yaml.safe_load((ROOT / "inventory/public-sites.yaml").read_text())


def test_public_site_catalog_is_valid():
    validator.validate(catalog())


def test_public_site_catalog_contains_the_complete_dual_region_portfolio():
    sites = catalog()["spec"]["sites"]
    assert {site["id"] for site in sites} == EXPECTED_SITE_IDS
    assert all({deployment["region"] for deployment in site["deployments"]} == {"global", "china"}
               for site in sites)
    assert sum(len(site["deployments"]) for site in sites) == 20


def test_primary_hostname_must_be_declared():
    changed = copy.deepcopy(catalog())
    changed["spec"]["sites"][0]["deployments"][0]["hostnames"] = ["other.example.com"]
    with pytest.raises(AssertionError, match="primary URL host"):
        validator.validate(changed)


def test_origins_are_isolated_by_deployment():
    changed = copy.deepcopy(catalog())
    re8ch = next(site for site in changed["spec"]["sites"] if site["id"] == "re8ch")
    global_origin = re8ch["deployments"][0]["origin"]
    re8ch["deployments"][1]["origin"] = global_origin
    with pytest.raises(AssertionError, match="isolated origin reused"):
        validator.validate(changed)


def test_static_delivery_uses_direct_or_compiled_artifacts_and_native_publishers():
    deployments = [
        deployment
        for site in catalog()["spec"]["sites"]
        for deployment in site["deployments"]
    ]
    assert {item["build"]["mode"] for item in deployments} <= {"direct", "compiled"}
    assert {item["publish"]["tool"] for item in deployments} == {
        "cloudflare-wrangler", "tencent-cos-api",
    }
    assert all(item["publish"]["replace"] is True for item in deployments)


def test_publisher_must_match_the_origin_provider():
    changed = copy.deepcopy(catalog())
    re8ch = next(site for site in changed["spec"]["sites"] if site["id"] == "re8ch")
    re8ch["deployments"][1]["publish"]["tool"] = "cloudflare-wrangler"
    with pytest.raises(AssertionError, match="does not match origin"):
        validator.validate(changed)


def test_headlamp_snapshot_is_current():
    output = yaml.safe_load((ROOT / "platform/headlamp/public-site-governance.yaml").read_text())
    payload = json.loads(output["data"]["governance.json"])
    re8ch = next(site for site in payload["sites"] if site["id"] == "re8ch")
    assert {item["id"]: item["status"] for item in re8ch["deployments"]} == {
        "global": "healthy",
        "china": "healthy",
    }
    compocv = next(site for site in payload["sites"] if site["id"] == "compocv")
    assert {item["id"]: item["status"] for item in compocv["deployments"]} == {
        "global": "declared-but-missing",
        "china": "healthy",
    }
    aesthete = next(site for site in payload["sites"] if site["id"] == "aesthete")
    assert {item["id"]: item["status"] for item in aesthete["deployments"]} == {
        "global": "declared-but-missing",
        "china": "healthy",
    }


def test_quality_matrix_contains_all_catalog_deployments():
    spec = catalog()["spec"]
    rows = quality.matrix(spec)
    expected = {
        (site["id"], deployment["id"])
        for site in spec["sites"]
        for deployment in site["deployments"]
    }
    assert {(row["site"], row["deployment"]) for row in rows} == expected
