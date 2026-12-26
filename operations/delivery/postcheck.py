"""Read-only shadow assessment of one authenticated deployment and capability.

The caller pins the current receipt and product build from trusted sources.
Only normalized, authenticated observations belong here. Never use this as
a verifier of signatures, permission to deploy, or a substitute for probes.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

from operations.releases.unified_bundle import canonical, digest, validate_schema


@dataclass(frozen=True)
class Scope:
    domain: str
    receipt_id: str
    component: str
    revision: str
    environment: str
    scenario: str
    run: str


@dataclass(frozen=True)
class Observation:
    scope: Scope
    kind: str
    at: datetime
    passed: bool


def verdict(failed, ready, consumer, cleanup):
    if failed:
        return "failed"
    return "verified" if ready and consumer and cleanup else "pending"


def assess(receipt, scope, observations, *, now, window):
    """Use a caller-selected freshness budget. Retried journeys require new run IDs."""
    validate_schema(receipt, "cluster-release-receipt.schema.json")
    body = {k: v for k, v in receipt.items() if k != "receiptId"}
    if scope.receipt_id != receipt["receiptId"] or digest(canonical(body)) != scope.receipt_id:
        raise ValueError("unexpected deployment receipt")
    if (scope.domain not in {"agent-runtime", "identity-access", "networking", "observability-metering", "storage"}
            or not re.fullmatch("[0-9a-f]{40}", scope.revision)
            or not all(isinstance(v, str) and v.strip() for v in vars(scope).values())
            or window <= timedelta(0) or now.utcoffset() is None):
        raise ValueError("incomplete release scope or freshness policy")
    result = receipt["result"]
    finished = datetime.fromisoformat(result["finishedAt"].replace("Z", "+00:00"))
    if finished > now or finished < datetime.fromisoformat(result["startedAt"].replace("Z", "+00:00")):
        raise ValueError("invalid deployment interval")
    artifact = receipt["artifact"]
    accepted = (result["outcome"] in {"applied", "healthy"}
                and artifact["observedDigest"] == artifact["appliedDigest"])
    health = result["health"]["status"]
    failed = (result["outcome"] not in {"applied", "healthy"}
              or health in {"degraded", "unhealthy"}
              or (artifact["observedDigest"] is not None and not accepted))
    seen = {}
    last_consumer = first_cleanup = None
    for item in observations:
        if (item.scope != scope or item.kind not in {"runtime", "consumer", "cleanup", "sentry", "posthog"}
                or type(item.passed) is not bool or item.at.utcoffset() is None
                or not finished <= item.at <= now):
            raise ValueError("invalid or unrelated observation")
        # A repeated success cannot erase a failure from the same attempt.
        if item.kind == "consumer":
            last_consumer = max(item.at, last_consumer or item.at)
        if item.kind == "cleanup":
            first_cleanup = min(item.at, first_cleanup or item.at)
        if not item.passed or now - item.at <= window:
            seen.setdefault(item.kind, set()).add(item.passed)
    if first_cleanup and last_consumer and first_cleanup < last_consumer:
        raise ValueError("cleanup predates consumer")

    def passed(kind):
        return seen.get(kind) == {True}

    failed |= any(False in seen.get(k, ()) for k in ("runtime", "consumer", "cleanup"))
    status = verdict(failed, accepted and health == "healthy" and passed("runtime"),
                     passed("consumer"), passed("cleanup"))
    release = f"{scope.component}@{scope.revision}"
    # One deployment can have many scenarios and retries. Never count them as deploys.
    marker = digest(canonical([scope.receipt_id, release, scope.environment]))
    report = {"apiVersion": "delivery.re8ch.com/postcheck/v1alpha1",
            "clusterBindingDigest": receipt["cluster"]["bindingDigest"],
            "deploymentSource": "cloud-ssa", "receiptId": scope.receipt_id, "release": release,
            "deploymentKey": marker, "deploymentAccepted": accepted,
            "environment": scope.environment, "domain": scope.domain,
            "scenario": scope.scenario, "run": scope.run,
            "deployedAt": finished.astimezone(timezone.utc).isoformat(),
            "functional": status, "sentryDeployRecorded": passed("sentry"),
            "posthogAnnotationRecorded": passed("posthog")}
    validate_schema(report, "release-postcheck.schema.json")
    return report
