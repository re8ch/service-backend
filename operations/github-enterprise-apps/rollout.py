#!/usr/bin/env python3
"""Inventory and roll out Re8ch enterprise GitHub Apps across enterprise organizations.

Runs only from this repository's protected default branch. Authenticates as the
Enterprise Governance App on its enterprise installation (enterprise
organization installations: write) and uses the documented enterprise API to
list, install, or widen organization installations. Never deletes an
installation and never narrows repository selection.

Modes:
  inventory  read installable organizations, every App installation per
             organization, and each repository's default-branch merge gate.
  apply      for every organization and every requested App, install it with
             repository_selection=all, or widen a selected installation to all.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"
API_VERSION = "2022-11-28"
ENTERPRISE = "re8ch"
GOVERNANCE_INSTALLATION_ID = 180243962
# Registered enterprise Apps that are meaningful on organization repositories.
# Identity and Billing hold enterprise-only permissions and stay enterprise-installed.
KNOWN_CLIENT_IDS = {
    "re8ch-enterprise-governance": "Iv23lisQqGhMdC2A9WS3",
    "re8ch-enterprise-delivery": "Iv23lix94cleZd6YJknF",
    "re8ch-enterprise-security": "Iv23liPC1xcSV31hLtYs",
    "re8ch-enterprise-collaboration": "Iv23liUVHW1mE86ZnJwI",
    "re8ch-enterprise-developer-ai": "Iv23ctck17G3cAiX2iAY",
}
ENTERPRISE_ONLY = frozenset({"re8ch-enterprise-identity", "re8ch-enterprise-billing"})


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def app_jwt(app_id: str, key_file: str) -> str:
    now = int(time.time())
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    payload = b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}).encode())
    unsigned = f"{header}.{payload}"
    signature = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", key_file],
        input=unsigned.encode(), capture_output=True, check=True, timeout=30,
    ).stdout
    return f"{unsigned}.{b64url(signature)}"


class HTTPError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class Client:
    def __init__(self, token: str, scheme: str = "Bearer"):
        self.auth = f"{scheme} {token}"

    def request(self, path: str, *, method: str = "GET", data: dict | None = None) -> object:
        body = None if data is None else json.dumps(data).encode()
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
            req = urllib.request.Request(f"{API}{path}", data=body, method=method, headers={
                "Accept": "application/vnd.github+json",
                "Authorization": self.auth,
                "X-GitHub-Api-Version": API_VERSION,
                "Content-Type": "application/json",
                "User-Agent": "re8ch-enterprise-app-rollout",
            })
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    text = resp.read().decode()
                    return json.loads(text) if text.strip() else {}
            except urllib.error.HTTPError as exc:
                message = exc.read().decode(errors="replace")[:300]
                if exc.code < 500 or attempt == attempts - 1:
                    raise HTTPError(exc.code, message) from None
            except (urllib.error.URLError, ConnectionError) as exc:
                if attempt == attempts - 1:
                    raise RuntimeError(f"{method} {path}: {exc}") from None
            time.sleep(attempt + 1)
        raise AssertionError("unreachable")

    def pages(self, path: str, key: str | None = None) -> list:
        results: list = []
        for page in range(1, 101):
            join = "&" if "?" in path else "?"
            value = self.request(f"{path}{join}per_page=100&page={page}")
            items = value[key] if key else value
            if not isinstance(items, list):
                raise ValueError(f"expected a list from {path}")
            results.extend(items)
            if len(items) < 100:
                return results
        raise ValueError(f"pagination limit exceeded for {path}")


def installation_token(jwt: str, installation_id: int) -> str:
    value = Client(jwt).request(f"/app/installations/{installation_id}/access_tokens", method="POST", data={})
    token = value["token"]
    print(f"::add-mask::{token}", flush=True)
    return token


def org_tokens(app_id: str, key_file: str) -> dict[str, str]:
    """Mint one installation token per organization the App is installed on."""
    if not app_id or not key_file or not os.path.exists(key_file):
        return {}
    jwt = app_jwt(app_id, key_file)
    tokens = {}
    for inst in Client(jwt).pages("/app/installations"):
        if inst.get("target_type") == "Organization" and not inst.get("suspended_at"):
            tokens[inst["account"]["login"]] = installation_token(jwt, inst["id"])
    return tokens


def classify_gate(approvals: int | None, ci_gate: bool | None) -> str:
    if approvals is None or ci_gate is None:
        return "unknown"
    if approvals > 0:
        return f"needs-{approvals}-human-approval"
    return "ready" if ci_gate else "no-ci-gate"


def repo_gate(api: Client, repo: dict) -> dict:
    name, branch = repo["full_name"], repo["default_branch"]
    approvals, ci_gate = 0, False
    try:
        for rule in api.request(f"/repos/{name}/rules/branches/{branch}"):
            if rule["type"] == "pull_request":
                approvals = max(approvals, rule["parameters"].get("required_approving_review_count", 0))
            elif rule["type"] == "required_status_checks":
                ci_gate = ci_gate or bool(rule["parameters"].get("required_status_checks"))
    except HTTPError as exc:
        return {"repo": name, "gate": "unknown", "error": f"rulesets {exc.status}"}
    classic = "none"
    try:
        branch_info = api.request(f"/repos/{name}/branches/{branch}")
        if branch_info.get("protected"):
            classic = "protected"
            checks = branch_info.get("protection", {}).get("required_status_checks", {})
            ci_gate = ci_gate or bool(checks.get("contexts") or checks.get("checks"))
            try:
                reviews = api.request(f"/repos/{name}/branches/{branch}/protection/required_pull_request_reviews")
                approvals = max(approvals, reviews.get("required_approving_review_count", 0))
            except HTTPError as exc:
                if exc.status != 404:
                    approvals = None if approvals == 0 else approvals
                    classic = f"protected (reviews unreadable: {exc.status})"
    except HTTPError as exc:
        classic = f"unreadable {exc.status}"
    return {"repo": name, "branch": branch, "approvals": approvals, "ci_gate": ci_gate,
            "classic_protection": classic, "gate": classify_gate(approvals, ci_gate)}


def summarize_installation(inst: dict) -> dict:
    return {
        "app_slug": inst.get("app_slug"),
        "client_id": inst.get("client_id"),
        "installation_id": inst.get("id"),
        "repository_selection": inst.get("repository_selection"),
        "permissions": len(inst.get("permissions") or {}),
        "suspended": bool(inst.get("suspended_at")),
    }


def inventory(enterprise_api: Client, orgs: list[str], repo_tokens: dict[str, str]) -> dict:
    report: dict = {"enterprise": ENTERPRISE, "organizations": {}}
    for org in orgs:
        entry: dict = {}
        try:
            installs = enterprise_api.pages(f"/enterprises/{ENTERPRISE}/apps/organizations/{org}/installations")
            entry["installations"] = sorted((summarize_installation(i) for i in installs),
                                            key=lambda i: i["app_slug"] or "")
        except HTTPError as exc:
            entry["installations_error"] = str(exc)
        token = repo_tokens.get(org)
        if token:
            api = Client(token, "token")
            repos = [r for r in api.pages("/installation/repositories", "repositories")
                     if not r["archived"] and not r.get("disabled")]
            entry["repositories"] = [repo_gate(api, r) for r in repos]
        else:
            entry["repositories_error"] = "no Governance or Delivery installation to read rules with"
        report["organizations"][org] = entry
    return report


def apply(enterprise_api: Client, orgs: list[str], apps: list[str], dry_run: bool) -> list[dict]:
    actions = []
    discovered = dict(KNOWN_CLIENT_IDS)
    current: dict[str, list[dict]] = {}
    for org in orgs:
        current[org] = enterprise_api.pages(f"/enterprises/{ENTERPRISE}/apps/organizations/{org}/installations")
        for inst in current[org]:
            if inst.get("app_slug") and inst.get("client_id"):
                discovered.setdefault(inst["app_slug"], inst["client_id"])
    for org in orgs:
        by_slug = {i.get("app_slug"): i for i in current[org]}
        for slug in apps:
            if slug in ENTERPRISE_ONLY:
                actions.append({"org": org, "app": slug, "action": "skip", "reason": "enterprise-only App"})
                continue
            inst = by_slug.get(slug)
            base = f"/enterprises/{ENTERPRISE}/apps/organizations/{org}/installations"
            try:
                if inst is None:
                    client_id = discovered.get(slug)
                    if not client_id:
                        actions.append({"org": org, "app": slug, "action": "skip", "reason": "unknown client_id"})
                        continue
                    if not dry_run:
                        enterprise_api.request(base, method="POST",
                                               data={"client_id": client_id, "repository_selection": "all"})
                    actions.append({"org": org, "app": slug, "action": "installed-all"})
                elif inst.get("repository_selection") != "all":
                    if not dry_run:
                        enterprise_api.request(f"{base}/{inst['id']}/repositories", method="PATCH",
                                               data={"repository_selection": "all"})
                    actions.append({"org": org, "app": slug, "action": "widened-to-all"})
                else:
                    actions.append({"org": org, "app": slug, "action": "already-all"})
            except HTTPError as exc:
                actions.append({"org": org, "app": slug, "action": "failed", "reason": str(exc)})
    return actions


def markdown(report: dict | None, actions: list[dict] | None) -> str:
    lines = []
    if actions is not None:
        lines += ["## Apply", "", "| org | app | action | reason |", "|---|---|---|---|"]
        lines += [f"| {a['org']} | {a['app']} | {a['action']} | {a.get('reason', '')} |" for a in actions]
        lines.append("")
    if report is not None:
        lines += ["## Installations", "", "| org | app | selection | perms |", "|---|---|---|---|"]
        for org, entry in report["organizations"].items():
            for inst in entry.get("installations", []):
                lines.append(f"| {org} | {inst['app_slug']} | {inst['repository_selection']} | {inst['permissions']} |")
            if "installations_error" in entry:
                lines.append(f"| {org} | ERROR | {entry['installations_error']} | |")
        lines += ["", "## Merge gates (default branch)", "", "| org | ready | no-ci-gate | needs-approval | unknown |",
                  "|---|---|---|---|---|"]
        for org, entry in report["organizations"].items():
            repos = entry.get("repositories", [])
            ready = [r["repo"].split("/")[1] for r in repos if r["gate"] == "ready"]
            noci = [r["repo"].split("/")[1] for r in repos if r["gate"] == "no-ci-gate"]
            appr = [r["repo"].split("/")[1] for r in repos if r["gate"].startswith("needs-")]
            unk = [r["repo"].split("/")[1] for r in repos if r["gate"] == "unknown"]
            if "repositories_error" in entry:
                unk = [entry["repositories_error"]]
            lines.append(f"| {org} | {len(ready)} | {', '.join(noci)} | {', '.join(appr)} | {', '.join(unk)} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    mode = os.environ.get("ROLLOUT_MODE", "inventory")
    if mode not in ("inventory", "apply", "plan"):
        raise ValueError("ROLLOUT_MODE must be inventory, plan or apply")
    jwt = app_jwt(os.environ["GOVERNANCE_APP_ID"], os.environ["GOVERNANCE_KEY_FILE"])
    enterprise_api = Client(installation_token(jwt, GOVERNANCE_INSTALLATION_ID), "token")
    installable = [o["login"] for o in enterprise_api.pages(f"/enterprises/{ENTERPRISE}/apps/installable_organizations")]
    wanted = [o.strip() for o in os.environ.get("ROLLOUT_ORGANIZATIONS", "").split(",") if o.strip()]
    orgs = [o for o in installable if not wanted or o in wanted]
    print(f"installable organizations: {', '.join(installable)}")
    actions = None
    if mode in ("apply", "plan"):
        apps = [a.strip() for a in os.environ.get("ROLLOUT_APPS", "").split(",") if a.strip()]
        actions = apply(enterprise_api, orgs, apps, dry_run=mode == "plan")
    repo_tokens = org_tokens(os.environ.get("DELIVERY_APP_ID", ""), os.environ.get("DELIVERY_KEY_FILE", ""))
    repo_tokens.update(org_tokens(os.environ.get("GOVERNANCE_APP_ID", ""), os.environ.get("GOVERNANCE_KEY_FILE", "")))
    report = inventory(enterprise_api, orgs, repo_tokens)
    out = os.environ.get("ROLLOUT_REPORT", "enterprise-app-rollout.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"mode": mode, "actions": actions, "report": report}, fh, indent=2)
    text = markdown(report, actions)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    if actions and any(a["action"] == "failed" for a in actions):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.SubprocessError, KeyError, ValueError) as exc:
        print(f"enterprise app rollout failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
