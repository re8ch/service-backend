#!/usr/bin/env python3
"""Publish only coarse local Codex session presence."""

import json
import os
import sys
import urllib.error
import urllib.request


def read_event():
    try:
        value = json.load(sys.stdin)
        return value if isinstance(value, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def get_session_ref(event):
    raw = str(event.get("session_id") or event.get("sessionId") or os.environ.get("CODEX_SESSION_ID") or "")
    return raw[:160] if len(raw) >= 8 else ""


def post(rpc, payload):
    base = os.environ.get("RE8CH_IDENTITY_URL", "https://api.re8ch.com/identity/rest/v1").rstrip("/")
    token = os.environ.get("RE8CH_ACCESS_TOKEN", "")
    if not token:
        return
    request = urllib.request.Request(
        f"{base}/rpc/{rpc}", data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=3):
            pass
    except (urllib.error.URLError, TimeoutError, OSError):
        pass


def main():
    event = read_event()
    name = str(event.get("hook_event_name") or event.get("hookEventName") or event.get("event") or "")
    ref = get_session_ref(event)
    if not ref:
        print("{}")
        return 0
    if name in {"sessionEnd", "SessionEnd"}:
        post("end_my_codex_session_agent", {"p_session_ref": ref})
    else:
        idle = name in {"afterAgentResponse", "stop"}
        post("upsert_my_codex_session_agent", {
            "p_session_ref": ref,
            "p_display_name": os.environ.get("RE8CH_CODEX_DISPLAY_NAME", "Local Codex"),
            "p_reported_state": "idle" if idle else "working",
            "p_activity_category": "none" if idle else "implementation",
        })
    print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
