"""Opt-in native deployment markers for a trusted postcheck report.

Call only after verifying current acceptance and build provenance. All attempts
must share one durable private journal. Ambiguous writes can only be read back,
never automatically reissued. This module has no CLI or implicit credentials.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
import re
import sqlite3
from http.client import HTTPException
import urllib.request

from operations.releases.unified_bundle import canonical, digest, validate_schema


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _request(url, token, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=8) as response:
        if response.status not in (200, 201):
            raise ValueError("unexpected marker response")
        links = response.headers.get("Link", "")
        more = any('rel="next"' in part and 'results="false"' not in part
                   for part in links.split(","))
        return json.loads(response.read(2**20)), more


def _time(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("missing zone")
    return stamp


def _record_one(db, url, token, payload, request):
    if not token:
        return False
    sentry = "projects" in payload
    label, date = ("name", "dateFinished") if sentry else ("content", "date_marker")
    query = "" if sentry else "?search=" + payload[label].split()[-1]
    for attempt in range(2):
        data, more = request(url + query, token)
        rows = data if sentry else data["results"]
        if not isinstance(rows, list) or more or (not sentry and data["next"] is not None):
            return False
        matches = [row for row in rows if row.get(label) == payload[label]]
        if matches:
            row = matches[0]
            if len(matches) != 1 or _time(row[date]) != _time(payload[date]):
                return False
            if sentry:
                return row["environment"] == payload["environment"]
            return row.get("deleted") is False and row.get("scope") == "project"
        if attempt:
            return False
        # Commit the reservation before sending, including when a read times out later.
        key = digest(canonical([url, payload[label]]))
        with db:
            if not db.execute("INSERT OR IGNORE INTO markers VALUES (?)", (key,)).rowcount:
                return False
        request(url, token, payload)
    return False


def record(report, *, component, environment, journal, env, request=_request):
    """Return independent recording confirmations. False means unconfirmed."""
    from jsonschema import ValidationError
    try:
        validate_schema(report, "release-postcheck.schema.json")
    except ValidationError:
        raise ValueError("invalid postcheck report") from None
    source = "preferences-sql" if component == "identity-preferences" else "cloud-ssa"
    if (report["functional"] != "verified" or report["deploymentSource"] != source
            or report["deployedAt"] is None):
        raise ValueError("unverified deployment")
    release = report["release"]
    receipt = report["receiptId"]
    when = _time(report["deployedAt"]).astimezone(timezone.utc).isoformat()
    if component == "identity-preferences":
        binding = report.get("clusterBindingDigest", "")
        if not re.fullmatch("[0-9a-f]{64}", binding) or report["deployedAt"] != when:
            raise ValueError("unbound SQL deployment")
        key = digest(canonical([binding, release, environment, when]))
    else:
        key = digest(canonical([receipt, release, environment]))
    slug = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}"
    if (report["deploymentAccepted"] is not True or report["deploymentKey"] != key
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", receipt)
            or not re.fullmatch(slug, component) or not re.fullmatch(slug, environment)
            or not re.fullmatch(re.escape(component) + "@[0-9a-f]{40}", release)
            or report["environment"] != environment or str(journal) in ("", ":memory:")):
        raise ValueError("unbound deployment")
    results = {"sentryDeployRecorded": False, "posthogAnnotationRecorded": False}
    org, project = env.get("SENTRY_ORG", ""), env.get("SENTRY_PROJECT", "")
    host, number = env.get("POSTHOG_HOST"), env.get("POSTHOG_PROJECT_ID", "")
    # Only a one-way marker tag and reviewed public release metadata leave the runner.
    tag = digest(canonical(["marker-v1", key])).split(":")[1]
    targets = []
    if re.fullmatch(slug, org) and re.fullmatch(slug, project):
        targets.append(("sentryDeployRecorded",
                        f"https://sentry.io/api/0/organizations/{org}/releases/{release}/deploys/",
                        env.get("SENTRY_AUTH_TOKEN"),
                        dict(name=f"{project}-{tag}", projects=[project], dateFinished=when, environment=environment)))
    if host in ("https://eu.posthog.com", "https://us.posthog.com") and re.fullmatch("[1-9][0-9]*", number):
        targets.append(("posthogAnnotationRecorded", f"{host}/api/projects/{number}/annotations/",
                        env.get("POSTHOG_PERSONAL_API_KEY"),
                        dict(content=f"{release} {environment} {tag}", date_marker=when, scope="project")))
    with closing(sqlite3.connect(journal)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS markers (marker TEXT PRIMARY KEY)")
        for field, url, token, payload in targets:
            try:
                results[field] = _record_one(db, url, token, payload, request)
            except (OSError, HTTPException, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
                # Provider errors can carry sensitive headers or response bodies.
                continue
    return results
