import base64
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "product_navigation", Path(__file__).parents[1] / "operations/github-maintenance/product_navigation.py")
nav = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nav)

POLICY = {"organization": "8iops", "company": "Reachieve LLC",
          "requiredRepositories": ["product-prd"], "fallbackProjectId": "fallback"}


def connection(nodes, more=False, cursor=None):
    return {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}


class Fake:
    def __init__(self, archived=False, enabled=True):
        self.repo = {"id": "repo", "nameWithOwner": "8iops/product-prd",
                     "isArchived": archived, "hasProjectsEnabled": enabled}
        self.issues = [{"id": "issue", "number": 1, "state": "OPEN"}]
        self.memberships = []
        self.links = []
        self.writes = []
        self.ignore_links = False
        self.ignore_memberships = False
        self.readme = ""
        self.project_side = []

    def graphql(self, query, **variables):
        if query == nav.REPOSITORIES:
            return {"organization": {"repositories": connection([self.repo])}}
        if query == nav.ORG_PROJECTS:
            return {"organization": {"projectsV2": connection(self.project_side)}}
        if query == nav.PROJECT_REPOS:
            return {"node": {"repositories": connection([{"id": "repo"}])}}
        if query == nav.ISSUES:
            return {"repository": {"issues": connection(self.issues)}}
        if query == nav.ISSUE_PROJECTS:
            return {"node": {"projectsV2": connection(self.memberships)}}
        if query == nav.REPO_PROJECTS:
            return {"node": {"projectsV2": connection(self.links)}}
        self.writes.append((query, variables))
        if query == nav.ADD and not self.ignore_memberships:
            self.memberships.append({"id": variables["project"], "url": "https://github.com/orgs/8iops/projects/5",
                                     "owner": {"login": "8iops"}})
        if query == nav.LINK and not self.ignore_links:
            self.links.append({"id": variables["project"]})
        return {}

    def call(self, path, method="GET", data=None):
        if path.endswith("/readme"):
            return {"content": base64.b64encode(self.readme.encode()).decode()}
        if method == "PATCH":
            self.writes.append(("setting", data))
            self.repo["hasProjectsEnabled"] = data["has_projects"]
        return {"has_projects": self.repo["hasProjectsEnabled"]}


@pytest.fixture(autouse=True)
def documents(monkeypatch):
    monkeypatch.setattr(nav.time, "sleep", lambda _delay: None)
    monkeypatch.setattr(nav, "check_product_documents", lambda *_: {"identity": "checked"})


def test_scan_is_read_only_and_reports_all_missing_edges():
    fake = Fake()
    result = nav.reconcile(fake, POLICY)
    assert result["gaps"] == [{"repository": "8iops/product-prd", "issue": 1, "kind": "issue-project"}]
    assert not fake.writes


def test_repair_membership_setting_and_link_then_second_run_is_idempotent():
    fake = Fake(enabled=False)
    result = nav.reconcile(fake, POLICY, apply=True)
    assert not result["gaps"]
    assert (result["memberships_added"], result["links_added"], result["projects_enabled"]) == (1, 1, 1)
    fake.writes.clear()
    second = nav.reconcile(fake, POLICY, apply=True)
    assert not second["gaps"]
    assert not fake.writes


def test_existing_project_is_preserved_and_used_even_for_closed_issue():
    fake = Fake()
    fake.issues[0]["state"] = "CLOSED"
    fake.memberships = [{"id": "chosen", "url": "https://github.com/orgs/8iops/projects/3",
                         "owner": {"login": "8iops"}}]
    result = nav.reconcile(fake, POLICY, apply=True)
    assert result["memberships_added"] == 0
    assert fake.links == [{"id": "chosen"}]
    assert len(fake.memberships) == 1


def test_archived_repository_is_never_written_and_gaps_fail_visibly():
    fake = Fake(archived=True)
    assert nav.reconcile(fake, POLICY, apply=True)["gaps"]
    assert not fake.writes


@pytest.mark.parametrize("kind", ["membership", "link"])
def test_successful_mutation_without_actual_readback_is_failure(kind):
    fake = Fake()
    fake.ignore_memberships = kind == "membership"
    fake.ignore_links = kind == "link"
    with pytest.raises(RuntimeError, match="readback"):
        nav.reconcile(fake, POLICY, apply=True)


def test_cross_owner_requires_reviewed_readme_navigation_and_never_links_or_reclassifies():
    fake = Fake()
    url = "https://github.com/users/other/projects/1"
    fake.memberships = [{"id": "external", "url": url, "owner": {"login": "other"}}]
    assert nav.reconcile(fake, POLICY, apply=True)["gaps"][0]["kind"] == "cross-owner-readme-navigation"
    assert not fake.writes
    fake.readme = "[Project](" + url + ")"
    assert not nav.reconcile(fake, POLICY, apply=True)["gaps"]
    assert not fake.writes


def test_missing_required_private_repository_is_not_success():
    fake = Fake()
    with pytest.raises(RuntimeError, match="inaccessible"):
        nav.reconcile(fake, {**POLICY, "requiredRepositories": ["product-assets"]}, apply=True)
    assert not fake.writes


def test_pagination_includes_later_pages():
    calls = []
    def load(cursor):
        calls.append(cursor)
        return connection([2]) if cursor else connection([1], True, "next")
    assert list(nav.pages(load)) == [1, 2]
    assert calls == [None, "next"]


def test_broken_cursor_and_inaccessible_connection_fail_closed():
    with pytest.raises(RuntimeError, match="advance"):
        list(nav.pages(lambda _: connection([], True, "same")))
    with pytest.raises(RuntimeError, match="inaccessible"):
        list(nav.pages(lambda _: None))


def test_project_side_link_restores_disabled_entry_even_without_issues():
    fake = Fake(enabled=False)
    fake.issues = []
    fake.project_side = [{"id": "project", "url": "https://github.com/orgs/8iops/projects/4"}]
    result = nav.reconcile(fake, POLICY, apply=True)
    assert result["projects_enabled"] == 1
    assert fake.repo["hasProjectsEnabled"]
    assert fake.links == [{"id": "project"}]


def test_asset_and_product_contract_rejects_wrong_owner_and_unproven_verified_asset(monkeypatch):
    # Restore the real function from a fresh module: the general reconciliation fixture
    # deliberately isolates repository mutations from document checks.
    module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(module)
    definition = {"organization": "8iops", "company": "Reachieve LLC", "model": "SaaS",
                  "rationale": "rationale.md", "roadmap": "roadmap.md", "ledger": "ledger.md"}
    registry = {"organization": "8iops",
                "productDefinition": "https://github.com/8iops/product-prd/blob/main/product.json",
                "guide": "guide.md", "assets": [{"id": "copy", "status": "draft", "sourcePath": "copy.md"}]}
    import json
    def read(_client, repo, path):
        if path == "product.json":
            return json.dumps(definition)
        if path == "assets/catalog.json":
            return json.dumps(registry)
        return "Reviewed content"
    monkeypatch.setattr(module, "content", read)
    assert module.check_product_documents(None, POLICY)["identity"] == "checked"
    definition["company"] = "Wrong owner"
    with pytest.raises(RuntimeError, match="identity"):
        module.check_product_documents(None, POLICY)
    definition["company"] = "Reachieve LLC"
    registry["assets"][0]["status"] = "verified"
    with pytest.raises(RuntimeError, match="evidence"):
        module.check_product_documents(None, POLICY)


def test_product_repositories_use_product_default_instead_of_technical_fallback():
    fake = Fake()
    result = nav.reconcile(fake, {**POLICY, "repositoryDefaults": {
        "8iops/product-prd": "product-board"}}, apply=True)
    assert result["memberships_added"] == 1
    assert fake.memberships[0]["id"] == "product-board"
    assert fake.links == [{"id": "product-board"}]


def test_embedded_issue_project_page_avoids_per_issue_query_but_does_not_truncate():
    fake = Fake()
    issue = {"id": "issue", "projectsV2": connection([{"id": "first"}], True, "after-first")}
    fake.memberships = [{"id": "second"}]
    assert nav.issue_projects(fake, issue) == [{"id": "first"}, {"id": "second"}]
    assert nav.issue_projects(fake, issue, refresh=True) == [{"id": "second"}]


def test_repository_settings_use_separate_authority():
    fake = Fake(enabled=False)
    class Settings:
        calls = []
        def call(self, path, method="GET", data=None):
            self.calls.append(method)
            fake.repo["hasProjectsEnabled"] = data["has_projects"]
            return {"has_projects": True}
    settings = Settings()
    nav.reconcile(fake, POLICY, apply=True, settings_client=settings)
    assert settings.calls == ["PATCH"]
    assert not any(query == "setting" for query, _ in fake.writes)


def test_readback_tolerates_replication_delay_without_repeating_mutation():
    responses = iter([False, False, True])
    reads = []
    def load():
        reads.append(True)
        return next(responses)
    assert nav.readback(load, bool, "stale", delays=(0, 0))
    assert len(reads) == 3


def test_readback_remains_bounded_when_state_never_converges():
    reads = []
    def load():
        reads.append(True)
        return False
    with pytest.raises(RuntimeError, match="never converged"):
        nav.readback(load, bool, "never converged", delays=(0, 0))
    assert len(reads) == 3


def test_realistic_settings_replication_delay_keeps_separate_writer_and_succeeds():
    fake = Fake(enabled=False)
    original = fake.call
    reads = []
    def stale(path, method="GET", data=None):
        if method == "GET":
            reads.append(True)
            if len(reads) < 3:
                return {"has_projects": False}
        return original(path, method, data)
    fake.call = stale
    class Settings:
        calls = 0
        def call(self, path, method="GET", data=None):
            self.calls += 1
            fake.repo["hasProjectsEnabled"] = True
    settings = Settings()
    result = nav.reconcile(fake, POLICY, apply=True, settings_client=settings)
    assert result["projects_enabled"] == 1
    assert settings.calls == 1
    assert len(reads) == 3


def test_policy_projects_by_number_link_every_repository_and_skip_documents(monkeypatch):
    fake = Fake()
    fake.memberships = [{"id": "p1", "url": "u1", "owner": {"login": "siren-observer"}}]
    fake.repo["nameWithOwner"] = "siren-observer/product-prd"
    fake.project_side = [{"id": "p1", "number": 1, "url": "u1"}, {"id": "p3", "number": 3, "url": "u3"}]
    fake.graphql_project_repos = []
    original = fake.graphql
    def graphql(query, **variables):
        if query == nav.PROJECT_REPOS:
            return {"node": {"repositories": connection([])}}
        return original(query, **variables)
    fake.graphql = graphql
    monkeypatch.setattr(nav, "check_product_documents", lambda *_: pytest.fail("documents checked"))
    policy = {"organization": "siren-observer", "company": "Reachieve LLC",
              "requiredRepositories": ["product-prd"], "fallbackProjectId": 1,
              "linkedProjects": [3], "productDocuments": False}
    result = nav.reconcile(fake, policy, apply=True)
    assert not result["gaps"]
    assert {variables["project"] for query, variables in fake.writes if query == nav.LINK} == {"p1", "p3"}


def test_unknown_policy_project_number_fails_closed():
    fake = Fake()
    policy = {**POLICY, "linkedProjects": [9]}
    with pytest.raises(RuntimeError):
        nav.reconcile(fake, policy)
