#!/usr/bin/env python3
"""Keep deployment Environments free of human reviewer clicks, enterprise-wide.

Runs only from this repository's default branch with the Enterprise Governance
App (repository administration). For every repository the App can reach in
every enterprise organization it reads each Environment and plans:

  remove-reviewers         drop the required_reviewers rule, keep wait timer,
                           admin-bypass and deployment ref policy exactly
  remove-reviewers+ref     same, and because the Environment had no deployment
                           ref policy, restrict it to the default branch so the
                           gate still only accepts reviewed refs
  keep                     listed in policy.json keepHumanReview
  ok                       no human reviewer rule

apply performs the plan and reads every changed Environment back. It never
deletes an Environment, a secret or a variable.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("enterprise_app_rollout", HERE.parent / "github-enterprise-apps/rollout.py")
rollout = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rollout)


def load_policy(path: Path = HERE / "policy.json") -> dict:
    policy = json.loads(path.read_text(encoding="utf-8"))
    if policy.get("humanReviewers") != "none":
        raise ValueError("policy.json humanReviewers must be 'none'")
    for entry in policy.get("keepHumanReview", []):
        if not entry.get("environment") or not entry.get("reason"):
            raise ValueError("keepHumanReview entries need environment (org/repo:env) and reason")
    return policy


def rule(env: dict, kind: str) -> dict | None:
    return next((r for r in env.get("protection_rules") or [] if r.get("type") == kind), None)


def plan_environment(repo: dict, env: dict, keep: set[str]) -> dict:
    key = f"{repo['full_name']}:{env['name']}"
    reviewers = rule(env, "required_reviewers")
    entry = {
        "environment": key,
        "reviewers": [r.get("reviewer", {}).get("login") or r.get("reviewer", {}).get("slug")
                      for r in (reviewers or {}).get("reviewers", [])],
        "branch_policy": env.get("deployment_branch_policy"),
        "custom_rules": [r.get("app", {}).get("slug") for r in env.get("protection_rules") or []
                         if r.get("type") not in ("required_reviewers", "wait_timer", "branch_policy")],
    }
    if not reviewers:
        entry["action"] = "ok"
    elif key in keep:
        entry["action"] = "keep"
    elif env.get("deployment_branch_policy"):
        entry["action"] = "remove-reviewers"
    else:
        entry["action"] = "remove-reviewers+ref"
    return entry


def update_body(env: dict, *, restrict_ref: bool) -> dict:
    timer = rule(env, "wait_timer")
    reviewers = rule(env, "required_reviewers") or {}
    branch_policy = env.get("deployment_branch_policy")
    if restrict_ref:
        branch_policy = {"protected_branches": False, "custom_branch_policies": True}
    return {
        "wait_timer": (timer or {}).get("wait_timer", 0),
        "prevent_self_review": reviewers.get("prevent_self_review", False),
        "reviewers": None,
        "deployment_branch_policy": branch_policy,
        "can_admins_bypass": env.get("can_admins_bypass", True),
    }


def apply_environment(api, repo: dict, env: dict, entry: dict) -> None:
    name = urllib.parse.quote(env["name"], safe="")
    path = f"/repos/{repo['full_name']}/environments/{name}"
    restrict = entry["action"] == "remove-reviewers+ref"
    api.request(path, method="PUT", data=update_body(env, restrict_ref=restrict))
    if restrict:
        api.request(f"{path}/deployment-branch-policies", method="POST",
                    data={"name": repo["default_branch"], "type": "branch"})
    after = api.request(path)
    if rule(after, "required_reviewers"):
        raise RuntimeError(f"{entry['environment']}: required reviewers still present after update")
    if restrict and not after.get("deployment_branch_policy"):
        raise RuntimeError(f"{entry['environment']}: deployment ref policy missing after update")
    entry["readback"] = {"protection_rules": [r.get("type") for r in after.get("protection_rules") or []],
                         "branch_policy": after.get("deployment_branch_policy"),
                         "can_admins_bypass": after.get("can_admins_bypass")}


def run(tokens: dict[str, str], orgs: list[str], policy: dict, mode: str) -> list[dict]:
    keep = {e["environment"] for e in policy.get("keepHumanReview", [])}
    results: list[dict] = []
    for org in orgs:
        token = tokens.get(org)
        if not token:
            results.append({"environment": f"{org}/*", "action": "error", "error": "Governance App not installed"})
            continue
        api = rollout.Client(token, "token")
        for repo in api.pages("/installation/repositories", "repositories"):
            if repo["archived"] or repo["owner"]["login"] != org:
                continue
            try:
                envs = api.request(f"/repos/{repo['full_name']}/environments?per_page=100").get("environments", [])
            except (rollout.HTTPError, RuntimeError) as exc:
                results.append({"environment": f"{repo['full_name']}:*", "action": "error", "error": str(exc)})
                continue
            for env in envs:
                entry = plan_environment(repo, env, keep)
                if mode == "apply" and entry["action"].startswith("remove-reviewers"):
                    try:
                        apply_environment(api, repo, env, entry)
                        entry["applied"] = True
                    except (rollout.HTTPError, RuntimeError) as exc:
                        entry["applied"] = False
                        entry["error"] = str(exc)
                results.append(entry)
    return results


def markdown(results: list[dict], mode: str) -> str:
    gated = [r for r in results if r["action"] != "ok"]
    lines = [f"## Environment gates ({mode})", "",
             f"{len(results)} environments read, {len(gated)} with a human gate, keep or error.", "",
             "| environment | action | reviewers | ref policy | applied | note |", "|---|---|---|---|---|---|"]
    for r in gated:
        ref = r.get("branch_policy")
        ref_text = "none" if not ref else ("protected" if ref.get("protected_branches") else "custom")
        applied = {True: "yes", False: "FAILED"}.get(r.get("applied"), "")
        lines.append(f"| {r['environment']} | {r['action']} | {', '.join(filter(None, r.get('reviewers', [])))} "
                     f"| {ref_text} | {applied} | {r.get('error', '')} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    mode = os.environ.get("GATES_MODE", "plan")
    if mode not in ("plan", "apply"):
        raise ValueError("GATES_MODE must be plan or apply")
    policy = load_policy()
    tokens = rollout.org_tokens(os.environ["GOVERNANCE_APP_ID"], os.environ["GOVERNANCE_KEY_FILE"])
    wanted = [o.strip() for o in os.environ.get("GATES_ORGANIZATIONS", "").split(",") if o.strip()]
    orgs = sorted(o for o in tokens if not wanted or o in wanted) + [o for o in wanted if o not in tokens]
    results = run(tokens, orgs, policy, mode)
    with open(os.environ.get("GATES_REPORT", "environment-gates.json"), "w", encoding="utf-8") as fh:
        json.dump({"mode": mode, "results": results}, fh, indent=2)
    text = markdown(results, mode)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    if any(r["action"] == "error" or r.get("applied") is False for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, KeyError, ValueError) as exc:
        print(f"environment gates failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
