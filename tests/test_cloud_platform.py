import json
import subprocess
from pathlib import Path

import pytest
import yaml

from runtime import CloudPlatform, Inventory, OperationError, OperationRunner, redact


ROOT = Path(__file__).parents[1]
NODE_FIXTURE = ROOT / "tests/fixtures/synthetic-nodes.yaml"


@pytest.fixture(autouse=True)
def legacy_unowned_metadata(monkeypatch):
    # These pre-existing command fixtures model unowned application objects.
    # Product ancestry/refusal and real ownership reads have separate coverage.
    monkeypatch.setattr(CloudPlatform, "_network_owner_read", lambda self, args, body: "{}")


def completed(stdout="{}", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def test_inventory_loads_only_the_explicit_synthetic_fixture():
    inventory = Inventory([NODE_FIXTURE])
    k3s = {name for name, item in inventory.targets.items() if any(capability.startswith("k3s-") for capability in item["spec"].get("capabilities", []))}
    assert k3s == {"test-primary", "test-secondary"}


def test_synthetic_active_node_has_scheduling_inventory():
    inventory = Inventory([NODE_FIXTURE])
    active = [item for item in inventory.targets.values() if item["spec"].get("cluster", {}).get("membership") == "active"]

    assert len(active) == 1
    for item in active:
        cluster = item["spec"]["cluster"]
        assert cluster["roles"]
        assert cluster["services"]
        assert cluster["parameters"]["cpu"] > 0
        assert cluster["parameters"]["memoryKi"] > 0
        assert cluster["parameters"]["ephemeralStorageKi"] > 0
        if "ceph-csi" in cluster["services"]:
            assert cluster["storage"]["csiDrivers"]


def test_plaintext_production_node_inventory_is_absent():
    assert not (ROOT / "inventory/nodes.yaml").exists()


def test_redaction_is_recursive():
    assert redact({"nested": {"token": "never", "ok": 1}}) == {"nested": {"token": "[REDACTED]", "ok": 1}}


def test_secret_values_are_never_returned():
    payload = {"items": [{"metadata": {"name": "x"}, "data": {"password": "eA=="}}]}
    runner = OperationRunner(lambda *args, **kwargs: completed(json.dumps(payload)))
    service = CloudPlatform(Inventory([NODE_FIXTURE]), runner, kubeconfig="x", ssh_config="y")
    result = service.kube_simple("secrets", namespace="default")
    assert "data" not in result["result"]["items"][0]
    assert "eA==" not in json.dumps(result)


def test_ssh_rejects_empty_command():
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(), kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError, match="argv must not be empty"):
        service.node_ssh_exec("test-primary", [])


def test_apply_rejects_inline_secret_material():
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(), kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError) as caught:
        service.kube_resource("apply", "secret", manifest={"data": {"x": "eA=="}})
    assert caught.value.code == "SECRET_VALUE_FORBIDDEN"


def test_apply_allows_configmap_data():
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return completed("applied")

    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    service.kube_resource("apply", "configmaps", namespace="default", manifest={
        "apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "migration"},
        "data": {"migration.sql": "select 1;"},
    })
    assert json.loads(calls[0][1]["input"])["data"] == {"migration.sql": "select 1;"}


def test_apply_uses_manifest_without_positional_resource():
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return completed("applied")

    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    service.kube_resource("apply", "networkpolicies", namespace="opensandbox-system", manifest={
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "test", "namespace": "opensandbox-system"},
        "spec": {},
    })
    assert calls
    assert "networkpolicies" not in calls[0][0]
    assert "-f" in calls[0][0]


def test_legacy_admin_wrapper_preview_uses_the_exact_reviewed_takeover():
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return completed("role.rbac.authorization.k8s.io/identity-access-domain-supabase-pg-re8ch")

    manifest = yaml.safe_load((ROOT / "operations/releases/platform-root-seed/identity-access-pg-re8ch-executor-access.yaml").read_text())
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    argv = ["apply", "--server-side", "--dry-run=server", "--field-manager=re8ch-cloud-platform", "-f", "-", "-o", "name"]
    result = service.kubectl_exec(argv, stdin=json.dumps(manifest))

    assert argv == ["apply", "--server-side", "--dry-run=server", "--field-manager=re8ch-cloud-platform", "-f", "-", "-o", "name"]
    assert "--force-conflicts" in calls[0][0]
    assert result["fieldOwnershipTakeover"] == {
        "policy": "root-seed/identity-access-pg-re8ch-executor-access",
        "manifestDigest": "sha256:572049b67dfab8b1edb8edbb987d1b6d83bfb89886ea2feb79650760e3addce1",
    }


@pytest.mark.parametrize("drift", ["manifest", "cluster", "argv"])
def test_legacy_admin_wrapper_preview_rejects_takeover_near_matches(drift):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return completed("previewed")

    manifest = yaml.safe_load((ROOT / "operations/releases/platform-root-seed/identity-access-pg-re8ch-executor-access.yaml").read_text())
    cluster_ref = "re8ch"
    argv = ["apply", "--server-side", "--dry-run=server", "--field-manager=re8ch-cloud-platform", "-f", "-", "-o", "name"]
    if drift == "manifest":
        manifest["rules"][0]["verbs"].append("list")
    elif drift == "cluster":
        cluster_ref = "re8ch-atlantic"
    else:
        argv[-1] = "json"
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y", cluster_ref=cluster_ref)
    result = service.kubectl_exec(argv, stdin=json.dumps(manifest))

    assert "--force-conflicts" not in calls[0][0]
    assert "fieldOwnershipTakeover" not in result


@pytest.mark.parametrize("dry_run", [True, False])
def test_reviewed_pg_re8ch_role_takeover_is_exact_in_preview_and_apply(dry_run):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return completed("role.rbac.authorization.k8s.io/identity-access-domain-supabase-pg-re8ch")

    manifest = yaml.safe_load((ROOT / "operations/releases/platform-root-seed/identity-access-pg-re8ch-executor-access.yaml").read_text())
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    result = service.kube_resource("apply", "role", namespace="supabase-pg-re8ch", manifest=manifest, dry_run=dry_run)

    argv = calls[0][0]
    assert ("--dry-run=server" in argv) is dry_run
    assert "--force-conflicts" in argv
    assert result["fieldOwnershipTakeover"] == {
        "policy": "root-seed/identity-access-pg-re8ch-executor-access",
        "manifestDigest": "sha256:572049b67dfab8b1edb8edbb987d1b6d83bfb89886ea2feb79650760e3addce1",
    }


@pytest.mark.parametrize("drift", ["manifest", "cluster"])
def test_reviewed_pg_re8ch_role_takeover_rejects_near_matches(drift):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return completed("applied")

    manifest = yaml.safe_load((ROOT / "operations/releases/platform-root-seed/identity-access-pg-re8ch-executor-access.yaml").read_text())
    cluster_ref = "re8ch"
    if drift == "manifest":
        manifest["rules"][0]["verbs"].append("list")
    else:
        cluster_ref = "re8ch-atlantic"
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y", cluster_ref=cluster_ref)
    result = service.kube_resource("apply", "role", namespace="supabase-pg-re8ch", manifest=manifest, dry_run=True)

    assert "--dry-run=server" in calls[0][0]
    assert "--force-conflicts" not in calls[0][0]
    assert "fieldOwnershipTakeover" not in result


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("resource", ["role", "roles", "roles.rbac.authorization.k8s.io"])
def test_reviewed_supabase_identity_role_takeover_is_exact(dry_run, resource):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return completed("role.rbac.authorization.k8s.io/identity-access-domain-supabase-identity")

    manifest = yaml.safe_load((ROOT / "tests/fixtures/legacy-supabase-identity-executor-role.yaml").read_text())
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    result = service.kube_resource("apply", resource, namespace="supabase-identity", manifest=manifest, dry_run=dry_run)

    argv = calls[0][0]
    assert ("--dry-run=server" in argv) is dry_run
    assert "--force-conflicts" in argv
    assert result["fieldOwnershipTakeover"] == {
        "policy": "root-seed/identity-access-supabase-identity-executor-access",
        "manifestDigest": "sha256:ca84858e07129e3a011d027bf150a9f081399ab89b8fd19275691a61e235652c",
    }

    manifest["rules"][0]["verbs"].append("list")
    calls.clear()
    result = service.kube_resource("apply", resource, namespace="supabase-identity", manifest=manifest, dry_run=True)
    assert "--force-conflicts" not in calls[0][0]
    assert "fieldOwnershipTakeover" not in result


@pytest.mark.parametrize("resource", ["rolebinding", "rolesevil", "roles.other.example"])
def test_reviewed_supabase_identity_role_takeover_rejects_resource_near_matches(resource):
    calls = []
    manifest = yaml.safe_load((ROOT / "operations/releases/platform-root-seed/identity-access-supabase-identity-executor-access.yaml").read_text())
    service = CloudPlatform(Inventory([NODE_FIXTURE]),
                            OperationRunner(lambda argv, **kwargs: calls.append(argv) or completed("applied")),
                            kubeconfig="x", ssh_config="y")

    result = service.kube_resource("apply", resource, namespace="supabase-identity", manifest=manifest, dry_run=True)

    assert "--force-conflicts" not in calls[0]
    assert "fieldOwnershipTakeover" not in result


def test_patch_preserves_version_precondition_without_invalid_cli_flag():
    calls = []
    service = CloudPlatform(Inventory([NODE_FIXTURE]),
                            OperationRunner(lambda argv, **kwargs: calls.append(argv) or completed()),
                            kubeconfig="x", ssh_config="y")
    manifest = {"spec": {"replicas": 1}}
    service.kube_resource("patch", "deployments", name="test", namespace="default",
                          manifest=manifest, resource_version="123")
    argv = calls[0]
    assert not any(arg.startswith("--resource-version") for arg in argv)
    assert json.loads(argv[argv.index("-p") + 1]) == {
        "metadata": {"resourceVersion": "123"}, "spec": {"replicas": 1}}
    assert "metadata" not in manifest
    with pytest.raises(OperationError) as caught:
        service.kube_resource("patch", "deployments", name="test",
                              manifest={"metadata": {"resourceVersion": "124"}},
                              resource_version="123")
    assert caught.value.code == "RESOURCE_VERSION_CONFLICT"
    assert len(calls) == 1


def test_ssh_preserves_posix_arguments_through_remote_shell():
    calls = []
    def remote_shell(argv, **kwargs):
        calls.append(argv)
        assert argv[:5] == ["ssh", "-F", "y", "--", "test-primary.invalid"]
        return subprocess.run(["sh", "-c", " ".join(argv[5:])], **kwargs)
    service = CloudPlatform(Inventory([NODE_FIXTURE]),
                            OperationRunner(remote_shell), kubeconfig="x", ssh_config="y")
    arguments = ["a b", "$(false)", "semi;colon", "quote'and\"", ""]
    result = service.node_ssh_exec("test-primary", ["printf", "%s\\n", *arguments])
    assert result["exitCode"] == 0
    assert result["stdout"].splitlines() == arguments


def test_ssh_uses_inventory_address_for_reachability():
    calls = []
    service = CloudPlatform(Inventory([NODE_FIXTURE]),
                            OperationRunner(lambda argv, **kwargs: calls.append(argv) or completed()),
                            kubeconfig="x", ssh_config="y")
    service.node_reachability("test-secondary")
    assert calls == [["ssh", "-F", "y", "--", "test-secondary.invalid", "hostname"]]


def test_webmail_credential_preview_does_not_access_cluster():
    def fail(*args, **kwargs):
        pytest.fail("preview must not call Kubernetes")
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(fail), kubeconfig="x", ssh_config="y")
    assert service.ensure_webmail_session_secret()["applied"] is False


@pytest.mark.parametrize("initial,create_code,final,created", [
    ("present", None, None, False),
    ("", 0, "present", True),
    ("", 1, "present", False),
])
def test_webmail_credential_create_preserves_existing_and_concurrent_keys(initial, create_code, final, created):
    calls = []
    statuses = iter([initial, final])
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if "get" in argv:
            return completed(next(statuses))
        manifest = json.loads(kwargs["input"])
        assert manifest["metadata"] == {"namespace": "mail-system", "name": "stalwart-webmail-session"}
        value = manifest["stringData"]["session-secret"]
        assert len(value) == 64 and int(value, 16) >= 0
        assert "create" in argv and "apply" not in argv
        return completed("secret/stalwart-webmail-session", create_code)
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    result = service.ensure_webmail_session_secret(apply=True)
    assert result["created"] is created
    for _, kwargs in calls:
        if kwargs.get("input"):
            assert json.loads(kwargs["input"])["stringData"]["session-secret"] not in json.dumps(result)


def test_webmail_credential_rejects_invalid_existing_key_without_rotation():
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(lambda *a, **kw: completed("invalid")), kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError) as exc:
        service.ensure_webmail_session_secret(apply=True)
    assert exc.value.code == "CREDENTIAL_INVALID"


def test_webmail_credential_create_failure_does_not_return_payload():
    def run(argv, **kwargs):
        if "get" in argv:
            return completed("")
        return subprocess.CompletedProcess([], 1, kwargs["input"], kwargs["input"])
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError) as exc:
        service.ensure_webmail_session_secret(apply=True)
    assert str(exc.value) == "Webmail credential creation failed"


def test_webmail_credential_tool_is_admin_only_and_rejects_target_overrides():
    import importlib.util
    from runtime import Identity
    spec = importlib.util.spec_from_file_location("cloud_platform_server_broker_test", ROOT / "operations/cloud-platform/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(), kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError) as exc:
        server.dispatch(service, "credentials.webmail-session.ensure", {}, Identity("reader", ()))
    assert exc.value.code == "AUTHORIZATION_DENIED"
    admin = Identity("operator", (server.ADMIN_GROUP,))
    for args in ({"namespace": "other"}, {"apply": "true"}, {"values": {"x": "secret"}}):
        with pytest.raises(OperationError) as exc:
            server.dispatch(service, "credentials.webmail-session.ensure", args, admin)
        assert exc.value.code == "INVALID_ARGUMENT"
    assert server.dispatch(service, "credentials.webmail-session.ensure", {}, admin)["applied"] is False


def test_litellm_openoauth_projection_is_fixed_and_never_returns_material():
    client_id = "123e4567-e89b-42d3-a456-426614174000"
    reference = f"credential://open-oauth/re8ch/{client_id}"
    source = {
        "metadata": {"labels": {
            "credentials.re8ch.com/provider": "open-oauth",
            "credentials.re8ch.com/tenant": "re8ch",
            "credentials.re8ch.com/projection": "litellm-gotrue-sso",
        }},
        "data": {"client-id": "Y2xpZW50", "client-secret": "c3VwZXItc2VjcmV0"},
    }
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if "get" in argv:
            return completed(json.dumps(source))
        manifest = json.loads(kwargs["input"])
        assert manifest["metadata"] == {
            "name": "litellm-gotrue-sso", "namespace": "llm-gateway",
            "annotations": {"credentials.re8ch.com/content-ref": reference},
        }
        assert manifest["data"] == source["data"]
        assert "--field-manager=re8ch-release/litellm-openoauth-credential" in argv
        return completed("secret/litellm-gotrue-sso server-side applied")

    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    preview = service.project_litellm_openoauth_credential(reference)
    assert preview["applied"] is False and len(preview["planHash"]) == 64
    assert "c3VwZXItc2VjcmV0" not in json.dumps(preview)
    applied = service.project_litellm_openoauth_credential(reference, apply=True, plan_hash=preview["planHash"])
    assert applied["applied"] is True
    assert "c3VwZXItc2VjcmV0" not in json.dumps(applied)
    assert len(calls) == 3


def test_litellm_openoauth_projection_rejects_overrides_and_stale_plan():
    import importlib.util
    from runtime import Identity
    spec = importlib.util.spec_from_file_location("cloud_platform_server_oauth_test", ROOT / "operations/cloud-platform/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(), kubeconfig="x", ssh_config="y")
    admin = Identity("operator", (server.ADMIN_GROUP,))
    reference = "credential://open-oauth/re8ch/123e4567-e89b-42d3-a456-426614174000"
    with pytest.raises(OperationError) as exc:
        server.dispatch(service, "credentials.litellm-openoauth.project", {"credentialRef": reference, "namespace": "other"}, admin, _bound=True)
    assert exc.value.code == "INVALID_ARGUMENT"
    with pytest.raises(OperationError) as exc:
        service.project_litellm_openoauth_credential(reference, apply=True, plan_hash="0" * 64)
    assert exc.value.code == "PLAN_HASH_REQUIRED"



def test_cloud_disk_openoauth_dispatch_targets_the_hyphenated_service(monkeypatch):
    import importlib.util
    from runtime import Identity
    spec = importlib.util.spec_from_file_location("cloud_platform_server_cloud_disk_test", ROOT / "operations/cloud-platform/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(), kubeconfig="x", ssh_config="y")
    seen = {}
    monkeypatch.setattr(service, "project_platform_openoauth_credential",
                        lambda ref, target, **kwargs: seen.setdefault("target", target) and {"applied": False})
    admin = Identity("operator", (server.ADMIN_GROUP,))
    reference = "credential://open-oauth/re8ch/123e4567-e89b-42d3-a456-426614174000"
    server.dispatch(service, "credentials.cloud-disk-openoauth.project", {"credentialRef": reference}, admin, _bound=True)
    assert seen["target"] == "cloud-disk"

def test_ledger_postgrest_projection_is_fixed_verified_and_secret_free(tmp_path):
    import base64

    inventory_path = tmp_path / "nodes.yaml"
    inventory_path.write_text("""apiVersion: operations.re8ch.com/v1alpha1
kind: InfrastructureTargetList
items:
  - metadata: {name: domain-ex}
    spec:
      transport: ssh
      address: domain-ex.invalid
      credentialRef: test-node-ssh
      capabilities: [k3s-worker]
""")
    operation_id = "0123456789abcdef0123"
    reference = f"credential://postgres/ledger/ledger_pgrst/{operation_id}"
    password = "p" * 64
    source = {
        "metadata": {"labels": {
            "credentials.re8ch.com/provider": "postgresql",
            "credentials.re8ch.com/database": "ledger",
            "credentials.re8ch.com/role": "ledger_pgrst",
            "credentials.re8ch.com/projection": "domain-ex-postgrest-ledger-api",
            "credentials.re8ch.com/state": "database-updated",
        }},
        "data": {"password": base64.b64encode(password.encode()).decode()},
    }
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if "kubectl" in argv[0]:
            assert ["ledger-postgrest-" + operation_id, "--namespace", "credential-broker"] == [
                argv[argv.index("secret") + 1], argv[argv.index("--namespace")],
                argv[argv.index("--namespace") + 1],
            ]
            return completed(json.dumps(source))
        assert argv == [
            "ssh", "-F", "y", "--", "domain-ex.invalid",
            "sudo /usr/local/libexec/re8ch-ai/re8ch-host-op ledger-postgrest-project",
        ]
        assert kwargs["input"] == password + "\n"
        return completed(json.dumps({
            "status": "verified",
            "configPath": "/etc/postgrest/ledger-api.conf",
            "service": "postgrest-ledger-api.service",
            "freshLoginVerified": True,
            "httpStatus": 200,
            "pgrst002": False,
        }))

    service = CloudPlatform(Inventory([inventory_path]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    preview = service.project_ledger_postgrest_credential(reference)
    assert preview["applied"] is False and preview["verified"] is False
    assert password not in json.dumps(preview)
    applied = service.project_ledger_postgrest_credential(
        reference, apply=True, plan_hash=preview["planHash"])
    assert applied["applied"] is True and applied["verified"] is True
    assert applied["freshLoginVerified"] is True and applied["pgrst002"] is False
    assert password not in json.dumps(applied)
    assert len(calls) == 2


def test_ledger_postgrest_projection_fails_closed_and_replays_same_reference(tmp_path):
    import base64

    inventory_path = tmp_path / "nodes.yaml"
    inventory_path.write_text("""apiVersion: operations.re8ch.com/v1alpha1
kind: InfrastructureTargetList
items:
  - metadata: {name: domain-ex}
    spec: {transport: ssh, address: domain-ex.invalid, credentialRef: test-node-ssh, capabilities: [k3s-worker]}
""")
    reference = "credential://postgres/ledger/ledger_pgrst/0123456789abcdef0123"
    password = "q" * 64
    source = {
        "metadata": {"labels": {
            "credentials.re8ch.com/provider": "postgresql",
            "credentials.re8ch.com/database": "ledger",
            "credentials.re8ch.com/role": "ledger_pgrst",
            "credentials.re8ch.com/projection": "domain-ex-postgrest-ledger-api",
            "credentials.re8ch.com/state": "database-updated",
        }},
        "data": {"password": base64.b64encode(password.encode()).decode()},
    }
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if "kubectl" in argv[0]:
            return completed(json.dumps(source))
        return subprocess.CompletedProcess([], 1, '{"status":"incomplete","stage":"http"}', "")

    service = CloudPlatform(Inventory([inventory_path]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    preview = service.project_ledger_postgrest_credential(reference)
    for _ in range(2):
        with pytest.raises(OperationError) as caught:
            service.project_ledger_postgrest_credential(
                reference, apply=True, plan_hash=preview["planHash"])
        assert caught.value.code == "LEDGER_POSTGREST_RECOVERY_INCOMPLETE"
        assert password not in str(caught.value)
    ssh_inputs = [kwargs["input"] for argv, kwargs in calls if argv[0] == "ssh"]
    assert ssh_inputs == [password + "\n", password + "\n"]


def test_ledger_postgrest_projection_rejects_unready_broker_state(tmp_path):
    import base64

    reference = "credential://postgres/ledger/ledger_pgrst/0123456789abcdef0123"
    source = {
        "metadata": {"labels": {
            "credentials.re8ch.com/provider": "postgresql",
            "credentials.re8ch.com/database": "ledger",
            "credentials.re8ch.com/role": "ledger_pgrst",
            "credentials.re8ch.com/projection": "domain-ex-postgrest-ledger-api",
            "credentials.re8ch.com/state": "pending",
        }},
        "data": {"password": base64.b64encode(("q" * 64).encode()).decode()},
    }
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return completed(json.dumps(source))

    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    preview = service.project_ledger_postgrest_credential(reference)
    with pytest.raises(OperationError) as caught:
        service.project_ledger_postgrest_credential(
            reference, apply=True, plan_hash=preview["planHash"])
    assert caught.value.code == "CREDENTIAL_INVALID"
    assert len(calls) == 1


def test_ledger_postgrest_projection_rejects_state_overrides_and_stale_plan(tmp_path):
    import importlib.util
    from runtime import Identity

    spec = importlib.util.spec_from_file_location(
        "cloud_platform_server_ledger_test", ROOT / "operations/cloud-platform/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(), kubeconfig="x", ssh_config="y")
    admin = Identity("operator", (server.ADMIN_GROUP,))
    reference = "credential://postgres/ledger/ledger_pgrst/0123456789abcdef0123"
    with pytest.raises(OperationError) as caught:
        server.dispatch(service, "credentials.ledger-postgrest.project", {
            "credentialRef": reference, "host": "other",
        }, admin)
    assert caught.value.code == "INVALID_ARGUMENT"
    with pytest.raises(OperationError) as caught:
        service.project_ledger_postgrest_credential(
            reference, apply=True, plan_hash="0" * 64)
    assert caught.value.code == "PLAN_HASH_REQUIRED"


def test_ledger_postgrest_host_helper_atomic_contract_and_pgrst002(monkeypatch, tmp_path):
    """Keep the host helper in the Cloud Platform release test selection."""
    import importlib.util
    import stat

    spec = importlib.util.spec_from_file_location(
        "ledger_postgrest_project_release_test",
        ROOT / "operations/host-ops/ledger-postgrest-project.py",
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    config = """db-uri = "postgres://ledger_pgrst:old@10.181.22.128:5432/ledger"
db-schemas = "api"
db-anon-role = "web_anon"
jwt-secret = "preserve-me"
server-host = "10.181.22.186"
server-port = 3014
"""
    path = tmp_path / "ledger-api.conf"
    path.write_text(config)
    path.chmod(0o640)
    helper.atomic_install(path, helper.render_config(config, "p" * 64))
    assert 'ledger_pgrst:' + "p" * 64 + '@10.250.0.128:5432/ledger' in path.read_text()
    assert 'jwt-secret = "preserve-me"' in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o640

    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, limit):
            return b'{"code":"PGRST002"}'

    monkeypatch.setattr(helper.urllib.request, "urlopen", lambda *args, **kwargs: Response())
    with pytest.raises(helper.ProjectionError, match="http"):
        helper.verify_http()


@pytest.mark.parametrize("service,namespace,target", [
    ("harbor", "harbor", "harbor-pg-identity-oauth"),
    ("grafana", "observability-system", "grafana-pg-identity-oauth"),
    ("rendering", "comfy-agent", "agent-rendering-openoauth"),
    ("cloud-disk", "cloud-disk", "cloud-disk-pg-identity-oauth"),
])
def test_platform_openoauth_projection_has_fixed_service_target(service, namespace, target):
    client_id = "123e4567-e89b-42d3-a456-426614174000"
    reference = f"credential://open-oauth/re8ch/{client_id}"
    source = {"metadata": {"labels": {
        "credentials.re8ch.com/provider": "open-oauth",
        "credentials.re8ch.com/tenant": "re8ch",
        "credentials.re8ch.com/projection": target,
    }}, "data": {"client-id": "Y2xpZW50", "client-secret": "c2VjcmV0"}}

    def run(argv, **kwargs):
        if "get" in argv:
            assert f"oauth-{service}-{client_id}" in argv
            return completed(json.dumps(source))
        manifest = json.loads(kwargs["input"])
        assert manifest["metadata"]["name"] == target
        assert manifest["metadata"]["namespace"] == namespace
        assert f"--field-manager=re8ch-release/{service}-openoauth-credential" in argv
        return completed("applied")

    platform = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    preview = platform.project_platform_openoauth_credential(reference, service)
    applied = platform.project_platform_openoauth_credential(reference, service, apply=True, plan_hash=preview["planHash"])
    assert applied["applied"] is True and "client-secret" not in json.dumps(applied)


def test_harbor_openoauth_reconcile_is_fixed_and_verified(monkeypatch):
    import base64
    import io
    import urllib.request

    secrets = {
        "harbor-core-env": {"HARBOR_ADMIN_PASSWORD": base64.b64encode(b"admin-password").decode()},
        "harbor-pg-identity-oauth": {
            "client-id": base64.b64encode(b"client-id").decode(),
            "client-secret": base64.b64encode(b"client-secret").decode(),
        },
    }

    def run(argv, **_kwargs):
        name = argv[argv.index("secret") + 1]
        return completed(json.dumps({"data": secrets[name]}))

    requests = []

    class Response(io.BytesIO):
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            self.close()

    def urlopen(request, timeout):
        assert timeout == 30
        requests.append(request)
        if request.get_method() == "PUT":
            body = json.loads(request.data)
            assert body["auth_mode"] == "oidc_auth"
            assert body["oidc_endpoint"] == "https://db-rw.re8ch.com/auth/v1"
            assert body["oidc_client_id"] == "client-id"
            assert body["oidc_client_secret"] == "client-secret"
            return Response(b"")
        observed = {key: {"value": value} for key, value in {
            "auth_mode": "oidc_auth", "primary_auth_mode": True, "oidc_name": "RE8CH User Hub",
            "oidc_endpoint": "https://db-rw.re8ch.com/auth/v1", "oidc_client_id": "client-id",
            "oidc_scope": "openid,profile,email,offline_access", "oidc_user_claim": "email",
            "oidc_verify_cert": True, "oidc_auto_onboard": True,
        }.items()}
        return Response(json.dumps(observed).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    platform = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    preview = platform.reconcile_harbor_openoauth()
    assert preview["plan"]["localRecoveryPath"].endswith("/account/sign-in")
    applied = platform.reconcile_harbor_openoauth(apply=True, plan_hash=preview["planHash"])
    assert applied["applied"] is True and applied["verified"] is True
    assert "client-secret" not in json.dumps(applied)
    assert len(requests) == 2


def test_harbor_openoauth_identity_migration_preserves_memberships(monkeypatch):
    import base64
    import io
    import urllib.error
    import urllib.request

    subjects = [f"0000000{i}-0000-4000-8000-00000000000{i}" for i in range(2, 6)]
    bindings = [{"userId": user_id, "subject": subject} for user_id, subject in zip(range(2, 6), subjects)]
    credential_id = "1" * 32
    bindings[0]["credentialRef"] = f"credential://harbor/tenant-ci/{credential_id}"
    issuer = "https://db-rw.re8ch.com/auth/v1"
    state = {"active": 18, "oidc": {}, "mode": "db_auth", "inserts": []}
    fixed_secrets = {
        "harbor-core-env": {"HARBOR_ADMIN_PASSWORD": base64.b64encode(b"admin-password").decode()},
        "harbor-pg-identity-oauth": {
            "client-id": base64.b64encode(b"client-id").decode(),
            "client-secret": base64.b64encode(b"client-secret").decode(),
        },
    }

    def run(argv, **kwargs):
        if "get" in argv and "secret" in argv:
            name = argv[argv.index("secret") + 1]
            if name == "harbor-" + credential_id:
                return completed(json.dumps({
                    "metadata": {"labels": {"credentials.re8ch.com/provider": "harbor",
                                              "credentials.re8ch.com/tenant": "tenant-ci",
                                              "credentials.re8ch.com/type": "human"}},
                    "data": {"username": base64.b64encode(b"user2").decode(),
                             "password": base64.b64encode(b"old-cli-secret").decode()},
                }))
            return completed(json.dumps({"data": fixed_secrets[name]}))
        sql = kwargs["input"]
        if "json_build_object" in sql:
            return completed(json.dumps({"activeNonAdminUsers": state["active"], "projectMemberships": 52,
                                         "nonAdminProjectMemberships": 18, "oidcUsers": len(state["oidc"])}))
        if sql.startswith("SELECT user_id,username"):
            return completed("\n".join(f"{user_id}|user{user_id}" for user_id in range(2, 6)))
        if sql.startswith("SELECT user_id,subiss"):
            return completed("\n".join(f"{user_id}|{subiss}" for user_id, subiss in sorted(state["oidc"].items())))
        if sql.startswith("INSERT INTO oidc_user"):
            state["inserts"].append(sql)
            state["oidc"] = {item["userId"]: item["subject"] + issuer for item in bindings}
            return completed("")
        if sql.startswith("SELECT string_agg"):
            return completed(",".join(str(user_id) for user_id in range(2, 20)))
        if sql.startswith("UPDATE harbor_user SET deleted=true"):
            state["active"] = 0
            return completed("")
        if sql.startswith("UPDATE harbor_user SET deleted=false"):
            state["active"] = 18
            return completed("")
        if sql.startswith("DELETE FROM oidc_user"):
            state["oidc"] = {}
            return completed("")
        raise AssertionError(sql)

    class Response(io.BytesIO):
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            self.close()

    def urlopen(request, timeout):
        assert timeout == 30
        if request.get_method() == "PUT":
            state["mode"] = json.loads(request.data)["auth_mode"]
            return Response(b"")
        observed = {key: {"value": value} for key, value in {
            "auth_mode": state["mode"], "primary_auth_mode": True, "oidc_name": "RE8CH User Hub",
            "oidc_endpoint": issuer, "oidc_client_id": "client-id",
            "oidc_scope": "openid,profile,email,offline_access", "oidc_user_claim": "email",
            "oidc_verify_cert": True, "oidc_auto_onboard": True,
        }.items()}
        return Response(json.dumps(observed).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    platform = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    preview = platform.migrate_harbor_openoauth_identities(bindings)
    assert preview["plan"]["membershipMutation"] is False
    assert preview["plan"]["preservedUnboundUsers"] == 14
    applied = platform.migrate_harbor_openoauth_identities(bindings, apply=True, plan_hash=preview["planHash"])
    assert applied == {**preview, "applied": True, "verified": True,
                       "activeNonAdminUsers": 18, "oidcUsers": 4, "projectMemberships": 52}
    assert state["mode"] == "oidc_auth" and state["active"] == 18 and len(state["oidc"]) == 4
    assert base64.b64encode(b"old-cli-secret").decode() in state["inserts"][0]
    assert "old-cli-secret" not in json.dumps(applied)

    state.update(active=18, oidc={}, mode="db_auth", inserts=[])

    def failing_urlopen(request, timeout):
        assert timeout == 30 and request.get_method() == "PUT"
        mode = json.loads(request.data)["auth_mode"]
        if mode == "oidc_auth":
            raise urllib.error.URLError("synthetic failure")
        state["mode"] = mode
        return Response(b"")

    monkeypatch.setattr(urllib.request, "urlopen", failing_urlopen)
    rollback_preview = platform.migrate_harbor_openoauth_identities(bindings)
    with pytest.raises(OperationError) as caught:
        platform.migrate_harbor_openoauth_identities(
            bindings, apply=True, plan_hash=rollback_preview["planHash"])
    assert caught.value.code == "HARBOR_OAUTH_RECONCILE_FAILED"
    assert state["mode"] == "db_auth" and state["active"] == 18 and state["oidc"] == {}


def test_harbor_openoauth_identity_migration_rejects_non_unique_bindings():
    platform = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(), kubeconfig="x", ssh_config="y")
    subject = "00000002-0000-4000-8000-000000000002"
    with pytest.raises(OperationError, match="one-to-one"):
        platform.migrate_harbor_openoauth_identities([
            {"userId": user_id, "subject": subject} for user_id in range(2, 6)
        ])


def authentication_git_authority(monkeypatch, commit_sha):
    reconciler = """apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: re8ch-authentication-config-reconciler
  namespace: kube-system
  labels:
    app.kubernetes.io/name: re8ch-authentication-config-reconciler
    app.kubernetes.io/component: control-plane
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: re8ch-authentication-config-reconciler
  template:
    metadata:
      labels:
        app.kubernetes.io/name: re8ch-authentication-config-reconciler
    spec:
      containers: [{name: reconciler, image: example.invalid/reconciler@sha256:deadbeef}]
"""

    def read(url, *, json_body=False, limit=1_048_576):
        del limit
        if url.endswith("/commits/main"):
            assert json_body
            return {"sha": commit_sha, "commit": {"verification": {"verified": True}}}
        if url.endswith("/dex-dual-issuer-authentication.yaml"):
            return "apiVersion: apiserver.config.k8s.io/v1\nkind: AuthenticationConfiguration\n"
        if url.endswith("/authentication-config-reconciler.yaml"):
            return reconciler
        raise AssertionError(url)

    monkeypatch.setattr(CloudPlatform, "_github_read", staticmethod(read))


def test_authentication_reconcile_plans_with_server_dry_run(monkeypatch):
    commit_sha = "a" * 40
    authentication_git_authority(monkeypatch, commit_sha)
    calls = []
    service = CloudPlatform(
        Inventory([NODE_FIXTURE]),
        OperationRunner(lambda argv, **kwargs: calls.append((argv, kwargs)) or completed("configured")),
        kubeconfig="x",
        ssh_config="y",
    )

    result = service.reconcile_control_plane_authentication_config(commit_sha)

    assert result["applied"] is False
    assert result["restartRequested"] is False
    assert result["offlineNodesTolerated"] is True
    assert len(result["planHash"]) == 64
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert "--dry-run=server" in argv
    assert "restart" not in argv
    assert "kind: ConfigMap" in kwargs["input"]
    assert "kind: DaemonSet" in kwargs["input"]


def test_authentication_reconcile_requires_exact_plan_and_tolerates_offline_nodes(monkeypatch):
    commit_sha = "b" * 40
    authentication_git_authority(monkeypatch, commit_sha)
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if "daemonset" in argv:
            return completed(json.dumps({"status": {
                "desiredNumberScheduled": 3,
                "currentNumberScheduled": 2,
                "numberReady": 2,
                "numberAvailable": 2,
                "numberUnavailable": 1,
            }}))
        if "--raw=/livez" in argv:
            return completed("ok")
        return completed("configured")

    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    plan = service.reconcile_control_plane_authentication_config(commit_sha)
    calls.clear()
    with pytest.raises(OperationError) as caught:
        service.reconcile_control_plane_authentication_config(commit_sha, apply=True, plan_hash="0" * 64)
    assert caught.value.code == "PLAN_HASH_MISMATCH"
    assert not calls

    result = service.reconcile_control_plane_authentication_config(commit_sha, apply=True, plan_hash=plan["planHash"])

    assert result["applied"] is True
    assert result["apiLive"] is True
    assert result["daemonSet"]["numberUnavailable"] == 1
    assert result["offlineNodesTolerated"] is True
    assert all("restart" not in argv for argv, _ in calls)
    assert "--dry-run=server" not in calls[0][0]


def test_authentication_reconcile_rejects_unverified_main(monkeypatch):
    commit_sha = "c" * 40
    monkeypatch.setattr(CloudPlatform, "_github_read", staticmethod(
        lambda *_args, **_kwargs: {"sha": commit_sha, "commit": {"verification": {"verified": False}}}
    ))
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(), kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError) as caught:
        service.reconcile_control_plane_authentication_config(commit_sha)
    assert caught.value.code == "UNREVIEWED_REVISION"


def test_authentication_reconcile_tool_is_admin_only_and_bounded(monkeypatch):
    import importlib.util
    from runtime import Identity

    commit_sha = "d" * 40
    authentication_git_authority(monkeypatch, commit_sha)
    spec = importlib.util.spec_from_file_location("cloud_platform_server_auth_reconcile_test", ROOT / "operations/cloud-platform/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(lambda *a, **kw: completed("configured")), kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError) as caught:
        server.dispatch(service, "reconcile_control_plane_authentication_config", {"commitSha": commit_sha}, Identity("reader", ()))
    assert caught.value.code == "AUTHORIZATION_DENIED"
    admin = Identity("operator", (server.ADMIN_GROUP,))
    with pytest.raises(OperationError) as caught:
        server.dispatch(service, "reconcile_control_plane_authentication_config", {"commitSha": commit_sha, "namespace": "default"}, admin)
    assert caught.value.code == "INVALID_ARGUMENT"
    assert server.dispatch(service, "reconcile_control_plane_authentication_config", {"commitSha": commit_sha}, admin)["applied"] is False


def test_reviewed_endpoint_override_preserves_kubeconfig_for_all_native_commands(monkeypatch):
    from plugin_http_transport import kubectl_prefix
    monkeypatch.setenv("KUBERNETES_SERVER_OVERRIDE", "https://192.0.2.10:6443")
    calls = []
    service = CloudPlatform(Inventory([NODE_FIXTURE]),
                            OperationRunner(lambda argv, **kwargs: calls.append(argv) or completed()),
                            kubeconfig="credential-authority", ssh_config="y")
    service.kubectl_exec(["get", "nodes"])
    service._kubectl(["get", "pods"])
    expected = ["kubectl", "--kubeconfig", "credential-authority", "--server", "https://192.0.2.10:6443"]
    assert kubectl_prefix("credential-authority") == expected
    assert all(argv[:len(expected)] == expected for argv in calls)
    monkeypatch.delenv("KUBERNETES_SERVER_OVERRIDE")
    assert kubectl_prefix("credential-authority") == ["kubectl", "--kubeconfig", "credential-authority"]


@pytest.mark.parametrize("endpoint", ["http://192.0.2.10", "https://user:password@example.test", "https://example.test/apis", "https://example.test?token=x", "https://example.test#x"])
def test_endpoint_override_rejects_credentials_and_non_origin_urls(monkeypatch, endpoint):
    from plugin_http_transport import kubectl_prefix
    monkeypatch.setenv("KUBERNETES_SERVER_OVERRIDE", endpoint)
    with pytest.raises(OperationError):
        kubectl_prefix("credential-authority")


def test_current_cli_registration_role_does_not_expand_legacy_typed_api_takeover():
    from runtime import reviewed_role_takeover_policy
    manifest=yaml.safe_load((ROOT/'operations/releases/platform-root-seed/identity-access-supabase-identity-executor-access.yaml').read_text())
    assert reviewed_role_takeover_policy(manifest,'re8ch') is None


def test_platform_root_access_uses_fixed_reviewed_profile_digest_and_plan(monkeypatch):
    calls = []
    source = (ROOT / "operations/releases/platform-root-seed/release-transaction-journal-bootstrap.yaml").read_text()
    role = next(item for item in yaml.safe_load_all(source)
                if item and item.get("kind") == "Role" and item["metadata"]["name"] == "main-tenant-runtime-ai-operations")
    digest = "sha256:" + __import__("hashlib").sha256(
        (json.dumps([role], sort_keys=True, separators=(",", ":")) + "\n").encode()).hexdigest()
    contract = yaml.safe_load((
        ROOT / "contracts/releases/platform-root/release-transaction-journal-access.yaml"
    ).read_text())
    assert digest == contract["spec"]["source"]["revision"]

    def github_read(url, **kwargs):
        if url.endswith("/commits/main"):
            return {"sha": "a" * 40, "commit": {"verification": {"verified": True}}}
        return source

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if "get" in argv:
            return completed(json.dumps(role))
        return completed("role.rbac.authorization.k8s.io/main-tenant-runtime-ai-operations")

    monkeypatch.setattr(CloudPlatform, "_github_read", staticmethod(github_read))
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    preview = service.apply_platform_root_access("release-transaction-journal-access", digest)
    assert preview["applied"] is False
    assert "--dry-run=server" in calls[0][0] and "--force-conflicts" in calls[0][0]

    applied = service.apply_platform_root_access(
        "release-transaction-journal-access", digest, apply=True, plan_hash=preview["planHash"])
    assert applied["applied"] is True and applied["readbackVerified"] is True
    assert "--dry-run=server" not in calls[1][0] and "--force-conflicts" in calls[1][0]


def test_platform_root_access_rejects_digest_and_plan_drift(monkeypatch):
    source = (ROOT / "operations/releases/platform-root-seed/release-transaction-journal-bootstrap.yaml").read_text()

    def github_read(url, **kwargs):
        if url.endswith("/commits/main"):
            return {"sha": "b" * 40, "commit": {"verification": {"verified": True}}}
        return source

    monkeypatch.setattr(CloudPlatform, "_github_read", staticmethod(github_read))
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(lambda *args, **kwargs: completed()),
                            kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError) as digest_error:
        service.apply_platform_root_access("release-transaction-journal-access", "sha256:" + "0" * 64)
    assert digest_error.value.code == "DIGEST_MISMATCH"

    role = next(item for item in yaml.safe_load_all(source)
                if item and item.get("kind") == "Role" and item["metadata"]["name"] == "main-tenant-runtime-ai-operations")
    digest = "sha256:" + __import__("hashlib").sha256(
        (json.dumps([role], sort_keys=True, separators=(",", ":")) + "\n").encode()).hexdigest()
    with pytest.raises(OperationError) as plan_error:
        service.apply_platform_root_access(
            "release-transaction-journal-access", digest, apply=True, plan_hash="0" * 64)
    assert plan_error.value.code == "PLAN_HASH_REQUIRED"


def _auth_configmap(managers):
    return json.dumps({"metadata": {
        "uid": "u-1", "resourceVersion": "7",
        "annotations": {"gitops.re8ch.com/revision": "f" * 40},
        "managedFields": [{"manager": m, "operation": op, "fieldsV1": {"f:data": {"f:dex-dual-issuer-authentication.yaml": {}}}}
                          for m, op in managers],
    }, "data": {"dex-dual-issuer-authentication.yaml": "old"}})


def test_authentication_reconcile_displaces_update_owners_with_guarded_cas(monkeypatch):
    commit_sha = "d" * 40
    authentication_git_authority(monkeypatch, commit_sha)
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if "apply" in argv and "kind: ConfigMap" in (kwargs.get("input") or ""):
            return completed("", returncode=1, stderr="Apply failed with 1 conflict: conflict with \"legacy\" using v1")
        if "get" in argv and "configmap" in argv:
            return completed(_auth_configmap([("legacy", "Update")]))
        if "get" in argv:
            return completed("")
        return completed("configured")

    monkeypatch.setattr(CloudPlatform, "_network_owner_read",
                        lambda self, args, body: _auth_configmap([("legacy", "Update")]) if "configmap" in args else "")
    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    result = service.reconcile_control_plane_authentication_config(commit_sha)

    assert result["applied"] is False
    patch_argv = next(argv for argv, _ in calls if "patch" in argv)
    assert "--dry-run=server" in patch_argv and "--force-conflicts" not in patch_argv
    operations = json.loads(patch_argv[patch_argv.index("-p") + 1])
    assert operations[:3] == [
        {"op": "test", "path": "/metadata/uid", "value": "u-1"},
        {"op": "test", "path": "/metadata/resourceVersion", "value": "7"},
        {"op": "test", "path": "/data/dex-dual-issuer-authentication.yaml", "value": "old"},
    ]
    assert {"op": "replace", "path": "/metadata/annotations/gitops.re8ch.com~1revision", "value": commit_sha} in operations
    assert operations[-1]["op"] == "replace" and operations[-1]["value"].startswith("apiVersion: apiserver")
    daemonset_apply = [kwargs.get("input") for argv, kwargs in calls if "apply" in argv][-1]
    assert "kind: DaemonSet" in daemonset_apply and "kind: ConfigMap" not in daemonset_apply


def test_authentication_reconcile_cas_refuses_foreign_apply_owner(monkeypatch):
    commit_sha = "e" * 40
    authentication_git_authority(monkeypatch, commit_sha)

    def run(argv, **kwargs):
        if "apply" in argv:
            return completed("", returncode=1, stderr="conflict")
        if "get" in argv:
            return completed(_auth_configmap([("other-gitops", "Apply")]))
        raise AssertionError(argv)

    service = CloudPlatform(Inventory([NODE_FIXTURE]), OperationRunner(run), kubeconfig="x", ssh_config="y")
    with pytest.raises(OperationError) as caught:
        service.reconcile_control_plane_authentication_config(commit_sha)
    assert caught.value.code == "AUTH_CONFIG_OWNERSHIP_CONFLICT"
