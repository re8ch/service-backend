#!/usr/bin/env python3
"""Keep every enterprise organization's public GitHub presence complete.

presence.yaml is the reviewed desired state. Modes:

- plan: read only. Reports profile, community-file, settings and README gaps.
- content: the Delivery App opens one PR per organization in `<org>/.github`
  with the managed profile README, the managed design standards and discussion
  forms (`design/`), and any missing community files.
- settings: the Governance App creates a missing public `.github` repository
  and writes the declared organization and repository fields, including the
  GitHub Pages custom domain and build source, then reads them back. Run plan first; dispatching settings is the owner's approval.

Public reports name public repositories only; private repositories are counted.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("enterprise_app_rollout", ROOT / "operations/github-enterprise-apps/rollout.py")
rollout = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rollout)

BRANCH = "codex/github-presence"
TITLE = "docs(profile): sync organization profile"
REPOSITORIES = "<!-- repositories -->"
ORG_FIELDS = ("name", "description", "blog", "email", "location")
REPO_FIELDS = ("description", "homepage")
PAGES_FIELDS = ("cname", "build_type", "https_enforced")
# design/<source dir> -> path in <org>/.github. These files are owned here and
# overwritten on every sync; GitHub applies DISCUSSION_TEMPLATE forms as the
# organization default for repositories without their own.
MANAGED = {"docs": "docs/design", "DISCUSSION_TEMPLATE": ".github/DISCUSSION_TEMPLATE"}


def load(path: Path = HERE / "presence.yaml") -> dict:
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))["spec"]
    for login, org in spec["organizations"].items():
        profile = HERE / "profiles" / f"{login}.md"
        org["profile"] = profile.read_text(encoding="utf-8") if profile.exists() else None
        org["localizedProfiles"] = localized_profiles(login)
    spec["communityFiles"] = {name: (HERE / "community" / name).read_text(encoding="utf-8")
                              for name in spec["community"]}
    spec["managedFiles"] = managed_files()
    return spec


def managed_files(root: Path = HERE / "design") -> dict[str, str]:
    """Target path in `<org>/.github` -> content, for every managed design file."""
    files = {}
    for source, target in MANAGED.items():
        for path in sorted((root / source).glob("*")):
            if path.is_file():
                files[f"{target}/{path.name}"] = path.read_text(encoding="utf-8")
    return files


def localized_profiles(login: str, root: Path = HERE / "profiles") -> dict[str, str]:
    """`profiles/<lang>/<org>.md` -> {"profile/README.<lang>.md": text}.

    Localized pages are complete translations maintained beside the English
    template, so a sync never leaves one stale or drops sections from it.
    """
    pages = {}
    for path in sorted(root.glob(f"*/{login}.md")):
        pages[f"profile/README.{path.parent.name}.md"] = path.read_text(encoding="utf-8")
    return pages


def repository_table(repos: list[dict]) -> str:
    rows = [r for r in repos if not r.get("private") and not r.get("archived") and not r.get("fork")
            and r["name"] != ".github"]
    if not rows:
        return ""
    lines = ["### Repositories", "", "| | |", "| --- | --- |"]
    for r in sorted(rows, key=lambda r: (-(r.get("stargazers_count") or 0), r["name"])):
        lines.append(f"| [{r['name']}]({r['html_url']}) | {(r.get('description') or '').replace('|', '/')} |")
    return "\n".join(lines)


def render_profile(template: str, repos: list[dict]) -> str:
    return template.replace(REPOSITORIES, repository_table(repos)).rstrip() + "\n"


def community_changes(existing: set[str], files: dict[str, str]) -> dict[str, str]:
    """Community files are seeded, never overwritten: an organization may own its own."""
    return {name: text for name, text in files.items() if name not in existing}


def settings_diff(current: dict, desired: dict, fields: tuple[str, ...]) -> dict:
    return {f: desired[f] for f in fields if f in desired and (current.get(f) or "") != desired[f]}


def pages_diff(current: dict | None, desired: dict) -> dict:
    """Declared GitHub Pages fields that differ; every field when Pages is off."""
    if current is None:
        return {f: desired[f] for f in PAGES_FIELDS if f in desired}
    return {f: desired[f] for f in PAGES_FIELDS if f in desired and current.get(f) != desired[f]}


def read_pages(api, repo: str) -> dict | None:
    try:
        return api.request(f"/repos/{repo}/pages")
    except rollout.HTTPError as exc:
        if exc.status == 404:
            return None
        raise


def apply_pages(api, repo: str, desired: dict) -> list[str]:
    """Create or update a Pages site to the declared custom domain and source.

    HTTPS can only be enforced once GitHub has issued the domain's certificate,
    which follows the DNS check after the domain is set. Until then the field is
    reported as pending and the next settings run enforces it.
    """
    current = read_pages(api, repo)
    want = pages_diff(current, desired)
    if not want:
        return []
    changed: list[str] = []
    if current is None:
        api.request(f"/repos/{repo}/pages", method="POST", data={"build_type": desired.get("build_type", "workflow")})
        changed.append("pages:created")
        want = pages_diff(read_pages(api, repo), desired)
    site = {f: want[f] for f in ("cname", "build_type") if f in want}
    if site:
        api.request(f"/repos/{repo}/pages", method="PUT", data=site)
        changed += [f"pages:{f}" for f in sorted(site)]
    if "https_enforced" in want:
        try:
            api.request(f"/repos/{repo}/pages", method="PUT", data={"https_enforced": want["https_enforced"]})
            changed.append("pages:https_enforced")
        except rollout.HTTPError as exc:
            if exc.status not in (400, 404, 422):
                raise
            changed.append("pages:https-pending")
    after = read_pages(api, repo) or {}
    drift = {f: after.get(f) for f in ("cname", "build_type") if f in desired and after.get(f) != desired[f]}
    if drift:
        raise RuntimeError(f"{repo}: Pages settings did not read back: {drift}")
    return changed


def readme_gap(size: int | None, minimum: int) -> str | None:
    if size is None:
        return "missing"
    return "thin" if size < minimum else None


def read_text(api, repo: str, path: str, ref: str | None = None) -> dict | None:
    query = f"?ref={urllib.parse.quote(ref, safe='')}" if ref else ""
    try:
        value = api.request(f"/repos/{repo}/contents/{path}{query}")
    except rollout.HTTPError as exc:
        if exc.status == 404:
            return None
        raise
    if isinstance(value, list) or value.get("type") != "file":
        return None
    return {"text": base64.b64decode(value.get("content", "")).decode("utf-8", errors="replace"), "sha": value["sha"]}


def readme_size(api, repo: str) -> int | None:
    try:
        return api.request(f"/repos/{repo}/readme")["size"]
    except rollout.HTTPError as exc:
        if exc.status == 404:
            return None
        raise


def org_repos(api, login: str) -> list[dict]:
    return [r for r in api.pages(f"/orgs/{login}/repos?type=all") if not r.get("disabled")]


def desired_content(api, login: str, org: dict, repos: list[dict], spec: dict) -> dict[str, str] | None:
    """Path -> content for `<org>/.github`, or None when the repository is missing."""
    if not any(r["name"] == ".github" for r in repos):
        return None
    repo = f"{login}/.github"
    changes: dict[str, str] = {}
    if org.get("profile"):
        current = read_text(api, repo, "profile/README.md")
        text = render_profile(org["profile"], repos)
        if not current or current["text"] != text:
            changes["profile/README.md"] = text
    for path, template in (org.get("localizedProfiles") or {}).items():
        current = read_text(api, repo, path)
        text = render_profile(template, repos)
        if not current or current["text"] != text:
            changes[path] = text
    for path, text in (spec.get("managedFiles") or {}).items():
        current = read_text(api, repo, path)
        if not current or current["text"] != text:
            changes[path] = text
    present = {name for name in spec["communityFiles"] if read_text(api, repo, name)}
    changes.update(community_changes(present, spec["communityFiles"]))
    return changes


def plan_org(api, login: str, org: dict, spec: dict) -> dict:
    result: dict = {"organization": login}
    repos = org_repos(api, login)
    result["settings"] = settings_diff(api.request(f"/orgs/{login}"), org, ORG_FIELDS)
    content = desired_content(api, login, org, repos, spec)
    result["dotGithub"] = "missing" if content is None else "present"
    result["content"] = sorted(content or {})
    curated = spec.get("repositories", {})
    gaps, private_gaps = [], 0
    for r in repos:
        if r.get("archived") or r.get("fork"):
            continue
        name = r["full_name"]
        want = curated.get(name, {})
        if want.get("archived"):
            issues = ["archive"]
        else:
            issues = []
            gap = readme_gap(readme_size(api, name), spec["readme"]["minBytes"])
            if gap:
                issues.append(f"readme:{gap}")
            if settings_diff(r, want, REPO_FIELDS) or (want.get("topics") and sorted(r.get("topics") or []) != sorted(want["topics"])):
                issues.append("settings")
            if want.get("pages") and pages_diff(read_pages(api, name), want["pages"]):
                issues.append("pages")
            elif not r.get("description"):
                issues.append("description:missing")
        if not issues:
            continue
        if r.get("private"):
            private_gaps += 1
        else:
            gaps.append({"repo": name, "issues": issues})
    result["repositoryGaps"], result["privateRepositoryGaps"] = gaps, private_gaps
    return result


def ensure_branch(api, repo: str, base: str) -> None:
    head = api.request(f"/repos/{repo}/git/ref/heads/{urllib.parse.quote(base, safe='')}")["object"]["sha"]
    try:
        api.request(f"/repos/{repo}/git/refs", method="POST", data={"ref": f"refs/heads/{BRANCH}", "sha": head})
    except rollout.HTTPError as exc:
        if exc.status != 422:
            raise
        api.request(f"/repos/{repo}/git/refs/heads/{BRANCH}", method="PATCH", data={"sha": head, "force": True})


def apply_content(api, login: str, org: dict, spec: dict) -> dict:
    repos = org_repos(api, login)
    changes = desired_content(api, login, org, repos, spec)
    if changes is None:
        return {"organization": login, "action": "needs-settings", "error": ".github repository missing"}
    if not changes:
        return {"organization": login, "action": "current"}
    repo = f"{login}/.github"
    base = next(r for r in repos if r["name"] == ".github")["default_branch"]
    pulls = api.request(f"/repos/{repo}/pulls?state=open&head={login}:{urllib.parse.quote(BRANCH, safe='')}")
    ensure_branch(api, repo, base)
    for path, text in sorted(changes.items()):
        data = {"message": f"{TITLE}: {path}", "branch": BRANCH, "content": base64.b64encode(text.encode()).decode()}
        existing = read_text(api, repo, path, BRANCH)
        if existing:
            data["sha"] = existing["sha"]
        api.request(f"/repos/{repo}/contents/{path}", method="PUT", data=data)
    pr = pulls[0] if pulls else api.request(f"/repos/{repo}/pulls", method="POST", data={
        "title": TITLE, "head": BRANCH, "base": base,
        "body": ("Organization profile, design standards (`docs/design/`), discussion forms "
                 "(`.github/DISCUSSION_TEMPLATE/`) and community files from `re8ch/service-backend` "
                 "`operations/github-presence/` (edit there; profile and design files are regenerated). "
                 "Community files are only added when missing.")})
    result = {"organization": login, "action": "update", "files": sorted(changes), "pr": pr["html_url"]}
    if not has_workflows(api, repo):
        result["action"], result["reason"] = merge_without_ci(api, repo, pr["number"])
    return result


def has_workflows(api, repo: str) -> bool:
    try:
        return api.request(f"/repos/{repo}/actions/workflows?per_page=1")["total_count"] > 0
    except rollout.HTTPError:
        return True  # unreadable: leave the PR to agent-merge-broker


def merge_without_ci(api, repo: str, number: int, attempts: int = 10, wait: float = 3.0) -> tuple[str, str]:
    """Merge a generated `.github` PR where no CI can ever report.

    The content is rendered from this repository and gated by its own CI, so a
    repository without workflows has nothing further to wait for. Repositories
    with workflows go through agent-merge-broker instead. The branch was just
    rewritten, so wait (bounded) for GitHub to compute mergeability first.
    """
    for attempt in range(attempts):
        pull = api.request(f"/repos/{repo}/pulls/{number}")
        if pull.get("mergeable") is not None:
            break
        if attempt + 1 < attempts:
            time.sleep(wait)
    if pull.get("mergeable") is False:
        return "pr-open", f"not mergeable ({pull.get('mergeable_state')})"
    try:
        api.request(f"/repos/{repo}/pulls/{number}/merge", method="PUT",
                    data={"merge_method": "squash", "sha": pull["head"]["sha"]})
    except rollout.HTTPError as exc:
        return "pr-open", str(exc)
    return "merged", ""


def apply_settings(api, login: str, org: dict, spec: dict) -> dict:
    result: dict = {"organization": login, "action": "current", "changed": []}
    if not any(r["name"] == ".github" for r in org_repos(api, login)):
        api.request(f"/orgs/{login}/repos", method="POST", data={
            "name": ".github", "visibility": "public", "auto_init": True,
            "description": "Organization profile and community health files"})
        result["changed"].append(".github")
    want = settings_diff(api.request(f"/orgs/{login}"), org, ORG_FIELDS)
    if want:
        api.request(f"/orgs/{login}", method="PATCH", data=want)
        if settings_diff(api.request(f"/orgs/{login}"), org, ORG_FIELDS):
            raise RuntimeError(f"{login}: organization fields did not read back")
        result["changed"] += sorted(want)
    for name, desired in spec.get("repositories", {}).items():
        if name.split("/")[0] != login:
            continue
        repo = api.request(f"/repos/{name}")
        patch = {} if repo.get("archived") else settings_diff(repo, desired, REPO_FIELDS)
        if patch:
            api.request(f"/repos/{name}", method="PATCH", data=patch)
            result["changed"].append(f"{name}:{','.join(sorted(patch))}")
        if repo.get("archived"):
            continue
        if desired.get("topics") and sorted(repo.get("topics") or []) != sorted(desired["topics"]):
            api.request(f"/repos/{name}/topics", method="PUT", data={"names": desired["topics"]})
            result["changed"].append(f"{name}:topics")
        if desired.get("pages"):
            result["changed"] += [f"{name}:{item}" for item in apply_pages(api, name, desired["pages"])]
        if desired.get("archived"):
            api.request(f"/repos/{name}", method="PATCH", data={"archived": True})
            if not api.request(f"/repos/{name}").get("archived"):
                raise RuntimeError(f"{name}: archive did not read back")
            result["changed"].append(f"{name}:archived")
    if result["changed"]:
        result["action"] = "update"
    return result


def markdown(results: list[dict], mode: str) -> str:
    lines = [f"## GitHub presence ({mode})", ""]
    if mode == "plan":
        lines += ["| organization | .github | profile/community | org settings | public repo gaps | private repo gaps |",
                  "|---|---|---|---|---|---|"]
        for r in results:
            if r.get("action") == "error":
                lines.append(f"| {r['organization']} | error | {r['error']} | | | |")
                continue
            lines.append(f"| {r['organization']} | {r['dotGithub']} | {', '.join(r['content'])} | "
                         f"{', '.join(r['settings'])} | {len(r['repositoryGaps'])} | {r['privateRepositoryGaps']} |")
        gaps = [g for r in results for g in r.get("repositoryGaps", [])]
        if gaps:
            lines += ["", "| public repository | gaps |", "|---|---|"]
            lines += [f"| {g['repo']} | {', '.join(g['issues'])} |" for g in gaps]
    else:
        lines += ["| organization | action | detail |", "|---|---|---|"]
        for r in results:
            detail = r.get("pr") or r.get("error") or ", ".join(r.get("changed", []))
            if r.get("reason"):
                detail += f" ({r['reason']})"
            lines.append(f"| {r['organization']} | {r['action']} | {detail} |")
    return "\n".join(lines) + "\n"


def run(mode: str, tokens: dict[str, str], spec: dict, wanted: list[str]) -> list[dict]:
    email_only = mode == "settings" and any(o.startswith("email:") for o in wanted)
    if email_only:
        if not all(o.startswith("email:") and o[6:] in spec["organizations"] for o in wanted):
            raise ValueError("Use only email:<declared organization> selectors for a contact update")
        wanted = [o[6:] for o in wanted]
    orgs = sorted(set(spec["organizations"]) | set(tokens))
    results = []
    for login in orgs:
        if wanted and login not in wanted:
            continue
        org = spec["organizations"].get(login)
        if org is None:
            results.append({"organization": login, "action": "error", "error": "not declared in presence.yaml"})
            continue
        token = tokens.get(login)
        if not token:
            results.append({"organization": login, "action": "error", "error": "App not installed"})
            continue
        api = rollout.Client(token, "token")
        try:
            if email_only:
                path = f"/orgs/{login}"
                email = org["email"]
                changed = api.request(path).get("email") != email
                if changed:
                    api.request(path, method="PATCH", data={"email": email})
                    if api.request(path).get("email") != email:
                        raise RuntimeError(f"{login}: public email did not read back")
                results.append({"organization": login, "action": "updated" if changed else "current",
                                "changed": ["email"] if changed else []})
                continue
            step = {"plan": plan_org, "content": apply_content, "settings": apply_settings}[mode]
            results.append(step(api, login, org, spec))
        except (rollout.HTTPError, RuntimeError, KeyError) as exc:
            results.append({"organization": login, "action": "error", "error": str(exc)[:200]})
    return results


def main() -> None:
    mode = os.environ.get("PRESENCE_MODE", "plan")
    if mode not in ("plan", "content", "settings"):
        raise ValueError("PRESENCE_MODE must be plan, content or settings")
    app = "DELIVERY" if mode == "content" else "GOVERNANCE"
    tokens = rollout.org_tokens(os.environ[f"{app}_APP_ID"], os.environ[f"{app}_KEY_FILE"])
    wanted = [o.strip() for o in os.environ.get("PRESENCE_ORGANIZATIONS", "").split(",") if o.strip()]
    results = run(mode, tokens, load(), wanted)
    with open(os.environ.get("PRESENCE_REPORT", "github-presence.json"), "w", encoding="utf-8") as fh:
        json.dump({"mode": mode, "results": results}, fh, indent=2)
    text = markdown(results, mode)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    if any(r.get("action") == "error" for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, KeyError, ValueError) as exc:
        print(f"github presence failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
