"""Fail-closed tests for the agent merge broker."""

import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / "operations/github-agent-merge/broker.py"
SPEC = importlib.util.spec_from_file_location("github_agent_merge_broker", PATH)
broker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(broker)

REPO = "pillars-infra/cluster-website"
BOT = "re8ch-enterprise-delivery[bot]"


class FakeAPI:
    def __init__(self):
        self.posts = []
        self.puts = []
        self.files = [{"filename": "README.md", "status": "modified"}]
        self.pr = {
            "changed_files": 1,
            "number": 7, "draft": False, "state": "open", "title": "Fix thing",
            "created_at": "2026-12-11T00:00:00Z", "labels": [],
            "base": {"ref": "main", "sha": "base"},
            "head": {"sha": "abc", "ref": "claude/fix-thing", "repo": {"full_name": REPO}},
            "user": {"login": "Woomou"}, "mergeable_state": "clean",
        }
        self.commits = [{"commit": {"verification": {"verified": True}}}]
        self.suites = [
            {"app": {"slug": "github-actions"}, "status": "completed"},
            {"app": {"slug": "re8ch-enterprise-governance"}, "status": "queued"},
        ]
        self.runs = [{"name": "test", "status": "completed", "conclusion": "success"},
                     {"name": "lint", "status": "completed", "conclusion": "skipped"}]
        self.statuses = []
        self.reviews = []
        self.merge_result = {"merged": True}
        self.rules = []
        self.classic_reviews = None  # None means "Branch not protected" (404)

    def pages(self, path):
        if path == "/installation/repositories":
            return [{"full_name": REPO, "owner": {"login": "pillars-infra"},
                     "default_branch": "main", "archived": False, "disabled": False}]
        if path.endswith("pulls?state=open"):
            return [self.pr]
        if path.endswith("/files"):
            return self.files
        if path.endswith("/commits"):
            return self.commits
        if path.endswith("/reviews"):
            return self.reviews
        raise AssertionError(path)

    def get(self, path):
        if "/rules/branches/" in path:
            if isinstance(self.rules, Exception):
                raise self.rules
            return self.rules
        if path.endswith("/protection/required_pull_request_reviews"):
            if self.classic_reviews is None:
                raise RuntimeError("GitHub API GET failed: gh: Branch not protected (HTTP 404)")
            if isinstance(self.classic_reviews, Exception):
                raise self.classic_reviews
            return self.classic_reviews
        if "/check-suites" in path:
            return {"check_suites": self.suites}
        if "/check-runs" in path:
            return {"total_count": len(self.runs), "check_runs": self.runs}
        if path.endswith("/status"):
            return {"statuses": self.statuses}
        if path.endswith("/pulls/7"):
            return self.pr
        raise AssertionError(path)

    def request(self, path, *, method="GET", data=None):
        if method == "POST":
            self.posts.append((path, data))
            return {}
        if method == "PUT":
            self.puts.append((path, data))
            return self.merge_result if path.endswith("/merge") else {}
        raise AssertionError((method, path))

    @property
    def approvals(self):
        return [d for p, d in self.posts if p.endswith("/reviews")]

    @property
    def merges(self):
        return [d for p, d in self.puts if p.endswith("/merge")]

    @property
    def checks(self):
        return [d for p, d in self.posts if p.endswith("/check-runs")]


def run(api, **kwargs):
    return broker.run(api, "pillars-infra", bot_login=BOT, **kwargs)


def test_green_agent_pr_is_approved_and_merged_at_exact_sha():
    api = FakeAPI()
    assert run(api) == 1
    assert api.approvals[0]["commit_id"] == "abc"
    assert api.merges == [{"sha": "abc", "merge_method": "squash", "commit_title": "Fix thing (#7)"}]
    assert api.checks[0]["conclusion"] == "success"


def test_dry_run_writes_nothing():
    api = FakeAPI()
    assert run(api, dry_run=True) == 0
    assert api.posts == [] and api.puts == []


@pytest.mark.parametrize("mutate", [
    lambda api: api.pr.update(draft=True),
    lambda api: api.pr["head"].update(ref="feature/human"),
    lambda api: api.pr.update(created_at="2026-12-01T00:00:00Z"),
    lambda api: api.pr.update(labels=[{"name": "hold"}]),
    lambda api: api.pr["base"].update(ref="release"),
])
def test_unselected_prs_are_untouched(mutate):
    api = FakeAPI()
    mutate(api)
    assert run(api) == 0
    assert api.posts == [] and api.puts == []


def test_label_opts_in_old_human_branch():
    api = FakeAPI()
    api.pr.update(created_at="2026-01-01T00:00:00Z", labels=[{"name": "automerge"}])
    api.pr["head"]["ref"] = "feature/x"
    assert run(api) == 1


@pytest.mark.parametrize("mutate", [
    lambda api: api.pr["user"].update(login="outsider"),
    lambda api: api.pr["head"].update(repo={"full_name": "fork/cluster-website"}),
    lambda api: api.commits[0]["commit"]["verification"].update(verified=False),
    lambda api: api.reviews.append({"user": {"login": "x"}, "state": "CHANGES_REQUESTED"}),
    lambda api: api.runs.append({"name": "e2e", "status": "completed", "conclusion": "failure"}),
    lambda api: api.statuses.append({"state": "error"}),
])
def test_untrusted_or_failing_pr_is_rejected(mutate):
    api = FakeAPI()
    mutate(api)
    assert run(api) == 0
    assert api.merges == [] and api.approvals == []
    assert api.checks[0]["conclusion"] == "failure"


@pytest.mark.parametrize("mutate", [
    lambda api: api.suites.__setitem__(0, {"app": {"slug": "github-actions"}, "status": "in_progress"}),
    lambda api: api.suites.pop(0),
    lambda api: api.runs.append({"name": "build", "status": "queued", "conclusion": None}),
    lambda api: api.statuses.append({"state": "pending"}),
])
def test_running_ci_waits(mutate):
    api = FakeAPI()
    mutate(api)
    assert run(api) == 0
    assert api.merges == []
    assert api.checks[0]["status"] == "in_progress"


def test_own_previous_failure_does_not_block():
    api = FakeAPI()
    api.runs.append({"name": broker.CHECK_NAME, "status": "completed", "conclusion": "failure"})
    assert run(api) == 1


def test_behind_branch_is_updated_not_merged():
    api = FakeAPI()
    api.pr["mergeable_state"] = "behind"
    assert run(api) == 0
    assert api.merges == []
    assert api.puts[0][0].endswith("/update-branch")


def test_head_change_during_evaluation_aborts():
    api = FakeAPI()
    original = api.get
    api.get = lambda path: {**api.pr, "head": {**api.pr["head"], "sha": "new"}} if path.endswith("/pulls/7") else original(path)
    assert run(api) == 0
    assert api.merges == []


@pytest.mark.parametrize("changed", [
    {"labels": [{"name": "hold"}]},
    {"labels": [{"name": "do-not-merge"}]},
    {"base": {"ref": "other"}},
    {"head": {"sha": "abc", "ref": "codex/changed", "repo": None}},
])
def test_fresh_hold_or_changed_base_or_repository_stops_all_mutations(changed):
    api = FakeAPI()
    get = api.get
    api.get = lambda path: {**api.pr, **changed} if path.endswith("/pulls/7") else get(path)
    assert run(api) == 0
    assert not api.puts and not api.approvals


def test_refused_merge_is_reported_not_counted():
    api = FakeAPI()
    api.merge_result = {"merged": False, "message": "Required status check missing"}
    assert run(api) == 0


def test_existing_approval_on_same_sha_is_not_duplicated():
    api = FakeAPI()
    api.reviews.append({"user": {"login": BOT}, "state": "APPROVED", "commit_id": "abc"})
    assert run(api) == 1
    assert api.approvals == []


def test_delivery_authored_rules_pr_merges_without_forbidden_self_review():
    api = FakeAPI()
    api.pr["user"]["login"] = BOT
    assert run(api) == 1
    assert api.approvals == []
    assert len(api.merges) == 1


def test_delivery_authorship_does_not_bypass_ci_or_required_human_review():
    for failing_ci in (True, False):
        api = FakeAPI()
        api.pr["user"]["login"] = BOT
        if failing_ci:
            api.runs[0]["conclusion"] = "failure"
        else:
            api.rules = [{"type": "pull_request", "parameters": {"required_approving_review_count": 1}}]
        assert run(api) == 0
        assert not api.approvals and not api.merges


def test_one_review_api_failure_does_not_starve_other_prs_or_report_success(capsys):
    api = FakeAPI()
    second = {**api.pr, "number": 8}
    pages, get, request = api.pages, api.get, api.request
    api.pages = lambda path: [api.pr, second] if path.endswith("pulls?state=open") else pages(path)
    api.get = lambda path: second if path.endswith("/pulls/8") else get(path)
    def failing_review(path, *, method="GET", data=None):
        if path.endswith("/pulls/7/reviews") and method == "POST":
            raise RuntimeError("fixture review API refusal")
        return request(path, method=method, data=data)
    api.request = failing_review
    with pytest.raises(RuntimeError, match=r"1 PR API failure.*merged=1"):
        run(api)
    assert len(api.merges) == 1
    assert any(path.endswith("/pulls/8/merge") for path, _ in api.puts)
    assert "fixture review API refusal" in capsys.readouterr().out


def test_wrong_organization_fails_closed():
    with pytest.raises(ValueError):
        broker.run(FakeAPI(), "some-other-org")


@pytest.mark.parametrize("setup, reason", [
    (lambda api: setattr(api, "rules", [{"type": "pull_request",
                                         "parameters": {"required_approving_review_count": 1}}]),
     "branch requires 1 human approval(s)"),
    (lambda api: setattr(api, "classic_reviews", {"required_approving_review_count": 2}),
     "branch requires 2 human approval(s)"),
    (lambda api: setattr(api, "classic_reviews", RuntimeError("gh: Resource not accessible (HTTP 403)")),
     "cannot read the branch review requirement"),
    (lambda api: setattr(api, "rules", RuntimeError("gh: boom (HTTP 403)")),
     "cannot read the branch review requirement"),
])
def test_branches_that_need_human_review_are_left_to_people(setup, reason):
    api = FakeAPI()
    setup(api)
    decision = broker.evaluate(api, {"full_name": REPO, "default_branch": "main"}, api.pr)
    assert decision == ("skip", reason)
    broker.run(api, "pillars-infra", bot_login=BOT)
    assert api.approvals == [] and api.merges == []


def test_zero_approval_ruleset_still_merges():
    api = FakeAPI()
    api.rules = [{"type": "pull_request", "parameters": {"required_approving_review_count": 0}}]
    api.classic_reviews = {"required_approving_review_count": 0}
    assert broker.run(api, "pillars-infra", bot_login=BOT) == 1


def test_every_enterprise_organization_is_allowlisted():
    assert {"pillars-infra", "re8ch", "8iops", "compocv", "expCEO"} <= broker.ALLOWED_ORGS


def test_read_only_policy_identity_enables_delivery_without_granting_it_administration():
    delivery, policy = FakeAPI(), FakeAPI()
    delivery.rules = RuntimeError("Delivery has no administration permission")
    assert run(delivery, policy_api=policy) == 1
    assert delivery.approvals and delivery.merges
    assert not policy.posts and not policy.puts


def test_unreadable_governance_never_falls_back_to_delivery(capsys):
    delivery, policy = FakeAPI(), FakeAPI()
    policy.rules = RuntimeError("policy identity unavailable")
    assert run(delivery, policy_api=policy) == 0
    assert not delivery.approvals and not delivery.merges
    assert "cannot read the branch review requirement" in capsys.readouterr().out


def test_governance_required_human_review_still_blocks():
    delivery, policy = FakeAPI(), FakeAPI()
    policy.classic_reviews = {"required_approving_review_count": 1}
    assert run(delivery, policy_api=policy) == 0
    assert not delivery.approvals and not delivery.merges


@pytest.mark.parametrize("path,method,data", [
    ("/repos/a/b/pulls/1/merge", "PUT", {}),
    ("/repos/a/b/rules/branches/main", "POST", None),
    ("/repos/a/b/rules/branches/main", "GET", {"anything": True}),
    ("/installation/repositories", "GET", None),
    ("/repos/a/b/contents/AGENTS.md", "GET", None),
])
def test_policy_credential_cannot_be_used_outside_read_only_policy_endpoints(path, method, data):
    with pytest.raises(ValueError):
        broker.PolicyGitHub("fixture").request(path, method=method, data=data)


@pytest.mark.parametrize("path", [
    "/repos/a/b/rules/branches/main",
    "/repos/a/b/branches/main/protection/required_pull_request_reviews",
])
def test_policy_client_allows_only_the_expected_reads(monkeypatch, path):
    calls = []
    def read(self, requested, *, method="GET", data=None):
        calls.append((requested, method, data))
        return {"fixture": True}
    monkeypatch.setattr(broker.GitHub, "request", read)
    assert broker.PolicyGitHub("fixture").get(path) == {"fixture": True}
    assert calls == [(path, "GET", None)]


def test_8i_bot_pr_merges_from_any_branch_once_green():
    api = FakeAPI()
    api.pr["user"]["login"] = "courier-of-8i[bot]"
    api.pr["head"]["ref"] = "8i/task-42"
    assert run(api) == 1
    assert len(api.merges) == 1


def test_8i_bot_still_needs_green_ci_and_respects_hold_and_human_review():
    for mutate in ("ci", "hold", "review"):
        api = FakeAPI()
        api.pr["user"]["login"] = "scout-of-8i[bot]"
        api.pr["head"]["ref"] = "8i/task-42"
        if mutate == "ci":
            api.runs[0]["conclusion"] = "failure"
        elif mutate == "hold":
            api.pr["labels"] = [{"name": "hold"}]
        else:
            api.rules = [{"type": "pull_request", "parameters": {"required_approving_review_count": 1}}]
        assert run(api) == 0
        assert not api.merges


def test_unknown_bot_on_foreign_branch_is_untouched():
    api = FakeAPI()
    api.pr["user"]["login"] = "lookalike-of-8i[bot]"
    api.pr["head"]["ref"] = "8i/task-42"
    assert run(api) == 0
    assert not api.merges


@pytest.mark.parametrize("path", [
    "src/AGENTS.md", "agents.md", "Agents.override.md", "MEMORY.md",
    "CLAUDE.md", "a/Claude.local.md", ".github/copilot-instructions.md",
    ".cursor/rules/rule.mdc", ".windsurf/rules/x", "a/.claude/rules/x",
    "Gemini.md", ".github/instructions/agent.instructions.md",
])
def test_broker_accepts_removal_but_not_new_instructions(path):
    api = FakeAPI()
    repo = {"full_name": REPO, "default_branch": "main"}
    api.files = [{"filename": path, "status": "removed"}]
    assert broker.evaluate(api, repo, api.pr)[0] == "merge"
    for status in ("renamed", "added", "modified"):
        api.files[0]["status"] = status
        assert broker.evaluate(api, repo, api.pr)[0] == "reject"


def test_incomplete_or_changed_snapshot_is_not_eligible():
    api = FakeAPI()
    repo = {"full_name": REPO, "default_branch": "main"}
    old = dict(api.pr)
    api.pr["changed_files"] = 2
    assert not broker.navigation_allowed(api, repo, old)
    api.pr["changed_files"] = 1
    api.pr["head"] = dict(api.pr["head"], sha="changed")
    assert not broker.navigation_allowed(api, repo, old)


def test_root_index_must_be_regular_and_exact_links_only():
    import base64
    api = FakeAPI()
    repo = {"full_name": REPO, "default_branch": "main"}
    api.files = [{"filename": "AGENTS.md", "status": "added", "sha": "def"}]
    root = {"path": "AGENTS.md", "mode": "100644", "sha": "def", "size": 200}
    text = ("# Project links\n\n- [Projects](https://github.com/orgs/pillars-infra/projects)\n"
            "- [Project context](https://github.com/orgs/pillars-infra/discussions/12)\n"
            f"- [Migration](https://github.com/{REPO}/issues/8)\n")
    urls = {
        f"/repos/{REPO}/pulls/7": api.pr,
        f"/repos/{REPO}/git/trees/abc": {"tree": [root]},
        f"/repos/{REPO}/git/blobs/def": {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()},
    }
    api.get = urls.__getitem__
    assert broker.navigation_allowed(api, repo, api.pr)
    root["mode"] = "120000"
    assert not broker.navigation_allowed(api, repo, api.pr)
    for bad in (text + "run commands\n", text.replace(REPO, "other/repo"),
                text.replace("github.com", "example.com"), text.replace("Migration", "Instructions"),
                text.replace("/8)", "/8?x=y)"), text + text.splitlines()[-1] + "\n"):
        assert not broker.project_links(bad, repo)


def test_only_existing_plugin_aliases_can_mirror_the_root_blob():
    import base64
    api = FakeAPI()
    name = "8iops/codex-admin-plugins"
    repo = {"full_name": name, "default_branch": "main"}
    api.files = [{"filename": ".devin/rules/re8ch-v3.md", "status": "modified", "sha": "def"}]
    root = {"path": "AGENTS.md", "mode": "100644", "sha": "def", "size": 80}
    text = b"# Project links\n\n- [Projects](https://github.com/orgs/8iops/projects)\n"
    urls = {
        f"/repos/{name}/pulls/7": api.pr,
        f"/repos/{name}/git/trees/abc": {"tree": [root, {"path": ".devin", "mode": "040000", "sha": "one"}]},
        f"/repos/{name}/git/trees/one": {"tree": [{"path": "rules", "mode": "040000", "sha": "two"}]},
        f"/repos/{name}/git/trees/two": {"tree": [dict(root, path="re8ch-v3.md")]},
        f"/repos/{name}/git/blobs/def": {"encoding": "base64", "content": base64.b64encode(text).decode()},
    }
    api.get = urls.__getitem__
    assert broker.navigation_allowed(api, repo, api.pr)
    root["sha"] = "different"
    assert not broker.navigation_allowed(api, repo, api.pr)
    root["sha"] = "def"
    api.files[0]["status"] = "added"
    assert not broker.navigation_allowed(api, repo, api.pr)

def test_default_branch_advance_invalidates_changed_file_review():
    api = FakeAPI()
    repo = {"full_name": REPO, "default_branch": "main"}
    old = dict(api.pr)
    api.pr["base"] = dict(api.pr["base"], sha="advanced")
    assert not broker.navigation_allowed(api, repo, old)
    assert "base changed" in broker.approve_and_merge(api, REPO, old, BOT)
    assert not api.approvals and not api.merges
