import copy
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location('dependency_closure', Path(__file__).resolve().parents[1] / 'operations/releases/dependency_closure.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
SCOPE = {'organization': 'tenant-a', 'cluster': 're8ch', 'namespace': 'tenant-a',
         'clusterBindingDigest': 'sha256:' + 'b' * 64}
PRODUCT = 'sha256:' + 'a' * 64


def fixture():
    blobs = {}

    def add(kind, edges=(), **fields):
        node = {'id': kind, 'kind': kind, 'repository': 're8ch/identity-gitops',
                'workflow': '.github/workflows/static-release.yml', 'revision': '1' * 40,
                'valueDigest': m.digest(kind.encode()), 'dependencies': list(edges), **fields}
        raw = m.canonical(node)
        ref = m.digest(raw)
        blobs[ref] = raw
        return ref

    leaves = [add(kind) for kind in sorted(m.KINDS - {'contract'})]
    root = add('contract', leaves)
    return blobs, root, add


def observation(node, scope):
    return {'scope': scope, 'valueDigest': node['valueDigest'], 'revision': node['revision'],
            'observedAt': 100, 'permitted': True, 'driftFree': True}


def test_selected_only_and_hot_cache_avoid_unrelated_private_fetch():
    blobs, root, add = fixture()
    unrelated = add('contract', ['sha256:' + 'f' * 64], id='private-other')
    opened = []

    def load(ref):
        opened.append(ref)
        assert ref != unrelated
        return blobs[ref]

    resolver = m.Resolver(load)
    cold = resolver.resolve(root, PRODUCT, SCOPE)
    count = len(opened)
    assert count == 8
    assert resolver.resolve(root, PRODUCT, SCOPE) == cold
    assert len(opened) == count
    cold['scope']['organization'] = 'changed'
    assert resolver.resolve(root, PRODUCT, SCOPE)['scope'] == SCOPE


@pytest.mark.parametrize('kind', ['root-seed', 'authority', 'permission-schema'])
def test_precise_stale_owner_and_platform_advance_preserves_product(kind):
    blobs, root, _ = fixture()
    lock = m.Resolver(blobs.__getitem__).resolve(root, PRODUCT, SCOPE)

    def stale(node, scope):
        state = observation(node, scope)
        if node['kind'] == kind:
            state['revision'] = '0' * 40
        return state

    bad = m.preflight(lock, stale, attempt_id='before', now=100)
    assert not bad['ready']
    failure, = bad['failures']
    required = next(n for n in lock['nodes'] if n['kind'] == kind)
    assert all(failure[key] == required[key] for key in
               ('id', 'kind', 'repository', 'workflow', 'valueDigest', 'revision'))
    assert failure['reason'] == 'stale-dependency'
    assert failure['observedRevision'] == '0' * 40
    good = m.preflight(lock, observation, attempt_id='after', now=100)
    assert good['ready']
    assert good['productDigest'] == bad['productDigest'] == PRODUCT
    assert good['lockDigest'] == bad['lockDigest']


@pytest.mark.parametrize('change,reason', [
    ({'observedAt': 1}, 'expired-observation'),
    ({'observedAt': 101}, 'expired-observation'),
    ({'scope': {**SCOPE, 'organization': 'tenant-b'}}, 'wrong-target'),
    ({'scope': {**SCOPE, 'clusterBindingDigest': 'sha256:' + 'c' * 64}}, 'wrong-target'),
    ({'permitted': False}, 'runtime-proof-failed'),
    ({'driftFree': False}, 'runtime-proof-failed'),
])
def test_runtime_proof_is_rechecked_each_attempt(change, reason):
    blobs, root, _ = fixture()
    lock = m.Resolver(blobs.__getitem__).resolve(root, PRODUCT, SCOPE)
    assert m.preflight(lock, observation, attempt_id='first', now=100)['ready']
    result = m.preflight(lock, lambda n, s: observation(n, s) | change, attempt_id='next', now=100)
    assert {f['reason'] for f in result['failures']} == {reason}


@pytest.mark.parametrize('mode', ['mutable-image', 'duplicate-edge', 'missing-consumer', 'duplicate-id', 'changed-bytes'])
def test_bad_immutable_inputs(mode):
    blobs, root, add = fixture()
    node = json.loads(blobs[root])
    if mode == 'mutable-image':
        image = add('runtime-image', valueDigest='registry.example/app:latest')
        node['dependencies'] = [image if json.loads(blobs[r])['kind'] == 'runtime-image' else r for r in node['dependencies']]
    elif mode == 'duplicate-edge':
        node['dependencies'].append(node['dependencies'][0])
    elif mode == 'missing-consumer':
        node['dependencies'] = [r for r in node['dependencies'] if json.loads(blobs[r])['kind'] != 'consumer-schema']
    elif mode == 'duplicate-id':
        node['dependencies'].append(add('renderer', id='authority'))
    else:
        blobs[root] += b' '
    if mode != 'changed-bytes':
        raw = m.canonical(node)
        root = m.digest(raw)
        blobs[root] = raw
    with pytest.raises(ValueError):
        m.Resolver(blobs.__getitem__).resolve(root, PRODUCT, SCOPE)


def test_transitive_diamond_loads_shared_dependency_once():
    blobs, _, add = fixture()
    shared = add('consumer-schema')
    leaves = [add(kind, [shared]) for kind in sorted(m.KINDS - {'contract', 'consumer-schema'})]
    root = add('contract', leaves)
    opened = []
    resolver = m.Resolver(lambda ref: (opened.append(ref), blobs[ref])[1])
    assert len(resolver.resolve(root, PRODUCT, SCOPE)['nodes']) == 8
    assert opened.count(shared) == 1


def test_concurrent_tenants_have_independent_scope_and_observations():
    blobs, root, _ = fixture()

    def run(i):
        scope = {**SCOPE, 'organization': 'tenant-' + str(i), 'namespace': 'tenant-' + str(i)}
        resolver = m.Resolver(blobs.__getitem__)
        lock = resolver.resolve(root, PRODUCT, scope)
        report = m.preflight(lock, observation, attempt_id='attempt-' + str(i), now=100)
        assert report['scope'] == scope and report['ready']
        return lock['lockDigest']

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert len(set(pool.map(run, range(32)))) == 32


def test_missing_is_redacted_and_lock_tamper_rejected():
    blobs, root, _ = fixture()
    lock = m.Resolver(blobs.__getitem__).resolve(root, PRODUCT, SCOPE)
    result = m.preflight(lock, lambda *_: None, attempt_id='missing', now=100)
    assert {f['reason'] for f in result['failures']} == {'missing'}
    changed = copy.deepcopy(lock)
    changed['productDigest'] = 'sha256:' + '0' * 64
    with pytest.raises(ValueError, match='lock digest'):
        m.preflight(changed, observation, attempt_id='tamper', now=100)


def test_rehashed_lock_cannot_remove_prerequisite_or_add_unrelated_nodes():
    blobs, root, add = fixture()
    lock = m.Resolver(blobs.__getitem__).resolve(root, PRODUCT, SCOPE)
    lock['nodes'] = [n for n in lock['nodes'] if n['kind'] != 'root-seed']
    lock['lockDigest'] = m.digest(m.canonical({k: v for k, v in lock.items() if k != 'lockDigest'}))
    with pytest.raises((ValueError, KeyError)):
        m.preflight(lock, observation, attempt_id='missing', now=100)


def test_untrusted_runtime_messages_are_never_reported():
    blobs, root, _ = fixture()
    lock = m.Resolver(blobs.__getitem__).resolve(root, PRODUCT, SCOPE)
    report = m.preflight(lock, lambda n, s: observation(n, s) | {
        'valueDigest': 'SECRET password', 'revision': 'SECRET bearer token', 'stderr': 'SECRET'},
        attempt_id='redaction', now=100)
    assert not report['ready'] and 'SECRET' not in json.dumps(report)


def test_all_observations_are_checked_after_slow_reads_complete():
    blobs, root, _ = fixture()
    lock = m.Resolver(blobs.__getitem__).resolve(root, PRODUCT, SCOPE)
    result = m.preflight(lock, observation, attempt_id='slow', now=lambda: 161)
    assert not result['ready'] and result['checkedAt'] == 161
    assert {f['reason'] for f in result['failures']} == {'expired-observation'}
