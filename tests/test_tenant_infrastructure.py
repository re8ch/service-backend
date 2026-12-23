import json
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
MODULE = ROOT / "clusters/re8ch/components/ai-operations/tenant_infrastructure.py"
spec = importlib.util.spec_from_file_location("tenant_infrastructure", MODULE)
tenant_infrastructure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tenant_infrastructure)


def database_spec(**parameters):
    return {"serviceClass": "database.postgresql.shared.v1", "planRef": "standard", "regionRef": "loudi", "desiredState": "Ready", "parameters": {"storageGiB": 20, **parameters}}


def volume_spec(size=10):
    return {"serviceClass": "storage.volume.v1", "planRef": "rbd", "regionRef": "loudi", "desiredState": "Ready", "parameters": {"sizeGiB": size, "accessMode": "ReadWriteOnce"}}


def test_catalog_has_service_specific_consumables():
    names = {item["serviceClass"] for item in tenant_infrastructure.catalog()}
    assert {"compute.cloud-functions.v1", "database.postgresql.shared.v1", "storage.volume.v1", "storage.bucket.v1", "network.tenant.v1", "network.among-clusters.v1", "registry.harbor.v1", "observability.grafana.v1", "ai.model-gateway.v1", "sandbox.runtime.v1", "application.ledger.v1", "application.agent-rendering.v1", "collaboration.stalwart.v1", "infrastructure.ssh-broker.v1", "integration.oauth.application.v1", "integration.mcp.managed.v1"} == names
    network = next(item for item in tenant_infrastructure.catalog() if item["serviceClass"] == "network.tenant.v1")
    assert {"public", "full"} <= set(network["plans"])
    grafana = next(item for item in tenant_infrastructure.catalog() if item["serviceClass"] == "observability.grafana.v1")
    assert grafana["accessUnit"] == "OrganizationFolderDatasourceGrant"
    assert "identity:oauth-web" in grafana["bindings"]
    harbor = next(item for item in tenant_infrastructure.catalog() if item["serviceClass"] == "registry.harbor.v1")
    assert "identity:oauth-web" in harbor["bindings"]
    assert "kubernetes:image-pull-secret" in harbor["bindings"]


def test_create_is_tenant_scoped_idempotent_and_secret_free(tmp_path):
    store = tenant_infrastructure.ServiceStore(tmp_path / "services.db")
    first = store.mutate("qwen", "primary", database_spec(), "create-0001")
    replay = store.mutate("qwen", "primary", database_spec(), "create-0001")
    assert replay["operationId"] == first["operationId"]
    assert replay["idempotentReplay"] is True
    assert first["credentialMaterialReturned"] is False
    with pytest.raises(tenant_infrastructure.ServiceError, match="not found"):
        store.get("ledger", first["resourceRef"])


def test_idempotency_key_cannot_be_reused_for_different_request(tmp_path):
    store = tenant_infrastructure.ServiceStore(tmp_path / "services.db")
    store.mutate("qwen", "primary", database_spec(), "create-0001")
    with pytest.raises(tenant_infrastructure.ServiceError, match="different request"):
        store.mutate("qwen", "primary", database_spec(storageGiB=40), "create-0001")


def test_volume_can_expand_but_not_shrink(tmp_path):
    store = tenant_infrastructure.ServiceStore(tmp_path / "services.db")
    store.mutate("qwen", "data", volume_spec(10), "volume-001")
    store.mutate("qwen", "data", volume_spec(20), "volume-002", "update")
    with pytest.raises(tenant_infrastructure.ServiceError, match="shrink"):
        store.mutate("qwen", "data", volume_spec(5), "volume-003", "update")


def test_soft_delete_and_binding_revocation(tmp_path):
    store = tenant_infrastructure.ServiceStore(tmp_path / "services.db")
    created = store.mutate("qwen", "primary", database_spec(), "create-0001")
    binding = store.create_binding("qwen", created["resourceRef"], "runtime", {})
    assert binding["accessRef"].startswith("access://tenant/qwen/")
    revoked = store.revoke_binding("qwen", binding["bindingRef"])
    assert revoked["credentialRevoked"] is True
    deleted = database_spec(); deleted["desiredState"] = "Deleted"
    result = store.mutate("qwen", "primary", deleted, "delete-0001", "delete")
    assert result["state"] == "Deleting"
    assert store.get("qwen", created["resourceRef"])["deleted_at"]


def test_admin_manages_generic_tenants_visibility_and_deletion(tmp_path):
    store = tenant_infrastructure.ServiceStore(tmp_path / "services.db")
    tenant = store.create_tenant("research-a", "Research A", "oidc-group:research-a")
    assert tenant["tenantRef"] == "research-a"
    assert store.set_visibility("research-a", "Shared")["visibility"] == "Shared"
    assert store.delete_tenant("research-a")["state"] == "Deleting"
    with pytest.raises(tenant_infrastructure.ServiceError, match="admin"):
        store.create_tenant("admin", "Admin", "oidc:admin")


def test_usage_outbox_is_deduplicated_and_unpriced(tmp_path):
    store = tenant_infrastructure.ServiceStore(tmp_path / "services.db")
    created = store.mutate("qwen", "primary", database_spec(), "create-0001")
    args = ("qwen", created["resourceRef"], "instance_hours", 1.0, "hour", "2026-09-01T00:00:00Z", "2026-09-01T01:00:00Z", created["operationId"])
    first = store.record_usage(*args)
    second = store.record_usage(*args)
    assert first["eventId"] == second["eventId"]
    summary = store.usage_summary("qwen")
    assert summary["eventCount"] == 1
    assert summary["totals"]["instance_hours:hour"] == 1
    assert summary["pricingApplied"] is False


def test_received_usage_is_durable_idempotent_and_tenant_scoped(tmp_path):
    db = tmp_path / "services.db"
    store = tenant_infrastructure.ServiceStore(db)
    event = {
        "eventId": "ue_" + "a" * 32, "tenantRef": "re8ch", "resourceRef": "claim://re8ch/volume-1",
        "serviceClass": "storage.volume.v1", "meter": "occupancy.ceph-volume-capacity",
        "quantity": 600, "unit": "GiB-second", "periodStart": "2026-09-01T00:00:00Z",
        "periodEnd": "2026-09-01T00:01:00Z", "regionRef": "loudi",
        "sourceOperationId": "birfucate:test", "observedAt": "2026-09-01T00:01:00Z",
        "schemaVersion": "usage.re8ch.com/v1", "pricingApplied": False, "accountingPosted": False,
    }
    assert store.receive_usage(event)["idempotentReplay"] is False
    assert store.receive_usage(event)["idempotentReplay"] is True
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(result["idempotentReplay"] for result in pool.map(store.receive_usage, [event] * 16))
    reopened = tenant_infrastructure.ServiceStore(db)
    assert reopened.usage_summary("re8ch")["totals"]["occupancy.ceph-volume-capacity:GiB-second"] == 600
    assert reopened.usage_summary("artchais")["eventCount"] == 0
    assert reopened.usage_events("re8ch")["events"] == [event]
    assert reopened.usage_events("artchais")["events"] == []
    now = datetime.now(timezone.utc)
    billing = reopened.billing_usage("re8ch", now - timedelta(minutes=1), now + timedelta(minutes=1))
    assert billing["pricingApplied"] is False and billing["accountingPosted"] is False
    assert billing["items"] == [{"serviceClass": "storage.volume.v1", "resourceRef": "claim://re8ch/volume-1",
                                 "meter": "occupancy.ceph-volume-capacity", "unit": "GiB-second",
                                 "quantity": 600.0, "periodStart": "2026-09-01T00:00:00Z",
                                 "periodEnd": "2026-09-01T00:01:00Z", "eventCount": 1}]
    assert reopened.billing_usage("artchais", now - timedelta(minutes=1), now + timedelta(minutes=1))["items"] == []
    with pytest.raises(tenant_infrastructure.ServiceError, match="31 days"):
        reopened.billing_usage("re8ch", now - timedelta(days=32), now)
    with pytest.raises(tenant_infrastructure.ServiceError, match="different content"):
        reopened.receive_usage({**event, "quantity": 601})
    with pytest.raises(tenant_infrastructure.ServiceError, match="priced or posted"):
        reopened.receive_usage({**event, "eventId": "ue_" + "b" * 32, "pricingApplied": True})


def test_credentials_and_public_bucket_are_rejected():
    value = database_spec(apiToken="bad")
    with pytest.raises(tenant_infrastructure.ServiceError, match="credential material"):
        tenant_infrastructure.validate_spec(value)
    bucket = {"serviceClass": "storage.bucket.v1", "planRef": "dedicated", "regionRef": "guangzhou", "desiredState": "Ready", "parameters": {"quotaGiB": 10, "visibility": "public"}}
    with pytest.raises(tenant_infrastructure.ServiceError, match="publication binding"):
        tenant_infrastructure.validate_spec(bucket)


def test_ai_gateway_token_budget_is_control_data_not_a_credential():
    spec = {
        "serviceClass": "ai.model-gateway.v1",
        "planRef": "budgeted",
        "regionRef": "global",
        "parameters": {"models": ["gpt-5"], "tokenBudget": 100000, "concurrency": 2},
    }
    assert tenant_infrastructure.validate_spec(spec)["parameters"]["tokenBudget"] == 100000


def test_grafana_request_derives_organization_from_tenant():
    value = {
        "serviceClass": "observability.grafana.v1", "planRef": "viewer", "regionRef": "loudi",
        "parameters": {"datasourceRefs": ["tenant-metrics"], "folderRefs": [],
                       "humanLogin": "acme-admin", "identityUserRef": "11111111-1111-4111-8111-111111111111"},
    }
    assert tenant_infrastructure.validate_spec(value)["parameters"] == value["parameters"]
    value["parameters"]["organizationRef"] = "platform"
    with pytest.raises(tenant_infrastructure.ServiceError, match="unknown parameters"):
        tenant_infrastructure.validate_spec(value)


def test_dynamic_oauth_and_managed_mcp_contracts_are_org_scoped():
    oauth = {"serviceClass": "integration.oauth.application.v1", "planRef": "public-pkce", "regionRef": "global",
             "parameters": {"clientName": "Acme Tools", "redirectUris": ["https://acme.example/callback"],
                            "scopes": ["openid"], "audienceOrgRefs": ["acme"]}}
    assert tenant_infrastructure.validate_spec(oauth)["parameters"]["audienceOrgRefs"] == ["acme"]
    managed = {"serviceClass": "integration.mcp.managed.v1", "planRef": "signed-image", "regionRef": "global",
               "parameters": {"serviceName": "acme-tools", "audienceOrgRefs": ["acme", "personal-harry"],
                              "tools": [{"name": "acme_tools_query", "inputSchema": {"type": "object"}}],
                              "meters": {"requests": "request"}}}
    assert tenant_infrastructure.validate_spec(managed)["parameters"]["meters"] == {"requests": "request"}
    managed["parameters"]["audienceOrgRefs"] = ["admin"]
    with pytest.raises(tenant_infrastructure.ServiceError, match="non-admin"):
        tenant_infrastructure.validate_spec(managed)


def test_cloud_functions_catalog_preview(tmp_path):
    cls = "compute.cloud-functions.v1"
    catalog = json.loads((ROOT / "platform/apps/tenant-mcp/service_catalog.json").read_text())
    entries = [entry for entry in catalog if entry["serviceClass"] == cls]
    assert len(entries) == 1
    assert entries == [entry for entry in tenant_infrastructure.catalog() if entry["serviceClass"] == cls]
    store = tenant_infrastructure.ServiceStore(tmp_path / "services.db")
    params = dict(imageRepository="payment-registry-api", registryInstance="functions",
                  imageDigest="sha256:" + "a" * 64, sourceRevision="b" * 40)
    item = dict(serviceClass=cls, planRef="standalone-http", regionRef="global", parameters=params)
    preview = store.plan("re8ch", "payments", item)
    assert preview["intent"]["registryRef"] == "service://re8ch/functions"
    assert preview["intent"]["artifact"] == "payment-registry-api@" + params["imageDigest"]
    assert preview["intent"]["provisioning"] == "preview-only"
    assert not preview["credentialMaterialReturned"]
    params.update(databaseInstance="pg-billing", runtimeBindingID="c" * 32)
    intent = store.plan("re8ch", "payments", item)["intent"]
    assert intent["databaseRef"] == "service://re8ch/pg-billing"
    assert intent["secretBindingRef"] == "binding://re8ch/provider/" + "c" * 32
    for field, value in [("databaseInstance", "admin/billing"), ("runtimeBindingID", "binding://admin/provider/key"),
                         ("runtimeBindingID", None), ("imageRepository", "other/project"), ("registryInstance", "service://admin/repo"),
                         ("imageDigest", "latest"), ("sourceRevision", "master"), ("token", "invalid")]:
        with pytest.raises(tenant_infrastructure.ServiceError):
            store.plan("re8ch", "payments", {**item, "parameters": {**params, field: value}})
    with pytest.raises(tenant_infrastructure.ServiceError, match="preview-only"):
        store.mutate("re8ch", "payments", item, "preview-01")
    assert not store.list("re8ch")
