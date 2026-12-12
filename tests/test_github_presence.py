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
