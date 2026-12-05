import datetime as dt
import importlib.util
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/gitops-intent'))
from cloud_operations import Store
from release_transaction import Transactions
from transaction_api import TransactionAPI, ProtectedResumeDispatcher
from test_release_transaction import inputs

SPEC = importlib.util.spec_from_file_location('transaction_cloud_server', ROOT / 'operations/cloud-platform/server.py')
server_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server_module)


def test_existing_server_routes_authenticate_and_use_request_connections(tmp_path, monkeypatch):
    db = tmp_path / 'journal.sqlite'
    store = Store(db)
    journal = Transactions(store)
    tx = journal.create('admin', inputs())
    foreign = journal.create('another-organization', inputs())
    store.connection.close()
    identities = {'Bearer admin': server_module.Identity('human', (server_module.ADMIN_GROUP,)),
                  'Bearer observer': server_module.Identity('observer', ()),
                  'Bearer service': server_module.Identity('service:toolhive', (server_module.ADMIN_GROUP,))}
    monkeypatch.setattr(server_module, 'authenticate', lambda header, **kwargs: identities.get(header))
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server_module.Handler)
    httpd.transaction_api_factory = lambda: TransactionAPI(db)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    def call(path, token='admin', body=None):
        req = urllib.request.Request('http://127.0.0.1:' + str(httpd.server_port) + path,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={'Authorization': 'Bearer ' + token})
        try:
            with urllib.request.urlopen(req) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)
    path = '/v1/gitops/transactions/' + tx['transactionId']
    try:
        assert call(path)[0] == 200
        assert call(path, 'invalid')[0] == 401
        assert call(path, 'observer')[0] == 403
        assert call(path, 'service')[0] == 403
        assert call('/v1/gitops/transactions/' + foreign['transactionId'])[0] == 404
        assert call(path + '/resume', body={'transactionDigest': tx['transactionDigest'],
                                          'idempotencyKey': 'request-0000000001'})[0] == 409
        assert call(path + '/resume', body={'tenant': 'another-organization'})[0] == 409
        assert call(path + '/checkpoints', body={})[0] == 401
        assert call(path)[1]['attempts'] == []
    finally:
        httpd.shutdown()
        thread.join()
        httpd.server_close()


def test_unconfigured_durable_store_is_not_silently_created(tmp_path):
    db = tmp_path / 'missing.sqlite'
    status, _ = TransactionAPI(db).request('GET', '/v1/gitops/transactions/txn_' + 'a' * 64)
    assert status == 503 and not db.exists()


def test_pinned_dispatch_rejects_changed_authority_before_network(tmp_path):
    calls = []
    class Dispatcher:
        def dispatch(self, *args):
            calls.append(args)
    dispatch = ProtectedResumeDispatcher(ROOT, Dispatcher(), lambda _: {'bindingDigest': 'a' * 64})
    with pytest.raises(ValueError):
        dispatch.validate_inputs(inputs())
    assert calls == []


def test_authenticated_workflow_intake_drives_real_journal_and_binds_run(tmp_path):
    from transaction_api import WorkflowIntake
    now = dt.datetime.now(dt.timezone.utc)
    db = tmp_path / 'journal.sqlite'
    Store(db).connection.close()
    class Validator:
        def validate_inputs(self, value):
            return '', {'environment': 'release-executor-tenant-runtime'}, ''
    def observer(value):
        return {'scope': {'organization': 'admin', 'cluster': value['clusterRef'], 'namespace': value['namespace'],
                          'clusterBindingDigest': value['clusterBindingDigest']},
                'productDigest': value['artifact']['reference'].rsplit('@', 1)[1],
                'lockDigest': value['dependencyLockDigest'], 'checkedAt': now.timestamp(),
                'ready': True, 'failures': []}
    intake = WorkflowIntake(db, Validator(), observer)
    claims = {'repository_id':'1367237854','repository_owner_id':'283958313','run_id': '123', 'run_attempt': '1', 'actor': 'operator',
              'environment': 'release-executor-tenant-runtime',
              'sub': 'repo:re8ch/service-backend:environment:release-executor-tenant-runtime',
              'exp': int(now.timestamp()) + 300}
    value = {**inputs(), 'namespace': 'auth'}
    _, registered = intake.request('/v1/gitops/transactions', {'inputs': value}, claims)
    assert registered['state'] == 'ReadyToExecute' and registered['tenant'] == 'admin'
    tid, digest = registered['transactionId'], registered['transactionDigest']
    path = '/v1/gitops/transactions/' + tid + '/checkpoints'
    report = {'scope': {'organization': 'admin', 'cluster': 're8ch', 'namespace': 'auth',
                        'clusterBindingDigest': value['clusterBindingDigest']},
              'productDigest': value['artifact']['reference'].rsplit('@', 1)[1],
              'lockDigest': value['dependencyLockDigest'], 'checkedAt': now.timestamp(),
              'ready': True, 'failures': []}
    _, checked = intake.request(path, {'action': 'preflight', 'transactionDigest': digest}, claims)
    assert checked['state'] == 'ReadyToExecute'
    _, executing = intake.request(path, {'action': 'execute-start', 'transactionDigest': digest, 'attemptId': ''}, claims)
    assert executing['state'] == 'Executing'
    attempt = executing['attempts'][-1]['id']
    assert executing['approvals'][-1]['actor'] == 'github-environment-gate:operator'
    with pytest.raises(ValueError, match='another workflow run'):
        intake.request(path, {'action': 'result', 'transactionDigest': digest,
                              'attemptId': attempt, 'outcome': 'applied'}, {**claims, 'run_id': '124'})
    _, applied = intake.request(path, {'action': 'result', 'transactionDigest': digest,
                                      'attemptId': attempt, 'outcome': 'applied'}, claims)
    assert applied['state'] == 'Applied'
    assert not applied['canResume']
    with pytest.raises(ValueError):
        intake.request('/v1/gitops/transactions', {'inputs': value}, {**claims, 'environment': 'other'})


def test_dispatch_passes_only_reviewed_immutable_resume_inputs(tmp_path, monkeypatch):
    import transaction_api
    monkeypatch.setattr(transaction_api, "reviewed_lock", lambda *args: {})
    from plan import canonical, digest
    import yaml
    source = ROOT / 'contracts/releases/main-domain/main-tenant-runtime-ai-operations.yaml'
    contract = yaml.safe_load(source.read_text())
    # Use a synthetic inventory in a valid, pinned contract to isolate transport.
    inventory = ['batch/Job/auth/schema-v2']
    contract['spec']['inventory']['digest'] = digest(canonical(inventory))
    target = tmp_path / 'contracts/releases/main-domain'
    target.mkdir(parents=True)
    (target / source.name).write_text(yaml.safe_dump(contract))
    calls = []
    class Dispatcher:
        def dispatch(self, *args):
            calls.append(args)
    tx_inputs = {**inputs(), 'releaseId': contract['metadata']['name'],
                 'authority': contract['spec']['authorityDomain'], 'inventory': inventory,
                 'contractDigest': digest(canonical(contract)),
                 'artifact': {**inputs()['artifact'],
                              'reference': 'oci://ghcr.io/re8ch/service-backend-release/' + contract['metadata']['name'] + '@sha256:' + 'a' * 64,
                              'signer': contract['spec']['provenance']['signer'],
                              'issuer': contract['spec']['provenance']['issuer']}}
    dispatch = ProtectedResumeDispatcher(tmp_path, Dispatcher(), lambda _: {'bindingDigest': 'a' * 64})
    evidence = dispatch({'inputs': tx_inputs, 'transactionDigest': 'sha256:' + 'b' * 64,
                         'attempt': {'id': 'attempt_' + 'c' * 64}})
    assert evidence.endswith('attempt_' + 'c' * 64)
    repository, workflow, values = calls[0]
    assert repository == 're8ch/service-backend' and workflow == '.github/workflows/main-domain-release.yml'
    assert values['reuse_digest'] == 'sha256:' + 'a' * 64
    assert values['transaction_id'] == 'txn_' + 'b' * 64
    assert 'reviewed_takeover' not in values


def test_journal_observer_hop_calls_existing_main_route_with_original_workflow_proof(tmp_path, monkeypatch):
    from transaction_api import WorkflowIntake, RuntimeObserver
    import transaction_oidc
    import transaction_observer
    db = tmp_path / 'journal.sqlite'
    Store(db).connection.close()
    now = dt.datetime.now(dt.timezone.utc)
    value = {**inputs(), 'namespace': 'auth'}
    claims = {'repository_id':'1367237854','repository_owner_id':'283958313','run_id': '123', 'run_attempt': '1', 'actor': 'operator',
              'environment': 'release-executor-tenant-runtime',
              'sub': 'repo:re8ch/service-backend:environment:release-executor-tenant-runtime',
              'exp': int(now.timestamp()) + 300}
    def verified(header):
        if header != 'Bearer workflow-proof':
            raise ValueError('workflow identity verification failed')
        return claims
    monkeypatch.setattr(transaction_oidc, 'verify', verified)
    monkeypatch.setattr(server_module, 'authenticate', lambda _, **kwargs: None)
    monkeypatch.setattr(ProtectedResumeDispatcher, 'validate_inputs',
                        lambda *args: ('', {'environment': claims['environment']}, ''))
    import transaction_api
    monkeypatch.setattr(transaction_api, 'reviewed_lock', lambda *args: {'verifiedLock': True})
    observed = []
    def observe(service, root, actual_inputs, lock):
        observed.append((actual_inputs, lock))
        return {'scope': {'organization': 'admin', 'cluster': 're8ch', 'namespace': 'auth',
                          'clusterBindingDigest': value['clusterBindingDigest']},
                'productDigest': value['artifact']['reference'].rsplit('@', 1)[1],
                'lockDigest': value['dependencyLockDigest'], 'checkedAt': now.timestamp(),
                'ready': True, 'failures': []}
    monkeypatch.setattr(transaction_observer, 'observe', observe)
    main = ThreadingHTTPServer(('127.0.0.1', 0), server_module.Handler)
    resolver = type('Resolver', (), {'resolve': lambda *args: {}})()
    main.service = type('Service', (), {'cluster_bindings': lambda *_: resolver})()
    monkeypatch.setattr(RuntimeObserver, 'ORIGIN', 'http://127.0.0.1:' + str(main.server_port))
    journal_server = ThreadingHTTPServer(('127.0.0.1', 0), server_module.Handler)
    journal_server.transaction_workflow_verifier = verified
    journal_server.transaction_intake_factory = lambda: WorkflowIntake(db,
        ProtectedResumeDispatcher(ROOT, None, lambda _: {}), RuntimeObserver('Bearer workflow-proof'))
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (main, journal_server)]
    for thread in threads:
        thread.start()
    try:
        request = urllib.request.Request('http://127.0.0.1:' + str(journal_server.server_port) + '/v1/gitops/transactions',
            data=json.dumps({'inputs': value}).encode(), headers={'Authorization': 'Bearer workflow-proof'})
        with urllib.request.urlopen(request) as response:
            assert response.status == 200 and json.load(response)['state'] == 'ReadyToExecute'
        assert observed == [(value, {'verifiedLock': True})]
    finally:
        for instance in (main, journal_server):
            instance.shutdown()
            instance.server_close()
        for thread in threads:
            thread.join()


def test_workflow_blocked_execute_releases_only_proven_pre_mutation_attempt(tmp_path):
    from transaction_api import WorkflowIntake
    db = tmp_path / 'journal.sqlite'
    now = dt.datetime.now(dt.timezone.utc)
    store = Store(db)
    journal = Transactions(store)
    value = {**inputs(), 'namespace': 'auth'}
    tx = journal.create('admin', value)
    tid, digest = tx['transactionId'], tx['transactionDigest']
    journal.advance('admin', tid, 'Validated', 'validation-1')
    journal.advance('admin', tid, 'Signed', 'signature-1')
    journal.preflight('admin', tid, {'transactionDigest': digest, 'dependencyLockDigest': value['dependencyLockDigest'],
        'observedAt': now.isoformat(), 'expiresAt': (now + dt.timedelta(minutes=2)).isoformat(),
        'evidenceRef': 'preapproval-1', 'blockers': []})
    queued = journal.resume('admin', tid, digest, 'queue-request-0001')
    attempt = queued['attempt']['id']
    store.connection.close()
    class Validator:
        def validate_inputs(self, _):
            return '', {'environment': 'release-executor-tenant-runtime'}, ''
    report = {'scope': {'organization': 'admin', 'cluster': 're8ch', 'namespace': 'auth',
                       'clusterBindingDigest': value['clusterBindingDigest']},
              'productDigest': value['artifact']['reference'].rsplit('@', 1)[1],
              'lockDigest': value['dependencyLockDigest'], 'checkedAt': now.timestamp(),
              'ready': False, 'failures': [{'id': 'exact-job-permission', 'reason': 'missing',
                                           'repository': 're8ch/service-backend',
                                           'workflow': '.github/workflows/platform-root-bootstrap.yml'}]}
    intake = WorkflowIntake(db, Validator(), lambda _: report)
    claims = {'repository_id':'1367237854','repository_owner_id':'283958313','run_id': '123', 'run_attempt': '1', 'actor': 'operator',
              'environment': 'release-executor-tenant-runtime',
              'sub': 'repo:re8ch/service-backend:environment:release-executor-tenant-runtime',
              'exp': int(now.timestamp()) + 300}
    status, blocked = intake.request('/v1/gitops/transactions/' + tid + '/checkpoints',
        {'action': 'execute-start', 'transactionDigest': digest, 'attemptId': attempt}, claims)
    assert status == 409 and blocked['state'] == 'AwaitingPrerequisite'
    assert blocked['inputs'] == value and blocked['approvals'] == []
    check = Store(db)
    assert check.connection.execute('SELECT count(*) FROM release_reservations').fetchone()[0] == 0
    check.connection.close()
