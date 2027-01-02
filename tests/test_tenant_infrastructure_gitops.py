import json
from pathlib import Path
import subprocess
import tempfile

import yaml

# LibYAML keeps SafeLoader constructors; pure Python remains a supported fallback.
YAML_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

ROOT = Path(__file__).parents[1]


def documents(path):
    return [item for item in yaml.load_all(path.read_text(), Loader=YAML_SAFE_LOADER) if item]


def test_stalwart_provider_can_read_only_the_existing_recovery_credential():
    docs = documents(ROOT / "platform/stalwart/mailbox-provisioner.yaml")
    binding = next(
        item for item in docs
        if item["kind"] == "RoleBinding"
        and item["metadata"]["name"] == "tenant-provider-stalwart-recovery-read"
    )
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "Role",
        "name": "tenant-provider-stalwart-recovery-read",
    }
    assert binding["subjects"] == [{
        "kind": "ServiceAccount",
        "name": "tenant-provider-reconciler",
        "namespace": "tenant-infrastructure",
    }]
    role = next(
        item for item in docs
        if item["kind"] == "Role"
        and item["metadata"]["name"] == "tenant-provider-stalwart-recovery-read"
    )
    assert role["rules"] == [{
        "apiGroups": [""],
        "resources": ["secrets"],
        "resourceNames": ["stalwart-recovery-admin"],
        "verbs": ["get"],
    }]


def tenant_chart_documents(provider_enabled=False, tenant_go_enabled=False, postgresql_provider_enabled=False, extra_values=None):
    chart = ROOT / "clusters/re8ch/charts/birfucate-metering"
    image = "registry.re8ch.com/image/re8ch-ai-operations@sha256:2bc3b066876bc6f866b616f713d3413d8207161459749a9fde6d0787978de0a6"
    command = ["helm", "template", "--kube-version", "1.35.0", "birfucate", str(chart), "--namespace", "observability-ai", "--kube-version", "1.35.0", "--include-crds", "--set", "tenantPlatform.enabled=true", "--set-string", f"tenantPlatform.image={image}"]
    if provider_enabled:
        command.extend(["--set", "tenantPlatform.provider.enabled=true", "--set-string", "tenantPlatform.provider.image=registry.re8ch.com/image/re8ch-ai-operations@sha256:" + "3" * 64])
    if tenant_go_enabled:
        command.extend(["--set", "tenantPlatform.tenantAPI.enabled=true", "--set-string", "tenantPlatform.tenantAPI.image=registry.re8ch.com/image/re8ch-tenant-mcp@sha256:" + "4" * 64])
    if postgresql_provider_enabled:
        command.extend(["--set", "tenantPlatform.postgresqlProvider.enabled=true", "--set-string", "tenantPlatform.postgresqlProvider.image=registry.re8ch.com/image/re8ch-postgresql-provider@sha256:" + "5" * 64])
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as values:
        if extra_values is not None:
            yaml.safe_dump(extra_values, values)
            values.flush()
            command.extend(["--values", values.name])
        rendered = subprocess.run(
            command, check=True, capture_output=True, text=True,
        ).stdout
    return [item for item in yaml.load_all(rendered, Loader=YAML_SAFE_LOADER) if item]


def test_go_tenant_api_requires_verified_image_and_isolates_admin_port():
    docs = tenant_chart_documents(tenant_go_enabled=True)
    deployments = {item["metadata"]["name"]: item for item in docs if item["kind"] == "Deployment" and item["metadata"]["name"] in {"admin-api", "tenant-api"}}
    tenant = deployments["tenant-api"]["spec"]["template"]["spec"]["containers"][0]
    admin = deployments["admin-api"]["spec"]["template"]["spec"]["containers"][0]
    assert tenant["image"] == "registry.re8ch.com/image/re8ch-tenant-mcp@sha256:" + "4" * 64
    tenant_env = {v["name"]: v.get("value") for v in tenant["env"]}
    admin_env = {v["name"]: v.get("value") for v in admin["env"]}
    assert tenant_env["AUTH_DISCOVERY_URL"] == "http://supabase-identity-auth.supabase-identity.svc:9999/.well-known/oauth-authorization-server"
    assert tenant_env["SUPABASE_USER_URL"] == "http://supabase-identity-auth.supabase-identity.svc:9999/user"
    assert tenant_env["INVOCATION_TOKEN_ISSUER_URL"] == "http://tenant-control-controller.tenant-infrastructure.svc/v1/invocation-tokens"
    assert tenant_env["INVOCATION_TOKEN_JWKS_URL"] == "http://tenant-control-controller.tenant-infrastructure.svc/.well-known/invocation-jwks.json"
    assert tenant_env["INVOCATION_TOKEN_ISSUER"] == "https://tools.service.re8ch.com/invocation"
    assert tenant_env["STALWART_CLIENT_ID"] == "705c1168-43d8-4ec3-980a-0327a59c7fc6"
    assert tenant_env["STALWART_AUTHORIZATION_URL"] == "https://db-rw.re8ch.com/auth/v1/oauth/authorize"
    assert tenant_env["STALWART_TOKEN_URL"] == "https://db-rw.re8ch.com/auth/v1/oauth/token"
    assert "STALWART_CONNECT_URL" not in tenant_env
    invocation_credential = next(item for item in tenant["env"] if item["name"] == "TENANT_CLAIM_SERVICE_TOKEN")
    assert invocation_credential["valueFrom"]["secretKeyRef"] == {
        "name": "tenant-claim-internal-auth", "key": "TENANT_CLAIM_SERVICE_TOKEN", "optional": False,
    }
    assert admin_env["AUTH_DISCOVERY_URL"] == "https://api.re8ch.com/auth/.well-known/openid-configuration"
    for env in (tenant_env, admin_env):
        assert env["DEX_USERINFO_URL"] == "https://api.re8ch.com/auth/userinfo"

    assert admin["image"].endswith("sha256:2bc3b066876bc6f866b616f713d3413d8207161459749a9fde6d0787978de0a6")
    assert {port["name"] for port in tenant["ports"]} == {"http", "skill-admin"}
    assert next(env["value"] for env in admin["env"] if env["name"] == "DYNAMIC_SKILL_ADMIN_URL") == "http://tenant-api.tenant-infrastructure.svc:19450/internal/dynamic-skills"
    policy = next(item for item in docs if item["kind"] == "NetworkPolicy" and item["metadata"]["name"] == "tenant-api")
    assert any(rule.get("ports") == [{"protocol": "TCP", "port": 19450}] and rule["from"][0]["podSelector"]["matchLabels"] == {"app": "admin-api"} for rule in policy["spec"]["ingress"])
    chart = ROOT / "clusters/re8ch/charts/birfucate-metering"
    invalid = subprocess.run(["helm", "template", "--kube-version", "1.35.0", "birfucate", str(chart), "--set", "tenantPlatform.enabled=true", "--set", "tenantPlatform.tenantAPI.enabled=true"], capture_output=True, text=True)
    assert invalid.returncode != 0 and "must be pinned" in invalid.stderr


def test_release_wires_fail_closed_invocation_authority_without_secret_values():
    release = documents(ROOT / "platform/birfucate-metering/release.yaml")[0]
    config = release["spec"]["values"]["tenantPlatform"]["tenantAPI"]["invocationTokens"]
    assert config == {
        "issuerURL": "http://tenant-control-controller.tenant-infrastructure.svc/v1/invocation-tokens",
        "jwksURL": "http://tenant-control-controller.tenant-infrastructure.svc/.well-known/invocation-jwks.json",
        "expectedIssuer": "https://tools.service.re8ch.com/invocation",
        "credentialSecret": "tenant-claim-internal-auth",
        "credentialKey": "TENANT_CLAIM_SERVICE_TOKEN",
    }
    assert not any(key.lower().endswith(("token", "password", "privatekey")) for key in config)


def test_doubao_public_route_and_credentials_are_bounded_to_declared_secret_keys():
    docs = tenant_chart_documents(tenant_go_enabled=True, extra_values={
        "tenantPlatform": {"tenantAPI": {"doubaoAuth": {
            "enabled": True, "appID": "db_app_9kIh7uE",
            "credentialSecret": "tenant-doubao-auth", "appSecretKey": "app-secret",
            "tokenEncryptionKey": "token-encryption-key",
        }}}
    })
    tenant = next(item for item in docs if item.get("kind") == "Deployment" and item["metadata"]["name"] == "tenant-api")
    env = {item["name"]: item for item in tenant["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["DOUBAO_APP_ID"] == {"name": "DOUBAO_APP_ID", "value": "db_app_9kIh7uE"}
    assert env["DOUBAO_APP_SECRET"]["valueFrom"]["secretKeyRef"] == {"name": "tenant-doubao-auth", "key": "app-secret", "optional": False}
    assert env["DOUBAO_TOKEN_ENCRYPTION_KEY"]["valueFrom"]["secretKeyRef"] == {"name": "tenant-doubao-auth", "key": "token-encryption-key", "optional": False}
    route = next(item for item in docs if item.get("kind") == "HTTPRoute" and item["metadata"]["name"] == "tenant-native-mcp")
    doubao = next(rule for rule in route["spec"]["rules"] if rule.get("matches") == [{"path": {"type": "PathPrefix", "value": "/tenant-native/doubao"}}])
    assert doubao["filters"] == [{"type": "URLRewrite", "urlRewrite": {"path": {"type": "ReplacePrefixMatch", "replacePrefixMatch": "/doubao"}}}]
    assert doubao["backendRefs"] == [{"name": "tenant-api", "port": 80}]
    defaults = tenant_chart_documents(tenant_go_enabled=True)
    default_tenant = next(item for item in defaults if item.get("kind") == "Deployment" and item["metadata"]["name"] == "tenant-api")
    names = {item["name"] for item in default_tenant["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert not {"DOUBAO_APP_ID", "DOUBAO_APP_SECRET", "DOUBAO_TOKEN_ENCRYPTION_KEY"} & names


def test_provider_worker_requires_explicit_signed_image_rollout():
    assert not any(item.get("metadata", {}).get("name") == "tenant-provider-reconciler" for item in tenant_chart_documents())
    docs = tenant_chart_documents(provider_enabled=True)
    worker = next(item for item in docs if item.get("kind") == "Deployment" and item["metadata"]["name"] == "tenant-provider-reconciler")
    container = worker["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == "registry.re8ch.com/image/re8ch-ai-operations@sha256:" + "3" * 64
    assert container["env"][1]["valueFrom"]["secretKeyRef"] == {"name": "tenant-provider-identity", "key": "service-role-key"}
    assert {item["name"]: item.get("value") for item in container["env"]}["STALWART_URL"] == "https://stalwart-admin.service.re8ch.com"
    chart = ROOT / "clusters/re8ch/charts/birfucate-metering"
    invalid = subprocess.run(["helm", "template", "--kube-version", "1.35.0", "birfucate", str(chart), "--set", "tenantPlatform.enabled=true", "--set", "tenantPlatform.provider.enabled=true"], capture_output=True, text=True)
    assert invalid.returncode != 0 and "must be pinned" in invalid.stderr


def test_postgresql_provider_has_independent_image_and_narrow_credentials():
    docs = tenant_chart_documents(postgresql_provider_enabled=True)
    deployment = next(item for item in docs if item.get("kind") == "Deployment" and item["metadata"]["name"] == "postgresql-provider")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == "registry.re8ch.com/image/re8ch-postgresql-provider@sha256:" + "5" * 64
    admin_role = next(item for item in docs if item.get("kind") == "Role" and item["metadata"]["name"] == "postgresql-provider-admin-credential")
    assert admin_role["rules"] == [{"apiGroups": [""], "resources": ["secrets"], "resourceNames": ["supabase-pg-re8ch-secrets"], "verbs": ["get"]}]
    broker_role = next(item for item in docs if item.get("kind") == "Role" and item["metadata"]["name"] == "postgresql-provider-credential-broker")
    assert broker_role["rules"] == [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get", "create"]}]
    catalog_broker_role = next(item for item in docs if item.get("kind") == "Role" and item["metadata"]["name"] == "postgresql-provider-catalog-broker-patch")
    assert catalog_broker_role["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                                              "resourceNames": ["postgresql-mcp-catalog-runtime"],
                                              "verbs": ["get", "patch"]}]
    instance = next(item for item in docs if item.get("kind") == "TenantServiceInstance" and
                    item["metadata"]["name"] == "mcp-catalog-runtime")
    assert instance["spec"]["parameters"] == {"profile": "mcp-catalog-runtime-v1"}
    projection = next(item for item in docs if item.get("kind") == "Secret" and item["metadata"]["name"] == "mcp-catalog-database")
    assert "data" not in projection and "stringData" not in projection
    projection_role = next(item for item in docs if item.get("kind") == "Role" and item["metadata"]["name"] == "postgresql-provider-catalog-projection")
    assert projection_role["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                                         "resourceNames": ["mcp-catalog-database"], "verbs": ["get", "patch"]}]
    binding_role = next(item for item in docs if item.get("kind") == "Role" and item["metadata"]["name"] == "postgresql-provider-re8ch-binding-state")
    assert binding_role["metadata"]["namespace"] == "re8ch-default"
    assert binding_role["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                                      "resourceNames": ["re8ch-commerce-db-credentials"], "verbs": ["patch"]}]
    authorities = {
        (item["spec"]["tenantRef"], item["metadata"]["name"], item["metadata"]["namespace"])
        for item in docs
        if item.get("kind") == "TenantServiceInstance"
        and item.get("spec", {}).get("serviceClass") == "database.postgresql.shared.v1"
        and item["metadata"]["name"] != "mcp-catalog-runtime"
    }
    assert authorities == {
        ("re8ch", "pg-re8ch", "re8ch-default"),
        ("admin", "pg-identity", "tenant-infrastructure"),
        ("admin", "pg-billing", "tenant-infrastructure"),
    }
    policy = next(item for item in docs if item.get("kind") == "CiliumNetworkPolicy" and item["metadata"]["name"] == "postgresql-provider")
    assert policy["spec"]["egress"][1]["toServices"][0]["k8sService"] == {
        "serviceName": "pg-re8ch-primary", "namespace": "pigsty-external"}
    assert container["ports"] == [{"name": "health", "containerPort": 8080}]
    env_names = {item["name"] for item in container["env"]}
    assert not {"MCP_CATALOG_ADMIN_TOKEN", "MCP_CATALOG_ADMIN_URL"} & env_names
    assert not any(item.get("kind") == "Service" and item["metadata"]["name"] == "postgresql-provider" for item in docs)
    assert not any(item.get("kind") == "NetworkPolicy" and item["metadata"]["name"] == "postgresql-provider" for item in docs)
    chart = ROOT / "clusters/re8ch/charts/birfucate-metering"
    invalid = subprocess.run(["helm", "template", "--kube-version", "1.35.0", "birfucate", str(chart), "--set", "tenantPlatform.enabled=true",
                              "--set", "tenantPlatform.postgresqlProvider.enabled=true"], capture_output=True, text=True)
    assert invalid.returncode != 0 and "must be pinned" in invalid.stderr


def test_identity_gateway_can_check_deletion_dependencies_without_broad_access():
    # Identity dependency reachability must not depend on a healthy Helm
    # upgrade of the entire tenant runtime platform.
    path = "components/auth/dependency-policy.yaml"
    domain = yaml.load((ROOT / "clusters/re8ch/domains/identity-access/source/kustomization.yaml").read_text(), Loader=YAML_SAFE_LOADER)
    assert "../../../" + path in domain["resources"]
    documents = list(yaml.load_all((ROOT / "clusters/re8ch" / path).read_text(), Loader=YAML_SAFE_LOADER))
    policy = next(item for item in documents if item["kind"] == "NetworkPolicy")
    assert policy["metadata"]["namespace"] == "tenant-infrastructure"
    assert policy["spec"]["podSelector"] == {"matchLabels": {"app": "tenant-control-controller"}}
    rules = [rule for rule in policy["spec"]["ingress"]
             if any(peer.get("namespaceSelector", {}).get("matchLabels", {}).get(
                 "kubernetes.io/metadata.name") == "auth" for peer in rule.get("from", []))]
    assert rules == [{"from": [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "auth"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "re8ch-auth-gateway"}},
    }], "ports": [{"protocol": "TCP", "port": 19447}]}]
    role = next(item for item in documents if item["kind"] == "ClusterRole")
    assert role["rules"] == [{"apiGroups": [""], "resources": ["persistentvolumes"], "verbs": ["list"]}]
    binding = next(item for item in documents if item["kind"] == "ClusterRoleBinding")
    assert binding["roleRef"] == {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role["metadata"]["name"]}
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "tenant-control-controller", "namespace": "tenant-infrastructure"}]


def test_contract_schemas_are_valid_json_and_have_stable_ids():
    instance = json.loads((ROOT / "schemas/tenant-service-instance.schema.json").read_text())
    usage = json.loads((ROOT / "schemas/usage-event.schema.json").read_text())
    assert instance["properties"]["kind"]["const"] == "TenantServiceInstance"
    assert usage["properties"]["schemaVersion"]["const"] == "usage.re8ch.com/v1"
    assert usage["additionalProperties"] is False


def test_tenant_runtime_has_only_admin_and_tenant_audiences_and_digest_gate():
    docs = tenant_chart_documents()
    runtime_names = {"admin-api", "tenant-api"}
    deployments = {item["metadata"]["name"]: item for item in docs if item["kind"] == "Deployment" and item["metadata"]["name"] in runtime_names}
    assert runtime_names == deployments.keys()
    profiles = {}
    metadata_urls = {}
    for name in runtime_names:
        deployment = deployments[name]
        assert deployment["spec"]["strategy"] == {"type": "Recreate"}
        pod = deployment["spec"]["template"]["spec"]
        node_terms = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"]
        assert node_terms == [{"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In", "values": ["a1-wsl-zt", "b1-wsl-zt"]}]}]
        assert "nodeSelector" not in pod
        assert pod["automountServiceAccountToken"] is (name == "tenant-api")
        volume_names = {item["name"] for item in pod["volumes"]}
        assert volume_names == {"runtime-state"}
        container = pod["containers"][0]
        env = {item["name"]: item.get("value") for item in container["env"] if "value" in item}
        profiles[env["RE8CH_TOOL_PROFILE"]] = env["RE8CH_TOOL_AUDIENCE"]
        metadata_urls[env["RE8CH_TOOL_PROFILE"]] = env["PUBLIC_RESOURCE_METADATA_URL"]
        assert container["image"] == "registry.re8ch.com/image/re8ch-ai-operations@sha256:2bc3b066876bc6f866b616f713d3413d8207161459749a9fde6d0787978de0a6"
        assert container["imagePullPolicy"] == "IfNotPresent"
        env = {item["name"]: item.get("value") for item in container["env"] if "value" in item}
        assert env["DEVICE_REGISTRY_PATH"].startswith("/var/lib/tenant-platform/")
        assert env["TENANT_SERVICE_DB"] == "/var/lib/tenant-platform/tenant-services.db"
        assert {item["name"] for item in container["volumeMounts"]} == {"runtime-state"}
        assert "SSH_IDENTITY_FILE" not in env
        assert "KUBECONFIG_DIR" not in env
        assert container["startupProbe"]["httpGet"]["path"] == "/livez"
        assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
        assert container["livenessProbe"]["httpGet"]["path"] == "/livez"
        assert container["startupProbe"]["timeoutSeconds"] == 3
        assert container["readinessProbe"]["timeoutSeconds"] == 10
        assert container["readinessProbe"]["failureThreshold"] == 3
        assert container["livenessProbe"]["timeoutSeconds"] == 3
    assert profiles == {"admin": "re8ch-platform-admin", "tenant": "re8ch-tenant"}
    assert metadata_urls == {
        "admin": "https://admin.re8ch.com:8443/.well-known/oauth-protected-resource/mcp",
        "tenant": "https://tools.service.re8ch.com/.well-known/oauth-protected-resource/tenant-native/mcp",
    }
    tenant_env = {item["name"]: item.get("value") for item in deployments["tenant-api"]["spec"]["template"]["spec"]["containers"][0]["env"] if "value" in item}
    assert tenant_env["PUBLIC_MCP_URL"] == "https://tools.service.re8ch.com/tenant-native/mcp"
    native_route = next(item for item in docs if item.get("kind") == "HTTPRoute" and item["metadata"]["name"] == "tenant-native-mcp")
    native_paths = {match["path"]["value"] for rule in native_route["spec"]["rules"] for match in rule["matches"]}
    assert native_paths == {
        "/tenant-native/mcp", "/.well-known/oauth-protected-resource/tenant-native/mcp",
        "/.well-known/openai-apps-challenge", "/tenant-native/doubao",
    }
    mcp_rule = next(rule for rule in native_route["spec"]["rules"]
                    if rule["matches"][0]["path"]["value"] == "/tenant-native/mcp")
    assert mcp_rule["backendRefs"] == [{
        "group": "", "kind": "Service", "name": "vmcp-re8ch-native",
        "namespace": "toolhive-system", "port": 4483,
    }]
    assert mcp_rule["filters"][0]["urlRewrite"]["path"]["replaceFullPath"] == "/mcp"
    plugin_route = next(item for item in docs if item.get("kind") == "HTTPRoute" and item["metadata"]["name"] == "tenant-plugin-mcp")
    plugin_paths = {match["path"]["value"] for rule in plugin_route["spec"]["rules"] for match in rule["matches"]}
    assert plugin_paths == {
        "/tenant-plugin/mcp", "/.well-known/oauth-protected-resource/tenant-plugin/mcp",
    }
    for rule in plugin_route["spec"]["rules"]:
        assert rule["backendRefs"] == [{"name": "tenant-api", "port": 80}]
        assert "filters" not in rule
    assert tenant_env["OPENAI_APPS_CHALLENGE_TOKEN"] == ""
    challenge_rule = next(rule for rule in native_route["spec"]["rules"] if rule["matches"][0]["path"]["value"] == "/.well-known/openai-apps-challenge")
    assert challenge_rule["backendRefs"] == [{"name": "tenant-api", "port": 80}]
    assert "filters" not in challenge_rule
    tenant_affinity = deployments["tenant-api"]["spec"]["template"]["spec"]["affinity"]["podAffinity"]
    assert tenant_affinity["requiredDuringSchedulingIgnoredDuringExecution"][0]["labelSelector"]["matchLabels"] == {"app": "admin-api"}


def test_tenant_control_plane_is_ab_ha_and_prefers_local_traffic():
    docs = tenant_chart_documents()
    controller = next(
        item
        for item in docs
        if item["kind"] == "Deployment"
        and item["metadata"]["name"] == "tenant-control-controller"
    )
    assert controller["spec"]["replicas"] == 2
    assert controller["spec"]["progressDeadlineSeconds"] == 180
    assert controller["spec"]["strategy"]["rollingUpdate"] == {
        "maxUnavailable": 1,
        "maxSurge": 0,
    }
    pod_spec = controller["spec"]["template"]["spec"]
    assert "nodeSelector" not in pod_spec
    expression = pod_spec["affinity"]["nodeAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]["nodeSelectorTerms"][0]["matchExpressions"][0]
    assert expression == {
        "key": "kubernetes.io/hostname",
        "operator": "In",
        "values": ["a1-wsl-zt", "b1-wsl-zt"],
    }
    anti_affinity = pod_spec["affinity"]["podAntiAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ][0]
    assert anti_affinity["labelSelector"]["matchLabels"] == {
        "app": "tenant-control-controller"
    }
    assert anti_affinity["topologyKey"] == "kubernetes.io/hostname"

    service = next(
        item
        for item in docs
        if item["kind"] == "Service"
        and item["metadata"]["name"] == "tenant-control-controller"
    )
    assert service["spec"]["trafficDistribution"] == "PreferSameNode"
    pdb = next(
        item
        for item in docs
        if item["kind"] == "PodDisruptionBudget"
        and item["metadata"]["name"] == "tenant-control-controller"
    )
    assert pdb["spec"]["minAvailable"] == 1

    container = controller["spec"]["template"]["spec"]["containers"][0]
    assert container["startupProbe"]["timeoutSeconds"] == 3
    assert container["readinessProbe"]["timeoutSeconds"] == 5
    assert container["readinessProbe"]["failureThreshold"] == 3
    assert container["livenessProbe"]["timeoutSeconds"] == 3

    image_cache = next(
        item
        for item in docs
        if item["kind"] == "DaemonSet"
        and item["metadata"]["name"] == "tenant-runtime-image-cache"
    )
    cache_spec = image_cache["spec"]["template"]["spec"]
    assert "nodeSelector" not in cache_spec
    cache_expression = cache_spec["affinity"]["nodeAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]["nodeSelectorTerms"][0]["matchExpressions"][0]
    assert cache_expression["values"] == ["a1-wsl-zt", "b1-wsl-zt"]


def test_admin_vmcp_uses_one_user_boundary_and_private_service_auth():
    docs = tenant_chart_documents()
    admin_tenant = next(item for item in docs if item["kind"] == "Tenant" and item["apiVersion"].startswith("tenancy.") and item["metadata"]["name"] == "admin")
    assert admin_tenant["spec"]["lifecycle"] == "Active"
    admin_binding = next(item for item in docs if item["kind"] == "TenantIdentityBinding" and item["metadata"]["name"] == "admin-vmcp-service-auth")
    assert admin_binding["spec"] == {
        "tenantRef": "admin",
        "issuer": "https://auth.re8ch.com",
        "group": "re8ch:tenant-admins",
        "role": "admin",
        "revoked": False,
    }
    retired_binding = next(item for item in docs if item["kind"] == "TenantIdentityBinding" and item["metadata"]["name"] == "admin-vmcp-service")
    assert retired_binding["spec"]["issuer"] == "https://dex.service.re8ch.com"
    assert retired_binding["spec"]["revoked"] is True
    user_binding = next(item for item in docs if item["kind"] == "TenantIdentityBinding" and item["metadata"]["name"] == "admin-github-k8s-admins-auth")
    assert user_binding["spec"] == {
        "tenantRef": "admin",
        "issuer": "https://auth.re8ch.com",
        "group": "re8ch:k8s-admins",
        "role": "admin",
        "revoked": False,
    }
    backend_auth = next(item for item in docs if item["kind"] == "MCPExternalAuthConfig" and item["metadata"]["name"] == "admin-vmcp-backend-auth")
    assert backend_auth["spec"] == {
        "type": "headerInjection",
        "headerInjection": {
            "headerName": "Authorization",
            "valueSecretRef": {"name": "admin-vmcp-backend-auth", "key": "authorizationHeader"},
        },
    }
    entry = next(item for item in docs if item["kind"] == "MCPServerEntry" and item["metadata"]["name"] == "admin-api-backend")
    assert entry["spec"]["externalAuthConfigRef"] == {"name": "admin-vmcp-backend-auth"}
    admin = next(item for item in docs if item["kind"] == "Deployment" and item["metadata"]["name"] == "admin-api")
    service_token = next(item for item in admin["spec"]["template"]["spec"]["containers"][0]["env"] if item["name"] == "SERVICE_API_TOKEN")
    assert service_token["valueFrom"]["secretKeyRef"] == {"name": "admin-vmcp-backend-auth", "key": "token"}
    tenant_entry = next(item for item in docs if item["kind"] == "MCPServerEntry" and item["metadata"]["name"] == "re8ch-catalog-runtime-backend")
    assert tenant_entry["spec"]["externalAuthConfigRef"] == {"name": "tenant-vmcp-backend-auth"}
    tenant_backend_auth = next(
        item for item in docs
        if item["kind"] == "MCPExternalAuthConfig"
        and item["metadata"]["name"] == "tenant-vmcp-backend-auth"
    )
    assert tenant_backend_auth["spec"] == {
        "type": "tokenExchange",
        "tokenExchange": {
            "tokenUrl": "https://db-rw.re8ch.com/auth/v1/oauth/token",
            "audience": "re8ch-tenant",
            "subjectTokenType": "access_token",
        },
    }
    tenant_api = next(item for item in docs if item["kind"] == "Deployment" and item["metadata"]["name"] == "tenant-api")
    tenant_service_token = next(item for item in tenant_api["spec"]["template"]["spec"]["containers"][0]["env"] if item["name"] == "SERVICE_API_TOKEN")
    assert tenant_service_token["valueFrom"]["secretKeyRef"] == {"name": "admin-vmcp-backend-auth", "key": "token"}
    policy = next(item for item in docs if item["kind"] == "NetworkPolicy" and item["metadata"]["name"] == "admin-api")
    source = policy["spec"]["ingress"][0]["from"][0]
    assert source["podSelector"]["matchLabels"] == {"app": "tenant-api"}

    encrypted_paths = [
        ROOT / "clusters/re8ch/secrets/admin-vmcp-backend-auth-toolhive.sops.yaml",
        ROOT / "clusters/re8ch/secrets/admin-vmcp-backend-auth-tenant.sops.yaml",
    ]
    for encrypted_path in encrypted_paths:
        encrypted = encrypted_path.read_text()
        assert "pending-encryption" not in encrypted
        assert encrypted.count("ENC[AES256_GCM") >= 2
        assert encrypted.count("\nsops:\n") == 1
    domain = (ROOT / "clusters/re8ch/domains/agent-runtime/source/kustomization.yaml").read_text()
    assert all("../../../" + str(path.relative_to(ROOT / "clusters/re8ch")) in domain for path in encrypted_paths)


def test_doubao_auth_secret_is_encrypted_and_owned_by_agent_runtime():
    path = ROOT / "clusters/re8ch/secrets/tenant-doubao-auth.sops.yaml"
    secret = yaml.load(path.read_text(), Loader=YAML_SAFE_LOADER)
    assert secret["metadata"] == {
        "name": "tenant-doubao-auth",
        "namespace": "tenant-infrastructure",
    }
    assert set(secret["stringData"]) == {"app-secret", "token-encryption-key"}
    assert all(value.startswith("ENC[") for value in secret["stringData"].values())
    assert secret["sops"]["encrypted_regex"] == "^(data|stringData)$"

    domain = yaml.load(
        (ROOT / "clusters/re8ch/domains/agent-runtime/source/kustomization.yaml").read_text(),
        Loader=YAML_SAFE_LOADER,
    )
    assert "../../../secrets/tenant-doubao-auth.sops.yaml" in domain["resources"]


def test_production_tenant_readiness_is_truthful_and_supply_chain_is_optional():
    release = documents(ROOT / "platform/birfucate-metering/release.yaml")[0]
    assert release["spec"]["install"]["crds"] == "CreateReplace"
    assert release["spec"]["upgrade"]["crds"] == "CreateReplace"
    tenant = release["spec"]["values"]["tenantPlatform"]
    assert tenant["tenantReadinessPath"] == "/readyz"
    assert tenant["supplyChain"] == {"required": False}
    assert tenant["provider"]["enabled"] is True
    assert tenant["provider"]["image"] == tenant["image"]
    assert tenant["image"].startswith("registry.re8ch.com/image/re8ch-ai-operations@sha256:")
    artchais = next(item for item in tenant["tenants"] if item["name"] == "artchais")
    subject_binding = next(
        item for item in artchais["identityBindings"]
        if item["name"] == "artchais-dex-external-operator-v2"
    )
    assert subject_binding == {
        "name": "artchais-dex-external-operator-v2",
        "issuer": "https://dex.service.re8ch.com",
        "subjectHash": "sha256:92948cd9df63b98d534da47c27e236b4b894808feff18558aa53996f7059c415",
        "role": "operator",
    }


def test_review_login_keeps_ordinary_personal_tenant_capabilities():
    release = documents(ROOT / "platform/birfucate-metering/release.yaml")[0]
    tenants = release["spec"]["values"]["tenantPlatform"]["tenants"]
    personal = next(item for item in tenants if item["name"] == "personal-6a68c4a3-96e6-44ef-a0fd-c39fadd4ee38")
    namespace = personal["namespacePolicy"]["defaultNamespace"]
    assert namespace.startswith(personal["namespacePolicy"]["allowedPrefixes"][0])
    assert namespace in personal["namespacePolicy"]["bootstrapNamespaces"]
    assert personal["namespacePolicy"]["allowCreate"] is True
    assert personal["nativeAccess"] is False
    assert personal["byocAllowed"] is False
    assert {grant["consumableRef"] for grant in personal["grants"]} >= {
        "compute.workload.v1", "storage.volume.v1", "network.tenant.v1",
        "registry.harbor.v1", "observability.grafana.v1",
    }
    assert personal["identityBindings"] == []  # GoTrue owns ordinary membership.


def test_tenant_namespace_outlives_helm_remediation_and_protects_sops_secrets():
    root_namespaces = documents(ROOT / "clusters/re8ch/namespaces.yaml")
    namespace = next(item for item in root_namespaces if item["metadata"]["name"] == "tenant-infrastructure")
    assert namespace["metadata"]["labels"]["saas.re8ch.com/tenant"] == "platform"
    chart_docs = tenant_chart_documents()
    assert not any(item["kind"] == "Namespace" for item in chart_docs)
    claims = {item["metadata"]["name"] for item in chart_docs if item["kind"] == "PersistentVolumeClaim"}
    assert "tenant-platform-state" in claims
    state = next(item for item in chart_docs if item["kind"] == "PersistentVolumeClaim" and item["metadata"]["name"] == "tenant-platform-state")
    assert state["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"


def test_tenancy_crds_are_structural_and_status_enabled():
    docs = tenant_chart_documents()
    docs = [item for item in docs if item["kind"] == "CustomResourceDefinition" and item["spec"]["group"] == "tenancy.re8ch.com"]
    assert {item["metadata"]["name"] for item in docs} == {
        "tenants.tenancy.re8ch.com",
        "tenantnamespaces.tenancy.re8ch.com",
        "tenantidentitybindings.tenancy.re8ch.com",
        "tenantserviceinstances.tenancy.re8ch.com",
        "tenantresourceclaims.tenancy.re8ch.com",
    }
    for crd in docs:
        version = crd["spec"]["versions"][0]
        assert version["subresources"] == {"status": {}}
        assert version["schema"]["openAPIV3Schema"]["type"] == "object"
    tenant = next(item for item in docs if item["metadata"]["name"] == "tenants.tenancy.re8ch.com")
    tenant_spec = tenant["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"]
    assert not {"runtimeNamespaceRef", "businessNamespaces"} & tenant_spec["properties"].keys()
    identity = next(item for item in docs if item["metadata"]["name"].startswith("tenantidentitybindings."))
    validations = identity["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["x-kubernetes-validations"]
    rules = " ".join(item["rule"] for item in validations)
    assert "self.spec.issuer == oldSelf.spec.issuer" in rules
    assert "self.spec.subjectHash == oldSelf.spec.subjectHash" in rules
    schema = identity["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"]
    assert schema["properties"]["role"]["enum"] == ["viewer", "operator", "admin"]
    assert "has(self.spec.subjectHash) != has(self.spec.group)" in rules


def test_artchais_github_team_bindings_have_explicit_roles():
    docs = tenant_chart_documents()
    tenant = next(item for item in docs if item["kind"] == "Tenant" and item["apiVersion"].startswith("tenancy.re8ch.com/") and item["metadata"]["name"] == "artchais")
    bindings = [item for item in docs if item["kind"] == "TenantIdentityBinding" and item["spec"]["tenantRef"] == "artchais"]
    assert tenant["metadata"]["name"] == "artchais"
    assert tenant["spec"]["namespacePolicy"]["defaultNamespace"] == "artchais-default"
    assert tenant["spec"]["imagePullSecretRef"] == "harbor-functions-shared-pull"
    assert {(item["spec"]["group"], item["spec"]["role"]) for item in bindings} == {
        ("Artchais:tenant-admins", "admin"),
        ("Artchais:tenant-operators", "operator"),
        ("Artchais:tenant-viewers", "viewer"),
    }


def test_tenant_ci_can_request_harbor_from_its_declared_catalog_project():
    docs = tenant_chart_documents()
    tenant = next(item for item in docs if item["kind"] == "Tenant" and item["metadata"]["name"] == "tenant-ci")
    assert tenant["spec"]["harborProjectRef"] == "tenant-ci"
    catalogs = [item for item in yaml.load_all((ROOT / "clusters/re8ch/components/ai-operations/platform.yaml").read_text(), Loader=YAML_SAFE_LOADER)
                if item and item.get("kind") == "ConfigMap" and item.get("metadata", {}).get("name") == "harbor-tenant-catalog"]
    assert len(catalogs) == 2
    assert all("tenant-ci" in json.loads(item["data"]["harbor-tenants.json"])["tenants"] for item in catalogs)


def test_connectool_has_one_native_re8ch_publication():
    release = documents(ROOT / "platform/connectool/release.yaml")[1]
    publications = release["spec"]["values"]["toolhive"]["publications"]
    assert [item["name"] for item in publications] == ["re8ch-native"]
    tenant = publications[0]
    assert tenant["clientId"] == "2981225a-da08-5aaa-9e84-8fd151696113"
    assert tenant["resourceUrl"] == "https://tools.service.re8ch.com/tenant-native/mcp"
    assert tenant["workloads"] == [{"name": "re8ch-catalog-runtime-backend"}]
    serialized = json.dumps(publications)
    for legacy in ("tenant-admin", "tenant-registry", "tenant-observability", "tenant-byoc", "tenant-artchais"):
        assert legacy not in serialized


def test_native_toolhive_instance_does_not_publish_a_second_public_route():
    docs = tenant_chart_documents()
    assert not any(item["kind"] == "HTTPRoute" and item["metadata"]["name"] == "tenant-mcp" for item in docs)
    assert not any(item["kind"] == "ReferenceGrant" and item["metadata"]["name"] == "tenant-mcp-publicedge" for item in docs)
    assert not any(item["kind"] == "CiliumNetworkPolicy" and item["metadata"]["name"] == "tenant-api-publicedge" for item in docs)
    backend = next(item for item in docs if item["kind"] == "MCPServerEntry" and item["metadata"]["name"] == "re8ch-catalog-runtime-backend")
    assert backend["spec"]["remoteUrl"] == "https://catalog-runtime.service.re8ch.com/mcp"
    assert backend["spec"]["externalAuthConfigRef"]["name"] == "tenant-vmcp-backend-auth"
    auth = next(item for item in docs if item["kind"] == "MCPExternalAuthConfig" and item["metadata"]["name"] == "tenant-vmcp-backend-auth")
    assert auth["spec"]["tokenExchange"]["tokenUrl"] == "https://db-rw.re8ch.com/auth/v1/oauth/token"


def test_native_publication_uses_the_v3_plugin_projection():
    release = documents(ROOT / "platform/birfucate-metering/release.yaml")[0]
    patches = release["spec"]["postRenderers"][0]["kustomize"]["patches"]
    patch = next(
        item
        for item in patches
        if item["target"]["kind"] == "MCPServerEntry"
        and item["target"]["name"] == "re8ch-catalog-runtime-backend"
    )
    assert "value: https://catalog-runtime.service.re8ch.com/plugin/mcp" in patch["patch"]


def test_tenant_resource_claim_schema_is_bounded():
    docs = tenant_chart_documents()
    claim = next(item for item in docs if item["metadata"]["name"].startswith("tenantresourceclaims."))
    claim_schema = claim["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
    assert claim_schema["properties"]["spec"]["properties"]["capability"]["enum"] == ["compute.workload.v1", "storage.volume.v1"]
    assert claim_schema["properties"]["status"]["properties"]["phase"]["enum"] == ["Pending", "Provisioning", "Ready", "Updating", "Expiring", "Released", "Failed"]


def test_dex_refresh_rotation_has_bounded_reuse_window():
    script = (ROOT / "clusters/re8ch/components/ai-operations/register-dex-clients.sh").read_text()
    assert 'refresh["reuseInterval"] = "30s"' in script
    assert 'refresh.setdefault("validIfNotUsedFor", "720h")' in script
    assert 'refresh.setdefault("absoluteLifetime", "2160h")' in script
    assert 'refresh.pop("disableRotation", None)' in script


def test_plugin_definition_is_tenant_self_and_denies_financial_mutation():
    plugins = [yaml.load((ROOT / "plugins" / name).read_text(), Loader=YAML_SAFE_LOADER) for name in ("admin.yaml", "tenant.yaml")]
    assert {item["metadata"]["name"] for item in plugins} == {"admin", "tenant"}
    assert next(item for item in plugins if item["metadata"]["name"] == "admin")["spec"]["policy"]["resourceScopes"] == ["admin"]
    for plugin in plugins:
        denied = set(plugin["spec"]["policy"]["deniedFields"])
        assert {"credentialMaterial", "candidateRef", "price", "journalEntry"} <= denied
        assert plugin["spec"]["publication"]["enabled"] is False


def test_generic_tenant_runtime_has_only_admin_and_tenant_profiles():
    root = (ROOT / "clusters/re8ch/kustomization.yaml").read_text()
    assert "../../platform/tenant-runtime" not in root
    assert "../../platform/tenant-infrastructure" not in root
    assert "qwen-tenant-runtime" not in root
    docs = tenant_chart_documents()
    deployments = [item for item in docs if item["kind"] == "Deployment" and item["metadata"]["name"] in {"admin-api", "tenant-api"}]
    profiles = {
        next(env["value"] for env in item["spec"]["template"]["spec"]["containers"][0]["env"] if env["name"] == "RE8CH_TOOL_PROFILE")
        for item in deployments
    }
    assert profiles == {"admin", "tenant"}
    assert all(item["spec"]["replicas"] == 1 for item in deployments)
    assert all(item["metadata"]["labels"]["ai.connectool.io/mcp-backend"] == "true" for item in deployments)
    assert all(item["spec"]["template"]["metadata"]["labels"]["ai.connectool.io/mcp-backend"] == "true" for item in deployments)
    assert all("nodeSelector" not in item["spec"]["template"]["spec"] for item in deployments)
    assert all(
        item["spec"]["template"]["spec"]["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"]
        == ["a1-wsl-zt", "b1-wsl-zt"]
        for item in deployments
    )
    assert all("@sha256:2bc3b066876bc6f866b616f713d3413d8207161459749a9fde6d0787978de0a6" in item["spec"]["template"]["spec"]["containers"][0]["image"] for item in deployments)
    rendered = (ROOT / "clusters/re8ch/charts/birfucate-metering/templates/tenant-runtime.yaml").read_text()
    tenant_publication = next(
        item for item in documents(ROOT / "platform/connectool/release.yaml")[1]["spec"]["values"]["toolhive"]["publications"]
        if item["name"] == "re8ch-native"
    )
    assert "qwen" not in rendered.lower() + json.dumps(tenant_publication).lower()
    assert "tenant-resource" not in rendered


def test_claim_public_edge_uses_declared_r640_authority():
    gateway = documents(ROOT / "clusters/re8ch/components/cilium/gateway-api-canary.yaml")
    listener = next(item for item in gateway if item["kind"] == "Gateway")["spec"]["listeners"]
    apps = next(item for item in listener if item["name"] == "apps-wildcard-https")
    assert apps["hostname"] == "*.apps.re8ch.com"
    assert {"key": "saas.re8ch.com/tenant", "operator": "Exists"} in apps["allowedRoutes"]["namespaces"]["selector"]["matchExpressions"]
    dns = documents(ROOT / "clusters/re8ch/components/public-exposure/external-dns-cloudflare.yaml")
    authority = next(item for item in dns if item.get("metadata", {}).get("name") == "tenant-apps-wildcard-dns-authority")
    assert authority["metadata"]["annotations"]["external-dns.alpha.kubernetes.io/target"] == "223.159.210.222"


def test_tenant_compute_has_controlled_metered_egress_gateway():
    docs = documents(ROOT / "clusters/re8ch/components/egress-fabric/identity-egress.yaml")
    policy = next(item for item in docs if item["kind"] == "CiliumEgressGatewayPolicy")
    assert policy["spec"]["selectors"][0]["podSelector"]["matchLabels"]["networking.re8ch.com/egress-class"] == "metered-public"
    assert policy["spec"]["egressGateway"]["nodeSelector"]["matchLabels"] == {"kubernetes.io/hostname": "r640"}
    assert "10.0.0.0/8" in policy["spec"]["excludedCIDRs"]


def test_tenant_bootstrap_binds_controller_only_inside_runtime_namespace():
    script = (ROOT / "operations/scripts/bootstrap-tenant-namespace.sh").read_text()
    assert "name: tenant-resource-provisioner" in script
    assert "name: tenant-control-controller\n  namespace: tenant-infrastructure" in script
    assert "kind: ClusterRole\n  name: tenant-resource-provisioner" in script


def test_production_provisioner_bindings_are_separate_from_tenant_defaults():
    values = documents(ROOT / "platform/birfucate-metering/release.yaml")[0]["spec"]["values"]
    docs = tenant_chart_documents(extra_values=values)
    bindings = {
        item["metadata"]["labels"]["tenancy.re8ch.com/tenant"]: item["metadata"]["namespace"]
        for item in docs
        if item["kind"] == "RoleBinding" and item["metadata"]["name"] == "tenant-resource-provisioner"
    }
    assert bindings == {"admin": "tenant-infrastructure", "artchais": "artchais", "re8ch": "ledger"}
    for item in docs:
        if item["kind"] == "Tenant":
            assert not {"runtimeNamespaceRef", "businessNamespaces"} & item["spec"].keys()


def test_chart_binds_controller_in_every_declared_runtime_namespace():
    docs = tenant_chart_documents()
    tenants = {"admin": "tenant-infrastructure", "artchais": "artchais"}
    deployment = next(item for item in docs if item["kind"] == "Deployment" and item["metadata"]["name"] == "tenant-control-controller")
    env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
    actual = json.loads(next(item["value"] for item in env if item["name"] == "PROVISIONER_BINDINGS"))
    assert actual == {tenant: [namespace] for tenant, namespace in tenants.items()}
    for item in docs:
        if item["kind"] == "Tenant":
            assert not {"runtimeNamespaceRef", "businessNamespaces"} & item["spec"].keys()
    bindings = {
        item["metadata"]["namespace"]: item
        for item in docs
        if item["kind"] == "RoleBinding" and item["metadata"]["name"] == "tenant-resource-provisioner"
    }

    assert set(tenants.values()) <= set(bindings)
    for tenant, namespace in tenants.items():
        binding = bindings[namespace]
        assert binding["metadata"]["labels"]["tenancy.re8ch.com/tenant"] == tenant
        assert binding["subjects"] == [{
            "kind": "ServiceAccount",
            "name": "tenant-control-controller",
            "namespace": "tenant-infrastructure",
        }]
        assert binding["roleRef"] == {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "ClusterRole",
            "name": "tenant-resource-provisioner",
        }


def test_native_tenant_owner_is_reconciled_and_does_not_own_platform_boundaries():
    docs = tenant_chart_documents()
    assert not [item for item in docs if item["kind"] == "Role" and item["metadata"]["name"] == "tenant-native-owner"]
    controller = (ROOT / "clusters/re8ch/components/ai-operations/tenant_control_controller.py").read_text()
    serialized = controller
    for forbidden in ("resourcequotas", "limitranges", "networkpolicies", "nodes", "namespaces", "clusterroles", "persistentvolumes"):
        assert f'"resources": ["{forbidden}"]' not in serialized
    assert all(resource in serialized for resource in ("deployments", "statefulsets", "daemonsets"))
    cluster_role = next(item for item in docs if item["kind"] == "ClusterRole" and item["metadata"]["name"] == "tenant-control-controller")
    delegated = {(tuple(rule.get("resources", [])), tuple(rule.get("resourceNames", []))): set(rule["verbs"]) for rule in cluster_role["rules"]}
    assert delegated[(("roles",), ("tenant-native-owner", "tenant-publicedge-route-manager"))] == {"escalate", "bind"}
    assert delegated[(("clusterroles",), ("tenant-resource-provisioner",))] == {"bind"}
    assert all(
        rule.get("resourceNames") == ["tenant-resource-provisioner"] and rule["verbs"] == ["bind"]
        for rule in cluster_role["rules"] if "clusterroles" in rule.get("resources", [])
    )
    provisioner = next(item for item in docs if item["kind"] == "ClusterRole" and item["metadata"]["name"] == "tenant-resource-provisioner")
    assert any(rule.get("apiGroups") == ["cilium.io"] and rule.get("resources") == ["ciliumnetworkpolicies"] for rule in provisioner["rules"])
    assert not any(rule.get("apiGroups") == ["cilium.io"] for rule in cluster_role["rules"])


def test_grafana_org_sync_can_reach_grafana_and_metrics_auth_selects_only_tenant_users():
    grafana = documents(ROOT / "platform/observability/production/grafana.yaml")
    cron = next(item for item in grafana if item["kind"] == "CronJob" and item["metadata"]["name"] == "re8ch-grafana-org-sync")
    pod_labels = cron["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    policy = next(item for item in grafana if item["kind"] == "NetworkPolicy" and item["metadata"]["name"] == "re8ch-grafana")
    assert {"podSelector": {"matchLabels": pod_labels}} in policy["spec"]["ingress"][0]["from"]
    assert {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "tenant-infrastructure"}},
            "podSelector": {"matchLabels": {"app": "tenant-provider-reconciler"}}} in policy["spec"]["ingress"][0]["from"]

    provider_role = next(item for item in tenant_chart_documents(provider_enabled=True)
                         if item["kind"] == "Role" and item["metadata"]["name"] == "tenant-provider-credential-write")
    assert {"apiGroups": ["operator.victoriametrics.com"], "resources": ["vmusers"],
            "verbs": ["get", "create", "delete"]} in provider_role["rules"]

    auth = documents(ROOT / "platform/observability/production/tenant-metrics-auth.yaml")[0]
    assert auth["kind"] == "VMAuth" and auth["metadata"]["name"] == "tenant-metrics"
    assert auth["spec"]["selectAllByDefault"] is False
    assert auth["spec"]["userNamespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": "credential-broker"}
    assert auth["spec"]["userSelector"]["matchLabels"] == {"observability.re8ch.com/tenant-metrics-user": "true"}
    assert "@sha256:" in auth["spec"]["image"]["tag"]


def test_database_metrics_bindings_limit_provider_reads_to_pinned_re8ch_credentials():
    release = documents(ROOT / "platform/birfucate-metering/release.yaml")[0]
    bindings = release["spec"]["values"]["tenantPlatform"]["provider"]["databaseBindings"]
    assert {item["database"] for item in bindings} == {"anysite", "secretary"}
    assert all(item["tenantRef"] == "re8ch" and item["namespace"].startswith("re8ch-") for item in bindings)
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json") as values:
        json.dump(release["spec"]["values"], values)
        values.flush()
        docs = [item for item in yaml.load_all(subprocess.run(
            ["helm", "template", "--kube-version", "1.35.0", "birfucate", str(ROOT / "clusters/re8ch/charts/birfucate-metering"), "-f", values.name],
            check=True, capture_output=True, text=True).stdout, Loader=YAML_SAFE_LOADER) if item]
    roles = [item for item in docs if item["kind"] == "Role" and item["metadata"]["name"].startswith("tenant-provider-database-metrics-")]
    assert {(item["metadata"]["namespace"], item["rules"][0]["resourceNames"][0]) for item in roles} == {
        (item["namespace"], item["secretName"]) for item in bindings}
    provider = next(item for item in docs if item["kind"] == "Deployment" and item["metadata"]["name"] == "tenant-provider-reconciler")
    env = {item["name"]: item for item in provider["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert json.loads(env["GRAFANA_DATABASE_BINDINGS_JSON"]["value"]) == bindings


def test_tenant_provider_reads_the_native_harbor_admin_authority():
    release = documents(ROOT / "platform/birfucate-metering/release.yaml")[0]
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json") as values:
        json.dump(release["spec"]["values"], values)
        values.flush()
        docs = [item for item in yaml.load_all(subprocess.run(
            ["helm", "template", "--kube-version", "1.35.0", "birfucate", str(ROOT / "clusters/re8ch/charts/birfucate-metering"), "-f", values.name],
            check=True, capture_output=True, text=True).stdout, Loader=YAML_SAFE_LOADER) if item]
    role = next(item for item in docs if item.get("kind") == "Role"
                and item["metadata"]["name"] == "tenant-provider-harbor-admin-read")
    assert role["metadata"]["namespace"] == "harbor"
    assert role["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                               "resourceNames": ["harbor-core-env"], "verbs": ["get"]}]
    binding = next(item for item in docs if item.get("kind") == "RoleBinding"
                   and item["metadata"]["name"] == "tenant-provider-harbor-admin-read")
    assert binding["metadata"]["namespace"] == "harbor"
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "tenant-provider-reconciler",
                                     "namespace": "tenant-infrastructure"}]


def test_tenant_module_registry_projection_matches_gateway_defaults():
    import json

    chart = ROOT / "clusters/re8ch/charts/birfucate-metering"
    registry = json.loads((chart / "files/tenant-platform-modules.json").read_text())
    assert registry == json.loads((ROOT / "platform/apps/tenant-mcp/platform-modules.json").read_text())
    assert not {"cloud", "infra", "admin"} & registry["backends"].keys()
    assert registry["backends"]["native"]["url"].endswith(":19443/mcp")
    assert registry["backends"]["ops_admin"] == {
        "namespace": "toolhive-system",
        "secret": "ops-mcp-admin-upstream",
        "secretKey": "x-ops-token",
        "header": "X-Ops-Token",
        "url": "http://mcp-ops-admin-vmcp-internal.toolhive-system.svc.cluster.local:8088/mcp",
    }
    runtime = (chart / "templates/tenant-runtime.yaml").read_text()
    assert "PLATFORM_MODULE_REGISTRY" in runtime
    assert "mountPath: /etc/re8ch/modules, readOnly: true" in runtime
    assert "subPath: modules.json" not in runtime


def test_source_credential_revoke_auth_is_dedicated_and_optional():
    runtime = (ROOT / "clusters/re8ch/charts/birfucate-metering/templates/tenant-runtime.yaml").read_text()
    assert "SOURCE_CREDENTIAL_REVOKE_TOKEN" in runtime
    assert "name: source-credential-revoke-auth, key: token, optional: true" in runtime


def test_source_credential_governance_fallback_is_repository_exact():
    runtime = (ROOT / "clusters/re8ch/charts/birfucate-metering/templates/tenant-runtime.yaml").read_text()
    assert runtime.count("GITHUB_SOURCE_GOVERNANCE_FALLBACK_REPOSITORY") == 1
    assert (
        'name: GITHUB_SOURCE_GOVERNANCE_FALLBACK_REPOSITORY, '
        'value: "re8ch/mobile-device-remote-operations"'
    ) in runtime


def test_tenant_api_ops_admin_access_is_secret_exact():
    chart = ROOT / "clusters/re8ch/charts/birfucate-metering"
    rendered = subprocess.check_output([
        "helm", "template", "--kube-version", "1.35.0", "birfucate", str(chart),
        "--set", "tenantPlatform.enabled=true",
        "--set", "tenantPlatform.tenantAPI.enabled=true",
        "--set", "tenantPlatform.tenantAPI.image=registry.example/tenant@sha256:" + "1" * 64,
        "--set", "tenantPlatform.image=registry.example/admin@sha256:" + "2" * 64,
    ], text=True)
    items = [item for item in yaml.load_all(rendered, Loader=YAML_SAFE_LOADER) if item]
    role = next(item for item in items if item.get("kind") == "Role" and
                item["metadata"]["name"] == "tenant-platform-tool-upstream-read")
    assert role["metadata"]["namespace"] == "toolhive-system"
    assert role["rules"] == [{
        "apiGroups": [""], "resources": ["secrets"],
        "resourceNames": ["ops-mcp-observe-upstream", "ops-mcp-admin-upstream"],
        "verbs": ["get"],
    }]
    binding = next(item for item in items if item.get("kind") == "RoleBinding" and
                   item["metadata"]["name"] == "tenant-platform-tool-upstream-read")
    assert binding["subjects"] == [{
        "kind": "ServiceAccount", "name": "tenant-api", "namespace": "tenant-infrastructure",
    }]


def test_shared_session_authority_is_opt_in_and_only_on_go_tenant():
    chart = ROOT / "clusters/re8ch/charts/birfucate-metering"
    image = "registry.re8ch.com/image/re8ch-ai-operations@sha256:" + "1" * 64
    tenant_image = "registry.re8ch.com/image/re8ch-tenant-mcp@sha256:" + "2" * 64
    endpoint = "https://api.re8ch.com/auth/v2/platform/session"
    rendered = subprocess.check_output([
        "helm", "template", "--kube-version", "1.35.0", "birfucate", str(chart),
        "--set", "tenantPlatform.enabled=true", "--set", "tenantPlatform.image=" + image,
        "--set", "tenantPlatform.tenantAPI.enabled=true", "--set", "tenantPlatform.tenantAPI.image=" + tenant_image,
        "--set", "tenantPlatform.tenantAPI.platformSessionURL=" + endpoint,
    ], text=True)
    docs = list(yaml.load_all(rendered, Loader=YAML_SAFE_LOADER))
    for name in ("tenant-api", "admin-api"):
        deployment = next(d for d in docs if d and d.get("kind") == "Deployment" and d["metadata"]["name"] == name)
        env = {v["name"]: v.get("value") for v in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
        if name == "tenant-api":
            assert env["PLATFORM_SESSION_URL"] == endpoint
        else:
            assert "PLATFORM_SESSION_URL" not in env
    defaults = tenant_chart_documents(tenant_go_enabled=True)
    tenant = next(d for d in defaults if d.get("kind") == "Deployment" and d["metadata"]["name"] == "tenant-api")
    assert all(v["name"] != "PLATFORM_SESSION_URL" for v in tenant["spec"]["template"]["spec"]["containers"][0]["env"])


def test_production_controller_rollout_fits_single_r640_worker():
    release = yaml.load((ROOT / "platform/birfucate-metering/release.yaml").read_text(), Loader=YAML_SAFE_LOADER)
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as values:
        yaml.safe_dump(release["spec"]["values"], values)
        values.flush()
        rendered = subprocess.run(["helm", "template", "--kube-version", "1.35.0", "birfucate", str(ROOT / "clusters/re8ch/charts/birfucate-metering"), "-f", values.name], check=True, capture_output=True, text=True).stdout
    controller = next(item for item in yaml.load_all(rendered, Loader=YAML_SAFE_LOADER) if item and item["kind"] == "Deployment" and item["metadata"]["name"] == "tenant-control-controller")
    assert controller["spec"]["replicas"] == 1
    assert controller["spec"]["strategy"]["rollingUpdate"] == {"maxUnavailable": 1, "maxSurge": 0}
    affinity = controller["spec"]["template"]["spec"]["affinity"]
    assert "podAntiAffinity" not in affinity
    assert affinity["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"] == ["r640"]


def test_shared_personal_runtime_class_has_owner_resource_policy():
    release = yaml.load((ROOT / "platform/birfucate-metering/release.yaml").read_text(), Loader=YAML_SAFE_LOADER)
    tenants = release["spec"]["values"]["tenantPlatform"]["tenants"]
    shared = next(item for item in tenants if item["name"] == "personal-standard")
    assert shared["identityBindings"] == []
    assert {grant["consumableRef"] for grant in shared["grants"]} == {
        "compute.workload.v1", "storage.volume.v1", "network.tenant.v1", "registry.harbor.v1", "observability.grafana.v1"
    }
    assert shared["nativeAccess"] is False
    assert shared["byocAllowed"] is False
    assert shared["namespacePolicy"]["allowCreate"] is True
    assert shared["namespacePolicy"]["bootstrapNamespaces"] == ["personal-standard-default"]


def test_model_gateway_uses_public_endpoint_and_broker_credentials_only():
    docs = tenant_chart_documents(tenant_go_enabled=True)
    deployments = {item["metadata"]["name"]: item for item in docs if item["kind"] == "Deployment"}
    tenant = deployments["tenant-api"]["spec"]["template"]["spec"]["containers"][0]
    admin = deployments["admin-api"]["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item for item in tenant["env"]}
    assert env["LITELLM_GATEWAY_URL"]["value"] == "https://litellm.service.re8ch.com/v1"
    assert not any(name == "LITELLM_TENANT_BINDINGS_JSON" or name.startswith("LITELLM_TENANT_") for name in env)
    assert not any(item["name"].startswith("LITELLM_") for item in admin["env"])


def test_source_credential_repositories_are_exact_allowlist():
    runtime = (ROOT / "clusters/re8ch/charts/birfucate-metering/templates/tenant-runtime.yaml").read_text()
    assert (
        'name: GITHUB_SOURCE_REPOSITORIES, '
        'value: "re8ch/mobile-device-remote-operations,compocv/compocv,seeisbelieving/baozou-ppt-studio"'
    ) in runtime


def test_workload_input_token_is_opt_in_and_scoped_to_tenant_api():
    url = "https://auth.re8ch.com/auth/v1/workload-input-decision"
    options = {"enabled": True, "decisionURL": url, "storageURL": "https://reader.test/v1/workload-inputs/read"}
    for enabled in (False, True):
        values = {"tenantPlatform": {"tenantAPI": {"workloadInputs": options}}} if enabled else {}
        docs = tenant_chart_documents(tenant_go_enabled=True, extra_values=values)
        recipients = []
        for doc in docs:
            if doc["kind"] != "Deployment":
                continue
            pod = doc["spec"]["template"]["spec"]
            for volume in pod.get("volumes", []):
                if volume["name"] == "workload-input-identity":
                    recipients.append(doc["metadata"]["name"])
                    assert volume["projected"]["sources"] == [
                        {"serviceAccountToken": {"audience": url, "expirationSeconds": 600, "path": "token"}}
                    ]
                    assert any(m["mountPath"] == "/var/run/secrets/workload-inputs" and m["readOnly"]
                               for m in pod["containers"][0]["volumeMounts"])
        assert recipients == (["tenant-api"] if enabled else [])


def test_bzops_projections_are_empty_and_confined_to_two_secrets():
    docs = tenant_chart_documents(postgresql_provider_enabled=True)
    targets = {item["kind"]: item for item in docs
               if item["metadata"].get("namespace") == "re8ch-bzops"}
    secrets = [item for item in docs if item["kind"] == "Secret"
               and item["metadata"].get("namespace") == "re8ch-bzops"]
    assert [item["metadata"]["name"] for item in secrets] == ["bzops-issuer-db", "bzops-issuer-runtime-db"]
    assert all("data" not in item and "stringData" not in item for item in secrets)
    assert targets["Role"]["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
        "resourceNames": ["bzops-issuer-db", "bzops-issuer-runtime-db"], "verbs": ["get", "patch"]}]
    binding = targets["RoleBinding"]
    assert binding["roleRef"]["name"] == targets["Role"]["metadata"]["name"]
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "postgresql-provider",
                                    "namespace": "tenant-infrastructure"}]


def test_farseer_projection_is_empty_and_restricted_to_one_named_secret():
    docs = tenant_chart_documents(postgresql_provider_enabled=True)
    targets = [item for item in docs if item["metadata"].get("namespace") == "re8ch-farseer"]
    assert sorted(item["kind"] for item in targets) == ["Role", "RoleBinding", "Secret"]
    by_kind = {item["kind"]: item for item in targets}
    secret = by_kind["Secret"]
    assert secret["metadata"]["name"] == "farseer-db"
    assert secret["metadata"]["labels"] == {"credentials.re8ch.com/provider": "postgresql",
        "credentials.re8ch.com/tenant": "re8ch", "credentials.re8ch.com/type": "tenant-database-projection"}
    assert "data" not in secret and "stringData" not in secret
    assert by_kind["Role"]["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
        "resourceNames": ["farseer-db"], "verbs": ["get", "patch"]}]
    binding = by_kind["RoleBinding"]
    assert binding["roleRef"]["name"] == by_kind["Role"]["metadata"]["name"] == "postgresql-provider-farseer"
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "postgresql-provider",
                                    "namespace": "tenant-infrastructure"}]
