import importlib.util
from pathlib import Path

import pytest


SCRIPT = Path(__file__).parents[1] / "operations/github-maintenance/record_reconcile.py"
SPEC = importlib.util.spec_from_file_location("record_reconcile", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(MODULE)


@pytest.mark.parametrize("state", ["Failed", "Degraded", "Unknown"])
def test_non_healthy_state_routes_to_issue_backed_incident(state):
    assert MODULE.route(state) == "incident"


def test_healthy_state_routes_to_wiki():
    assert MODULE.route("Healthy") == "wiki"


def test_unrecognized_state_fails_closed():
    with pytest.raises(ValueError, match="unsupported"):
        MODULE.route("Maybe")


def test_incident_label_is_stable_and_source_specific():
    assert MODULE.incident_label("re8ch/service-backend") == MODULE.incident_label("re8ch/service-backend")
    assert MODULE.incident_label("re8ch/service-backend") != MODULE.incident_label("re8ch/identity-gitops")
    assert len(MODULE.incident_label("siren-observer/observability-gitops")) <= 50


def test_wiki_git_uses_separate_source_token(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "central-token")
    monkeypatch.setenv("WIKI_GH_TOKEN", "source-token")
    assert MODULE.git_env()["GH_TOKEN"] == "source-token"


def test_wiki_git_fails_closed_without_source_token(monkeypatch):
    monkeypatch.delenv("WIKI_GH_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="WIKI_GH_TOKEN"):
        MODULE.git_env()


@pytest.mark.parametrize("state", ["Failed", "Degraded", "Unknown"])
def test_incident_state_is_journaled_before_incident_upsert(monkeypatch, state):
    calls = []
    monkeypatch.setattr(MODULE, "record_wiki", lambda *args: calls.append("wiki"))
    monkeypatch.setattr(MODULE, "upsert_incident", lambda *args: calls.append("incident"))
    monkeypatch.setattr(MODULE, "close_incident", lambda *args: calls.append("close"))

    MODULE.record_observation(
        state=state,
        source_repository="example/gitops",
        dedupe_key="run-1",
        body="receipt",
        wiki_repository="example/gitops",
        incident_repository="re8ch/service-backend",
        project_owner="re8ch",
        project_number=1,
    )

    assert calls == ["wiki", "incident"]


def test_healthy_state_is_journaled_then_closes_incident(monkeypatch):
    calls = []
    monkeypatch.setattr(MODULE, "record_wiki", lambda *args: calls.append("wiki"))
    monkeypatch.setattr(MODULE, "upsert_incident", lambda *args: calls.append("incident"))
    monkeypatch.setattr(MODULE, "close_incident", lambda *args: calls.append("close"))

    MODULE.record_observation(
        state="Healthy",
        source_repository="example/gitops",
        dedupe_key="run-1",
        body="receipt",
        wiki_repository="example/gitops",
        incident_repository="re8ch/service-backend",
        project_owner="re8ch",
        project_number=1,
    )

    assert calls == ["wiki", "close"]


@pytest.mark.parametrize("state", ["Healthy", "Failed", "Degraded", "Unknown"])
@pytest.mark.parametrize("repository", ["pillars-infra/network-gitops", "8iops/agent-gitops", "re8ch/identity-gitops", "biziops/identity-gitops"])
def test_provider_status_cannot_open_or_close_customer_incidents(monkeypatch, state, repository):
    def forbidden(*args):
        pytest.fail("display-only provider status reached customer governance")
    for name in ("record_wiki", "upsert_incident", "close_incident"):
        monkeypatch.setattr(MODULE, name, forbidden)
    MODULE.record_observation(
        state=state, source_repository=repository,
        dedupe_key="provider-run", body="provider failure is not customer acceptance",
        wiki_repository="pillars-infra/network-gitops",
        incident_repository="re8ch/service-backend", project_owner="re8ch", project_number=1,
    )
