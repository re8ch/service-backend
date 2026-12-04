import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import jsonschema
import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


projection = load_module(
    "public_brand_projection",
    ROOT / "operations/public-sites/project_brand_portfolio.py",
)


def catalog():
    return yaml.safe_load((ROOT / "inventory/public-sites.yaml").read_text())


def test_snapshot_is_current_and_schema_valid():
    expected = projection.render()
    snapshot = ROOT / "operations/public-sites/public-brand-portfolio.json"
    assert snapshot.read_text() == expected
    jsonschema.validate(
        json.loads(expected),
        json.loads((ROOT / "schemas/public-brand-portfolio.schema.json").read_text()),
        format_checker=jsonschema.FormatChecker(),
    )


def test_projection_preserves_reviewed_order_and_sorts_deployment_details():
    value = catalog()
    raw = (ROOT / "inventory/public-sites.yaml").read_bytes()
    output = projection.project(value, hashlib.sha256(raw).hexdigest())
    assert [item["id"] for item in output["brands"]] == [
        item["id"] for item in value["spec"]["sites"]
    ]
    assert [item["position"] for item in output["brands"]] == list(
        range(len(output["brands"]))
    )
    for brand in output["brands"]:
        assert brand["deployments"] == sorted(
            brand["deployments"], key=lambda item: (item["region"], item["id"])
        )
        assert all(item["hostnames"] == sorted(item["hostnames"]) for item in brand["deployments"])


def test_missing_lifecycle_is_distinct_from_explicit_active():
    value = catalog()
    explicit = copy.deepcopy(value)
    explicit["spec"]["sites"][0]["lifecycle"] = {"state": "active"}
    default_output = projection.project(value, "0" * 64)
    explicit_output = projection.project(explicit, "0" * 64)
    assert default_output["brands"][0]["lifecycle"] == {
        "state": "active",
        "source": "default",
    }
    assert explicit_output["brands"][0]["lifecycle"] == {
        "state": "active",
        "source": "catalog",
    }


@pytest.mark.parametrize(
    ("state", "products", "footer"),
    [
        ("active", True, True),
        ("preview", True, False),
        ("deprecated", True, False),
        ("retired", False, False),
    ],
)
def test_lifecycle_controls_consumer_visibility(state, products, footer):
    value = catalog()
    value["spec"]["sites"][0]["lifecycle"] = state
    brand = projection.project(value, "0" * 64)["brands"][0]
    assert brand["visibility"] == {"products": products, "footer": footer}


def test_duplicate_display_names_are_rejected():
    value = catalog()
    value["spec"]["sites"][1]["displayName"] = value["spec"]["sites"][0]["displayName"].upper()
    with pytest.raises(AssertionError, match="duplicate display name"):
        projection.project(value, "0" * 64)
