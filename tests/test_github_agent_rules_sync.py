"""Agent rules sync edits only its marked block and stays idempotent."""

import importlib.util
import base64
import copy
import json
from pathlib import Path
import urllib.parse

import pytest

PATH = Path(__file__).resolve().parents[1] / "operations/github-agent-rules/sync.py"
SPEC = importlib.util.spec_from_file_location("github_agent_rules_sync", PATH)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)

RULES = sync.RULES.read_text(encoding="utf-8")


def f(text):
    return {"type": "file", "text": text, "sha": "x"}


def test_missing_files_get_agents_block_and_claude_import():
    changes = sync.desired({"AGENTS.md": None, "CLAUDE.md": None}, RULES)
    assert sync.BEGIN in changes["AGENTS.md"] and RULES.strip() in changes["AGENTS.md"]
    assert changes["CLAUDE.md"] == "@AGENTS.md\n"


def test_existing_agents_keeps_its_content_and_is_idempotent():
    original = "# Repo rules\n\n- keep this\n"
    first = sync.desired({"AGENTS.md": f(original), "CLAUDE.md": f("@AGENTS.md\n")}, RULES)
    assert list(first) == ["AGENTS.md"]
    assert first["AGENTS.md"].startswith(original.rstrip("\n"))
    assert sync.desired({"AGENTS.md": f(first["AGENTS.md"]), "CLAUDE.md": f("@AGENTS.md\n")}, RULES) == {}


def test_stale_block_is_replaced_not_duplicated():
    stale = "# R\n\n" + sync.wrapped("old rule") + "\n## Tail\n"
    new = sync.upsert(stale, RULES)
    assert new.count(sync.END) == 1 and "old rule" not in new and "## Tail" in new


def test_claude_without_import_gets_block_and_symlinks_are_left_alone():
    changes = sync.desired({"AGENTS.md": {"type": "other", "text": "", "sha": None},
                            "CLAUDE.md": f("# Claude\n")}, RULES)
    assert list(changes) == ["CLAUDE.md"] and sync.BEGIN in changes["CLAUDE.md"]


def test_service_backend_agents_carries_current_block():
    text = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_text(encoding="utf-8")
    assert sync.upsert(text, RULES) == text


class RulesAPI:
    """Stateful REST-shaped test double; no network or App credentials."""
    def __init__(self):
        self.repo = {"full_name": "re8ch/example", "default_branch": "main",
                     "owner": {"login": "re8ch"}, "archived": False, "fork": False}
        self.base_sha = "a" * 40
        self.branches = {"main": self.base_sha}
        self.files = {"main": {"AGENTS.md": "# Local instructions\n"}}
        self.files[self.base_sha] = copy.deepcopy(self.files["main"])
        self.issues, self.pulls, self.writes = [], [], []
        self.ref_error = None
        self.compare = {"files": [], "commits": []}
        self.legacy_files = ["AGENTS.md", "CLAUDE.md"]
        self.file_status = "modified"
        self.previous_filename = None
        self.reviews = []
        self.pr_error = None

    def pages(self, path, key=None):
        if path == "/installation/repositories":
            return [self.repo]
        if "/issues?" in path:
            creator = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)["creator"][0]
            return [issue for issue in self.issues if issue.get("user", {}).get("login") == creator]
        if path.endswith("/files"):
            return [{"filename": name, "status": self.file_status, "previous_filename": self.previous_filename}
                    for name in self.legacy_files]
        if path.endswith("/reviews"):
            return self.reviews
        raise AssertionError(path)

    def request(self, path, *, method="GET", data=None):
        url = urllib.parse.urlsplit(path)
        route, query = urllib.parse.unquote(url.path), urllib.parse.parse_qs(url.query)
        if route == "/repos/" + self.repo["full_name"]:
            return self.repo
        if method != "GET":
            self.writes.append((method, route, copy.deepcopy(data)))
        if "/contents/" in route:
            name = route.split("/contents/", 1)[1]
            if method == "PUT":
                branch = data["branch"]
                self.files[branch][name] = base64.b64decode(data["content"]).decode()
                self.branches[branch] = str(len(self.writes)).zfill(40)
                return {}
            content = self.files.get(query["ref"][0], {}).get(name)
            if content is None:
                raise sync.rollout.HTTPError(404, "Not Found")
            return {"type": "file", "content": base64.b64encode(content.encode()).decode(), "sha": "blob"}
        if "/git/ref/heads/" in route:
            branch = route.split("/git/ref/heads/", 1)[1]
            if branch == "main" and self.ref_error:
                raise self.ref_error
            if branch not in self.branches:
                raise sync.rollout.HTTPError(404, "Not Found")
            return {"object": {"sha": self.branches[branch]}}
        if route.endswith("/git/refs") and method == "POST":
            branch = data["ref"].removeprefix("refs/heads/")
            self.branches[branch] = data["sha"]
            self.files[branch] = copy.deepcopy(self.files["main"])
            return {}
        if "/compare/" in route:
            for pr in self.pulls:
                if route.endswith("..." + pr["head"]["sha"]):
                    return {"merge_base_commit": {"sha": pr["base"]["sha"]}}
            return self.compare
        if route.endswith("/issues") and method == "POST":
            issue = {**data, "number": 101, "state": "open", "user": {"login": sync.CONTEXT_BOT_LOGIN},
                     "html_url": "https://github.com/re8ch/example/issues/101"}
            self.issues.append(issue)
            return issue
        if route.endswith("/comments"):
            return {"id": 1}
        if "/issues/" in route and route.rsplit("/", 1)[-1].isdigit():
            return next(issue for issue in self.issues if issue["number"] == int(route.rsplit("/", 1)[-1]))
        if route.endswith("/pulls"):
            if method == "GET":
                branch = query["head"][0].split(":", 1)[1]
                return [p for p in self.pulls if p["head"]["ref"] == branch and p["state"] == "open"]
            if self.pr_error:
                raise self.pr_error
            branch = data["head"]
            pr = {**data, "number": len(self.pulls) + 1, "state": "open",
                  "user": {"login": sync.BOT_LOGIN},
                  "base": {"sha": self.base_sha, "ref": "main", "repo": {"full_name": self.repo["full_name"]}},
                  "head": {"ref": branch, "sha": self.branches[branch], "repo": {"full_name": self.repo["full_name"]}},
                  "html_url": "https://github.com/re8ch/example/pull/" + str(len(self.pulls) + 1)}
            self.pulls.append(pr)
            self.files[pr["head"]["sha"]] = copy.deepcopy(self.files[branch])
            return pr
        if "/pulls/" in route:
            pr = next(p for p in self.pulls if p["number"] == int(route.rsplit("/", 1)[-1]))
            if method == "PATCH":
                pr.update(data)
            return pr
        raise AssertionError((method, route))

    def reconcile_context(self, repository, number, project):
        return {"verified": True, "project": project or {
            "id": "fixture-project", "number": 7, "owner": "re8ch",
            "title": "Existing Project", "url": "https://github.com/orgs/re8ch/projects/7"}}

    def legacy(self):
        self.files["old-base"] = copy.deepcopy(self.files["main"])
        self.files["legacy-head"] = {**self.files["main"], **sync.desired(
            {"AGENTS.md": f(self.files["main"]["AGENTS.md"]), "CLAUDE.md": None}, RULES)}
        self.branches[sync.BRANCH] = "legacy-head"
        self.pulls.append({"number": 9, "title": sync.TITLE, "state": "open", "user": {"login": sync.BOT_LOGIN},
                           "base": {"sha": "old-base", "ref": "main", "repo": {"full_name": self.repo["full_name"]}},
                           "head": {"ref": sync.BRANCH, "sha": "legacy-head",
                           "repo": {"full_name": self.repo["full_name"]}}, "html_url": "https://github.com/re8ch/example/pull/9"})


def test_plan_never_creates_context_or_repository_objects():
    api = RulesAPI()
    result = sync.sync_repo(api, api.repo, RULES, False)
    assert result["action"] == "update" and api.writes == []


def test_apply_and_retry_reuse_real_issue_and_issue_numbered_pr_without_reset():
    api = RulesAPI()
    first = sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    writes = len(api.writes)
    second = sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert first["issue"] == second["issue"] and first["pr"] == second["pr"]
    assert len(api.issues) == len(api.pulls) == 1 and len(api.writes) == writes
    pr = api.pulls[0]
    assert "101" in pr["head"]["ref"] and "Closes #101" in pr["body"]
    assert all(not data.get("force") for _, _, data in api.writes)
    # Adoption is read from main, never inferred from the open proposal.
    api.files["main"] = copy.deepcopy(api.files[pr["head"]["ref"]])
    assert sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)["action"] == "current"


def test_declared_governance_project_is_used_in_issue_and_pr():
    api = RulesAPI()
    project = {"class": "governance", "label": "project:governance", "title": "Governance", "url": "https://github.com/orgs/re8ch/projects/4"}
    api.files["main"]["governance/context.json"] = json.dumps({"requirementProjects": [project]})
    sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert api.issues[0]["labels"] == [project["label"]]
    assert project["url"] in api.issues[0]["body"] and project["url"] in api.pulls[0]["body"]


def test_legacy_replacement_closes_first_and_preserves_old_branch():
    api = RulesAPI()
    api.legacy()
    result = sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    close = next(i for i, (method, path, data) in enumerate(api.writes) if path.endswith("/pulls/9") and data.get("state") == "closed")
    create = next(i for i, (method, path, data) in enumerate(api.writes) if path.endswith("/pulls") and method == "POST")
    assert close < create and api.branches[sync.BRANCH] == "legacy-head"
    assert result["superseded"].endswith("/9")
    assert len([p for p in api.pulls if p["state"] == "open"]) == 1


@pytest.mark.parametrize("fault", ["unrelated-file", "unmanaged-instructions", "human-author"])
def test_unrelated_legacy_work_is_never_closed_or_promoted(fault):
    api = RulesAPI()
    api.legacy()
    if fault == "unrelated-file":
        api.legacy_files.append("src/app.py")
    elif fault == "unmanaged-instructions":
        api.files["legacy-head"]["AGENTS.md"] += "\nUnreviewed local instruction\n"
    else:
        api.pulls[0]["user"]["login"] = "another-user"
    with pytest.raises(RuntimeError):
        sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert api.writes == [] and api.pulls[0]["state"] == "open"


def test_unknown_occupied_branch_is_not_force_reset_or_proposed():
    api = RulesAPI()
    marker = "<!-- re8ch:agent-rules:" + sync.hashlib.sha256(RULES.encode()).hexdigest()[:16] + " -->"
    api.issues = [{"number": 101, "state": "open", "body": marker, "html_url": "issue",
                   "user": {"login": sync.CONTEXT_BOT_LOGIN}}]
    api.branches["codex/101-agent-operating-rules"] = "unknown"
    api.compare = {"files": [{"filename": "src/app.py"}], "commits": [{"author": None}]}
    with pytest.raises(RuntimeError, match="occupied"):
        sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert api.writes == [] and api.pulls == []


def test_ambiguous_project_is_not_replaced_with_an_exemption():
    api = RulesAPI()
    api.files["main"]["governance/context.json"] = json.dumps({"requirementProjects": [{"class": "runtime"}, {"class": "commerce"}]})
    with pytest.raises(RuntimeError, match="ambiguous"):
        sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert api.writes == []


@pytest.mark.parametrize("message,action", [("Git Repository is empty.", "empty"), ("Ref update conflict", "error")])
def test_only_confirmed_empty_repository_409_is_classified_empty(monkeypatch, message, action):
    api = RulesAPI()
    api.ref_error = sync.rollout.HTTPError(409, message)
    monkeypatch.setattr(sync.rollout, "Client", lambda *a: api)
    result = sync.run({"re8ch": "test-fixture"}, ["re8ch"], RULES, True, 0)
    assert result[0]["action"] == action and api.writes == []


def test_missing_context_owner_never_creates_repository_objects():
    api = RulesAPI()
    with pytest.raises(RuntimeError, match="context binding"):
        sync.sync_repo(api, api.repo, RULES, True)
    assert api.writes == []


def test_collaboration_creates_issues_and_delivery_only_publishes_files_and_prs():
    api, context = RulesAPI(), RulesAPI()
    sync.sync_repo(api, api.repo, RULES, True, context_api=context, context_reconcile=context.reconcile_context)
    assert len(context.issues) == 1 and api.issues == []
    assert all(path.endswith("/issues") for _, path, _ in context.writes)
    assert not any(path.endswith("/issues") for _, path, _ in api.writes)


@pytest.mark.parametrize("label", ["hold", "do-not-merge"])
def test_held_matching_issue_cannot_be_bypassed_with_a_new_branch_or_pr(label):
    api = RulesAPI()
    issue = sync.rule_issue(api, api.repo["full_name"], RULES, None)
    issue["labels"] = [{"name": label}]
    api.writes.clear()
    with pytest.raises(RuntimeError, match="held"):
        sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert api.writes == [] and set(api.branches) == {"main"} and api.pulls == []


@pytest.mark.parametrize("fault", ["base-ref", "base-repository", "rename", "hold", "review"])
def test_legacy_review_and_repository_boundaries_are_preserved(fault):
    api = RulesAPI()
    api.legacy()
    if fault == "base-ref":
        api.pulls[0]["base"]["ref"] = "maintenance"
    elif fault == "base-repository":
        api.pulls[0]["base"]["repo"]["full_name"] = "different/repository"
    elif fault == "rename":
        api.file_status, api.previous_filename = "renamed", "README.md"
    elif fault == "hold":
        api.pulls[0]["labels"] = [{"name": "do-not-merge"}]
    else:
        api.reviews = [{"state": "CHANGES_REQUESTED", "user": {"id": 10}},
                       {"state": "COMMENTED", "user": {"id": 10}}]
    with pytest.raises(RuntimeError):
        sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert api.writes == [] and api.pulls[0]["state"] == "open"


def test_owner_pr_body_notes_survive_idempotent_retry():
    api = RulesAPI()
    sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    api.pulls[0]["body"] += "\n\nOwner review note."
    sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert api.pulls[0]["body"].endswith("Owner review note.")


def test_definitively_rejected_replacement_restores_unchanged_legacy_proposal():
    api = RulesAPI()
    api.legacy()
    api.pr_error = sync.rollout.HTTPError(403, "Publication denied")
    with pytest.raises(sync.rollout.HTTPError):
        sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=api.reconcile_context)
    assert api.pulls[0]["state"] == "open" and len(api.pulls) == 1
    assert api.branches[sync.BRANCH] == "legacy-head"


def test_unverified_native_context_prevents_branch_or_pr_publication():
    api = RulesAPI()
    with pytest.raises(RuntimeError, match="has not been verified"):
        sync.sync_repo(api, api.repo, RULES, True, context_api=api, context_reconcile=lambda *a: {"verified": False})
    assert set(api.branches) == {"main"} and api.pulls == []


def test_graphql_http_failure_after_issue_creation_is_recorded_not_fleet_fatal(monkeypatch):
    api = RulesAPI()
    monkeypatch.setattr(sync.rollout, "Client", lambda *a: api)
    def denied(*args):
        raise sync.urllib.error.HTTPError("https://api.github.com/graphql", 403, "Denied", {}, None)
    monkeypatch.setattr(sync, "reconcile_rule_context", denied)
    result = sync.run({"re8ch": "fixture"}, ["re8ch"], RULES, True, 0, context_tokens={"re8ch": "fixture"})
    assert result[0]["action"] == "error" and "HTTPError" in result[0]["error"]
    assert len(api.issues) == 1 and api.pulls == []


def test_context_tokens_keep_existing_context_owner_permissions_bounded(monkeypatch, tmp_path, capsys):
    key = tmp_path / "synthetic-key"
    key.write_text("test fixture only")
    calls = []
    class AppAPI:
        def pages(self, path):
            return [{"id": 1, "target_type": "Organization", "account": {"login": "re8ch"}}]
        def request(self, path, *, method="GET", data=None):
            if path == "/app":
                return {"slug": "re8ch-enterprise-collaboration"}
            calls.append((method, path, data))
            return {"token": "synthetic-context-value", "permissions": {"issues": "write", "organization_projects": "write", "metadata": "read"}}
    monkeypatch.setattr(sync.rollout, "app_jwt", lambda *a: "synthetic-app-value")
    monkeypatch.setattr(sync.rollout, "Client", lambda *a: AppAPI())
    tokens = sync.context_owner_tokens("fixture-app", str(key))
    assert list(tokens) == ["re8ch"]
    assert calls == [("POST", "/app/installations/1/access_tokens", {"permissions": {"issues": "write", "organization_projects": "write"}})]
    assert "::add-mask::" in capsys.readouterr().out


def test_empty_repository_is_skipped_not_an_error(monkeypatch):
    """Retain the independently merged empty-repository acceptance case."""
    class EmptyAPI:
        def pages(self, path, key=None):
            return [{"full_name": "re8ch/empty", "owner": {"login": "re8ch"}, "archived": False,
                     "fork": False, "size": 0, "pushed_at": "2026-12-01T00:00:00Z", "default_branch": "main"}]
    def boom(api, repo, rules, apply, **kwargs):
        raise sync.rollout.HTTPError(409, '{"message":"Git Repository is empty."}')
    monkeypatch.setattr(sync, "sync_repo", boom)
    monkeypatch.setattr(sync.rollout, "Client", lambda *args: EmptyAPI())
    assert sync.run({"re8ch": "fixture"}, ["re8ch"], RULES, True, 0) == [
        {"repo": "re8ch/empty", "action": "empty"}]
