#!/usr/bin/env python3
"""Distribute the canonical agent operating rules to every enterprise repository.

The block in contracts/agent-operating-rules/owner-approval.md is kept, between
markers, in each repository's AGENTS.md (read by Codex and most agents) and
reached from CLAUDE.md (read by Claude Code): a missing CLAUDE.md becomes
`@AGENTS.md`, an existing one that does not import AGENTS.md gets the block.

The Delivery App writes the change on the bot branch BRANCH and opens a pull
request; agent-merge-broker merges it once the repository's checks pass, so
repository rulesets and CI still apply. Re-running is idempotent: repositories
already carrying the current block are reported as current.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location("enterprise_app_rollout", ROOT / "operations/github-enterprise-apps/rollout.py")
rollout = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rollout)

RULES = ROOT / "contracts/agent-operating-rules/owner-approval.md"
BEGIN = "<!-- re8ch:agent-operating-rules:begin (managed by re8ch/service-backend agent-rules-sync; edit there) -->"
END = "<!-- re8ch:agent-operating-rules:end -->"
BRANCH = "codex/agent-operating-rules"
TITLE = "docs(agents): sync owner approval rules"
CLAUDE_IMPORT = "@AGENTS.md"


def wrapped(rules: str) -> str:
    return f"{BEGIN}\n{rules.strip()}\n{END}\n"


def upsert(text: str, rules: str) -> str:
    block = wrapped(rules)
    start, end = text.find(BEGIN[:40]), text.find(END)
    if start != -1 and end > start:
        return text[:start] + block + text[end + len(END):].lstrip("\n")
    return text.rstrip("\n") + "\n\n" + block


def imports_agents(text: str) -> bool:
    return any(line.strip() == CLAUDE_IMPORT for line in text.splitlines())


def desired(files: dict[str, dict | None], rules: str) -> dict[str, str]:
    """Map path -> new content for files that must change. files[path] is
    None (missing) or {"type", "text"}; symlinks and other types are left alone."""
    changes: dict[str, str] = {}
    agents, claude = files.get("AGENTS.md"), files.get("CLAUDE.md")
    if agents is None:
        changes["AGENTS.md"] = "# Agent instructions\n\n" + wrapped(rules)
    elif agents["type"] == "file":
        new = upsert(agents["text"], rules)
        if new != agents["text"]:
            changes["AGENTS.md"] = new
    if claude is None:
        changes["CLAUDE.md"] = CLAUDE_IMPORT + "\n"
    elif claude["type"] == "file" and not imports_agents(claude["text"]):
        new = upsert(claude["text"], rules)
        if new != claude["text"]:
            changes["CLAUDE.md"] = new
    return changes


def read_file(api, repo: str, path: str, ref: str) -> dict | None:
    try:
        value = api.request(f"/repos/{repo}/contents/{path}?ref={urllib.parse.quote(ref, safe='')}")
    except rollout.HTTPError as exc:
        if exc.status == 404:
            return None
        raise
    if isinstance(value, list) or value.get("type") != "file":
        return {"type": "other", "text": "", "sha": None}
    text = base64.b64decode(value.get("content", "")).decode("utf-8", errors="replace")
    return {"type": "file", "text": text, "sha": value["sha"]}


def open_pr(api, repo: str, owner: str) -> dict | None:
    pulls = api.request(f"/repos/{repo}/pulls?state=open&head={owner}:{urllib.parse.quote(BRANCH, safe='')}")
    return pulls[0] if pulls else None


def sync_repo(api, repo: dict, rules: str, apply: bool) -> dict:
    name, base = repo["full_name"], repo["default_branch"]
    result = {"repo": name}
    pr = open_pr(api, name, repo["owner"]["login"])
    ref = BRANCH if pr else base
    files = {path: read_file(api, name, path, ref) for path in ("AGENTS.md", "CLAUDE.md")}
    changes = desired(files, rules)
    if not changes:
        result["action"] = "pr-open" if pr else "current"
        if pr:
            result["pr"] = pr["html_url"]
        return result
    result["action"], result["files"] = "update", sorted(changes)
    if not apply:
        return result
    if not pr:
        head = api.request(f"/repos/{name}/git/ref/heads/{urllib.parse.quote(base, safe='')}")["object"]["sha"]
        try:
            api.request(f"/repos/{name}/git/refs", method="POST", data={"ref": f"refs/heads/{BRANCH}", "sha": head})
        except rollout.HTTPError as exc:
            if exc.status != 422:
                raise
            api.request(f"/repos/{name}/git/refs/heads/{BRANCH}", method="PATCH", data={"sha": head, "force": True})
        files = {path: read_file(api, name, path, BRANCH) for path in changes}
    for path, text in sorted(changes.items()):
        data = {"message": f"{TITLE}: {path}", "branch": BRANCH,
                "content": base64.b64encode(text.encode()).decode()}
        if files.get(path) and files[path].get("sha"):
            data["sha"] = files[path]["sha"]
        api.request(f"/repos/{name}/contents/{path}", method="PUT", data=data)
    if not pr:
        body = ("Adds the enterprise owner-approval rule for agents to `AGENTS.md`, and reaches it from "
                "`CLAUDE.md`. Source: `re8ch/service-backend` `contracts/agent-operating-rules/owner-approval.md` "
                "(edit there; this block is regenerated). agent-merge-broker merges it once checks pass.")
        pr = api.request(f"/repos/{name}/pulls", method="POST",
                         data={"title": TITLE, "head": BRANCH, "base": base, "body": body})
    result["pr"] = pr["html_url"]
    return result


def run(tokens: dict[str, str], orgs: list[str], rules: str, apply: bool, limit: int) -> list[dict]:
    results: list[dict] = []
    for org in orgs:
        token = tokens.get(org)
        if not token:
            results.append({"repo": f"{org}/*", "action": "error", "error": "Delivery App not installed"})
            continue
        api = rollout.Client(token, "token")
        for repo in api.pages("/installation/repositories", "repositories"):
            if repo["owner"]["login"] != org or repo["archived"] or repo["fork"] or repo.get("disabled"):
                continue
            if not repo.get("size") and not repo.get("pushed_at"):
                continue
            if apply and limit and sum(r["action"] == "update" for r in results) >= limit:
                results.append({"repo": repo["full_name"], "action": "deferred"})
                continue
            try:
                results.append(sync_repo(api, repo, rules, apply))
            except rollout.HTTPError as exc:
                if exc.status == 409 and "empty" in str(exc).lower():
                    results.append({"repo": repo["full_name"], "action": "empty"})
                else:
                    results.append({"repo": repo["full_name"], "action": "error", "error": str(exc)[:200]})
            except (RuntimeError, KeyError) as exc:
                results.append({"repo": repo["full_name"], "action": "error", "error": str(exc)[:200]})
    return results


def markdown(results: list[dict], mode: str) -> str:
    counts: dict[str, int] = {}
    for r in results:
        counts[r["action"]] = counts.get(r["action"], 0) + 1
    lines = [f"## Agent rules sync ({mode})", "", ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())), "",
             "| repository | action | files | pull request / error |", "|---|---|---|---|"]
    for r in results:
        if r["action"] != "current":
            lines.append(f"| {r['repo']} | {r['action']} | {', '.join(r.get('files', []))} | {r.get('pr') or r.get('error', '')} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    mode = os.environ.get("RULES_MODE", "plan")
    if mode not in ("plan", "apply"):
        raise ValueError("RULES_MODE must be plan or apply")
    rules = RULES.read_text(encoding="utf-8")
    tokens = rollout.org_tokens(os.environ["DELIVERY_APP_ID"], os.environ["DELIVERY_KEY_FILE"])
    wanted = [o.strip() for o in os.environ.get("RULES_ORGANIZATIONS", "").split(",") if o.strip()]
    orgs = sorted(o for o in tokens if not wanted or o in wanted) + [o for o in wanted if o not in tokens]
    results = run(tokens, orgs, rules, mode == "apply", int(os.environ.get("RULES_LIMIT", "0") or 0))
    with open(os.environ.get("RULES_REPORT", "agent-rules-sync.json"), "w", encoding="utf-8") as fh:
        json.dump({"mode": mode, "results": results}, fh, indent=2)
    text = markdown(results, mode)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    if any(r["action"] == "error" for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, KeyError, ValueError) as exc:
        print(f"agent rules sync failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
