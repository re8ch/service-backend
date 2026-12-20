import importlib.util
import json
from pathlib import Path


ROOT = Path(__file__).parents[1]
RULESETS = ROOT / "operations/github-security-governance/rulesets"
SPEC = importlib.util.spec_from_file_location("canary", RULESETS / "canary.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def load(name):
    return json.loads((RULESETS / name).read_text())


def test_canaries_are_evaluate_only_and_have_immutable_check_evidence():
    data = load("canaries.json")
    assert MODULE.validate(data) == []
    assert len(data["canaries"]) == 2
    for canary in data["canaries"]:
        evidence = canary["requiredCheckEvidence"]
        assert len(evidence["headSha"]) == 40
        assert evidence["check"] == "render"
        assert evidence["conclusion"] == "success"
        assert canary["ruleset"]["enforcement"] == "evaluate"
        assert canary["ruleset"]["bypass_actors"] == []


def test_tier_three_inventory_covers_canaries_and_pending_repositories():
    inventory = load("tier-3-inventory.json")
    canaries = load("canaries.json")
    by_repository = {entry["repository"]: entry for entry in inventory["repositories"]}
    assert len(by_repository) == 7
    for canary in canaries["canaries"]:
        assert by_repository[canary["repository"]]["canary"] is True
        assert by_repository[canary["repository"]]["provenChecks"] == ["render"]
    for repository in canaries["pendingAfterCanary"]:
        assert by_repository[repository]["admission"] == "missing"


def test_bypass_inventory_contains_no_personal_user_and_flags_broad_always_modes():
    inventory = load("bypass-inventory.json")
    assert inventory["standingBypassCount"] == len(inventory["entries"])
    assert inventory["personalUserBypassCount"] == 0
    risky = [entry for entry in inventory["entries"] if entry["risk"] == "high"]
    assert {entry["actor"] for entry in risky} == {
        "repository-role:5",
        "enterprise-owner",
    }


def test_navigation_canary_only_evaluates_one_default_branch():
    import re
    import yaml

    rule = load("navigation.json")
    assert rule["enforcement"] == "evaluate"
    assert rule["target"] == "branch" and rule["bypass_actors"] == []
    assert rule["conditions"] == {
        "repository_id": {"repository_ids": [1367237854]},
        "ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []},
    }
    assert [r["type"] for r in rule["rules"]] == ["pull_request", "workflows"]
    source, = rule["rules"][1]["parameters"]["workflows"]
    assert source["repository_id"] == 1367237854
    assert source["ref"] == "refs/heads/main"
    workflow = yaml.safe_load((ROOT / source["path"]).read_text())
    assert workflow["permissions"] == {"contents": "read", "pull-requests": "read"}
    checkout = workflow["jobs"]["navigation"]["steps"][0]["with"]
    assert checkout["repository"] == "re8ch/service-backend"
    assert checkout["persist-credentials"] is False
    assert re.fullmatch("[0-9a-f]{40}", checkout["ref"])


def test_navigation_readback_rejects_unreviewed_authority():
    import runpy
    import pytest

    verify = runpy.run_path(str(RULESETS / "navigation_readback.py"))["verify"]
    actual = dict(load("navigation.json"), id=1, source_type="Organization", source="re8ch")
    assert verify(actual) == 1
    for field, value in (("source", "other"), ("enforcement", "active"),
                         ("conditions", {}), ("rules", []),
                         ("bypass_actors", [{"actor_type": "OrganizationAdmin"}])):
        with pytest.raises(ValueError):
            verify({**actual, field: value})
