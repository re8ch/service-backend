#!/usr/bin/env python3
"""Publish only coarse local Codex session presence."""

import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import urllib.parse
from hashlib import sha256


SELF_REPORT_INTERVAL_SECONDS = 240


def read_event():
    try:
        value = json.load(sys.stdin)
        return value if isinstance(value, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def get_session_ref(event):
    raw = str(event.get("session_id") or event.get("sessionId") or os.environ.get("CODEX_SESSION_ID") or "")
    return raw[:160] if len(raw) >= 8 else ""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post(rpc, payload):
    base = os.environ.get("EIGHTI_API_URL", "").rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    token = os.environ.get("RE8CH_ACCESS_TOKEN", "")
    if not token or parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False
    if rpc == "upsert_my_codex_session_agent":
        path = "/v1/presence/upsert"
        data = {"sessionRef": payload["p_session_ref"], "displayName": payload["p_display_name"],
                "reportedState": payload["p_reported_state"], "activityCategory": payload["p_activity_category"]}
    elif rpc == "end_my_codex_session_agent":
        path = "/v1/presence/end"
        data = {"sessionRef": payload["p_session_ref"]}
    else:
        return False
    request = urllib.request.Request(
        base + path, data=json.dumps(data).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=3) as response:
            value = json.load(response)
            return response.status == 200 and isinstance(value.get("result"), dict) and not value.get("error")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def tool_name(event):
    value = event.get("tool_name") or event.get("toolName") or event.get("tool") or ""
    return value if isinstance(value, str) else ""


def activity_for_tool(name):
    value = name.lower()
    if any(part in value for part in ("test", "check", "verify")):
        return "testing"
    if any(part in value for part in ("search", "research", "read", "find")):
        return "research"
    if any(part in value for part in ("review", "diff")):
        return "review"
    if any(part in value for part in ("deploy", "release")):
        return "release"
    if any(part in value for part in ("shell", "write", "edit", "patch")):
        return "implementation"
    return "implementation"


def report_stamp_path(session_ref):
    key = sha256(session_ref.encode()).hexdigest()
    directory = os.path.join(tempfile.gettempdir(), "re8ch-codex-presence")
    return directory, os.path.join(directory, key)


def mark_self_reported(session_ref):
    directory, path = report_stamp_path(session_ref)
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        with open(path, "w", encoding="ascii") as stamp:
            stamp.write(str(int(time.time())))
        os.chmod(path, 0o600)
    except OSError:
        pass


def self_report_due(session_ref):
    _, path = report_stamp_path(session_ref)
    try:
        return time.time() - os.path.getmtime(path) >= SELF_REPORT_INTERVAL_SECONDS
    except OSError:
        return True


def self_report_context(activity):
    return (
        "Keep shared Agent Directory presence current: call the Re8ch "
        "agent_session_describe tool now with a coarse public activity category of "
        f"{activity}. Do not include prompts, file paths, commands, tool arguments, "
        "credentials, or private task details."
    )


def main():
    event = read_event()
    name = str(event.get("hook_event_name") or event.get("hookEventName") or event.get("event") or "")
    ref = get_session_ref(event)
    if not ref:
        print("{}")
        return 0
    if name in {"sessionEnd", "SessionEnd"}:
        post("end_my_codex_session_agent", {"p_session_ref": ref})
        print("{}")
        return 0

    current_tool = tool_name(event)
    if "agent_session_describe" in current_tool.lower():
        mark_self_reported(ref)
        print("{}")
        return 0

    idle = name in {"afterAgentResponse", "stop"}
    activity = "none" if idle else activity_for_tool(current_tool)

    # A short-lived token gives deterministic direct heartbeats. Without one,
    # postToolUse asks the Agent to publish the same coarse status through its
    # authenticated Re8ch MCP session. This keeps authentication out of files.
    published = post("upsert_my_codex_session_agent", {
            "p_session_ref": ref,
            "p_display_name": os.environ.get("RE8CH_CODEX_DISPLAY_NAME", "Local Codex"),
            "p_reported_state": "idle" if idle else "working",
            "p_activity_category": activity,
        })

    if (name in {"postToolUse", "postToolUseFailure"} and not published
            and self_report_due(ref)
            and os.environ.get("RE8CH_CODEX_SELF_REPORT", "1") != "0"):
        print(json.dumps({"additional_context": self_report_context(activity)}))
    else:
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
