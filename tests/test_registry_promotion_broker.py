import importlib.util
import sqlite3
import sys
import json
import os
import socket
import struct
import threading
from pathlib import Path

import pytest


PATH = Path(__file__).parents[1] / "operations/registry-promotion-broker/registry_promotion_runtime.py"
SPEC = importlib.util.spec_from_file_location("registry_promotion_runtime", PATH)
BROKER = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
sys.modules[SPEC.name] = BROKER
SPEC.loader.exec_module(BROKER)

SERVER_PATH = Path(__file__).parents[1] / "operations/registry-promotion-broker/server.py"
SERVER_SPEC = importlib.util.spec_from_file_location("registry_promotion_server", SERVER_PATH)
SERVER = importlib.util.module_from_spec(SERVER_SPEC)
assert SERVER_SPEC.loader
sys.modules[SERVER_SPEC.name] = SERVER
SERVER_SPEC.loader.exec_module(SERVER)

CLIENT_PATH = Path(__file__).parents[1] / "operations/releases/registry_promotion_client.py"
CLIENT_SPEC = importlib.util.spec_from_file_location("registry_promotion_client", CLIENT_PATH)
CLIENT = importlib.util.module_from_spec(CLIENT_SPEC)
assert CLIENT_SPEC.loader
sys.modules[CLIENT_SPEC.name] = CLIENT
CLIENT_SPEC.loader.exec_module(CLIENT)

PROVIDER_PATH = Path(__file__).parents[1] / "operations/registry-promotion-broker/provider.py"
PROVIDER_SPEC = importlib.util.spec_from_file_location("registry_promotion_provider", PROVIDER_PATH)
PROVIDER = importlib.util.module_from_spec(PROVIDER_SPEC)
assert PROVIDER_SPEC.loader
sys.modules[PROVIDER_SPEC.name] = PROVIDER
PROVIDER_SPEC.loader.exec_module(PROVIDER)

SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
WORKFLOW = ".github/workflows/harbor-supply-chain-promote.yml"


class FixturePolicy(BROKER.IdentityPolicy):
    """Isolate existing state machine tests from the separate grant checks."""
    def authorize(self, identity, request, now):
        pass


class Provider:
    def __init__(self):
        self.calls = []

    def exchange(self, **request):
        self.calls.append(request)
        return {"token": "bounded-registry-token", "expiresAt": 1_000_300}


def claims(**changes):
    value = {
        "iss": BROKER.ISSUER,
        "aud": BROKER.AUDIENCE,
        "repository": "re8ch/service-backend",
        "repository_owner": "re8ch",
        "ref": BROKER.MAIN_REF,
        "workflow_ref": f"re8ch/service-backend/{WORKFLOW}@{BROKER.MAIN_REF}",
        "workflow_sha": SHA,
        "sha": SHA,
        "environment": "production",
        "event_name": "workflow_dispatch",
        "ref_type": "branch",
        "sub": "repo:re8ch/service-backend:environment:production",
        "actor": "release-bot",
        "actor_id": "1234",
        "run_id": "47226944231",
        "run_attempt": "1",
    }
    value.update(changes)
    return value


def request(**changes):
    value = {
        "bindingRef": "credential://harbor/re8ch/" + "c" * 32,
        "source": "ghcr.io/re8ch/harbor-supply-chain-worker@" + DIGEST,
        "targetRepository": "registry.re8ch.com/image/re8ch/harbor-supply-chain",
        "idempotencyKey": "promotion-run-47226944231-1",
        "ttlSeconds": 300,
    }
    value.update(changes)
    return value


@pytest.fixture
def service():
    provider = Provider()
    policy = FixturePolicy("re8ch/service-backend", WORKFLOW, SHA)
    return BROKER.PromotionBroker(sqlite3.connect(":memory:"), provider, policy,
                                  now=lambda: 1_000_000), provider


def authorize(service, identity=None, body=None):
    broker, _ = service
    identity, body = identity or claims(), body or request()
    plan = broker.plan(identity, body)
    return broker.apply(identity, body, plan["planHash"])


def test_plan_apply_exchange_is_single_use_and_secret_free_at_rest(service):
    broker, provider = service
    created = authorize(service)
    assert created["credentialMaterialReturned"] is False
    result = broker.exchange(claims(), created["sessionRef"])
    assert result["tokenType"] == "Bearer"
    assert result["token"] == "bounded-registry-token"
    assert result["reusableProviderCredentialReturned"] is False
    assert provider.calls == [{
        "binding_ref": request()["bindingRef"],
        "target_repository": request()["targetRepository"],
        "source_digest": DIGEST,
        "ttl_seconds": 300,
    }]
    with pytest.raises(BROKER.Denied, match="session_replay"):
        broker.exchange(claims(), created["sessionRef"])
    stored = broker.db.execute("select request_json,identity_json from sessions").fetchone()
    audit = "".join(row[0] for row in broker.db.execute("select receipt_json from audit"))
    assert "bounded-registry-token" not in stored[0] + stored[1] + audit


def test_idempotency_replays_exact_request_but_rejects_changed_digest(service):
    first = authorize(service)
    second = authorize(service)
    assert second["sessionRef"] == first["sessionRef"]
    assert second["idempotentReplay"] is True
    changed = request(source="ghcr.io/re8ch/harbor-supply-chain-worker@sha256:" + "d" * 64)
    plan = service[0].plan(claims(), changed)
    with pytest.raises(BROKER.Denied, match="idempotency_conflict"):
        service[0].apply(claims(), changed, plan["planHash"])


@pytest.mark.parametrize(("change", "code"), [
    ({"event_name": "pull_request"}, "identity_event_name"),
    ({"ref": "refs/pull/12/merge"}, "identity_ref"),
    ({"repository": "fork/service-backend"}, "identity_repository"),
    ({"workflow_ref": "re8ch/service-backend/.github/workflows/other.yml@refs/heads/main"}, "identity_workflow_ref"),
    ({"workflow_sha": "d" * 40}, "identity_workflow_sha"),
    ({"environment": "preview"}, "identity_environment"),
    ({"aud": "https://kube-api.re8ch.com"}, "identity_aud"),
    ({"sub": "repo:fork/service-backend:environment:production"}, "identity_sub"),
])
def test_identity_denials_are_bounded(service, change, code):
    with pytest.raises(BROKER.Denied, match=code):
        service[0].plan(claims(**change), request())


@pytest.mark.parametrize(("change", "code"), [
    ({"bindingRef": "credential://harbor/other/" + "c" * 32}, "target_tenant"),
    ({"source": "ghcr.io/re8ch/worker:latest"}, "source_immutable_digest"),
    ({"targetRepository": "registry.re8ch.com/image/re8ch/worker:latest"}, "target_repository"),
    ({"targetRepository": "registry.re8ch.com/image/other/worker"}, "target_tenant"),
    ({"targetRepository": "registry.re8ch.com/image/re8ch/worker/../other"}, "target_repository"),
    ({"ttlSeconds": 601}, "ttl"),
])
def test_request_denials_are_bounded(service, change, code):
    with pytest.raises(BROKER.Denied, match=code):
        service[0].plan(claims(), request(**change))


def test_exchange_is_bound_to_run_attempt(service):
    created = authorize(service)
    with pytest.raises(BROKER.Denied, match="session_identity"):
        service[0].exchange(claims(run_attempt="2"), created["sessionRef"])


def test_expired_and_revoked_sessions_are_denied():
    clock = [1_000_000]
    provider = Provider()
    broker = BROKER.PromotionBroker(
        sqlite3.connect(":memory:"), provider,
        FixturePolicy("re8ch/service-backend", WORKFLOW, SHA), now=lambda: clock[0])
    plan = broker.plan(claims(), request())
    created = broker.apply(claims(), request(), plan["planHash"])
    broker.revoke(claims(), created["sessionRef"])
    with pytest.raises(BROKER.Denied, match="session_revoked"):
        broker.exchange(claims(), created["sessionRef"])

    other = request(idempotencyKey="promotion-run-47226944231-expired", ttlSeconds=60)
    plan = broker.plan(claims(), other)
    expired = broker.apply(claims(), other, plan["planHash"])
    clock[0] += 60
    with pytest.raises(BROKER.Denied, match="session_expired"):
        broker.exchange(claims(), expired["sessionRef"])


def test_apply_rejects_stale_or_tampered_plan(service):
    with pytest.raises(BROKER.Denied, match="plan_hash"):
        service[0].apply(claims(), request(), "sha256:" + "0" * 64)


def test_general_purpose_or_material_requests_are_rejected(service):
    body = request()
    body["returnPassword"] = True
    with pytest.raises(BROKER.Denied, match="request_fields"):
        service[0].plan(claims(), body)


def test_client_writes_only_isolated_owner_readable_docker_config(tmp_path):
    target = tmp_path / "docker"
    CLIENT.write_docker_config(target, "registry.re8ch.com", "ephemeral")
    config = target / "config.json"
    assert config.stat().st_mode & 0o777 == 0o600
    value = json.loads(config.read_text())
    assert set(value) == {"auths"}
    assert value["auths"]["registry.re8ch.com"] == {"registrytoken": "ephemeral"}
    with pytest.raises(FileExistsError):
        CLIENT.write_docker_config(target, "registry.re8ch.com", "replacement")
    assert json.loads(config.read_text()) == value


def test_reject_redirects_and_untrusted_endpoints(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError, match="redirects"):
        CLIENT.NoRedirect().redirect_request()
    monkeypatch.setattr(sys, "argv", ["client", "--endpoint", "https://example.invalid",
        "--binding-ref", request()["bindingRef"], "--source", request()["source"],
        "--target-repository", request()["targetRepository"], "--idempotency-key",
        request()["idempotencyKey"], "--docker-config", str(tmp_path)])
    with pytest.raises(RuntimeError, match="unexpected promotion endpoint"):
        CLIENT.main()


def test_unknown_provider_outcome_is_terminal_not_replayed():
    class FailingProvider:
        calls = 0

        def exchange(self, **_request):
            self.calls += 1
            raise TimeoutError("unknown provider outcome")

    provider = FailingProvider()
    broker = BROKER.PromotionBroker(
        sqlite3.connect(":memory:"), provider,
        FixturePolicy("re8ch/service-backend", WORKFLOW, SHA), now=lambda: 1_000_000)
    plan = broker.plan(claims(), request())
    created = broker.apply(claims(), request(), plan["planHash"])
    with pytest.raises(TimeoutError):
        broker.exchange(claims(), created["sessionRef"])
    with pytest.raises(BROKER.Denied, match="session_replay"):
        broker.exchange(claims(), created["sessionRef"])
    assert provider.calls == 1


def provider_request(**changes):
    value = {
        "version": 1,
        "operation": "registry-push-exchange",
        "binding_ref": request()["bindingRef"],
        "target_repository": request()["targetRepository"],
        "source_digest": DIGEST,
        "ttl_seconds": 300,
    }
    value.update(changes)
    return value


@pytest.mark.parametrize("repository", ["image/re8ch/harbor-supply-chain", "re8ch/mobile-control-gateway"])
def test_provider_exchanges_only_exact_repository_scope(repository):
    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return json.dumps({"token": "scoped-provider-token", "expires_in": 300}).encode()

    def opener(http, timeout):
        calls.append((http, timeout))
        return Response()

    provider = PROVIDER.HarborScopedTokenExchange(
        request()["bindingRef"], "robot", "provider-secret", opener=opener, now=lambda: 1_000_000)
    result = provider.exchange(provider_request(target_repository="registry.re8ch.com/" + repository))
    assert result == {"token": "scoped-provider-token", "expiresAt": 1_000_300}
    assert len(calls) == 1 and calls[0][1] == 5
    query = calls[0][0].full_url
    assert "scope=repository%3A" + repository.replace("/", "%2F") + "%3Apull%2Cpush" in query
    assert "provider-secret" not in query


@pytest.mark.parametrize(("change", "code"), [
    ({"binding_ref": "credential://harbor/other/" + "c" * 32}, "provider_binding"),
    ({"target_repository": "registry.re8ch.com/image/other/worker"}, "provider_target"),
    ({"source_digest": "sha256:bad"}, "provider_digest"),
    ({"ttl_seconds": 601}, "provider_ttl"),
])
def test_provider_denies_mismatched_exchange_before_network(change, code):
    provider = PROVIDER.HarborScopedTokenExchange(
        request()["bindingRef"], "robot", "provider-secret",
        opener=lambda *_args, **_kwargs: pytest.fail("denied request reached Harbor"))
    with pytest.raises(PermissionError, match=code):
        provider.exchange(provider_request(**change))


def test_provider_rejects_token_lifetime_beyond_broker_grant():
    class Response:
        def __enter__(self): return self
        def __exit__(self, *_args): return None
        def read(self): return json.dumps({"token": "scoped-provider-token", "expires_in": 301}).encode()

    provider = PROVIDER.HarborScopedTokenExchange(
        request()["bindingRef"], "robot", "provider-secret", opener=lambda *_args, **_kwargs: Response())
    with pytest.raises(RuntimeError, match="lifetime exceeds"):
        provider.exchange(provider_request())


def test_broker_provider_socket_protocol_is_bounded_and_secret_only_in_response():
    path = Path("/tmp") / f"re8ch-rpb-{os.getpid()}.sock"
    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(1)
    captured = []

    def serve_once():
        client, _ = listener.accept()
        with client:
            size = struct.unpack("!I", client.recv(4))[0]
            request_body = client.recv(size)
            captured.append(json.loads(request_body))
            response = json.dumps({"token": "socket-scoped-token", "expiresAt": 1_000_300}).encode()
            client.sendall(struct.pack("!I", len(response)) + response)
        listener.close()

    thread = threading.Thread(target=serve_once)
    thread.start()
    result = SERVER.SocketRegistryProvider(str(path)).exchange(
        binding_ref=request()["bindingRef"], target_repository=request()["targetRepository"],
        source_digest=DIGEST, ttl_seconds=300)
    thread.join(timeout=2)
    path.unlink(missing_ok=True)
    assert result == {"token": "socket-scoped-token", "expiresAt": 1_000_300}
    assert captured == [provider_request()]


def test_native_harbor_grant(tmp_path):
    path = tmp_path / "approval.json"
    policy = BROKER.IdentityPolicy("re8ch/service-backend", WORKFLOW, SHA, approval_path=str(path))
    broker = BROKER.PromotionBroker(sqlite3.connect(":memory:"), Provider(), policy, now=lambda: 1000000)
    body = request(targetRepository="registry.re8ch.com/re8ch/mobile-control-gateway",
                   source="ghcr.io/re8ch/mobile-control-gateway@" + DIGEST)
    approval = dict(repository="re8ch/service-backend", workflow=claims()["workflow_ref"],
                    workflowSha=SHA, environment="production", actorId="1234", runId="47226944231",
                    runAttempt="1", expiresAt=1000600, **{k:v for k,v in body.items() if k != "ttlSeconds"})
    with pytest.raises(BROKER.Denied, match="approval_unavailable"):
        broker.plan(claims(), body)
    path.write_text(json.dumps(approval))
    for change in (dict(source=body["source"][:-1]+"a"),
                   dict(targetRepository="registry.re8ch.com/re8ch/other"),
                   dict(bindingRef=body["bindingRef"][:-1]+"a"),
                   dict(idempotencyKey=body["idempotencyKey"]+"2")):
        with pytest.raises(BROKER.Denied, match="approval_mismatch"):
            broker.plan(claims(), {**body, **change})
    for change in (dict(actor_id="42"), dict(run_id="42"), dict(run_attempt="2")):
        with pytest.raises(BROKER.Denied, match="approval_mismatch"):
            broker.plan(claims(**change), body)
    plan = broker.plan(claims(), body)
    session = broker.apply(claims(), body, plan["planHash"])
    path.write_text(json.dumps(dict(approval, expiresAt=1000001)))
    with pytest.raises(BROKER.Denied, match="approval_expired"):
        broker.exchange(claims(), session["sessionRef"])
    path.write_text(json.dumps(approval))
    assert broker.exchange(claims(), session["sessionRef"])["repository"] == body["targetRepository"]
    with pytest.raises(BROKER.Denied, match="session_replay"):
        broker.exchange(claims(), session["sessionRef"])


def test_harbor_ui_is_not_a_broker(monkeypatch):
    from email.message import Message
    from io import BytesIO

    def response(request, timeout):
        assert request.full_url == CLIENT.AUDIENCE + "/healthz"
        result = BytesIO(b'{"status":"ok"}')
        result.status = 200
        result.headers = Message()
        result.headers["Content-Type"] = "text/html"
        return result

    monkeypatch.setattr(CLIENT, "open_request", response)
    with pytest.raises(RuntimeError, match="unavailable"):
        CLIENT.check_broker(CLIENT.AUDIENCE)


STAGING = PATH.parent / "staging"


def test_staged_registry_service_has_no_grants_or_cross_mounts():
    import yaml

    pvc, ingress, service_doc, deploy = yaml.safe_load_all((STAGING / "service.yaml").read_text())
    assert [doc["kind"] for doc in (pvc, ingress, service_doc, deploy)] == [
        "PersistentVolumeClaim", "NetworkPolicy", "Service", "Deployment"]
    pod = deploy["spec"]["template"]["spec"]
    assert deploy["spec"]["replicas"] == 1 and deploy["spec"]["strategy"]["type"] == "Recreate"
    assert not pod["automountServiceAccountToken"]
    assert service_doc["spec"]["type"] == "ClusterIP"
    assert ingress["spec"]["podSelector"]["matchLabels"] == service_doc["spec"]["selector"]
    peer, = ingress["spec"]["ingress"][0]["from"]
    assert peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "harbor"
    assert peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "proxy"
    broker, provider = pod["containers"]
    assert broker["image"] == provider["image"] and "@sha256:" in broker["image"]
    assert {v["name"] for v in provider["volumeMounts"]} == {"binding", "socket"}
    assert {v["name"] for v in broker["volumeMounts"]} == {"approval", "policy", "state", "socket"}
    assert all(c["securityContext"]["readOnlyRootFilesystem"] for c in (broker, provider))
    route, patch = yaml.safe_load_all((STAGING / "proxy.yaml").read_text())
    assert patch["metadata"] == {"name": "harbor-proxy", "namespace": "harbor"}
    container, = patch["spec"]["template"]["spec"]["containers"]
    assert set(container) == {"name", "volumeMounts"}
    mount, = container["volumeMounts"]
    assert mount["subPath"] in route["data"] and mount["readOnly"]
    config = route["data"][mount["subPath"]]
    assert config.count("location ") == 1 and "location ^~ /promotion-executor/" in config
    assert "proxy_next_upstream off;" in config


def test_http_promotion_with_provider_socket_and_exact_approval(tmp_path, monkeypatch):
    """No cluster, registry, GitHub key or tenant credential is required."""
    import contextlib
    import io
    import subprocess
    import tempfile
    import time
    import urllib.error
    import urllib.parse
    import yaml

    approval = tmp_path / "approval.json"
    policy = BROKER.IdentityPolicy("re8ch/service-backend", WORKFLOW, SHA, approval_path=str(approval))
    body = request()
    identity = claims()
    grant = dict(repository=identity["repository"], workflow=identity["workflow_ref"],
                 workflowSha=SHA, environment="production", actorId=identity["actor_id"],
                 runId=identity["run_id"], runAttempt="1", expiresAt=int(time.time()) + 900,
                 **{key: value for key, value in body.items() if key != "ttlSeconds"})
    scopes = []

    def harbor(req, timeout):
        scopes.extend(urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)["scope"])
        return io.BytesIO(b'{"token":"isolated-test-registry-bearer","expires_in":120}')

    class SyntheticIdentity:
        @staticmethod
        def verify(value):
            if value != "fixture":
                raise BROKER.Denied("identity")
            return identity

    def denied(endpoint, data, code, path="/v1/registry-promotions/plan"):
        with pytest.raises(urllib.error.HTTPError) as error:
            CLIENT.call(endpoint, path, "fixture", data)
        assert error.value.code == 403
        assert json.load(error.value)["error"] == code

    with contextlib.ExitStack() as cleanup:
        # Unix socket names are limited to 104 bytes on macOS.
        folder = cleanup.enter_context(tempfile.TemporaryDirectory(dir="/tmp"))
        path = Path(folder) / "provider.sock"
        provider = PROVIDER.HarborScopedTokenExchange(body["bindingRef"], "fixture", "fixture", opener=harbor)
        socket_server = PROVIDER.SocketServer(path, provider)
        thread = threading.Thread(target=socket_server.serve, daemon=True)
        thread.start()
        for _ in range(100):
            if path.is_socket():
                break
            time.sleep(.01)
        assert path.is_socket()
        db = sqlite3.connect(tmp_path / "state.db", check_same_thread=False)
        cleanup.callback(db.close)
        server = SERVER.HTTPServer(("127.0.0.1", 0), SERVER.Handler)
        cleanup.callback(server.server_close)
        server.verifier = SyntheticIdentity()
        server.broker = BROKER.PromotionBroker(db, SERVER.SocketRegistryProvider(str(path)), policy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cleanup.callback(server.shutdown)
        endpoint = "http://127.0.0.1:" + str(server.server_port)
        if nginx := os.getenv("PROMOTION_TEST_NGINX"):
            route, _ = yaml.safe_load_all((STAGING / "proxy.yaml").read_text())
            location = route["data"]["harbor.https.promotion.conf"].replace(
                "http://registry-promotion.tenant-infrastructure.svc.cluster.local:8080/", endpoint + "/")
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            config = tmp_path / "nginx.conf"
            config.write_text("daemon off; master_process off; pid nginx.pid; error_log stderr; events {} "
                              "http { access_log off; client_body_temp_path body; proxy_temp_path proxy; "
                              "fastcgi_temp_path fastcgi; uwsgi_temp_path uwsgi; scgi_temp_path scgi; "
                              f"server {{ listen 127.0.0.1:{port}; {location} location / {{ return 404; }} }} }}")
            process = subprocess.Popen([nginx, "-p", str(tmp_path), "-c", str(config), "-e", "stderr"])
            cleanup.callback(process.wait, timeout=5)
            cleanup.callback(process.terminate)
            for _ in range(100):
                with socket.socket() as probe:
                    if probe.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(.01)
            assert process.poll() is None
            endpoint = f"http://127.0.0.1:{port}/promotion-executor"
        monkeypatch.setattr(CLIENT, "AUDIENCE", endpoint)
        CLIENT.check_broker(endpoint)
        denied(endpoint, body, "approval_unavailable")
        approval.write_text(json.dumps(grant))
        denied(endpoint, dict(body, targetRepository=body["targetRepository"]+"-other"), "approval_mismatch")
        ref = CLIENT.authorize(endpoint, body, "fixture")
        exchange = f"/v1/registry-promotions/{ref}/exchange"
        result = CLIENT.call(endpoint, exchange, "fixture", {})
        assert result["repository"] == body["targetRepository"]
        assert result["token"] == "isolated-test-registry-bearer"
        denied(endpoint, {}, "session_replay", exchange)
        assert scopes == ["repository:image/re8ch/harbor-supply-chain:pull,push"]


def test_compocv_provider_never_requests_a_neighbor_repository():
    import io
    import urllib.parse

    ref = "credential://harbor/compocv/" + "b"*32
    scopes = []

    def opener(http, timeout):
        scopes.extend(urllib.parse.parse_qs(urllib.parse.urlsplit(http.full_url).query)["scope"])
        return io.BytesIO(b'{"token":"synthetic-scope-only","expires_in":60}')

    provider = PROVIDER.HarborScopedTokenExchange(ref, "fixture", "fixture", opener=opener)
    for path in ("compocv/other", "image/compocv/processor-compocv-api", "compocv/processor-compocv-api/extra"):
        with pytest.raises(PermissionError, match="provider_target"):
            provider.exchange(provider_request(binding_ref=ref, target_repository="registry.re8ch.com/" + path))
    provider.exchange(provider_request(binding_ref=ref,
                                       target_repository="registry.re8ch.com/compocv/processor-compocv-api"))
    assert scopes == ["repository:compocv/processor-compocv-api:pull,push"]
