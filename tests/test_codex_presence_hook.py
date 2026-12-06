import importlib.util
import io
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "operations/codex-session-presence/codex_presence_hook.py"


def load_hook():
    spec = importlib.util.spec_from_file_location("codex_presence_hook", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hook_maps_lifecycle_to_coarse_presence(monkeypatch, capsys):
    hook = load_hook()
    calls = []
    monkeypatch.setattr(hook, "post", lambda rpc, payload: calls.append((rpc, payload)))
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps({
        "hook_event_name": "afterAgentResponse", "session_id": "session-12345678",
        "prompt": "must never leave this process",
    })))
    assert hook.main() == 0
    assert calls == [("upsert_my_codex_session_agent", {
        "p_session_ref": "session-12345678", "p_display_name": "Local Codex",
        "p_reported_state": "idle", "p_activity_category": "none",
    })]
    assert capsys.readouterr().out.strip() == "{}"


def test_hook_fails_open_without_stable_session_id(monkeypatch, capsys):
    hook = load_hook()
    calls = []
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    monkeypatch.setattr(hook, "post", lambda rpc, payload: calls.append((rpc, payload)))
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO("{}"))
    assert hook.main() == 0
    assert calls == []
    assert capsys.readouterr().out.strip() == "{}"


def test_tool_use_publishes_inferred_coarse_activity(monkeypatch, capsys):
    hook = load_hook()
    calls = []
    monkeypatch.setattr(hook, "post", lambda rpc, payload: calls.append((rpc, payload)) or True)
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps({
        "hook_event_name": "preToolUse", "session_id": "session-12345678",
        "tool_name": "Shell",
        "tool_input": {"command": "must never leave this process"},
    })))
    assert hook.main() == 0
    assert calls[0][1]["p_reported_state"] == "working"
    assert calls[0][1]["p_activity_category"] == "implementation"
    assert "must never leave" not in json.dumps(calls)
    assert capsys.readouterr().out.strip() == "{}"


def test_post_tool_use_requests_authenticated_self_report_without_token(monkeypatch, capsys):
    hook = load_hook()
    monkeypatch.setattr(hook, "post", lambda rpc, payload: False)
    monkeypatch.setattr(hook, "self_report_due", lambda ref: True)
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps({
        "hook_event_name": "postToolUse", "session_id": "session-12345678",
        "tool_name": "Read", "tool_input": {"path": "/private/path"},
    })))
    assert hook.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert "agent_session_describe" in output["additional_context"]
    assert "research" in output["additional_context"]
    assert "/private/path" not in output["additional_context"]


def test_presence_tool_marks_self_report_and_does_not_recurse(monkeypatch, capsys):
    hook = load_hook()
    marked = []
    monkeypatch.setattr(hook, "mark_self_reported", lambda ref: marked.append(ref))
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps({
        "hook_event_name": "postToolUse", "session_id": "session-12345678",
        "tool_name": "MCP: Re8ch agent_session_describe",
    })))
    assert hook.main() == 0
    assert marked == ["session-12345678"]
    assert capsys.readouterr().out.strip() == "{}"


def test_native_presence_uses_bearer_and_never_identity_fallback(monkeypatch):
    hook = load_hook()
    monkeypatch.setenv('EIGHTI_API_URL', 'https://eighti.example')
    monkeypatch.setenv('RE8CH_ACCESS_TOKEN', 'verified-fixture')
    seen = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, *args): return b'{"result":{"published":true}}'
    class Opener:
        def open(self, request, timeout):
            seen.append(request)
            return Response()
    monkeypatch.setattr(hook.urllib.request, 'build_opener', lambda handler: Opener())
    assert hook.post('upsert_my_codex_session_agent', {'p_session_ref':'session-001','p_display_name':'Agent','p_reported_state':'working','p_activity_category':'testing'})
    assert seen[0].full_url == 'https://eighti.example/v1/presence/upsert'
    assert seen[0].get_header('Authorization') == 'Bearer verified-fixture'
    assert json.loads(seen[0].data) == {'sessionRef':'session-001','displayName':'Agent','reportedState':'working','activityCategory':'testing'}
    monkeypatch.delenv('EIGHTI_API_URL')
    assert not hook.post('end_my_codex_session_agent', {'p_session_ref':'session-001'})
    assert len(seen) == 1
