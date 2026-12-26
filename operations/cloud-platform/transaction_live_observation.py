"""Bounded live dependency proofs. SAR is an authorization review, never a write.

Profiles are reviewed source, not request arguments. No credentials, arbitrary
URLs, shell commands or Kubernetes mutation are accepted by these producers.
"""
import json
import re
import time

from dependency_closure import canonical, digest

NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,252}')


def response(target, argv, *, stdin=None):
    result = target.kubectl_exec(argv, timeout=10, **({'stdin': stdin} if stdin is not None else {}))
    if result.get('exitCode') or result.get('truncated'):
        raise ValueError('live dependency observation unavailable')
    return json.loads(result['stdout'])


def identity(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError('invalid reviewed observation identity')
    return value


def accepted_state(target, profile, scope):
    if set(profile) != {'source', 'namespace', 'name', 'key', 'valueField', 'revisionField'}:
        raise ValueError('invalid accepted state projection')
    if profile['valueField'] not in {'appliedDigest', 'payloadDigest', 'inventoryDigest', 'contractDigest'}:
        raise ValueError('unsupported accepted state commitment')
    if profile['revisionField'] not in {'sourceRevision', 'sourceCommit'}:
        raise ValueError('accepted state requires retained source revision')
    namespace, name = identity(profile['namespace']), identity(profile['name'])
    cm = response(target, ['get', 'configmap', name, '-n', namespace, '-o', 'json'])
    if cm.get('metadata', {}).get('name') != name or cm['metadata'].get('namespace') != namespace:
        raise ValueError('accepted state identity differs')
    state = json.loads(cm.get('data', {}).get(identity(profile['key']), '{}'))
    if state.get('blocked') is not False or state.get('suspended') or state.get('clusterRef') != scope['cluster']:
        return None
    # An accepted digest is not current permission/ownership/readback proof. The
    # original observer envelope must exist; old state is never freshened here.
    proof = state.get('readbackProof')
    if not isinstance(proof, dict):
        return None
    return {'scope': scope, 'observedAt': proof.get('observedAt'),
            'valueDigest': state.get(profile['valueField']), 'revision': state.get(profile['revisionField']),
            'permitted': proof.get('permitted'), 'driftFree': proof.get('driftFree')}


def permission_schema(target, profile, node, scope, *, now=time.time):
    if set(profile) != {'source', 'schema', 'revision'}:
        raise ValueError('invalid live permission projection')
    schema = profile['schema']
    if (not isinstance(schema, dict) or set(schema) != {'user', 'groups', 'checks'}
            or not isinstance(schema['groups'], list) or len(schema['groups']) > 16
            or not isinstance(schema['checks'], list) or not 1 <= len(schema['checks']) <= 64):
        raise ValueError('bounded exact permission schema required')
    user = identity(schema['user'])
    groups = [identity(v) for v in schema['groups']]
    actual_digest = digest(canonical(schema))
    if actual_digest != node['valueDigest'] or profile['revision'] != node['revision']:
        raise ValueError('reviewed permission schema commitment differs')
    # A positive-only schema cannot prove the tenant isolation boundary.
    if not any(c.get('allowed') is False for c in schema['checks']):
        raise ValueError('negative authorization proof required')
    passed = True
    for check in schema['checks']:
        if not isinstance(check, dict) or set(check) != {'attributes', 'allowed'} or type(check['allowed']) is not bool:
            raise ValueError('invalid permission check')
        attrs = check['attributes']
        if (not isinstance(attrs, dict) or not {'verb', 'resource', 'name', 'namespace'}.issubset(attrs)
                or set(attrs) - {'verb', 'resource', 'name', 'namespace', 'group', 'subresource', 'version'}):
            raise ValueError('exact named resource attributes required')
        if attrs['verb'] not in {'get', 'patch', 'update', 'create', 'delete', 'list', 'watch'}:
            raise ValueError('unsupported bounded authorization verb')
        for value in attrs.values():
            if value != '':
                identity(value)
            if value == '*':
                raise ValueError('wildcard authorization proof is forbidden')
        review = {'apiVersion': 'authorization.k8s.io/v1', 'kind': 'SubjectAccessReview',
                  'spec': {'user': user, 'groups': groups, 'resourceAttributes': attrs}}
        observed = response(target, ['create', '--raw', '/apis/authorization.k8s.io/v1/subjectaccessreviews', '-f', '-'],
                            stdin=json.dumps(review))
        status = observed.get('status', {})
        if type(status.get('allowed')) is not bool or status.get('evaluationError'):
            raise ValueError('effective authorization review is unknown')
        passed = passed and status['allowed'] == check['allowed']
    return {'scope': scope, 'observedAt': now(), 'valueDigest': actual_digest,
            'revision': profile['revision'], 'permitted': passed, 'driftFree': passed}


def consumer_probe(target, profile, node, scope, inputs):
    if set(profile) != {'source', 'expectation'} or profile['expectation'] != inputs.get('consumerExpectation'):
        raise ValueError('consumer expectation differs from immutable transaction')
    # Reuse an authenticated real-consumer adapter when published. A Kubernetes
    # client or workflow identity cannot stand in for a tenant plugin session.
    probe = getattr(target, 'transaction_consumer_probe', None)
    if probe is None:
        return {'unavailable': True}
    result = probe(profile['expectation'])
    required = {'freshSession', 'consumerAcknowledged', 'invocationPassed', 'denialPassed', 'catalogComplete'}
    if (not isinstance(result, dict) or any(result.get(k) is not True for k in required)
            or result.get('descriptorEpoch') != profile['expectation']['descriptorEpoch']
            or result.get('schemaHash') != profile['expectation']['schemaHash']
            or result.get('tool') != profile['expectation']['tool']):
        return {'unavailable': True}
    return {'scope': scope, 'observedAt': result.get('observedAt'),
            'valueDigest': 'sha256:' + result['schemaHash'], 'revision': result.get('sourceRevision'),
            'permitted': True, 'driftFree': True}


def select_fields(actual, desired):
    if isinstance(desired, dict):
        if not isinstance(actual, dict) or any(k not in actual for k in desired):
            raise ValueError('live object projection fields missing')
        return {key: select_fields(actual[key], value) for key, value in desired.items()}
    if isinstance(desired, list):
        if not isinstance(actual, list) or len(actual) != len(desired):
            raise ValueError('live object projection array differs')
        return [select_fields(value, expected) for value, expected in zip(actual, desired)]
    return actual


def live_object(target, profile, node, scope, *, now=time.time):
    if set(profile) != {'source', 'resource', 'namespace', 'name', 'projection', 'revision'}:
        raise ValueError('invalid reviewed live object projection')
    # Release prerequisites may inspect only exact authority/read-only objects,
    # never Secret values or arbitrary executable pod/log surfaces.
    if profile['resource'] not in {'roles.rbac.authorization.k8s.io', 'rolebindings.rbac.authorization.k8s.io', 'configmaps'}:
        raise ValueError('unsupported prerequisite object')
    namespace, name = identity(profile['namespace']), identity(profile['name'])
    expected = profile['projection']
    if expected.get('metadata') != {'name': name, 'namespace': namespace} or profile['revision'] != node['revision']:
        raise ValueError('live projection identity is not source-bound')
    actual = response(target, ['get', profile['resource'], name, '-n', namespace, '-o', 'json'])
    selected = select_fields(actual, expected)
    actual_digest = digest(canonical(selected))
    matches = selected == expected and actual_digest == node['valueDigest']
    # The immutable source revision labels the reviewed schema/projection. The
    # live canonical content is measured independently before that pin is used.
    return {'scope': scope, 'observedAt': now(), 'valueDigest': actual_digest,
            'revision': profile['revision'], 'permitted': matches, 'driftFree': matches}


def not_applicable(profile, node, scope, inputs, *, now=time.time):
    if set(profile) != {'source', 'predicate', 'revision'}:
        raise ValueError('invalid reviewed applicability predicate')
    predicate = profile['predicate']
    if (node['kind'] != 'migration-schema' or not isinstance(predicate, dict)
            or set(predicate) != {'applicable', 'kind', 'contractDigest', 'reason'}
            or predicate['applicable'] is not False or predicate['kind'] != node['kind']
            or predicate['contractDigest'] != inputs['contractDigest']
            or not isinstance(predicate['reason'], str) or not predicate['reason']
            or inputs['releaseId'] != 'api-conformance-runner-projection'
            or inputs['inventory'] != ['core/ConfigMap/api-conformance-runners/api-conformance-runner-projection-contract']
            or profile['revision'] != node['revision']):
        raise ValueError('migration absence not proven by the selected signed inventory')
    return {'scope': scope, 'observedAt': now(), 'valueDigest': digest(canonical(predicate)),
            'revision': profile['revision'], 'permitted': True, 'driftFree': True}


def consumer_schema(target, profile, node, scope, inputs, *, now=time.time):
    import hashlib
    if (set(profile) != {'source', 'schemaHash', 'revision'} or profile['revision'] != node['revision']
            or inputs.get('consumerExpectation') != {'kind': 'release-projection', 'schemaHash': profile['schemaHash']}):
        raise ValueError('consumer schema differs from reviewed expectation')
    deployment = response(target, ['get', 'deployment', 'api-conformance-controller', '-n', 'api-conformance-system', '-o', 'json'])
    volume, = [v for v in deployment['spec']['template']['spec']['volumes'] if v['name'] == 'code']
    code_name = identity(volume['configMap']['name'])
    cm = response(target, ['get', 'configmap', code_name, '-n', 'api-conformance-system', '-o', 'json'])
    actual = hashlib.sha256(cm.get('data', {}).get('release_projection_probe.py', '').encode()).hexdigest()
    if actual != profile['schemaHash'] or 'sha256:' + actual != node['valueDigest']:
        return {'scope': scope, 'observedAt': now(), 'valueDigest': 'sha256:' + actual,
                'revision': profile['revision'], 'permitted': False, 'driftFree': False}
    schema = {'user': 'system:serviceaccount:api-conformance-runners:release-projection-consumer',
              'groups': ['system:serviceaccounts', 'system:serviceaccounts:api-conformance-runners', 'system:authenticated'],
              'checks': [{'attributes': {'verb': 'get', 'resource': 'configmaps', 'name': name,
                                          'namespace': 'api-conformance-runners'}, 'allowed': True}
                         for name in ('api-conformance-runner-projection-contract', 're8ch-release-state-api-conformance-runner-projection')] +
                        [{'attributes': {'verb': 'get', 'resource': 'secrets', 'name': 'release-projection-negative-probe',
                                         'namespace': 'api-conformance-runners'}, 'allowed': False}]}
    access = permission_schema(target, {'source': 'live-permissions', 'schema': schema, 'revision': profile['revision']},
                               {'valueDigest': digest(canonical(schema)), 'revision': profile['revision']}, scope, now=now)
    return {**access, 'valueDigest': 'sha256:' + actual}
