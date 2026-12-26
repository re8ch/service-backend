"""Lease reconciliation tests for the persistent Agent Town supervisor."""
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


def test_unassigned_expired_and_managed_work_never_triggers_dispatch(monkeypatch):
    ref = "centurion-aurora"
    calls = []

    def bulletin(name, payload):
        calls.append(name)
        if name != "agent_bulletin_for_agent" or payload["p_agent_ref"] != ref:
            return []
        future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        return [
            task(labels=["agent:aurora"], priority="urgent"),
            task(state="claimed", claimedBy=ref, claimExpiresAt=past),
            task(state="claimed", claimedBy=ref, claimExpiresAt="invalid"),
            task(state="claimed", claimedBy="other", claimExpiresAt=future),
            task(state="claimed", claimedBy=ref, claimExpiresAt=future,
                 labels=["executor:managed-cube"]),
        ]

    monkeypatch.setattr(supervisor, "rpc", bulletin)
    supervisor.run_cycle()
    assert calls == ["agent_bulletin_for_agent"] * len(supervisor.AGENTS)


def test_existing_claim_starts_with_revision_cas(monkeypatch):
    calls = []
    ref = "centurion-aurora"
    lease = task(state="claimed", claimedBy=ref, claimRevision=1,
                 claimExpiresAt=(datetime.now(UTC)+timedelta(minutes=10)).isoformat())

    def fake_rpc(name, payload):
        calls.append((name, payload))
        if name == "agent_bulletin_for_agent":
            return [lease] if payload["p_agent_ref"] == ref else []
        if name == "transition_agent_channel_task":
            return {"state": "in_progress", "claimRevision": 2}
        return []

    monkeypatch.setattr(supervisor, "rpc", fake_rpc)
    supervisor.run_cycle()
    assert not {"claim_agent_channel_task", "record_agent_heartbeat"} & {name for name, _ in calls}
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
