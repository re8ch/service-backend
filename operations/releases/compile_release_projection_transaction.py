"""Compile the one reviewed nonbusiness projection transaction from real source hashes.

No observedAt/permitted/driftFree fields are generated: runtime proof comes only
from exact object readback, SAR and a fresh conformance consumer run.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import yaml

from dependency_closure import Resolver, canonical, digest

ROOT = Path(__file__).resolve().parents[2]
RELEASE = 'api-conformance-runner-projection'
WORKFLOW = '.github/workflows/unified-release.yml'
CONTRACT = 'contracts/releases/' + RELEASE + '.yaml'
ROLE_SOURCE = 'clusters/re8ch/components/ops/github-actions-release-executor-rbac.yaml'
PROBE = 'operations/api-conformance/release_projection_probe.py'
SOURCES = [CONTRACT, ROLE_SOURCE, PROBE, 'operations/api-conformance/runner-projection/policy.yaml',
           'operations/releases/unified_bundle.py']


def compile_profiles(root, revision, binding):
    if not re.fullmatch(r'[0-9a-f]{40}', revision) or not re.fullmatch(r'sha256:[0-9a-f]{64}', binding):
        raise ValueError('exact committed source revision and cluster binding digest required')
    root = Path(root)
    contract = yaml.safe_load((root / CONTRACT).read_text())
    expected_inventory = ['core/ConfigMap/api-conformance-runners/api-conformance-runner-projection-contract']
    if (contract['metadata']['name'] != RELEASE or contract['spec']['target'] != {'cluster': 're8ch', 'namespace': 'api-conformance-runners'}
            or contract['spec']['inventory']['digest'] != digest(canonical(expected_inventory))
            or contract['spec']['provenance']['workflow'] != WORKFLOW):
        raise ValueError('projection sandbox contract changed')
    source = yaml.safe_load((root / 'operations/api-conformance/runner-projection/policy.yaml').read_text())
    if (source['kind'] != 'ConfigMap' or source['metadata'] != {'name': 'api-conformance-runner-projection-contract',
            'namespace': 'api-conformance-runners'} or source['data'] != {'authority': 'flux-system-policy-boundary'}):
        raise ValueError('projection source changed or contains executable resources')
    objects = list(yaml.safe_load_all((root / ROLE_SOURCE).read_text()))
    role = next(o for o in objects if o and o['kind'] == 'Role' and o['metadata']['name'] == 'release-executor-api-conformance-canary')
    binding_object = next(o for o in objects if o and o['kind'] == 'RoleBinding' and o['metadata']['name'] == role['metadata']['name'])
    def projection(obj):
        keys = ['rules'] if obj['kind'] == 'Role' else ['roleRef', 'subjects']
        return {'apiVersion': obj['apiVersion'], 'kind': obj['kind'], 'metadata': {
            'name': obj['metadata']['name'], 'namespace': obj['metadata']['namespace']}, **{k: obj[k] for k in keys}}
    root_projection, authority_projection = projection(role), projection(binding_object)
    names = ['api-conformance-runner-projection-contract', 're8ch-release-state-api-conformance-runner-projection']
    checks = [{'attributes': {'verb': verb, 'resource': 'configmaps', 'name': name, 'namespace': 'api-conformance-runners'}, 'allowed': True}
              for name in names for verb in ('get', 'patch', 'update')]
    checks += [{'attributes': {'verb': 'get', 'resource': 'secrets', 'name': 'release-projection-negative-probe',
                               'namespace': 'api-conformance-runners'}, 'allowed': False},
               {'attributes': {'verb': 'patch', 'resource': 'configmaps', 'name': 'not-authorized',
                               'namespace': 'api-conformance-runners'}, 'allowed': False}]
    permission = {'user': 'github-actions:release-executor-api-conformance:transaction-preflight',
                  'groups': ['re8ch:release-executor:api-conformance'], 'checks': checks}
    contract_digest = digest(canonical(contract))
    migration = {'applicable': False, 'kind': 'migration-schema', 'contractDigest': contract_digest,
                 'reason': 'selected signed inventory contains only the projection ConfigMap; no executable or migration objects'}
    probe_digest = digest((root / PROBE).read_bytes())
    expectation = {'kind': 'release-projection', 'schemaHash': probe_digest[7:]}
    values = {'authority': digest(canonical(authority_projection)), 'root-seed': digest(canonical(root_projection)),
              'renderer': digest((root / 'operations/releases/unified_bundle.py').read_bytes()),
              # The bounded real consumer has this actual immutable runtime dependency.
              'runtime-image': 'sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d',
              'permission-schema': digest(canonical(permission)), 'migration-schema': digest(canonical(migration)),
              'consumer-schema': probe_digest}
    nodes = {}
    for kind, value in sorted(values.items()):
        node = {'id': kind, 'kind': kind, 'repository': 're8ch/service-backend', 'workflow': WORKFLOW,
                'revision': revision, 'valueDigest': value, 'dependencies': []}
        nodes[digest(canonical(node))] = node
    node = {'id': 'contract', 'kind': 'contract', 'repository': 're8ch/service-backend', 'workflow': WORKFLOW,
            'revision': revision, 'valueDigest': contract_digest, 'dependencies': sorted(nodes)}
    selected = digest(canonical(node)); nodes[selected] = node
    graph = {'selectedContract': selected, 'nodes': nodes, 'scope': {'organization': 'admin', 'cluster': 're8ch',
             'namespace': 'api-conformance-runners', 'clusterBindingDigest': binding}, 'consumerExpectation': expectation}
    # Resolve with a structural placeholder only; publication binds the final OCI digest.
    Resolver(lambda key: canonical(nodes[key])).resolve(selected, 'sha256:' + '0' * 64, graph['scope'])
    def obj_profile(resource, value):
        return {'source': 'live-object', 'resource': resource, 'namespace': value['metadata']['namespace'],
                'name': value['metadata']['name'], 'projection': value, 'revision': revision}
    profiles = {'authority': obj_profile('rolebindings.rbac.authorization.k8s.io', authority_projection),
                'root-seed': obj_profile('roles.rbac.authorization.k8s.io', root_projection),
                'permission-schema': {'source': 'live-permissions', 'schema': permission, 'revision': revision},
                'migration-schema': {'source': 'not-applicable', 'predicate': migration, 'revision': revision},
                'consumer-schema': {'source': 'consumer-schema', 'schemaHash': probe_digest[7:], 'revision': revision}}
    return graph, profiles


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--revision', required=True)
    parser.add_argument('--binding-digest', required=True)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    for path in SOURCES:
        previous = subprocess.run(['git', 'show', args.revision + ':' + path], cwd=ROOT, capture_output=True, check=False)
        if previous.returncode or previous.stdout != (ROOT / path).read_bytes():
            raise ValueError('reviewed source revision is missing or differs: ' + path)
    graph, profiles = compile_profiles(ROOT, args.revision, args.binding_digest)
    for directory, value in [('transaction-closures', graph), ('transaction-observations', profiles)]:
        path = ROOT / 'operations/releases' / directory / (RELEASE + '.json')
        content = json.dumps(value, indent=2) + '\n'
        if args.check:
            if not path.is_file() or path.read_text() != content:
                raise ValueError('selected projection transaction configuration is stale')
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)


if __name__ == '__main__':
    main()
