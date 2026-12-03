import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
import dependency_admission as admission
import dependency_closure as closure
from test_dependency_closure import fixture, SCOPE, PRODUCT

CONTRACT = {'metadata': {'name': 'selected'}, 'spec': {'target': {
    'cluster': SCOPE['cluster'], 'namespace': SCOPE['namespace'],
    'clusterBindingDigest': SCOPE['clusterBindingDigest'].split(':')[1]}}}


def setup():
    blobs, _, add = fixture()
    leaves = [ref for ref, raw in blobs.items() if json.loads(raw)['kind'] != 'contract']
    root = add('contract', leaves, valueDigest=closure.digest(closure.canonical(CONTRACT)))
    lock = closure.Resolver(blobs.__getitem__).resolve(root, PRODUCT, SCOPE)
    profile = next(n for n in lock['nodes'] if n['kind'] == 'root-seed')['valueDigest']
    state = {'schemaVersion': 'delivery.re8ch.com/accepted-state/v1alpha1',
             'lastOperationId': '11111111-1111-4111-8111-111111111111',
             'releaseId': 'root-profile', 'clusterRef': SCOPE['cluster'],
             'clusterBindingDigest': SCOPE['clusterBindingDigest'].split(':')[1],
             'appliedDigest': profile, 'acceptedDigest': profile, 'blocked': False,
             'requestDigest': 'sha256:' + 'c' * 64, 'bundleReference': 'oci://registry.example/root',
             'payloadDigest': 'sha256:' + 'd' * 64, 'inventoryDigest': 'sha256:' + 'e' * 64,
             'inventory': [], 'objectRefs': [], 'sequence': 1, 'updatedAt': '2026-12-04T00:00:00Z'}
    summary = {'schemaVersion': admission.SUMMARY_VERSION, 'scope': copy.deepcopy(SCOPE),
               'profileDigest': profile, 'dependencies': [
                   {key: n[key] for key in ('id', 'valueDigest', 'revision')}
                   for n in lock['nodes'] if n['kind'] in admission.RUNTIME_KINDS]}
    cm = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'ssa-state-root-profile', 'namespace': 'gitops-system'},
          'data': {'accepted-state.json': json.dumps(state), 'dependency-summary.json': json.dumps(summary)}}
    return lock, cm


def options(lock):
    return {'contract': CONTRACT, 'product_digest': PRODUCT, 'scope': SCOPE,
            'selected_contract': lock['selectedContract'], 'lock_digest': lock['lockDigest'],
            'attempt_id': 'attempt-1', 'now': 100}


def observer(cm, read_calls=None, proofs=None):
    def read(ns, name):
        if read_calls is not None:
            read_calls.append((ns, name))
        return copy.deepcopy(cm)

    def prove(node, scope):
        if proofs is not None:
            proofs.append((node['id'], scope))
        return True, True

    return admission.AcceptedProfileObserver(read, prove, namespace='gitops-system',
                                             name='ssa-state-root-profile', release_id='root-profile', now=lambda: 100)


def test_admission_shares_one_fresh_read_per_attempt_but_never_between_attempts():
    lock, cm = setup()
    reads, proofs = [], []
    source = observer(cm, reads, proofs)
    assert admission.admit(lock, source, **options(lock))['ready']
    assert len(reads) == 1 and len(proofs) == 5
    assert admission.admit(lock, source, **(options(lock) | {'attempt_id': 'attempt-2'}))['ready']
    assert len(reads) == 2 and len(proofs) == 10


@pytest.mark.parametrize('field,value', [
    ('product_digest', 'sha256:' + '0' * 64),
    ('selected_contract', 'sha256:' + '0' * 64),
    ('lock_digest', 'sha256:' + '0' * 64),
    ('scope', SCOPE | {'organization': 'tenant-b'}),
    ('contract', CONTRACT | {'metadata': {'name': 'different'}}),
])
def test_binding_rejects_substitution_before_reading_cluster(field, value):
    lock, cm = setup()
    reads = []
    with pytest.raises(ValueError):
        admission.admit(lock, observer(cm, reads), **(options(lock) | {field: value}))
    assert not reads


@pytest.mark.parametrize('field,value', [
    ('blocked', True), ('suspended', True), ('releaseId', 'other'),
    ('clusterRef', 'other'), ('clusterBindingDigest', '0' * 64),
    ('acceptedDigest', 'sha256:' + '0' * 64),
])
def test_unaccepted_or_cross_target_root_state_fails_closed(field, value):
    lock, cm = setup()
    state = json.loads(cm['data']['accepted-state.json']) | {field: value}
    cm['data']['accepted-state.json'] = json.dumps(state)
    report = admission.admit(lock, observer(cm), **options(lock))
    assert not report['ready']
    assert {f['reason'] for f in report['failures']} == {'observation-unavailable'}


def test_live_applied_profile_overrides_falsely_current_summary_entry():
    lock, cm = setup()
    state = json.loads(cm['data']['accepted-state.json'])
    summary = json.loads(cm['data']['dependency-summary.json'])
    for key in ('acceptedDigest', 'appliedDigest'):
        state[key] = 'sha256:' + '0' * 64
    summary['profileDigest'] = state['appliedDigest']
    cm['data']['accepted-state.json'] = json.dumps(state)
    cm['data']['dependency-summary.json'] = json.dumps(summary)
    report = admission.admit(lock, observer(cm), **options(lock))
    failure, = report['failures']
    assert failure['kind'] == 'root-seed' and failure['reason'] == 'stale-dependency'
    assert failure['observedValueDigest'] == state['appliedDigest']


def test_stale_profile_can_advance_without_rebuilding_product_or_rewriting_lock():
    lock, cm = setup()
    source = observer(cm)
    expected = cm['data']['dependency-summary.json']
    stale = json.loads(expected)
    next(e for e in stale['dependencies'] if e['id'] == 'permission-schema')['revision'] = '0' * 40
    cm['data']['dependency-summary.json'] = json.dumps(stale)
    failed = admission.admit(lock, source, **options(lock))
    assert not failed['ready']
    cm['data']['dependency-summary.json'] = expected
    success = admission.admit(lock, source, **(options(lock) | {'attempt_id': 'attempt-2'}))
    assert success['ready']
    assert success['productDigest'] == failed['productDigest']
    assert success['lockDigest'] == failed['lockDigest']


def test_missing_summary_and_raw_backend_errors_are_redacted():
    lock, cm = setup()
    source = observer(cm)
    source.read_configmap = lambda *_: (_ for _ in ()).throw(RuntimeError('SECRET bearer credential'))
    report = admission.admit(lock, source, **options(lock))
    assert not report['ready'] and 'SECRET' not in json.dumps(report)


def test_snapshot_cannot_assert_permission_or_drift_without_live_proof():
    lock, cm = setup()
    source = observer(cm)
    source.prove = lambda *_: (False, False)
    report = admission.admit(lock, source, **options(lock))
    assert not report['ready']
    assert {f['reason'] for f in report['failures']} == {'runtime-proof-failed'}


def test_executor_adapter_binds_cluster_and_only_reads_exact_configmap():
    calls = []
    executor = SimpleNamespace(bind_cluster_target=lambda c: calls.append(c),
        command=lambda argv: (calls.append(argv), SimpleNamespace(stdout='{"kind":"ConfigMap"}'))[1])
    read = admission.executor_summary_reader(executor, CONTRACT)
    assert read('gitops-system', 'ssa-state-root-profile') == {'kind': 'ConfigMap'}
    assert calls == [CONTRACT, ['kubectl', 'get', 'configmap', 'ssa-state-root-profile', '-n', 'gitops-system', '-o', 'json']]
    with pytest.raises(ValueError):
        read('gitops-system', '--token=SECRET')
    assert len(calls) == 2


def test_unavailable_profile_is_read_once_per_attempt_and_retried_next_attempt():
    lock, cm = setup()
    reads = []
    source = observer(cm)

    def unavailable(*args):
        reads.append(args)
        raise RuntimeError('temporary unavailable')

    source.read_configmap = unavailable
    assert not admission.admit(lock, source, **options(lock))['ready']
    assert len(reads) == 1
    assert not admission.admit(lock, source, **(options(lock) | {'attempt_id': 'retry'}))['ready']
    assert len(reads) == 2


def test_required_admission_stops_pipeline_before_signing_and_links_profile_operation():
    lock, cm = setup()
    source = observer(cm)
    source.prove = lambda *_: (False, False)
    signed = []

    def pipeline():
        report = admission.require_admission(lock, source, **options(lock))
        signed.append(PRODUCT)
        return report

    with pytest.raises(admission.DependencyBlocked) as failure:
        pipeline()
    assert not signed and not failure.value.report['ready']
    source.prove = lambda *_: (True, True)
    report = pipeline()
    assert signed == [PRODUCT]
    assert len(report['evidence']) == 5
    assert {e['operationId'] for e in report['evidence']} == {'11111111-1111-4111-8111-111111111111'}


def test_executor_admission_verifies_lock_provenance_and_binds_real_operation():
    lock, cm = setup()
    calls = []

    def verified():
        calls.append('verified-lock')
        return lock, lock['lockDigest']

    def make_observer(contract, objects):
        calls.append(('observer', contract, objects))
        return observer(cm)

    gate = admission.ExecutorAdmission(verified, make_observer, selected_contract=lock['selectedContract'],
                                       scope=SCOPE, now=lambda: 100)
    operation = {'bundle': {'digest': PRODUCT}, 'operationId': '11111111-1111-4111-8111-111111111111'}
    report = gate(CONTRACT, operation, [{'kind': 'Job'}])
    assert report['ready'] and report['attemptId'] == operation['operationId']
    assert calls == ['verified-lock', ('observer', CONTRACT, [{'kind': 'Job'}])]
    with pytest.raises(ValueError, match='product or tenant'):
        gate(CONTRACT, {'bundle': {'digest': 'sha256:' + '0' * 64}, 'operationId': operation['operationId']}, [])


def test_summary_schema_rejects_duplicate_ids_and_unreviewed_payload_fields():
    lock, cm = setup()
    summary = json.loads(cm['data']['dependency-summary.json'])
    summary['dependencies'].append(summary['dependencies'][0])
    cm['data']['dependency-summary.json'] = json.dumps(summary)
    assert not admission.admit(lock, observer(cm), **options(lock))['ready']
    summary['dependencies'].pop()
    summary['credentials'] = 'SECRET'
    cm['data']['dependency-summary.json'] = json.dumps(summary)
    report = admission.admit(lock, observer(cm), **options(lock))
    assert not report['ready'] and 'SECRET' not in json.dumps(report)


def test_each_schema_is_read_from_its_own_authority_without_mirroring_under_root():
    lock, root_cm = setup()
    consumer_cm = copy.deepcopy(root_cm)
    consumer_cm['metadata']['name'] = 'ssa-state-consumer-profile'
    consumer_state = json.loads(consumer_cm['data']['accepted-state.json'])
    consumer_state['releaseId'] = 'consumer-profile'
    consumer_state['acceptedDigest'] = consumer_state['appliedDigest'] = 'sha256:' + 'f' * 64
    consumer_cm['data']['accepted-state.json'] = json.dumps(consumer_state)
    owned = {'consumer-schema', 'migration-schema'}
    root_summary = json.loads(root_cm['data']['dependency-summary.json'])
    consumer_summary = copy.deepcopy(root_summary)
    root_summary['dependencies'] = [e for e in root_summary['dependencies'] if e['id'] not in owned]
    consumer_summary['dependencies'] = [e for e in consumer_summary['dependencies'] if e['id'] in owned]
    consumer_summary['profileDigest'] = consumer_state['appliedDigest']
    root_cm['data']['dependency-summary.json'] = json.dumps(root_summary)
    consumer_cm['data']['dependency-summary.json'] = json.dumps(consumer_summary)
    reads = []

    def read(namespace, name):
        reads.append(name)
        return copy.deepcopy(consumer_cm if name == 'ssa-state-consumer-profile' else root_cm)

    root_source = admission.AcceptedProfileObserver(read, lambda *_: (True, True), namespace='gitops-system',
        name='ssa-state-root-profile', release_id='root-profile', now=lambda: 100)
    consumer_source = admission.AcceptedProfileObserver(read, lambda *_: (True, True), namespace='gitops-system',
        name='ssa-state-consumer-profile', release_id='consumer-profile', now=lambda: 100)
    by_id = {n['id']: consumer_source if n['id'] in owned else root_source
             for n in lock['nodes'] if n['kind'] in admission.RUNTIME_KINDS}
    sources = admission.ProfileObservers(by_id)
    assert admission.admit(lock, sources, **options(lock))['ready']
    assert sorted(reads) == ['ssa-state-consumer-profile', 'ssa-state-root-profile']
    # Removing the independently owned consumer source must fail; root has no fallback.
    del by_id['consumer-schema']
    report = admission.admit(lock, admission.ProfileObservers(by_id), **options(lock))
    failure, = report['failures']
    assert failure['id'] == 'consumer-schema' and failure['reason'] == 'missing'
