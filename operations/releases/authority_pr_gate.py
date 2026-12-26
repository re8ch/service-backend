#!/usr/bin/env python3
"""Wait for every authority PR check to finish successfully before merge."""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from typing import NamedTuple


ALLOWED_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}


class GateResult(NamedTuple):
    state: str
    details: tuple[str, ...] = ()


def evaluate(payload: dict) -> GateResult:
    state = payload.get("state")
    if state != "OPEN":
        return GateResult("failed", (f"PR state is {state!r}, expected 'OPEN'",))

    checks = payload.get("statusCheckRollup") or []
    if not checks:
        return GateResult("waiting", ("no checks reported yet",))

    failed = []
    pending = []
    for check in checks:
        name = check.get("name") or check.get("context") or "unnamed-check"
        status = check.get("status")
        conclusion = check.get("conclusion")
        if status != "COMPLETED":
            pending.append(f"{name}:{status or 'UNKNOWN'}")
        elif conclusion not in ALLOWED_CONCLUSIONS:
            failed.append(f"{name}:{conclusion or 'UNKNOWN'}")
    if failed:
        return GateResult("failed", tuple(sorted(failed)))
    if pending:
        return GateResult("waiting", tuple(sorted(pending)))
    return GateResult("ready")


def read_pr(repository: str, pull_request: int) -> dict:
    completed = subprocess.run(
        [
            "gh",
            "pr",
            "view",
            str(pull_request),
            "--repo",
            repository,
            "--json",
            "state,statusCheckRollup",
        ],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    )
    return json.loads(completed.stdout)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--pull-request", required=True, type=int)
    parser.add_argument("--attempts", type=int, default=90)
    parser.add_argument("--interval-seconds", type=int, default=10)
    args = parser.parse_args()
    if args.attempts < 1 or args.interval_seconds < 0:
        parser.error("attempts must be positive and interval-seconds must be non-negative")

    for attempt in range(1, args.attempts + 1):
        result = evaluate(read_pr(args.repository, args.pull_request))
        if result.state == "ready":
            print("All authority PR checks completed successfully.")
            return
        summary = ", ".join(result.details)
        if result.state == "failed":
            raise SystemExit(f"Authority PR check gate failed: {summary}")
        print(f"Authority PR checks pending ({attempt}/{args.attempts}): {summary}")
        if attempt < args.attempts:
            time.sleep(args.interval_seconds)
    raise SystemExit("Authority PR checks did not complete within the bounded wait.")


if __name__ == "__main__":
    main()
