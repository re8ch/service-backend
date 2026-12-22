import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "product_installation", Path(__file__).parents[1] / "operations/github-maintenance/check_product_installation.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def installation():
    return {"account": {"login": "8iops"}, "repository_selection": "all",
            "permissions": {"contents": "write", "issues": "write", "organization_projects": "admin", "administration": "write"}}


def test_admin_project_grant_satisfies_bounded_write_request():
    module.validate_installation(installation())


@pytest.mark.parametrize("change", ["selection", "owner", "permission"])
def test_incomplete_coverage_and_insufficient_grants_fail_closed(change):
    record = installation()
    if change == "selection":
        record["repository_selection"] = "selected"
    elif change == "owner":
        record["account"]["login"] = "other"
    else:
        record["permissions"]["contents"] = "read"
    with pytest.raises(RuntimeError):
        module.validate_installation(record)


def test_settings_authority_does_not_need_code_or_issue_writes():
    record = {"account": {"login": "8iops"}, "repository_selection": "all",
              "permissions": {"administration": "write"}}
    module.validate_installation(record, "settings")
    with pytest.raises(RuntimeError):
        module.validate_installation(record, "navigation")


def test_siren_organization_is_checked_against_its_own_installation():
    record = installation()
    record["account"]["login"] = "siren-observer"
    module.validate_installation(record, organization="siren-observer")
    with pytest.raises(RuntimeError):
        module.validate_installation(record)
