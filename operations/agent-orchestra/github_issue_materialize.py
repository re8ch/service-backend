#!/usr/bin/env python3
"""Materialize one reviewed Agent Town task as a GitHub App-owned Issue."""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request


API = "https://api.github.com"
AGENT_REF = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("GitHub redirects are forbidden")


def request(path: str, token: str, method: str = "GET", body: dict | None = None):
    if not path.startswith("/"):
        raise ValueError("GitHub API path must be absolute")
    raw = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    req = urllib.request.Request(API + path, data=raw, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "re8ch-agent-town-collaboration",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as response:
        data = response.read()
    return json.loads(data) if data else {}


def marker(task_ref: str) -> str:
    return f"<!-- agent-town-task-ref:{task_ref} -->"


def find_issue(repository: str, task_ref: str, token: str) -> dict | None:
    expected = marker(task_ref)
    for page in range(1, 11):
        query = urllib.parse.urlencode({"state": "all", "per_page": 100, "page": page, "sort": "created", "direction": "desc"})
        issues = request(f"/repos/{repository}/issues?{query}", token)
        for issue in issues:
            if "pull_request" not in issue and expected in str(issue.get("body") or ""):
                return issue
        if len(issues) < 100:
            return None
    raise RuntimeError("idempotency scan exceeded 1000 Issues")


def materialize(repository: str, task_ref: str, agent_ref: str, title: str, body: str, source_url: str, token: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("invalid repository")
    if not 1 <= len(task_ref) <= 160 or "\n" in task_ref or "-->" in task_ref:
        raise ValueError("invalid task reference")
    if not AGENT_REF.fullmatch(agent_ref):
        raise ValueError("invalid agent reference")
    if not 1 <= len(title.strip()) <= 200:
        raise ValueError("invalid title")
    if source_url and not source_url.startswith("https://github.com/"):
        raise ValueError("source URL must be GitHub HTTPS")
    existing = find_issue(repository, task_ref, token)
    if existing:
        return {"created": False, "number": existing["number"], "url": existing["html_url"]}
    signature = "\n".join([
        marker(task_ref),
        "",
        body.strip(),
        "",
        "---",
        f"Agent: `{agent_ref}`",
        f"Task reference: `{task_ref}`",
        f"Source: {source_url or 'GitHub-native planner'}",
        "Identity: `re8ch-enterprise-collaboration[bot]`",
    ])
    issue = request(f"/repos/{repository}/issues", token, "POST", {
        "title": f"[{agent_ref}] {title.strip()}",
        "body": signature,
        "labels": ["agent-town"],
    })
    return {"created": True, "number": issue["number"], "url": issue["html_url"]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--task-ref", required=True)
    parser.add_argument("--agent-ref", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--body", required=True)
    parser.add_argument("--source-url", default="")
    args = parser.parse_args()
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        raise SystemExit("GH_TOKEN is required")
    result = materialize(args.repository, args.task_ref, args.agent_ref, args.title, args.body, args.source_url, token)
    print(json.dumps(result, separators=(",", ":")))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"issue_url={result['url']}\nissue_number={result['number']}\ncreated={str(result['created']).lower()}\n")


if __name__ == "__main__":
    main()
