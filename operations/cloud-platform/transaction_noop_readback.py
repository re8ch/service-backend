"""Exact sandbox accepted-state and owned-object comparison; no cluster writes."""
import hashlib
import json
from pathlib import Path


def compare(target, repository_root, inputs):
    import yaml
    from unified_bundle import canonical, compile_bundle, digest, validate_schema
    release = 'api-conformance-runner-projection'
    namespace = 'api-conformance-runners'
    if (inputs['releaseId'] != release or inputs['namespace'] != namespace or inputs['clusterRef'] != 're8ch'):
        raise ValueError('fixed no-op comparison profile required')
    contract = yaml.safe_load((Path(repository_root) / 'contracts/releases' / (release + '.yaml')).read_text())
    desired = {'apiVersion': 'v1', 'kind': 'ConfigMap',
               'metadata': {'name': release + '-contract', 'namespace': namespace},
               'data': {'authority': 'flux-system-policy-boundary'}}
    archive, manifest = compile_bundle(contract, json.dumps(desired).encode())
    if (inputs['contractDigest'] != digest(canonical(contract)) or inputs['artifact']['payloadDigest'] != digest(archive)
            or inputs['inventory'] != manifest['inventory']):
        raise ValueError('reviewed no-op payload differs from transaction')
    def read(name):
        result = target.kubectl_exec(['get', 'configmap', name, '-n', namespace, '-o', 'json', '--show-managed-fields=true', '--ignore-not-found=true'], timeout=2)
        if result.get('exitCode') or result.get('truncated'):
            raise OSError('no-op readback unavailable')
        if not result.get('stdout', '').strip():
            raise ValueError('owned or accepted-state object is missing')
        value = json.loads(result['stdout'])
        if value.get('metadata', {}).get('name') != name or value['metadata'].get('namespace') != namespace:
            raise ValueError('no-op readback identity differs')
        return value
    envelope = read('re8ch-release-state-' + release)
    state = json.loads(envelope.get('data', {}).get('accepted-state.json', '{}'))
    validate_schema(state, 'release-accepted-state.schema.json')
    artifact = inputs['artifact']
    reference, artifact_digest = artifact['reference'].rsplit('@', 1)
    if (state.get('schemaVersion') != 'delivery.re8ch.com/accepted-state/v1alpha1'
            or state.get('releaseId') != release or state.get('clusterRef') != inputs['clusterRef']
            or state.get('bundleReference') != reference
            or state.get('appliedDigest') != artifact_digest
            or state.get('acceptedDigest', state.get('healthyDigest')) != artifact_digest
            or state.get('healthyDigest') not in {None, artifact_digest}
            or state.get('payloadDigest') != artifact['payloadDigest']
            or state.get('inventoryDigest') != manifest['inventoryDigest'] or state.get('inventory') != manifest['inventory']
            or state.get('objectRefs') != [{'apiVersion': 'v1', 'kind': 'ConfigMap', 'namespace': namespace, 'name': desired['metadata']['name']}]
            or state.get('blocked') is not False or state.get('suspended', False)):
        raise ValueError('accepted state drift; no execution retry is authorized')
    if state.get('clusterBindingDigest') and 'sha256:' + state['clusterBindingDigest'].removeprefix('sha256:') != inputs['clusterBindingDigest']:
        raise ValueError('accepted state cluster binding differs')
    live = read(desired['metadata']['name'])
    owned = any(field.get('manager') == contract['spec']['authorization']['fieldManager']
                and field.get('operation') == 'Apply'
                and 'f:authority' in field.get('fieldsV1', {}).get('f:data', {})
                for field in live['metadata'].get('managedFields', []))
    if not owned or live.get('data') != desired['data'] or live.get('binaryData'):
        raise ValueError('owned projection drift; no-op is not proven')
    commitments = {'accepted': {key: state.get(key) for key in (
        'schemaVersion', 'releaseId', 'clusterRef', 'clusterBindingDigest', 'lastOperationId', 'requestDigest',
        'bundleReference', 'payloadDigest', 'appliedDigest', 'acceptedDigest', 'healthyDigest',
        'inventoryDigest', 'inventory', 'objectRefs', 'sequence', 'blocked', 'suspended')}, 'stateUid': envelope['metadata'].get('uid'),
                   'projectionUid': live['metadata'].get('uid'), 'projection': desired}
    if not commitments['stateUid'] or not commitments['projectionUid']:
        raise ValueError('readback object identity unavailable')
    return 'sha256:' + hashlib.sha256(canonical(commitments)).hexdigest()
