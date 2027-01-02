"""Customer-side composition of trusted, independently installed release adapters.

read_current returns a new authenticated receipt and minimal subscriber status.
runtime is Siren's preferences_runtime. hot is the locked subscriber hot --scope
invocation. A marker callback is optional and receives only the private report.
No service discovery, credential handling or cluster writes occur here.
"""
from datetime import datetime, timedelta, timezone
import re
import sqlite3
from uuid import uuid4

from operations.delivery.postcheck import Observation, Scope, assess
from operations.releases.unified_bundle import canonical, digest, validate_schema


def check_preferences(*, binding, revision, environment, read_current, runtime, hot,
                      window, record=None, clock=lambda: datetime.now(timezone.utc)):
    """Check one journey. Abort on supersession rather than attach stale results."""
    receipt, state = read_current()
    if (receipt["cluster"] != {"ref": "re8ch", "bindingDigest": binding}
            or receipt["release"]["id"] != "identity-access-domain-supabase-identity"
            or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,62}", environment)
            or not timedelta(0) < window <= timedelta(minutes=30)):
        raise ValueError("unexpected preferences target or policy")
    scope = Scope("identity-access", receipt["receiptId"], "identity-preferences",
                  revision, environment, "identity.preferences", str(uuid4()))
    start = clock()
    initial = assess(receipt, scope, [], now=start, window=window)
    if (not initial["deploymentAccepted"] or receipt["result"]["health"]["status"] != "healthy"
            or not state or state["outcome"] != "accepted" or state["pending"] is not False
            or state["accepted_head"] != revision
            or not re.fullmatch("[0-9a-f]{64}", state["fingerprint"])
            or state["fingerprint"] != state["current_fingerprint"]):
        raise ValueError("unconfirmed preferences deployment")

    # SQL subscription and SSA are independent. Never substitute the SSA date.
    accepted = state["accepted_at"]
    if accepted is not None:
        accepted = datetime.fromisoformat(accepted.replace("Z", "+00:00"))
        if accepted.utcoffset() is None or accepted > start:
            raise ValueError("invalid SQL acceptance time")
        accepted = accepted.astimezone(timezone.utc).isoformat()

    def collect(rows, allowed):
        for row in rows:
            if (row.keys() != {"kind", "scope", "at", "passed"} or row["scope"] != vars(scope)
                    or row["kind"] not in allowed):
                raise ValueError("unrelated preferences evidence")
            at = datetime.fromisoformat(row["at"].replace("Z", "+00:00"))
            if at.utcoffset() is None or at < start:
                raise ValueError("observation predates this run")
            yield Observation(scope, row["kind"], at, row["passed"])

    observations = list(collect(hot(dict(vars(scope))), {"consumer", "cleanup"}))
    observations.extend(collect(runtime(dict(vars(scope)), receipt, read_current), {"runtime"}))
    if read_current() != (receipt, state):
        raise ValueError("preferences deployment changed during check")
    report = assess(receipt, scope, observations, now=clock(), window=window)
    key = digest(canonical([binding, report["release"], environment, accepted])) if accepted else None
    report.update(deploymentSource="preferences-sql", deployedAt=accepted, deploymentKey=key)
    validate_schema(report, "release-postcheck.schema.json")
    if record is not None and key and report["functional"] == "verified":
        try:
            confirmations = record(dict(report))
        except (OSError, sqlite3.Error):
            # Marker storage may be offline. Keep both confirmations false.
            return report
        for field in ("sentryDeployRecorded", "posthogAnnotationRecorded"):
            report[field] = confirmations.get(field) is True
    return report
