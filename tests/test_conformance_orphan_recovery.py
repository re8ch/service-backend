"""Exercise real controller reconciliation against a stateful fake Kubernetes API."""
import copy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import urllib.error
import urllib.parse

import pytest

BASE = Path(__file__).parents[1] / "operations/api-conformance"
NOW = datetime(2025, 1, 1, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=2)


def target(name="target", commit="a" * 40):
    return {"metadata": {"name": name, "resourceVersion": "1"}, "spec": {
        "serviceRef": "service://fixture/api", "repository": "fixture/service", "branch": "main",
        "commit": commit, "imageDigest": "sha256:" + "b" * 64,
        "baseUrl": "https://fixture.example.invalid", "schema": {
            "url": "https://fixture.example.invalid/openapi.json", "sha256": "c" * 64},
        "network": {"allowedHosts": ["fixture.example.invalid"]},
        "operations": {"readOperationIds": ["status"], "mutationOperationIds": []},
        "limits": {"maxExamples": 1, "maxRequests": 10, "ratePerSecond": 1, "timeoutSeconds": 60},
        "github": {"installationId": "1"}},
        "status": {"lastReadAt": OLD.isoformat(), "lastMutationAt": OLD.isoformat(), "consecutivePasses": 2}}


class API:
    def __init__(self, controller):
        self.c = controller
        self.runs, self.targets = {}, {}
        self.jobs = {controller.RUNNER_NAMESPACE: {}, controller.NAMESPACE: {}}
        self.pages, self.calls, self.patches, self.submissions = {}, [], [], []
        self.fail_target_patch = False

    def __call__(self, method, path, body=None, content_type=None):
        self.calls.append((method, path))
        parts = urllib.parse.urlsplit(path)
        segments = parts.path.split("/")
        if "/jobs" in parts.path:
            ns = segments[segments.index("namespaces") + 1]
            if method == "GET":
                cursor = urllib.parse.parse_qs(parts.query).get("continue", [""])[0]
                value = self.pages.get((ns, cursor), {"items": list(self.jobs[ns].values()), "metadata": {}})
                if isinstance(value, Exception):
                    raise value
                return copy.deepcopy(value)
            if method == "POST":
                value = copy.deepcopy(body)
                value["metadata"]["uid"] = "fixture-job-uid"
                self.jobs[ns][value["metadata"]["name"]] = value
                self.submissions.append(value)
                return copy.deepcopy(value)
            if method == "PATCH":
                self.jobs[ns][segments[-1]]["spec"].update(body["spec"])
                return {}
        if "ciliumnetworkpolicies" in parts.path:
            assert method == "POST"
            return {}
        plural = "apiconformanceruns" if "apiconformanceruns" in parts.path else "apiconformancetargets"
        objects = self.runs if plural == "apiconformanceruns" else self.targets
        if method == "GET":
            return {"items": copy.deepcopy(list(objects.values()))}
        if method == "PATCH":
            name = segments[-2]
            if plural == "apiconformancetargets" and self.fail_target_patch:
                self.fail_target_patch = False
                raise TimeoutError("fixture target patch response lost")
            expected = body.get("metadata", {}).get("resourceVersion")
            if expected is not None and objects[name]["metadata"].get("resourceVersion") != expected:
                raise urllib.error.HTTPError("fixture", 409, "stale resource version", None, None)
            self.patches.append((plural, name, copy.deepcopy(body["status"])))
            objects[name].setdefault("status", {}).update(copy.deepcopy(body["status"]))
            objects[name]["metadata"]["resourceVersion"] = str(int(objects[name]["metadata"].get("resourceVersion", "0")) + 1)
            return copy.deepcopy(objects[name])
        if method == "POST" and plural == "apiconformanceruns":
            value = copy.deepcopy(body)
            value["metadata"]["creationTimestamp"] = NOW.isoformat()
            self.runs[value["metadata"]["name"]] = value
            return copy.deepcopy(value)
        raise AssertionError((method, path))


@pytest.fixture
def fixture(monkeypatch):
    monkeypatch.syspath_prepend(str(BASE))
    spec = importlib.util.spec_from_file_location("orphan_controller", BASE / "controller.py")
    c = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(c)
    monkeypatch.setattr(c, "NAMESPACE", "controller-fixture")
    monkeypatch.setattr(c, "RUNNER_NAMESPACE", "runner-fixture")
    monkeypatch.setattr(c, "now", lambda: NOW)
    monkeypatch.setattr(c.time, "time", lambda: NOW.timestamp())
    monkeypatch.setattr(c, "discover", lambda targets: None)
    monkeypatch.setenv("RESULT_DELIVERY_MODE", "dispatch")
    api = API(c)
    monkeypatch.setattr(c, "kube_request", api)
    publications = []
    c.real_publish = c.publish
    monkeypatch.setattr(c, "publish", lambda *args: publications.append(copy.deepcopy(args)))
    return c, api, publications


def run(c, t, name="run", phase="Starting", mode="read", created=OLD, trigger="schedule"):
    result = {"metadata": {"name": name, "creationTimestamp": created.isoformat()},
              "spec": {"targetRef": t["metadata"]["name"], "commit": t["spec"]["commit"],
                       "imageDigest": t["spec"]["imageDigest"], "publication": c.authority(t),
                       "mode": mode, "trigger": trigger}, "status": {}}
    if phase is not None:
        result["status"]["phase"] = phase
    return result


@pytest.mark.parametrize("changed_target", [False, True])
def test_two_confirmed_orphans_release_slots_and_schedule_real_reviewed_read(fixture, changed_target):
    c, api, published = fixture
    for name, phase in [("first", "Starting"), ("second", None)]:
        historical = target(name)
        api.runs[name] = run(c, historical, name, phase)
        current = copy.deepcopy(historical)
        if changed_target:
            current["spec"]["commit"] = "d" * 40
        api.targets[name] = current
    c.reconcile()
    for name in ("first", "second"):
        status = api.runs[name]["status"]
        assert status["phase"] == "Failed" and status["executionState"] == "unknown"
        assert status["result"]["status"] == "failed"
        assert status["result"]["counts"]["operationsTested"] == 0
        assert api.targets[name]["status"]["lastReadAt"] == OLD.isoformat()
    assert len(api.submissions) == 1
    job = api.submissions[0]
    env = {e["name"]: e["value"] for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["RUN_MODE"] == "read"
    assert json.loads(env["TARGET_JSON"])["commit"] == api.targets["first"]["spec"]["commit"]
    assert job["spec"]["suspend"] is False
    assert job["spec"]["activeDeadlineSeconds"] <= c.MAX_JOB_DEADLINE_SECONDS
    assert all(p[0]["spec"]["commit"] == "a" * 40 and p[1]["status"] == "failed" and p[2] == 0 for p in published)
    assert len(c.active_runs()) == 1


@pytest.mark.parametrize("case", ["recent", "at_grace", "later_start", "manual_pending", "missing_creation", "bad_creation", "naive_creation", "bad_start"])
def test_unproven_age_and_manual_pending_keep_lock(fixture, case):
    c, api, _ = fixture
    t = target()
    r = run(c, t)
    if case == "recent": r["metadata"]["creationTimestamp"] = (NOW - timedelta(seconds=10)).isoformat()
    if case == "at_grace": r["metadata"]["creationTimestamp"] = (NOW - timedelta(seconds=c.MAX_JOB_DEADLINE_SECONDS+c.ORPHAN_GRACE_SECONDS)).isoformat()
    if case == "later_start": r["status"]["startedAt"] = (NOW-timedelta(seconds=10)).isoformat()
    if case == "manual_pending": r["spec"]["trigger"] = "manual"; r["status"]["phase"] = "Pending"
    if case == "missing_creation": del r["metadata"]["creationTimestamp"]
    if case == "bad_creation": r["metadata"]["creationTimestamp"] = "unknown"
    if case == "naive_creation": r["metadata"]["creationTimestamp"] = "2020-01-01T00:00:00"
    if case == "bad_start": r["status"]["startedAt"] = "unknown"
    api.runs["run"] = r
    c.collect_runs({"target": t})
    assert not api.patches and c.active_runs() == [r]


@pytest.mark.parametrize("response", [None, {}, {"metadata": {"continue": ""}}, {"items": [], "metadata": {"remainingItemCount": 1}}, TimeoutError("fixture timeout"), urllib.error.HTTPError("fixture", 403, "forbidden", None, None), urllib.error.HTTPError("fixture", 404, "namespace missing", None, None)])
@pytest.mark.parametrize("namespace", ["runner-fixture", "controller-fixture"])
def test_incomplete_or_failed_namespace_reads_never_prove_absence(fixture, response, namespace):
    c, api, _ = fixture
    api.runs["run"] = run(c, target())
    api.pages[(namespace, "")] = response
    with pytest.raises((c.ContractError, TimeoutError, urllib.error.HTTPError)):
        c.collect_runs({"target": target()})
    assert not api.patches
    assert api.runs["run"]["status"]["phase"] == "Starting"


def test_paginated_job_presence_prevents_orphan_and_incomplete_next_page_keeps_lock(fixture):
    c, api, _ = fixture
    api.runs["run"] = run(c, target())
    ns = c.RUNNER_NAMESPACE
    api.pages[(ns, "")] = {"items": [], "metadata": {"continue": "page-two"}}
    api.pages[(ns, "page-two")] = {"items": [{"metadata": {"name": "run"}, "status": {"active": 1}}], "metadata": {}}
    c.collect_runs({"target": target()})
    assert any("continue=page-two" in path for _, path in api.calls)
    assert not api.patches
    api.pages[(ns, "page-two")] = TimeoutError("fixture next-page timeout")
    with pytest.raises(TimeoutError): c.collect_runs({"target": target()})
    assert not api.patches


@pytest.mark.parametrize("namespace", ["runner-fixture", "controller-fixture"])
def test_real_active_job_is_not_orphan_in_either_namespace(fixture, namespace):
    c, api, _ = fixture
    api.runs["run"] = run(c, target())
    api.jobs[namespace]["run"] = {"metadata": {"name": "run"}, "status": {"active": 1}}
    c.collect_runs({"target": target()})
    assert not api.patches


def test_real_failed_job_keeps_existing_failure_collection(fixture, monkeypatch):
    c, api, _ = fixture
    t = target(); api.targets["target"] = t
    api.runs["run"] = run(c, t, phase="Running")
    api.jobs[c.RUNNER_NAMESPACE]["run"] = {"metadata": {"name": "run"}, "status": {"failed": 1}}
    monkeypatch.setattr(c, "pod_log", lambda name, *args: "not a usable report")
    c.collect_runs(api.targets)
    assert api.runs["run"]["status"]["phase"] == "Failed"
    assert "reason" not in api.runs["run"]["status"]
    assert t["status"]["lastReadAt"] == c.timestamp()


def test_mutation_orphan_blocks_before_slot_release_and_only_read_can_resume(fixture):
    c, api, _ = fixture
    t = target(); api.targets["target"] = t
    t["spec"]["operations"].update(mutationOperationIds=["create"], allowGeneratedMutations=True)
    t["spec"].update(canary={"tenantRef": "schemathesis-canary-fixture"}, lifecycle={"cleanup": [{"operationId": "cleanup"}]})
    api.runs["run"] = run(c, t, mode="mutation")
    c.reconcile()
    status = api.runs["run"]["status"]
    assert status["phase"] == "Failed" and status["mutationBlocked"] is True
    assert status["mutationBlockedReason"] == t["status"]["mutationBlockedReason"] == "unknown_requires_review"
    block = next(i for i, (plural, _, s) in enumerate(api.patches) if plural == "apiconformancetargets" and s.get("mutationBlocked"))
    terminal = next(i for i, (plural, _, s) in enumerate(api.patches) if plural == "apiconformanceruns" and s.get("phase") == "Failed")
    assert block < terminal
    assert len(api.submissions) == 1
    for name, r in api.runs.items():
        if name != "run":
            assert r["spec"]["mode"] == "read"
            r["status"]["phase"] = "Succeeded"
    t["status"]["lastReadAt"] = c.timestamp()
    c.reconcile()
    assert len(api.submissions) == 1


def test_mutation_block_survives_failed_target_patch_and_target_recreation(fixture):
    c, api, _ = fixture
    t = target(); api.targets["target"] = t
    api.runs["run"] = run(c, t, mode="mutation")
    api.fail_target_patch = True
    with pytest.raises(TimeoutError): c.reconcile()
    assert api.runs["run"]["status"]["phase"] == "Starting"
    assert api.runs["run"]["status"]["mutationBlocked"] is True
    del api.targets["target"]
    c.collect_runs({})
    assert api.runs["run"]["status"]["phase"] == "Failed"
    api.targets["target"] = target()
    c.reconcile()
    assert api.targets["target"]["status"]["mutationBlocked"] is True
    assert all(r["spec"]["mode"] == "read" for name, r in api.runs.items() if name != "run")


def test_historical_success_publishes_its_snapshot_without_current_acceptance(fixture, monkeypatch):
    c, api, published = fixture
    historical = target(); current = target(commit="d" * 40)
    current["status"].update(lastResult="failed", consecutivePasses=0)
    api.targets["target"] = current
    r = run(c, historical, phase="Running"); api.runs["run"] = r
    api.jobs[c.RUNNER_NAMESPACE]["run"] = {"metadata": {"name": "run"}, "status": {"succeeded": 1}}
    report = c.failed_report(r)
    report.update(status="passed", exitCode=0)
    report["counts"].update(generated=1, operationsTotal=1, operationsSelected=1, operationsTested=1)
    report["lifecycle"] = dict.fromkeys(report["lifecycle"], "passed")
    monkeypatch.setattr(c, "pod_log", lambda name, *args: json.dumps(report))
    c.collect_runs(api.targets)
    assert api.runs["run"]["status"]["phase"] == "Succeeded"
    assert published[0][0]["spec"]["commit"] == historical["spec"]["commit"] and published[0][2] == 0
    assert current["status"]["lastResult"] == "failed" and current["status"]["consecutivePasses"] == 0


@pytest.mark.parametrize("delivery_mode", ["dispatch", "oidc"])
def test_legacy_orphan_without_snapshot_never_borrows_current_publication(fixture, monkeypatch, delivery_mode):
    c, api, published = fixture
    monkeypatch.setenv("RESULT_DELIVERY_MODE", delivery_mode)
    t = target(); api.targets["target"] = t
    r = run(c, t); del r["spec"]["publication"]; api.runs["run"] = r
    c.collect_runs(api.targets)
    assert api.runs["run"]["status"]["phase"] == "Failed"
    assert api.runs["run"]["status"]["publication"] == "blocked" and not published
    assert "lastResult" not in t["status"]


def test_orphan_oidc_delivery_retains_historical_snapshot(fixture, monkeypatch):
    c, api, _ = fixture
    monkeypatch.setenv("RESULT_DELIVERY_MODE", "oidc")
    monkeypatch.setattr(c, "RESULT_BINDINGS", {"fixture/service": {"repositoryId": "1", "ownerId": "2"}})
    historical = target(); api.targets["target"] = target(commit="d" * 40)
    api.runs["run"] = run(c, historical)
    c.collect_runs(api.targets)
    delivery = api.runs["run"]["status"]["delivery"]
    assert delivery["report"]["commit"] == historical["spec"]["commit"]
    assert delivery["report"]["passed"] is False
    assert "lastResult" not in api.targets["target"]["status"]


def test_late_passing_mutation_report_cannot_clear_unknown_review(fixture, monkeypatch):
    c, api, published = fixture
    t = target(); api.targets["target"] = t
    r = run(c, t, mode="mutation")
    r["status"].update(mutationBlocked=True, mutationBlockedReason="unknown_requires_review")
    api.runs["run"] = r
    api.jobs[c.RUNNER_NAMESPACE]["run"] = {"metadata": {"name": "run"}, "status": {"succeeded": 1}}
    report = c.failed_report(r)
    report.update(status="passed", exitCode=0)
    report["counts"].update(generated=1, operationsTotal=1, operationsSelected=1, operationsTested=1)
    report["lifecycle"] = dict.fromkeys(report["lifecycle"], "passed")
    monkeypatch.setattr(c, "pod_log", lambda name, *args: json.dumps(report))
    c.collect_runs(api.targets)
    assert api.runs["run"]["status"]["phase"] == "Failed"
    assert api.runs["run"]["status"]["executionState"] == "unknown"
    assert t["status"]["mutationBlockedReason"] == "unknown_requires_review"
    assert t["status"]["lastResult"] == "failed" and t["status"]["consecutivePasses"] == 0
    assert published[0][1]["status"] == "failed"


def test_target_changed_during_publication_cannot_receive_historical_green(fixture, monkeypatch):
    c, api, published = fixture
    original = target(); api.targets["target"] = original
    r = run(c, original, phase="Running"); api.runs["run"] = r
    api.jobs[c.RUNNER_NAMESPACE]["run"] = {"metadata": {"name": "run"}, "status": {"succeeded": 1}}
    report = c.failed_report(r); report.update(status="passed", exitCode=0)
    report["counts"].update(generated=1, operationsTotal=1, operationsSelected=1, operationsTested=1)
    report["lifecycle"] = dict.fromkeys(report["lifecycle"], "passed")
    monkeypatch.setattr(c, "pod_log", lambda name, *args: json.dumps(report))
    def publish(*args):
        published.append(copy.deepcopy(args))
        original["spec"]["commit"] = "d" * 40
        original["metadata"]["resourceVersion"] = "2"
        original["status"].update(lastResult="failed", consecutivePasses=0)
    monkeypatch.setattr(c, "publish", publish)
    with pytest.raises(urllib.error.HTTPError) as error:
        c.collect_runs(api.targets)
    assert error.value.code == 409
    assert original["status"]["lastResult"] == "failed" and original["status"]["consecutivePasses"] == 0
    assert published[0][0]["spec"]["commit"] == "a" * 40


def test_orphan_probe_fails_without_fabricating_schemathesis_evidence(fixture):
    c, api, published = fixture
    r = run(c, target(), mode="probe"); del r["spec"]["publication"]
    api.runs["run"] = r
    c.collect_runs({})
    status = api.runs["run"]["status"]
    assert status["phase"] == "Failed" and status["executionState"] == "unknown"
    assert "result" not in status and "releaseProjectionProof" not in status and not published


def test_same_namespace_is_listed_once(fixture, monkeypatch):
    c, api, _ = fixture
    monkeypatch.setattr(c, "RUNNER_NAMESPACE", c.NAMESPACE)
    t = target(); api.targets["target"] = t; api.runs["run"] = run(c, t)
    c.collect_runs(api.targets)
    assert sum(path.endswith("/jobs") for method, path in api.calls if method == "GET") == 1
    assert api.runs["run"]["status"]["phase"] == "Failed"


def test_repeated_pagination_cursor_is_unknown_not_absent(fixture):
    c, api, _ = fixture
    api.runs["run"] = run(c, target())
    for cursor in ("", "same"):
        api.pages[(c.RUNNER_NAMESPACE, cursor)] = {"items": [], "metadata": {"continue": "same"}}
    with pytest.raises(c.ContractError): c.collect_runs({})
    assert not api.patches


def test_two_orphans_of_same_target_use_successive_acknowledged_versions(fixture):
    c, api, _ = fixture
    t = target(); api.targets["target"] = t
    api.runs["first"] = run(c, t, name="first")
    api.runs["second"] = run(c, t, name="second", phase=None)
    c.reconcile()
    assert api.runs["first"]["status"]["phase"] == api.runs["second"]["status"]["phase"] == "Failed"
    assert api.targets["target"]["status"]["lastRunRef"] == "second"
    assert len(api.submissions) == 1


def test_other_failed_run_cannot_downgrade_unknown_target_block(fixture):
    c, api, _ = fixture
    t = target(); api.targets["target"] = t
    for name, reason in [("unknown", "unknown_requires_review"), ("failed", "mutation_run_failed_requires_review")]:
        r = run(c, t, name=name, mode="mutation", phase="Failed")
        r["status"].update(mutationBlocked=True, mutationBlockedReason=reason)
        api.runs[name] = r
    c.collect_runs(api.targets)
    assert t["status"]["mutationBlockedReason"] == "unknown_requires_review"
    assert api.runs["failed"]["status"]["mutationBlockedReason"] == "mutation_run_failed_requires_review"


def test_passing_read_cannot_close_review_blocked_mutation_regression(fixture, monkeypatch):
    c, api, published = fixture
    t = target(); t["status"].update(mutationBlocked=True, mutationBlockedReason="unknown_requires_review")
    api.targets["target"] = t
    r = run(c, t, mode="read", phase="Running"); api.runs["run"] = r
    api.jobs[c.RUNNER_NAMESPACE]["run"] = {"metadata": {"name": "run"}, "status": {"succeeded": 1}}
    report = c.failed_report(r); report.update(status="passed", exitCode=0)
    report["counts"].update(generated=1, operationsTotal=1, operationsSelected=1, operationsTested=1)
    report["lifecycle"] = dict.fromkeys(report["lifecycle"], "passed")
    monkeypatch.setattr(c, "pod_log", lambda name, *args: json.dumps(report))
    c.collect_runs(api.targets)
    assert api.runs["run"]["status"]["phase"] == "Succeeded"
    assert t["status"]["mutationBlocked"] is True and t["status"]["consecutivePasses"] == 0
    assert published[0][2] == 0


@pytest.mark.parametrize("complete_response", [True, False])
def test_mutation_block_ack_cannot_pair_new_rv_with_stale_authority(fixture, monkeypatch, complete_response):
    c, api, published = fixture
    historical = target()
    api.targets["target"] = copy.deepcopy(historical)
    cached = copy.deepcopy(historical)
    blocked = run(c, historical, name="unknown-write", phase="Failed", mode="mutation")
    blocked["status"].update(mutationBlocked=True, mutationBlockedReason="unknown_requires_review")
    reader = run(c, historical, name="read", phase="Running")
    api.runs.update({"unknown-write": blocked, "read": reader})
    api.jobs[c.RUNNER_NAMESPACE]["read"] = {"metadata": {"name": "read"}, "status": {"succeeded": 1}}
    report = c.failed_report(reader); report.update(status="passed", exitCode=0)
    report["counts"].update(generated=1, operationsTotal=1, operationsSelected=1, operationsTested=1)
    report["lifecycle"] = dict.fromkeys(report["lifecycle"], "passed")
    monkeypatch.setattr(c, "pod_log", lambda name, *args: json.dumps(report))
    changed = False

    def concurrent_api(method, path, body=None, content_type=None):
        nonlocal changed
        block_write = (method == "PATCH" and "/apiconformancetargets/" in path and
                       body.get("status", {}).get("mutationBlocked") is True)
        if block_write and not changed:
            changed = True
            actual = api.targets["target"]
            actual["spec"]["commit"] = "d" * 40
            actual["metadata"]["resourceVersion"] = "2"
            actual["status"].update(lastResult="failed", consecutivePasses=0)
        response = api(method, path, body, content_type)
        if block_write and not complete_response:
            return {"metadata": {"resourceVersion": response["metadata"]["resourceVersion"]}}
        return response

    monkeypatch.setattr(c, "kube_request", concurrent_api)
    c.collect_runs({"target": cached})
    actual = api.targets["target"]
    assert changed
    assert actual["spec"]["commit"] == "d" * 40
    assert actual["status"]["mutationBlockedReason"] == "unknown_requires_review"
    assert actual["status"]["lastResult"] == "failed"
    assert actual["status"]["consecutivePasses"] == 0
    assert actual["status"]["lastReadAt"] == OLD.isoformat()
    assert api.runs["read"]["status"]["phase"] == "Succeeded"
    assert published[0][0]["spec"]["commit"] == "a" * 40 and published[0][2] == 0
    if complete_response:
        assert cached["spec"] == actual["spec"]
        assert cached["metadata"]["resourceVersion"] == actual["metadata"]["resourceVersion"]
    else:
        assert "resourceVersion" not in cached["metadata"]


@pytest.mark.parametrize("concurrent_change", [False, True])
def test_historical_passing_publication_is_not_current_gate_or_issue_recovery(fixture, monkeypatch, concurrent_change):
    c, api, _ = fixture
    original = target(); api.targets["target"] = original
    r = run(c, original, phase="Running"); api.runs["run"] = r
    api.jobs[c.RUNNER_NAMESPACE]["run"] = {"metadata": {"name": "run"}, "status": {"succeeded": 1}}
    report = c.failed_report(r); report.update(status="passed", exitCode=0)
    report["counts"].update(generated=1, operationsTotal=1, operationsSelected=1, operationsTested=1)
    report["lifecycle"] = dict.fromkeys(report["lifecycle"], "passed")
    monkeypatch.setattr(c, "pod_log", lambda name, *args: json.dumps(report))
    monkeypatch.setattr(c, "publish", c.real_publish)
    monkeypatch.setattr(c, "installation_token", lambda *args: "fixture")
    calls = []

    def github(url, token, method="GET", body=None):
        calls.append((url, method, copy.deepcopy(body)))
        if "/commits/" in url: return {"sha": "a" * 40}
        if url.endswith("/check-runs") and concurrent_change:
            original["spec"]["baseUrl"] += "/changed-policy"
            original["metadata"]["resourceVersion"] = "2"
            original["status"].update(lastResult="failed", consecutivePasses=0)
        if "/issues?" in url:
            return [{"number": 7, "title": "[Schemathesis] regression: target", "state": "open"}]
        return {}

    monkeypatch.setattr(c, "http_json", github)
    if concurrent_change:
        with pytest.raises(urllib.error.HTTPError) as error: c.collect_runs(api.targets)
        assert error.value.code == 409
        assert original["status"]["lastResult"] == "failed"
    else:
        c.collect_runs(api.targets)
    check = next(body for url, method, body in calls if url.endswith("/check-runs"))
    assert check["name"] != "re8ch/schemathesis/target"
    assert "/history/" in check["name"] and check["external_id"] == "run"
    assert check["conclusion"] == "neutral"
    assert not any(method == "PATCH" and body.get("state") == "closed" for _, method, body in calls)
