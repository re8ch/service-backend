"""The seeded roles must cover the same lifecycle checked on live tenants."""
from pathlib import Path
import importlib.util

import yaml

ROOT = Path(__file__).resolve().parents[1] / "operations/releases"
SPEC = importlib.util.spec_from_file_location("verify_catalog_access", ROOT / "verify_catalog_access.py")
access = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(access)


def test_catalog_delivery_roles():
    docs = yaml.safe_load_all((ROOT / "platform-root-seed/workload-executor-access.yaml").read_text())
    roles = {doc["metadata"]["name"]: doc["rules"] for doc in docs if doc["kind"] == "ClusterRole"}
    names = {access.CONTROL: "catalog-tenant-delegation", access.EXECUTOR: "catalog-workload-executor",
             access.PROVIDER: access.PULL}
    for account, ns, verb, group, resource, name, expected in access.checks("sample"):
        if ns != "sample-default" or (account == access.CONTROL and verb != "bind"):
            continue
        rules = roles[names[account]]
        allowed = any(group in r["apiGroups"] and resource in r["resources"] and verb in r["verbs"]
                      and (not r.get("resourceNames") or name in r["resourceNames"]) for r in rules)
        assert allowed == expected, (account, verb, resource, name)
    for role in names.values():
        for rule in roles[role]:
            for field in ("resources", "verbs", "apiGroups"):
                assert "*" not in rule[field]


def test_review_errors_never_count_as_expected_denials(monkeypatch):
    check = next(c for c in access.checks("sample") if not c[-1])
    monkeypatch.setattr(access.subprocess, "check_output",
                        lambda *args, **kwargs: b'{"status":{"allowed":false,"evaluationError":"unavailable"}}')
    assert access.review(check)
