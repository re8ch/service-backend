#!/usr/bin/env python3
"""Approve and merge agent-authored PRs once every check on the exact head passed.

Runs only from this repository's protected default branch with a short-lived
Enterprise Delivery App installation token. It never checks out or executes PR
content. GitHub still evaluates every ruleset atomically at merge time, so this
broker only removes the human click; it cannot bypass required checks,
signatures, linear history or conversation resolution.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def _load_identities():
    path = Path(__file__).resolve().parents[1] / "agent-gateway/identities.py"
    spec = importlib.util.spec_from_file_location("agent_gateway_identities", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


identities = _load_identities()

# Every organization in the re8ch enterprise; the Delivery App is installed on
# all of their repositories (see operations/github-enterprise-apps).
ALLOWED_ORGS = frozenset({
    "8iops", "advanced-fabrics", "aesthete-robotics", "among-clusters", "anycam-app",
    "anysiteonearth", "asymmachine", "baozou-ppt-studio", "bifurcate-systems", "biziops",
    "compocv", "expCEO", "farseer-video", "garageband-mcp", "helio-logistics", "jjklive",
    "lizhang-ledger", "motor-muscle-sim", "phonaid", "pillars-infra", "public-edge", "re8ch",
    "rover-apps", "siren-observer", "strata-silica",
})
AGENT_BRANCH_PREFIXES = ("claude/", "codex/")
OPT_IN_LABEL = "automerge"
HOLD_LABELS = frozenset({"hold", "do-not-merge"})
# Agent-branch PRs opened before rollout need the opt-in label so the broker
# never sweeps up an old backlog.
ROLLOUT_CUTOFF = "2026-12-10T18:00:00Z"
CHECK_NAME = "agent-merge-broker"
ACTIONS_APP_SLUG = "github-actions"
PASSING = frozenset({"success", "neutral", "skipped"})


class GitHub:
    def __init__(self, token: str):
        if not token:
            raise ValueError("installation token is required")
        self.token = token

    def request(self, path: str, *, method: str = "GET", data: dict | None = None) -> object:
        command = ["gh", "api", path, "-X", method, "-H", "Accept: application/vnd.github+json"]
        if data is not None:
            command.extend(["--input", "-"])
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
            result = subprocess.run(
                command,
                input=None if data is None else json.dumps(data),
                text=True,
                capture_output=True,
                timeout=45,
                env={**os.environ, "GH_TOKEN": self.token},
                check=False,
            )
            if result.returncode == 0:
                return json.loads(result.stdout) if result.stdout.strip() else {}
            if attempt == attempts - 1:
                raise RuntimeError(f"GitHub API {method} {path} failed: {result.stderr.strip()[:300]}")
            time.sleep(attempt + 1)
        raise AssertionError("unreachable")

    def get(self, path: str) -> object:
        return self.request(path)

    def pages(self, path: str) -> list:
        results = []
        for page in range(1, 101):
            join = "&" if "?" in path else "?"
            value = self.get(f"{path}{join}per_page=100&page={page}")
            items = value["repositories"] if isinstance(value, dict) and "repositories" in value else value
            if not isinstance(items, list):
                raise ValueError(f"expected a list from {path}")
            results.extend(items)
            if len(items) < 100:
                return results
        raise ValueError(f"pagination limit exceeded for {path}")


class PolicyGitHub(GitHub):
    """The governance credential can only read the two branch policy surfaces."""

    def request(self, path: str, *, method: str = "GET", data: dict | None = None) -> object:
        if method != "GET" or data is not None or not re.fullmatch(
            r"/repos/[^/]+/[^/]+/(?:rules/branches/[^?]+|branches/[^?]+/protection/required_pull_request_reviews)", path
        ):
            raise ValueError("governance policy identity is read-only and branch-policy scoped")
        return super().request(path)


def labels(pr: dict) -> set[str]:
    return {label["name"] for label in pr.get("labels", [])}


def selected(pr: dict, identity_data: dict | None = None) -> tuple[bool, str]:
    app_bot = identities.resolve(identity_data or identities.load(), pr["user"]["login"]).get("family", False)
    names = labels(pr)
    if names & HOLD_LABELS:
        return False, "held by label"
    if OPT_IN_LABEL in names:
        return True, "opted in by label"
    if app_bot:
        return True, "installed App family bot"
    if not pr["head"]["ref"].startswith(AGENT_BRANCH_PREFIXES):
        return False, "not an agent branch"
    if pr["created_at"] < ROLLOUT_CUTOFF:
        return False, "predates broker rollout"
    return True, "agent branch"


def checks_state(api: GitHub, repo: str, sha: str) -> tuple[str, str]:
    """Return (pass|pending|fail, reason) for every check on the exact head."""
    suites = api.get(f"/repos/{repo}/commits/{sha}/check-suites?per_page=100")["check_suites"]
    actions = [suite for suite in suites if suite.get("app", {}).get("slug") == ACTIONS_APP_SLUG]
    if not actions:
        return "pending", "no GitHub Actions check suite yet"
    if any(suite["status"] != "completed" for suite in actions):
        return "pending", "GitHub Actions still running"
    checks = api.get(f"/repos/{repo}/commits/{sha}/check-runs?filter=latest&per_page=100")
    if checks["total_count"] > 100:
        return "fail", "more than 100 check runs"
    runs = [run for run in checks["check_runs"] if run["name"] != CHECK_NAME]
    if any(run["status"] != "completed" for run in runs):
        return "pending", "checks still running"
    failed = sorted(run["name"] for run in runs if run["conclusion"] not in PASSING)
    if failed:
        return "fail", "failed checks: " + ", ".join(failed)
    if not any(run["conclusion"] == "success" for run in runs):
        return "pending", "no successful check yet"
    status = api.get(f"/repos/{repo}/commits/{sha}/status")
    if any(entry["state"] in ("failure", "error") for entry in status["statuses"]):
        return "fail", "failed commit status"
    if any(entry["state"] == "pending" for entry in status["statuses"]):
        return "pending", "commit status pending"
    return "pass", "all checks passed"


def required_human_approvals(api: GitHub, repo: dict) -> int | None:
    """Approvals the default branch demands, or None when it cannot be read.

    The broker's own approval must never stand in for a human review a branch
    requires, so any repository asking for approvals is left to people.
    """
    name, branch = repo["full_name"], repo["default_branch"]
    count = 0
    try:
        for rule in api.get(f"/repos/{name}/rules/branches/{branch}"):
            if rule.get("type") == "pull_request":
                count = max(count, rule.get("parameters", {}).get("required_approving_review_count", 0))
    except RuntimeError:
        return None
    try:
        reviews = api.get(f"/repos/{name}/branches/{branch}/protection/required_pull_request_reviews")
        count = max(count, reviews.get("required_approving_review_count", 0))
    except RuntimeError as exc:
        if "Branch not protected" not in str(exc) and "Not Found" not in str(exc) and "404" not in str(exc):
            return None
    return count


def guidance_path(path: str) -> bool:
    name = path.casefold().split("/")[-1]
    return name in {
        "agents.md", "agents.override.md", "claude.md", "claude.local.md",
        "memory.md", "gemini.md", "copilot-instructions.md",
        ".cursorrules", ".windsurfrules",
    } or any(folder in "/" + path.casefold() for folder in (
        "/.cursor/rules/", "/.devin/rules/", "/.claude/rules/", "/.github/instructions/", "/.windsurf/rules/",
    ))


def project_links(text: str, repo: dict) -> bool:
    name = repo["full_name"]
    org = name.split("/")[0]
    base = re.escape(f"https://github.com/{name}")
    destinations = {
        "Projects": re.escape(f"https://github.com/orgs/{org}/projects"),
        "Issues": base + "/issues",
        "Discussions": base + "/discussions",
        "Wiki": base + "/wiki(?:/Agent-context-sources)?",
        "Reviewed examples": base + re.escape("/pulls?q=is%3Apr+is%3Amerged"),
        "Project context": (rf"(?:{base}/(?:issues|discussions)|"
                            rf"https://github.com/orgs/{re.escape(org)}/discussions)/[1-9][0-9]*"),
        "Migration": base + r"/(?:issues|pull)/[1-9][0-9]*",
        "Repository history": base + "/commits/" + re.escape(repo["default_branch"]) + "/",
    }
    lines = text.split("\n")
    if lines[:2] != ["# Project links", ""] or lines[-1] or len(lines) < 4:
        return False
    for line in lines[2:-1]:
        match = re.fullmatch(r"- \[([A-Za-z ]+)\]\(([^()\s]+)\)", line)
        if not match or not re.fullmatch(destinations.pop(match[1], r"(?!)"), match[2]):
            return False
    return True


# These published plugin packages consume the same index under client-specific
# names. Existing aliases may only mirror the root blob, never carry extra text.
PLUGIN_INDEX_ALIASES = {
    "8iops/codex-admin-plugins": {
        "GEMINI.md", ".cursor/rules/re8ch-v3.mdc",
        ".github/copilot-instructions.md", ".devin/rules/re8ch-v3.md",
    },
    "8iops/re8ch-plugin": {"GEMINI.md"},
}


def navigation_allowed(api: GitHub, repo: dict, pr: dict) -> bool:
    prefix = f"/repos/{repo['full_name']}"
    pull = f"{prefix}/pulls/{pr['number']}"
    files = api.pages(pull + "/files")
    # The files API is paginated, capped and keyed by PR number, not commit.
    current = api.get(pull)
    if (not files or current.get("changed_files") != len(files)
            or current["head"]["sha"] != pr["head"]["sha"]
            or current["base"]["ref"] != repo["default_branch"]
            or current["base"]["sha"] != pr["base"]["sha"]):
        return False
    for item in files:
        path = item["filename"]
        if item["status"] == "removed" or not guidance_path(path):
            continue
        alias = path != "AGENTS.md"
        if alias and (item["status"] != "modified" or path not in
                      PLUGIN_INDEX_ALIASES.get(repo["full_name"], set())):
            return False
        tree = api.get(f"{prefix}/git/trees/{pr['head']['sha']}")
        if tree.get("truncated"):
            return False
        entry = next((x for x in tree["tree"] if x["path"] == "AGENTS.md"), None)
        if alias:
            subtree = tree
            for part in path.split("/")[:-1]:
                node = next((x for x in subtree["tree"] if x["path"] == part), None)
                if not node or node["mode"] != "040000":
                    return False
                subtree = api.get(f"{prefix}/git/trees/{node['sha']}")
                if subtree.get("truncated"):
                    return False
            leaf = next((x for x in subtree["tree"] if x["path"] == path.split("/")[-1]), None)
            if not leaf or leaf["mode"] != "100644" or leaf["sha"] != item.get("sha"):
                return False
        if (not entry or entry["mode"] != "100644" or entry["sha"] != item.get("sha")
                or entry.get("size", 4097) > 4096):
            return False
        blob = api.get(f"{prefix}/git/blobs/{entry['sha']}")
        if blob.get("encoding") != "base64":
            return False
        try:
            data = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
            if not project_links(data.decode("utf-8"), repo):
                return False
        except ValueError:
            return False
    return True


def evaluate(api: GitHub, repo: dict, pr: dict, identity_data: dict | None = None,
             *, policy_api: GitHub | None = None) -> tuple[str, str]:
    """Return (merge|wait|reject|skip, reason)."""
    identity_data = identity_data or identities.load()
    full_name = repo["full_name"]
    author = identities.resolve(identity_data, pr["user"]["login"])
    chosen, why = selected(pr, identity_data)
    if not chosen:
        return "skip", why
    if pr["draft"]:
        return "skip", "draft"
    if pr["base"]["ref"] != repo["default_branch"]:
        return "skip", "non-default base"
    if pr["head"]["repo"] is None or pr["head"]["repo"]["full_name"] != full_name:
        return "reject", "fork or missing head repository"
    if author["merge"] == "never":
        return "reject", f"author group {author['group']} may not auto-merge"
    commits = api.pages(f"/repos/{full_name}/pulls/{pr['number']}/commits")
    if not commits or any(not commit["commit"]["verification"]["verified"] for commit in commits):
        return "reject", "unsigned commit"
    reviews = api.pages(f"/repos/{full_name}/pulls/{pr['number']}/reviews")
    latest = {review["user"]["login"]: review["state"] for review in reviews}
    if "CHANGES_REQUESTED" in latest.values():
        return "reject", "outstanding change request"
    approvals = required_human_approvals(policy_api if policy_api is not None else api, repo)
    if approvals is None:
        return "skip", "cannot read the branch review requirement"
    if approvals > 0:
        return "skip", f"branch requires {approvals} human approval(s)"
    state, reason = checks_state(api, full_name, pr["head"]["sha"])
    if state == "pending":
        return "wait", reason
    if state == "fail":
        return "reject", reason
    if not navigation_allowed(api, repo, pr):
        return "reject", "incomplete file review or unsupported agent instructions; only root project links allowed"
    return "merge", reason


def publish_check(api: GitHub, repo: str, sha: str, decision: str, reason: str) -> None:
    data: dict = {"name": CHECK_NAME, "head_sha": sha, "output": {"title": "Agent merge broker", "summary": reason}}
    if decision == "wait":
        data["status"] = "in_progress"
    else:
        data["status"] = "completed"
        data["conclusion"] = "success" if decision == "merge" else "failure"
    runs = api.get(f"/repos/{repo}/commits/{sha}/check-runs?filter=latest&per_page=100")["check_runs"]
    existing = next((run for run in runs if run["name"] == CHECK_NAME), None)
    if existing and existing["status"] == data["status"] and existing.get("conclusion") == data.get("conclusion"):
        return
    api.request(f"/repos/{repo}/check-runs", method="POST", data=data)


def approve_and_merge(api: GitHub, repo: str, pr: dict, bot_login: str) -> str:
    number, sha = pr["number"], pr["head"]["sha"]
    fresh = api.get(f"/repos/{repo}/pulls/{number}")
    if fresh["state"] != "open" or fresh["draft"] or fresh["head"]["sha"] != sha:
        return "PR changed while evaluating"
    if (not selected(fresh)[0] or fresh["base"]["ref"] != pr["base"]["ref"]
            or fresh["head"]["repo"] is None or fresh["head"]["repo"]["full_name"] != repo):
        return "PR eligibility changed while evaluating"
    if fresh["base"]["sha"] != pr["base"]["sha"]:
        return "base changed after file review; waiting for a fresh comparison"
    if fresh.get("mergeable_state") == "behind":
        api.request(f"/repos/{repo}/pulls/{number}/update-branch", method="PUT", data={"expected_head_sha": sha})
        return "branch behind base; requested update, will merge after checks rerun"
    reviews = api.pages(f"/repos/{repo}/pulls/{number}/reviews")
    # Rules-sync PRs are authored by Delivery itself. GitHub forbids self-review;
    # evaluate() already required zero human approvals before reaching this path.
    own_pr = fresh["user"]["login"].casefold() == bot_login.casefold()
    if not own_pr and not any(r["user"]["login"] == bot_login and r["state"] == "APPROVED" and r.get("commit_id") == sha for r in reviews):
        api.request(
            f"/repos/{repo}/pulls/{number}/reviews",
            method="POST",
            data={"commit_id": sha, "event": "APPROVE",
                  "body": "Agent merge broker: trusted author, verified commits, every check on this exact head passed."},
        )
    try:
        result = api.request(
            f"/repos/{repo}/pulls/{number}/merge",
            method="PUT",
            data={"sha": sha, "merge_method": "squash", "commit_title": f"{fresh['title']} (#{number})"},
        )
    except RuntimeError as exc:
        return f"GitHub refused merge: {exc}"
    return "merged" if result.get("merged") else f"GitHub refused merge: {result.get('message', 'unknown')}"


def process_pr(api: GitHub, repo: dict, pr: dict, identity_data: dict, *,
               dry_run: bool, bot_login: str, policy_api: GitHub | None) -> int:
    full_name = repo["full_name"]
    decision, reason = evaluate(api, repo, pr, identity_data, policy_api=policy_api)
    if decision == "skip":
        if selected(pr, identity_data)[0]:
            print(f"{full_name}#{pr['number']}: skip: {reason}")
        return 0
    print(f"{full_name}#{pr['number']}: {decision}: {reason}")
    if dry_run:
        return 0
    publish_check(api, full_name, pr["head"]["sha"], decision, reason)
    if decision == "merge":
        outcome = approve_and_merge(api, full_name, pr, bot_login)
        print(f"{full_name}#{pr['number']}: {outcome}")
        return int(outcome == "merged")
    return 0


def run(api: GitHub, organization: str, *, dry_run: bool = False, bot_login: str = "",
        policy_api: GitHub | None = None) -> int:
    if organization not in ALLOWED_ORGS:
        raise ValueError("organization is not allowlisted")
    merged = 0
    failures = 0
    identity_data = identities.load()
    for repo in api.pages("/installation/repositories"):
        if repo["owner"]["login"] != organization or repo["archived"] or repo["disabled"]:
            continue
        full_name = repo["full_name"]
        for pr in api.pages(f"/repos/{full_name}/pulls?state=open"):
            try:
                merged += process_pr(api, repo, pr, identity_data, dry_run=dry_run,
                                     bot_login=bot_login, policy_api=policy_api)
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                failures += 1
                print(f"{full_name}#{pr['number']}: API failure; no further action on this PR: {exc}")
    if failures:
        raise RuntimeError(f"{organization}: {failures} PR API failure(s); merged={merged}; inspect individual outcomes")
    return merged


def main() -> None:
    organization = os.environ["BROKER_ORGANIZATION"]
    dry_run = os.environ.get("BROKER_DRY_RUN", "false").lower() == "true"
    bot_login = os.environ.get("BROKER_BOT_LOGIN", "re8ch-enterprise-delivery[bot]")
    policy = PolicyGitHub(os.environ.get("GH_POLICY_TOKEN", ""))
    merged = run(GitHub(os.environ["GH_TOKEN"]), organization, dry_run=dry_run,
                 bot_login=bot_login, policy_api=policy)
    print(f"{organization}: merged={merged} dry_run={dry_run}")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.TimeoutExpired, KeyError, ValueError) as exc:
        print(f"agent merge broker failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
