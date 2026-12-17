#!/usr/bin/env python3
"""Reconcile product repository navigation without changing visibility or classification."""
from __future__ import annotations

import argparse
from collections import Counter
import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path


class GitHub:
    def __init__(self, token):
        self.token = token

    def call(self, path, method="GET", data=None):
        for attempt in range(4):
            request = urllib.request.Request(
                "https://api.github.com/" + path, method=method,
                data=None if data is None else json.dumps(data).encode(),
                headers={"Authorization": "Bearer " + self.token,
                         "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2022-11-28",
                         "Content-Type": "application/json",
                         "User-Agent": "product-navigation"},
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                if error.code in {429, 502, 503, 504} and attempt < 3:
                    time.sleep(min(int(error.headers.get("Retry-After", "2")), 30))
                    continue
                raise RuntimeError(f"GitHub {method} request returned {error.code}; navigation could not be verified") from None

    def graphql(self, query, **variables):
        response = self.call("graphql", "POST", {"query": query, "variables": variables})
        if response.get("errors"):
            raise RuntimeError("GraphQL request failed: " + ", ".join(
                error.get("type", "query error") for error in response["errors"]))
        return response["data"]



def readback(load, accepted, message, delays=(1, 2, 4, 8, 8)):
    """Retry reads only: GitHub settings and Project connections can lag writes."""
    value = load()
    for delay in delays:
        if accepted(value):
            return value
        time.sleep(delay)
        value = load()
    if not accepted(value):
        raise RuntimeError(message)
    return value


def pages(load):
    cursor = None
    seen = set()
    while True:
        connection = load(cursor)
        if connection is None:
            raise RuntimeError("Required connection is inaccessible")
        yield from connection["nodes"]
        info = connection["pageInfo"]
        if not info["hasNextPage"]:
            return
        next_cursor = info.get("endCursor")
        if not next_cursor or next_cursor in seen:
            raise RuntimeError("Pagination did not advance")
        seen.add(next_cursor)
        cursor = next_cursor


REPOSITORIES = """
query($owner:String!,$cursor:String){
 organization(login:$owner){repositories(first:50,after:$cursor){
 nodes{id nameWithOwner isArchived hasProjectsEnabled}
 pageInfo{hasNextPage endCursor}}}}
"""
ORG_PROJECTS = """
query($owner:String!,$cursor:String){organization(login:$owner){
 projectsV2(first:100,after:$cursor){nodes{id number url}
 pageInfo{hasNextPage endCursor}}}}
"""
PROJECT_REPOS = """
query($id:ID!,$cursor:String){node(id:$id){... on ProjectV2{
 repositories(first:100,after:$cursor){nodes{id} pageInfo{hasNextPage endCursor}}}}}
"""
ISSUES = """
query($owner:String!,$repo:String!,$cursor:String){
 repository(owner:$owner,name:$repo){issues(first:100,after:$cursor){
 nodes{id number state projectsV2(first:100){
 nodes{id url owner{... on Organization{login} ... on User{login}}}
 pageInfo{hasNextPage endCursor}}} pageInfo{hasNextPage endCursor}}}}
"""
ISSUE_PROJECTS = """
query($id:ID!,$cursor:String){node(id:$id){... on Issue{
 projectsV2(first:100,after:$cursor){nodes{id url owner{... on Organization{login} ... on User{login}}}
 pageInfo{hasNextPage endCursor}}}}}
"""
REPO_PROJECTS = """
query($id:ID!,$cursor:String){node(id:$id){... on Repository{
 projectsV2(first:100,after:$cursor){nodes{id url} pageInfo{hasNextPage endCursor}}}}}
"""
ADD = """mutation($project:ID!,$issue:ID!){addProjectV2ItemById(input:{
 projectId:$project,contentId:$issue}){item{id}}}"""
LINK = """mutation($project:ID!,$repo:ID!){linkProjectV2ToRepository(input:{
 projectId:$project,repositoryId:$repo}){repository{id}}}"""


ORGANIZATIONS = {"8iops", "siren-observer"}


def project_ref(value, by_number):
    """Policies name Projects by node ID or, when IDs are not readable at review time, by number."""
    if isinstance(value, int):
        if value not in by_number:
            raise RuntimeError(f"Policy Project {value} is missing or inaccessible")
        return by_number[value]["id"]
    return value


def repository_projects(client, repo):
    return list(pages(lambda cursor: client.graphql(
        REPO_PROJECTS, id=repo["id"], cursor=cursor)["node"]["projectsV2"]))


def issue_projects(client, issue, refresh=False):
    def load(cursor):
        if not refresh and cursor is None and "projectsV2" in issue:
            return issue["projectsV2"]
        return client.graphql(ISSUE_PROJECTS, id=issue["id"], cursor=cursor)["node"]["projectsV2"]
    return list(pages(load))


def content(client, repository, path):
    value = client.call(f"repos/{repository}/contents/{path}")
    if value.get("type") != "file" or value.get("encoding") != "base64":
        raise RuntimeError(f"Required product document unavailable: {repository}/{path}")
    return base64.b64decode(value["content"]).decode()


def check_product_documents(client, policy):
    owner = policy["organization"]
    definition = json.loads(content(client, f"{owner}/product-prd", "product.json"))
    if (definition.get("organization") != owner
            or definition.get("company") != policy["company"]
            or definition.get("model") != "SaaS"):
        raise RuntimeError("Product identity does not match reviewed organization policy")
    for field in ("rationale", "roadmap", "ledger"):
        path = definition.get(field)
        if not path or not content(client, f"{owner}/product-prd", path).strip():
            raise RuntimeError("Product rationale, roadmap and ledger must be discoverable")
    registry = json.loads(content(client, f"{owner}/product-assets", "assets/catalog.json"))
    if registry.get("organization") != owner or registry.get("productDefinition") != f"https://github.com/{owner}/product-prd/blob/main/product.json":
        raise RuntimeError("Assets are not bound to the product definition")
    if not content(client, f"{owner}/product-assets", registry["guide"]).strip():
        raise RuntimeError("Asset usage guide is empty")
    if not registry.get("assets"):
        raise RuntimeError("Asset register must list existing surfaces and explicit gaps")
    seen = set()
    for asset in registry["assets"]:
        if not asset.get("id") or asset["id"] in seen or asset.get("status") not in {
                "existing-unverified", "draft", "planned", "verified"}:
            raise RuntimeError("Asset identity or evidence status is invalid")
        seen.add(asset["id"])
        if asset.get("sourcePath"):
            content(client, f"{owner}/product-assets", asset["sourcePath"])
        if asset["status"] == "verified" and not all(asset.get(k) for k in (
                "version", "evidence", "consumer")):
            raise RuntimeError("Verified asset lacks version, evidence or consumer")
    return {"identity": "checked", "rationale": "present", "roadmap": "present",
            "ledger": "present", "asset_register": "present"}


def reconcile(client, policy, apply=False, settings_client=None):
    owner = policy["organization"]
    repositories = list(pages(lambda cursor: client.graphql(
        REPOSITORIES, owner=owner, cursor=cursor)["organization"]["repositories"]))
    names = {repo["nameWithOwner"] for repo in repositories}
    required = {f"{owner}/{name}" for name in policy["requiredRepositories"]}
    if required - names:
        raise RuntimeError("Required product repositories are missing or inaccessible")
    project_links = {}
    org_projects = list(pages(lambda cursor: client.graphql(
        ORG_PROJECTS, owner=owner, cursor=cursor)["organization"]["projectsV2"]))
    for project in org_projects:
        for linked_repo in pages(lambda cursor: client.graphql(
                PROJECT_REPOS, id=project["id"], cursor=cursor)["node"]["repositories"]):
            project_links.setdefault(linked_repo["id"], {})[project["id"]] = project
    by_number = {project.get("number"): project for project in org_projects}
    by_id = {project["id"]: project for project in org_projects}
    fallback = project_ref(policy["fallbackProjectId"], by_number)
    defaults = {name: project_ref(value, by_number)
                for name, value in policy.get("repositoryDefaults", {}).items()}
    linked_everywhere = {}
    for value in policy.get("linkedProjects", []):
        project_id = project_ref(value, by_number)
        linked_everywhere[project_id] = by_id.get(project_id, {"id": project_id, "url": project_id})
    report = {"organization": owner, "apply": apply, "repositories": len(repositories),
              "issues": 0, "memberships_added": 0, "links_added": 0,
              "projects_enabled": 0, "gaps": [], "archived_with_gaps": 0}
    for repo in repositories:
        repo_owner, name = repo["nameWithOwner"].split("/")
        issues = list(pages(lambda cursor: client.graphql(
            ISSUES, owner=repo_owner, repo=name, cursor=cursor)["repository"]["issues"]))
        report["issues"] += len(issues)
        linked = {p["id"] for p in repository_projects(client, repo)}
        expected = {**linked_everywhere, **project_links.get(repo["id"], {})}
        for issue in issues:
            projects = issue_projects(client, issue)
            if not projects:
                if apply and not repo["isArchived"]:
                    client.graphql(ADD, project=defaults.get(
                        repo["nameWithOwner"], fallback), issue=issue["id"])
                    projects = readback(
                        lambda: issue_projects(client, issue, refresh=True),
                        bool, "Issue membership readback failed")
                    report["memberships_added"] += 1
                else:
                    report["gaps"].append({"repository": repo["nameWithOwner"],
                                           "issue": issue["number"], "kind": "issue-project"})
            for project in projects:
                project_owner = project.get("owner") or {}
                if project_owner.get("login") != owner:
                    # Cross-owner Projects cannot be linked natively. Require a reviewed README link.
                    readme = client.call(f"repos/{repo['nameWithOwner']}/readme")
                    text = base64.b64decode(readme["content"]).decode()
                    if project["url"] not in text:
                        report["gaps"].append({"repository": repo["nameWithOwner"],
                                               "kind": "cross-owner-readme-navigation",
                                               "project": project["url"]})
                else:
                    expected[project["id"]] = project
        missing = set(expected) - linked
        disabled = bool(expected or linked) and not repo["hasProjectsEnabled"]
        if repo["isArchived"]:
            if missing or disabled:
                report["archived_with_gaps"] += 1
                report["gaps"].append({"repository": repo["nameWithOwner"], "kind": "archived-navigation"})
            continue
        if disabled:
            if apply:
                (settings_client or client).call(f"repos/{repo['nameWithOwner']}", "PATCH", {"has_projects": True})
                readback(
                    lambda: client.call(f"repos/{repo['nameWithOwner']}"),
                    lambda value: value["has_projects"],
                    "Repository Projects setting readback failed")
                report["projects_enabled"] += 1
            else:
                report["gaps"].append({"repository": repo["nameWithOwner"], "kind": "projects-disabled"})
        for project_id in sorted(missing):
            if apply:
                client.graphql(LINK, project=project_id, repo=repo["id"])
                report["links_added"] += 1
            else:
                report["gaps"].append({"repository": repo["nameWithOwner"], "kind": "repository-project",
                                       "project": expected[project_id]["url"]})
        if apply and missing:
            readback(
                lambda: {p["id"] for p in repository_projects(client, repo)},
                lambda actual: not (set(expected) - actual),
                "Repository Project links readback failed")
    if policy.get("productDocuments", True):
        report["product_documents"] = check_product_documents(client, policy)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    policy = json.loads(args.policy.read_text())
    if policy["organization"] not in ORGANIZATIONS:
        raise RuntimeError("This reviewed writer is bounded to " + ", ".join(sorted(ORGANIZATIONS)))
    # Do not upload a partially successful result when a connection is inaccessible.
    settings = GitHub(os.environ["GH_SETTINGS_TOKEN"]) if os.environ.get("GH_SETTINGS_TOKEN") else None
    report = reconcile(GitHub(os.environ["GH_TOKEN"]), policy, args.apply, settings)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    public = {k: v for k, v in report.items() if k != "gaps"}
    public["gap_counts"] = dict(Counter(gap["kind"] for gap in report["gaps"]))
    args.output.write_text(json.dumps(public, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "gaps"}))
    if report["gaps"]:
        print(f"Unresolved navigation gaps: {len(report['gaps'])}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
