"""GitHub presence catalog renders profiles and never overwrites owned files."""

import importlib.util
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "operations/github-presence/sync.py"
SPEC = importlib.util.spec_from_file_location("github_presence", PATH)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)


def repo(name, **kw):
    return {"name": name, "html_url": f"https://github.com/o/{name}", "description": kw.pop("d", ""), **kw}


def test_catalog_loads_and_every_profile_belongs_to_a_declared_org():
    spec = sync.load()
    profiles = {p.stem for p in (sync.HERE / "profiles").glob("*.md")}
    assert profiles <= set(spec["organizations"])
    assert set(spec["communityFiles"]) == set(spec["community"])
    for name in spec["repositories"]:
        assert name.split("/")[0] in spec["organizations"]


def test_profiles_never_mention_the_retired_reconciler():
    for path in list((sync.HERE / "profiles").glob("*.md")) + list((sync.HERE / "community").glob("*.md")):
        assert "flux" not in path.read_text(encoding="utf-8").lower(), path


def test_repository_table_lists_public_active_repositories_only():
    repos = [repo("a", d="x|y", stargazers_count=1), repo("b", private=True), repo("c", archived=True),
             repo("d", fork=True), repo(".github"), repo("e", stargazers_count=5)]
    table = sync.repository_table(repos)
    assert "[e]" in table and "[a]" in table and "x/y" in table
    assert table.index("[e]") < table.index("[a]")
    for hidden in ("[b]", "[c]", "[d]", "[.github]"):
        assert hidden not in table
    assert sync.repository_table([repo("b", private=True)]) == ""


def test_render_profile_is_stable():
    text = sync.render_profile("# Org\n\n<!-- repositories -->\n", [repo("a")])
    assert text == sync.render_profile("# Org\n\n<!-- repositories -->\n", [repo("a")])
    assert sync.REPOSITORIES not in text and text.endswith("\n")


def test_community_files_are_only_seeded():
    files = {"SECURITY.md": "s", "SUPPORT.md": "t"}
    assert sync.community_changes({"SECURITY.md"}, files) == {"SUPPORT.md": "t"}
    assert sync.community_changes(set(files), files) == {}


def test_settings_diff_and_readme_gap():
    assert sync.settings_diff({"description": None, "blog": "x"}, {"description": "d", "blog": "x"},
                              sync.ORG_FIELDS) == {"description": "d"}
    assert sync.readme_gap(None, 600) == "missing"
    assert sync.readme_gap(10, 600) == "thin"
    assert sync.readme_gap(900, 600) is None


def test_undeclared_or_uninstalled_orgs_are_errors():
    spec = {"organizations": {"a": {}}, "repositories": {}, "communityFiles": {}}
    results = sync.run("plan", {"z": "t"}, spec, [])
    assert {r["organization"]: r["error"] for r in results} == {
        "a": "App not installed", "z": "not declared in presence.yaml"}


class FakeApi:
    def __init__(self, repos):
        self.repos, self.calls = repos, []

    def pages(self, path):
        return [{"name": ".github"}]

    def request(self, path, *, method="GET", data=None):
        self.calls.append((method, path, data))
        if path == "/orgs/o":
            return {"name": "O"}
        name = path.removeprefix("/repos/")
        if method == "PATCH":
            self.repos[name].update(data)
        return self.repos.get(name, {})


def test_settings_archives_last_and_leaves_archived_repositories_alone():
    api = FakeApi({"o/stub": {"archived": False, "description": "old"}, "o/done": {"archived": True}})
    spec = {"repositories": {"o/stub": {"archived": True, "description": "x"}, "o/done": {"archived": True, "topics": ["t"]}}}
    result = sync.apply_settings(api, "o", {"name": "O"}, spec)
    assert result["changed"] == ["o/stub:description", "o/stub:archived"]
    assert api.repos["o/stub"]["archived"] is True
    assert not any(path.startswith("/repos/o/done") and method != "GET" for method, path, _ in api.calls)


class FakePagesApi:
    """Pages endpoint that refuses HTTPS until a certificate exists."""

    def __init__(self, site=None, certificate=False):
        self.site, self.certificate, self.calls = site, certificate, []

    def request(self, path, *, method="GET", data=None):
        self.calls.append((method, path, data))
        if method == "GET":
            if self.site is None:
                raise sync.rollout.HTTPError(404, "Not Found")
            return dict(self.site)
        if method == "POST":
            self.site = {"build_type": data["build_type"], "cname": None, "https_enforced": False}
            return self.site
        if "https_enforced" in data and not self.certificate:
            raise sync.rollout.HTTPError(404, "The certificate does not exist yet")
        self.site.update(data)
        return {}


def test_pages_diff_reports_declared_fields_only():
    want = {"cname": "pbedge.org", "build_type": "workflow", "https_enforced": True}
    assert sync.pages_diff(None, want) == want
    assert sync.pages_diff({"cname": "pbedge.org", "build_type": "workflow", "https_enforced": True, "status": "built"}, want) == {}
    assert sync.pages_diff({"cname": None, "build_type": "legacy"}, {"cname": "advfab.org"}) == {"cname": "advfab.org"}


def test_pages_domain_is_set_before_https_and_https_waits_for_the_certificate():
    api = FakePagesApi({"cname": None, "build_type": "workflow", "https_enforced": False})
    changed = sync.apply_pages(api, "o/site", {"cname": "pbedge.org", "build_type": "workflow", "https_enforced": True})
    assert changed == ["pages:cname", "pages:https-pending"]
    assert api.site["cname"] == "pbedge.org" and api.site["https_enforced"] is False
    api.certificate = True
    assert sync.apply_pages(api, "o/site", {"cname": "pbedge.org", "https_enforced": True}) == ["pages:https_enforced"]
    assert sync.apply_pages(api, "o/site", {"cname": "pbedge.org", "https_enforced": True}) == []


def test_pages_site_is_created_and_switched_to_the_workflow_source():
    api = FakePagesApi(None, certificate=True)
    changed = sync.apply_pages(api, "o/site", {"cname": "advfab.org", "build_type": "workflow"})
    assert changed == ["pages:created", "pages:cname"]
    legacy = FakePagesApi({"cname": "advfab.org", "build_type": "legacy"})
    assert sync.apply_pages(legacy, "o/site", {"cname": "advfab.org", "build_type": "workflow"}) == ["pages:build_type"]
    assert legacy.site["build_type"] == "workflow"


def test_declared_pages_use_supported_fields_and_unique_domains():
    spec = sync.load()
    domains = []
    for name, repo in spec["repositories"].items():
        pages = repo.get("pages")
        if not pages:
            continue
        assert set(pages) <= set(sync.PAGES_FIELDS), name
        assert pages.get("build_type", "workflow") in ("workflow", "legacy"), name
        domains.append(pages["cname"])
        assert repo.get("homepage") == f"https://{pages['cname']}/", name
    assert len(domains) == len(set(domains))


def test_localized_profiles_render_to_their_own_readme(tmp_path):
    (tmp_path / "zh").mkdir()
    (tmp_path / "zh" / "org.md").write_text("# 组织\n", encoding="utf-8")
    (tmp_path / "org.md").write_text("# Org\n", encoding="utf-8")
    assert sync.localized_profiles("org", tmp_path) == {"profile/README.zh.md": "# 组织\n"}
    assert sync.localized_profiles("other", tmp_path) == {}


def test_pillars_profile_keeps_customer_badges_in_both_languages():
    spec = sync.load()
    org = spec["organizations"]["pillars-infra"]
    pages = {"profile/README.md": org["profile"], **org["localizedProfiles"]}
    assert set(pages) == {"profile/README.md", "profile/README.zh.md"}
    for path, text in pages.items():
        for badge in ("re8ch-native", "re8ch-usage", "atlantic-native", "atlantic-usage",
                      "re8ch-delivery", "atlantic-delivery"):
            assert f"customer-status%2F{badge}.json" in text, (path, badge)
    # The Chinese page is Simplified Chinese and links back to English only by its label.
    zh = pages["profile/README.zh.md"]
    for traditional in ("叢集", "產品", "客戶", "設定", "驗證", "創生雲"):
        assert traditional not in zh


def test_design_standards_are_managed_files_in_both_languages():
    files = sync.load()["managedFiles"]
    docs = {p.removeprefix("docs/design/") for p in files if p.startswith("docs/design/")}
    for name in ("README", "wiki", "discussions", "website"):
        assert {f"{name}.md", f"{name}.zh-CN.md"} <= docs
        en, zh = files[f"docs/design/{name}.md"], files[f"docs/design/{name}.zh-CN.md"]
        assert en.count("\n## ") == zh.count("\n## "), name  # translations stay section for section
        assert en.count("```mermaid") == zh.count("```mermaid"), name


def test_discussion_forms_match_default_categories_and_schema():
    import yaml
    forms = {p.removeprefix(".github/DISCUSSION_TEMPLATE/"): t for p, t in sync.load()["managedFiles"].items()
             if p.startswith(".github/DISCUSSION_TEMPLATE/")}
    # Default category slugs, so forms apply without creating categories; polls cannot have forms.
    assert set(forms) == {"announcements.yml", "q-a.yml", "ideas.yml", "show-and-tell.yml", "general.yml"}
    for name, text in forms.items():
        form = yaml.safe_load(text)
        assert set(form) <= {"title", "labels", "body"} and form["body"], name
        ids = [b["id"] for b in form["body"] if "id" in b]
        assert len(ids) == len(set(ids)), name
        for block in form["body"]:
            assert block["type"] in {"markdown", "textarea", "input", "dropdown", "checkboxes"}, name
            assert block["type"] == "markdown" or block["attributes"].get("label"), name


def test_managed_files_overwrite_drift_but_community_files_are_seeded():
    class Api:
        def request(self, path, **_):
            if path.endswith("docs/design/wiki.md"):
                return {"type": "file", "sha": "1", "content": sync.base64.b64encode(b"old").decode()}
            raise sync.rollout.HTTPError(404, "Not Found")

    spec = {"managedFiles": {"docs/design/wiki.md": "new", "docs/design/website.md": "w"},
            "communityFiles": {"SUPPORT.md": "s"}}
    changes = sync.desired_content(Api(), "o", {}, [{"name": ".github"}], spec)
    assert changes == {"docs/design/wiki.md": "new", "docs/design/website.md": "w", "SUPPORT.md": "s"}


def test_site_checker_reads_static_html():
    spec = importlib.util.spec_from_file_location("check_site", sync.HERE / "design/check_site.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    good = """<html lang="zh-CN"><head><title>T</title><meta name="description" content="d">
    <meta name="color-scheme" content="light dark">
    <meta name="theme-color" content="#fff" media="(prefers-color-scheme: light)">
    <meta name="theme-color" content="#000" media="(prefers-color-scheme: dark)">
    <link rel="canonical" href="https://x/zh-CN/"><link rel="alternate" hreflang="en" href="/en/">
    <link rel="alternate" hreflang="zh-CN" href="/zh-CN/"><link rel="alternate" hreflang="x-default" href="/en/">
    <meta property="og:title" content="T"><meta property="og:description" content="d">
    <meta property="og:url" content="u"><meta property="og:type" content="website"><meta name="twitter:card" content="summary">
    <script type="application/ld+json">{"@type": "WebPage"}</script></head><body><h1>T</h1></body></html>"""
    assert all(ok for _, ok, _ in check.check_page(good))
    locked = good.replace('<html lang="zh-CN">', '<html lang="en" data-theme-lock="dark">').replace("light dark", "dark")
    failed = {rule for rule, ok, _ in check.check_page(locked) if not ok}
    assert failed == {"color-scheme", "no-theme-lock"}


def test_content_pr_merges_itself_only_where_no_ci_can_report(monkeypatch):
    def api_for(workflows, merge_error=None, mergeable=True):
        calls = []

        class Api:
            def request(self, path, method="GET", data=None):
                calls.append((method, path, data))
                if path.endswith("/actions/workflows?per_page=1"):
                    if workflows is None:
                        raise sync.rollout.HTTPError(403, "Forbidden")
                    return {"total_count": workflows}
                if path.endswith("/pulls/7") and method == "GET":
                    pending = sum(1 for _, p, _ in calls if p.endswith("/pulls/7")) < 2
                    return {"head": {"sha": "abc"}, "mergeable": None if pending else mergeable}
                if path.endswith("/merge"):
                    if merge_error:
                        raise sync.rollout.HTTPError(405, merge_error)
                    return {"merged": True}
                if "/contents/" in path and method == "GET":
                    raise sync.rollout.HTTPError(404, "Not Found")
                if path.startswith("/orgs/"):
                    return [{"name": ".github", "default_branch": "main"}]
                if "/git/ref/heads/" in path:
                    return {"object": {"sha": "base"}}
                if "/pulls?state=open" in path:
                    return [{"number": 7, "html_url": "https://github.com/o/.github/pull/7"}]
                return {}
        return Api(), calls

    spec = {"managedFiles": {"docs/design/wiki.md": "new"}, "communityFiles": {}}
    monkeypatch.setattr(sync.time, "sleep", lambda _: None)
    monkeypatch.setattr(sync, "org_repos", lambda api, login: [{"name": ".github", "default_branch": "main"}])

    api, calls = api_for(0)
    assert sync.apply_content(api, "o", {}, spec)["action"] == "merged"
    assert ("PUT", "/repos/o/.github/pulls/7/merge", {"merge_method": "squash", "sha": "abc"}) in calls

    for workflows in (2, None):
        api, calls = api_for(workflows)
        assert sync.apply_content(api, "o", {}, spec)["action"] == "update"
        assert not any(path.endswith("/merge") for _, path, _ in calls)

    api, _ = api_for(0, merge_error="Review required")
    result = sync.apply_content(api, "o", {}, spec)
    assert result["action"] == "pr-open" and "Review required" in result["reason"]
    assert "(HTTP 405: Review required)" in sync.markdown([result], "content")

    api, calls = api_for(0, mergeable=False)
    assert sync.apply_content(api, "o", {}, spec)["action"] == "pr-open"
    assert not any(path.endswith("/merge") for _, path, _ in calls)


def test_contact_selector_is_bounded_and_idempotent(monkeypatch):
    updates = []
    org = {"email": "old"}
    class API:
        def request(self, path, method="GET", data=None):
            assert path == "/orgs/o"
            if method == "PATCH":
                updates.append(data)
                org.update(data)
            return org
    monkeypatch.setattr(sync.rollout, "Client", lambda *_: API())
    spec = {"organizations": {"o": {"email": "new", "name": "ignore"}}}
    for expected in ["updated", "current"]:
        assert sync.run("settings", {"o": "t"}, spec, ["email:o"])[0]["action"] == expected
    assert updates == [{"email": "new"}]
    import pytest
    for selectors in [["email:o", "o"], ["email:unknown"]]:
        with pytest.raises(ValueError):
            sync.run("settings", {"o": "t"}, spec, selectors)


def test_organization_contact_addresses_are_dedicated():
    orgs = sync.load()["organizations"]
    for login, org in orgs.items():
        assert org["email"] == f"github-{login.lower()}@re8ch.com"


def test_email_selector_requires_readback(monkeypatch):
    class StaleAPI:
        def request(self, path, method="GET", data=None):
            return {"email": "old"}
    monkeypatch.setattr(sync.rollout, "Client", lambda *_: StaleAPI())
    spec = {"organizations": {"o": {"email": "new"}}}
    result = sync.run("settings", {"o": "t"}, spec, ["email:o"])
    assert result[0]["action"] == "error"
    assert "did not read back" in result[0]["error"]
