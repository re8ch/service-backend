"""Environment gate planning keeps every non-reviewer control intact."""

import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / "operations/github-environment-gates/gates.py"
SPEC = importlib.util.spec_from_file_location("github_environment_gates", PATH)
gates = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gates)

REPO = {"full_name": "re8ch/service-backend", "default_branch": "main", "archived": False,
        "owner": {"login": "re8ch"}}


def env(name="release-executor-tenant-runtime", reviewers=True, branch_policy=None, timer=None, bypass=False):
    rules = []
    if reviewers:
        rules.append({"type": "required_reviewers", "prevent_self_review": True,
                      "reviewers": [{"type": "User", "reviewer": {"login": "Woomou"}}]})
    if timer:
        rules.append({"type": "wait_timer", "wait_timer": timer})
    if branch_policy:
        rules.append({"type": "branch_policy"})
    return {"name": name, "protection_rules": rules, "deployment_branch_policy": branch_policy,
            "can_admins_bypass": bypass}


class FakeAPI:
    def __init__(self, after):
        self.calls, self.after = [], after

    def request(self, path, method="GET", data=None):
        self.calls.append((method, path, data))
        return self.after if method == "GET" else {}


def test_policy_declares_no_human_reviewers():
    assert gates.load_policy()["humanReviewers"] == "none"


def test_plan_actions():
    custom = {"protected_branches": False, "custom_branch_policies": True}
    assert gates.plan_environment(REPO, env(reviewers=False), set())["action"] == "ok"
    assert gates.plan_environment(REPO, env(branch_policy=custom), set())["action"] == "remove-reviewers"
    assert gates.plan_environment(REPO, env(), set())["action"] == "remove-reviewers+ref"
    keep = {"re8ch/service-backend:release-executor-tenant-runtime"}
    assert gates.plan_environment(REPO, env(), keep)["action"] == "keep"


def test_update_preserves_timer_bypass_and_ref_policy():
    custom = {"protected_branches": False, "custom_branch_policies": True}
    body = gates.update_body(env(branch_policy=custom, timer=5, bypass=False), restrict_ref=False)
    assert body == {"wait_timer": 5, "prevent_self_review": True, "reviewers": None,
                    "deployment_branch_policy": custom, "can_admins_bypass": False}


def test_apply_restricts_unscoped_environment_to_default_branch():
    custom = {"protected_branches": False, "custom_branch_policies": True}
    after = env(reviewers=False, branch_policy=custom)
    api = FakeAPI(after)
    entry = gates.plan_environment(REPO, env(), set())
    gates.apply_environment(api, REPO, env(), entry)
    methods = [(m, p) for m, p, _ in api.calls]
    assert methods[0] == ("PUT", "/repos/re8ch/service-backend/environments/release-executor-tenant-runtime")
    assert api.calls[0][2]["deployment_branch_policy"] == custom
    assert api.calls[1] == ("POST", "/repos/re8ch/service-backend/environments/release-executor-tenant-runtime/deployment-branch-policies",
                            {"name": "main", "type": "branch"})
    assert entry["readback"]["protection_rules"] == ["branch_policy"]


def test_apply_fails_closed_when_reviewers_survive():
    custom = {"protected_branches": False, "custom_branch_policies": True}
    api = FakeAPI(env(branch_policy=custom))
    entry = gates.plan_environment(REPO, env(branch_policy=custom), set())
    with pytest.raises(RuntimeError, match="still present"):
        gates.apply_environment(api, REPO, env(branch_policy=custom), entry)
