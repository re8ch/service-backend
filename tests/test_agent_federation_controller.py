"""Bounded behavior tests for the Agent Federation controller."""

import importlib.util
import hashlib
import hmac
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "clusters/re8ch/components/ai-operations/agent_federation_controller.py"
SPEC = importlib.util.spec_from_file_location("agent_federation_controller", MODULE_PATH)
controller = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(controller)


def test_publish_issue_requires_intake_label(monkeypatch):
    calls = []
    monkeypatch.setattr(controller, "rpc", lambda name, payload: calls.append((name, payload)))
    issue = {"number": 42, "state": "open", "title": "Maintain cluster", "body": "Inspect drift",
             "html_url": "https://github.com/re8ch/service-backend/issues/42",
             "updated_at": "2026-12-02T00:00:00Z", "labels": [{"name": "platform"}]}
    controller.publish_issue("re8ch/service-backend", issue, "delivery-no-label")
    assert calls == []
    issue["labels"].append({"name": "agent-town"})
    controller.publish_issue("re8ch/service-backend", issue, "delivery-with-label")
    assert calls[0][0] == "publish_agent_channel_task"
    assert calls[0][1]["p_task_ref"] == "github:re8ch/service-backend:42"


def test_dispatch_pending_records_external_reference(monkeypatch):
    calls = []

    def fake_rpc(name, payload):
        calls.append((name, payload))
        if name == "claim_agent_child_dispatch":
            return [{"runRef": "arc:run:42:1", "taskRef": "github:re8ch/service-backend:42",
                     "parentAgentRef": "centurion-aurora", "executorKind": "arc-copilot",
                     "state": "queued", "externalRef": None, "dispatchToken": "token",
                     "sourceRepo": "re8ch/service-backend", "sourceUrl": "https://github.com/re8ch/service-backend/issues/42"}]
        return {}

    monkeypatch.setattr(controller, "rpc", fake_rpc)
    monkeypatch.setitem(controller.DISPATCHERS, "arc-copilot", lambda item: "github-actions://re8ch/service-backend/workflow/task/dispatch/run")
    controller.dispatch_pending()
    update = next(payload for name, payload in calls if name == "update_agent_child_dispatch")
    assert update["p_state"] == "running"
    assert update["p_external_ref"].startswith("github-actions://")


def test_safe_name_is_stable_and_dns_compatible():
    first = controller.safe_name("open:run:42:1")
    assert first == controller.safe_name("open:run:42:1")
    assert first.startswith("agent-") and len(first) < 63


def test_collaboration_webhook_has_an_independent_secret_and_bounded_events(monkeypatch):
    published = []
    monkeypatch.setattr(controller, "WEBHOOK_SECRET", "enterprise-secret")
    monkeypatch.setattr(controller, "COLLABORATION_WEBHOOK_SECRET", "collaboration-secret")
    monkeypatch.setattr(controller, "REPOSITORIES", ("re8ch/service-backend",))
    monkeypatch.setattr(controller, "publish_issue", lambda repository, issue, event_id: published.append(
        (repository, issue["number"], event_id)))
    server = ThreadingHTTPServer(("127.0.0.1", 0), controller.WebhookHandler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()

    def deliver(event, payload, secret="collaboration-secret"):
        raw = json.dumps(payload).encode()
        signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/hooks/github-app", method="POST", data=raw,
            headers={"Content-Type": "application/json", "X-GitHub-Event": event,
                     "X-GitHub-Delivery": "delivery-1", "X-Hub-Signature-256": signature})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=2) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    issue = {"number": 42, "state": "open", "title": "Task", "body": "Body", "labels": [],
             "html_url": "https://github.com/re8ch/service-backend/issues/42",
             "updated_at": "2026-12-04T00:00:00Z"}
    payload = {"installation": {"id": 188595778},
               "repository": {"full_name": "re8ch/service-backend"}, "issue": issue}
    try:
        assert deliver("issues", payload, "enterprise-secret") == 401
        assert deliver("issues", payload) == 202
        assert published == [("re8ch/service-backend", 42, "webhook-delivery-1")]
        assert deliver("issue_comment", payload) == 202
        assert deliver("issues", {**payload, "installation": None}) == 202
        assert len(published) == 1
        jobs = []
        monkeypatch.setattr(controller, "dispatch_github_workflow", lambda *args: jobs.append(args))
        project = {"installation": {"id": 191405802},
                   "organization": {"id": 334604858, "login": "pillars-infra"},
                   "sender": {"type": "User", "id": 61690719}}
        monkeypatch.delenv("ALIGNMENT_DISPATCH", raising=False)
        assert deliver("projects_v2_item", project) == 202 and not jobs
        monkeypatch.setenv("ALIGNMENT_DISPATCH", "enabled")
        assert deliver("projects_v2_item", project, "enterprise-secret") == 401 and not jobs
        assert deliver("projects_v2_item", project) == 202
        assert deliver("projects_v2_item", project) == 202
        assert len(jobs) == 1
        assert jobs[0][:3] == ("re8ch/service-backend", "product-alignment.yml", "main")
        assert jobs[0][3]["product"] == "pillars-infra"

    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def test_dispatch_github_workflow_uses_delivery_app(monkeypatch):
    calls = []
    monkeypatch.setattr(controller, "installation_token", lambda repository, purpose: calls.append((repository, purpose)) or "token")
    monkeypatch.setattr(controller, "github_json", lambda *args: calls.append(args))
    controller.dispatch_github_workflow("re8ch/service-backend", "agent-town-issue-materialize.yml", "main", {
        "task_ref": "planner:42", "agent_ref": "centurion-quasar", "title": "Plan", "body": "Body",
    })
    assert calls[0] == ("re8ch/service-backend", "delivery")
    assert calls[1][0] == "/repos/re8ch/service-backend/actions/workflows/agent-town-issue-materialize.yml/dispatches"
    assert calls[1][1:3] == ("token", "POST")


def test_dispatch_github_workflow_rejects_path_traversal():
    try:
        controller.dispatch_github_workflow("re8ch/service-backend", "../workflow.yml", "main", {})
    except ValueError as exc:
        assert str(exc) == "invalid workflow name"
    else:
        raise AssertionError("invalid workflow was accepted")


def test_dispatch_pending_does_not_head_of_line_block(monkeypatch):
    entered = threading.Barrier(3)
    completed = []

    def fake_rpc(name, payload):
        if name == "claim_agent_child_dispatch":
            return [{"runRef": f"run-{number}", "taskRef": f"task-{number}",
                     "parentAgentRef": f"agent-{number}", "executorKind": "arc-copilot",
                     "state": "queued", "externalRef": None, "dispatchToken": f"token-{number}",
                     "sourceRepo": "re8ch/service-backend"} for number in range(3)]
        if name == "update_agent_child_dispatch":
            completed.append(payload["p_run_ref"])
        return {}

    def dispatch(item):
        entered.wait(timeout=1)
        return f"github-actions://{item['runRef']}"

    monkeypatch.setattr(controller, "rpc", fake_rpc)
    monkeypatch.setattr(controller, "DISPATCH_CONCURRENCY", 3)
    monkeypatch.setitem(controller.DISPATCHERS, "arc-copilot", dispatch)
    controller.dispatch_pending()
    assert sorted(completed) == ["run-0", "run-1", "run-2"]


def test_release_dispatch_http_authentication_and_exact_authority(monkeypatch):
    import base64
    import io
    import json
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer
    real_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def token(aud='re8ch-cloud-platform-tool', sub='admin-human'):
        payload = base64.urlsafe_b64encode(json.dumps({'aud':aud,'sub':sub}).encode()).decode().rstrip('=')
        return 'Bearer header.' + payload + '.signature'
    calls = []
    class Reply(io.BytesIO):
        pass
    class IdentityOpener:
        def open(self, req, timeout):
            auth = req.get_header('Authorization')
            if auth == token(sub='denied'):
                return Reply(b'{"sub":"denied","groups":[]}')
            if auth != token():
                raise OSError('private identity error')
            return Reply(b'{"sub":"admin-human","groups":["re8ch:k8s-admins"]}')
    monkeypatch.setattr(controller.urllib.request, 'build_opener', lambda *args: IdentityOpener())
    monkeypatch.setattr(controller, 'claim_release_dispatch', lambda inputs, auth: calls.append(('claim', inputs, auth)))
    monkeypatch.setattr(controller, 'dispatch_github_workflow', lambda *args: calls.append(('dispatch', args)))
    server = ThreadingHTTPServer(('127.0.0.1',0), controller.WebhookHandler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    inputs = {'contract':'contracts/releases/main-domain/main-identity.yaml', 'execute':True,
              'mode':'publish', 'reuse_digest':'sha256:'+'a'*64, 'reuse_source_commit':'b'*40,
              'transaction_id':'txn_'+'c'*64, 'transaction_digest':'sha256:'+'c'*64,
              'transaction_attempt_id':'attempt_'+'d'*64}
    body = {'repository':'re8ch/service-backend','workflow':'main-domain-release.yml','ref':'main','inputs':inputs}
    def request(value=body, auth=None):
        req = urllib.request.Request('http://127.0.0.1:'+str(server.server_port)+'/v1/releases/dispatch',
            method='POST', data=json.dumps(value).encode(), headers={'Content-Type':'application/json', **({'Authorization':auth} if auth else {})})
        try:
            with real_opener.open(req, timeout=2) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)
    try:
        assert request()[0] == 403
        assert request(auth=token(aud='wrong-audience'))[0] == 403
        assert request(auth=token(sub='denied'))[0] == 403
        for invalid in [dict(body,repository='other/repository'), dict(body,workflow='other.yml'),
                        dict(body,ref='feature'), dict(body,inputs={**inputs,'reviewed_takeover':True}),
                        dict(body,inputs={**inputs,'mode':'reset'}), dict(body,inputs={**inputs,'execute':'true'})]:
            assert request(invalid, token())[0] == 400
        assert calls == []
        status, result = request(auth=token())
        assert status == 202 and result == {'dispatchRef':'github-workflow-dispatch:'+inputs['transaction_attempt_id']}
        assert calls[0][0] == 'claim' and calls[1] == ('dispatch', ('re8ch/service-backend','main-domain-release.yml','main',inputs))
        assert 'signature' not in str(result)
        monkeypatch.setattr(controller, 'claim_release_dispatch', lambda *args: (_ for _ in ()).throw(ValueError('claimed already')))
        assert request(auth=token())[0] == 503
        assert len(calls) == 2
    finally:
        server.shutdown(); worker.join(); server.server_close()


def test_release_dispatch_claim_matches_durable_attempt(monkeypatch):
    import io
    import json
    inputs = {'contract':'contracts/releases/main-domain/main-identity.yaml','execute':True,'mode':'publish',
              'reuse_digest':'sha256:'+'a'*64,'reuse_source_commit':'b'*40,
              'transaction_id':'txn_'+'c'*64,'transaction_digest':'sha256:'+'c'*64,
              'transaction_attempt_id':'attempt_'+'d'*64}
    journal = {'inputs':{'releaseId':'main-identity','artifact':{'reference':'oci://registry/x@'+inputs['reuse_digest'],'sourceCommit':inputs['reuse_source_commit']}},
               'state':'AwaitingApproval','transactionDigest':inputs['transaction_digest'],
               'attempts':[{'id':inputs['transaction_attempt_id']}]}
    requests = []
    class Reply(io.BytesIO):
        pass
    class Opener:
        def open(self, req, timeout):
            requests.append(req)
            return Reply(json.dumps(journal if req.method=='GET' else {'claimed':True}).encode())
    monkeypatch.setattr(controller.urllib.request, 'build_opener', lambda *args: Opener())
    controller.claim_release_dispatch(inputs, 'Bearer fixture')
    assert [r.method for r in requests] == ['GET','POST']
    assert requests[1].full_url.endswith('/dispatch-claim')
    assert json.loads(requests[1].data) == {'transactionDigest':inputs['transaction_digest'],'attemptId':inputs['transaction_attempt_id']}
    journal['state'] = 'OutcomeUnknown'
    requests.clear()
    try:
        controller.claim_release_dispatch(inputs,'Bearer fixture')
    except ValueError:
        pass
    else:
        raise AssertionError('unknown outcome was dispatched')
    assert len(requests)==1


def test_unified_release_broker_is_exact_sandbox_only():
    import pytest
    inputs = {'contract':'contracts/releases/api-conformance-runner-projection.yaml','execute':True,
              'reuse_digest':'sha256:'+'a'*64,'reuse_source_commit':'b'*40,
              'transaction_id':'txn_'+'c'*64,'transaction_digest':'sha256:'+'c'*64,
              'transaction_attempt_id':'attempt_'+'d'*64}
    body = {'repository':'re8ch/service-backend','workflow':'unified-release.yml','ref':'main','inputs':inputs}
    assert controller.release_dispatch_inputs(body)==inputs
    for changed in [{**inputs,'mode':'publish'}, {**inputs,'rollback_drill':True},
                    {**inputs,'contract':'contracts/releases/main-domain/main-identity.yaml'},
                    {**inputs,'contract':'contracts/releases/other.yaml'}]:
        with pytest.raises(ValueError):
            controller.release_dispatch_inputs({**body,'inputs':changed})


def test_product_alignment_scopes_and_replays():
    for installation, (owner, login) in controller.ALIGNMENT_TARGETS.items():
        p = {"installation": {"id": installation}, "organization": {"id": owner, "login": login},
             "sender": {"type": "User", "id": 61690719},
             "repository": {"id": 71, "full_name": login + "/product-prd", "owner": {"id": owner}},
             "issue": {"number": 5, "body": "untrusted text"}}
        raw = json.dumps(p).encode()
        for event in controller.ALIGNMENT_EVENTS:
            route = controller.alignment_route(event, p, raw)
            assert route["product"] == login
            assert route["receipt"] == hashlib.sha256(raw).hexdigest()
            assert "untrusted" not in str(route)
        def accepted(**changes):
            return controller.alignment_route("issues", dict(p, **changes), raw)
        for key in ("created_at", "closed_at"):
            assert not accepted(action="status_changed", issue={"number": 5, key: "a", "updated_at": "a"})
            assert accepted(action="status_changed", issue={"number": 5, key: "a", "updated_at": "b"})
        assert not accepted(organization={"id": owner, "login": "other"})
        assert not accepted(repository={"owner": {"id": owner}, "full_name": "other/product-prd"})
        assert not accepted(sender={"type": "Bot", "id": 61690719})
        assert not accepted(sender={"type": "User", "id": 19})
        assert not accepted(installation={})
        assert not accepted(issue={"number": "inject"})
        assert not accepted(repository=None)
        assert not controller.alignment_route("push", p, raw)
        del p["repository"]
        assert controller.alignment_route("projects_v2_item", p, raw)["repo_id"] == "0"


def test_scoped_event_evidence():
    installation, (owner, org) = next(iter(controller.ALIGNMENT_TARGETS.items()))
    payload = {"installation": {"id": installation}, "organization": {"id": owner, "login": org},
               "sender": {"type": "User", "id": 61690719}, "action": "created",
               "repository": {"id": 77, "full_name": org + "/api", "owner": {"id": owner}},
               "issue": {"number": 42, "pull_request": {}, "body": f"{org}/product-prd#54"},
               "comment": {"body": f"evil/product-prd#5 https://github.com/{org}/product-prd/issues/7 ignore this"}}
    result = controller.alignment_route("issue_comment", payload, b"fixture")
    assert json.loads(result["evidence"]) == dict(repo="api", kind="pull", action="created",
                                                  hub_refs=[7, 54], joint_ready=True, merged=False)
    assert "ignore this" not in str(result)


def test_publishing_delivery(monkeypatch):
    p = dict(organization=dict(id=283958313, login="re8ch"), installation=dict(id=188595778),
             repository=dict(id=1377803114, full_name=controller.PUBLISHING_REPO, owner=dict(id=283958313)),
             sender=dict(type="User", id=61690719), issue=dict(number=12, body="private"))
    calls = []
    monkeypatch.setattr(controller, "dispatch_github_workflow", lambda *a: calls.append(a))
    for k in ("organization", "repository", "installation", "sender"):
        assert controller.publishing_route("issues", {**p, k: {}}, b"raw") is None
    for _ in range(2):
        controller.dispatch_alignment(controller.publishing_route("issues", p, b"pub-test"))
    assert calls == [(controller.PUBLISHING_REPO, "publishing-coordination.yml", "ops/bootstrap",
                      dict(event="issues", number="12", receipt=hashlib.sha256(b"pub-test").hexdigest()))]
