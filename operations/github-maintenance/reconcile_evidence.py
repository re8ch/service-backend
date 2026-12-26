"""Summarize only release result artifacts; Action success is not runtime health."""
import argparse
import json
import re
from collections import Counter
from pathlib import Path


def summarize(directory, conclusion, delivery="", source=""):
    reports, invalid = [], False
    for path in sorted(Path(directory).rglob("result.json")):
        try:
            value = json.loads(path.read_text())
            if delivery and value.get("delivery") not in (None, delivery):
                invalid = True
                continue
            release = value.get("releaseId", value.get("release"))
            outcome = value.get("outcome")
            digest = value.get("observedDigest") or value.get("approvedDigest") or value.get("digest")
            health = value.get("health", {}).get("status")
            if not release or not outcome:
                invalid = True
                continue
            reports.append({"release": release, "digest": digest, "outcome": outcome,
                            "health": health, "warning": value.get("health", {}).get("reason", "") if value.get("health", {}).get("reason", "").startswith("Warning:") else "", "applied": bool(value.get("applied") or value.get("application", {}).get("appliedInventory"))})
        except (ValueError, TypeError, AttributeError):
            invalid = True
    excluded = {}
    for path in Path(directory).rglob("selection.json"):
        selection = json.loads(path.read_text())
        if selection["customer"] != "re8ch":
            raise ValueError("Unexpected customer scope")
        for release, reason in selection["excluded"].items():
            if not re.fullmatch(r"[a-z0-9.-]+", release):
                raise ValueError("Unexpected release identifier")
            excluded[release] = ("inventory drift" if reason.startswith("degraded:") else
                                 reason if reason in {"blocked-or-suspended", "no-accepted-state",
                                                      "not-healthy-accepted"} else "unknown")
        missing = set(selection["eligible"]) - {r["release"] for r in reports}
        invalid |= bool(missing)
    def health(report):
        warning = report["warning"]
        if (source == "siren-observer/observability-gitops" and report["health"] == "healthy"
                and warning.startswith("Warning: NotReady nodes") and "Ready-node daemon Pods healthy" in warning):
            warning = ""
        if (report["outcome"] in {"failed", "blocked", "rolled-back", "degraded", "unhealthy"}
                or report["health"] in {"degraded", "unhealthy"} or warning):
            return "degraded"
        if ((report["outcome"] in {"healthy", "applied"} and report["health"] == "healthy")
                or (report["outcome"] in {"aligned", "recovered"} and report["health"] in (None, "healthy"))):
            return "healthy"
        return "unknown"

    counts = Counter(health(r) for r in reports)
    resources = "Unknown"
    if counts["degraded"] or any(v in {"inventory drift", "not-healthy-accepted"} for v in excluded.values()):
        resources = "Degraded"
    elif reports and counts["healthy"] == len(reports) and not invalid and "unknown" not in excluded.values():
        resources = "Healthy"
    state = resources if conclusion == "success" else "Unknown"
    if conclusion in ("failure", "timed_out", "action_required", "startup_failure"):
        state = "Failed"
    return {"state": state, "resources": resources, "counts": dict(counts), "excluded": excluded, "reports": reports, "invalid": invalid,
            "action": "Reconcile" if any(r["applied"] for r in reports) else "Observe Only"}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("directory")
    p.add_argument("conclusion")
    p.add_argument("--delivery", default="")
    p.add_argument("--source", default="")
    a = p.parse_args()
    print(json.dumps(summarize(a.directory, a.conclusion, a.delivery, a.source)))
