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
