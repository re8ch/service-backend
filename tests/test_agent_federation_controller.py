"""Bounded behavior tests for the Agent Federation controller."""

import importlib.util
import threading
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "clusters/re8ch/components/ai-operations/agent_federation_controller.py"
SPEC = importlib.util.spec_from_file_location("agent_federation_controller", MODULE_PATH)
controller = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(controller)


def test_publish_issue_requires_intake_label(monkeypatch):
    calls = []
    monkeypatch.setattr(controller, "rpc", lambda name, payload: calls.append((name, payload)))
    issue = {"number": 42, "state": "open", "title": "Maintain cluster", "body": "Inspect drift",
             "html_url": "https://github.com/re8ch/service-backend/issues/42",
             "updated_at": "2026-12-02T00:00:00Z", "labels": [{"name": "platform"}]}
    controller.publish_issue("re8ch/service-backend", issue, "delivery-no-label")
    assert calls == []
    issue["labels"].append({"name": "agent-town"})
    controller.publish_issue("re8ch/service-backend", issue, "delivery-with-label")
    assert calls[0][0] == "publish_agent_channel_task"
    assert calls[0][1]["p_task_ref"] == "github:re8ch/service-backend:42"


def test_dispatch_pending_records_external_reference(monkeypatch):
    calls = []

    def fake_rpc(name, payload):
        calls.append((name, payload))
        if name == "claim_agent_child_dispatch":
            return [{"runRef": "arc:run:42:1", "taskRef": "github:re8ch/service-backend:42",
                     "parentAgentRef": "centurion-aurora", "executorKind": "arc-copilot",
                     "state": "queued", "externalRef": None, "dispatchToken": "token",
                     "sourceRepo": "re8ch/service-backend", "sourceUrl": "https://github.com/re8ch/service-backend/issues/42"}]
        return {}

    monkeypatch.setattr(controller, "rpc", fake_rpc)
    monkeypatch.setitem(controller.DISPATCHERS, "arc-copilot", lambda item: "github-actions://re8ch/service-backend/workflow/task/dispatch/run")
    controller.dispatch_pending()
    update = next(payload for name, payload in calls if name == "update_agent_child_dispatch")
    assert update["p_state"] == "running"
    assert update["p_external_ref"].startswith("github-actions://")


def test_safe_name_is_stable_and_dns_compatible():
    first = controller.safe_name("open:run:42:1")
    assert first == controller.safe_name("open:run:42:1")
    assert first.startswith("agent-") and len(first) < 63


def test_dispatch_github_workflow_uses_delivery_app(monkeypatch):
    calls = []
    monkeypatch.setattr(controller, "installation_token", lambda repository, purpose: calls.append((repository, purpose)) or "token")
    monkeypatch.setattr(controller, "github_json", lambda *args: calls.append(args))
    controller.dispatch_github_workflow("re8ch/service-backend", "agent-town-issue-materialize.yml", "main", {
        "task_ref": "planner:42", "agent_ref": "centurion-quasar", "title": "Plan", "body": "Body",
    })
    assert calls[0] == ("re8ch/service-backend", "delivery")
    assert calls[1][0] == "/repos/re8ch/service-backend/actions/workflows/agent-town-issue-materialize.yml/dispatches"
    assert calls[1][1:3] == ("token", "POST")


def test_dispatch_github_workflow_rejects_path_traversal():
    try:
        controller.dispatch_github_workflow("re8ch/service-backend", "../workflow.yml", "main", {})
    except ValueError as exc:
        assert str(exc) == "invalid workflow name"
    else:
        raise AssertionError("invalid workflow was accepted")


def test_dispatch_pending_does_not_head_of_line_block(monkeypatch):
    entered = threading.Barrier(3)
    completed = []

    def fake_rpc(name, payload):
        if name == "claim_agent_child_dispatch":
            return [{"runRef": f"run-{number}", "taskRef": f"task-{number}",
                     "parentAgentRef": f"agent-{number}", "executorKind": "arc-copilot",
                     "state": "queued", "externalRef": None, "dispatchToken": f"token-{number}",
                     "sourceRepo": "re8ch/service-backend"} for number in range(3)]
        if name == "update_agent_child_dispatch":
            completed.append(payload["p_run_ref"])
        return {}

    def dispatch(item):
        entered.wait(timeout=1)
        return f"github-actions://{item['runRef']}"

    monkeypatch.setattr(controller, "rpc", fake_rpc)
    monkeypatch.setattr(controller, "DISPATCH_CONCURRENCY", 3)
    monkeypatch.setitem(controller.DISPATCHERS, "arc-copilot", dispatch)
    controller.dispatch_pending()
    assert sorted(completed) == ["run-0", "run-1", "run-2"]
