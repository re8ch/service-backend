#!/usr/bin/env python3
"""Agent gateway: act through the enterprise Apps for a token-authenticated caller.

The caller proves who it is with its own GitHub token: GitHub authenticates the
workflow_dispatch and records it as github.actor. The gateway resolves that
login in identities.yaml and applies the group's policy. The App token that
performs the action is minted inside the job and never returned to the caller.

Supported action: merge (repository, pull_request, head_sha).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


broker = _load("github_agent_merge_broker", "github-agent-merge/broker.py")
identities = broker.identities

REPO_PATTERN = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")


def merge(api, caller: dict, repository: str, number: int, head_sha: str, bot_login: str) -> tuple[str, str]:
    """Return (outcome, reason); outcome is merged|refused|waiting."""
    if caller["merge"] == "never":
        return "refused", f"group {caller['group']} may not merge"
    org = repository.split("/")[0]
    if org not in broker.ALLOWED_ORGS:
        return "refused", "organization is not in the enterprise allowlist"
    pr = api.get(f"/repos/{repository}/pulls/{number}")
    repo = api.get(f"/repos/{repository}")
    if pr["state"] != "open" or pr["draft"]:
        return "refused", "PR is not open and ready"
    if pr["head"]["sha"] != head_sha:
        return "refused", "head SHA changed; re-request with the current SHA"
    if pr["base"]["ref"] != repo["default_branch"]:
        return "refused", "PR does not target the default branch"
    if pr["head"]["repo"] is None or pr["head"]["repo"]["full_name"] != repository:
        return "refused", "fork PRs are not merged by the gateway"
    approvals = broker.required_human_approvals(api, repo)
    if approvals is None:
        return "refused", "cannot read the branch review requirement"
    if approvals > 0 and caller["group"] != "owner":
        return "refused", f"branch requires {approvals} human approval(s)"
    state, reason = broker.checks_state(api, repository, head_sha)
    if state == "fail":
        return "refused", reason
    if caller["merge"] == "when-green" and state != "pass":
        return "waiting", reason
    outcome = broker.approve_and_merge(api, repository, pr, bot_login)
    return ("merged" if outcome == "merged" else "refused"), outcome


def main() -> None:
    actor = os.environ["GATEWAY_ACTOR"]
    action = os.environ.get("GATEWAY_ACTION", "merge")
    repository = os.environ["GATEWAY_REPOSITORY"]
    head_sha = os.environ["GATEWAY_HEAD_SHA"].strip().lower()
    number = int(os.environ["GATEWAY_PULL_REQUEST"])
    if action != "merge":
        raise ValueError("only the merge action is supported")
    if not REPO_PATTERN.match(repository) or not SHA_PATTERN.match(head_sha):
        raise ValueError("repository must be owner/name and head_sha a 40-character SHA")
    caller = identities.resolve(identities.load(), actor)
    api = broker.GitHub(os.environ["GH_TOKEN"])
    outcome, reason = merge(api, caller, repository, number, head_sha,
                           os.environ.get("BROKER_BOT_LOGIN", "re8ch-enterprise-delivery[bot]"))
    record = {"caller": actor, "identity": caller["name"], "email": caller["email"], "group": caller["group"],
              "action": action, "repository": repository, "pull_request": number, "head_sha": head_sha,
              "outcome": outcome, "reason": reason}
    print(json.dumps(record))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### Agent gateway\n\n`{json.dumps(record)}`\n")
    if outcome == "refused":
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, KeyError, ValueError) as exc:
        print(f"agent gateway failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
