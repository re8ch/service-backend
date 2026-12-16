"""Bounded scheduling tests for the persistent Agent Town supervisor."""
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "clusters/re8ch/components/ai-operations/agent_town_supervisor.py"
SPEC = importlib.util.spec_from_file_location("agent_town_supervisor", MODULE_PATH)
supervisor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(supervisor)


def task(**values):
    result = {"taskRef": "github:re8ch/service-backend:42", "title": "Implement cluster maintenance",
        "summary": "", "labels": ["agent-town"], "priority": "high", "state": "open",
        "claimRevision": 0, "sourceUrl": "https://github.com/re8ch/service-backend/issues/42"}
    result.update(values)
    return result


def test_role_selection_and_executor_overrides_are_deterministic():
    nebula = next(agent for agent in supervisor.AGENTS if agent["ref"] == "centurion-nebula")
    selected = supervisor.choose_task(nebula, [task(taskRef="low", title="Write report", priority="low"), task(taskRef="code")])
    assert selected["taskRef"] == "code"
    assert supervisor.choose_executor(nebula, task(labels=["executor:cube"])) == "cube-sandbox"
    pulsar = next(agent for agent in supervisor.AGENTS if agent["ref"] == "centurion-pulsar")
    assert supervisor.choose_executor(pulsar, task()) == "open-sandbox"
    expired = task(state="in_progress", claimExpiresAt=(datetime.now(UTC)-timedelta(seconds=1)).isoformat())
    assert supervisor.is_claimable(expired)


def test_claim_start_and_child_registration_use_revision_cas(monkeypatch):
    calls = []
    def fake_rpc(name, payload):
        calls.append((name, payload))
        if name == "agent_bulletin_for_agent":
            return [task()] if payload["p_agent_ref"] == "centurion-aurora" else []
        if name == "claim_agent_channel_task":
            return {"state": "claimed", "claimedBy": payload["p_agent_ref"], "claimRevision": 1}
        if name == "agent_child_runs_for_agent":
            return []
        if name == "transition_agent_channel_task":
            return {"state": "in_progress", "claimRevision": 2}
        return {}
    monkeypatch.setattr(supervisor, "rpc", fake_rpc)
    monkeypatch.setattr(supervisor, "MAX_ACTIVE", 1)
    supervisor.run_cycle()
    assert not any(name == "record_agent_heartbeat" for name, _ in calls)
    start = next(payload for name, payload in calls if name == "transition_agent_channel_task")
    assert start["p_expected_revision"] == 1 and start["p_action"] == "start"
    child = next(payload for name, payload in calls if name == "register_agent_child_run")
    assert child["p_executor_kind"] == "arc-copilot"


def test_terminal_child_completes_parent_with_evidence(monkeypatch):
    calls = []
    monkeypatch.setattr(supervisor, "rpc", lambda name, payload: calls.append((name, payload)) or
        ([{"runRef": "run-1", "state": "succeeded", "evidenceRefs": ["https://example.test/evidence"]}]
         if name == "agent_child_runs_for_agent" else {}))
    agent = supervisor.AGENTS[0]
    supervisor.reconcile_owned(agent, task(state="in_progress", claimedBy=agent["ref"], claimRevision=4))
    finish = next(payload for name, payload in calls if name == "transition_agent_channel_task")
    assert finish["p_action"] == "complete" and finish["p_expected_revision"] == 4
    assert finish["p_evidence_refs"] == ["https://example.test/evidence"]


def test_expired_owned_task_is_reclaimed_instead_of_renewed(monkeypatch):
    calls = []
    expired = task(state="in_progress", claimedBy="centurion-aurora", claimRevision=2,
                   claimExpiresAt=(datetime.now(UTC)-timedelta(seconds=1)).isoformat())

    def fake_rpc(name, payload):
        calls.append((name, payload))
        if name == "agent_bulletin_for_agent":
            return [expired.copy()] if payload["p_agent_ref"] == "centurion-aurora" else []
        if name == "claim_agent_channel_task":
            return {"state": "claimed", "claimedBy": payload["p_agent_ref"], "claimRevision": 3,
                    "claimExpiresAt": (datetime.now(UTC)+timedelta(minutes=15)).isoformat()}
        if name == "agent_child_runs_for_agent":
            return []
        if name == "transition_agent_channel_task":
            return {"state": "in_progress", "claimRevision": 4}
        return {}

    monkeypatch.setattr(supervisor, "rpc", fake_rpc)
    monkeypatch.setattr(supervisor, "MAX_ACTIVE", 1)
    supervisor.run_cycle()
    assert any(name == "claim_agent_channel_task" for name, _ in calls)
    actions = [payload["p_action"] for name, payload in calls if name == "transition_agent_channel_task"]
    assert actions == ["start"]


def test_active_lease_is_reconciled_without_claiming_guest_liveness(monkeypatch):
    ref = "centurion-eclipse"
    lease = task(state="in_progress", claimedBy=ref, claimRevision=4,
                 claimExpiresAt=(datetime.now(UTC) + timedelta(minutes=10)).isoformat())
    calls, reconciled = [], []

    def bulletin(name, payload):
        calls.append(name)
        return [lease] if payload.get("p_agent_ref") == ref else []

    monkeypatch.setattr(supervisor, "rpc", bulletin)
    monkeypatch.setattr(supervisor, "reconcile_owned",
                        lambda agent, current: reconciled.append((agent["ref"], current)))
    supervisor.run_cycle()
    assert reconciled == [(ref, lease)]
    assert set(calls) == {"agent_bulletin_for_agent"}
