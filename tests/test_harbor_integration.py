import importlib.util
import io
import json
import tempfile
import urllib.error
from pathlib import Path

import pytest
import yaml


MODULE = Path(__file__).parents[1] / "clusters/re8ch/components/ai-operations/harbor_integration.py"
spec = importlib.util.spec_from_file_location("harbor_integration", MODULE)
harbor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harbor)


class Response:
    def __init__(self, value, status=200):
        self.status = status
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.value).encode() if self.value is not None else b""


def test_pagination_and_sensitive_fields_are_redacted():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        if "page=1" in request.full_url:
            return Response([{"id": index, "token": "secret"} for index in range(100)])
        return Response([{"id": 101, "password": "secret"}])

    client = harbor.HarborClient("https://registry.example", "admin", "pw", opener)
    users = client.users()
    assert len(users) == 101
    assert users[0]["token"] == "[REDACTED]"
    assert users[-1]["password"] == "[REDACTED]"
    assert len(calls) == 2


def test_harbor_http_error_is_normalized_without_body_leak():
    def opener(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "forbidden", {}, io.BytesIO(b'{"errors":[{"message":"denied"}]}'))

    client = harbor.HarborClient("https://registry.example", "admin", "pw", opener)
    with pytest.raises(harbor.HarborError, match="denied") as error:
        client.projects()
    assert error.value.status == 403


def test_catalog_defaults_and_qwen_override():
    assert harbor.desired_tenant("ledger") == {"tenant": "ledger", "project": "ledger", "username": "ledger", "email": "ledger@re8ch.com", "role": "projectAdmin"}
    qwen = harbor.desired_tenant("qwen", {"harbor": {"project": "qianwen", "webUsername": "tianruoyou2022", "accountEmail": "85153954@qq.com"}})
    assert qwen["project"] == "qianwen"
    assert qwen["username"] == "tianruoyou2022"


def test_credential_reference_rejects_cross_tenant():
    store = harbor.KubernetesCredentialStore("credential-broker")
    reference = "credential://harbor/qwen/" + "a" * 32
    with pytest.raises(PermissionError, match="cross-tenant"):
        store.get(reference, "ledger")
    with pytest.raises(PermissionError, match="cross-tenant"):
        store.get("credential://grafana/qwen/" + "a" * 32, "ledger")


def test_dockerconfig_projection_removes_legacy_annotation_and_uses_ssa(monkeypatch):
    store = harbor.KubernetesCredentialStore("credential-broker")
    reference = "credential://harbor/ledger/" + "a" * 32
    monkeypatch.setattr(store, "get", lambda *_args: {"username": "robot", "password": "write-only"})
    calls = []

    class Result:
        def __init__(self, returncode=0, stderr=b""):
            self.returncode = returncode
            self.stderr = stderr

    def run(argv, **kwargs):
        calls.append((argv, kwargs.get("input")))
        return Result()

    monkeypatch.setattr(harbor.subprocess, "run", run)
    result = store.inject_dockerconfig(reference, "ledger", "re8ch-ledger", "harbor-ledger-pull", "registry.re8ch.com")
    assert calls[0][0][-5:] == ["get", "secret", "harbor-ledger-pull", "-o", "name"]
    assert calls[1][0][-4:] == ["secret", "harbor-ledger-pull", "kubectl.kubernetes.io/last-applied-configuration-", "--overwrite"]
    assert "--server-side" in calls[2][0]
    manifest = json.loads(calls[2][1])
    assert "annotations" not in manifest["metadata"]
    assert result == {"namespace": "re8ch-ledger", "secret": "harbor-ledger-pull", "credential_material_returned": False}


def test_harbor_project_quota_uses_native_quota_api():
    calls = []
    def opener(request, timeout):
        calls.append((request.method, request.full_url, json.loads(request.data) if request.data else None))
        if request.method == "GET":
            return Response([{"id": 9, "hard": {"storage": 1024**3}}])
        return Response({})
    client = harbor.HarborClient("https://registry.example", "admin", "pw", opener)
    assert client.ensure_project_quota(7, 10) is True
    assert calls[0][:2] == ("GET", "https://registry.example/api/v2.0/quotas?reference=project&reference_id=7")
    assert calls[1] == ("PUT", "https://registry.example/api/v2.0/quotas/9", {"hard": {"storage": 10 * 1024**3}})


def test_robot_suspend_uses_full_native_robot_update_without_secret():
    calls = []
    def opener(request, timeout):
        calls.append((request.method, json.loads(request.data) if request.data else None))
        if request.method == "GET":
            return Response({"id": 7, "name": "robot$acme+ci", "level": "project", "disable": False, "permissions": [{"kind": "project", "namespace": "acme", "access": [{"resource": "repository", "action": "pull"}]}], "secret": "never-copy"})
        return Response({})
    client = harbor.HarborClient("https://registry.example", "admin", "pw", opener)
    client.disable_robot(7, True)
    assert calls[1][0] == "PUT"
    assert calls[1][1]["disable"] is True
    assert calls[1][1]["permissions"][0]["namespace"] == "acme"
    assert "secret" not in calls[1][1]


def test_project_role_reconciles_existing_member_without_duplicate():
    calls = []
    def opener(request, timeout):
        calls.append((request.method, request.full_url, json.loads(request.data) if request.data else None))
        if request.method == "GET":
            return Response([{"id": 5, "role_id": 1, "entity_name": "acme"}])
        return Response({})
    client = harbor.HarborClient("https://registry.example", "admin", "pw", opener)
    assert client.ensure_project_role("acme", "acme", 1) is False
    assert len(calls) == 1
    assert client.ensure_project_role("acme", "acme", 3)
    assert calls[2] == ("PUT", "https://registry.example/api/v2.0/projects/acme/members/5", {"role_id": 3})


def test_redemption_is_short_lived_and_single_use():
    with tempfile.TemporaryDirectory() as directory:
        registry = harbor.RedemptionRegistry(Path(directory) / "broker.db", "https://tools.example", ttl_seconds=600)
        issued = registry.issue("credential://harbor/qwen/" + "b" * 32, "qwen")
        token = issued["redemption_url"].split("#", 1)[1]
        assert registry.consume(token) == ("credential://harbor/qwen/" + "b" * 32, "qwen")
        assert registry.consume(token) is None


def test_adoption_is_short_lived_and_single_use():
    with tempfile.TemporaryDirectory() as directory:
        registry = harbor.RedemptionRegistry(Path(directory) / "broker.db", "https://tools.example", ttl_seconds=600)
        issued = registry.issue_adoption("qwen")
        token = issued["adoption_url"].split("#", 1)[1]
        assert issued["adoption_url"].startswith("https://tools.example/credentials/adopt#")
        assert registry.consume_adoption(token) == "qwen"
        assert registry.consume_adoption(token) is None


def test_robot_templates_reject_unknown_permissions():
    client = harbor.HarborClient("https://registry.example", "admin", "pw", lambda *_a, **_k: Response({}))
    with pytest.raises(ValueError, match="permission"):
        client.create_robot("qwen", "bad", "system-admin", 30)


def test_robot_templates_allow_repository_listing_for_real_consumer_probe():
    calls = []
    def opener(request, timeout):
        calls.append(json.loads(request.data))
        return Response({"id": 7, "name": "robot$qwen+ci", "secret": "write-only"})
    client = harbor.HarborClient("https://registry.example", "admin", "pw", opener)
    client.create_robot("qwen", "ci", "pull", 30)
    assert {tuple(item.values()) for item in calls[0]["permissions"][0]["access"]} == {
        ("repository", "list", "allow"), ("repository", "pull", "allow")
    }


def test_native_supply_chain_endpoints_are_project_scoped():
    calls = []
    def opener(request, timeout):
        calls.append((request.method, request.full_url))
        return Response({} if request.method != "GET" or "accessories" not in request.full_url else [])
    client = harbor.HarborClient("https://registry.example", "robot", "pw", opener)
    client.artifact("qwen", "apps/api", "sha256:abc")
    client.accessories("qwen", "apps/api", "sha256:abc")
    client.vulnerability_report("qwen", "apps/api", "sha256:abc")
    client.sbom("qwen", "apps/api", "sha256:abc")
    assert all("/projects/qwen/repositories/apps%2Fapi/artifacts/sha256%3Aabc" in url for _, url in calls)


def test_harbor_catalog_covers_every_product_catalog_with_qwen_canonical_name():
    root = Path(__file__).parents[1]
    configured = json.loads((root / "clusters/re8ch/components/ai-operations/harbor-tenants.json").read_text())["tenants"]
    catalogs = {path.name for path in (root / "catalogs").iterdir() if path.is_dir() and path.name != "_shared"}
    catalogs.remove("qianwen")
    catalogs.add("qwen")
    assert set(configured) == catalogs | {"re8ch"}
    assert configured["re8ch"]["harbor"] == {"project": "re8ch", "webUsername": "harry", "accountEmail": "harry@re8ch.com"}
    assert configured["qwen"]["harbor"]["webUsername"] == "tianruoyou2022"


def test_broker_manifest_is_digest_pinned_and_admin_secret_is_runtime_only():
    root = Path(__file__).parents[1]
    documents = list(yaml.safe_load_all((root / "clusters/re8ch/components/ai-operations/platform.yaml").read_text()))
    deployments = {item["metadata"]["name"]: item for item in documents if item and item.get("kind") == "Deployment"}
    broker = deployments["harbor-credential-broker"]
    assert "@sha256:" in broker["spec"]["template"]["spec"]["containers"][0]["image"]
    broker_security = broker["spec"]["template"]["spec"]["securityContext"]
    assert broker_security["runAsNonRoot"] is True
    assert (broker_security["runAsUser"], broker_security["runAsGroup"]) == (100, 101)
    assert (broker_security["fsGroup"], broker_security["fsGroupChangePolicy"]) == (101, "OnRootMismatch")
    assert broker["spec"]["strategy"] == {"type": "Recreate"}
    assert broker["spec"]["template"]["spec"]["nodeSelector"] == {"kubernetes.io/hostname": "r640"}
    infra_env = deployments["cluster-infra-tool"]["spec"]["template"]["spec"]["containers"][0]["env"]
    password = next(item for item in infra_env if item["name"] == "HARBOR_ADMIN_PASSWORD")
    assert password["valueFrom"]["secretKeyRef"] == {"name": "cluster-infra-harbor", "key": "password", "optional": True}
    infra_spec = deployments["cluster-infra-tool"]["spec"]["template"]["spec"]
    assert infra_spec["imagePullSecrets"] == [{"name": "harbor-registry-pull"}]
    runtime = next(item for item in infra_spec["volumes"] if item["name"] == "runtime")
    assert runtime["secret"]["secretName"] == "cloud-platform-runtime"
    pvc = next(item for item in documents if item and item.get("kind") == "PersistentVolumeClaim" and item["metadata"]["name"] == "credential-broker-registry")
    assert pvc["spec"]["storageClassName"] == "rbd-r640"


def test_robot_update_preserves_identity_and_leaves_duration_and_secret_untouched():
    calls = []

    def opener(request, timeout):
        calls.append((request.method, request.full_url, json.loads(request.data)))
        return Response({})

    client = harbor.HarborClient("https://registry.example", "admin", "pw", opener)
    client.reconcile_robot_access({"id": 7, "name": "robot$acme+ci", "description": "managed",
                                   "level": "project", "duration": 90, "secret": "not-for-put"},
                                  "acme", "build-push")
    method, url, body = calls[0]
    assert method == "PUT" and url.endswith("/robots/7")
    assert set(body) == {"name", "level", "description", "disable", "permissions"}
    assert body["name"] == "robot$acme+ci" and body["disable"] is False
    rule, = body["permissions"]
    assert rule["namespace"] == "acme" and rule["kind"] == "project"
    assert all(e["effect"] == "allow" and e["action"] != "delete" for e in rule["access"])


@pytest.mark.parametrize("status", [200, 403, 502])
def test_robot_probe_checks_artifact_response_as_robot(status):
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        assert request.get_header("Authorization") == "Basic cm9ib3Q6cHc="
        if len(calls) == 1:
            return Response([{"name": "acme/app"}])
        if status == 403:
            raise urllib.error.HTTPError(request.full_url, 403, "denied", {}, io.BytesIO(b""))
        return Response([] if status == 200 else {})

    client = harbor.HarborClient("https://registry.example", "admin", "admin-only", opener)
    if status == 200:
        client.probe_robot_credential("robot", "pw", "acme", artifacts=True)
    else:
        with pytest.raises(RuntimeError, match=f"robot probe HTTP {status}"):
            client.probe_robot_credential("robot", "pw", "acme", artifacts=True)
    assert calls[-1].endswith("/projects/acme/repositories/app/artifacts?page_size=1")


def test_probe_nested_repo_public_gateway():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        assert request.get_header("Authorization") == "Basic cm9ib3Q6cHc="
        if len(calls) == 1:
            return Response([{"name": "acme/workloads/team/demo.v1"}])
        if len(calls) == 2:
            raise urllib.error.HTTPError(request.full_url, 404, "missing", {}, io.BytesIO(b""))
        return Response([])

    harbor.HarborClient("https://registry.example", "admin", "ignore", opener).probe_robot_credential(
        "robot", "pw", "acme", artifacts=True)
    assert len(calls) == 3
    assert calls[1].endswith("/projects/acme/repositories/workloads%2Fteam%2Fdemo.v1/artifacts?page_size=1")
    assert calls[2] == calls[1].replace("%2F", "%252F")


@pytest.mark.parametrize("method,status,repo,attempts", [
    ("GET", 404, "apps%2Fdemo", 2), ("GET", 404, "demo", 1),
    ("GET", 401, "apps%2Fdemo", 1), ("GET", 403, "apps%2Fdemo", 1),
    ("POST", 404, "apps%2Fdemo", 1), ("DELETE", 404, "apps%2Fdemo", 1),
    ("GET", 404, "..%2Fdemo", 1), ("GET", 404, "apps%252Fdemo", 1),
])
def test_nested_retry_is_bounded(method, status, repo, attempts):
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, status, "failure", {}, io.BytesIO(b""))

    client = harbor.HarborClient("https://registry.example", "robot", "pw", opener)
    with pytest.raises(harbor.HarborError) as exc:
        client.request(method, f"/projects/acme/repositories/{repo}/artifacts/sha256%3Aabc/accessories?page=1")
    assert exc.value.status == status
    assert len(calls) == attempts
    if attempts == 2:
        assert calls[1] == calls[0].replace("apps%2Fdemo", "apps%252Fdemo")
