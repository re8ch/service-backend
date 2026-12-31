#!/usr/bin/env python3
"""Fixed access profiles for the existing signed bundle/executor boundary.

The root channel never takes a source path or a Kubernetes document from callers.
Initial object creation and trust installation remain an owner-reviewed seed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml

from unified_bundle import canonical, compile_bundle, digest, object_identity
from ssa_executor import load_archive
from operation_materialize import state_configmap_name

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = '.github/workflows/platform-root-bootstrap.yml'
ENVIRONMENT = 'release-executor-platform-root'
AUDIENCE = 'https://kube-api.re8ch.com/release-executor-platform-root'
GROUP = 're8ch:release-executor:platform-root'
# Explicit projections keep a multi-namespace seed inside single-namespace contracts.
PROFILES = {
    'auth-gateway-runtime-access': ('auth-gateway-runtime-access.yaml', 'auth'),
    'identity-supabase-access': ('identity-access-supabase-identity-executor-access.yaml', 'supabase-identity'),
    'identity-pg-re8ch-access': ('identity-access-pg-re8ch-executor-access.yaml', 'supabase-pg-re8ch'),
    'tenant-platform-access': ('tenant-platform-bootstrap-access.yaml', 'tenant-infrastructure'),
    'tenant-mailbox-access': ('tenant-platform-bootstrap-access.yaml', 're8ch-default'),
    'tenant-toolhive-access': ('tenant-platform-bootstrap-access.yaml', 'toolhive-system'),
    'release-transaction-journal-access': ('release-transaction-journal-bootstrap.yaml', 'ai-operations'),
}

PUBLICATION_PROFILES = tuple(PROFILES) + ('initial-identity-supplier-transfer', 'initial-penrose-authentication','initial-journal-install', 'initial-projection-consumer','initial-projection-controller','initial-broker-network','initial-conformance-crd-handoff','initial-identity-cli-access','initial-user-hub-access','initial-agent-town-codex-access','initial-cube-egress-maintenance-access','initial-authentication-config-handoff','initial-agent-town-immutable-oidc-subject','initial-agent-custody-route-access','initial-tenant-api-cube-access','initial-cube-network-activation-access','initial-network-customer-artifact','initial-tenant-api-aurora-key-read','initial-agent-runtime-metadata-read','initial-agent-town-egress-access','initial-cube-network-activation-r2-access','initial-cube-network-activation-r3-access','initial-agent-town-pump-custody-access','initial-agent-town-pump-api-egress','initial-agent-event-route-state','initial-pillars-identity','initial-receipt-namespace','initial-receipt-writer','initial-invocation-rest-access','initial-catalog-approval-access','initial-catalog-invocation-access','initial-customer-catalog-access','initial-catalog-image-guard','initial-catalog-image-guard-r5','initial-catalog-group-retire-r2','initial-catalog-group-restore','initial-catalog-native-mcp-access','initial-eighti-catalog-supplier-access','initial-certificate-placement','initial-invocation-certificate','initial-eighti-plugin-route','initial-eighti-receipts','initial-eighti-invocation-tls','initial-eighti-openapi-access','initial-eighti-metered-access','initial-eighti-resolver-access','initial-harbor-dispatch-access','initial-harbor-session-access','initial-harbor-review-access','initial-harbor-membership-access','initial-eighti-publish-access', 'initial-eighti-install-input', 'initial-eighti-inbox-v1-access', 'initial-eighti-hive-v1-access', 'initial-eighti-hive-v2-access','initial-eighti-mesh-v1-access','initial-eighti-renew-v1-access','initial-eighti-peer-v1-access','initial-eighti-maildiag-v1-access','initial-eighti-mailcheck-v1-access', 'initial-eighti-install-v2-access', 'initial-eighti-install-access', 'initial-receiver-membership', 'initial-billing-provider-access', 'initial-agent-channel-access', 'initial-oauth-client-repair','initial-workload-executor-access','initial-workload-images-access','initial-personal-network','initial-merchant-origins','initial-merchant-social','initial-merchant-relay','initial-kubevirt-foundation','initial-kubevirt-operator','initial-kubevirt-placement','initial-kubevirt-install','initial-catalog-desktop-access','initial-desktop-bindings','initial-vnc-network','initial-pilot-ingress','initial-tenant-schema','initial-tenant-revert','initial-tenant-cap','initial-tenant-undo','initial-pilot-online','initial-pilot-offline','initial-pilot-retire','initial-vnc-access','initial-direct-relay','initial-meta-wed2c','initial-merchant-web','initial-merchant-metricool','initial-merchant-assets','initial-merchant-signin','initial-merchant-workspaces','initial-merchant-identity-egress','initial-merchant-exposure-limit','initial-personal-database','initial-centurion-owner-access','initial-centurion-retire-access','initial-agent-enrollment-access','initial-node-device-access','initial-sign-in-feedback-access','initial-resource-tree-access','initial-siren-payment-guard', 'initial-siren-payment-targets', 'initial-siren-writer-space', 'initial-siren-writer-account', 'initial-source-custody-space', 'initial-source-custody-access', 'initial-source-broker-access', 'initial-source-entry-access', 'initial-public-exposure-access','initial-steel-trial-access','initial-merchant-runtime-access','initial-merchant-console-v2','initial-merchant-console-v3','initial-merchant-console-v4','initial-merchant-cloud','initial-steel-trial-runtime','initial-merchant-pair', 'initial-input-auth-egress', 'initial-siren-provider', 'initial-nuclio-observer','initial-input-grant-access','initial-siren-preflight-access','initial-agent-key-access','initial-tenant-agent-migrations','initial-centurion-r640','initial-centurion-image','initial-centurion-proxy','initial-centurion-rpc','initial-penrose-source-r2', 'initial-siren-score', 'initial-siren-placement','initial-merchant-quota', 'initial-siren-proof-v2', 'initial-siren-retire-score', 'initial-siren-retire-capacity', 'initial-siren-controller-source', 'initial-siren-proof', 'initial-siren-capacity', 'initial-siren-admit','initial-tenant-workload-account','initial-eclipse-access','initial-reader-certificate','initial-reader-storage','initial-reader-seed','initial-siren-settlement','initial-reader-runtime','initial-eclipse-create','initial-installation-reviewer')

from independent_runtime_bootstrap import PROFILES as INDEPENDENT_RUNTIME_PROFILES
PUBLICATION_PROFILES += tuple(INDEPENDENT_RUNTIME_PROFILES)
from receiver_initial import PROFILES as RECEIVER_PROFILES
PUBLICATION_PROFILES += tuple(RECEIVER_PROFILES)


def source(profile: str) -> list[dict]:
    if profile not in PROFILES:
        raise ValueError('unknown platform-root profile')
    filename, namespace = PROFILES[profile]
    documents = [item for item in yaml.safe_load_all(
        (ROOT / 'operations/releases/platform-root-seed' / filename).read_text()) if item]
    selected = [item for item in documents if item['metadata'].get('namespace', namespace) == namespace]
    if profile == 'release-transaction-journal-access':
        selected = [item for item in selected if item['kind'] == 'Role'
                    and item['metadata']['name'] == 'main-tenant-runtime-ai-operations']
    if profile != 'tenant-platform-access':
        selected = [item for item in selected if item['metadata'].get('namespace') == namespace]
    if not selected or any(item['kind'] not in {'Role', 'RoleBinding', 'ClusterRole', 'ClusterRoleBinding', 'ConfigMap'} for item in selected):
        raise ValueError('root profiles carry access objects only')
    return sorted(selected, key=object_identity)


def contract(profile: str) -> dict:
    objects = source(profile)
    release_id = 'platform-root-' + profile
    inventory = [object_identity(item) for item in objects]
    return {
        'apiVersion': 'delivery.re8ch.com/v1alpha1', 'kind': 'ReleaseContract',
        'metadata': {'name': release_id},
        'spec': {
            'authorityDomain': 'platform-root',
            'target': {'cluster': 're8ch', 'namespace': PROFILES[profile][1]},
            'source': {'renderer': 'kustomize', 'revision': digest(canonical(objects)),
                       'repository': 're8ch/service-backend',
                       'path': 'operations/releases/platform-root-seed/' + PROFILES[profile][0]},
            'provenance': {'repository': 're8ch/service-backend', 'workflow': WORKFLOW,
                'ref': 'refs/heads/main', 'environment': ENVIRONMENT, 'audience': AUDIENCE,
                'signer': 'https://github.com/re8ch/service-backend/' + WORKFLOW + '@refs/heads/main',
                'issuer': 'https://token.actions.githubusercontent.com'},
            'authorization': {'fieldManager': 're8ch-release/' + release_id,
                'resources': sorted({identity.split('/')[0] + '/' + item['kind'] for identity, item in zip(inventory, objects)}),
                'objectNames': sorted({item['metadata']['name'] for item in objects}),
                'requireExisting': True, 'allowClusterScoped': any('namespace' not in item['metadata'] for item in objects),
                # Atomic Role.rules ownership takeover is confined to reviewed Roles.
                'forceConflictObjects': [object_identity(item) for item in objects if item['kind'] in {'Role', 'ClusterRole'}]},
            'inventory': {'digest': digest(canonical(inventory))},
            'lifecycle': {'prune': False, 'healthTimeoutSeconds': 120,
                'protectedKinds': ['Namespace', 'Secret'], 'deletionAllowlist': []},
        },
    }


def checked_contract(profile: str) -> tuple[Path, dict]:
    if profile not in PROFILES:
        from platform_root_initial import PROFILES as initial_profiles, contract as initial_contract, generate as initial_generate
        if profile not in initial_profiles:
            raise ValueError('unknown fixed publication profile')
        initial_generate(check=True)
        return ROOT / 'contracts/releases/platform-root' / (profile + '.yaml'), initial_contract(profile)
    path = ROOT / 'contracts/releases/platform-root' / (profile + '.yaml')
    value = yaml.safe_load(path.read_text())
    if value != contract(profile):
        raise ValueError('profile contract/source drift: regenerate and review before publishing')
    return path, value


def compile_profile(profile: str, output: Path) -> dict:
    if profile not in PROFILES:
        from platform_root_initial import compile_profile as initial_compile
        return initial_compile(profile, output)
    _, value = checked_contract(profile)
    archive, metadata = compile_bundle(value, yaml.safe_dump_all(source(profile), sort_keys=False).encode())
    output.mkdir(parents=True, exist_ok=True)
    (output / 'release.bundle').write_bytes(archive)
    metadata['payloadDigest'] = digest(archive)
    (output / 'bundle-metadata.json').write_bytes(canonical(metadata))
    return metadata


def validate_bundle(profile: str, bundle: Path, metadata_path: Path) -> dict:
    if profile not in PROFILES:
        from platform_root_initial import validate_bundle as initial_validate
        return initial_validate(profile, bundle, metadata_path)
    _, value = checked_contract(profile)
    manifest, objects = load_archive(bundle)
    if objects != source(profile) or manifest['contractDigest'] != digest(canonical(value)):
        raise ValueError('signed artifact differs from the merged fixed profile')
    metadata = json.loads(metadata_path.read_text())
    if metadata != {**manifest, 'payloadDigest': digest(bundle.read_bytes())}:
        raise ValueError('bundle metadata mismatch')
    return value


def exact_readback(expected: list[dict], actual: list[dict]) -> None:
    by_id = {object_identity(item): item for item in actual}
    if len(by_id) != len(actual) or set(by_id) != {object_identity(item) for item in expected}:
        raise ValueError('readback inventory mismatch')
    for desired in expected:
        live = by_id[object_identity(desired)]
        # Compare complete authority-bearing fields, including absence of extras.
        for key in ('annotations', 'labels'):
            for name, value in desired['metadata'].get(key, {}).items():
                if live['metadata'].get(key, {}).get(name) != value:
                    raise ValueError('readback source metadata mismatch: ' + object_identity(desired))
        if live.get('binaryData') and not desired.get('binaryData'):
            raise ValueError('readback has unexpected binaryData')
        if live.get('aggregationRule'):
            raise ValueError('readback has an unexpected aggregationRule')
        if live.get('kind') == 'ClusterRole' and any(key.startswith('rbac.authorization.k8s.io/aggregate-to-') for key in live['metadata'].get('labels', {})):
            raise ValueError('readback has unexpected RBAC aggregation labels')
        for key in {'rules', 'roleRef', 'subjects', 'data', 'binaryData'}:
            if key in {'data', 'binaryData'} and key not in desired:
                continue
            if live.get(key, {} if key in {'data', 'binaryData'} else []) != desired.get(key, {} if key in {'data', 'binaryData'} else []):
                raise ValueError('readback authority mismatch: ' + object_identity(desired))


def admission_term(item: dict) -> str:
    meta = item['metadata']
    terms = [f"object.kind == {json.dumps(item['kind'])}", f"object.metadata.name == {json.dumps(meta['name'])}"]
    if meta.get('namespace'):
        terms.append('object.metadata.namespace == ' + json.dumps(meta['namespace']))
    else:
        terms.append('(!has(object.metadata.namespace) || object.metadata.namespace == "")')
    if item['kind'] == 'ClusterRole':
        terms.append('!has(object.aggregationRule)')
        terms.append('(!has(object.metadata.labels) || !object.metadata.labels.exists(k, k.startsWith("rbac.authorization.k8s.io/aggregate-to-")))')
    for key in ('rules', 'roleRef', 'subjects'):
        if key in item:
            terms.append('object.' + key + ' == ' + json.dumps(item[key], separators=(',', ':')))
    if item['kind'] == 'ConfigMap':
        # Access seed ConfigMaps are empty. Accepted-state ConfigMaps are separate.
        terms += ['((!has(object.data) && !has(oldObject.data)) || (has(object.data) && has(oldObject.data) && object.data == oldObject.data))', '(!has(object.binaryData) || size(object.binaryData) == 0)']
    return '(' + ' && '.join(terms) + ')'


def trust_seed() -> list[dict]:
    objects = {object_identity(item): item for name in PROFILES for item in source(name)}
    policy_name = 'github-platform-root-bootstrap'
    terms = [admission_term(item) for item in objects.values()]
    states = {}
    for name in PROFILES:
        release_id = contract(name)['metadata']['name']
        namespace = PROFILES[name][1]
        state_name = state_configmap_name(release_id)
        state = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': state_name, 'namespace': namespace}}
        states[object_identity(state)] = state
        terms.append(f'(object.kind == "ConfigMap" && object.metadata.namespace == "{namespace}" && object.metadata.name == "{state_name}" && (!has(object.binaryData) || size(object.binaryData) == 0))')
    policy = {'apiVersion': 'admissionregistration.k8s.io/v1', 'kind': 'ValidatingAdmissionPolicy',
        'metadata': {'name': policy_name}, 'spec': {'failurePolicy': 'Fail',
        'matchConstraints': {'resourceRules': [{'apiGroups': ['', 'rbac.authorization.k8s.io'], 'apiVersions': ['v1'],
            'operations': ['CREATE', 'UPDATE', 'DELETE'], 'resources': ['configmaps', 'roles', 'rolebindings', 'clusterroles', 'clusterrolebindings']}]},
        'matchConditions': [{'name': 'root-identity', 'expression': json.dumps(GROUP) + ' in request.userInfo.groups'}],
        'validations': [{'expression': "request.operation == 'UPDATE' && (" + ' || '.join(terms) + ')',
                         'message': 'platform-root may update only the exact reviewed access profiles'}]}}
    binding = {'apiVersion': 'admissionregistration.k8s.io/v1', 'kind': 'ValidatingAdmissionPolicyBinding',
        'metadata': {'name': policy_name}, 'spec': {'policyName': policy_name, 'validationActions': ['Deny']}}
    from writer_fence import NAME, NAMESPACE, PROTOCOL
    fence = {'apiVersion': 'coordination.k8s.io/v1', 'kind': 'Lease',
        'metadata': {'name': NAME, 'namespace': NAMESPACE, 'annotations': {PROTOCOL: 'disabled'}}, 'spec': {}}
    lease_term = f'(object.kind == "Lease" && object.metadata.namespace == "{NAMESPACE}" && object.metadata.name == "{NAME}" && oldObject.metadata.annotations["{PROTOCOL}"] == "shared-v1" && object.metadata.annotations == oldObject.metadata.annotations)'
    policy['spec']['matchConstraints']['resourceRules'].append({'apiGroups': ['coordination.k8s.io'], 'apiVersions': ['v1'], 'operations': ['CREATE', 'UPDATE', 'DELETE'], 'resources': ['leases']})
    policy['spec']['validations'][0]['expression'] = "request.operation == 'UPDATE' && (" + ' || '.join(terms + [lease_term]) + ')'
    # First-install runtime comes from the fixed reviewed seed. It is not a root
    # workflow profile and receives no post-bootstrap root mutation authority.
    journal_seed = [item for item in yaml.safe_load_all((ROOT / 'operations/releases/platform-root-seed/release-transaction-journal-bootstrap.yaml').read_text()) if item]
    runtime = [item for item in journal_seed if item['kind'] != 'Role']
    if (len(runtime) != 5 or {item['kind'] for item in runtime} != {'PersistentVolumeClaim', 'ServiceAccount', 'Deployment', 'Service', 'NetworkPolicy'}
            or any(item['metadata'].get('namespace') != 'ai-operations' or item['metadata']['name'] != 're8ch-release-journal' for item in runtime)):
        raise ValueError('journal initial runtime differs from the fixed first-install inventory')
    consumer = [item for item in yaml.safe_load_all((ROOT / 'operations/releases/platform-root-seed/release-projection-consumer-bootstrap.yaml').read_text()) if item]
    if (len(consumer) != 3 or {item['kind'] for item in consumer} != {'ServiceAccount', 'Role', 'RoleBinding'}
            or any(item['metadata'].get('namespace') != 'api-conformance-runners' or item['metadata']['name'] != 'release-projection-consumer' for item in consumer)):
        raise ValueError('consumer initial identity differs from the fixed sandbox inventory')
    consumer_role = next(item for item in consumer if item['kind'] == 'Role')
    if consumer_role['rules'] != [{'apiGroups': [''], 'resources': ['configmaps'],
            'resourceNames': ['api-conformance-runner-projection-contract', 're8ch-release-state-api-conformance-runner-projection'], 'verbs': ['get']}]:
        raise ValueError('sandbox consumer authority differs from exact read-only proof')
    result = [policy, binding, fence, *objects.values(), *states.values(), *runtime, *consumer]
    # No create permission: initial installation must seed every object first.
    namespaces = sorted({item['metadata'].get('namespace', '') for item in [*objects.values(), *states.values()]})
    for namespace in namespaces:
        selected = [item for item in [*objects.values(), *states.values()] if item['metadata'].get('namespace', '') == namespace]
        rules = []
        for item in selected:
            group = item['apiVersion'].split('/')[0] if '/' in item['apiVersion'] else ''
            resource = {'ConfigMap': 'configmaps', 'Role': 'roles', 'RoleBinding': 'rolebindings',
                        'ClusterRole': 'clusterroles', 'ClusterRoleBinding': 'clusterrolebindings'}[item['kind']]
            verbs = ['get', 'patch', 'update']
            if item['kind'] in {'Role', 'ClusterRole'}:
                verbs += ['bind', 'escalate']
            rules.append({'apiGroups': [group], 'resources': [resource], 'resourceNames': [item['metadata']['name']], 'verbs': verbs})
        if namespace == NAMESPACE:
            rules.append({'apiGroups': ['coordination.k8s.io'], 'resources': ['leases'],
                          'resourceNames': [NAME], 'verbs': ['get', 'patch', 'update']})
        role_kind = 'Role' if namespace else 'ClusterRole'
        metadata = {'name': policy_name, **({'namespace': namespace} if namespace else {})}
        result += [
            {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': role_kind, 'metadata': metadata, 'rules': rules},
            {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': role_kind + 'Binding', 'metadata': metadata,
             'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': role_kind, 'name': policy_name},
             'subjects': [{'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Group', 'name': GROUP}]},
        ]
    return result


def generate(check=False):
    from platform_root_initial import generate as initial_generate
    initial_generate(check)
    outputs = {ROOT / 'contracts/releases/platform-root' / (name + '.yaml'): contract(name) for name in PROFILES}
    outputs[ROOT / 'operations/releases/platform-root-trust.yaml'] = trust_seed()
    for path, value in outputs.items():
        content = yaml.safe_dump_all(value, sort_keys=False) if isinstance(value, list) else yaml.safe_dump(value, sort_keys=False)
        if check:
            if not path.exists() or path.read_text() != content:
                raise ValueError('generated root declaration drift: ' + str(path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['generate', 'check', 'compile', 'validate'])
    parser.add_argument('--profile', choices=PUBLICATION_PROFILES)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--bundle', type=Path)
    parser.add_argument('--metadata', type=Path)
    args = parser.parse_args()
    if args.command in {'generate', 'check'}:
        generate(args.command == 'check')
    elif args.command == 'compile':
        print(json.dumps(compile_profile(args.profile, args.output)))
    else:
        validate_bundle(args.profile, args.bundle, args.metadata)


if __name__ == '__main__':
    main()
