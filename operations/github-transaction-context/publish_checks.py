#!/usr/bin/env python3
"""Publish transaction-context check runs on another organization's open PRs.

The App keys stay in this repository: a read token (Maintenance App) evaluates
Issue/Project context and a separate checks-write token (Governance App) writes
the result on each PR head SHA. A check run is only written when the head SHA
has no check of this name with the same conclusion, so scheduled scans stay
idempotent.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
import validate as context  # noqa: E402

CHECK_NAME = "transaction-context"


def rest(token: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    request = urllib.request.Request(
        f"https://api.github.com/{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "re8ch-transaction-context",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def outcome(pr: dict[str, Any], config: dict[str, Any]) -> tuple[str, str]:
    failures = context.validate(pr, config)
    if failures:
        return "failure", "\n".join(f"- {failure}" for failure in failures)
    return "success", f"PR #{pr['number']} has complete Issue and Project transaction context."


def already_published(runs: list[dict[str, Any]], conclusion: str) -> bool:
    return any(
        run.get("name") == CHECK_NAME and run.get("conclusion") == conclusion
        for run in runs
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--project-owner", required=True)
    parser.add_argument("--approved-project", type=int, action="append", required=True)
    parser.add_argument("--base", default="main")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    args = parser.parse_args()

    read_token = os.environ["GH_TOKEN"]
    checks_token = os.environ["GH_CHECKS_TOKEN"]
    owner, repo = args.repository.split("/", 1)
    config = context.load_config(args.config, args.project_owner, args.approved_project)
    base = urllib.parse.quote(args.base)
    pulls = rest(read_token, "GET", f"repos/{owner}/{repo}/pulls?state=open&base={base}&per_page=100")

    failed = 0
    for pull in pulls:
        sha = pull["head"]["sha"]
        pr = context.graphql(read_token, {"owner": owner, "repo": repo, "number": pull["number"]})
        conclusion, summary = outcome(pr, config)
        failed += conclusion == "failure"
        runs = rest(
            checks_token, "GET",
            f"repos/{owner}/{repo}/commits/{sha}/check-runs?check_name={CHECK_NAME}",
        ).get("check_runs", [])
        if already_published(runs, conclusion):
            print(f"#{pull['number']} {sha[:12]}: {conclusion} (unchanged)")
            continue
        rest(checks_token, "POST", f"repos/{owner}/{repo}/check-runs", {
            "name": CHECK_NAME,
            "head_sha": sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": {
                "title": "Issue and Project context " + ("complete" if conclusion == "success" else "incomplete"),
                "summary": summary,
            },
        })
        print(f"#{pull['number']} {sha[:12]}: {conclusion} (published)")
    print(f"{len(pulls)} open PRs scanned, {failed} incomplete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
