"""Bounded behavior tests for the Agent Federation controller."""

import importlib.util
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
