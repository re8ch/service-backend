"""Compose provider evidence without collapsing independent source semantics."""

from __future__ import annotations

import json
from typing import Any


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _row_count(value: Any) -> int | None:
    if isinstance(value, dict):
        if isinstance(value.get("rowCount"), int):
            return value["rowCount"]
        if isinstance(value.get("results"), list):
            return len(value["results"])
    return None


def summarize(provider: str, observation: dict[str, Any]) -> dict[str, Any]:
    """Return Issue-safe metadata; native rows stay only in the JSON artifact."""
    summary = {
        key: observation[key]
        for key in ("state", "authority", "resource", "property", "missing", "reason", "error")
        if key in observation
    }
    if provider == "cloudflare":
        summary["query"] = observation.get("query")
        zones = (((observation.get("data") or {}).get("viewer") or {}).get("zones") or [])
        groups = zones[0].get("httpRequests1dGroups", []) if zones else []
        summary["nativeRows"] = len(groups)
    elif provider == "google-analytics-4":
        summary["reports"] = [
            {
                "name": item.get("name"),
                "state": item.get("state"),
                "query": item.get("query"),
                "nativeRows": _row_count(item.get("result")),
                **({"error": item["error"]} if item.get("error") else {}),
                **({"status": item["status"]} if item.get("status") else {}),
            }
            for item in observation.get("reports", [])
        ]
    elif provider == "posthog":
        summary["projects"] = [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "state": item.get("state"),
                "queryPath": item.get("queryPath"),
                "queryKind": (item.get("query") or {}).get("kind"),
                "queryScope": "properties.$host = 're8ch.com'",
                "columns": (item.get("evidence") or {}).get("columns"),
                "nativeRows": _row_count(item.get("evidence")),
                **({"error": item["error"]} if item.get("error") else {}),
            }
            for item in observation.get("projects", [])
        ]
    return summary


def render(payload: dict[str, Any]) -> str:
    """Render evidence source-by-source and label all cross-source interpretation."""
    lines = [
        "# RE8CH federated analytics evidence",
        "",
        f"Observed at: `{payload.get('observedAt', 'unknown')}`",
        "",
        "Each provider below remains an independent source. Native metric names and query results are not reconciled.",
    ]
    providers = payload.get("providerObservations", {})
    if not providers:
        lines.extend(["", "No provider evidence was available; absence is not reported as zero."])
    for provider, observation in providers.items():
        lines.extend([
            "",
            f"## {provider}",
            "",
            f"State: **{observation.get('state', 'unknown')}**",
        ])
        if observation.get("authority"):
            lines.append(f"Authority: `{observation['authority']}`")
        lines.extend(["", "```json", _json(summarize(provider, observation)), "```"])

    correlations = payload.get("correlations", [])
    if correlations:
        lines.extend([
            "",
            "## Correlations and inferences",
            "",
            "These statements are interpretations across independent observations, not provider facts.",
            "",
        ])
        for item in correlations:
            label = item.get("label", "inference").upper()
            statement = item.get("statement", "")
            sources = ", ".join(f"`{source}`" for source in item.get("sources", [])) or "unknown"
            lines.append(f"- **{label}:** {statement} Sources: {sources}.")

    lines.extend([
        "",
        "Missing or failed evidence remains unknown. No provider value is substituted for another provider's value.",
        "Provider-native result rows are retained only in the access-controlled workflow artifact, not in this summary or Issue.",
        "",
    ])
    return "\n".join(lines)
