import contextlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/cloud-platform'))
sys.path.insert(0, str(ROOT / 'operations/releases'))
from transaction_live_observation import permission_schema, accepted_state, consumer_probe
from dependency_closure import digest, canonical
from test_transaction_observer import setup, module

SCOPE = {'organization': 'admin', 'cluster': 're8ch', 'namespace': 'sandbox',
         'clusterBindingDigest': 'sha256:' + 'b' * 64}


def schema():
    return {'user': 're8ch:release-executor:api-conformance', 'groups': [], 'checks': [
        {'attributes': {'verb': 'patch', 'resource': 'configmaps', 'name': 'projection', 'namespace': 'sandbox'}, 'allowed': True},
        {'attributes': {'verb': 'get', 'resource': 'secrets', 'name': 'forbidden', 'namespace': 'sandbox'}, 'allowed': False}]}


def test_exact_live_sar_positive_negative_and_no_persistent_mutation():
    seen = []
    class Target:
        def kubectl_exec(self, argv, *, stdin, timeout):
            seen.append((argv, json.loads(stdin)))
            return {'exitCode': 0, 'stdout': json.dumps({'status': {'allowed': len(seen) == 1}})}
    expected = schema()
    profile = {'source': 'live-permissions', 'schema': expected, 'revision': 'a' * 40}
    node = {'valueDigest': digest(canonical(expected)), 'revision': 'a' * 40}
    proof = permission_schema(Target(), profile, node, SCOPE, now=lambda: 100)
    assert proof['permitted'] and proof['observedAt'] == 100
    assert len(seen) == 2
    assert all(argv == ['create', '--raw', '/apis/authorization.k8s.io/v1/subjectaccessreviews', '-f', '-'] for argv, _ in seen)
    assert seen[0][1]['spec']['user'] == expected['user']
    assert seen[1][1]['spec']['resourceAttributes']['resource'] == 'secrets'


def test_schema_only_permissions_without_live_denial_never_pass():
    class Target:
        def kubectl_exec(self, *args, **kwargs):
            return {'exitCode': 0, 'stdout': '{"status":{"allowed":true}}'}
    expected = schema()
    profile = {'source': 'live-permissions', 'schema': expected, 'revision': 'a' * 40}
    node = {'valueDigest': digest(canonical(expected)), 'revision': 'a' * 40}
    assert permission_schema(Target(), profile, node, SCOPE)['permitted'] is False
    expected['checks'] = expected['checks'][:1]
    node['valueDigest'] = digest(canonical(expected))
    with pytest.raises(ValueError, match='negative'):
        permission_schema(Target(), profile, node, SCOPE)


def test_real_runtime_context_manager_selected_and_closed(tmp_path):
    service, inputs, lock, calls = setup(tmp_path)
    events = []
    @contextlib.contextmanager
    def for_cluster(cluster, expected_digest=None):
        assert cluster == 're8ch' and expected_digest == 'b' * 64
        events.append('enter')
        try:
            yield service, {'bindingDigest': 'b' * 64}
        finally:
            events.append('exit')
    service.for_cluster = for_cluster
    assert module.observe(service, tmp_path, inputs, lock, now=100)['ready']
    assert events == ['enter', 'exit'] and len(calls) == 5


def test_missing_real_authenticated_consumer_adapter_stays_unavailable():
    expected = {'descriptorEpoch': 'sha256:' + 'a' * 64, 'schemaHash': 'b' * 64, 'tool': 'read_only'}
    assert consumer_probe(object(), {'source': 'consumer-probe', 'expectation': expected}, {}, SCOPE,
                          {'consumerExpectation': expected}) == {'unavailable': True}
