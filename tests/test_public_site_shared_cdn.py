import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("shared_cdn", ROOT / "operations/public-sites/shared_cdn.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_shared_shell_urls_are_region_specific_and_immutable():
    shell = MODULE.load()
    rows = MODULE.assets(shell)
    assert len(rows) == 8
    assert {row["region"] for row in rows} == {"global", "china"}
    assert all(shell["release"] in row["url"] for row in rows)
    assert all("/current" not in row["url"] for row in rows)


@pytest.mark.parametrize("floating", ["dist/current", "dist", "dist/navigator/current"])
def test_catalog_validator_rejects_floating_shared_shell_paths(floating):
    catalog = MODULE.yaml.safe_load((ROOT / "inventory/public-sites.yaml").read_text())
    catalog["spec"]["sharedShell"]["components"]["navigator"]["path"] = floating
    validate_spec = importlib.util.spec_from_file_location("public_site_validate", ROOT / "operations/public-sites/validate.py")
    validate = importlib.util.module_from_spec(validate_spec)
    validate_spec.loader.exec_module(validate)
    with pytest.raises(Exception):
        validate.validate(catalog)
