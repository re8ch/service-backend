"""Regression cases for native tenant-machine identity and its durable custody."""
import base64
import copy
import importlib.util
import io
import json
import sys
import urllib.error
import urllib.parse
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
COMPONENT = ROOT / "clusters/re8ch/components/ai-operations"
sys.path.insert(0, str(COMPONENT))
SPEC = importlib.util.spec_from_file_location("grafana_machine_provider", COMPONENT / "tenant_provider_reconciler.py")
provider = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(provider)
sys.path.pop(0)

ORG = 14
ACCOUNT_ID = 22
TOKEN = "synthetic-machine-token"


def instance():
    return {
        "metadata": {"name": "acme-monitoring", "namespace": "acme-default",
                     "uid": "9d2a2d48-e6b1-4e67-bc60-af5a54f76128", "generation": 2,
                     "labels": {"tenancy.re8ch.com/tenant": "acme"}},
        "spec": {"tenantRef": "acme", "serviceClass": "observability.grafana.v1",
                 "plan": "viewer", "lifecycle": "Requested", "parameters": {
                     "humanLogin": "do-not-adopt-this-human", "identityUserRef": "11111111-1111-4111-8111-111111111111",
                     "datasourceRefs": ["app", "kube"], "folderRefs": []}},
        "status": {},
    }


def identity_names(value):
    key = uuid.uuid5(uuid.NAMESPACE_URL,
                    f"grafana:{value['spec']['tenantRef']}:{value['metadata']['uid']}:api").hex
    return key, "grafana-" + key, "siren-" + key


def http_error(code):
    return urllib.error.HTTPError("https://grafana.invalid/", code, "synthetic failure", {}, io.BytesIO(b""))


class Response:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.value).encode()


class IssuerStopped(BaseException):
    pass


class Custody:
    def __init__(self):
        self.secret = None
        self.create_mode = None
        self.patch_mode = None
        self.creates = 0

    def get(self, plural, name, namespace=None, api=None):
        assert (plural, namespace, api) == ("secrets", "credential-broker", "api/v1")
        if self.secret is None or self.secret["metadata"]["name"] != name:
            raise http_error(404)
        return copy.deepcopy(self.secret)

    def create(self, plural, value, namespace=None, api=None):
        assert (plural, namespace, api) == ("secrets", "credential-broker", "api/v1")
        self.creates += 1
        if self.create_mode == "reject_before_write":
            raise TimeoutError("synthetic broker timeout before persistence")
        if self.secret is not None:
            raise http_error(409)
        self.secret = {"metadata": copy.deepcopy(value["metadata"]),
                       "data": {k: base64.b64encode(v.encode()).decode()
                                for k, v in value["stringData"].items()}}
        self.secret["metadata"]["resourceVersion"] = "1"
        if self.create_mode == "race":
            self.secret["data"]["issuanceId"] = base64.b64encode(uuid.uuid4().hex.encode()).decode()
            raise http_error(409)
        if self.create_mode == "persist_then_stop":
            raise IssuerStopped()
        if self.create_mode == "persist_then_timeout":
            raise TimeoutError("synthetic broker timeout after persistence")
        return copy.deepcopy(self.secret)

    def patch(self, plural, name, value, namespace=None, api=None):
        current = self.get(plural, name, namespace, api)
        assert value["metadata"]["resourceVersion"] == current["metadata"]["resourceVersion"]
        state = value["stringData"]["state"]
        if self.patch_mode == (state, "stop_before"):
            raise IssuerStopped()
        self.secret["data"].update({k: base64.b64encode(v.encode()).decode()
                                    for k, v in value["stringData"].items()})
        self.secret["metadata"]["resourceVersion"] = str(int(current["metadata"]["resourceVersion"]) + 1)
        if self.patch_mode == (state, "stop_after"):
            raise IssuerStopped()
        if self.patch_mode == (state, "timeout_after"):
            raise TimeoutError("synthetic broker timeout after patch persistence")
        return copy.deepcopy(self.secret)


class NativeGrafana:
    """Serve the actual GrafanaAdmin HTTP adapter, including Bearer denial probes."""
    def __init__(self, value):
        self.instance = value
        self.account = None
        self.calls = []
        self.token_creates = 0
        self.token_principal = {"id": ACCOUNT_ID, "orgId": ORG, "isGrafanaAdmin": False,
                                "isServiceAccount": True}
        self.foreign_org_visible = False

    def client(self):
        return provider.GrafanaAdmin("https://grafana.invalid", "operator", "synthetic-admin", self.open)

    def open(self, request, timeout):
        assert timeout == 30
        parsed = urllib.parse.urlsplit(request.full_url)
        path, method = parsed.path, request.method
        authorization = request.get_header("Authorization", "")
        bearer = authorization.startswith("Bearer ")
        payload = json.loads(request.data) if request.data else None
        self.calls.append((method, path, bearer, payload))
        if bearer:
            assert authorization == "Bearer " + TOKEN
            if path == "/api/org":
                return Response({"id": self.token_principal["orgId"]})
            if path == "/api/user":
                return Response(dict(self.token_principal))
            if path == "/api/orgs/1":
                if self.foreign_org_visible:
                    return Response({"id": 1})
                raise http_error(403)
            raise AssertionError(f"unexpected Bearer operation {method} {path}")
        assert authorization.startswith("Basic ")
        org_header = request.get_header("X-grafana-org-id")
        if path.startswith("/api/serviceaccounts"):
            assert org_header == str(ORG)
        if path.startswith("/api/orgs/name/"):
            name = provider.auto_grafana_name("acme", self.instance["metadata"]["namespace"])
            return Response({"id": ORG, "name": name})
        if path == "/api/serviceaccounts/search":
            return Response({"serviceAccounts": [dict(self.account)] if self.account else [], "totalCount": int(self.account is not None)})
        if method == "POST" and path == "/api/serviceaccounts":
            assert self.account is None
            assert payload["role"] == "Viewer"
            self.account = {"id": ACCOUNT_ID, "name": payload["name"], "orgId": ORG,
                            "role": "Viewer", "isDisabled": False}
            return Response(dict(self.account))
        if method == "POST" and path == f"/api/serviceaccounts/{ACCOUNT_ID}/tokens":
            self.token_creates += 1
            return Response({"id": 31, "key": TOKEN, "name": payload["name"]})
        if path == f"/api/serviceaccounts/{ACCOUNT_ID}":
            if self.account is None:
                raise http_error(404)
            if method == "GET":
                return Response(dict(self.account))
            if method == "PATCH":
                self.account.update(payload)
                return Response(dict(self.account))
            if method == "DELETE":
                self.account = None
                return Response({"message": "deleted"})
        raise AssertionError(f"unexpected administrator operation {method} {path}")


def seeded(value=None):
    value = value or instance()
    key, secret_name, account_name = identity_names(value)
    kube = Custody()
    backend = NativeGrafana(value)
    backend.account = {"id": ACCOUNT_ID, "name": account_name, "orgId": ORG,
                       "role": "Viewer", "isDisabled": False}
    material = {"token": TOKEN, "project": str(ORG), "serviceAccountId": str(ACCOUNT_ID), "accountName": account_name}
    kube.secret = {"metadata": {"name": secret_name, "namespace": "credential-broker", "labels": {
        "credentials.re8ch.com/provider": "grafana", "credentials.re8ch.com/tenant": "acme",
        "credentials.re8ch.com/type": "service-account", "credentials.re8ch.com/instance": value["metadata"]["uid"]}},
        "data": {k: base64.b64encode(v.encode()).decode() for k, v in material.items()}}
    return value, kube, backend


def test_new_machine_identity_uses_native_viewer_scope_and_retry_reuses_custody():
    value, kube = instance(), Custody()
    backend = NativeGrafana(value)
    access = provider.grafana_machine_access(kube, value, backend.client(), ORG)
    assert access["authentication"] == "service-account"
    assert access["serviceAccountId"] == ACCOUNT_ID
    assert access["apiCredentialRef"] == "credential://grafana/acme/" + identity_names(value)[0]
    assert provider.grafana_machine_access(kube, value, backend.client(), ORG) == access
    assert backend.token_creates == 1
    assert kube.creates == 1
    assert ("GET", "/api/user", True, None) in backend.calls
    assert ("GET", "/api/orgs/1", True, None) in backend.calls
    assert not any("/api/users" in path or "/api/admin/users" in path for _, path, _, _ in backend.calls)


@pytest.mark.parametrize("change", [
    {"id": ACCOUNT_ID + 1}, {"orgId": ORG + 1}, {"isGrafanaAdmin": True},
])
def test_same_org_wrong_principal_and_privileged_token_do_not_become_ready(change):
    value, kube, backend = seeded()
    backend.token_principal.update(change)
    with pytest.raises((PermissionError, RuntimeError)):
        provider.grafana_machine_access(kube, value, backend.client(), ORG)


def test_token_that_can_read_main_org_is_rejected():
    value, kube, backend = seeded()
    backend.foreign_org_visible = True
    with pytest.raises((PermissionError, RuntimeError)):
        provider.grafana_machine_access(kube, value, backend.client(), ORG)


@pytest.mark.parametrize("role", ["Viewer", "Editor", "Admin"])
def test_revocation_uses_owned_machine_record_even_after_permission_drift(role):
    value, kube, backend = seeded()
    backend.account["role"] = role
    provider.revoke_grafana_machine(kube, value, backend.client(), ORG)
    assert backend.account["isDisabled"] is True
    assert ("GET", f"/api/serviceaccounts/{ACCOUNT_ID}", False, None) in backend.calls


@pytest.mark.parametrize("lifecycle", ["Suspended", "Deleting"])
def test_machine_created_before_ready_status_is_still_revoked(lifecycle, monkeypatch):
    value, kube, backend = seeded()
    value["spec"]["lifecycle"] = lifecycle
    value["status"] = {}  # Native creation persisted, status publication never happened.
    monkeypatch.delenv("GRAFANA_TENANT_BINDINGS_JSON", raising=False)
    provider.revoke_grafana(value, backend.client(), kube=kube)
    assert backend.account["isDisabled"] is True
    assert not any("/api/users" in path or "/api/admin/users" in path for _, path, _, _ in backend.calls)


@pytest.mark.parametrize("field,value", [
    ("credentials.re8ch.com/tenant", "other"),
    ("credentials.re8ch.com/instance", "another-instance"),
    ("credentials.re8ch.com/type", "human"),
])
def test_unowned_custody_never_mutates_a_native_account(field, value):
    instance_value, kube, backend = seeded()
    kube.secret["metadata"]["labels"][field] = value
    with pytest.raises(PermissionError):
        provider.revoke_grafana_machine(kube, instance_value, backend.client(), ORG)
    assert not any(method in {"PATCH", "DELETE", "POST"} for method, _, _, _ in backend.calls)


def test_lost_secret_write_response_reuses_the_persisted_exact_token():
    value, kube = instance(), Custody()
    backend = NativeGrafana(value)
    kube.create_mode = "persist_then_timeout"
    kube.patch_mode = ("ready", "timeout_after")
    access = provider.grafana_machine_access(kube, value, backend.client(), ORG)
    assert access["serviceAccountId"] == ACCOUNT_ID
    assert backend.account is not None
    assert backend.token_creates == 1
    assert not any(method == "DELETE" for method, _, _, _ in backend.calls)
    kube.create_mode = None
    assert provider.grafana_machine_access(kube, value, backend.client(), ORG) == access
    assert backend.token_creates == 1


def test_definite_secret_write_failure_does_not_leave_a_live_untracked_token():
    value, kube = instance(), Custody()
    backend = NativeGrafana(value)
    kube.create_mode = "reject_before_write"
    with pytest.raises((TimeoutError, RuntimeError)):
        provider.grafana_machine_access(kube, value, backend.client(), ORG)
    assert kube.secret is None
    assert backend.account is None
    assert backend.token_creates == 0


@pytest.mark.parametrize("stage,native_exists,pinned,token_count", [
    ("intent", False, False, 0),
    ("account", True, False, 0),
    ("pinned", True, True, 0),
    ("token", True, True, 1),
])
def test_interrupted_issuance_never_remints_and_revokes_only_pinned_id(stage, native_exists, pinned, token_count):
    value, kube = instance(), Custody()
    backend = NativeGrafana(value)
    if stage == "intent":
        kube.create_mode = "persist_then_stop"
    else:
        mode = {"account": ("allocating", "stop_before"), "pinned": ("allocating", "stop_after"),
                "token": ("ready", "stop_before")}
        kube.patch_mode = mode[stage]
    with pytest.raises(IssuerStopped):
        provider.grafana_machine_access(kube, value, backend.client(), ORG)
    identity = provider.grafana_machine_identity(value, ORG)
    record = provider.grafana_machine_secret(kube, identity, ORG)
    assert record["state"] == "allocating" and "token" not in record
    assert record.get("serviceAccountId") == (str(ACCOUNT_ID) if pinned else None)
    assert (backend.account is not None) == native_exists
    with pytest.raises(PermissionError, match="explicit recovery"):
        provider.grafana_machine_access(kube, value, backend.client(), ORG)
    assert backend.token_creates == token_count and kube.creates == 1
    if native_exists and not pinned:
        with pytest.raises(RuntimeError, match="cleanup pending"):
            provider.revoke_grafana(value, backend.client(), kube=kube)
        assert backend.account["isDisabled"] is False
    else:
        provider.revoke_grafana(value, backend.client(), kube=kube)
        if native_exists:
            assert backend.account["isDisabled"] is True
    assert not any(method == "DELETE" for method, _, _, _ in backend.calls)


def test_create_conflict_with_another_issuance_never_becomes_second_creator():
    value, kube = instance(), Custody()
    backend = NativeGrafana(value)
    kube.create_mode = "race"
    with pytest.raises(urllib.error.HTTPError, match="409"):
        provider.grafana_machine_access(kube, value, backend.client(), ORG)
    with pytest.raises(PermissionError, match="explicit recovery"):
        provider.grafana_machine_access(kube, value, backend.client(), ORG)
    assert not any(method in {"POST", "PATCH", "DELETE"} for method, _, _, _ in backend.calls)


@pytest.mark.parametrize("lifecycle", ["Requested", "Suspended", "Deleting"])
def test_revocation_before_status_survives_identity_denial_or_outage(lifecycle, monkeypatch):
    value, kube, backend = seeded()
    backend.account["name"] = "renamed-native-account"
    backend.account["role"] = "Admin"
    value["spec"]["lifecycle"] = lifecycle
    monkeypatch.delenv("GRAFANA_TENANT_BINDINGS_JSON", raising=False)
    monkeypatch.setattr(provider.control, "provider_service_spec", lambda *args: value["spec"]["parameters"])
    statuses = []
    kube.patch_status = lambda plural, name, status, namespace: statuses.append(status)

    class Identity:
        def human_email(self, *_):
            raise PermissionError("membership denied")

    def identity_factory():
        if lifecycle != "Requested":
            raise RuntimeError("identity store unavailable")
        return Identity()

    provider.reconcile_instance(kube, value, grafana_factory=lambda _: backend.client(), identity_factory=identity_factory)
    assert backend.account["isDisabled"] is True
    assert statuses[-1]["phase"] == ("Deleted" if lifecycle == "Deleting" else "Suspended")


@pytest.mark.parametrize("case", ["verified", "alias", "wrong_receipt", "missing", "admin", "foreign", "other_user", "conflict", "rebound", "missing_source"])
def test_siren_native_viewer_mapping(case, monkeypatch):
    monkeypatch.setattr(provider.control, "runtime_namespace", lambda tenant: "re8ch-default")
    value = instance()
    value["metadata"].update(name="re8ch-grafana", namespace="re8ch-default")
    value["spec"]["tenantRef"] = "re8ch"
    org = {"id": ORG, "name": "Tenant re8ch re8ch-default"}
    email = "viewer@example.org"
    sources = {provider.auto_metrics_id("re8ch", "re8ch-default", k) for k in ("app", "kube")}

    class Client:
        saved = None
        writes = 0

        def user(self, login):
            assert login == email
            return {"id": 13, "email": email, "login": "another" if case in ("alias", "other_user") else email}

        def request(self, method, path, payload=None, org_id=None, **kwargs):
            if path == f"/api/orgs/{ORG}/users":
                assert method == "GET"
                return [] if case == "missing" else [{"userId": 13, "orgId": 1 if case == "foreign" else ORG,
                    "role": "Admin" if case == "admin" else "Viewer", "email": email,
                    "login": "another" if case == "alias" else email}]
            assert org_id == ORG
            if path == "/api/dashboards/db":
                assert method == "POST" and payload["overwrite"] is False
                self.writes += 1
                self.saved = copy.deepcopy(payload)
                return {}
            assert method == "GET" and path == "/api/dashboards/uid/siren-tenant-overview"
            return {"dashboard": {"title": "unmanaged"}} if case == "conflict" else self.saved

    client = Client()
    if case == "rebound":
        value["status"]["access"] = {"webIdentity": {"nativeMembership": {"userId": 99}}}
    if case == "missing_source":
        sources.clear()
    def check():
        receipt = None
        if case in ("verified", "wrong_receipt"):
            subject = value["spec"]["parameters"]["identityUserRef"]
            receipt = provider.FederationBinding(provider.IDENTITY_OAUTH_ISSUER,
                "identity://pg-identity/" + subject, ORG, 13 if case == "verified" else 14)
        return provider.siren_viewer_dashboard(client, value, org, email, sources, verified_receipt=receipt)
    if case == "verified":
        web, url = check()
        assert web["nativeMembership"]["userId"] == 13 and not web["runtimeVerified"]
        assert url.endswith(f"?orgId={ORG}")
        value["status"]["access"] = {"webIdentity": web}
        assert check() == (web, url)
        assert client.writes == 1
        assert {p["datasource"]["uid"] for p in client.saved["dashboard"]["panels"]} == sources
    elif case == "alias":
        web, url = check()
        assert "nativeMembership" not in web and not web["runtimeVerified"]
        assert client.writes == 1 and url.endswith(f"?orgId={ORG}")
    elif case == "missing":
        assert "nativeMembership" not in check()[0]
        assert not client.writes
    else:
        with pytest.raises(PermissionError):
            check()
        assert not client.writes


def test_lean_federation_refinement():
    import itertools
    import shutil
    import subprocess

    if not shutil.which("lean"):
        pytest.skip("Lean toolchain unavailable")
    b = provider.FederationBinding("issuer", "subject", 2, 7)
    cases = [None, b, b._replace(issuer="other"), b._replace(subject="other"),
             b._replace(org=3), b._replace(user=8)]
    result = subprocess.run(["lean", "+leanprover/lean4:v4.28.0", "--run",
                             str(ROOT / "contracts/siren/Federation.lean")],
                            check=True, capture_output=True, text=True)
    actual = [str(provider.align_siren(b, viewer, receipt, old) == b).lower()
              for viewer, receipt, old in itertools.product([False, True], cases, cases)]
    assert result.stdout.splitlines() == actual
