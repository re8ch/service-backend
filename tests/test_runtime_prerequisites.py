import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
from runtime_prerequisites import gate


def run(allowed, existing=True):
    calls = []
    def command(argv, stdin=None):
        calls.append((argv, stdin))
        if '--ignore-not-found' in argv:
            return SimpleNamespace(stdout='')
        body = {'resources': [{'name': 'jobs', 'kind': 'Job', 'namespaced': True}]} if argv[1] == 'get' else {'status': {'allowed': allowed}}
        return SimpleNamespace(stdout=json.dumps(body))
    executor = SimpleNamespace(command=command, now=lambda: SimpleNamespace(timestamp=lambda: 100))
    contract = {'spec': {'target': {'cluster': 're8ch', 'namespace': 'demo'}, 'authorization': {'requireExisting': existing}}}
    operation = {'operationId': 'attempt', 'bundle': {'digest': 'sha256:' + 'a' * 64}}
    objects = [{'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': {'name': 'migration-v2', 'namespace': 'demo'}}]
    return gate(executor)(contract, operation, objects), calls


def test_exact_permissions_use_discovery_and_never_apply():
    report, calls = run(True)
    assert report['ready']
    assert len(calls) == 3
    assert all('apply' not in argv and 'patch' not in argv for argv, _ in calls)
    reviews = [json.loads(body)['spec']['resourceAttributes'] for _, body in calls if body]
    assert {r['verb'] for r in reviews} == {'get', 'patch'}
    assert all(r['name'] == 'migration-v2' and r['namespace'] == 'demo' for r in reviews)


def test_denied_permission_is_exact_and_blocks():
    report, _ = run(False)
    assert not report['ready']
    assert all(f['resource'] == 'jobs' and f['name'] == 'migration-v2' for f in report['failures'])


def test_create_check_has_no_resource_name():
    _, calls = run(True, existing=False)
    create, = [json.loads(body)['spec']['resourceAttributes'] for _, body in calls if body and json.loads(body)['spec']['resourceAttributes']['verb'] == 'create']
    assert 'name' not in create


def test_independent_permission_reviews_run_concurrently():
    import threading
    barrier = threading.Barrier(2)
    def command(argv, stdin=None):
        if stdin:
            barrier.wait(timeout=5)
            return SimpleNamespace(stdout=json.dumps({'status': {'allowed': True}}))
        return SimpleNamespace(stdout=json.dumps({'resources': [{'name': 'jobs', 'kind': 'Job', 'namespaced': True}]}))
    executor = SimpleNamespace(command=command, now=lambda: SimpleNamespace(timestamp=lambda: 100))
    contract = {'spec': {'target': {'cluster': 're8ch', 'namespace': 'demo'}, 'authorization': {'requireExisting': True}}}
    operation = {'operationId': 'attempt', 'bundle': {'digest': 'sha256:' + 'a' * 64}}
    objects = [{'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': {'name': 'migration-v2', 'namespace': 'demo'}}]
    report = gate(executor)(contract, operation, objects)
    assert report['ready'] and report['checkedPermissions'] == 2 and report['checkedObjects'] == 1
    assert report['durationMs'] >= 0


def test_existing_object_reads_run_concurrently_without_create_checks():
    import threading
    barrier = threading.Barrier(2)
    reviews = []
    def command(argv, stdin=None):
        if '--ignore-not-found' in argv:
            barrier.wait(timeout=5)
            return SimpleNamespace(stdout='configmap/existing')
        if stdin:
            reviews.append(json.loads(stdin)['spec']['resourceAttributes'])
            return SimpleNamespace(stdout=json.dumps({'status': {'allowed': True}}))
        return SimpleNamespace(stdout=json.dumps({'resources': [{'name': 'configmaps', 'kind': 'ConfigMap', 'namespaced': True}]}))
    executor = SimpleNamespace(command=command, now=lambda: SimpleNamespace(timestamp=lambda: 100))
    contract = {'spec': {'target': {'cluster': 're8ch', 'namespace': 'demo'}, 'authorization': {'requireExisting': False}}}
    operation = {'operationId': 'attempt', 'bundle': {'digest': 'sha256:' + 'a' * 64}}
    objects = [{'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': name, 'namespace': 'demo'}} for name in ('one', 'two')]
    report = gate(executor)(contract, operation, objects)
    assert report['ready'] and report['checkedPermissions'] == 4
    assert all(review['verb'] != 'create' for review in reviews)
