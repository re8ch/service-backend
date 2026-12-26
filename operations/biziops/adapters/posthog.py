"""Read-only PostHog observations which retain provider-native query evidence."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


USER_AGENT = "RE8CH-BiziOps-Observer/0.2 (+https://github.com/re8ch/service-backend)"
PROJECTS_PATH = "/api/projects/?limit=100"
SUMMARY_QUERY = """SELECT
    uniqExactIf($session_id, timestamp >= now() - interval 30 day) AS sessions_30d,
    uniqExactIf(person_id, timestamp >= now() - interval 30 day) AS visitors_30d,
    countIf(event = '$pageview' AND timestamp >= now() - interval 30 day) AS pageviews_30d,
    countIf(timestamp >= now() - interval 30 day) AS events_30d,
    count() AS events_all_time,
    max(timestamp) AS latest_event_at
FROM events
WHERE properties.$host = 're8ch.com'"""


def request(
    host: str,
    token: str,
    path: str,
    timeout: float,
    payload: dict[str, Any] | None = None,
) -> Any:
    """Call a PostHog API endpoint, retrying only transient transport failures."""
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    url = path if path.startswith("https://") else f"{host.rstrip('/')}{path}"
    api_request = urllib.request.Request(
        url,
        data=body,
        method="POST" if body is not None else "GET",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(api_request, timeout=timeout) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
    raise RuntimeError("unreachable")


def projects(host: str, token: str, timeout: float) -> list[dict[str, Any]]:
    """Discover every accessible project, following PostHog pagination links."""
    path: str | None = PROJECTS_PATH
    seen: set[str] = set()
    discovered: list[dict[str, Any]] = []
    while path:
        if path in seen:
            raise ValueError("PostHog project pagination loop")
        seen.add(path)
        response = request(host, token, path, timeout)
        items = response.get("results", []) if isinstance(response, dict) else response
        discovered.extend(
            {"id": item["id"], "name": item["name"]}
            for item in items
            if isinstance(item, dict) and item.get("id") and item.get("name")
        )
        next_page = response.get("next") if isinstance(response, dict) else None
        if next_page:
            parsed = urllib.parse.urlparse(next_page)
            configured = urllib.parse.urlparse(host)
            if parsed.netloc and (
                parsed.scheme != configured.scheme or parsed.netloc != configured.netloc
            ):
                raise ValueError("PostHog pagination escaped the configured authority")
            path = urllib.parse.urlunparse(("", "", parsed.path, parsed.params, parsed.query, ""))
        else:
            path = None
    return discovered


def collect(
    host: str,
    token: str,
    timeout: float,
    project_id: int | None = None,
) -> dict[str, Any]:
    """Collect independent PostHog evidence without translating its metrics."""
    query = {"kind": "HogQLQuery", "query": SUMMARY_QUERY}
    observations: list[dict[str, Any]] = []
    selected_projects = (
        [{"id": project_id, "name": "configured-project"}]
        if project_id is not None
        else projects(host, token, timeout)
    )
    for project in selected_projects:
        query_path = f"/api/projects/{project['id']}/query/"
        try:
            response = request(host, token, query_path, timeout, {"query": query})
            observations.append({
                **project,
                "state": "observed",
                "query": query,
                "queryPath": query_path,
                "evidence": response,
            })
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            failure = {
                **project,
                "state": "error",
                "query": query,
                "queryPath": query_path,
                "error": type(error).__name__,
            }
            if isinstance(error, urllib.error.HTTPError):
                failure["httpStatus"] = error.code
                failure["httpReason"] = error.reason
            observations.append(failure)
    states = [item["state"] for item in observations]
    state = (
        "empty" if not states
        else "observed" if all(item == "observed" for item in states)
        else "error" if all(item == "error" for item in states)
        else "partial"
    )
    return {
        "provider": "posthog",
        "state": state,
        "authority": host.rstrip("/"),
        "resource": {"projectId": project_id, "hostname": "re8ch.com"},
        "projects": observations,
    }
