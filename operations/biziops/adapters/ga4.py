"""Read provider-native Google Analytics 4 reports without normalizing them.

The caller supplies each GA4 ``runReport`` request unchanged.  Results retain
the request and response shapes so an operator can reproduce the observation
in GA4 instead of treating BiziOps as a replacement authority.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any


DEFAULT_API_ROOT = "https://analyticsdata.googleapis.com/v1beta"
USER_AGENT = "RE8CH-BiziOps-Observer/0.1 (+https://github.com/re8ch/service-backend)"


def run_report(
    property_id: str,
    access_token: str,
    query: dict[str, Any],
    timeout: float,
    *,
    api_root: str = DEFAULT_API_ROOT,
) -> dict[str, Any]:
    """Execute one GA4 Data API ``runReport`` request.

    ``property_id`` may be either the numeric identifier or the canonical
    ``properties/<id>`` resource name.  Authentication is deliberately passed
    by the caller and is never included in returned evidence.
    """

    property_name = property_id if property_id.startswith("properties/") else f"properties/{property_id}"
    request = urllib.request.Request(
        f"{api_root.rstrip('/')}/{property_name}:runReport",
        data=json.dumps(query).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
    raise RuntimeError("unreachable")


def observe_reports(
    property_id: str,
    access_token: str,
    reports: list[dict[str, Any]],
    timeout: float,
    *,
    api_root: str = DEFAULT_API_ROOT,
) -> dict[str, Any]:
    """Observe named GA4 reports while preserving every provider-native shape."""

    property_name = property_id if property_id.startswith("properties/") else f"properties/{property_id}"
    observations: list[dict[str, Any]] = []
    for report in reports:
        name = report.get("name")
        query = report.get("query")
        if not isinstance(name, str) or not name or not isinstance(query, dict):
            observations.append({
                "name": name if isinstance(name, str) and name else "unknown",
                "state": "error",
                "error": "InvalidReportDefinition",
            })
            continue
        try:
            result = run_report(
                property_name,
                access_token,
                query,
                timeout,
                api_root=api_root,
            )
            observations.append({
                "name": name,
                "state": "observed",
                "query": query,
                "result": result,
            })
        except urllib.error.HTTPError as error:
            observations.append({
                "name": name,
                "state": "error",
                "query": query,
                "error": "HTTPError",
                "status": error.code,
            })
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            observations.append({
                "name": name,
                "state": "error",
                "query": query,
                "error": type(error).__name__,
            })
    return {
        "state": "active",
        "provider": "google-analytics-4",
        "property": property_name,
        "reports": observations,
    }


def unconfigured(property_id: str | None = None) -> dict[str, Any]:
    """Represent absent credentials or mapping without inventing zero values."""

    result: dict[str, Any] = {
        "state": "unconfigured",
        "provider": "google-analytics-4",
        "reason": "missing-read-credentials-or-property",
    }
    if property_id:
        result["property"] = property_id if property_id.startswith("properties/") else f"properties/{property_id}"
    return result
