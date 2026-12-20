"""Offline preflight. The candidate is deliberately absent from every release."""
import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = ROOT / "operations/tenant-provider-acceptance/candidates/pillars-identity.yaml"
TENANT = "pillars-infra"
NAMESPACE = "pillars-infra-identity"


def test_isolated_bootstrap_only():
    ns, tenant = yaml.safe_load_all(CANDIDATE.read_text())
    assert ns == {"apiVersion": "v1", "kind": "Namespace", "metadata": {
        "name": NAMESPACE, "labels": {"tenancy.re8ch.com/tenant": TENANT},
    }}
    assert tenant["apiVersion"] == "tenancy.re8ch.com/v1alpha1"
    assert tenant["kind"] == "Tenant"
    assert tenant["metadata"] == {"name": TENANT}
    assert tenant["spec"] == {
        "displayName": "Pillars Cloud", "lifecycle": "Active", "visibility": "Private",
        "deletionPolicy": "Retain", "hostingMode": "platform-managed",
        "byocAllowed": False, "nativeAccess": False, "grants": [],
        "namespacePolicy": {
            "defaultNamespace": NAMESPACE, "allowedPrefixes": [TENANT + "-"],
            "maxNamespaces": 1, "allowCreate": False, "allowDelete": False,
        },
    }


def test_identity_resolution_never_borrows_host_grants(monkeypatch):
    source = ROOT / "clusters/re8ch/components/ai-operations/tenant_control_controller.py"
    monkeypatch.syspath_prepend(str(source.parent))
    monkeypatch.syspath_prepend(str(ROOT / "operations/cloud-platform"))
    loader = importlib.util.spec_from_file_location("pillars_candidate", source)
    controller = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(controller)
    _, tenant = yaml.safe_load_all(CANDIDATE.read_text())
    pg = "database.postgresql.shared.v1"
    snapshot = {"re8ch": {"metadata": {"name": "re8ch"}, "spec": {"lifecycle": "Active", "grants": [
        {"name": "host-db", "consumableRef": pg, "roleRef": "operator", "lifecycle": "Active"}
    ]}}}

    class ReadOnly:
        def list(self, resource):
            assert resource == "tenants"
            return list(snapshot.values())

    monkeypatch.setattr(controller, "KUBE", ReadOnly())
    with pytest.raises(PermissionError):
        controller.runtime_namespace(TENANT)
    snapshot[TENANT] = tenant
    assert controller.runtime_namespace(TENANT) == NAMESPACE
    controller.require_tenant_grant("re8ch", pg)
    with pytest.raises(PermissionError):
        controller.require_tenant_grant(TENANT, pg)
    for action in ("EnsurePresent", "EnsureAbsent"):
        for value in (NAMESPACE, "re8ch-default", "pillars-infra-spill"):
            with pytest.raises(PermissionError):
                controller.validate_tenant_namespace(TENANT, value, action)
