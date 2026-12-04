"""Failure classification never substitutes for actual engine/check evidence."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_conformance_orphan_recovery import fixture, target, run

BASE = Path(__file__).parents[1] / "operations/api-conformance"
SCHEMA = {"openapi": "3.0.3", "info": {"title": "failure fixture", "version": "1"}, "paths": {
    "/health": {"get": {"operationId": "health", "responses": {"200": {"description": "ok",
        "content": {"application/json": {"schema": {"type": "object"}}}}}}}}}
RAW = json.dumps(SCHEMA).encode()


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(BASE))
    spec = importlib.util.spec_from_file_location("failure_runner", BASE / "runner.py")
    value = importlib.util.module_from_spec(spec); spec.loader.exec_module(value)
    t = {"repository": "fixture/service", "baseUrl": "https://fixture.invalid",
        "schema": {"url": "https://fixture.invalid/schema", "sha256": value.schema_digest(RAW)},
        "network": {"allowedHosts": ["fixture.invalid"]},
        "operations": {"readOperationIds": ["health"], "mutationOperationIds": []},
        "limits": {"maxExamples": 1, "maxRequests": 50, "ratePerSecond": 5, "timeoutSeconds": 60}}
    for key, v in {"TARGET_NAME": "fixture", "RUN_ID": "fixture-run", "RUN_MODE": "read",
                   "TARGET_JSON": json.dumps(t)}.items(): monkeypatch.setenv(key, v)
    monkeypatch.setattr(value, "fetch_schema", lambda _: RAW)
    return value, t


@pytest.mark.parametrize("failure,stage,error", [("fetch", "schema_fetch", "URLError"),
    ("digest", "schema_digest", "ContractError"), ("schema", "schema_validation", "ContractError")])
def test_pre_engine_failure_has_bound_receipt_without_case_execution(runner, monkeypatch, capsys, failure, stage, error):
    m, t = runner
    if failure == "fetch":
        def fetch(_): raise urllib.error.URLError("https://sensitive.invalid/?token=never")
        monkeypatch.setattr(m, "fetch_schema", fetch)
    elif failure == "digest": monkeypatch.setattr(m, "fetch_schema", lambda _: b"different")
    else:
        monkeypatch.setattr(m, "fetch_schema", lambda _: b"{")
        t["schema"]["sha256"] = m.schema_digest(b"{"); monkeypatch.setenv("TARGET_JSON", json.dumps(t))
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: pytest.fail("engine must not start"))
    assert m.main() == 1
    text = capsys.readouterr().out; report = json.loads(text)
    evidence = report["failureEvidence"]
    assert evidence["stage"] == stage and evidence["errorClass"] == error
    assert not evidence["engineStarted"] and not evidence["reportAvailable"]
    assert report["target"] == "fixture" and report["runId"] == "fixture-run"
    assert report["counts"]["generated"] == 0 and report["lifecycle"]["test"] == "not_run"
    assert "sensitive" not in text and "never" not in text and "https:" not in text
    if failure == "digest": assert evidence["observedSchemaSha256"] != evidence["expectedSchemaSha256"]


@pytest.mark.parametrize("failure,started,error", [("spawn", False, "FileNotFoundError"),
    ("timeout", True, "TimeoutExpired"), ("green_without_report", True, "IncompleteReport")])
def test_engine_attempt_is_not_engine_or_coverage_success(runner, monkeypatch, capsys, failure, started, error):
    m, _ = runner
    def engine(*a, **k):
        if failure == "spawn": raise FileNotFoundError("secret command")
        if failure == "timeout": raise subprocess.TimeoutExpired("secret command", 1)
        return subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(m.subprocess, "run", engine)
    assert m.main() == 1
    text = capsys.readouterr().out; report = json.loads(text); e = report["failureEvidence"]
    assert e["engineStarted"] is started and e["errorClass"] == error and not e["reportAvailable"]
    assert report["status"] == "failed" and report["counts"]["generated"] == 0
    assert "secret command" not in text


def owned_log(c, text, **extra):
    return c.PodLog(text, {"version": 1, "reportSource": "missing_pod", "jobUID": "job-uid",
        "podUID": "pod-uid", "containerExitCode": 1, "containerReason": "Error", **extra})


def test_legacy_failure_is_durable_before_publication_and_not_labeled_schema_drift(fixture, monkeypatch):
    c, api, _ = fixture; t = target(); api.targets["target"] = t
    r = run(c, t, phase="Running"); api.runs["run"] = r
    api.jobs[c.RUNNER_NAMESPACE]["run"] = {"metadata": {"name": "run", "uid": "job-uid"}, "status": {"failed": 1}}
    monkeypatch.setattr(c, "pod_log", lambda *a: owned_log(c, '{"version":1,"status":"failed","reason":"ContractError"}'))
    def publish(*args):
        evidence = api.runs["run"]["status"]["failureEvidence"]
        assert evidence["reportSource"] == "legacy_early_failure" and evidence["stage"] == "unknown"
        assert evidence["jobUID"] == "job-uid" and evidence["podUID"] == "pod-uid"
        assert "runner" not in evidence  # No invented engine phase or observed hash.
    monkeypatch.setattr(c, "publish", publish)
    c.collect_runs(api.targets)
    api.jobs[c.RUNNER_NAMESPACE].clear()
    assert api.runs["run"]["status"]["failureEvidence"]["errorClass"] == "ContractError"
    assert api.runs["run"]["status"]["result"]["status"] == "failed"


def test_structured_failure_survives_termination_fallback_without_leaking_extra_fields(fixture):
    c, _, _ = fixture; r = run(c, target())
    raw = c.failed_report(r)
    raw["failureEvidence"] = {"version": 1, "stage": "schema_digest", "errorClass": "ContractError",
        "engineStarted": False, "reportAvailable": False,
        "expectedSchemaSha256": "c" * 64, "observedSchemaSha256": "d" * 64}
    text = owned_log(c, "", reportSource="log_unavailable"); text.termination = json.dumps(raw)
    report, e = c.collected_report(r, text)
    assert report["status"] == "failed" and e["reportSource"] == "runner_failure_receipt"
    assert e["runner"]["observedSchemaSha256"] == "d" * 64
    raw["failureEvidence"]["exceptionText"] = "token=never"
    _, invalid = c.collected_report(r, owned_log(c, json.dumps(raw)))
    assert invalid["reportSource"] == "invalid_runner_evidence" and "never" not in json.dumps(invalid)
    assert "failureEvidence" not in c.delivery_record(r, report,
        {"repositoryId": "1", "ownerId": "2"}, "2099-01-01T00:00:00Z")["report"]["summary"]


@pytest.mark.parametrize("field,value", [("expectedSchemaSha256", "d" * 64),
    ("stage", "https://private.invalid/?token=never"), ("errorClass", "secret exception text"),
    ("engineStarted", True), ("reportAvailable", True), ("version", True)])
def test_diagnostic_receipt_rejects_stale_identity_or_invented_engine_evidence(fixture, field, value):
    c, _, _ = fixture; r = run(c, target()); raw = c.failed_report(r)
    raw["failureEvidence"] = {"version": 1, "stage": "schema_digest", "errorClass": "ContractError",
        "engineStarted": False, "reportAvailable": False,
        "expectedSchemaSha256": "c" * 64, "observedSchemaSha256": "d" * 64}
    raw["failureEvidence"][field] = value
    report, evidence = c.collected_report(r, owned_log(c, json.dumps(raw)))
    assert report["status"] == "failed" and evidence["reportSource"] == "invalid_runner_evidence"
    assert "runner" not in evidence and "secret exception text" not in json.dumps(evidence)


def test_no_engine_report_cannot_create_case_counters(fixture):
    c, _, _ = fixture; r = run(c, target()); raw = c.failed_report(r)
    raw["failureEvidence"] = {"version": 1, "stage": "schema_digest", "errorClass": "ContractError",
        "engineStarted": False, "reportAvailable": False,
        "expectedSchemaSha256": "c" * 64, "observedSchemaSha256": "d" * 64}
    raw["counts"]["generated"] = 1
    _, evidence = c.collected_report(r, owned_log(c, json.dumps(raw)))
    assert evidence["reportSource"] == "invalid_runner_evidence" and "runner" not in evidence


@pytest.mark.parametrize("fault", ["wrong_owner", "duplicate", "missing_uid", "running"])
def test_real_collection_rejects_unowned_or_nonterminal_pod_before_reading_log(fixture, monkeypatch, fault):
    c, _, _ = fixture
    job = {"metadata": {"name": "run", "uid": "job-uid"}}
    pod = {"metadata": {"name": "pod", "uid": "pod-uid", "ownerReferences": [
        {"kind": "Job", "name": "run", "uid": "job-uid", "controller": True}]},
        "status": {"containerStatuses": [{"name": "runner", "state": {"terminated": {"exitCode": 1, "reason": "Error"}}}]}}
    if fault == "wrong_owner": pod["metadata"]["ownerReferences"][0]["uid"] = "other"
    if fault == "missing_uid": del pod["metadata"]["uid"]
    if fault == "running": pod["status"]["containerStatuses"][0]["state"] = {"running": {}}
    monkeypatch.setattr(c, "kube_request", lambda *a: {"items": [pod, copy.deepcopy(pod)] if fault == "duplicate" else [pod]})
    text = c.pod_log("run", job)
    assert not text and text.evidence["reportSource"] in {"ambiguous_pod_ownership", "invalid_pod_identity", "missing_termination"}


def test_actual_pinned_engine_failure_retains_real_partial_counts(tmp_path):
    pytest.importorskip("schemathesis")
    import importlib.metadata
    assert importlib.metadata.version("schemathesis") == "4.29.1"
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
        "-out", str(cert), "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = RAW if self.path == "/schema" else b'"schema-violating-response"'
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def log_message(self, *_): pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    import hashlib
    url = f"https://localhost:{server.server_port}"
    t = {"repository": "fixture/service", "baseUrl": url,
        "schema": {"url": url + "/schema", "sha256": hashlib.sha256(RAW).hexdigest()},
        "network": {"allowedHosts": ["localhost"]}, "operations": {"readOperationIds": ["health"], "mutationOperationIds": []},
        "limits": {"maxExamples": 1, "maxRequests": 100, "ratePerSecond": 5, "timeoutSeconds": 60}}
    try:
        p = subprocess.run([sys.executable, str(BASE / "runner.py")], capture_output=True, text=True, timeout=40,
            env={**os.environ, "TARGET_JSON": json.dumps(t), "TARGET_NAME": "fixture", "RUN_ID": "fixture-run", "RUN_MODE": "read",
                 "SSL_CERT_FILE": str(cert), "REQUESTS_CA_BUNDLE": str(cert), "SEED": "4322"})
        assert p.returncode != 0
        report = json.loads(p.stdout); e = report["failureEvidence"]
        assert e["engineStarted"] and e["reportAvailable"] and e["stage"] == "engine"
        assert report["counts"]["generated"] > 0 and report["counts"]["operationsTested"] == 1
        assert report["counts"]["withFailures"] > 0 and report["status"] == "failed"
        assert "schema-violating-response" not in p.stdout
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_local_kubernetes_keeps_failure_evidence_after_job_and_pod_deletion(fixture, monkeypatch):
    """Actual API persistence/Pod lifecycle, with only the in-cluster log transport adapted."""
    config = os.environ.get("CONFORMANCE_FAILURE_TEST_KUBECONFIG")
    if not config:
        pytest.skip("requires explicitly selected isolated loopback Kubernetes API")
    import io
    import uuid
    import yaml
    c, _, _ = fixture
    command = ["kubectl", "--kubeconfig", config]
    def kube(*args, data=None):
        return subprocess.check_output([*command, *args], input=data, text=True, stderr=subprocess.PIPE)
    selected = json.loads(kube("config", "view", "--minify", "-o", "json"))
    from urllib.parse import urlsplit
    assert urlsplit(selected["clusters"][0]["cluster"]["server"]).hostname in {"127.0.0.1", "::1", "localhost"}
    assert "kind" in selected["contexts"][0]["name"]
    ns = "codex-4322-" + uuid.uuid4().hex[:8]
    def apply(value): return json.loads(kube("apply", "-f", "-", "-o", "json", data=json.dumps(value)))
    crd_name = "apiconformanceruns.conformance.re8ch.com"
    exists = subprocess.run([*command, "get", "crd", crd_name], capture_output=True).returncode == 0
    if not exists:
        crd = next(d for d in yaml.safe_load_all((BASE / "crds.yaml").read_text()) if d["metadata"]["name"] == crd_name)
        apply(crd); kube("wait", "--for=condition=Established", "crd/" + crd_name, "--timeout=30s")
    apply({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}})
    try:
        t = target(); r = run(c, t, phase="Running")
        r["apiVersion"], r["kind"] = "conformance.re8ch.com/v1alpha1", "APIConformanceRun"
        r["metadata"].update(namespace=ns); r["metadata"].pop("creationTimestamp", None); r.pop("status")
        r = apply(r)
        job = apply({"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "run", "namespace": ns},
            "spec": {"backoffLimit": 0, "template": {"metadata": {"labels": {"conformance.re8ch.com/run": "run"}},
                "spec": {"restartPolicy": "Never", "containers": [{"name": "runner",
                    "image": "registry.k8s.io/kube-apiserver:v1.36.4", "imagePullPolicy": "Never",
                    "command": ["kube-apiserver", "--version"]}]}}}})
        kube("wait", "--for=condition=Complete", "job/run", "-n", ns, "--timeout=30s")
        pods = json.loads(kube("get", "pods", "-n", ns, "-l", "conformance.re8ch.com/run=run", "-o", "json"))
        assert len(pods["items"]) == 1
        pod = pods["items"][0]
        logs = kube("logs", pod["metadata"]["name"], "-c", "runner", "-n", ns)
        monkeypatch.setattr(c, "RUNNER_NAMESPACE", ns)
        monkeypatch.setattr(c, "kube_request", lambda *a: pods)
        monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "localhost")
        monkeypatch.setenv("KUBERNETES_SERVICE_PORT_HTTPS", "443")
        class Token:
            def read_text(self): return "local-fixture"
        monkeypatch.setattr(c, "Path", lambda *a: Token())
        monkeypatch.setattr(c.ssl, "create_default_context", lambda **k: None)
        class LogTransport:
            def open(self, *a, **k): return io.BytesIO(logs.encode())
        monkeypatch.setattr(c.urllib.request, "build_opener", lambda *a: LogTransport())
        report, evidence = c.collected_report(r, c.pod_log("run", job))
        assert report["status"] == "failed" and evidence["reportSource"] == "invalid_report"
        assert evidence["jobUID"] == job["metadata"]["uid"] and evidence["podUID"] == pod["metadata"]["uid"]
        def patch(resource, name, status, **kwargs):
            assert resource == "apiconformanceruns"
            return json.loads(kube("patch", resource, name, "-n", ns, "--subresource=status", "--type=merge",
                "-p", json.dumps({"status": status}), "-o", "json"))
        monkeypatch.setattr(c, "patch_status", patch)
        def publish(*args):
            persisted = json.loads(kube("get", "apiconformanceruns", "run", "-n", ns, "-o", "json"))
            assert persisted["status"]["failureEvidence"] == evidence
        monkeypatch.setattr(c, "publish", publish)
        c.finish_run(r, report, None, failure_evidence=evidence)
        kube("delete", "job/run", "-n", ns, "--cascade=foreground", "--wait=true", "--timeout=30s")
        assert not json.loads(kube("get", "pods", "-n", ns, "-o", "json"))["items"]
        persisted = json.loads(kube("get", "apiconformanceruns", "run", "-n", ns, "-o", "json"))
        assert persisted["status"]["failureEvidence"] == evidence and persisted["status"]["result"]["status"] == "failed"
    finally:
        kube("delete", "namespace", ns, "--wait=true", "--timeout=30s")
        if not exists: kube("delete", "crd", crd_name, "--wait=true", "--timeout=30s")
