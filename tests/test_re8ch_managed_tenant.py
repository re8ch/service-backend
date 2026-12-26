from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_re8ch_is_platform_managed_without_byoc():
    portfolio = yaml.safe_load(
        (ROOT / "inventory/platform/consumability/re8ch-tenant.yaml").read_text()
    )
    assert portfolio["spec"]["tenantRef"] == "re8ch"
    assert portfolio["spec"]["identityRef"] == "oidc-group:re8ch"
    assert portfolio["spec"]["hostingMode"] == "platform-managed"
    assert portfolio["spec"]["byocAllowed"] is False


def test_only_business_namespaces_are_attributed_to_re8ch():
    path = ROOT / "clusters/re8ch/components/tenancy/re8ch-managed-business-namespaces.yaml"
    objects = [item for item in yaml.safe_load_all(path.read_text()) if item]
    names = {item["metadata"]["name"] for item in objects}
    assert names == {"ledger", "neo4j", "anysite", "dataspace"}
    for item in objects:
        labels = item["metadata"]["labels"]
        assert labels["saas.re8ch.com/tenant"] == "re8ch"
        assert labels["saas.re8ch.com/layer"] == "prod"
        assert item["metadata"]["annotations"]["tenancy.re8ch.com/migration-target"] == f"re8ch-{item['metadata']['name']}"

    forbidden = {
        "among-clusters",
        "auth",
        "dex",
        "kube-system",
        "llm-gateway",
        "observability-ai",
        "qwen",
        "rook-ceph",
    }
    assert names.isdisjoint(forbidden)


def test_birfucate_publishes_re8ch_with_ai_sandbox_but_without_byoc_grants():
    objects = list(
        yaml.safe_load_all(
            (ROOT / "platform/birfucate-metering/release.yaml").read_text()
        )
    )
    release = next(item for item in objects if item and item.get("kind") == "HelmRelease")
    tenants = release["spec"]["values"]["tenantPlatform"]["tenants"]
    re8ch = next(item for item in tenants if item["name"] == "re8ch")
    assert re8ch["visibility"] == "Private"
    assert re8ch["hostingMode"] == "platform-managed"
    assert re8ch["byocAllowed"] is False
    assert re8ch["namespacePolicy"] == {
        "defaultNamespace": "re8ch-default",
        "allowedPrefixes": ["re8ch-"],
        "maxNamespaces": 20,
        "allowCreate": True,
        "allowDelete": True,
        "bootstrapNamespaces": [
            "re8ch-default", "re8ch-ledger", "re8ch-neo4j", "re8ch-anysite", "re8ch-dataspace",
            "re8ch-anycam", "re8ch-compocv", "re8ch-farseer", "re8ch-incidentrelay", "re8ch-payments",
                "re8ch-comfy-cloud",
        ],
    }
    assert "businessNamespaces" not in re8ch
    grants = {item["consumableRef"] for item in re8ch["grants"]}
    assert "network.among-clusters.v1" in grants
    assert "ai.model-gateway.v1" in grants
    assert "sandbox.runtime.v1" in grants
    assert not any("byoc" in value for value in grants)
    admin_audience_projection = next(
        item
        for item in re8ch["identityBindings"]
        if item["name"] == "re8ch-tenant-admins-as-operators-auth"
    )
    assert admin_audience_projection == {
        "name": "re8ch-tenant-admins-as-operators-auth",
        "issuer": "https://auth.re8ch.com",
        "group": "re8ch:tenant-admins",
        "role": "operator",
    }
    retired_projection = next(
        item for item in re8ch["identityBindings"]
        if item["name"] == "re8ch-tenant-admins-as-operators"
    )
    assert retired_projection["issuer"] == "https://dex.service.re8ch.com"
    assert retired_projection["revoked"] is True
    audience_binding = next(
        item
        for item in re8ch["identityBindings"]
        if item["name"] == "re8ch-github-k8s-admins-as-operators-auth"
    )
    assert audience_binding == {
        "name": "re8ch-github-k8s-admins-as-operators-auth",
        "issuer": "https://auth.re8ch.com",
        "group": "re8ch:k8s-admins",
        "role": "operator",
    }
    woomou = next(
        item
        for item in re8ch["identityBindings"]
        if item["name"] == "re8ch-dex-woomou-subject-operator"
    )
    assert woomou == {
        "name": "re8ch-dex-woomou-subject-operator",
        "issuer": "https://dex.service.re8ch.com",
        "subjectHash": "sha256:f14d4712ab05a8ce0c052e0390ccae30cf4f3768065de4cf292f4923b25456f6",
        "role": "operator",
        "revoked": True,
    }
    public_woomou = next(
        item
        for item in re8ch["identityBindings"]
        if item["name"] == "re8ch-auth-woomou-subject-operator"
    )
    assert public_woomou == {
        "name": "re8ch-auth-woomou-subject-operator",
        "issuer": "https://auth.re8ch.com",
        "subjectHash": "sha256:c1f31ccaf6518e235725fdb1e46a6a8b79721e055eaf0b6f1b5bd3549bae7e92",
        "role": "operator",
    }
    application_bindings = [
        item
        for item in re8ch["identityBindings"]
        if item not in (woomou, public_woomou, audience_binding, admin_audience_projection)
        and not item.get("revoked", False)
    ]
    assert all(
        item["issuer"] == "https://api.re8ch.com/auth"
        for item in application_bindings
    )


def test_ledger_grant_is_admin_only_and_matches_domain_render():
    expected = {"name": "re8ch-ledger", "consumableRef": "application.ledger.v1",
                "roleRef": "admin", "lifecycle": "Active"}
    for path in ("platform/birfucate-metering/release.yaml",
                 "clusters/re8ch/domains/observability-metering/resources.yaml"):
        docs = yaml.safe_load_all((ROOT / path).read_text())
        release = next(d for d in docs if d and d["kind"] == "HelmRelease"
                       and d["metadata"]["name"] == "birfucate-metering")
        tenants = release["spec"]["values"]["tenantPlatform"]["tenants"]
        assert [(t["name"], g) for t in tenants if t["name"] != "admin"
                for g in t.get("grants", []) if g["consumableRef"] == expected["consumableRef"]
                ] == [("re8ch", expected)]
