"""Token identity -> group -> policy, for the agent gateway and merge broker."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gateway = load("agent_gateway", "operations/agent-gateway/gateway.py")
identities = gateway.identities
REPO = "pillars-infra/cluster-website"
SHA = "a" * 40


def test_committed_file_is_valid_and_owner_is_harry():
    data = identities.load()
    harry = identities.resolve(data, "woomou")
    assert harry == {"name": "harry", "email": "harry@re8ch.com", "group": "owner", "merge": "direct"}
    stranger = identities.resolve(data, "someone-else")
    assert stranger["group"] == "external-agent" and stranger["merge"] == "never"


@pytest.mark.parametrize("bad", [
    "groups: {a: {merge: sometimes}}\nidentities: []\ndefault_group: a\n",
    "groups: {a: {merge: never}}\nidentities: [{name: x, github: x, group: b}]\ndefault_group: a\n",
    "groups: {a: {merge: never}}\nidentities: []\ndefault_group: missing\n",
    "groups: {a: {merge: never}}\nidentities: [{name: x, github: X, group: a}, {name: y, github: x, group: a}]\n"
    "default_group: a\n",
])
def test_invalid_identity_files_fail_closed(tmp_path, bad):
    path = tmp_path / "identities.yaml"
    path.write_text(bad)
    with pytest.raises((ValueError, KeyError)):
        identities.load(path)


class FakeAPI:
    def __init__(self):
        self.pr = {"number": 7, "state": "open", "draft": False, "title": "t", "mergeable_state": "clean",
                   "base": {"ref": "main"}, "head": {"sha": SHA, "repo": {"full_name": REPO}}}
        self.check_state = ("pass", "all checks passed")
        self.approvals = 0
        self.merged = []

    def get(self, path):
        if path.endswith("/pulls/7"):
            return self.pr
        if path == f"/repos/{REPO}":
            return {"full_name": REPO, "default_branch": "main"}
        raise AssertionError(path)


@pytest.fixture
def api(monkeypatch):
    fake = FakeAPI()
    monkeypatch.setattr(gateway.broker, "checks_state", lambda api, repo, sha: fake.check_state)
    monkeypatch.setattr(gateway.broker, "required_human_approvals", lambda api, repo: fake.approvals)

    def merge(api, repo, pr, bot):
        fake.merged.append(pr["number"])
        return "merged"
    monkeypatch.setattr(gateway.broker, "approve_and_merge", merge)
    return fake


OWNER = {"name": "harry", "email": "", "group": "owner", "merge": "direct"}
INTERNAL = {"name": "bot", "email": "", "group": "internal-agent", "merge": "when-green"}
EXTERNAL = {"name": "x", "email": "", "group": "external-agent", "merge": "never"}


def run(api, caller, sha=SHA, repo=REPO):
    return gateway.merge(api, caller, repo, 7, sha, "bot[bot]")


def test_owner_passes_directly_while_checks_run(api):
    api.check_state = ("pending", "checks still running")
    assert run(api, OWNER) == ("merged", "merged")


def test_internal_waits_for_green_then_merges(api):
    api.check_state = ("pending", "checks still running")
    assert run(api, INTERNAL)[0] == "waiting" and api.merged == []
    api.check_state = ("pass", "ok")
    assert run(api, INTERNAL)[0] == "merged"


def test_external_never_merges(api):
    assert run(api, EXTERNAL)[0] == "refused" and api.merged == []


@pytest.mark.parametrize("caller", [OWNER, INTERNAL])
def test_failed_checks_refuse_everyone(api, caller):
    api.check_state = ("fail", "failed checks: unit")
    assert run(api, caller) == ("refused", "failed checks: unit")


def test_stale_sha_fork_and_foreign_org_refused(api):
    assert run(api, OWNER, sha="b" * 40)[0] == "refused"
    assert run(api, OWNER, repo="someone/else")[0] == "refused"
    api.pr["head"]["repo"] = {"full_name": "fork/cluster-website"}
    assert run(api, OWNER)[0] == "refused"
    assert api.merged == []


def test_human_review_requirement_binds_agents_not_owner(api):
    api.approvals = 1
    assert run(api, INTERNAL)[0] == "refused"
    assert run(api, OWNER)[0] == "merged"


def test_8i_installer_bots_get_full_agent_rights():
    data = identities.load()
    for login in ("courier-of-8i[bot]", "8i-agent[bot]", "Scout-Of-8i[bot]"):
        assert identities.resolve(data, login)["group"] == "internal-agent"
    # A human account or an unlisted bot borrowing the name stays external.
    assert identities.resolve(data, "courier-of-8i")["group"] == "external-agent"
    assert identities.resolve(data, "lookalike-of-8i[bot]")["group"] == "external-agent"


def test_app_family_cannot_shadow_a_listed_identity(tmp_path):
    import yaml
    data = yaml.safe_load(identities.PATH.read_text())
    data["identities"].append({"name": "dup", "github": "scout-of-8i[bot]", "group": "owner"})
    path = tmp_path / "ids.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError):
        identities.load(path)
