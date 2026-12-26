"""Resolve a token-authenticated caller to its group and merge policy."""

from __future__ import annotations

from pathlib import Path

import yaml

PATH = Path(__file__).with_name("identities.yaml")
MERGE_POLICIES = ("direct", "when-green", "never")


def load(path: Path = PATH) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    groups = data["groups"]
    for name, group in groups.items():
        if group.get("merge") not in MERGE_POLICIES:
            raise ValueError(f"group {name}: merge must be one of {MERGE_POLICIES}")
    if data.get("default_group") not in groups:
        raise ValueError("default_group must name a group")
    seen = set()
    for entry in data["identities"]:
        if entry["group"] not in groups:
            raise ValueError(f"identity {entry['name']}: unknown group {entry['group']}")
        login = entry["github"].lower()
        if login in seen:
            raise ValueError(f"github login {entry['github']} listed twice")
        seen.add(login)
        for subject in entry.get("oidc", []):
            key = (subject["issuer"].rstrip("/"), subject["subject"])
            if key in seen:
                raise ValueError(f"OIDC subject {key} listed twice")
            seen.add(key)
    for family in data.get("app_families", []):
        if family["group"] not in groups:
            raise ValueError(f"app family {family['name']}: unknown group {family['group']}")
        for slug in family["apps"]:
            login = f"{slug}[bot]".lower()
            if login in seen:
                raise ValueError(f"github login {login} listed twice")
            seen.add(login)
    return data


def resolve(data: dict, github_login: str) -> dict:
    """Return {name, email, group, merge} for a GitHub login proven by its token."""
    for entry in data["identities"]:
        if entry["github"].lower() == (github_login or "").lower():
            return {"name": entry["name"], "email": entry.get("email", ""),
                    "group": entry["group"], "merge": data["groups"][entry["group"]]["merge"]}
    for family in data.get("app_families", []):
        for slug in family["apps"]:
            if f"{slug}[bot]".lower() == (github_login or "").lower():
                group = family["group"]
                return {"name": f"{family['name']}/{slug}", "email": "",
                        "group": group, "merge": data["groups"][group]["merge"],
                        "family": True}
    group = data["default_group"]
    return {"name": github_login, "email": "", "group": group, "merge": data["groups"][group]["merge"]}


def resolve_oidc(data: dict, issuer: str, subject: str) -> dict | None:
    """Return the identity bound to a verified OIDC (issuer, subject), or None."""
    for entry in data["identities"]:
        for bound in entry.get("oidc", []):
            if bound["issuer"].rstrip("/") == issuer.rstrip("/") and bound["subject"] == subject:
                return {"name": entry["name"], "email": entry.get("email", ""),
                        "group": entry["group"], "merge": data["groups"][entry["group"]]["merge"]}
    return None
