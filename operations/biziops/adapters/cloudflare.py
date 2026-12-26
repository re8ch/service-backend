"""Read Cloudflare's native zone analytics without reshaping its metrics."""

from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.request
from typing import Any


ENDPOINT = "https://api.cloudflare.com/client/v4/graphql"
QUERY_NAME = "Re8chZoneHttpRequests"
QUERY = """query Re8chZoneHttpRequests($zoneTag: string!, $since: Date!, $until: Date!) {
  viewer {
    zones(filter: {zoneTag: $zoneTag}) {
      httpRequests1dGroups(
        limit: 10000
        filter: {date_geq: $since, date_leq: $until}
        orderBy: [date_ASC]
      ) {
        dimensions { date }
        sum {
          bytes
          cachedBytes
          cachedRequests
          encryptedBytes
          encryptedRequests
          pageViews
          requests
          threats
        }
        uniq { uniques }
      }
    }
  }
}"""
USER_AGENT = "RE8CH-BiziOps-Observer/0.1 (+https://github.com/re8ch/service-backend)"


def _period(today: dt.date | None = None, days: int = 30) -> tuple[str, str]:
    if days < 1:
        raise ValueError("days must be positive")
    until = today or dt.datetime.now(dt.timezone.utc).date()
    return (until - dt.timedelta(days=days - 1)).isoformat(), until.isoformat()


def graphql_request(
    token: str,
    payload: dict[str, Any],
    timeout: float,
    endpoint: str = ENDPOINT,
) -> dict[str, Any]:
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                value = json.load(response)
                if not isinstance(value, dict):
                    raise ValueError("Cloudflare GraphQL response must be an object")
                return value
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
    raise RuntimeError("unreachable")


def observe_zone(
    token: str | None,
    zone_tag: str | None,
    *,
    hostname: str = "re8ch.com",
    since: str | None = None,
    until: str | None = None,
    today: dt.date | None = None,
    timeout: float = 30,
    endpoint: str = ENDPOINT,
) -> dict[str, Any]:
    """Return one attributable Cloudflare observation in provider-native shape.

    `data` is deliberately not converted to generic pageview or visitor fields.
    Cloudflare remains authoritative for the GraphQL fields named in `query`.
    """

    missing = [
        name
        for name, value in (("CLOUDFLARE_API_TOKEN", token), ("CLOUDFLARE_ZONE_ID", zone_tag))
        if not value
    ]
    if missing:
        return {
            "provider": "cloudflare",
            "state": "unconfigured",
            "missing": missing,
        }

    if bool(since) != bool(until):
        raise ValueError("since and until must be supplied together")
    if since is None:
        since, until = _period(today)

    # The zone tag is the GraphQL isolation boundary. Cloudflare's
    # httpRequests1dGroups filter does not expose clientRequestHTTPHost.
    variables = {"zoneTag": zone_tag, "since": since, "until": until}
    payload = {
        "operationName": QUERY_NAME,
        "query": QUERY,
        "variables": variables,
    }
    evidence = {
        "provider": "cloudflare",
        "authority": "Cloudflare GraphQL Analytics API",
        "resource": {"zoneTag": zone_tag, "hostname": hostname},
        "query": {
            "operationName": QUERY_NAME,
            "variables": variables,
            "document": QUERY,
        },
    }
    try:
        response = graphql_request(token, payload, timeout, endpoint)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        return {**evidence, "state": "error", "error": type(error).__name__}

    if response.get("errors"):
        return {
            **evidence,
            "state": "error",
            "errors": response["errors"],
            "data": response.get("data"),
        }
    if "data" not in response:
        return {**evidence, "state": "error", "error": "MissingData"}
    return {**evidence, "state": "observed", "data": response["data"]}
