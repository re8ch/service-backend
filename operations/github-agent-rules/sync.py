#!/usr/bin/env python3
"""Distribute the canonical agent operating rules to every enterprise repository.

The block in contracts/agent-operating-rules/owner-approval.md is kept, between
markers, in each repository's AGENTS.md (read by Codex and most agents) and
reached from CLAUDE.md (read by Claude Code): a missing CLAUDE.md becomes
`@AGENTS.md`, an existing one that does not import AGENTS.md gets the block.

The Delivery App writes the change on an Issue-numbered branch and opens a pull
request; agent-merge-broker merges it once the repository's checks pass, so
repository rulesets and CI still apply. Re-running is idempotent: repositories
already carrying the current block are reported as current.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import http.client
import importlib.util
import json
import os
import sys
import urllib.parse
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location("enterprise_app_rollout", ROOT / "operations/github-enterprise-apps/rollout.py")
rollout = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rollout)
_CONTEXT_SPEC = importlib.util.spec_from_file_location("rules_context_intake", ROOT / "operations/github-transaction-context/intake.py")
intake = importlib.util.module_from_spec(_CONTEXT_SPEC)
_CONTEXT_SPEC.loader.exec_module(intake)

RULES = ROOT / "contracts/agent-operating-rules/owner-approval.md"
BEGIN = "<!-- re8ch:agent-operating-rules:begin (managed by re8ch/service-backend agent-rules-sync; edit there) -->"
END = "<!-- re8ch:agent-operating-rules:end -->"
BRANCH = "codex/agent-operating-rules"
BOT_LOGIN = "re8ch-enterprise-delivery[bot]"
CONTEXT_BOT_LOGIN = "re8ch-enterprise-collaboration[bot]"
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


def open_pr(api, repo: str, owner: str, branch: str = BRANCH) -> dict | None:
    pulls = api.request(f"/repos/{repo}/pulls?state=open&head={owner}:{urllib.parse.quote(branch, safe='')}")
    if len(pulls) > 1:
        raise RuntimeError("multiple rule pull requests share a head branch")
    return pulls[0] if pulls else None


def requirement_project(api, repo: str, ref: str) -> dict | None:
    for path in ("governance/context.json", ".github/context.json"):
        file = read_file(api, repo, path, ref)
        if not file or file["type"] != "file":
            continue
        context = json.loads(file["text"])
        if not isinstance(context, dict):
            raise ValueError("repository context must be an object")
        projects = context.get("requirementProjects", [])
        if not isinstance(projects, list) or any(not isinstance(item, dict) for item in projects):
            raise ValueError("requirementProjects must be a list of Project declarations")
        if not projects:
            continue
        completeness = context.get("contextCompleteness", {})
        if not isinstance(completeness, dict):
            raise ValueError("contextCompleteness must be an object")
        project_policy = {
            "optionalProjectFields": completeness.get("projectFieldsAreOptionalBindings") is True,
            "allowedProjectIds": [item["id"] for item in projects if isinstance(item.get("id"), str)],
            "allowedProjectLabels": [item["label"] for item in projects if isinstance(item.get("label"), str)],
        }
        for category in ("other", "governance"):
            matching = [item for item in projects if item.get("class") == category]
            if len(matching) > 1:
                raise RuntimeError("repository requirement Project is ambiguous; no context exemption applied")
            if len(matching) == 1:
                return {**matching[0], **project_policy}
        if len(projects) == 1:
            return {**projects[0], **project_policy}
        raise RuntimeError("repository requirement Project is ambiguous; no context exemption applied")
    return None


def rule_issue(api, repo: str, rules: str, project: dict | None) -> dict:
    marker = "<!-- re8ch:agent-rules:" + hashlib.sha256(rules.encode()).hexdigest()[:16] + " -->"
    matches = [issue for issue in api.pages(
        f"/repos/{repo}/issues?state=all&creator={urllib.parse.quote(CONTEXT_BOT_LOGIN, safe='')}"
    ) if "pull_request" not in issue and marker in (issue.get("body") or "")]
    if len(matches) > 1:
        raise RuntimeError("multiple Issues claim this rule revision")
    if matches:
        require_issue_disposition(matches[0])
        return matches[0]
    body = (
        f"{marker}\nParent Issue: re8ch/service-backend#4639\n\n"
        "Adopt the canonical AI tool publication and owner-approval rules from "
        "re8ch/service-backend contracts/agent-operating-rules/owner-approval.md. "
        "Preserve repository-specific instructions and all existing checks. "
        "Acceptance requires signed commits, complete repository context and actual merge; "
        "opening this Issue or a PR does not establish adoption.\n"
        "Scope: only the managed instruction block and Claude import. Authority: the protected canonical rule source. "
        "Dependencies: existing Collaboration context owner and Delivery publisher. Time: GitHub creation/update timestamps; "
        "acceptance: reviewed PR, complete context and verified merge. Dynamic evidence: re8ch/service-backend#4364. "
        "Provenance: generated contemporaneously for the source revision identified by this marker.\n"
    )
    data = {"title": TITLE, "body": body}
    if project:
        if not all(isinstance(project.get(key), str) and project[key].strip() for key in ("label", "title", "url")):
            raise RuntimeError("declared requirement Project lacks its label, title or URL")
        data["body"] += f"\nProject: {project['title']} — {project['url']}\n"
        data["labels"] = [project["label"]]
    return api.request(f"/repos/{repo}/issues", method="POST", data=data)


def require_issue_disposition(issue: dict) -> None:
    labels = {item["name"].casefold() for item in issue.get("labels", []) if isinstance(item, dict)}
    if issue["state"] != "open" or issue.get("locked") or labels & {"hold", "do-not-merge"}:
        raise RuntimeError("the rule Issue is closed or held; preserve its disposition")


def refresh_issue_disposition(api, repo: str, issue: dict) -> None:
    fresh = api.request(f"/repos/{repo}/issues/{issue['number']}")
    require_issue_disposition(fresh)
    if fresh["number"] != issue["number"] or fresh.get("user", {}).get("login") != CONTEXT_BOT_LOGIN:
        raise RuntimeError("rule Issue ownership changed")


def without_managed_block(text: str) -> str:
    start, end = text.find(BEGIN[:40]), text.find(END)
    if start != -1 and end > start:
        text = text[:start] + text[end + len(END):]
    return text.strip()


def verify_instruction_edits(api, repo: str, paths: list[str], base_ref: str, head_ref: str) -> None:
    if not paths or any(path not in {"AGENTS.md", "CLAUDE.md"} for path in paths):
        raise RuntimeError("rule proposal has unrelated files; preserve it for review")
    for path in paths:
        base = read_file(api, repo, path, base_ref)
        head = read_file(api, repo, path, head_ref)
        if not head or head["type"] != "file" or (base and base["type"] != "file"):
            raise RuntimeError("rule proposal changes a non-regular instruction file")
        expected = without_managed_block(base["text"]) if base else (
            "# Agent instructions" if path == "AGENTS.md" else CLAUDE_IMPORT
        )
        if without_managed_block(head["text"]) != expected:
            raise RuntimeError("rule proposal has unrelated instruction edits; preserve it for review")


def comparison_base(comparison: dict) -> str:
    base = (comparison.get("merge_base_commit") or {}).get("sha")
    if not isinstance(base, str) or not base:
        raise RuntimeError("rule proposal has no verifiable common base")
    return base


def verify_rule_pr(api, repo: str, pr: dict, default_branch: str) -> None:
    labels = {label["name"].casefold() for label in pr.get("labels", [])}
    if pr.get("draft") or pr.get("locked") or labels & {"hold", "do-not-merge"}:
        raise RuntimeError("rule proposal is held; preserve its disposition")
    if (pr["base"].get("ref") != default_branch
            or (pr["base"].get("repo") or {}).get("full_name") != repo):
        raise RuntimeError("rule proposal does not target this repository's default branch")
    if (pr["user"]["login"] != BOT_LOGIN or (pr["head"].get("repo") or {}).get("full_name") != repo
            or pr["title"] != TITLE):
        raise RuntimeError("legacy rule PR is not the expected Delivery-owned proposal")
    opinions = {}
    for review in api.pages(f"/repos/{repo}/pulls/{pr['number']}/reviews"):
        if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            user = review.get("user") or {}
            reviewer = user.get("id") or user.get("login")
            if reviewer is None:
                raise RuntimeError("rule proposal has an unattributed review disposition")
            opinions[reviewer] = review["state"]
    if "CHANGES_REQUESTED" in opinions.values():
        raise RuntimeError("rule proposal has unresolved requested changes; preserve its review gate")
    files = api.pages(f"/repos/{repo}/pulls/{pr['number']}/files")
    if any(item.get("status") not in {"added", "modified"} or item.get("previous_filename") for item in files):
        raise RuntimeError("rule proposal renames or removes unrelated content; preserve it for review")
    comparison = api.request(f"/repos/{repo}/compare/{pr['base']['sha']}...{pr['head']['sha']}")
    verify_instruction_edits(api, repo, [item["filename"] for item in files],
                             comparison_base(comparison), pr["head"]["sha"])


def close_legacy_pr(api, repo: str, pr: dict, issue: dict, branch: str, default_branch: str) -> dict:
    fresh = api.request(f"/repos/{repo}/pulls/{pr['number']}")
    if (fresh["state"] != "open" or fresh["head"]["sha"] != pr["head"]["sha"]
            or fresh["head"]["ref"] != pr["head"]["ref"]
            or api.request(f"/repos/{repo}")["default_branch"] != default_branch):
        raise RuntimeError("legacy rule PR changed during contextual migration")
    verify_rule_pr(api, repo, fresh, default_branch)
    api.request(f"/repos/{repo}/issues/{pr['number']}/comments", method="POST", data={
        "body": f"Superseded by the Issue-numbered rule branch `{branch}`, closing Issue #{issue['number']}. "
                "The legacy branch and this review history are retained. No repository check is waived."
    })
    return api.request(f"/repos/{repo}/pulls/{pr['number']}", method="PATCH", data={"state": "closed"})


def restore_legacy_pr(api, repo: str, closed: dict, default_branch: str) -> None:
    fresh = api.request(f"/repos/{repo}/pulls/{closed['number']}")
    if (fresh["state"] != "closed" or fresh.get("merged_at")
            or fresh.get("updated_at") != closed.get("updated_at")
            or fresh["head"]["sha"] != closed["head"]["sha"]):
        raise RuntimeError("legacy PR changed after closure; no automatic restoration")
    verify_rule_pr(api, repo, fresh, default_branch)
    api.request(f"/repos/{repo}/pulls/{closed['number']}", method="PATCH", data={"state": "open"})
    api.request(f"/repos/{repo}/issues/{closed['number']}/comments", method="POST", data={
        "body": "Replacement PR creation was definitively rejected. This original proposal was restored; "
                "its review history and the prepared Issue-numbered branch remain available."
    })


def sync_repo(api, repo: dict, rules: str, apply: bool, *, context_api=None, context_reconcile=None) -> dict:
    name, base = repo["full_name"], repo["default_branch"]
    result = {"repo": name}
    files = {path: read_file(api, name, path, base) for path in ("AGENTS.md", "CLAUDE.md")}
    changes = desired(files, rules)
    if not changes:
        result["action"] = "current"
        return result
    # Confirm a real default-branch commit before creating an Issue or branch.
    head = api.request(f"/repos/{name}/git/ref/heads/{urllib.parse.quote(base, safe='')}")["object"]["sha"]
    result["action"], result["files"] = "update", sorted(changes)
    if not apply:
        return result
    if context_api is None or context_reconcile is None:
        raise RuntimeError("Collaboration Issue context binding is unavailable; Delivery permissions are unchanged")
    owner = repo["owner"]["login"]
    legacy = open_pr(api, name, owner)
    if legacy:
        verify_rule_pr(api, name, legacy, base)
    project = requirement_project(api, name, base)
    issue = rule_issue(context_api, name, rules, project)
    refresh_issue_disposition(context_api, name, issue)
    context = context_reconcile(name, issue["number"], project)
    if not context or context.get("verified") is not True:
        raise RuntimeError("native Issue and Project context has not been verified")
    project = {**(project or {}), **context["project"]}
    result["contextVerified"] = True
    refresh_issue_disposition(context_api, name, issue)
    branch = f"codex/{issue['number']}-agent-operating-rules"
    result["issue"] = issue["html_url"]
    pr = open_pr(api, name, owner, branch)
    if pr:
        verify_rule_pr(api, name, pr, base)
    try:
        api.request(f"/repos/{name}/git/ref/heads/{urllib.parse.quote(branch, safe='')}")
    except rollout.HTTPError as exc:
        if exc.status != 404:
            raise
        api.request(f"/repos/{name}/git/refs", method="POST", data={"ref": f"refs/heads/{branch}", "sha": head})
    else:
        if not pr:
            compare = api.request(f"/repos/{name}/compare/{head}...{urllib.parse.quote(branch, safe='')}")
            if (any(item["filename"] not in {"AGENTS.md", "CLAUDE.md"} for item in compare.get("files", []))
                    or any((commit.get("author") or {}).get("login") != BOT_LOGIN
                           or not commit.get("commit", {}).get("verification", {}).get("verified")
                           for commit in compare.get("commits", []))):
                raise RuntimeError("occupied rule branch is not a verified Delivery-only proposal")
            if compare.get("total_commits", len(compare.get("commits", []))) != len(compare.get("commits", [])):
                raise RuntimeError("occupied rule branch comparison is incomplete")
            if compare.get("files"):
                verify_instruction_edits(api, name, [item["filename"] for item in compare["files"]],
                                         comparison_base(compare), branch)
    files = {path: read_file(api, name, path, branch) for path in ("AGENTS.md", "CLAUDE.md")}
    changes = desired(files, rules)
    for path, text in sorted(changes.items()):
        data = {"message": f"{TITLE}: {path} (#{issue['number']})", "branch": branch,
                "content": base64.b64encode(text.encode()).decode()}
        if files.get(path) and files[path].get("sha"):
            data["sha"] = files[path]["sha"]
        api.request(f"/repos/{name}/contents/{path}", method="PUT", data=data)
    refresh_issue_disposition(context_api, name, issue)
    closed = None
    if legacy:
        closed = close_legacy_pr(api, name, legacy, issue, branch, base)
        result["superseded"] = legacy["html_url"]
    body = (f"Closes #{issue['number']}\nParent Issue: re8ch/service-backend#4639\n\n"
                "Adds the enterprise owner-approval and database-Catalog publication rules to `AGENTS.md`, and reaches them from "
                "`CLAUDE.md`. Source: `re8ch/service-backend` `contracts/agent-operating-rules/owner-approval.md` "
                "(edit there; this block is regenerated). All repository context and CI checks still apply.")
    if project:
        body += f"\n\nProject: {project['title']} — {project['url']}\n"
    if not pr:
        try:
            pr = api.request(f"/repos/{name}/pulls", method="POST",
                             data={"title": TITLE, "head": branch, "base": base, "body": body})
        except rollout.HTTPError as error:
            recovered = open_pr(api, name, owner, branch)
            if recovered:
                verify_rule_pr(api, name, recovered, base)
                pr = recovered
            else:
                if closed and error.status in {400, 401, 403, 404, 422}:
                    restore_legacy_pr(api, name, closed, base)
                raise
    else:
        existing = pr.get("body") or ""
        additions = []
        if f"Closes #{issue['number']}\n" not in existing + "\n":
            additions.append(f"Closes #{issue['number']}")
        if project and project["url"] not in existing:
            additions.append(f"Project: {project['title']} — {project['url']}")
        if additions:
            api.request(f"/repos/{name}/pulls/{pr['number']}", method="PATCH",
                         data={"body": existing.rstrip() + "\n\n" + "\n".join(additions)})
    result["pr"] = pr["html_url"]
    return result


def run(tokens: dict[str, str], orgs: list[str], rules: str, apply: bool, limit: int,
        *, context_tokens: dict[str, str] | None = None) -> list[dict]:
    results: list[dict] = []
    for org in orgs:
        token = tokens.get(org)
        if not token:
            results.append({"repo": f"{org}/*", "action": "error", "error": "Delivery App not installed"})
            continue
        api = rollout.Client(token, "token")
        context_token = (context_tokens or {}).get(org)
        context_api = rollout.Client(context_token, "token") if context_token else None
        reconcile_context = (lambda repository, number, project: reconcile_rule_context(
            context_token, repository, number, project)) if context_token else None
        for repo in api.pages("/installation/repositories", "repositories"):
            if repo["owner"]["login"] != org or repo["archived"] or repo["fork"] or repo.get("disabled"):
                continue
            if apply and limit and sum(r["action"] == "update" for r in results) >= limit:
                results.append({"repo": repo["full_name"], "action": "deferred"})
                continue
            try:
                results.append(sync_repo(api, repo, rules, apply, context_api=context_api,
                                         context_reconcile=reconcile_context))
            except rollout.HTTPError as exc:
                if exc.status == 409 and "git repository is empty" in str(exc).lower():
                    results.append({"repo": repo["full_name"], "action": "empty"})
                else:
                    results.append({"repo": repo["full_name"], "action": "error", "error": str(exc)[:200]})
            except (RuntimeError, KeyError, ValueError) as exc:
                results.append({"repo": repo["full_name"], "action": "error", "error": str(exc)[:200]})
            except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
                results.append({"repo": repo["full_name"], "action": "error",
                                "error": f"context transport failed: {type(exc).__name__}"})
    return results


def reconcile_rule_context(token: str, repository: str, number: int, project: dict | None) -> dict:
    owner = repository.split("/", 1)[0]
    if project:
        parts = urllib.parse.urlsplit(project["url"])
        path = parts.path.strip("/").split("/")
        if parts.scheme != "https" or parts.netloc != "github.com" or len(path) != 4 or path[:2] != ["orgs", owner] or path[2] != "projects":
            raise RuntimeError("declared Project is outside the context owner's organization")
        project_number = int(path[3])
    elif repository == "re8ch/service-backend":
        project_number = intake.PROJECT_NUMBER
        project = {"optionalProjectFields": False}
    else:
        data = intake.request(token, "query($owner:String!){organization(login:$owner){projectsV2(first:100){nodes{id number title url closed} pageInfo{hasNextPage}}}}", {"owner": owner})
        projects = data["organization"]["projectsV2"]
        matching = [item for item in projects["nodes"] if not item["closed"] and item["title"].casefold() == "others"]
        if projects["pageInfo"]["hasNextPage"] or len(matching) != 1:
            raise RuntimeError("no unique existing Others Project; explicit repository context is required")
        project = {**matching[0], "optionalProjectFields": True}
        project_number = project["number"]
    return intake.reconcile(token, repository, number, dt.datetime.now(dt.timezone.utc).date(), owner,
                            project_number, optional_project_fields=project.get("optionalProjectFields", False),
                            verify=True, preserve_existing_type=True, expected_project_id=project.get("id"),
                            allowed_project_ids=set(project.get("allowedProjectIds", [])),
                            allowed_project_numbers=set(json.loads((ROOT / "operations/github-transaction-context/config.json").read_text())["approvedProjectNumbers"]) if repository == "re8ch/service-backend" else None,
                            expected_project_label=project.get("label"),
                            allowed_project_labels=set(project.get("allowedProjectLabels", [])))


def context_owner_tokens(app_id: str, key_file: str) -> dict[str, str]:
    """Use the existing Issue/Project context owner, never escalate Delivery."""
    if not app_id or not key_file or not os.path.isfile(key_file):
        return {}
    jwt = rollout.app_jwt(app_id, key_file)
    api = rollout.Client(jwt)
    if f"{api.request('/app').get('slug')}[bot]" != CONTEXT_BOT_LOGIN:
        raise RuntimeError("Issue context credential does not belong to the declared Collaboration App")
    tokens = {}
    for installation in api.pages("/app/installations"):
        if installation.get("target_type") != "Organization" or installation.get("suspended_at"):
            continue
        requested = {"issues": "write", "organization_projects": "write"}
        value = api.request(f"/app/installations/{installation['id']}/access_tokens", method="POST",
                            data={"permissions": requested})
        token = value["token"]
        print(f"::add-mask::{token}", flush=True)
        permissions = value.get("permissions", {})
        if any(permissions.get(key) != value for key, value in requested.items()) or set(permissions) - {*requested, "metadata"}:
            rollout.Client(token, "token").request("/installation/token", method="DELETE")
            raise RuntimeError("context token did not retain the requested Issue/Project permission boundary")
        tokens[installation["account"]["login"]] = token
    return tokens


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
    context_tokens = context_owner_tokens(os.environ.get("COLLABORATION_APP_ID", ""),
                                         os.environ.get("CONTEXT_KEY_FILE", "")) if mode == "apply" else {}
    wanted = [o.strip() for o in os.environ.get("RULES_ORGANIZATIONS", "").split(",") if o.strip()]
    orgs = sorted(o for o in tokens if not wanted or o in wanted) + [o for o in wanted if o not in tokens]
    results = run(tokens, orgs, rules, mode == "apply", int(os.environ.get("RULES_LIMIT", "0") or 0),
                  context_tokens=context_tokens)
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
