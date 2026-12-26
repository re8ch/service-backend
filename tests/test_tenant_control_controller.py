import importlib.util
import io
import json
from pathlib import Path
import re
import urllib.error
from datetime import datetime, timedelta, timezone

from types import SimpleNamespace
import pytest


ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "tenant_control_controller",
    ROOT / "clusters/re8ch/components/ai-operations/tenant_control_controller.py",
)
controller = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(controller)


def test_volume_observation_distinguishes_request_allocation_and_retention(monkeypatch):
    claim = {"metadata": {"name": "data", "uid": "claim-uid"}, "status": {}, "spec": {"capability": "storage.volume.v1", "tenantRef": "acme"}}

    class VolumeKube:
        pvc = {"spec": {}, "status": {"phase": "Pending"}}
        pv = {"metadata": {"resourceVersion": "1", "labels": {}}, "spec": {"claimRef": {"namespace": "acme", "name": "trc-data", "uid": "pvc-uid"}}}
        patches = []

        def get(self, plural, name, namespace=None, api=None):
            if plural == "persistentvolumes":
                assert (name, api) == ("pvc-123", "api/v1")
                return self.pv
            assert (plural, name, namespace, api) == ("persistentvolumeclaims", "trc-data", "acme", "api/v1")
            if self.pvc is None:
                raise urllib.error.HTTPError("", 404, "missing", {}, None)
            return self.pvc

        def patch(self, plural, name, body, api=None):
            self.patches.append((plural, name, body, api))

    fake = VolumeKube()
    monkeypatch.setattr(controller, "KUBE", fake)
    assert controller.volume_observation(claim, "acme")["state"] == "Pending"
    fake.pvc = {"metadata": {"uid": "pvc-uid"}, "spec": {"volumeName": "pvc-123"}, "status": {"phase": "Bound", "capacity": {"storage": "10Gi"}}}
    assert controller.volume_observation(claim, "acme") == {"state": "Bound", "capacity": "10Gi", "persistentVolume": "pvc-123"}
    assert fake.patches == [("persistentvolumes", "pvc-123", {"metadata": {"resourceVersion": "1", "labels": {"birfucate.re8ch.com/metered": "true", "tenant": "acme", "resource_ref": "claim-uid", "tenancy.re8ch.com/claim-uid": "claim-uid"}}}, "api/v1")]
    assert controller.volume_observation(claim, "acme", released=True)["state"] == "Retained"
    fake.pv["metadata"]["labels"]["tenant"] = "other"
    with pytest.raises(PermissionError, match="conflicting tenant attribution"):
        controller.volume_observation(claim, "acme")
    fake.pv["metadata"]["labels"] = {}
    fake.pv["spec"]["claimRef"]["uid"] = "foreign-pvc"
    with pytest.raises(PermissionError, match="claimRef"):
        controller.volume_observation(claim, "acme")
    fake.pv["spec"]["claimRef"]["uid"] = "pvc-uid"
    claim["status"]["volumeAllocation"] = controller.volume_observation(claim, "acme")
    fake.pvc = None
    assert controller.volume_observation(claim, "acme", released=True) == {"state": "Unknown", "capacity": None, "persistentVolume": "pvc-123"}


def test_pr_namespace_expiry_is_timezone_aware_and_stops_reconciliation(monkeypatch):
    deadline = "2026-09-28T00:00:00Z"
    spec = {"operation": "EnsurePresent", "expiresAt": deadline}
    assert controller.namespace_expired(spec, datetime(2026, 9, 28, tzinfo=timezone.utc))
    assert not controller.namespace_expired(spec, datetime(2026, 9, 27, tzinfo=timezone.utc))
    assert not controller.namespace_expired({**spec, "operation": "EnsureAbsent"})
    class ExpiryKube:
        def __init__(self): self.patches = []
        def list(self, plural): return [{"metadata": {"name": "acme"}, "spec": {"lifecycle": "Active", "namespacePolicy": {"defaultNamespace": "acme-default", "allowedPrefixes": ["acme-"], "allowCreate": True}}}]
        def patch(self, plural, name, value): self.patches.append((plural, name, value))
    fake = ExpiryKube()
    monkeypatch.setattr(controller, "KUBE", fake)
    monkeypatch.setattr(controller, "utcnow", lambda: datetime(2026, 9, 28, tzinfo=timezone.utc))
    resource = {"metadata": {"name": "acme-pr", "uid": "uid-1"}, "spec": {"tenantRef": "acme", "namespaceName": "acme-pr", **spec}}
    controller.reconcile_tenant_namespace(resource, {"acme": {"metadata": {"name": "acme", "uid": "tenant-uid"}, "spec": {"lifecycle": "Active"}}})
    assert fake.patches == [("tenantnamespaces", "acme-pr", {"spec": {"operation": "EnsureAbsent"}})]


class FakeKube:
    def __init__(self, bindings, tenants):
        self.values = {"tenantidentitybindings": bindings, "tenants": tenants}

    def list(self, plural):
        return self.values[plural]


def binding(tenant, digest="sha256:" + "a" * 64, revoked=False, role="viewer"):
    return {"spec": {"tenantRef": tenant, "issuer": "https://dex.service.re8ch.com", "subjectHash": digest, "role": role, "revoked": revoked}}


def group_binding(tenant, group, role):
    return {"spec": {"tenantRef": tenant, "issuer": "https://dex.service.re8ch.com", "group": group, "role": role}}


def tenant(name, lifecycle="Active"):
    return {"metadata": {"name": name}, "spec": {"lifecycle": lifecycle}}


def test_tenant_grant_projection_is_scoped_and_omits_extra_fields(monkeypatch):
    class GrantKube:
        def list(self, plural):
            assert plural == "tenants"
            return [
                {"metadata": {"name": "re8ch"}, "spec": {"lifecycle": "Active", "grants": [
                    {"name": "database", "consumableRef": "database.postgresql.shared.v1", "roleRef": "operator", "lifecycle": "Active", "internalNote": "do-not-publish"},
                    {"name": "paused", "consumableRef": "sandbox.runtime.v1", "roleRef": "admin", "lifecycle": "Suspended"},
                ]}},
                {"metadata": {"name": "other"}, "spec": {"lifecycle": "Active", "grants": [{"name": "other-only", "consumableRef": "network.tenant.v1"}]}},
            ]
    monkeypatch.setattr(controller, "KUBE", GrantKube())
    assert controller.tenant_grant_projection("re8ch") == [
        {"name": "database", "consumableRef": "database.postgresql.shared.v1", "roleRef": "operator", "lifecycle": "Active"},
        {"name": "paused", "consumableRef": "sandbox.runtime.v1", "roleRef": "admin", "lifecycle": "Suspended"},
    ]
    controller.require_tenant_grant("re8ch", "database.postgresql.shared.v1")
    with pytest.raises(PermissionError, match="active tenant grant"):
        controller.require_tenant_grant("re8ch", "sandbox.runtime.v1")
    with pytest.raises(PermissionError, match="active tenant grant"):
        controller.require_tenant_grant("re8ch", "network.tenant.v1")
    with pytest.raises(PermissionError, match="active tenant definition"):
        controller.tenant_grant_projection("missing")


def test_tenant_capability_route_requires_service_identity_and_active_tenant(monkeypatch):
    class GrantKube:
        def list(self, plural):
            assert plural == "tenants"
            return [{"metadata": {"name": "re8ch"}, "spec": {"lifecycle": "Active", "grants": [
                {"name": "storage", "consumableRef": "storage.volume.v1", "roleRef": "operator", "lifecycle": "Active"}]}}]
    monkeypatch.setattr(controller, "KUBE", GrantKube())
    monkeypatch.setattr(controller, "CLAIM_SERVICE_TOKEN", "service-only")

    class Request:
        path = "/v1/capabilities"
        headers = {"X-Tenant-Caller": "tenant", "X-Tenant-Service-Token": "wrong", "X-Tenant-Ref": "re8ch"}

        def send_json(self, status, value):
            self.response = (status, value)

    request = Request()
    controller.Handler.do_GET(request)
    assert request.response[0] == 404
    request.headers = {**request.headers, "X-Tenant-Service-Token": "service-only"}
    controller.Handler.do_GET(request)
    assert request.response == (200, {"tenantRef": "re8ch", "grants": [
        {"name": "storage", "consumableRef": "storage.volume.v1", "roleRef": "operator", "lifecycle": "Active"}],
        "limits": {"maxPublicEndpoints": 5}})
    request.headers = {**request.headers, "X-Tenant-Ref": "other"}
    controller.Handler.do_GET(request)
    assert request.response[0] == 403


def test_provider_service_request_creates_tenant_scoped_pending_instance(monkeypatch):
    class ProviderKube:
        def __init__(self):
            self.created = None
            self.status = None
        def list(self, plural, namespace=None):
            if plural == "tenantserviceinstances": return []
            if plural == "tenants": return [{"metadata": {"name": "acme"}, "spec": {"lifecycle": "Active", "grants": [
                {"name": "registry", "consumableRef": "registry.harbor.v1", "roleRef": "operator", "lifecycle": "Active"}]}}]
            raise AssertionError(plural)
        def create(self, plural, value, namespace):
            self.created = (plural, value, namespace)
            return value
        def patch_status(self, plural, name, status, namespace):
            self.status = status
    fake = ProviderKube()
    monkeypatch.setattr(controller, "KUBE", fake)
    monkeypatch.setattr(controller, "CLAIM_SERVICE_TOKEN", "test-token")
    monkeypatch.setattr(controller, "runtime_namespace", lambda _tenant: "acme")
    monkeypatch.setattr(controller, "harbor_project", lambda _tenant: "acme")
    body = {"name": "registry", "spec": {"serviceClass": "registry.harbor.v1", "planRef": "build-push", "parameters": {"quotaGiB": 10, "identityUserRef": "11111111-1111-4111-8111-111111111111"}}, "idempotencyKey": "create-12345"}
    class Request:
        path = "/v1/services"
        headers = {"X-Tenant-Caller": "tenant", "X-Tenant-Ref": "acme", "X-Tenant-Service-Token": "test-token", "Content-Length": str(len(json.dumps(body).encode()))}
        rfile = io.BytesIO(json.dumps(body).encode())
        def send_json(self, status, value): self.response = (status, value)
    request = Request()
    controller.Handler.do_POST(request)
    assert request.response[0] == 202
    assert request.response[1]["state"] == "Provisioning"
    assert fake.created[0] == "tenantserviceinstances"
    assert fake.created[2] == "acme"
    assert fake.created[1]["spec"] == {"tenantRef": "acme", "serviceClass": "registry.harbor.v1", "plan": "build-push", "lifecycle": "Requested", "parameters": {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": "11111111-1111-4111-8111-111111111111"}}
    assert fake.status["phase"] == "Pending"


def test_model_gateway_provider_contract_is_bounded(monkeypatch):
    now = datetime(2026, 11, 11, tzinfo=timezone.utc)
    monkeypatch.setattr(controller, "utcnow", lambda: now)
    request = {"serviceClass": "ai.model-gateway.v1", "planRef": "budgeted", "parameters": {
        "models": ["kimi-k2-5", "deepseek-v4-flash"], "tokenBudget": 50_000,
        "concurrency": 4, "expiresAt": (now + timedelta(days=30)).isoformat().replace("+00:00", "Z"),
    }}
    value = controller.provider_service_spec("re8ch", "agent-models", request)
    assert value["models"] == ["deepseek-v4-flash", "kimi-k2-5"]
    assert value["tokenBudget"] == 50_000
    for change, message in [
        ({"models": ["*"]}, "allowlist"),
        ({"models": ["all-team-models"]}, "allowlist"),
        ({"models": [None]}, "allowlist"),
        ({"tokenBudget": 999}, "tokenBudget"),
        ({"concurrency": 33}, "concurrency"),
        ({"expiresAt": (now + timedelta(days=91)).isoformat().replace("+00:00", "Z")}, "90 days"),
    ]:
        invalid = json.loads(json.dumps(request))
        invalid["parameters"].update(change)
        with pytest.raises(PermissionError, match=message):
            controller.provider_service_spec("re8ch", "agent-models", invalid)


def test_agent_rendering_provider_contract_is_re8ch_parameterless():
    request = {"serviceClass": "application.agent-rendering.v1", "planRef": "managed-access", "parameters": {}}
    assert controller.provider_service_spec("re8ch", "agent-rendering", request) == {}
    with pytest.raises(PermissionError, match="Re8ch managed-access"):
        controller.provider_service_spec("acme", "agent-rendering", request)
    invalid = json.loads(json.dumps(request))
    invalid["parameters"] = {"endpoint": "https://attacker.invalid"}
    with pytest.raises(PermissionError, match="Re8ch managed-access"):
        controller.provider_service_spec("re8ch", "agent-rendering", invalid)


def test_stalwart_provider_contract_requires_bounded_member_identity():
    request = {"serviceClass": "collaboration.stalwart.v1", "planRef": "member", "parameters": {
        "identityUserRef": "11111111-1111-4111-8111-111111111111", "storageGiB": 5,
        "retentionClass": "standard",
    }}
    assert controller.provider_service_spec("re8ch", "member-mail", request) == request["parameters"]
    invalid = json.loads(json.dumps(request)); invalid["parameters"]["storageGiB"] = 21
    with pytest.raises(PermissionError, match="storageGiB"):
        controller.provider_service_spec("re8ch", "member-mail", invalid)
    invalid = json.loads(json.dumps(request)); invalid["parameters"]["identityUserRef"] = "admin@re8ch.com"
    with pytest.raises(PermissionError, match="identityUserRef"):
        controller.provider_service_spec("re8ch", "member-mail", invalid)


def test_cubesandbox_provider_contract_requires_immutable_bounded_runtime():
    request = {"serviceClass": "sandbox.runtime.v1", "planRef": "artifact-retained", "parameters": {
        "imageDigest": "ghcr.io/re8ch/codex@sha256:" + "a" * 64, "cpu": 4, "memory": 8192,
        "storageGiB": 20, "ttlSeconds": 3600, "networkClass": "restricted", "retentionClass": "checkpoint",
    }}
    assert controller.provider_service_spec("re8ch", "agent-sandbox", request) == request["parameters"]
    invalid = json.loads(json.dumps(request)); invalid["parameters"]["imageDigest"] = "ghcr.io/re8ch/codex:latest"
    with pytest.raises(PermissionError, match="immutable"):
        controller.provider_service_spec("re8ch", "agent-sandbox", invalid)
    defaults = json.loads(json.dumps(request))
    del defaults["parameters"]["networkClass"]
    assert controller.provider_service_spec("re8ch", "agent-sandbox", defaults)["networkClass"] == "internet"
    assert controller.provider_service_spec("acme", "agent-sandbox", defaults)["networkClass"] == "restricted"
    invalid = json.loads(json.dumps(request)); invalid["parameters"]["networkClass"] = "host"
    with pytest.raises(PermissionError, match="network"):
        controller.provider_service_spec("re8ch", "agent-sandbox", invalid)


def test_agent_provider_classes_are_explicitly_multi_instance():
    assert controller.MULTI_INSTANCE_PROVIDER_CLASSES == {
        "ai.model-gateway.v1", "collaboration.stalwart.v1", "database.postgresql.shared.v1", "sandbox.runtime.v1",
    }
    assert controller.MULTI_INSTANCE_PROVIDER_CLASSES < controller.PROVIDER_SERVICE_CLASSES


def test_provider_service_contract_rejects_cross_tenant_and_over_quota(monkeypatch):
    monkeypatch.setattr(controller, "harbor_project", lambda _tenant: "acme")
    with pytest.raises(PermissionError, match="outside the authenticated tenant"):
        controller.provider_service_spec("acme", "registry", {"serviceClass": "registry.harbor.v1", "planRef": "pull", "parameters": {"project": "other", "quotaGiB": 10, "identityUserRef": "11111111-1111-4111-8111-111111111111"}})
    with pytest.raises(PermissionError, match="outside the published limits"):
        controller.provider_service_spec("acme", "registry", {"serviceClass": "registry.harbor.v1", "planRef": "pull", "parameters": {"quotaGiB": 1025, "identityUserRef": "11111111-1111-4111-8111-111111111111"}})


def test_harbor_legacy_project_alias_is_exact_and_tenant_bounded(monkeypatch):
    monkeypatch.setattr(controller, "harbor_project", lambda tenant: tenant)
    request = {"serviceClass": "registry.harbor.v1", "planRef": "build-push",
               "parameters": {"project": "ledger", "quotaGiB": 10, "robotDurationDays": 90}}
    assert controller.provider_service_spec("re8ch", "ledger-build-registry", request) == {
        "project": "ledger", "quotaGiB": 10, "robotDurationDays": 90}
    with pytest.raises(PermissionError, match="outside the authenticated tenant"):
        controller.provider_service_spec("acme", "ledger-build-registry", request)
    request["parameters"]["project"] = "another-legacy-project"
    with pytest.raises(PermissionError, match="outside the authenticated tenant"):
        controller.provider_service_spec("re8ch", "another-registry", request)


def test_harbor_allows_distinct_projects_but_rejects_duplicate_active_project(monkeypatch):
    class ProviderKube:
        def __init__(self, existing_project):
            self.existing_project = existing_project
            self.created = None

        def list(self, plural, namespace=None):
            if plural == "tenantserviceinstances":
                return [{"metadata": {"name": "existing-registry"},
                         "spec": {"tenantRef": "re8ch", "serviceClass": "registry.harbor.v1",
                                  "parameters": {"project": self.existing_project}},
                         "status": {"phase": "Ready"}}]
            if plural == "tenants":
                return [{"metadata": {"name": "re8ch"}, "spec": {"lifecycle": "Active", "grants": [
                    {"name": "registry", "consumableRef": "registry.harbor.v1", "roleRef": "operator", "lifecycle": "Active"}]}}]
            raise AssertionError(plural)

        def create(self, plural, value, namespace):
            self.created = (plural, value, namespace)
            return value

        def patch_status(self, *_args):
            return None

    monkeypatch.setattr(controller, "CLAIM_SERVICE_TOKEN", "test-token")
    monkeypatch.setattr(controller, "runtime_namespace", lambda _tenant: "re8ch-default")
    monkeypatch.setattr(controller, "harbor_project", lambda tenant: tenant)
    body = {"name": "ledger-build-registry", "spec": {"serviceClass": "registry.harbor.v1",
            "planRef": "build-push", "parameters": {"project": "ledger", "quotaGiB": 10,
            "robotDurationDays": 90}}, "idempotencyKey": "ledger-registry-3903"}

    class Request:
        path = "/v1/services"
        headers = {"X-Tenant-Caller": "tenant", "X-Tenant-Ref": "re8ch",
                   "X-Tenant-Service-Token": "test-token"}

        def __init__(self):
            raw = json.dumps(body).encode()
            self.headers = {**self.headers, "Content-Length": str(len(raw))}
            self.rfile = io.BytesIO(raw)

        def send_json(self, status, value):
            self.response = (status, value)

    distinct = ProviderKube("re8ch")
    monkeypatch.setattr(controller, "KUBE", distinct)
    request = Request()
    controller.Handler.do_POST(request)
    assert request.response[0] == 202
    assert distinct.created[1]["spec"]["parameters"]["project"] == "ledger"

    duplicate = ProviderKube("ledger")
    monkeypatch.setattr(controller, "KUBE", duplicate)
    request = Request()
    controller.Handler.do_POST(request)
    assert request.response[0] == 403
    assert request.response[1]["error"] == "one active Harbor Registry instance per tenant and project is allowed"
    assert duplicate.created is None


@pytest.mark.parametrize("tenant,status", [
    ("re8ch", 202),
    ("personal-11111111-1111-4111-8111-111111111111", 403),
])
def test_second_postgresql_instance_is_allowed_for_organizations_only(monkeypatch, tenant, status):
    service_class = "database.postgresql.shared.v1"

    class ProviderKube:
        created = None

        def list(self, plural, namespace=None):
            assert plural == "tenantserviceinstances"
            return [{"metadata": {"name": "ledger-books"},
                     "spec": {"tenantRef": tenant, "serviceClass": service_class},
                     "status": {"phase": "Ready"}}]

        def create(self, plural, value, namespace):
            self.created = value
            return value

        def patch_status(self, *_args):
            return None

    kube = ProviderKube()
    monkeypatch.setattr(controller, "KUBE", kube)
    monkeypatch.setattr(controller, "CLAIM_SERVICE_TOKEN", "test-token")
    monkeypatch.setattr(controller, "runtime_namespace", lambda _tenant: "tenant-default")
    monkeypatch.setattr(controller, "require_tenant_grant", lambda *_args: None)
    raw = json.dumps({"name": "compocv-db", "spec": {"serviceClass": service_class, "planRef": "standard",
                      "parameters": {"storageGiB": 1, "connectionClass": "small"}},
                      "idempotencyKey": "compocv-db-5822"}).encode()

    class Request:
        path = "/v1/services"
        headers = {"X-Tenant-Caller": "tenant", "X-Tenant-Ref": tenant,
                   "X-Tenant-Service-Token": "test-token", "Content-Length": str(len(raw))}
        rfile = io.BytesIO(raw)

        def send_json(self, code, value):
            self.response = (code, value)

    request = Request()
    controller.Handler.do_POST(request)
    assert request.response[0] == status
    assert (kube.created is not None) == (status == 202)


def test_github_enterprise_governance_is_admin_only_parameterless_singleton():
    request = {"serviceClass": "integration.github.enterprise-governance.v1",
               "planRef": "managed-governance", "parameters": {}}
    assert controller.provider_service_spec("admin", "github-enterprise-governance", request) == {}
    with pytest.raises(PermissionError, match="Admin-only singleton"):
        controller.provider_service_spec("re8ch", "github-enterprise-governance", request)
    with pytest.raises(PermissionError, match="Admin-only singleton"):
        controller.provider_service_spec("admin", "another-name", request)
    request["parameters"] = {"installationId": 180243962}
    with pytest.raises(PermissionError, match="parameterless"):
        controller.provider_service_spec("admin", "github-enterprise-governance", request)


def test_ssh_broker_is_admin_only_parameterless_singleton():
    request = {"serviceClass": "infrastructure.ssh-broker.v1",
               "planRef": "admin-managed", "parameters": {}}
    assert controller.provider_service_spec("admin", "ssh-broker", request) == {}
    with pytest.raises(PermissionError, match="Admin-only singleton"):
        controller.provider_service_spec("re8ch", "ssh-broker", request)
    with pytest.raises(PermissionError, match="Admin-only singleton"):
        controller.provider_service_spec("admin", "another-name", request)
    request["parameters"] = {"address": "caller-supplied.invalid"}
    with pytest.raises(PermissionError, match="parameterless"):
        controller.provider_service_spec("admin", "ssh-broker", request)


def test_postgresql_adoption_uses_exact_organization_and_authority_pairs():
    request = {"serviceClass": "database.postgresql.shared.v1", "planRef": "standard", "parameters": {}}
    for tenant, name in (("re8ch", "pg-re8ch"), ("admin", "pg-identity"), ("admin", "pg-billing")):
        assert controller.provider_service_spec(tenant, name, request) == {}
        assert controller.postgresql_access(tenant, name) == (
            "pigsty-postgresql-adoption", "DatabaseAdministrationCapability"
        )
    for tenant, name in (("admin", "pg-re8ch"), ("re8ch", "pg-identity"), ("re8ch", "pg-billing")):
        with pytest.raises(PermissionError, match="storageGiB"):
            controller.provider_service_spec(tenant, name, request)
    with pytest.raises(PermissionError, match="storageGiB"):
        controller.provider_service_spec("re8ch", "postgresql-shared", request)
    tenant_request = {**request, "parameters": {"storageGiB": 20, "extensions": ["pgcrypto"]}}
    assert controller.provider_service_spec("re8ch", "orders", tenant_request) == {
        "storageGiB": 20,
        "connectionClass": "standard",
        "backupClass": "pigsty-pitr",
        "retentionClass": "standard",
        "extensions": ["pgcrypto"],
    }
    with pytest.raises(PermissionError, match="storageGiB"):
        controller.provider_service_spec("admin", "another-name", request)
    request["parameters"] = {"storageGiB": 10}
    with pytest.raises(PermissionError, match="parameterless"):
        controller.provider_service_spec("re8ch", "pg-re8ch", request)


def test_harbor_build_plan_can_be_tenant_owned_without_human_identity(monkeypatch):
    monkeypatch.setattr(controller, "harbor_project", lambda _tenant: "acme")
    request = {"serviceClass": "registry.harbor.v1", "planRef": "build-push",
               "parameters": {"quotaGiB": 10, "robotDurationDays": 30}}
    assert controller.provider_service_spec("acme", "registry-build", request) == {
        "project": "acme", "quotaGiB": 10, "robotDurationDays": 30}
    request["planRef"] = "project-admin"
    with pytest.raises(PermissionError, match="requires an active human"):
        controller.provider_service_spec("acme", "registry-admin", request)


def test_grafana_service_contract_publishes_only_app_and_kube_metrics(monkeypatch):
    monkeypatch.delenv("GRAFANA_TENANT_BINDINGS_JSON", raising=False)
    request = {"serviceClass": "observability.grafana.v1", "planRef": "viewer", "parameters": {
        "datasourceRefs": ["kube", "app"], "folderRefs": [], "humanLogin": "acme-admin",
        "identityUserRef": "11111111-1111-4111-8111-111111111111"}}
    result = controller.provider_service_spec("acme", "grafana", request)
    assert result["datasourceRefs"] == ["app", "kube"]
    request["parameters"]["datasourceRefs"] = ["platform"]
    with pytest.raises(PermissionError, match="currently publishes"):
        controller.provider_service_spec("acme", "grafana", request)

def test_claim_reads_return_empty_only_when_runtime_namespace_is_absent(monkeypatch):
    class ClaimsKube:
        exists = False
        def get(self, plural, name, namespace=None, api=None):
            assert (plural, name, namespace, api) == ("namespaces", "openai-review-demo", None, "api/v1")
            if not self.exists:
                raise urllib.error.HTTPError("", 404, "missing", {}, None)
            return {"metadata": {"name": name}}
        def list(self, plural, namespace=None):
            assert (plural, namespace) == ("tenantresourceclaims", "openai-review-demo")
            raise urllib.error.HTTPError("", 403, "forbidden", {}, None)
    fake = ClaimsKube()
    monkeypatch.setattr(controller, "KUBE", fake)
    monkeypatch.setattr(controller, "runtime_namespace", lambda _tenant: "openai-review-demo")
    monkeypatch.setattr(controller, "CLAIM_SERVICE_TOKEN", "test-token")
    class Request:
        path = "/v1/claims"
        headers = {"X-Tenant-Caller": "tenant", "X-Tenant-Ref": "review", "X-Tenant-Service-Token": "test-token"}
        def send_json(self, status, value):
            self.response = (status, value)
    request = Request()
    controller.Handler.do_GET(request)
    assert request.response == (200, {"items": []})
    request.path = "/v1/claims/example"
    controller.Handler.do_GET(request)
    assert request.response == (404, {"error": "claim_not_found"})
    fake.exists = True
    request.path = "/v1/claims"
    controller.Handler.do_GET(request)
    assert request.response == (403, {"error": "cluster_api_error"})


def test_identity_resolves_only_one_active_tenant(monkeypatch):
    monkeypatch.setattr(controller, "KUBE", FakeKube([binding("acme")], [tenant("acme")]))
    assert controller.resolve("https://dex.service.re8ch.com/", "sha256:" + "a" * 64) == {"tenantRef": "acme", "role": "viewer", "defaultNamespace": "acme", "runtimeNamespaceRef": "acme"}


def test_group_identity_resolves_highest_role_for_one_tenant(monkeypatch):
    bindings = [
        group_binding("artchais", "Artchais:tenant-viewers", "viewer"),
        group_binding("artchais", "Artchais:tenant-operators", "operator"),
    ]
    monkeypatch.setattr(controller, "KUBE", FakeKube(bindings, [tenant("artchais")]))
    result = controller.resolve("https://dex.service.re8ch.com", "", ["Artchais:tenant-viewers", "Artchais:tenant-operators"])
    assert result == {"tenantRef": "artchais", "role": "operator", "defaultNamespace": "artchais", "runtimeNamespaceRef": "artchais"}


def test_tenant_publication_excludes_admin_binding(monkeypatch):
    bindings = [
        group_binding("admin", "re8ch:tenant-admins", "admin"),
        group_binding("artchais", "Artchais:tenant-operators", "operator"),
    ]
    monkeypatch.setattr(controller, "KUBE", FakeKube(bindings, [tenant("admin"), tenant("artchais")]))
    groups = ["re8ch:tenant-admins", "Artchais:tenant-operators"]
    assert controller.resolve("https://dex.service.re8ch.com", "", groups, caller="tenant")["tenantRef"] == "artchais"
    assert controller.resolve("https://dex.service.re8ch.com", "", groups, caller="admin")["tenantRef"] == "admin"


def test_admin_identity_projects_to_re8ch_operator_in_tenant_publication(monkeypatch):
    bindings = [
        group_binding("admin", "re8ch:tenant-admins", "admin"),
        group_binding("re8ch", "re8ch:tenant-admins", "operator"),
    ]
    monkeypatch.setattr(
        controller, "KUBE", FakeKube(bindings, [tenant("admin"), tenant("re8ch")])
    )
    groups = ["re8ch:tenant-admins"]
    assert controller.resolve("https://dex.service.re8ch.com", "", groups, caller="tenant") == {
        "tenantRef": "re8ch",
        "role": "operator",
        "defaultNamespace": "re8ch",
        "runtimeNamespaceRef": "re8ch",
    }
    assert controller.resolve("https://dex.service.re8ch.com", "", groups, caller="admin") == {
        "tenantRef": "admin",
        "role": "admin",
        "defaultNamespace": "admin",
        "runtimeNamespaceRef": "admin",
    }


def test_namespace_policy_rejects_foreign_and_reserved_names(monkeypatch):
    value = tenant("re8ch")
    value["spec"]["namespacePolicy"] = {"defaultNamespace": "re8ch-default", "allowedPrefixes": ["re8ch-"], "maxNamespaces": 20, "allowCreate": True, "allowDelete": True}
    monkeypatch.setattr(controller, "KUBE", FakeKube([], [value]))
    assert controller.validate_tenant_namespace("re8ch", "re8ch-demo", "EnsurePresent")["maxNamespaces"] == 20
    with pytest.raises(PermissionError, match="outside"):
        controller.validate_tenant_namespace("re8ch", "ledger", "EnsurePresent")
    with pytest.raises(PermissionError, match="outside"):
        controller.validate_tenant_namespace("re8ch", "artchais-demo", "EnsurePresent")


def test_namespace_resources_bind_only_namespaced_tenant_authority(monkeypatch):
    value = tenant("re8ch")
    value["metadata"]["uid"] = "tenant-uid"
    monkeypatch.setattr(controller, "KUBE", FakeKube([group_binding("re8ch", "re8ch:tenant-admins", "operator")], [value]))
    resources = controller.tenant_namespace_resources(value, "re8ch-demo")
    namespace = resources[0]
    assert namespace["metadata"]["annotations"]["tenancy.re8ch.com/tenant-uid"] == "tenant-uid"
    assert namespace["metadata"]["labels"]["tenancy.re8ch.com/tenant"] == "re8ch"
    assert namespace["metadata"]["labels"]["saas.re8ch.com/tenant"] == "re8ch"
    assert namespace["metadata"]["labels"]["tenancy.re8ch.com/managed"] == "true"
    role = next(item for item in resources if item["kind"] == "Role")
    assert "namespaces" not in str(role["rules"])
    assert "clusterroles" not in str(role["rules"])
    assert "httproutes" not in str(role["rules"])
    route_role = next(item for item in resources if item["kind"] == "Role" and item["metadata"]["name"] == "tenant-publicedge-route-manager")
    route_binding = next(item for item in resources if item["kind"] == "RoleBinding" and item["metadata"]["name"] == "tenant-publicedge-route-manager")
    assert route_role["rules"][0]["resources"] == ["httproutes"]
    assert route_binding["subjects"] == [{"kind": "ServiceAccount", "name": "tenant-api", "namespace": "tenant-infrastructure"}]
    metrics = next(item for item in resources if item["kind"] == "NetworkPolicy" and item["metadata"]["name"] == "tenant-metrics-scrape")
    assert metrics["spec"]["podSelector"] == {"matchLabels": {"observability.re8ch.com/scrape": "true"}}
    assert metrics["spec"]["ingress"] == [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "observability-system"}}, "podSelector": {"matchLabels": {"app.kubernetes.io/name": "vmagent", "app.kubernetes.io/instance": "re8ch"}}}], "ports": [{"protocol": "TCP", "port": "metrics"}]}]


def test_personal_namespace_qualifies_for_shared_publicedge_listener(monkeypatch):
    personal_ref = "personal-6a68c4a3-96e6-44ef-a0fd-c39fadd4ee38"
    value = tenant(personal_ref)
    value["metadata"]["uid"] = "personal-uid"
    monkeypatch.setattr(controller, "KUBE", FakeKube([], [value]))
    namespace = controller.tenant_namespace_resources(value, personal_ref + "-default")[0]
    labels = namespace["metadata"]["labels"]
    assert labels["saas.re8ch.com/tenant"] == personal_ref
    assert labels["tenancy.re8ch.com/tenant"] == personal_ref


def test_managed_exposure_allows_gateway_identity_only_to_service_backend(monkeypatch):
    tenant_ref, namespace = "re8ch", "re8ch-demo"
    route = {"metadata": {"name": "web", "namespace": namespace, "labels": {
        "tenancy.re8ch.com/tenant": tenant_ref, "tenancy.re8ch.com/managed-by": "tenant-exposure-controller"}},
        "spec": {"parentRefs": [{"name": "re8ch-gateway-canary", "namespace": "kube-system", "sectionName": "apps-wildcard-https"}],
                 "hostnames": ["re8ch-web.apps.re8ch.com"],
                 "rules": [{"backendRefs": [{"name": "web-service", "port": 80}]}]}}

    class ExposureKube:
        def get(self, plural, name, scope, api):
            assert (plural, name, scope, api) == ("services", "web-service", namespace, "api/v1")
            return {"spec": {"type": "ClusterIP", "selector": {"app": "web"},
                             "ports": [{"port": 80, "targetPort": "http", "protocol": "TCP"}]}}

    monkeypatch.setattr(controller, "KUBE", ExposureKube())
    policy = controller.tenant_exposure_policy(route, tenant_ref, namespace)
    assert policy["metadata"]["name"] == "tenant-exposure-web"
    assert policy["spec"] == {"endpointSelector": {"matchLabels": {"app": "web"}},
                              "ingress": [{"fromEntities": ["ingress"], "toPorts": [{"ports": [{"port": "http", "protocol": "TCP"}]}]}]}
    admitted = json.loads(json.dumps(route))
    admitted["spec"]["parentRefs"][0].update(group="gateway.networking.k8s.io", kind="Gateway")
    assert controller.tenant_exposure_policy(admitted, tenant_ref, namespace) == policy
    for key, replacement in (("group", ""), ("group", "foreign.example"), ("kind", ""), ("kind", "Service"),
                             ("name", "other"), ("namespace", "other"), ("sectionName", "other"), ("port", 443)):
        invalid = json.loads(json.dumps(admitted))
        invalid["spec"]["parentRefs"][0][key] = replacement
        with pytest.raises(PermissionError, match="route authority"):
            controller.tenant_exposure_policy(invalid, tenant_ref, namespace)
    doubled = json.loads(json.dumps(admitted))
    doubled["spec"]["parentRefs"] *= 2
    with pytest.raises(PermissionError, match="route authority"):
        controller.tenant_exposure_policy(doubled, tenant_ref, namespace)
    for field, replacement in (("parentRefs", [{"name": "foreign"}]),
                               ("hostnames", ["other.apps.re8ch.com"]),
                               ("rules", [{"backendRefs": [{"name": "web-service", "namespace": "other", "port": 80}]}])):
        altered = json.loads(json.dumps(route))
        altered["spec"][field] = replacement
        with pytest.raises(PermissionError):
            controller.tenant_exposure_policy(altered, tenant_ref, namespace)
    foreign = json.loads(json.dumps(route))
    foreign["metadata"]["labels"]["tenancy.re8ch.com/tenant"] = "other"
    assert controller.tenant_exposure_policy(foreign, tenant_ref, namespace) is None

    class SelectorlessService:
        def get(self, *_args):
            return {"spec": {"type": "ClusterIP", "ports": [{"port": 80, "protocol": "TCP"}]}}

    monkeypatch.setattr(controller, "KUBE", SelectorlessService())
    with pytest.raises(PermissionError, match="selector-backed"):
        controller.tenant_exposure_policy(route, tenant_ref, namespace)


def test_exposure_policy_reconciliation_removes_deleted_routes(monkeypatch):
    tenant_ref, namespace = "re8ch", "re8ch-demo"

    class ExposureKube:
        def __init__(self):
            self.deleted = []

        def list(self, plural, scope, api):
            assert scope == namespace
            if plural == "httproutes":
                return []
            assert (plural, api) == ("ciliumnetworkpolicies", "apis/cilium.io/v2")
            return [{"metadata": {"name": "tenant-exposure-old", "labels": {
                "tenancy.re8ch.com/tenant": tenant_ref, "tenancy.re8ch.com/managed-by": "tenant-exposure-controller"}}},
                {"metadata": {"name": "tenant-exposure-other", "labels": {
                    "tenancy.re8ch.com/tenant": "other", "tenancy.re8ch.com/managed-by": "tenant-exposure-controller"}}}]

        def delete(self, plural, name, scope, api):
            self.deleted.append((plural, name, scope, api))

    fake = ExposureKube()
    monkeypatch.setattr(controller, "KUBE", fake)
    controller.reconcile_exposure_policies(tenant_ref, namespace, granted=True)
    assert fake.deleted == [("ciliumnetworkpolicies", "tenant-exposure-old", namespace, "apis/cilium.io/v2")]

    fake.deleted.clear()
    fake.list = lambda plural, scope, api: ([{"metadata": {"name": "tenant-exposure-old", "labels": {
        "tenancy.re8ch.com/tenant": tenant_ref, "tenancy.re8ch.com/managed-by": "tenant-exposure-controller"}}}]
        if plural == "ciliumnetworkpolicies" else pytest.fail("revoked Exposure queried HTTPRoutes"))
    controller.reconcile_exposure_policies(tenant_ref, namespace, granted=False)
    assert fake.deleted == [("ciliumnetworkpolicies", "tenant-exposure-old", namespace, "apis/cilium.io/v2")]


def test_exposure_policy_does_not_replace_unmanaged_policy(monkeypatch):
    route = {"metadata": {"name": "web", "namespace": "re8ch-demo", "labels": {
        "tenancy.re8ch.com/tenant": "re8ch", "tenancy.re8ch.com/managed-by": "tenant-exposure-controller"}},
        "spec": {"parentRefs": [{"name": "re8ch-gateway-canary", "namespace": "kube-system", "sectionName": "apps-wildcard-https"}],
                 "hostnames": ["re8ch-web.apps.re8ch.com"], "rules": [{"backendRefs": [{"name": "web", "port": 80}]}]}}

    class ExposureKube:
        def __init__(self):
            self.applied = []

        def list(self, plural, _namespace, _api):
            return [route] if plural == "httproutes" else []

        def get(self, plural, _name, _namespace, _api):
            if plural == "services":
                return {"spec": {"type": "ClusterIP", "selector": {"app": "web"}, "ports": [{"port": 80}]}}
            return {"metadata": {"labels": {"tenancy.re8ch.com/tenant": "other"}}}

        def apply(self, value):
            self.applied.append(value)

    fake = ExposureKube()
    monkeypatch.setattr(controller, "KUBE", fake)
    controller.reconcile_exposure_policies("re8ch", "re8ch-demo", granted=True)
    assert fake.applied == []

    def missing_policy(plural, _name, _namespace, _api):
        if plural == "services":
            return {"spec": {"type": "ClusterIP", "selector": {"app": "web"}, "ports": [{"port": 80}]}}
        raise urllib.error.HTTPError("", 404, "missing", {}, None)

    fake.get = missing_policy
    controller.reconcile_exposure_policies("re8ch", "re8ch-demo", granted=True)
    assert len(fake.applied) == 1
    assert fake.applied[0]["spec"]["ingress"][0]["fromEntities"] == ["ingress"]


def test_namespace_rejects_tenant_ref_too_long_for_publicedge_label(monkeypatch):
    value = tenant("tenant-" + "x" * 58)
    value["metadata"]["uid"] = "too-long-uid"
    monkeypatch.setattr(controller, "KUBE", FakeKube([], [value]))
    with pytest.raises(ValueError, match="label value limit"):
        controller.tenant_namespace_resources(value, "tenant-demo")


def test_groups_spanning_tenants_are_denied(monkeypatch):
    bindings = [group_binding("artchais", "Artchais:tenant-admins", "admin"), group_binding("other", "Other:tenant-admins", "admin")]
    monkeypatch.setattr(controller, "KUBE", FakeKube(bindings, [tenant("artchais"), tenant("other")]))
    with pytest.raises(PermissionError):
        controller.resolve("https://dex.service.re8ch.com", "", ["Artchais:tenant-admins", "Other:tenant-admins"])
    assert controller.resolve("https://dex.service.re8ch.com", "", ["Artchais:tenant-admins", "Other:tenant-admins"], default_tenant="other")["tenantRef"] == "other"
    assert controller.resolve("https://dex.service.re8ch.com", "", ["Artchais:tenant-admins", "Other:tenant-admins"], requested_tenant="artchais", default_tenant="other")["tenantRef"] == "artchais"
    with pytest.raises(PermissionError):
        controller.resolve("https://dex.service.re8ch.com", "", ["Artchais:tenant-admins"], requested_tenant="other")


def test_explicit_subject_binding_overrides_group_membership_in_another_tenant(monkeypatch):
    digest = "sha256:" + "a" * 64
    bindings = [
        binding("re8ch", digest=digest, role="operator"),
        group_binding("artchais", "Artchais", "viewer"),
    ]
    monkeypatch.setattr(
        controller,
        "KUBE",
        FakeKube(bindings, [tenant("re8ch"), tenant("artchais")]),
    )

    assert controller.resolve(
        "https://dex.service.re8ch.com", digest, ["Artchais"], requested_tenant="re8ch"
    ) == {
        "tenantRef": "re8ch",
        "role": "operator",
        "defaultNamespace": "re8ch",
        "runtimeNamespaceRef": "re8ch",
    }


def test_subject_and_group_roles_union_inside_selected_tenant(monkeypatch):
    digest = "sha256:" + "a" * 64
    bindings = [binding("artchais", digest=digest, role="viewer"), group_binding("artchais", "Artchais:tenant-admins", "admin")]
    monkeypatch.setattr(controller, "KUBE", FakeKube(bindings, [tenant("artchais")]))
    assert controller.resolve("https://dex.service.re8ch.com", digest, ["Artchais:tenant-admins"], requested_tenant="artchais")["role"] == "admin"


def test_controller_exposes_only_admin_and_tenant_callers():
    assert controller.ALLOWED_CALLERS == {"admin", "tenant"}


def test_kubernetes_get_retries_api_rate_limit_without_replaying_writes(monkeypatch):
    client = controller.Kubernetes.__new__(controller.Kubernetes)
    client.base = "https://kubernetes.invalid"
    client.token = "test-token"
    client.ssl = None
    calls = []
    delays = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, *_):
            return b'{"items":[]}'

    def urlopen(request, **_):
        calls.append(request.get_method())
        if len(calls) == 1 or request.get_method() == "POST":
            raise urllib.error.HTTPError(request.full_url, 429, "rate limited", {"Retry-After": "2"}, None)
        return Response()

    monkeypatch.setattr(controller.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(controller.time, "sleep", delays.append)
    assert client.list("tenantserviceinstances") == []
    assert calls == ["GET", "GET"]
    assert delays == [2.0]

    with pytest.raises(urllib.error.HTTPError) as exc:
        client.request("POST", "/apis/example", {"name": "test"})
    assert exc.value.code == 429
    assert calls == ["GET", "GET", "POST"]
    assert delays == [2.0]


def test_lease_creation_uses_kubernetes_microtime(monkeypatch):
    client = controller.Kubernetes.__new__(controller.Kubernetes)
    requests = []

    def request(method, path, body=None, content_type="application/json"):
        requests.append((method, path, body))
        if method == "GET":
            raise controller.urllib.error.HTTPError(path, 404, "not found", {}, None)
        return {}

    monkeypatch.setattr(client, "request", request)
    assert client.claim_lease() is True
    body = requests[-1][2]
    microtime = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")
    assert microtime.fullmatch(body["spec"]["acquireTime"])
    assert microtime.fullmatch(body["spec"]["renewTime"])


def test_lease_renewal_sends_a_complete_replace_document(monkeypatch):
    client = controller.Kubernetes.__new__(controller.Kubernetes)
    requests = []

    def request(method, path, body=None, content_type="application/json"):
        requests.append((method, path, body))
        if method == "GET":
            return {
                "apiVersion": "coordination.k8s.io/v1",
                "kind": "Lease",
                "metadata": {"name": controller.LEASE_NAME, "namespace": controller.NAMESPACE, "resourceVersion": "42"},
                "spec": {"holderIdentity": controller.IDENTITY, "acquireTime": "2026-09-13T00:00:00.000000Z", "renewTime": "2026-09-13T00:00:00.000000Z"},
            }
        return {}

    monkeypatch.setattr(client, "request", request)
    assert client.claim_lease() is True
    method, _, body = requests[-1]
    assert method == "PUT"
    assert body["apiVersion"] == "coordination.k8s.io/v1"
    assert body["kind"] == "Lease"
    assert body["metadata"] == {"name": controller.LEASE_NAME, "namespace": controller.NAMESPACE, "resourceVersion": "42"}
    assert body["spec"]["acquireTime"] == "2026-09-13T00:00:00.000000Z"


@pytest.mark.parametrize(
    "bindings,tenants",
    [
        ([], [tenant("acme")]),
        ([binding("acme"), binding("other")], [tenant("acme"), tenant("other")]),
        ([binding("acme", revoked=True)], [tenant("acme")]),
        ([binding("acme")], [tenant("acme", "Suspended")]),
    ],
)
def test_missing_ambiguous_revoked_or_inactive_identity_is_denied(monkeypatch, bindings, tenants):
    monkeypatch.setattr(controller, "KUBE", FakeKube(bindings, tenants))
    with pytest.raises(PermissionError):
        controller.resolve("https://dex.service.re8ch.com", "sha256:" + "a" * 64)


def test_bare_artchais_organization_enrolls_without_a_role_team(monkeypatch):
    import yaml
    docs = list(yaml.safe_load_all((ROOT / "platform/birfucate-metering/release.yaml").read_text()))
    release = next(item for item in docs if item["kind"] == "HelmRelease")
    tenants = release["spec"]["values"]["tenantPlatform"]["tenants"]
    artchais = next(item for item in tenants if item["name"] == "artchais")
    bindings = [
        group_binding("artchais", item["group"], item["role"])
        for item in artchais["identityBindings"]
        if "group" in item
    ]
    monkeypatch.setattr(controller, "KUBE", FakeKube(bindings, [tenant("artchais")]))
    assert controller.resolve("https://dex.service.re8ch.com", "", ["Artchais"])["role"] == "viewer"
    assert controller.resolve("https://dex.service.re8ch.com", "", ["Artchais", "Artchais:tenant-admins"])["role"] == "admin"
    with pytest.raises(PermissionError):
        controller.resolve("https://dex.service.re8ch.com", "", ["OtherOrganization"])
    with pytest.raises(PermissionError):
        controller.resolve("https://dex.service.re8ch.com", "", ["Artchais"], caller="admin")


class AmongClustersKube:
    def list(self, plural, namespace=None, api=None):
        if plural == "peers":
            return [{"metadata": {"name": "re8ch-artc"}, "spec": {"remoteIdentityRef": "artc", "suspended": False}}]
        if plural == "authenticatedlinks":
            return [{"metadata": {"name": "re8ch-artc"}, "spec": {"peerRef": "re8ch-artc"}}]
        return []


def among_spec(**parameters):
    return {"serviceClass": "network.among-clusters.v1", "planRef": "private", "parameters": {"sourceClusterRef": "artc", "destinationClusterRefs": ["re8ch"], "serviceRefs": ["network.egress.mihomo"], **parameters}}


def test_amongclusters_tenant_service_is_limited_to_artchais_mihomos_path(monkeypatch):
    monkeypatch.setattr(controller, "KUBE", AmongClustersKube())
    assert controller.among_clusters_spec("artchais", "mihomos", among_spec()) == among_spec()["parameters"]
    with pytest.raises(PermissionError, match="published for this tenant"):
        controller.among_clusters_spec("re8ch", "mihomos", among_spec())
    with pytest.raises(PermissionError, match="Mihomos"):
        controller.among_clusters_spec("artchais", "mihomos", among_spec(serviceRefs=["kubernetes.control-plane"]))
    with pytest.raises(PermissionError, match="approved artc"):
        controller.among_clusters_spec("artchais", "mihomos", among_spec(destinationClusterRefs=["other"]))


def test_amongclusters_policy_exposes_only_the_reviewed_import():
    instance = {"metadata": {"name": "mihomos", "uid": "instance-uid"}, "spec": {"tenantRef": "artchais"}}
    policy = controller.among_clusters_policy(instance)
    assert policy["metadata"]["namespace"] == "artchais"
    assert policy["spec"] == {"peerSelector": {"matchNames": ["re8ch-artc"]}, "serviceClasses": ["network.egress.mihomo"], "protocols": ["tcp"], "ports": [17891], "directions": ["import"], "maxAdvertisements": 1}


def test_organization_dependencies_require_real_admin_session(monkeypatch):
    class Reply(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): self.close()
    calls = []
    def identity(request, timeout):
        assert request.headers['Authorization'] == 'Bearer caller'
        assert request.full_url.endswith('/rpc/platform_session_entitlement')
        return Reply(json.dumps({'platformAdmin': False, 'subject': 'user', 'sessionId': 'login'}).encode())
    monkeypatch.setattr(controller.urllib.request, 'urlopen', identity)
    monkeypatch.setattr(controller, 'kube', lambda: calls.append('unexpected'))
    for auth in ('', 'Bearer caller'):
        with pytest.raises(PermissionError):
            controller.organization_dependencies('personal-user', auth)
    assert not calls


def test_organization_dependencies_include_retained_runtime_authority(monkeypatch):
    class Reply(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): self.close()
    monkeypatch.setattr(controller.urllib.request, 'urlopen', lambda *a, **kw: Reply(b'{"platformAdmin":true,"subject":"admin","sessionId":"login"}'))
    class Runtime:
        items = {}
        def list(self, plural, **kwargs): return self.items.get(plural, [])
    runtime = Runtime()
    monkeypatch.setattr(controller, 'kube', lambda: runtime)
    assert controller.organization_dependencies('personal-user', 'Bearer caller')['canArchive']
    assert not controller.organization_dependencies('admin', 'Bearer caller')['canArchive']
    for kind, item in (
        ('tenants', {'metadata': {'name': 'personal-user'}, 'spec': {'lifecycle': 'Deleted'}}),
        ('tenantnamespaces', {'spec': {'tenantRef': 'personal-user', 'operation': 'EnsureAbsent'}}),
        ('tenantidentitybindings', {'spec': {'tenantRef': 'personal-user'}}),
        ('tenantserviceinstances', {'spec': {'tenantRef': 'personal-user'}, 'status': {'phase': 'Deleted'}}),
        ('namespaces', {'metadata': {'name': 'custom-ns', 'labels': {'tenancy.re8ch.com/tenant': 'personal-user'}}}),
        ('persistentvolumes', {'metadata': {'labels': {'tenant': 'personal-user'}}, 'status': {'phase': 'Released'}}),
    ):
        runtime.items = {kind: [item]}
        result = controller.organization_dependencies('personal-user', 'Bearer caller')
        assert result['dependencies'] == {kind: 1}
        assert not result['canArchive']
        assert controller.organization_dependencies('different-user', 'Bearer caller')['canArchive']
    def unavailable(*args, **kwargs): raise RuntimeError('cluster unavailable')
    monkeypatch.setattr(runtime, 'list', unavailable)
    with pytest.raises(RuntimeError): controller.organization_dependencies('personal-user', 'Bearer caller')


def test_admitted_exposure_parent_survives_reconciliation_without_policy_churn(monkeypatch):
    namespace = "re8ch-demo"
    route = {"metadata": {"name": "web", "namespace": namespace, "labels": {
        "tenancy.re8ch.com/tenant": "re8ch", "tenancy.re8ch.com/managed-by": "tenant-exposure-controller"}},
        "spec": {"parentRefs": [{"group": "gateway.networking.k8s.io", "kind": "Gateway",
                                 "name": "re8ch-gateway-canary", "namespace": "kube-system", "sectionName": "apps-wildcard-https"}],
                 "hostnames": ["re8ch-web.apps.re8ch.com"], "rules": [{"backendRefs": [{"group": "", "kind": "Service", "name": "web", "port": 80, "weight": 1}]}]}}

    class ExposureKube:
        def __init__(self): self.policies, self.deleted, self.applied = {}, [], []
        def list(self, plural, *_args):
            if plural == "httproutes": return [route]
            assert plural == "ciliumnetworkpolicies"
            return list(self.policies.values())
        def get(self, plural, name, *_args):
            if plural == "services":
                return {"spec": {"selector": {"app": "web"}, "ports": [{"port": 80, "targetPort": "http"}]}}
            if name not in self.policies:
                raise urllib.error.HTTPError("https://kube.invalid", 404, "missing", {}, None)
            return self.policies[name]
        def apply(self, value):
            self.applied.append(value)
            self.policies[value["metadata"]["name"]] = value
        def delete(self, plural, name, *_args):
            self.deleted.append(name)
            del self.policies[name]

    fake = ExposureKube()
    monkeypatch.setattr(controller, "KUBE", fake)
    for _ in range(2):
        controller.reconcile_exposure_policies("re8ch", namespace, granted=True)
        assert set(fake.policies) == {"tenant-exposure-web"}
        assert fake.deleted == []
    policy = fake.policies["tenant-exposure-web"]
    assert policy["spec"] == {"endpointSelector": {"matchLabels": {"app": "web"}},
                              "ingress": [{"fromEntities": ["ingress"], "toPorts": [{"ports": [{"port": "http", "protocol": "TCP"}]}]}]}
    # Existing rejection semantics remain: an invalidated route cannot retain
    # its old managed allow policy, nor produce a replacement allow policy.
    route["spec"]["parentRefs"][0]["kind"] = "Service"
    controller.reconcile_exposure_policies("re8ch", namespace, granted=True)
    assert len(fake.applied) == 2 and fake.policies == {}
    assert fake.deleted == ["tenant-exposure-web"]


@pytest.mark.parametrize("desired", ["Active", "Released"])
def test_reconcile_persisted_volume_without_user_storage_class(monkeypatch, desired):
    from unittest.mock import Mock

    request = {"metadata": {"name": "disk"}, "spec": {
        "tenantRef": "acme", "idempotencyKey": "disk-4281", "ttlSeconds": 3600,
        "capability": "storage.volume.v1", "parameters": {"plan": "rbd", "sizeGiB": 1},
    }}
    claim = controller.plan(request, authenticated_tenant="acme")["normalizedClaim"]
    claim["metadata"].update(namespace="acme", generation=1, creationTimestamp=controller.iso(controller.utcnow()))
    claim["spec"]["desiredState"] = desired
    fake = Mock()
    fake.get.return_value = {"status": {"phase": "Pending"}}
    monkeypatch.setattr(controller, "KUBE", fake)
    monkeypatch.setattr(controller, "harbor_project", lambda tenant: tenant)
    monkeypatch.setattr(controller, "enforce_quota", lambda *args: None)
    controller.reconcile_claim(claim)
    status = fake.patch_status.call_args.args[2]
    if desired == "Active":
        assert status["phase"] == "Provisioning"
        assert fake.apply.call_args.args[0]["spec"]["storageClassName"] == "rbd-r640"
    else:
        assert status["phase"] == "Released"
        fake.apply.assert_not_called()
        fake.delete.assert_not_called()


@pytest.mark.parametrize("invalid", [None, "tenant", "namespace", "claim-uid", "released", "expired",
                                     "stale", "reference", "deleting", "missing", "bound", "failed"])
def test_wait_for_first_consumer_requires_observed_managed_pvc(monkeypatch, invalid):
    volume = controller.plan({"metadata": {"name": "data"}, "spec": {
        "tenantRef": "acme", "capability": "storage.volume.v1", "idempotencyKey": "volume-123",
        "ttlSeconds": 3600, "parameters": {"sizeGiB": 1}}}, authenticated_tenant="acme")["normalizedClaim"]
    volume["metadata"].update(uid="uid", namespace="ns", generation=1)
    status = volume["status"] = {
        **controller.binding_status(volume, "ns"), "phase": "Provisioning",
        "runtimeNamespaceRef": "ns", "volumeAllocation": {"state": "Pending"},
        "expiresAt": controller.iso(controller.utcnow() + timedelta(hours=1)), "observedGeneration": 1,
    }
    pvc = controller.render_resources(volume, "ns")[0]
    pvc["status"] = {"phase": "Pending"}
    if invalid == "tenant":
        volume["spec"]["tenantRef"] = "other"
    elif invalid == "namespace":
        pvc["metadata"]["namespace"] = "other"
    elif invalid == "claim-uid":
        pvc["metadata"]["labels"]["tenancy.re8ch.com/claim-uid"] = "stale"
    elif invalid == "released":
        volume["spec"]["desiredState"] = "Released"
    elif invalid == "expired":
        status["expiresAt"] = "2000-01-01T00:00:00Z"
    elif invalid == "stale":
        status["observedGeneration"] = 0
    elif invalid == "reference":
        status["volumeRef"]["name"] = "other"
    elif invalid == "deleting":
        pvc["metadata"]["deletionTimestamp"] = "now"
    elif invalid == "bound":
        pvc["status"]["phase"] = "Bound"
    elif invalid == "failed":
        status["phase"] = "Failed"

    class Fake:
        def get(self, kind, name, namespace, api=None):
            assert namespace == "ns"
            if kind == "tenantresourceclaims":
                return volume
            assert (kind, name) == ("persistentvolumeclaims", "trc-data")
            if invalid == "missing":
                raise urllib.error.HTTPError("", 404, "missing", {}, None)
            return pvc

    monkeypatch.setattr(controller, "KUBE", Fake())
    workload = {"spec": {"tenantRef": "acme", "capability": "compute.workload.v1",
                         "parameters": {"volumeMounts": [{"claimName": "data", "mountPath": "/data"}]}}}
    if invalid:
        with pytest.raises(PermissionError):
            controller.validate_volume_mounts(workload, "ns")
    else:
        controller.validate_volume_mounts(workload, "ns")
        assert status["phase"] == "Provisioning"


def test_harbor_claim_verification(monkeypatch):
    image = "registry.example/acme/probe@sha256:" + "a" * 64
    monkeypatch.setattr(controller, "IMAGE_POLICY_URL", "https://worker.example")
    monkeypatch.setattr(controller, "IMAGE_POLICY_TOKEN", "test-token")
    reference = "credential://harbor/acme/" + "c" * 32
    item = {
        "metadata": {"generation": 2},
        "spec": {"tenantRef": "acme", "serviceClass": "registry.harbor.v1", "lifecycle": "Requested"},
        "status": {"phase": "Ready", "observedGeneration": 2, "access": {
            "credentialVerified": True, "project": "acme", "robotCredentialRef": reference}},
    }
    instances = [item]

    def list_instances(plural, namespace):
        assert (plural, namespace) == ("tenantserviceinstances", "ns")
        return instances

    monkeypatch.setattr(controller, "KUBE", SimpleNamespace(list=list_instances))
    assert controller.registry_verification_ref("acme", "ns") == reference
    for instances in ([], [item, item], [{**item, "metadata": {"generation": 3}}],
                      [{**item, "spec": {**item["spec"], "tenantRef": "other"}}],
                      [{**item, "spec": {**item["spec"], "lifecycle": "Suspended"}}]):
        with pytest.raises(PermissionError):
            controller.registry_verification_ref("acme", "ns")
    instances = [item]
    checks = dict(signatureVerified=True, scanPassed=True, sbomPresent=True, provenancePresent=True)
    reply = {"verifiedImageDigest": image, **checks}

    def verify(request, timeout):
        assert request.full_url == "https://worker.example/v1/images/verify"
        assert request.get_method() == "POST"
        assert request.get_header("Authorization") == "Bearer test-token"
        assert json.loads(request.data) == {"tenant": "acme", "imageDigest": image, "credentialRef": reference}
        if reply is None:
            raise urllib.error.HTTPError(request.full_url, 422, "rejected", {}, None)
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(controller.urllib.request, "urlopen", verify)
    assert controller.verify_image_policy("acme", image, "ns") == {**reply, "digestVerified": True}
    for key in checks:
        for value in (False, "false", None):
            reply = {"verifiedImageDigest": image, **checks, key: value}
            with pytest.raises(PermissionError):
                controller.verify_image_policy("acme", image, "ns")
    for reply in (checks, {**checks, "verifiedImageDigest": image + "0"}, [], None):
        with pytest.raises(PermissionError):
            controller.verify_image_policy("acme", image, "ns")


def test_catalog_namespace_delegations(monkeypatch):
    value = tenant("re8ch")
    value["metadata"]["uid"] = "uid"
    monkeypatch.setattr(controller, "KUBE", FakeKube([], [value]))
    docs = controller.tenant_namespace_resources(value, "re8ch-test")
    indexed = {(d["kind"], d["metadata"]["name"]): d for d in docs}
    for role, account in (("catalog-workload-executor", "workload-executor"),
                          ("catalog-registry-pull", "tenant-provider-reconciler")):
        binding = indexed["RoleBinding", role]
        assert binding["metadata"]["namespace"] == "re8ch-test"
        assert binding["roleRef"]["name"] == role
        assert binding["subjects"] == [{"kind": "ServiceAccount", "name": account, "namespace": "tenant-infrastructure"}]
        assert binding["roleRef"]["kind"] == "ClusterRole"
        assert ("Role", role) not in indexed

def test_shared_postgresql_access_matches_published_catalog():
    catalog = json.loads((ROOT / "platform/apps/tenant-mcp/service_catalog.json").read_text())
    shared = next(item for item in catalog if item["serviceClass"] == "database.postgresql.shared.v1")
    for tenant, name in (("re8ch", "orders"), ("personal", "pg-billing"), ("admin", "pg-re8ch")):
        assert controller.postgresql_access(tenant, name) == (shared["adapter"], shared["accessUnit"])


@pytest.mark.parametrize("path, expected", [
    ("/openid/v1/jwks", "application/jwk-set+json"),
    ("/openid/v1/jwks/other", "application/json"),
    ("/api/v1/namespaces", "application/json"),
])
def test_kubernetes_request_negotiates_jwks_only(monkeypatch, path, expected):
    kube = controller.Kubernetes.__new__(controller.Kubernetes)
    kube.base, kube.token, kube.ssl = "https://kubernetes.test", "test", None

    def respond(request, **kwargs):
        assert request.get_header("Accept") == expected
        assert request.get_header("Authorization") == "Bearer test"
        assert request.get_header("Content-type") == "application/json"
        return io.BytesIO(b'{"keys":[]}')

    monkeypatch.setattr(controller.urllib.request, "urlopen", respond)
    assert kube.request("GET", path) == {"keys": []}


def _tenant_with_exposure_policy(monkeypatch, name, policy, claims=()):
    class PolicyKube:
        def list(self, plural, *_):
            if plural == "tenantresourceclaims":
                return list(claims)
            spec = {"lifecycle": "Active", "namespacePolicy": {}}
            if policy is not None:
                spec["exposurePolicy"] = policy
            return [{"metadata": {"name": name}, "spec": spec}]
    monkeypatch.setattr(controller, "KUBE", PolicyKube())


@pytest.mark.parametrize("policy,expected", [(None, 5), ({}, 5), ({"maxPublicEndpoints": 1}, 1), ({"maxPublicEndpoints": 50}, 50)])
def test_public_endpoint_limit_is_per_tenant_with_a_default(monkeypatch, policy, expected):
    _tenant_with_exposure_policy(monkeypatch, "re8ch", policy)
    assert controller.tenant_public_endpoint_limit("re8ch") == expected


@pytest.mark.parametrize("value", [0, 51, True, "12", None])
def test_invalid_public_endpoint_limit_fails_closed(monkeypatch, value):
    _tenant_with_exposure_policy(monkeypatch, "re8ch", {"maxPublicEndpoints": value})
    with pytest.raises(PermissionError, match="maxPublicEndpoints is invalid"):
        controller.tenant_public_endpoint_limit("re8ch")


def test_personal_organization_uses_its_class_public_endpoint_limit(monkeypatch):
    _tenant_with_exposure_policy(monkeypatch, "personal-standard", {"maxPublicEndpoints": 2})
    assert controller.tenant_public_endpoint_limit("personal-789281c2-4061-4e77-b9fd-39d7cec19a86") == 2


def test_claim_quota_uses_the_tenant_public_endpoint_limit(monkeypatch):
    parameters = {"replicas": 1, "exposure": {"enabled": True, "port": 8080},
                  "resources": {"cpu": "100m", "memory": "128Mi", "ephemeralStorage": "1Gi"}}
    claim = {"metadata": {"name": "one"}, "spec": {"tenantRef": "re8ch", "capability": "compute.workload.v1", "parameters": parameters}}
    monkeypatch.setattr(controller, "runtime_namespace", lambda tenant: "re8ch-default")
    _tenant_with_exposure_policy(monkeypatch, "re8ch", {"maxPublicEndpoints": 1}, [claim])
    with pytest.raises(PermissionError, match="maxPublicEndpoints quota exceeded"):
        controller.enforce_quota("re8ch", claim, "two")
    _tenant_with_exposure_policy(monkeypatch, "re8ch", {"maxPublicEndpoints": 2}, [claim])
    controller.enforce_quota("re8ch", claim, "two")


@pytest.mark.parametrize("role", [None, "viewer", "operator", "admin"])
@pytest.mark.parametrize("action", ["plan", "create", "Ready", "Suspended", "Deleted"])
def test_ledger_mutations_require_authenticated_admin(monkeypatch, role, action):
    service = "application.ledger.v1"
    grant = {"consumableRef": service, "lifecycle": "Active", "roleRef": "admin"}
    current = {"spec": {"tenantRef": "re8ch", "serviceClass": service, "plan": "managed-access"}}
    writes = []
    cluster = SimpleNamespace(get=lambda *_: current, list=lambda *_: [],
                              create=lambda *args: writes.append(args) or current,
                              patch=lambda *args: writes.append(args) or current,
                              patch_status=lambda *_: None)
    monkeypatch.setattr(controller, "kube", lambda: cluster)
    monkeypatch.setattr(controller, "tenant_grant_projection", lambda _: [grant])
    monkeypatch.setattr(controller, "CLAIM_SERVICE_TOKEN", "test-token")
    monkeypatch.setattr(controller, "runtime_namespace", lambda _: "re8ch-default")
    headers = {"X-Tenant-Caller": "tenant", "X-Tenant-Ref": "re8ch", "X-Tenant-Service-Token": "test-token"}
    if role:
        headers["X-Tenant-Resolved-Role"] = role
    raw = json.dumps({"name": "ledger", "idempotencyKey": "test-12345", "role": "admin",
                      "desiredState": action, "spec": {"serviceClass": service, "planRef": "managed-access"}}).encode()
    headers["Content-Length"] = str(len(raw))
    path = {"plan": "/v1/services/plan", "create": "/v1/services"}.get(action, "/v1/services/ledger/lifecycle")
    result = []
    controller.Handler.do_POST(SimpleNamespace(path=path, headers=headers, rfile=io.BytesIO(raw),
                                                send_json=lambda status, value: result.append((status, value))))
    if role == "admin":
        assert result[0][0] in (200, 202), result
        assert bool(writes) == (action != "plan")
    else:
        assert result[0][0] == 403
        assert not writes


def test_ledger_admin_grant_fails_closed_on_drift(monkeypatch):
    service = "application.ledger.v1"
    grant = {"consumableRef": service, "lifecycle": "Active", "roleRef": "admin"}
    for grants in ([], [grant, grant], [dict(grant, lifecycle="Suspended")], [dict(grant, roleRef="operator")]):
        monkeypatch.setattr(controller, "tenant_grant_projection", lambda _: grants)
        with pytest.raises(PermissionError):
            controller.require_ledger_request_role({"X-Tenant-Resolved-Role": "admin"}, "re8ch", service)
    controller.require_ledger_request_role({}, "admin", service)
    controller.require_ledger_request_role({}, "re8ch", "registry.harbor.v1")
