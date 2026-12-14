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
