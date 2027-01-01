import base64
import hashlib
import importlib.util
import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
COMPONENT = ROOT / "clusters/re8ch/components/ai-operations"
sys.path.insert(0, str(COMPONENT))
SPEC = importlib.util.spec_from_file_location("tenant_provider_reconciler", COMPONENT / "tenant_provider_reconciler.py")
provider = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(provider)
sys.path.pop(0)
IDENTITY_USER = "11111111-1111-4111-8111-111111111111"


class FakeIdentity:
    def __init__(self):
        self.records = []

    def human_email(self, tenant, identity_user):
        assert (tenant, identity_user) == ("acme", IDENTITY_USER)
        return "admin@acme.example"

    def record(self, instance, access, phase):
        self.records.append((instance["metadata"]["name"], phase, access))


identity = FakeIdentity()


@pytest.fixture(autouse=True)
def legacy_grafana_environment(monkeypatch):
    # Existing contract cases exercise administrator-provided Grafana bindings.
    # Auto provisioning cases explicitly remove this override.
    monkeypatch.setenv("GRAFANA_TENANT_BINDINGS_JSON", "{}")


def test_identity_store_resolves_membership_and_records_only_opaque_config():
    requests = []

    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def read(self): return self.body

    def opener(request, timeout):
        requests.append((request.full_url, json.loads(request.data), request.get_header("Authorization")))
        if request.full_url.endswith("resolve_tenant_service_user"):
            return Response(json.dumps([{"user_id": IDENTITY_USER, "email": "admin@acme.example"}]).encode())
        return Response(b"")

    store = provider.IdentityStore("http://identity.invalid", "service-key", opener)
    assert store.human_email("acme", IDENTITY_USER) == "admin@acme.example"
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "identityUserRef": IDENTITY_USER}, "pull")
    store.record(value, {"project": "acme", "humanLogin": "acme", "humanCredentialRef": "credential://harbor/acme/" + "a" * 32}, "Ready")
    assert requests[1][1]["p_identity_user_id"] == IDENTITY_USER
    assert requests[1][1]["p_credential_ref"].startswith("credential://harbor/acme/")
    assert "humanCredentialRef" not in requests[1][1]["p_observed_config"]
    assert all(header == "Bearer service-key" for _, _, header in requests)


def test_oauth_web_identity_is_an_opaque_pg_identity_reference():
    value = provider.oauth_web_identity(IDENTITY_USER, "admin@acme.example")
    assert value == {
        "authentication": "oauth",
        "issuer": "https://db-rw.re8ch.com/auth/v1",
        "subjectRef": f"identity://pg-identity/{IDENTITY_USER}",
        "email": "admin@acme.example",
        "state": "Declared",
        "runtimeVerified": False,
    }
    assert "token" not in json.dumps(value).lower()
    with pytest.raises(PermissionError, match="reference is invalid"):
        provider.oauth_web_identity("not-a-uuid", "admin@acme.example")


def test_github_governance_reconcile_publishes_only_opaque_admin_binding():
    class AdminKube(FakeKube):
        def patch_status(self, plural, name, status, namespace):
            assert plural == "tenantserviceinstances" and namespace == "tenant-infrastructure"
            self.status = status

    kube = AdminKube("integration.github.enterprise-governance.v1")
    value = {
        "metadata": {"name": "github-enterprise-governance", "namespace": "tenant-infrastructure",
                     "uid": "github-governance-uid", "generation": 1,
                     "labels": {"tenancy.re8ch.com/tenant": "admin"}},
        "spec": {"tenantRef": "admin", "serviceClass": "integration.github.enterprise-governance.v1",
                 "plan": "managed-governance", "lifecycle": "Requested", "parameters": {}},
        "status": {},
    }
    provider.reconcile_instance(kube, value)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"]["accessRef"] == "capability://github-enterprise-governance/admin/default"
    assert kube.status["access"]["credentialMaterialReturned"] is False
    serialized = json.dumps(kube.status).lower()
    assert "privatekey" not in serialized and "token" not in serialized and "secret" not in serialized


def test_ssh_broker_reconcile_publishes_only_opaque_admin_binding():
    class AdminKube(FakeKube):
        def patch_status(self, plural, name, status, namespace):
            assert plural == "tenantserviceinstances" and namespace == "tenant-infrastructure"
            self.status = status

    kube = AdminKube("infrastructure.ssh-broker.v1")
    value = {
        "metadata": {"name": "ssh-broker", "namespace": "tenant-infrastructure",
                     "uid": "ssh-broker-uid", "generation": 1,
                     "labels": {"tenancy.re8ch.com/tenant": "admin"}},
        "spec": {"tenantRef": "admin", "serviceClass": "infrastructure.ssh-broker.v1",
                 "plan": "admin-managed", "lifecycle": "Requested", "parameters": {}},
        "status": {},
    }
    provider.reconcile_instance(kube, value)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"] == {
        "accessRef": "capability://ssh-broker/admin/default",
        "runtimeRef": "service://ai-operations/re8ch-ssh-broker",
        "credentialMaterialReturned": False,
    }
    serialized = json.dumps(kube.status).lower()
    assert "privatekey" not in serialized and "token" not in serialized and "secret" not in serialized


def test_exact_postgresql_owner_adopts_official_supabase_mcp():
    class AdminKube(FakeKube):
        def get(self, plural, name, namespace=None, api=None):
            if plural == "services":
                assert (name, namespace) == ("supabase-identity-studio", "supabase-identity")
                return {"spec": {"clusterIP": "10.43.0.10"}}
            return super().get(plural, name, namespace, api)

        def patch_status(self, plural, name, status, namespace):
            assert plural == "tenantserviceinstances" and namespace == "tenant-infrastructure"
            self.status = status

    kube = AdminKube("database.postgresql.shared.v1")
    value = {
        "metadata": {"name": "pg-identity", "namespace": "tenant-infrastructure",
                     "uid": "pg-identity-uid", "generation": 1,
                     "labels": {"tenancy.re8ch.com/tenant": "admin"}},
        "spec": {"tenantRef": "admin", "serviceClass": "database.postgresql.shared.v1",
                 "plan": "standard", "lifecycle": "Requested", "parameters": {}},
        "status": {},
    }
    provider.reconcile_instance(kube, value)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"] == {
        "accessRef": "capability://supabase-mcp/admin/pg-identity",
        "mcpRef": "http://supabase-identity-studio.supabase-identity.svc.cluster.local:3000/api/mcp",
        "credentialMaterialReturned": False,
    }


def test_re8ch_pg_authority_adopts_official_supabase_mcp():
    class Re8chKube(FakeKube):
        def get(self, plural, name, namespace=None, api=None):
            if plural == "services":
                assert (name, namespace) == ("supabase-studio", "supabase-pg-re8ch")
                return {"spec": {"clusterIP": "10.43.0.11"}}
            return super().get(plural, name, namespace, api)

        def patch_status(self, plural, name, status, namespace):
            assert plural == "tenantserviceinstances" and namespace == "re8ch-default"
            self.status = status

    kube = Re8chKube("database.postgresql.shared.v1")
    value = {
        "metadata": {"name": "pg-re8ch", "namespace": "re8ch-default", "uid": "pg-re8ch-uid",
                     "generation": 1, "labels": {"tenancy.re8ch.com/tenant": "re8ch"}},
        "spec": {"tenantRef": "re8ch", "serviceClass": "database.postgresql.shared.v1",
                 "plan": "standard", "lifecycle": "Requested", "parameters": {}},
        "status": {},
    }
    provider.reconcile_instance(kube, value)
    assert kube.status["access"] == {
        "accessRef": "capability://supabase-mcp/re8ch/pg-re8ch",
        "mcpRef": "http://supabase-studio.supabase-pg-re8ch.svc.cluster.local:3000/api/mcp",
        "credentialMaterialReturned": False,
    }


def test_postgresql_adoption_rejects_cross_organization_authority_names():
    for tenant, name in (("admin", "pg-re8ch"), ("re8ch", "pg-identity"), ("re8ch", "pg-billing")):
        kube = FakeKube("database.postgresql.shared.v1")
        value = {
            "metadata": {"name": name, "namespace": "tenant-infrastructure", "uid": "uid", "generation": 1,
                         "labels": {"tenancy.re8ch.com/tenant": tenant}},
            "spec": {"tenantRef": tenant, "serviceClass": "database.postgresql.shared.v1",
                     "plan": "standard", "lifecycle": "Requested", "parameters": {}},
            "status": {},
        }
        provider.reconcile_instance(kube, value)
        assert kube.status is None


def test_litellm_reconcile_stores_key_and_publishes_only_opaque_reference(monkeypatch):
    class FakeLiteLLM:
        def __init__(self):
            self.teams = []
            self.generated = []
            self.blocked = []
        def verify_key_models(self, key, models): assert key == "sk-opaque-provider-material"
        def ensure_team(self, team_id, tenant, models, tpm_limit):
            self.teams.append((team_id, tenant, models, tpm_limit))
        def generate_key(self, team_id, tenant, models, token_budget, concurrency, expires_at):
            self.generated.append((team_id, tenant, models, token_budget, concurrency, expires_at))
            return "sk-opaque-provider-material"
        def block_key(self, key): self.blocked.append(key)

    now = provider.datetime.now(provider.timezone.utc)
    value = instance("ai.model-gateway.v1", {
        "models": ["deepseek-v4-flash"], "tokenBudget": 50000, "concurrency": 2,
        "expiresAt": now.replace(year=now.year + 1).isoformat().replace("+00:00", "Z"),
    }, "budgeted")
    kube = FakeKube("ai.model-gateway.v1")
    client = FakeLiteLLM()
    monkeypatch.setattr(provider.control, "provider_service_spec", lambda *_args: value["spec"]["parameters"])
    provider.reconcile_instance(kube, value, litellm_factory=lambda _kube: client)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"]["accessRef"].startswith("credential://litellm/acme/")
    serialized = json.dumps(kube.status)
    assert "sk-opaque-provider-material" not in serialized
    assert kube.status["access"]["credentialMaterialReturned"] is False
    stored = next(secret for (namespace, _), secret in kube.secrets.items() if namespace == "credential-broker")
    assert base64.b64decode(stored["data"]["key"]).decode() == "sk-opaque-provider-material"

    value["status"] = kube.status
    value["spec"]["lifecycle"] = "Suspended"
    provider.reconcile_instance(kube, value, litellm_factory=lambda _kube: client)
    assert client.blocked == ["sk-opaque-provider-material"]
    assert kube.status["phase"] == "Suspended"
    assert not any(namespace == "credential-broker" for namespace, _ in kube.secrets)

    value["status"] = kube.status
    value["spec"]["lifecycle"] = "Requested"
    provider.reconcile_instance(kube, value, litellm_factory=lambda _kube: client)
    assert len(client.generated) == 2
    assert kube.status["phase"] == "Ready"


def test_stalwart_reconcile_custodies_rotates_and_revokes_native_app_password(monkeypatch):
    class FakeStalwart:
        def __init__(self):
            self.calls, self.created, self.destroyed = [], [], []
            self.native = {}
        def ensure_oidc_user(self, email, description, quota_bytes):
            self.calls.append((email, description, quota_bytes))
            return "native-account-42"
        def create_app_password(self, account_id, description, expires_at, permissions):
            credential_id = f"app-id-{len(self.created) + 1}"
            password = f"app_secret_{len(self.created) + 1}"
            self.created.append((account_id, description, expires_at, credential_id))
            self.native[credential_id] = {
                "id": credential_id, "description": description, "expiresAt": expires_at,
                "permissions": {"@type": "Replace", "permissions": permissions},
            }
            return credential_id, password
        def app_password(self, account_id, credential_id):
            assert account_id == "native-account-42"
            return self.native.get(credential_id)
        def app_passwords(self, account_id):
            assert account_id == "native-account-42"
            return list(self.native.values())
        def destroy_app_password(self, account_id, credential_id):
            assert account_id == "native-account-42"
            self.destroyed.append(credential_id)
            self.native.pop(credential_id, None)

    value = instance("collaboration.stalwart.v1", {
        "identityUserRef": IDENTITY_USER, "storageGiB": 5, "retentionClass": "standard",
    }, "member")
    kube = FakeKube("collaboration.stalwart.v1")
    client = FakeStalwart()
    local_identity = FakeIdentity()
    monkeypatch.setattr(provider.control, "provider_service_spec", lambda *_args: value["spec"]["parameters"])
    provider.reconcile_instance(kube, value, identity_factory=lambda: local_identity,
                                stalwart_factory=lambda _kube: client)
    assert kube.status["phase"] == "AuthorizationRequired"
    assert kube.status["access"]["accessRef"].startswith("account://stalwart/acme/")
    assert kube.status["access"]["authorizationState"] == "WorkloadBindingRequired"
    assert kube.status["access"]["providerCredentialRef"].startswith("credential://stalwart/acme/")
    assert kube.status["access"]["credentialMaterialReturned"] is False
    assert client.calls == [("admin@acme.example", "RE8CH acme organization member", 5 * 1024 ** 3)]
    assert len(client.created) == 1
    secret = next(secret for (namespace, _), secret in kube.secrets.items() if namespace == "credential-broker")
    material = {key: base64.b64decode(item).decode() for key, item in secret["data"].items()}
    assert material["password"] == "app_secret_1"
    assert material["credentialType"] == "stalwart-app-password-v1"
    assert material["subject"] == IDENTITY_USER
    assert material["accountID"] == "native-account-42"
    assert "app_secret_1" not in json.dumps(kube.status)
    assert local_identity.records[0][1] == "AuthorizationRequired"

    value["status"] = kube.status
    provider.reconcile_instance(kube, value, identity_factory=lambda: local_identity,
                                stalwart_factory=lambda _kube: client)
    assert len(client.created) == 1
    assert client.destroyed == []

    secret["data"]["expiresAt"] = base64.b64encode(b"2020-01-01T00:00:00Z").decode()
    provider.reconcile_instance(kube, value, identity_factory=lambda: local_identity,
                                stalwart_factory=lambda _kube: client)
    assert len(client.created) == 2
    assert client.destroyed == ["app-id-1"]
    assert base64.b64decode(secret["data"]["password"]).decode() == "app_secret_2"

    client.native.clear()
    provider.reconcile_instance(kube, value, identity_factory=lambda: local_identity,
                                stalwart_factory=lambda _kube: client)
    assert len(client.created) == 3
    assert client.destroyed == ["app-id-1", "app-id-2"]
    assert base64.b64decode(secret["data"]["password"]).decode() == "app_secret_3"

    value["status"] = kube.status
    value["spec"]["lifecycle"] = "Suspended"
    provider.reconcile_instance(kube, value, identity_factory=lambda: local_identity,
                                stalwart_factory=lambda _kube: client)
    assert client.destroyed == ["app-id-1", "app-id-2", "app-id-3"]
    assert kube.status["phase"] == "Suspended"
    assert not kube.secrets


def test_stalwart_app_password_persistence_failure_revokes_untracked_native_credential(monkeypatch):
    class RejectingKube(FakeKube):
        def create(self, plural, value, namespace=None, api=None):
            raise urllib.error.HTTPError("https://kubernetes.invalid", 500, "failed", {}, None)

    class FakeStalwart:
        def __init__(self): self.destroyed = []
        def ensure_oidc_user(self, *_args): return "native-account-42"
        def create_app_password(self, *_args): return "native-app-id", "app_secret"
        def app_passwords(self, *_args): return []
        def destroy_app_password(self, account_id, credential_id):
            self.destroyed.append((account_id, credential_id))

    value = instance("collaboration.stalwart.v1", {
        "identityUserRef": IDENTITY_USER, "storageGiB": 5, "retentionClass": "standard",
    }, "member")
    kube, client = RejectingKube("collaboration.stalwart.v1"), FakeStalwart()
    monkeypatch.setattr(provider.control, "provider_service_spec", lambda *_args: value["spec"]["parameters"])
    with pytest.raises(urllib.error.HTTPError):
        provider.reconcile_instance(kube, value, identity_factory=lambda: FakeIdentity(),
                                    stalwart_factory=lambda _kube: client)
    assert client.destroyed == [("native-account-42", "native-app-id")]
    assert kube.status is None


def test_stalwart_app_password_rotation_recovers_after_predecessor_revoke_failure():
    class FakeStalwart:
        def __init__(self):
            self.created = 0
            self.fail_revoke = True
            self.native = {}
        def create_app_password(self, _account_id, description, expires_at, permissions):
            self.created += 1
            credential_id = f"native-{self.created}"
            self.native[credential_id] = {
                "id": credential_id, "description": description, "expiresAt": expires_at,
                "permissions": {"@type": "Replace", "permissions": permissions},
            }
            return credential_id, f"app_secret_{self.created}"
        def app_password(self, _account_id, credential_id): return self.native.get(credential_id)
        def app_passwords(self, _account_id): return list(self.native.values())
        def destroy_app_password(self, _account_id, credential_id):
            if credential_id == "native-1" and self.fail_revoke:
                self.fail_revoke = False
                raise RuntimeError("bounded provider revoke failed")
            self.native.pop(credential_id, None)

    value = instance("collaboration.stalwart.v1", {
        "identityUserRef": IDENTITY_USER, "storageGiB": 5, "retentionClass": "standard",
    }, "member")
    kube, client = FakeKube("collaboration.stalwart.v1"), FakeStalwart()
    provider.reconcile_stalwart_credential(kube, value, client, "admin@acme.example", "native-account-42")
    secret = next(iter(kube.secrets.values()))
    secret["data"]["expiresAt"] = base64.b64encode(b"2020-01-01T00:00:00Z").decode()
    with pytest.raises(RuntimeError, match="bounded provider revoke failed"):
        provider.reconcile_stalwart_credential(kube, value, client, "admin@acme.example", "native-account-42")
    material = {key: base64.b64decode(item).decode() for key, item in secret["data"].items()}
    assert material["providerCredentialID"] == "native-2"
    assert material["predecessorCredentialID"] == "native-1"

    provider.reconcile_stalwart_credential(kube, value, client, "admin@acme.example", "native-account-42")
    material = {key: base64.b64decode(item).decode() for key, item in secret["data"].items()}
    assert material["predecessorCredentialID"] == ""
    assert client.created == 2
    assert "native-1" not in client.native


def test_stalwart_app_password_rejects_broker_ownership_drift():
    value = instance("collaboration.stalwart.v1", {
        "identityUserRef": IDENTITY_USER, "storageGiB": 5, "retentionClass": "standard",
    }, "member")
    kube = FakeKube("collaboration.stalwart.v1")
    name, _ = provider.stalwart_credential_name(value)
    kube.secrets[("credential-broker", name)] = {"metadata": {"labels": {
        "credentials.re8ch.com/provider": "stalwart",
        "credentials.re8ch.com/tenant": "other",
        "credentials.re8ch.com/subject": hashlib.sha256(IDENTITY_USER.encode()).hexdigest()[:32],
        "credentials.re8ch.com/type": "app-password-source",
    }}, "data": {}}

    class UnexpectedProviderCall:
        def app_password(self, *_args): raise AssertionError("ownership drift reached provider")

    with pytest.raises(PermissionError, match="ownership does not match"):
        provider.reconcile_stalwart_credential(kube, value, UnexpectedProviderCall(),
                                               "admin@acme.example", "native-account-42")


def test_stalwart_jmap_app_password_contract_and_secret_redaction(monkeypatch):
    requests = []
    responses = [
        {"apiUrl": "https://id.re8ch.com/jmap/"},
        {"methodResponses": [["x:AppPassword/set", {"created": {"workload": {"id": "native-id", "secret": "app_once"}}}, "re8ch"]]},
        {"methodResponses": [["x:AppPassword/get", {"list": [{"id": "native-id"}]}, "re8ch"]]},
        {"methodResponses": [["x:AppPassword/query", {"ids": ["native-id"], "total": 1}, "re8ch"]]},
        {"methodResponses": [["x:AppPassword/get", {"list": [{"id": "native-id", "description": "workload"}]}, "re8ch"]]},
        {"methodResponses": [["x:AppPassword/set", {"destroyed": ["native-id"]}, "re8ch"]]},
    ]

    class Response:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def read(self): return json.dumps(self.value).encode()

    def opener(request, timeout):
        requests.append((request, json.loads(request.data) if request.data else None))
        return Response(responses.pop(0))

    client = provider.StalwartAdmin("recovery-user", "recovery-password", opener=opener)
    credential_id, password = client.create_app_password("account-1", "workload", "2099-01-01T00:00:00Z")
    assert (credential_id, password) == ("native-id", "app_once")
    assert client.app_password("account-1", credential_id) == {"id": "native-id"}
    assert client.app_passwords("account-1") == [{"id": "native-id", "description": "workload"}]
    client.destroy_app_password("account-1", credential_id)
    assert requests[0][0].method == "GET"
    assert requests[0][0].full_url == "https://id.re8ch.com/.well-known/jmap"
    assert requests[1][0].method == "POST"
    assert requests[1][0].full_url == "https://id.re8ch.com/jmap/"
    create = requests[1][1]["methodCalls"][0]
    assert create[0] == "x:AppPassword/set" and create[1]["accountId"] == "account-1"
    credential = create[1]["create"]["workload"]
    assert credential["permissions"] == {"@type": "Replace", "permissions": provider.STALWART_APP_PASSWORD_PERMISSIONS}
    assert requests[0][0].get_header("Authorization").startswith("Basic ")
    assert requests[1][0].get_header("Authorization").startswith("Basic ")
    assert "app_once" not in json.dumps(requests[1][1])

    class Failure:
        def __call__(self, *_args, **_kwargs):
            raise urllib.error.HTTPError("https://mail.invalid", 403, "app_once", {}, None)

    client.opener = Failure()
    with pytest.raises(RuntimeError) as exc:
        client.app_password("account-1", credential_id)
    assert "app_once" not in str(exc.value)


def test_stalwart_jmap_rejects_foreign_discovered_api_before_post():
    requests = []

    class Response:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def read(self): return json.dumps({"apiUrl": "https://attacker.invalid/jmap/"}).encode()

    def opener(request, timeout):
        requests.append(request)
        return Response()

    client = provider.StalwartAdmin("recovery-user", "recovery-password", opener=opener)
    with pytest.raises(RuntimeError, match="foreign API origin"):
        client.app_passwords("target-account")
    assert len(requests) == 1 and requests[0].method == "GET"


def test_stalwart_jmap_not_created_is_sanitized_and_targets_account():
    requests = []
    responses = [
        {"apiUrl": "https://id.re8ch.com/jmap/"},
        {"methodResponses": [["x:AppPassword/set", {"notCreated": {"workload": {
            "type": "forbidden", "description": "app_leaked-secret",
        }}}, "re8ch"]]},
    ]

    class Response:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def read(self): return json.dumps(self.value).encode()

    def opener(request, timeout):
        requests.append((request, json.loads(request.data) if request.data else None))
        return Response(responses.pop(0))

    client = provider.StalwartAdmin("recovery-user", "recovery-password", opener=opener)
    with pytest.raises(RuntimeError) as exc:
        client.create_app_password("target-account", "workload", "2099-01-01T00:00:00Z")
    assert "forbidden" in str(exc.value)
    assert "app_leaked-secret" not in str(exc.value)
    arguments = requests[1][1]["methodCalls"][0][1]
    assert arguments["accountId"] == "target-account"


def test_stalwart_jmap_malformed_created_secret_is_compensated():
    requests = []
    responses = [
        {"apiUrl": "https://id.re8ch.com/jmap/"},
        {"methodResponses": [["x:AppPassword/set", {"created": {"workload": {
            "id": "native-id", "secret": "malformed",
        }}}, "re8ch"]]},
        {"methodResponses": [["x:AppPassword/set", {"destroyed": ["native-id"]}, "re8ch"]]},
    ]

    class Response:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def read(self): return json.dumps(self.value).encode()

    def opener(request, timeout):
        requests.append((request, json.loads(request.data) if request.data else None))
        return Response(responses.pop(0))

    client = provider.StalwartAdmin("recovery-user", "recovery-password", opener=opener)
    with pytest.raises(RuntimeError, match="did not return"):
        client.create_app_password("target-account", "workload", "2099-01-01T00:00:00Z")
    revoke = requests[2][1]["methodCalls"][0]
    assert revoke[1] == {"accountId": "target-account", "destroy": ["native-id"]}


def test_stalwart_revoke_recovers_native_credential_when_broker_secret_is_missing():
    value = instance("collaboration.stalwart.v1", {
        "identityUserRef": IDENTITY_USER, "storageGiB": 5, "retentionClass": "standard",
    }, "member")
    value["status"] = {"access": {"providerAccountRef": "stalwart-account://native-account-42"}}

    class FakeStalwart:
        def __init__(self): self.destroyed = []
        def app_passwords(self, account_id):
            assert account_id == "native-account-42"
            return [
                {"id": "owned", "description": provider.stalwart_credential_description(value)},
                {"id": "unrelated", "description": "other workload"},
            ]
        def destroy_app_password(self, account_id, credential_id):
            self.destroyed.append((account_id, credential_id))

    client = FakeStalwart()
    provider.revoke_stalwart_credential(FakeKube("collaboration.stalwart.v1"), value, client)
    assert client.destroyed == [("native-account-42", "owned")]


def test_stalwart_revoke_rejects_status_account_binding_drift():
    value = instance("collaboration.stalwart.v1", {
        "identityUserRef": IDENTITY_USER, "storageGiB": 5, "retentionClass": "standard",
    }, "member")
    value["status"] = {"access": {"providerAccountRef": "stalwart-account://other-account"}}
    kube = FakeKube("collaboration.stalwart.v1")
    name, _ = provider.stalwart_credential_name(value)
    labels = provider.stalwart_credential_labels(value)
    material = {
        "tenant": "acme", "subject": IDENTITY_USER, "origin": provider.STALWART_PUBLIC_URL,
        "accountID": "native-account-42", "username": "admin@acme.example",
        "password": "app_secret", "credentialType": "stalwart-app-password-v1",
        "providerCredentialID": "native-id", "predecessorCredentialID": "", "expiresAt": "2099-01-01T00:00:00Z",
    }
    kube.secrets[("credential-broker", name)] = {
        "metadata": {"labels": labels},
        "data": {key: base64.b64encode(value.encode()).decode() for key, value in material.items()},
    }

    class UnexpectedProviderCall:
        def destroy_app_password(self, *_args): raise AssertionError("binding drift reached provider")

    with pytest.raises(PermissionError, match="binding does not match"):
        provider.revoke_stalwart_credential(kube, value, UnexpectedProviderCall())


def test_stalwart_cli_uses_memory_backed_state_on_read_only_root(monkeypatch):
    captured = {}

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def run(_argv, **kwargs):
        captured.update(kwargs["env"])
        return Result()

    monkeypatch.setattr(provider.subprocess, "run", run)
    client = provider.StalwartAdmin("recovery", "password", cli="stalwart-cli")
    client.run("query", "Domain", "--json")

    assert captured["STALWART_URL"] == "https://stalwart-admin.service.re8ch.com"
    assert captured["HOME"] == "/dev/shm"
    assert captured["XDG_CONFIG_HOME"] == "/dev/shm"
    assert captured["XDG_CACHE_HOME"] == "/dev/shm"


def test_stalwart_cli_failure_exposes_only_sanitized_provider_reason(monkeypatch):
    class Result:
        returncode = 7
        stdout = ('{"status":"error","error":{"type":"invalidPatch",'
                  '"description":"bad account for admin@acme.example"}}\n')
        stderr = "authorization: Bearer provider-token password=provider-password recovery-user"

    monkeypatch.setattr(provider.subprocess, "run", lambda *_args, **_kwargs: Result())
    client = provider.StalwartAdmin("recovery-user", "provider-password", cli="stalwart-cli")

    with pytest.raises(RuntimeError) as exc:
        client.run("apply", "--stdin", "--json", stdin="{}\n")

    message = str(exc.value)
    assert message.startswith("Stalwart CLI apply failed (exit 7):")
    assert "invalidPatch" in message
    assert "<redacted-email>" in message
    assert "provider-token" not in message
    assert "provider-password" not in message
    assert "recovery-user" not in message


@pytest.mark.parametrize("account_exists", [False, True], ids=["create", "rerun"])
def test_stalwart_account_upsert_then_updates_native_disk_quota(monkeypatch, account_exists):
    client = provider.StalwartAdmin("recovery", "password", cli="stalwart-cli")
    account = {"id": "account-1", "name": "admin", "domainId": "domain-1", "roles": {"@type": "User"}}
    queries = iter([
        [{"id": "domain-1", "name": "acme.example"}],
        [account] if account_exists else [],
        [account],
    ])
    plans = []
    monkeypatch.setattr(client, "rows", lambda *_args: next(queries))

    def run(*args, stdin=None):
        if args[0] == "apply":
            plans.extend(json.loads(line) for line in stdin.splitlines())
        return ""

    monkeypatch.setattr(client, "run", run)
    assert client.ensure_oidc_user("admin@acme.example", "member", 5 * 1024 ** 3) == "account-1"
    value = plans[0]["value"]["tenant-user"]
    assert "quotas/maxDiskQuota" not in value
    assert "quotas" not in value
    assert plans[1] == {
        "@type": "update",
        "object": "Account",
        "id": "#tenant-user",
        "value": {"quotas/maxDiskQuota": 5 * 1024 ** 3},
    }


@pytest.mark.parametrize("prior_phase", [None, "Failed", "Suspended"])
def test_cubesandbox_reconcile_creates_and_reads_back_real_provider_session(monkeypatch, prior_phase):
    class CubeKube(FakeKube):
        def get(self, plural, name, namespace=None, api=None):
            if plural in {"services", "endpoints"}:
                raise AssertionError("per-instance reconciliation must not discover Kubernetes endpoints")
            return super().get(plural, name, namespace, api)

    parameters = {"imageDigest": "ghcr.io/re8ch/codex@sha256:" + "a" * 64,
                  "cpu": 4, "memory": 8192, "storageGiB": 20, "ttlSeconds": 3600,
                  "networkClass": "restricted", "retentionClass": "checkpoint"}
    value = instance("sandbox.runtime.v1", parameters, "artifact-retained")
    if prior_phase:
        value["status"] = {"phase": prior_phase, "access": {"providerSandboxId": "sb-real-123", "providerState": "unknown", "consumable": False}}
    kube = CubeKube("sandbox.runtime.v1")
    class Cube:
        def ensure(self, actual, before_resume=None):
            assert actual is value
            return {"sandboxID": "sb-real-123", "state": "running"}

    monkeypatch.setattr(provider.control, "provider_service_spec", lambda *_args: parameters)
    provider.reconcile_instance(kube, value, cubesandbox_factory=lambda _kube: Cube())
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"]["accessRef"].startswith("capability://cubesandbox/acme/")
    assert kube.status["access"]["runtimeRef"] == "runtime://cubesandbox/cube-trial/v0.6.0"
    assert kube.status["access"]["providerSandboxId"] == "sb-real-123"
    assert kube.status["access"]["providerState"] == "running"
    assert kube.status["access"]["consumable"] is True
    assert kube.status["observedAt"]
    assert "placement" not in kube.status["access"]
    assert kube.status["access"]["publicIngress"] is False
    assert kube.status["access"]["credentialMaterialReturned"] is False
    assert kube.status["conditions"][0]["reason"] == "CubeSandboxSessionReady"


def test_cubesandbox_admin_adopts_by_instance_uid_without_duplicate_create():
    calls = []
    class Response:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *_args): return None
        def read(self): return json.dumps(self.value).encode()

    def open_request(request, timeout):
        calls.append((request.method, request.full_url, request.data))
        if request.full_url.endswith("/v2/sandboxes"):
            return Response({"sandboxes": [{"sandboxID": "sb-existing", "metadata": {"re8ch.instance_uid": "uid-1", "re8ch.tenant": "acme"}}]})
        if request.full_url.endswith("/sandboxes/sb-existing"):
            return Response({"sandboxID": "sb-existing", "state": "running"})
        raise AssertionError(request.full_url)

    client = provider.CubeSandboxAdmin("http://cube-api:3000", "secret", opener=open_request)
    value = instance("sandbox.runtime.v1", {"ttlSeconds": 3600, "networkClass": "restricted", "retentionClass": "checkpoint"}, "artifact-retained")
    value["metadata"]["uid"] = "uid-1"
    assert client.ensure(value)["sandboxID"] == "sb-existing"
    assert [method for method, _url, _data in calls] == ["GET", "GET"]


class FakeKube:
    def __init__(self, service_class):
        self.service_class = service_class
        self.secrets = {}
        self.status = None
        self.instances = []
        self.catalog = {"acme": {}}

    def list(self, plural, namespace=None):
        if plural == "tenants":
            return [{"metadata": {"name": "acme"}, "spec": {"lifecycle": "Active", "harborProjectRef": "acme"}}]
        if plural == "tenantserviceinstances":
            return list(self.instances)
        raise AssertionError(plural)

    def get(self, plural, name, namespace=None, api=None):
        if plural == "configmaps":
            return {"data": {"harbor-tenants.json": json.dumps({"tenants": self.catalog})}}
        if plural == "secrets":
            key = (namespace, name)
            if key not in self.secrets:
                raise urllib.error.HTTPError("https://kubernetes.invalid", 404, "not found", {}, None)
            return self.secrets[key]
        raise AssertionError(plural)

    def create(self, plural, value, namespace=None, api=None):
        assert plural == "secrets" and namespace == "credential-broker"
        encoded = {key: base64.b64encode(item.encode()).decode() for key, item in value["stringData"].items()}
        self.secrets[(namespace, value["metadata"]["name"])] = {"metadata": value["metadata"], "data": encoded}
        return value

    def patch(self, plural, name, value, namespace=None, api=None):
        assert plural == "secrets" and namespace == "credential-broker"
        secret = self.secrets[(namespace, name)]
        secret["metadata"]["labels"] = value["metadata"]["labels"]
        secret["data"].update({key: base64.b64encode(item.encode()).decode()
                               for key, item in value["stringData"].items()})
        return secret

    def delete(self, plural, name, namespace=None, api=None):
        assert plural == "secrets" and namespace == "credential-broker"
        self.secrets.pop((namespace, name), None)
        return {}

    def patch_status(self, plural, name, status, namespace):
        assert plural == "tenantserviceinstances" and namespace == "acme"
        self.status = status


def test_agent_rendering_reconcile_publishes_only_oauth_endpoint_refs():
    class RenderingKube(FakeKube):
        def get(self, plural, name, namespace=None, api=None):
            if plural == "services":
                assert (name, namespace, api) == ("comfyui-agent", "comfy-agent", "api/v1")
                return {"spec": {"clusterIP": "10.43.0.20"}}
            return super().get(plural, name, namespace, api)

        def patch_status(self, plural, name, status, namespace):
            assert plural == "tenantserviceinstances" and namespace == "re8ch-default"
            self.status = status

    kube = RenderingKube("application.agent-rendering.v1")
    value = {
        "metadata": {"name": "agent-rendering", "namespace": "re8ch-default", "uid": "rendering-uid",
                     "generation": 1, "labels": {"tenancy.re8ch.com/tenant": "re8ch"}},
        "spec": {"tenantRef": "re8ch", "serviceClass": "application.agent-rendering.v1",
                 "plan": "managed-access", "lifecycle": "Requested", "parameters": {}},
        "status": {},
    }
    provider.reconcile_instance(kube, value)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"] == {
        "endpointRef": "https://api.re8ch.com/rendering",
        "authentication": "oauth",
        "runtimeRef": "service://comfy-agent/comfyui-agent",
        "capabilitiesRef": "https://api.re8ch.com/rendering/v1/capabilities",
    }
    assert not any(word in json.dumps(kube.status).lower() for word in ("client-secret", "bearer", "password"))


class FakeHarbor:
    def __init__(self):
        self.project = None
        self.user = None
        self.created_users = 0
        self.quota = None
        self.members = []
        self.robot_items = []
        self.granted_role_id = None
        self.reset_passwords = []
        self.probe_error = None
        self.probes = []

    def find_project(self, project):
        return self.project

    def create_project(self, project, quota):
        self.project = {"project_id": 7, "name": project, "metadata": {"public": "false"}}

    def ensure_project_quota(self, project_id, quota):
        self.quota = (project_id, quota)

    def find_user(self, username):
        return self.user

    def create_user(self, username, email, password):
        assert password and email == "admin@acme.example"
        self.created_users += 1
        self.user = {"user_id": 17, "username": username, "email": email}

    def reset_user_password(self, user_id, password):
        assert user_id == 17 and password
        self.reset_passwords.append(password)

    def ensure_project_admin(self, project, username):
        assert project == "acme" and username == "acme"
        if not self.members:
            self.members = [{"id": 11, "entity_name": username}]

    def ensure_project_role(self, project, username, role_id):
        self.granted_role_id = role_id
        self.ensure_project_admin(project, username)

    def project_members(self, project):
        return list(self.members)

    def remove_project_member(self, project, member_id):
        self.members = [item for item in self.members if item["id"] != member_id]

    def robots(self):
        return list(self.robot_items)

    def robot(self, robot_id):
        return next(item for item in self.robot_items if item["id"] == robot_id)

    def probe_robot_credential(self, username, password, project, *, artifacts=False):
        self.probes.append((username, password, project))
        if self.probe_error:
            raise self.probe_error

    def create_robot(self, project, name, permission, duration_days, description=None):
        assert project == "acme" and permission in {"pull", "build-push"}
        access = [{"resource": r, "action": a, "effect": "allow"} for r, a in provider.ROBOT_ACCESS[permission]]
        robot = {"id": len(self.robot_items) + 1, "name": "robot$acme+" + name,
                 "level": "project", "disable": False, "description": description,
                 "expires_at": 4102444800, "permissions": [{"kind": "project", "namespace": project, "access": access}]}
        self.robot_items.append(robot)
        return robot, "token-never-returned-to-tenant"

    def reconcile_robot_access(self, robot, project, plan):
        robot["disable"] = False
        robot["permissions"][0]["access"] = [
            {"resource": r, "action": a, "effect": "allow"} for r, a in provider.ROBOT_ACCESS[plan]]

    def disable_robot(self, robot_id, disabled=True):
        next(item for item in self.robot_items if item["id"] == robot_id)["disable"] = disabled


def instance(service_class, parameters, plan):
    return {"metadata": {"name": "access", "namespace": "acme", "uid": "instance-uid", "generation": 1, "labels": {"tenancy.re8ch.com/tenant": "acme"}}, "spec": {"tenantRef": "acme", "serviceClass": service_class, "plan": plan, "lifecycle": "Requested", "parameters": parameters}, "status": {}}


def test_harbor_reconcile_creates_private_project_quota_and_human_account():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "build-push")
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Ready"
    assert kube.status["reason"] is None
    assert kube.status["access"]["quotaGiB"] == 10
    assert kube.status["access"]["humanCredentialRef"].startswith("credential://harbor/acme/")
    assert kube.status["access"]["webIdentity"]["subjectRef"] == f"identity://pg-identity/{IDENTITY_USER}"
    assert kube.status["access"]["webIdentity"]["issuer"] == "https://db-rw.re8ch.com/auth/v1"
    assert "password" not in json.dumps(kube.status)
    assert harbor.quota == (7, 10)
    assert harbor.created_users == 1
    assert harbor.granted_role_id == 2


def test_tenant_build_robot_needs_no_human_membership_and_is_reused():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10,
                                            "robotDurationDays": 90}, "build-push")

    class NoHumanIdentity:
        def __init__(self):
            raise AssertionError("machine build must not consult a human identity")

    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor,
                                identity_factory=NoHumanIdentity)
    assert kube.status["phase"] == "Ready"
    ref = kube.status["access"]["robotCredentialRef"]
    assert ref.startswith("credential://harbor/acme/")
    assert "token-never-returned" not in json.dumps(kube.status)
    assert len(harbor.robot_items) == 2 and not harbor.members
    pull = kube.status["access"]["pullRobotCredentialRef"]
    assert pull != ref and pull.startswith("credential://harbor/acme/")
    assert kube.status["access"]["pullCredentialVerified"] is True
    assert {e["action"] for e in harbor.robot(2)["permissions"][0]["access"]} == {"list", "pull"}
    value["status"] = kube.status
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor,
                                identity_factory=NoHumanIdentity)
    assert kube.status["access"]["robotCredentialRef"] == ref
    assert kube.status["access"]["credentialVerified"] is True
    assert len(harbor.robot_items) == 2
    assert kube.status["access"]["pullRobotCredentialRef"] == pull


def test_harbor_client_reads_the_native_admin_secret(monkeypatch):
    reads = []

    def secret_value(_kube, namespace, name, key):
        reads.append((namespace, name, key))
        return "opaque-password"

    monkeypatch.setattr(provider, "secret_value", secret_value)
    client = provider.harbor_client(object())
    assert reads == [("harbor", "harbor-core-env", "HARBOR_ADMIN_PASSWORD")]
    assert client.username == "admin"
    assert client.password == "opaque-password"


def test_tenant_build_robot_probe_failure_does_not_publish_or_replace_credential():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    harbor.probe_error = RuntimeError("credential denied")
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10,
                                            "robotDurationDays": 90}, "build-push")
    with pytest.raises(RuntimeError, match="credential denied"):
        provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor)
    assert kube.status is None
    assert not kube.secrets
    assert len(harbor.robot_items) == 1 and harbor.robot_items[0]["disable"] is True


def test_human_membership_revocation_preserves_other_tenant_instance_robot():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10,
                                            "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "build-push")
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor,
                                identity_factory=lambda: identity)
    value["status"] = kube.status
    harbor.robot_items = [{"id": 7, "level": "project", "disable": False,
                           "description": "RE8CH tenant-owned robot for other-instance",
                           "permissions": [{"namespace": "acme"}]},
                          {"id": 8, "level": "project", "disable": False,
                           "permissions": [{"namespace": "acme"}]}]

    class RevokedIdentity(FakeIdentity):
        def human_email(self, tenant, identity_user):
            raise PermissionError("membership revoked")

    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor,
                                identity_factory=RevokedIdentity)
    assert kube.status["phase"] == "Suspended"
    assert [robot["disable"] for robot in harbor.robot_items] == [False, True]


def test_new_tenant_uses_its_active_tenant_project_without_legacy_harbor_catalog():
    kube = FakeKube("registry.harbor.v1")
    kube.catalog = {}
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "build-push")
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Ready"
    assert harbor.project["name"] == "acme"
    assert harbor.user["username"] == "acme"


def test_harbor_plan_maps_to_native_project_role():
    for plan, expected_role in (("pull", 3), ("build-push", 2), ("project-admin", 1)):
        kube = FakeKube("registry.harbor.v1")
        harbor = FakeHarbor()
        value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, plan)
        provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
        assert harbor.granted_role_id == expected_role


def test_harbor_recreate_after_delete_recovers_managed_account_without_old_revoker():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    old = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "pull")
    provider.reconcile_instance(kube, old, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    old["status"] = kube.status
    old["spec"]["lifecycle"] = "Deleting"
    provider.reconcile_instance(kube, old, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    old["status"] = kube.status
    assert old["status"]["phase"] == "Deleted" and harbor.members == []
    kube.instances = [old]
    new = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "pull")
    new["metadata"].update({"name": "replacement", "uid": "new-instance-uid"})
    provider.reconcile_instance(kube, new, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Ready" and len(harbor.reset_passwords) == 1
    assert len(harbor.members) == 1 and harbor.created_users == 1
    provider.reconcile_instance(kube, old, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert len(harbor.members) == 1


def test_harbor_refuses_to_take_over_unmanaged_existing_account():
    import pytest
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    harbor.project = {"project_id": 7, "name": "acme", "metadata": {"public": "false"}}
    harbor.user = {"user_id": 17, "username": "acme", "email": "admin@acme.example"}
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "pull")
    with pytest.raises(RuntimeError, match="requires credential adoption"):
        provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert not harbor.reset_passwords


def test_revoked_supabase_membership_blocks_native_provider_creation():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "pull")

    class RevokedIdentity(FakeIdentity):
        def human_email(self, tenant, identity_user):
            raise PermissionError("Supabase user is not an active member of the tenant")

    import pytest
    with pytest.raises(PermissionError, match="active member"):
        provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=RevokedIdentity)
    assert harbor.project is None
    assert not kube.secrets


def test_revoked_membership_removes_existing_harbor_access_then_restores():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "build-push")
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    value["status"] = kube.status
    harbor.robot_items = [{"id": 7, "level": "project", "disable": False, "permissions": [{"namespace": "acme"}]}]

    class RevokedIdentity(FakeIdentity):
        def human_email(self, tenant, identity_user):
            raise PermissionError("Supabase user is not an active member of the tenant")

    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=RevokedIdentity)
    assert kube.status["phase"] == "Suspended"
    assert kube.status["reason"] == "IdentityMembershipRevoked"
    assert harbor.members == [] and harbor.robot_items[0]["disable"] is True
    value["status"] = kube.status
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Ready"
    assert kube.status["reason"] is None
    assert harbor.members and harbor.robot_items[0]["disable"] is False


def test_harbor_suspend_revokes_member_and_project_robot_then_resumes():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "build-push")
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    value["status"] = kube.status
    harbor.robot_items = [{"id": 7, "level": "project", "disable": False, "permissions": [{"namespace": "acme"}]}, {"id": 8, "level": "project", "disable": False, "permissions": [{"namespace": "other"}]}]
    value["spec"]["lifecycle"] = "Suspended"
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Suspended"
    assert kube.status["reason"] is None
    assert kube.status["suspendedRobotIds"] == [7]
    assert harbor.members == []
    assert [item["disable"] for item in harbor.robot_items] == [True, False]
    value["status"] = kube.status
    value["spec"]["lifecycle"] = "Requested"
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Ready"
    assert [item["disable"] for item in harbor.robot_items] == [False, False]
    value["status"] = kube.status
    provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert harbor.created_users == 1


def test_harbor_suspend_persists_restore_set_before_provider_write():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90, "identityUserRef": IDENTITY_USER}, "pull")
    value["spec"]["lifecycle"] = "Suspended"
    harbor.robot_items = [{"id": 7, "level": "project", "disable": False, "permissions": [{"namespace": "acme"}]}]

    def fail_disable(_robot_id, _disabled=True):
        raise RuntimeError("provider write failed")

    harbor.disable_robot = fail_disable
    import pytest
    with pytest.raises(RuntimeError, match="provider write failed"):
        provider.reconcile_instance(kube, value, harbor_factory=lambda _kube: harbor, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Revoking"
    assert kube.status["suspendedRobotIds"] == [7]


class FakeGrafana:
    def __init__(self):
        self.human = None
        self.calls = []
        self.members = []
        self.reset_passwords = []

    def request(self, method, path, payload=None, org_id=None):
        self.calls.append((method, path, org_id))
        if path == "/api/orgs/4": return {"id": 4}
        if path == "/api/datasources": return [{"uid": "tenant-metrics"}]
        if path == "/api/datasources/uid/tenant-metrics":
            return {"uid": "tenant-metrics", "orgId": 4, "type": "prometheus", "access": "proxy",
                    "url": "http://tenant-metrics-auth.observability-system.svc:8427",
                    "basicAuth": True, "basicAuthUser": "acme-kube",
                    "secureJsonFields": {"basicAuthPassword": True}}
        if path == "/api/folders": return [{"uid": "tenant-folder"}]
        if path == "/api/orgs/4/users" and method == "GET": return list(self.members)
        if path == "/api/orgs/4/users/8" and method == "DELETE":
            self.members = []
            return {}
        raise AssertionError(path)

    def user(self, login):
        return self.human

    def ensure_human(self, org_id, login, email, role, password):
        assert (org_id, login, email, role) == (4, "acme-admin", "admin@acme.example", "Viewer")
        assert self.human is not None or password
        self.human = {"id": 8, "email": email}
        self.members = [{"userId": 8, "role": role}]
        return 8

    def reset_user_password(self, user_id, password):
        assert user_id == 8 and password
        self.reset_passwords.append(password)


GRAFANA_BINDING = {"orgId": 4, "tenantLabel": "acme", "datasourceBindings": {
    "tenant-metrics": {"url": "http://tenant-metrics-auth.observability-system.svc:8427", "basicAuthUser": "acme-kube"}}}


def test_grafana_reconcile_uses_tenant_org_and_managed_human_account(monkeypatch):
    kube = FakeKube("observability.grafana.v1")
    grafana = FakeGrafana()
    monkeypatch.setattr(provider, "tenant_config", lambda tenant: GRAFANA_BINDING)
    value = instance("observability.grafana.v1", {"datasourceRefs": ["tenant-metrics"], "folderRefs": [], "humanLogin": "acme-admin", "identityUserRef": IDENTITY_USER}, "viewer")
    provider.reconcile_instance(kube, value, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"]["organizationId"] == 4
    assert kube.status["access"]["humanCredentialRef"].startswith("credential://grafana/acme/")
    assert kube.status["access"]["webIdentity"]["subjectRef"] == f"identity://pg-identity/{IDENTITY_USER}"
    assert kube.status["access"]["webIdentity"]["issuer"] == "https://db-rw.re8ch.com/auth/v1"
    assert "password" not in json.dumps(kube.status)


def test_grafana_auto_scope_creates_two_native_scoped_vmusers_and_datasources(monkeypatch):
    monkeypatch.delenv("GRAFANA_TENANT_BINDINGS_JSON")
    monkeypatch.setattr(provider.control, "runtime_namespace", lambda tenant: "acme" if tenant == "acme" else None)

    class AutoKube(FakeKube):
        def __init__(self):
            super().__init__("observability.grafana.v1")
            self.vmusers = {}

        def get(self, plural, name, namespace=None, api=None):
            if plural == "vmusers":
                if name not in self.vmusers:
                    raise urllib.error.HTTPError("https://kubernetes.invalid", 404, "not found", {}, None)
                return self.vmusers[name]
            return super().get(plural, name, namespace, api)

        def create(self, plural, value, namespace=None, api=None):
            if plural != "vmusers":
                return super().create(plural, value, namespace, api)
            assert namespace == "credential-broker" and api == provider.VMUSER_API
            assert value["spec"]["generatePassword"] is True
            name = value["metadata"]["name"]
            created = {**value, "metadata": {**value["metadata"], "uid": "uid-" + name}}
            self.vmusers[name] = created
            self.secrets[(namespace, "vmuser-" + name)] = {
                "metadata": {"ownerReferences": [{"uid": created["metadata"]["uid"], "kind": "VMUser"}]},
                "data": {"username": base64.b64encode(name.encode()).decode(),
                         "password": base64.b64encode(("password-" + name).encode()).decode()},
            }
            return created

    class AutoGrafana:
        def __init__(self):
            self.org = None
            self.datasources = {}
            self.members = [{"userId": 8, "role": "Viewer"}]

        def user(self, login):
            return {"id": 8, "email": "admin@acme.example"}

        def request(self, method, path, payload=None, org_id=None, *, missing_ok=False):
            if path.startswith("/api/orgs/name/") and method == "GET":
                return self.org
            if path == "/api/orgs" and method == "POST":
                self.org = {"id": 17, "name": payload["name"]}
                return self.org
            if path == "/api/datasources" and method == "GET":
                return list(self.datasources.values())
            if path.startswith("/api/serviceaccounts/search?") and method == "GET":
                return {"totalCount": 0, "serviceAccounts": []}
            if path == "/api/orgs/17/users" and method == "GET":
                return list(self.members)
            if path == "/api/orgs/17/users/8" and method == "DELETE":
                self.members = []
                return {}
            if path.startswith("/api/datasources/uid/") and method == "GET":
                return self.datasources.get(path.rsplit("/", 1)[-1])
            if path.startswith("/api/datasources/proxy/uid/") and method == "GET":
                return {"status": "success", "data": {"result": []}}
            if path == "/api/datasources" and method == "POST":
                assert org_id == 17 and payload["url"] == provider.METRICS_AUTH_URL
                assert payload["basicAuth"] is True and payload["secureJsonData"]["basicAuthPassword"]
                self.datasources[payload["uid"]] = {**payload, "id": len(self.datasources) + 1,
                    "orgId": org_id, "secureJsonFields": {"basicAuthPassword": True}}
                return {}
            raise AssertionError((method, path))

    kube, grafana = AutoKube(), AutoGrafana()
    value = instance("observability.grafana.v1", {"datasourceRefs": ["app", "kube"], "folderRefs": [],
        "humanLogin": "acme-admin", "identityUserRef": IDENTITY_USER}, "viewer")
    org_id, bindings = provider.ensure_auto_grafana_scope(kube, value, grafana)
    assert org_id == 17 and len(bindings) == 2
    assert set(grafana.datasources) == set(bindings)
    assert len(kube.vmusers) == 2
    urls = {name.rsplit("-", 1)[-1]: vmuser["spec"]["targetRefs"][0]["static"]["url"]
            for name, vmuser in kube.vmusers.items()}
    assert "extra_label=namespace%3Dacme" in urls["app"]
    assert "extra_label=exported_namespace%3Dacme" in urls["kube"]
    assert "extra_label=job%3Dre8ch-kube-state-metrics" in urls["kube"]
    assert all(v["metadata"]["labels"]["observability.re8ch.com/tenant-metrics-user"] == "true"
               for v in kube.vmusers.values())
    # Reconcile is idempotent; no new credentials or datasource writes are needed.
    assert provider.ensure_auto_grafana_scope(kube, value, grafana)[0] == 17
    value["status"] = {"access": {"organizationId": 17}}
    kube.vmusers[provider.auto_metrics_id("acme", "acme", "app")]["spec"]["targetRefs"][0]["static"]["url"] = "http://unscoped.invalid"
    with pytest.raises(PermissionError, match="VMUser tenant scope"):
        provider.ensure_auto_grafana_scope(kube, value, grafana)
    # Scope rejection cannot take ownership of an unrelated human account.
    assert grafana.members == [{"userId": 8, "role": "Viewer"}]
    value["metadata"]["namespace"] = "other"
    with pytest.raises(PermissionError, match="outside the active tenant"):
        provider.ensure_auto_grafana_scope(kube, value, grafana)


def test_database_metrics_require_pinned_secret_and_tenant_namespace(monkeypatch):
    entry = {"tenantRef": "acme", "database": "orders", "namespace": "acme-orders",
             "secretName": "orders-db-credentials", "secretUID": "11111111-1111-4111-8111-111111111111"}
    monkeypatch.setenv("GRAFANA_DATABASE_BINDINGS_JSON", json.dumps([entry]))

    class OwnershipKube:
        namespace_owner = "acme"
        uid = entry["secretUID"]
        database = "orders"

        def get(self, plural, name, namespace=None, api=None):
            if plural == "namespaces":
                assert name == entry["namespace"] and api == "api/v1"
                return {"metadata": {"labels": {"tenancy.re8ch.com/tenant": self.namespace_owner}}}
            assert (plural, name, namespace, api) == ("secrets", entry["secretName"], entry["namespace"], "api/v1")
            return {"metadata": {"uid": self.uid, "labels": {"re8ch.com/database": "orders",
                     "re8ch.com/secret-purpose": "postgres-credentials"}},
                    "data": {"PGDATABASE": base64.b64encode(self.database.encode()).decode()}}

    kube = OwnershipKube()
    assert provider.database_bindings(kube, "acme") == ["orders"]
    assert provider.database_bindings(kube, "other") == []
    kube.uid = "22222222-2222-4222-8222-222222222222"
    with pytest.raises(PermissionError, match="ownership"):
        provider.database_bindings(kube, "acme")
    kube.uid = entry["secretUID"]
    kube.namespace_owner = "other"
    with pytest.raises(PermissionError, match="outside the tenant"):
        provider.database_bindings(kube, "acme")
    kube.namespace_owner = "acme"
    kube.database = "other"
    with pytest.raises(PermissionError, match="ownership"):
        provider.database_bindings(kube, "acme")
    kube.database = "orders"
    monkeypatch.setenv("GRAFANA_DATABASE_BINDINGS_JSON", json.dumps([entry, entry]))
    with pytest.raises(PermissionError, match="ambiguous"):
        provider.database_bindings(kube, "acme")


def test_database_vmuser_is_forced_to_one_database_and_pigsty_job():
    kind = "db-" + hashlib.sha256(b"orders").hexdigest()[:8]
    db_uid = provider.auto_metrics_id("acme", "acme", kind)
    assert len(db_uid) <= 40
    with pytest.raises(ValueError, match="40-character limit"):
        provider.auto_metrics_id("acme", "acme", "db-" + "a" * 12)

    class PendingKube:
        def __init__(self): self.created = None
        def get(self, plural, name, namespace=None, api=None):
            raise urllib.error.HTTPError("https://kubernetes.invalid", 404, "not found", {}, None)
        def create(self, plural, value, namespace=None, api=None):
            self.created = value
            return value

    kube = PendingKube()
    with pytest.raises(RuntimeError, match="still being generated"):
        provider.auto_vmuser(kube, "acme", "acme", kind, "orders")
    assert kube.created["metadata"]["labels"]["observability.re8ch.com/database"] == "orders"
    url = kube.created["spec"]["targetRefs"][0]["static"]["url"]
    assert "extra_label=datname%3Dorders" in url
    assert "extra_label=job%3Dpigsty-pg-re8ch-exporters" in url


def test_grafana_reconcile_rejects_unscoped_datasource_in_tenant_org(monkeypatch):
    class UnsafeGrafana(FakeGrafana):
        def request(self, method, path, payload=None, org_id=None):
            if path == "/api/datasources":
                return [{"uid": "tenant-metrics"}, {"uid": "platform-metrics"}]
            return super().request(method, path, payload, org_id)

    monkeypatch.setattr(provider, "tenant_config", lambda tenant: GRAFANA_BINDING)
    grafana = UnsafeGrafana()
    grafana.human = {"id": 8, "email": "admin@acme.example"}
    grafana.members = [{"userId": 8, "role": "Viewer"}]
    value = instance("observability.grafana.v1", {"datasourceRefs": ["tenant-metrics"], "folderRefs": [], "humanLogin": "acme-admin", "identityUserRef": IDENTITY_USER}, "viewer")
    with pytest.raises(PermissionError, match="datasource scope"):
        provider.reconcile_grafana(FakeKube("observability.grafana.v1"), value, grafana, "admin@acme.example")
    assert grafana.members == []


def test_grafana_reconcile_rejects_datasource_without_scoped_auth(monkeypatch):
    class UnsafeGrafana(FakeGrafana):
        def request(self, method, path, payload=None, org_id=None):
            result = super().request(method, path, payload, org_id)
            if path == "/api/datasources/uid/tenant-metrics":
                return {**result, "url": "http://vmselect-re8ch-metrics:8481", "basicAuth": False}
            return result

    monkeypatch.setattr(provider, "tenant_config", lambda tenant: GRAFANA_BINDING)
    value = instance("observability.grafana.v1", {"datasourceRefs": ["tenant-metrics"], "folderRefs": [], "humanLogin": "acme-admin", "identityUserRef": IDENTITY_USER}, "viewer")
    with pytest.raises(PermissionError, match="authentication or boundary"):
        provider.reconcile_grafana(FakeKube("observability.grafana.v1"), value, UnsafeGrafana(), "admin@acme.example")


def test_grafana_suspend_revokes_org_membership(monkeypatch):
    kube = FakeKube("observability.grafana.v1")
    grafana = FakeGrafana()
    monkeypatch.setattr(provider, "tenant_config", lambda tenant: GRAFANA_BINDING)
    value = instance("observability.grafana.v1", {"datasourceRefs": ["tenant-metrics"], "folderRefs": [], "humanLogin": "acme-admin", "identityUserRef": IDENTITY_USER}, "viewer")
    provider.reconcile_instance(kube, value, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    value["status"] = kube.status
    value["spec"]["lifecycle"] = "Suspended"
    provider.reconcile_instance(kube, value, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Suspended"
    assert grafana.members == []


def test_revoked_membership_removes_existing_grafana_access_then_restores(monkeypatch):
    kube = FakeKube("observability.grafana.v1")
    grafana = FakeGrafana()
    monkeypatch.setattr(provider, "tenant_config", lambda tenant: GRAFANA_BINDING)
    value = instance("observability.grafana.v1", {"datasourceRefs": ["tenant-metrics"], "folderRefs": [], "humanLogin": "acme-admin", "identityUserRef": IDENTITY_USER}, "viewer")
    provider.reconcile_instance(kube, value, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    value["status"] = kube.status

    class RevokedIdentity(FakeIdentity):
        def human_email(self, tenant, identity_user):
            raise PermissionError("Supabase user is not an active member of the tenant")

    provider.reconcile_instance(kube, value, grafana_factory=lambda _kube: grafana, identity_factory=RevokedIdentity)
    assert kube.status["phase"] == "Suspended"
    assert kube.status["reason"] == "IdentityMembershipRevoked"
    assert grafana.members == []
    value["status"] = kube.status
    provider.reconcile_instance(kube, value, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Ready" and grafana.members


def test_grafana_recreate_after_delete_restores_same_login(monkeypatch):
    kube = FakeKube("observability.grafana.v1")
    grafana = FakeGrafana()
    monkeypatch.setattr(provider, "tenant_config", lambda tenant: GRAFANA_BINDING)
    parameters = {"datasourceRefs": ["tenant-metrics"], "folderRefs": [], "humanLogin": "acme-admin", "identityUserRef": IDENTITY_USER}
    old = instance("observability.grafana.v1", parameters, "viewer")
    provider.reconcile_instance(kube, old, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    old["status"] = kube.status
    old["spec"]["lifecycle"] = "Deleting"
    provider.reconcile_instance(kube, old, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    old["status"] = kube.status
    assert old["status"]["phase"] == "Deleted" and grafana.members == []
    kube.instances = [old]
    new = instance("observability.grafana.v1", parameters, "viewer")
    new["metadata"].update({"name": "replacement", "uid": "new-instance-uid"})
    provider.reconcile_instance(kube, new, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    assert kube.status["phase"] == "Ready" and len(grafana.reset_passwords) == 1
    assert grafana.members == [{"userId": 8, "role": "Viewer"}]
    provider.reconcile_instance(kube, old, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    assert grafana.members == [{"userId": 8, "role": "Viewer"}]


def test_grafana_reconcile_rejects_raw_datasource(monkeypatch):
    kube = FakeKube("observability.grafana.v1")
    grafana = FakeGrafana()
    monkeypatch.setattr(provider, "tenant_config", lambda tenant: GRAFANA_BINDING)
    value = instance("observability.grafana.v1", {"datasourceRefs": ["pigsty-metrics"], "folderRefs": [], "humanLogin": "acme-admin", "identityUserRef": IDENTITY_USER}, "viewer")
    try:
        provider.reconcile_instance(kube, value, grafana_factory=lambda _kube: grafana, identity_factory=lambda: identity)
    except PermissionError as exc:
        assert "scope" in str(exc)
    else:
        raise AssertionError("raw datasource must be denied")


@pytest.mark.parametrize("lifecycle,phase,method", [("Suspended", "Suspended", "pause"), ("Deleting", "Deleted", "delete")])
def test_sandbox_lifecycle_invalidates_access_but_keeps_cleanup_identity(monkeypatch, lifecycle, phase, method):
    parameters = {"imageDigest": "image", "ttlSeconds": 3600}
    value = instance("sandbox.runtime.v1", parameters, "artifact-retained")
    value["spec"]["lifecycle"] = lifecycle
    value["status"] = {"phase": "Ready", "access": {"providerSandboxId": "sb-retained", "providerState": "running", "accessRef": "capability://old"}}
    calls = []
    class Cube:
        def pause(self, sandbox_id): calls.append(("pause", sandbox_id))
        def delete(self, sandbox_id): calls.append(("delete", sandbox_id))
    monkeypatch.setattr(provider.control, "provider_service_spec", lambda *_args: parameters)
    kube = FakeKube("sandbox.runtime.v1")
    provider.reconcile_instance(kube, value, cubesandbox_factory=lambda _kube: Cube())
    assert calls == [(method, "sb-retained")]
    assert kube.status["phase"] == phase
    assert kube.status["access"]["providerSandboxId"] == "sb-retained"
    assert kube.status["access"]["providerState"] == "unknown"
    assert kube.status["access"]["accessRef"] is None
    assert kube.status["access"]["consumable"] is False
    assert kube.status["observedAt"]


def test_sandbox_failed_observation_invalidates_access(monkeypatch):
    value = instance("sandbox.runtime.v1", {}, "artifact-retained")
    value["status"] = {"phase": "Ready", "access": {"providerSandboxId": "sb-retained", "providerState": "running", "accessRef": "capability://old"}}
    kube = FakeKube("sandbox.runtime.v1")
    kube.instances = [value]
    def fail(*_args): raise RuntimeError("CubeSandbox is not running")
    monkeypatch.setattr(provider, "reconcile_instance", fail)
    provider.run_once(kube)
    assert kube.status["phase"] == "Failed"
    assert kube.status["access"]["providerSandboxId"] == "sb-retained"
    assert kube.status["access"]["providerState"] == "unknown"
    assert kube.status["access"]["accessRef"] is None
    assert kube.status["access"]["consumable"] is False
    # Failure does not mutate the old input snapshot or lose recovery identity.
    assert value["status"]["access"]["providerState"] == "running"


@pytest.mark.parametrize('intent,attempted,owner,expected', [
    ('resume-intent-1', None, 'acme', 'running'),
    ('', None, 'acme', 'fresh resume'),
    ('resume-intent-1', 'resume-intent-1', 'acme', 'fresh resume'),
    ('resume-intent-1', None, 'other', 'ownership'),
])
def test_cube_checkpoint_resume_requires_fresh_durable_owned_intent(intent, attempted, owner, expected):
    calls, admitted = [], []
    running = False
    class Response:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def read(self): return json.dumps(self.value).encode()
    def request(req, timeout):
        nonlocal running
        calls.append((req.method, req.full_url))
        if req.full_url.endswith('/v2/sandboxes'):
            return Response([{'sandboxID':'sb-original', 'metadata':{'re8ch.instance_uid':'uid-1','re8ch.tenant':owner}}])
        if req.full_url.endswith('/resume'):
            assert admitted == [intent]
            assert json.loads(req.data) == {'timeout':3600}
            running = True
            return Response({})
        return Response({'sandboxID':'sb-original','state':'running' if running else 'paused'})
    value = instance('sandbox.runtime.v1', {'ttlSeconds':3600}, 'artifact-retained')
    value['metadata'].update(uid='uid-1', annotations={'tenancy.re8ch.com/last-operation-key':intent})
    value['status'] = {'resumeAttemptKey':attempted,'access':{'providerSandboxId':'sb-original'}}
    client = provider.CubeSandboxAdmin('http://cube-api:3000','private',opener=request)
    if expected == 'running':
        assert client.ensure(value,before_resume=admitted.append)['state'] == 'running'
        assert [m for m,_ in calls] == ['GET','GET','POST','GET']
        # A later timeout pause is not permission to replay the same operation.
        value['status']['resumeAttemptKey'] = intent
        running = False
        with pytest.raises(RuntimeError,match='fresh resume'):
            client.ensure(value,before_resume=admitted.append)
        assert sum(m == 'POST' for m,_ in calls) == 1
    else:
        with pytest.raises((RuntimeError,PermissionError),match=expected):
            client.ensure(value,before_resume=admitted.append)
        assert not admitted and not any(m == 'POST' for m,_ in calls)


def test_cube_resume_admission_failure_prevents_provider_write():
    class Response:
        def __init__(self,value): self.value=value
        def __enter__(self): return self
        def __exit__(self,*_): pass
        def read(self): return json.dumps(self.value).encode()
    def request(req,timeout):
        assert req.method == 'GET'
        if req.full_url.endswith('/v2/sandboxes'):
            return Response([{'sandboxID':'sb-original','metadata':{'re8ch.instance_uid':'uid-1','re8ch.tenant':'acme'}}])
        return Response({'sandboxID':'sb-original','state':'paused'})
    value=instance('sandbox.runtime.v1',{},'artifact-retained')
    value['metadata'].update(uid='uid-1',annotations={'tenancy.re8ch.com/last-operation-key':'resume-intent-1'})
    def deny(_): raise RuntimeError('status admission failed')
    with pytest.raises(RuntimeError,match='status admission'):
        provider.CubeSandboxAdmin('http://cube-api:3000','private',opener=request).ensure(value,before_resume=deny)


@pytest.mark.parametrize('mode', ['ok', 'conflict', 'wrong-uid', 'wrong-key', 'changed-lifecycle'])
def test_checkpoint_resume_admission_is_versioned_and_read_back(mode):
    value = instance('sandbox.runtime.v1', {}, 'artifact-retained')
    value['metadata'].update(resourceVersion='42', annotations={'tenancy.re8ch.com/last-operation-key':'resume-intent-1'})
    class Kube:
        def request(self, method, path, body, content_type):
            assert method == 'PATCH' and path.endswith('/tenantserviceinstances/access/status')
            assert content_type == 'application/merge-patch+json'
            assert body['metadata'] == {'resourceVersion':'42'}
            if mode == 'conflict':
                raise urllib.error.HTTPError(path,409,'Conflict',{},None)
            result = json.loads(json.dumps(value))
            result['status'] = body['status']
            if mode == 'wrong-uid': result['metadata']['uid'] = 'replacement'
            if mode == 'wrong-key': result['metadata']['annotations']['tenancy.re8ch.com/last-operation-key'] = 'newer-intent'
            if mode == 'changed-lifecycle': result['spec']['lifecycle'] = 'Suspended'
            return result
    if mode == 'ok': provider.admit_sandbox_resume(Kube(),value,'resume-intent-1')
    else:
        with pytest.raises((RuntimeError,urllib.error.HTTPError)):
            provider.admit_sandbox_resume(Kube(),value,'resume-intent-1')


@pytest.mark.parametrize("fault", ["read", "probe", "disabled", "scope", "missing", "identity"])
def test_harbor_existing_binding_failure_never_issues_another_robot(fault, monkeypatch):
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10,
                                            "robotDurationDays": 90}, "build-push")
    value["status"]["access"] = provider.reconcile_harbor_robot(kube, value, harbor)
    robot = harbor.robot_items[0]
    if fault == "read":
        def fail(_):
            raise TimeoutError("unavailable")
        monkeypatch.setattr(harbor, "robot", fail)
    elif fault == "probe":
        harbor.probe_error = RuntimeError("credential denied")
    elif fault == "disabled":
        robot["disable"] = True
    elif fault == "scope":
        robot["permissions"][0]["access"].pop(0)
    elif fault == "missing":
        kube.secrets.clear()
    else:
        robot["name"] = "other"
    before = repr(kube.secrets)
    for _ in range(3):
        with pytest.raises((TimeoutError, PermissionError, RuntimeError)):
            provider.reconcile_harbor_robot(kube, value, harbor)
    assert len(harbor.robot_items) == 1
    assert repr(kube.secrets) == before
    assert robot["disable"] == (fault == "disabled")


def test_harbor_robot_bounded_rotation_and_retry_slot(monkeypatch):
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10,
                                            "robotDurationDays": 90}, "pull")
    first = provider.reconcile_harbor_robot(kube, value, harbor)
    harbor.robot_items[0]["expires_at"] = 1
    attempted = []
    create = harbor.create_robot

    def interrupted(project, name, *args, **kwargs):
        attempted.append(name)
        raise TimeoutError("ambiguous create")
    monkeypatch.setattr(harbor, "create_robot", interrupted)
    for _ in range(2):
        with pytest.raises(TimeoutError):
            provider.reconcile_harbor_robot(kube, value, harbor)
    assert len(set(attempted)) == 1 and not harbor.robot_items[0]["disable"]
    monkeypatch.setattr(harbor, "create_robot", create)
    second = provider.reconcile_harbor_robot(kube, value, harbor)
    assert first["robotId"] != second["robotId"]
    assert harbor.robot_items[0]["disable"]
    assert provider.reconcile_harbor_robot(kube, value, harbor) == second
    assert len(harbor.robot_items) == 2


@pytest.mark.parametrize("plan", ["pull", "build-push"])
def test_registry_robot_lifecycle_preserves_binding(plan):
    kube, client = FakeKube("registry.harbor.v1"), FakeHarbor()
    item = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90}, plan)
    for lifecycle, phase in [("Requested", "Ready"), ("Suspended", "Suspended"),
                             ("Requested", "Ready"), ("Deleting", "Deleted")]:
        item["spec"]["lifecycle"] = lifecycle
        provider.reconcile_instance(kube, item, harbor_factory=lambda _: client)
        item["status"] = kube.status
        assert kube.status["phase"] == phase
        assert kube.status["access"]["robotId"] == 1
        assert kube.status["access"]["credentialVerified"] == (phase == "Ready")
        assert len(client.robot_items) == (2 if plan == "build-push" else 1)
        if plan == "build-push":
            assert kube.status["access"]["pullCredentialVerified"] == (phase == "Ready")
            assert client.robot(2)["disable"] == (phase != "Ready")
        assert client.robot(1)["disable"] == (phase != "Ready")


@pytest.mark.parametrize("fault", ["none", "omitted", "empty", "null", "unknown", "deny", "extra", "duplicate", "foreign", "stale", "probe", "expiry"])
def test_build_robot_migrates_only_exact_legacy_grant(fault, monkeypatch):
    kube, client = FakeKube("registry.harbor.v1"), FakeHarbor()
    item = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90}, "build-push")
    first = provider.reconcile_harbor_robot(kube, item, client)
    item["status"]["access"] = first
    before = repr(kube.secrets)
    row = client.robot(1)
    rule = row["permissions"][0]
    entries = rule["access"] = [{"resource": r, "action": a, "effect": "allow"} for r, a in provider.LEGACY_BUILD]
    if fault in ("omitted", "empty"):
        original = client.robot
        def native_read(robot_id):
            result = original(robot_id)
            for entry in result["permissions"][0]["access"]:
                if fault == "omitted":
                    entry.pop("effect", None)
                else:
                    entry["effect"] = ""
            return result
        monkeypatch.setattr(client, "robot", native_read)
    elif fault in ("null", "unknown"):
        entries[0]["effect"] = None if fault == "null" else "unknown"
    elif fault == "deny":
        entries[0]["effect"] = "deny"
    elif fault == "extra":
        entries.append({"resource": "tag", "action": "delete", "effect": "allow"})
    elif fault == "duplicate":
        entries.append(entries[0])
    elif fault == "foreign":
        rule["namespace"] = "other"
    elif fault == "stale":
        monkeypatch.setattr(client, "reconcile_robot_access", lambda *_: None)
    elif fault == "probe":
        client.probe_error = RuntimeError("denied")
    elif fault == "expiry":
        row["expires_at"] = 0
    if fault in ("none", "omitted", "empty"):
        for _ in range(2):
            assert provider.reconcile_harbor_robot(kube, item, client) == first
        actual = {(e["resource"], e["action"]) for e in rule["access"]}
        assert actual - set(provider.LEGACY_BUILD) == {
            ("artifact", "list"), ("project", "read"), ("accessory", "list"), ("artifact-addition", "read")}
    else:
        with pytest.raises((PermissionError, RuntimeError)):
            provider.reconcile_harbor_robot(kube, item, client)
        assert rule["access"] is entries
    assert len(client.robot_items) == 1 and repr(kube.secrets) == before


def test_registry_failure_invalidates_prior_verification(monkeypatch):
    kube = FakeKube("registry.harbor.v1")
    item = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90}, "build-push")
    item["status"]["access"] = {"robotCredentialRef": "opaque", "credentialVerified": True}
    monkeypatch.setattr(kube, "list", lambda _: [item])

    def denied(*_):
        raise provider.HarborError(401, "unauthorized")

    monkeypatch.setattr(provider, "reconcile_instance", denied)
    provider.run_once(kube)
    assert kube.status["phase"] == "Failed" and kube.status["reason"] == "Harbor provider HTTP 401"
    assert kube.status["access"] == {"credentialVerified": False, "pullCredentialVerified": False}

@pytest.mark.parametrize("fault", ["none", "foreign", "public", "quota", "missing", "denied"])
def test_project_observer_checks_live_scope_and_quota(fault, monkeypatch):
    kube, client = FakeKube("registry.harbor.v1"), FakeHarbor()
    item = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90}, "build-push")
    prior = provider.reconcile_harbor_robot(kube, item, client)
    item["status"]["access"] = prior
    kube.create("secrets", {"metadata": {"name": "harbor-acme-observer-v1"},
                "stringData": {"project": "other" if fault == "foreign" else "acme",
                               "username": "reader", "password": "fixture"}}, "credential-broker")
    robot = client.robot(1)
    def read(self, method, path):
        assert method == "GET" and self.username == "reader"
        if fault == "denied":
            raise PermissionError("denied")
        if path == "/projects/acme":
            return {"name": "acme", "metadata": {"public": fault == "public"}}
        if path == "/projects/acme/summary":
            return {} if fault == "missing" else {"quota": {"hard": {"storage": (9 if fault == "quota" else 10)*1024**3}}}
        assert path == "/robots/1"
        return robot
    monkeypatch.setattr(provider.HarborClient, "request", read)
    monkeypatch.setattr(client, "find_project", lambda *_: pytest.fail("operator fallback"))
    monkeypatch.setattr(client, "robot", lambda *_: pytest.fail("operator fallback"))
    if fault == "none":
        assert provider.reconcile_harbor_robot(kube, item, client) == prior
    else:
        with pytest.raises(PermissionError):
            provider.reconcile_harbor_robot(kube, item, client)


@pytest.mark.parametrize("change", ["valid", "missing", "blocked", "other", "unpublished", "ungranted", "wildcard"])
def test_native_model_admission_requires_publication_and_tenant_team(change):
    client = provider.LiteLLMAdmin("https://example.invalid", "admin-fixture")
    model = "example-v2"
    team = {"team_id": "re8ch-acme", "metadata": {"tenant_ref": "other" if change == "other" else "acme",
            "managed_by": "re8ch-tenant-provider"}, "blocked": change == "blocked",
            "models": {"wildcard": ["*"], "ungranted": []}.get(change, [model])}
    client.get = lambda path, query: {
        "/team/info": None if change == "missing" else {"team_info": team},
        "/v1/models": {"data": [] if change == "unpublished" else [{"id": model}]},
    }[path]
    client.request = lambda *_: pytest.fail("must not modify team grants")
    if change == "valid":
        client.ensure_team("re8ch-acme", "acme", [model], 1000)
    else:
        with pytest.raises(PermissionError):
            client.ensure_team("re8ch-acme", "acme", [model], 1000)


def test_model_visibility_uses_only_virtual_key():
    import io

    def opener(req, timeout):
        assert req.get_header("Authorization") == "Bearer virtual-fixture"
        return io.BytesIO(b'{"data":[{"id":"example-v2"}]}')

    client = provider.LiteLLMAdmin("https://example.invalid", "admin-fixture", opener)
    client.verify_key_models("virtual-fixture", ["example-v2"])
    with pytest.raises(PermissionError):
        client.verify_key_models("virtual-fixture", ["other"])


def test_retained_cube_internet_uses_guest_resolver(monkeypatch):
    client = provider.CubeSandboxAdmin("http://cube-api:3000", "test")
    monkeypatch.setattr(client, "list", lambda: [])
    monkeypatch.setattr(provider.socket, "gethostbyname", lambda host: "10.43.65.40")
    creates = []

    def request(method, path, payload=None):
        if method == "POST":
            creates.append(payload)
        return {"sandboxID": "sb-new", "state": "running"}

    monkeypatch.setattr(client, "request", request)
    for mode in ("internet", "restricted"):
        value = instance("sandbox.runtime.v1", {"ttlSeconds": 3600, "networkClass": mode,
                         "retentionClass": "checkpoint"}, "artifact-retained")
        value["metadata"]["uid"] = "uid-1"
        value["spec"]["tenantRef"] = "re8ch"
        client.ensure(value)
    assert creates[0]["allow_internet_access"] is True
    assert creates[0]["network"] == {"allowOut": ["10.43.65.40/32"]}
    assert creates[1]["allow_internet_access"] is False and "network" not in creates[1]

@pytest.mark.parametrize("fault", ["scope", "project", "identity", "missing"])
def test_invalid_workload_pull_binding_preserves_only_builder(fault):
    kube, client = FakeKube("registry.harbor.v1"), FakeHarbor()
    item = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90}, "build-push")
    provider.reconcile_instance(kube, item, harbor_factory=lambda _: client)
    item["status"] = kube.status
    prior = kube.status["access"]
    rule = client.robot(2)["permissions"][0]
    if fault == "scope":
        rule["access"].append({"resource": "repository", "action": "push"})
    elif fault == "project":
        rule["namespace"] = "other"
    elif fault == "identity":
        prior["pullRobotCredentialRef"] = prior["robotCredentialRef"]
    else:
        kube.secrets.pop(("credential-broker", "harbor-" + prior["pullRobotCredentialRef"].split("/")[-1]))
    provider.reconcile_instance(kube, item, harbor_factory=lambda _: client)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"]["credentialVerified"] is True
    assert kube.status["access"]["robotCredentialRef"] == prior["robotCredentialRef"]
    assert kube.status["access"]["pullCredentialVerified"] is False
    assert len(client.robot_items) == 2


def test_observer_project_waits_for_owner_pull_enrollment_without_admin_retry(monkeypatch):
    kube, client = FakeKube("registry.harbor.v1"), FakeHarbor()
    item = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 10, "robotDurationDays": 90}, "build-push")
    builder = provider.reconcile_harbor_robot(kube, item, client)
    item["status"]["access"] = builder
    with monkeypatch.context() as patches:
        patches.setattr(provider, "project_observer", lambda *_: client)
        patches.setattr(provider, "verify_observed_project", lambda *_: None)
        patches.setattr(client, "find_project", lambda *_: pytest.fail("unexpected admin request"))
        patches.setattr(client, "create_robot", lambda *a, **kw: pytest.fail("unexpected issuance"))
        for _ in range(2):
            provider.reconcile_instance(kube, item, harbor_factory=lambda _: client)
            item["status"] = kube.status
            assert kube.status["phase"] == "Ready"
            assert kube.status["access"] == {**builder, "pullCredentialVerified": False}
    staged = provider.reconcile_harbor_robot(kube, item, client, workload_pull=True)
    monkeypatch.setattr(provider, "project_observer", lambda *_: client)
    monkeypatch.setattr(provider, "verify_observed_project", lambda *_: None)
    monkeypatch.setattr(client, "find_project", lambda *_: pytest.fail("unexpected admin request"))
    provider.reconcile_instance(kube, item, harbor_factory=lambda _: client)
    assert kube.status["access"]["pullCredentialVerified"] is True
    assert kube.status["access"]["pullRobotCredentialRef"] == staged["robotCredentialRef"]
    assert len(client.robot_items) == 2


def test_catalog_verified_pull_only_projection_is_idempotent():
    kube = FakeKube("registry.harbor.v1")
    harbor = FakeHarbor()
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 1,
                                            "robotDurationDays": 7}, "build-push")
    value["metadata"].update(name="acme-build", namespace="acme-default")
    value["status"] = {"phase": "Ready", "access": provider.reconcile_harbor_robot(kube, value, harbor)}
    key = ("acme-default", "catalog-registry-pull")
    writes = []

    def request(method, path, body, content_type):
        assert method == "PATCH" and content_type == "application/apply-patch+yaml"
        assert path.startswith("/api/v1/namespaces/acme-default/secrets/catalog-registry-pull?")
        writes.append(path)
        kube.secrets[key] = body
        return body

    kube.request = request
    kube.patch_status = lambda plural, name, status, ns: setattr(kube, "status", status)
    for _ in range(2):
        provider.reconcile_instance(kube, value, harbor_factory=lambda _: harbor)
        value["status"] = kube.status
        access = kube.status["access"]
        assert access["pullSecretName"] == key[1]
        assert access["pullSecretNamespace"] == key[0]
        assert "token-never-returned" not in json.dumps(access)
    assert len(writes) == 1
    projected = kube.secrets[key]
    conf = json.loads(base64.b64decode(projected["data"][".dockerconfigjson"]))
    user = base64.b64decode(conf["auths"]["registry.re8ch.com"]["auth"]).split(b":")[0]
    assert user.decode() == harbor.robot(access["pullRobotId"])["name"]
    with pytest.raises(PermissionError):
        provider.project_catalog_pull(kube, value, access)
    projected["metadata"]["ownerReferences"] = []
    provider.reconcile_instance(kube, value, harbor_factory=lambda _: harbor)
    assert kube.status["access"]["pullCredentialVerified"] is False
    assert len(writes) == 1


def test_catalog_shared_pull_and_revocation(monkeypatch):
    kube = FakeKube("registry.harbor.v1")
    value = instance("registry.harbor.v1", {"project": "acme", "quotaGiB": 1,
                                            "robotDurationDays": 7}, "build-push")
    value["metadata"].update(name="acme-build", namespace="acme-default")
    supplier = instance("registry.harbor.v1", {"project": "re8ch"}, "build-push")
    supplier["spec"].update(tenantRef="re8ch", lifecycle="Requested")
    supplier["metadata"].update(uid="supplier-uid", generation=3)
    ref = "credential://harbor/re8ch/" + provider.uuid.uuid5(
        provider.uuid.NAMESPACE_URL, "harbor:re8ch:supplier-uid:tenant-robot").hex
    supplier["status"] = {"phase": "Ready", "observedGeneration": 3, "access": {
        "credentialVerified": True, "project": "re8ch", "robotCredentialRef": ref}}
    get = kube.get
    kube.get = lambda kind, *args: supplier if kind == "tenantserviceinstances" else get(kind, *args)
    kube.patch_status = lambda kind, name, status, ns: setattr(kube, "status", status)
    kube.request = lambda method, path, body, content: body
    with pytest.raises(PermissionError, match="grant"):
        provider.reconcile_instance(kube, value)
    monkeypatch.setattr(provider.control, "require_tenant_grant", lambda tenant, grant: None)
    provider.reconcile_instance(kube, value)
    value["status"] = kube.status
    assert kube.status["access"]["registryMode"] == "shared"
    assert ref not in json.dumps(kube.status)
    secret = kube.secrets["credential-broker", "harbor-workloads-acme"]
    secret["metadata"]["resourceVersion"] = "1"
    password = secret["data"]["password"]
    provider.reconcile_instance(kube, value)
    assert secret["data"]["password"] == password
    supplier["status"]["observedGeneration"] = 2
    with pytest.raises(PermissionError, match="supplier"):
        provider.reconcile_instance(kube, value)
    assert secret["data"]["password"] != password
    value["spec"]["lifecycle"] = "Suspended"
    provider.reconcile_instance(kube, value)
    assert kube.status["phase"] == "Suspended"
    assert not kube.status["access"]["pullCredentialVerified"]


def test_directory_projection_is_account_bound_rotates_once_and_can_be_withdrawn():
    class DirectoryProvider:
        def __init__(self):
            self.created = []
            self.native = {}

        def create_app_password(self, account_id, description, expires_at, permissions):
            ref = str(len(self.created) + 1)
            self.created.append((account_id, permissions, expires_at))
            self.native[ref] = {"id": ref, "description": description, "expiresAt": expires_at,
                                "permissions": {"@type": "Replace", "permissions": permissions}}
            return ref, "app_unit_" + ref

        def app_password(self, account_id, credential_id):
            return self.native.get(credential_id)

        def app_passwords(self, account_id):
            return []

        def destroy_app_password(self, account_id, credential_id):
            del self.native[credential_id]

    value = instance("collaboration.stalwart.v1", {"identityUserRef": IDENTITY_USER}, "member")
    other = instance("collaboration.stalwart.v1", {"identityUserRef": IDENTITY_USER}, "member")
    other["metadata"]["uid"] = "other-instance"
    client, kube = DirectoryProvider(), FakeKube("collaboration.stalwart.v1")

    def reconcile(item):
        return provider.reconcile_stalwart_credential(
            kube, item, client, "bot@acme.example", "account-42")

    def secret(item):
        return kube.secrets["credential-broker", provider.stalwart_credential_name(item)[0]]

    ref = reconcile(value)
    reconcile(other)
    end = (provider.datetime.now(provider.timezone.utc) + provider.timedelta(hours=4)).isoformat(
        timespec="seconds").replace("+00:00", "Z")
    grant = {"tenant": "acme", "subject": IDENTITY_USER, "workloadSubject": IDENTITY_USER,
             "accountID": "account-42", "instanceUID": value["metadata"]["uid"],
             "providerCredentialRef": ref, "expiresAt": end, "state": "Ready",
             "scopes": ["mail.read", "contacts.read", "contacts.write", "calendar.read", "calendar.subscribe"]}
    # Tenant parameters and annotations are not custody-authorized grants.
    value["spec"]["parameters"]["collaborationGrant"] = grant
    value["metadata"]["annotations"] = {"collaborationGrant": json.dumps(grant)}
    reconcile(value)
    assert len(client.created) == 2

    projection = base64.b64encode(json.dumps(grant).encode()).decode()
    for item in [value, other]:
        secret(item)["data"]["collaborationGrant"] = projection
        reconcile(item)
        reconcile(item)
    assert len(client.created) == 3
    base = provider.STALWART_APP_PASSWORD_PERMISSIONS
    _, rights, deadline = client.created[-1]
    assert set(rights) - set(base) == {"jmapContactCardCreate", "jmapContactCardUpdate",
            "jmapContactCardGet", "jmapContactCardQuery", "jmapAddressBookGet",
            "jmapCalendarGet", "jmapCalendarUpdate"}
    assert deadline == end
    assert client.created[1][1] == base
    assert set(client.native) == {"2", "3"}

    now = provider.datetime.now(provider.timezone.utc)
    for patch in [{"state": "Revoked"}, {"accountID": "wrong"}, {"tenant": "other"},
                  {"subject": "other"}, {"workloadSubject": "other"}, {"instanceUID": "wrong"},
                  {"providerCredentialRef": "other"}, {"expiresAt": "not-a-date"},
                  {"expiresAt": "2020-01-01T00:00:00Z"}, {"scopes": ["calendar.subscribe"]},
                  {"scopes": ["contacts.write"]}, {"scopes": ["contacts.read", "admin"]}]:
        data = {"accountID": "account-42", "collaborationGrant": json.dumps(grant | patch)}
        assert provider.stalwart_directory_grant(value, data, now) == (base, None)
    del secret(value)["data"]["collaborationGrant"]
    reconcile(value)
    reconcile(value)
    assert len(client.created) == 4 and client.created[-1][1] == base
    assert set(client.native) == {"2", "4"}


@pytest.fixture
def compocv_robot(monkeypatch):
    import uuid
    from unittest.mock import Mock

    uid, source_uid, target_uid = (str(uuid.uuid4()) for _ in range(3))
    slot = uuid.uuid5(uuid.NAMESPACE_URL, f"harbor:compocv:{uid}:tenant-robot").hex
    ref = "credential://harbor/compocv/" + slot
    target = instance("registry.harbor.v1", {"project": "compocv", "quotaGiB": 10, "robotDurationDays": 90},
                      "build-push")
    target["metadata"].update(name="compocv-processor-promotion", namespace="compocv-default", uid=uid,
                              labels={"tenancy.re8ch.com/tenant": "compocv"})
    target["spec"]["tenantRef"] = "compocv"
    target["status"] = dict(phase="Ready", observedGeneration=1,
                            access=dict(credentialVerified=True, robotCredentialRef=ref, robotId=12))
    pins = dict(instanceUID=uid, sourceUID=source_uid, sourceVersion="35", targetUID=target_uid,
                targetVersion="19", issuedAt=int(provider.time.time()), expiresAt=int(provider.time.time())+180)
    labels = {"credentials.re8ch.com/" + key: value for key, value in {
        "provider": "harbor", "tenant": "compocv", "project": "compocv",
        "type": "robot", "plan": "build-push", "instance-uid": uid}.items()}
    origin = dict(uid=source_uid, resourceVersion="35", namespace="credential-broker",
                  name="harbor-" + slot, labels=labels)
    data = {k: base64.b64encode(v.encode()).decode() for k, v in {
        "username": "robot$compocv+fixture", "password": "synthetic", "project": "compocv", "robot_id": "12"}.items()}
    source = {"type": "Opaque", "metadata": origin, "data": data}
    kube = Mock()
    kube.get.return_value = source
    monkeypatch.setattr(provider, "project_observer", lambda *_: None)
    kube.list.return_value = [{"metadata": {"name": "compocv"}, "spec": {"lifecycle": "Active"}}]
    monkeypatch.setattr(provider.control, "KUBE", kube)
    monkeypatch.setattr(provider, "_promotion_attempt", None)
    monkeypatch.setenv("COMPOCV_PROMOTION_WINDOW", json.dumps(pins))
    return kube, target, source, ref, pins


def test_compocv_projection_only_after_real_provider_validation(compocv_robot):
    from unittest.mock import Mock
    kube, target, source, ref, pins = compocv_robot
    client = Mock()
    client.find_project.return_value = {"project_id": 9, "metadata": {"public": False}}
    actions = [{"resource": r, "action": a} for r, a in provider.ROBOT_ACCESS["build-push"]]
    client.robot.return_value = dict(id=12, name="robot$compocv+fixture", level="project", disable=False,
        description="RE8CH tenant-owned robot for " + pins["instanceUID"], expires_at=4102444800,
        permissions=[{"kind": "project", "namespace": "compocv", "access": actions}])
    client.probe_robot_credential.side_effect = RuntimeError("probe denied")
    with pytest.raises(RuntimeError, match="probe denied"):
        provider.reconcile_harbor_robot(kube, target, client)
    kube.request.assert_not_called()
    client.probe_robot_credential.side_effect = None
    for _ in range(2):
        access = provider.reconcile_harbor_robot(kube, target, client)
        assert access["credentialMaterialReturned"] is False and "synthetic" not in json.dumps(access)
    kube.request.assert_called_once()
    method, path, patch, media = kube.request.call_args.args
    assert (method, path, media) == ("PATCH", "/api/v1/namespaces/tenant-infrastructure/secrets/registry-promotion-binding",
                                     "application/json-patch+json")
    assert [op["op"] for op in patch] == ["test"]*5 + ["replace"]
    assert patch[0]["value"] == pins["targetUID"] and patch[1]["value"] == "19"
    assert patch[2]["value"]["credentials.re8ch.com/repository"] == "processor-compocv-api"
    assert patch[3]["value"] == "Opaque" and patch[4]["value"] == {"pending": "MQ=="}
    assert set(patch[5]["value"]) == {"username", "password", "binding-ref"}
    assert base64.b64decode(patch[5]["value"]["binding-ref"]).decode() == ref
    assert all(call.args[2] == "credential-broker" for call in kube.get.call_args_list)


@pytest.mark.parametrize("change", ["wrong-source", "stale", "pull", "not-ready", "unverified", "human", "moved"])
def test_compocv_slot_denies_drift(compocv_robot, change):
    kube, target, source, ref, pins = compocv_robot
    if change == "wrong-source":
        source["metadata"]["uid"] = pins["targetUID"]
    elif change == "stale":
        source["metadata"]["resourceVersion"] = "36"
    elif change == "pull":
        source["metadata"]["labels"]["credentials.re8ch.com/plan"] = "pull"
    elif change == "not-ready":
        target["status"]["phase"] = "Suspended"
    elif change == "unverified":
        target["status"]["access"]["credentialVerified"] = False
    elif change == "human":
        target["spec"]["parameters"]["identityUserRef"] = IDENTITY_USER
    else:
        target["metadata"]["uid"] = pins["sourceUID"]
    with pytest.raises(PermissionError):
        provider.project_verified_compocv(kube, target, source, ref, 12)
    kube.request.assert_not_called()


def test_compocv_projection_off_by_default_and_no_replay(compocv_robot, monkeypatch):
    kube, target, source, ref, pins = compocv_robot
    monkeypatch.delenv("COMPOCV_PROMOTION_WINDOW")
    provider.project_verified_compocv(kube, target, source, ref, 12)
    monkeypatch.setenv("COMPOCV_PROMOTION_WINDOW", json.dumps(dict(pins, issuedAt=1, expiresAt=2)))
    provider.project_verified_compocv(kube, target, source, ref, 12)
    monkeypatch.setenv("COMPOCV_PROMOTION_WINDOW", json.dumps(pins))
    target["metadata"]["name"] = "compocv-build"
    provider.project_verified_compocv(kube, target, source, ref, 12)
    kube.request.assert_not_called()
    target["metadata"]["name"] = "compocv-processor-promotion"
    kube.request.side_effect = RuntimeError("synthetic")
    with pytest.raises(RuntimeError, match="require owner review") as error:
        provider.project_verified_compocv(kube, target, source, ref, 12)
    assert "synthetic" not in str(error.value)
    provider.project_verified_compocv(kube, target, source, ref, 12)
    kube.request.assert_called_once()


def test_compocv_review_rbac_has_only_one_patch_target():
    import yaml
    role, binding = yaml.safe_load_all((ROOT/"operations/tenant-provider-acceptance/compocv/promotion-slot-review.yaml").read_text())
    assert role["rules"] == [dict(apiGroups=[""], resources=["secrets"], resourceNames=["registry-promotion-binding"],
                                  verbs=["patch"])]
    assert role["metadata"] == binding["metadata"] == dict(name="compocv-promotion-slot", namespace="tenant-infrastructure")
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    assert binding["subjects"] == [dict(kind="ServiceAccount", name="tenant-provider-reconciler", namespace="tenant-infrastructure")]
