#!/usr/bin/env python3
"""Execute one verified fixed root profile with shared primitives and durable state."""
from __future__ import annotations

import argparse
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from operation_materialize import hydrate, request, state_configmap_name, state_patch, replay_decision
from platform_root_bootstrap import (PROFILES, checked_contract, source, validate_bundle, exact_readback)
from ssa_executor import Executor, Store
from unified_bundle import canonical, digest, object_identity
from writer_fence import hold


def resource(item):
    return item['kind'] + ('.' + item['apiVersion'].split('/')[0] if '/' in item['apiVersion'] else '')


def read_objects(executor, objects):
    def read(item):
        argv = ['kubectl', 'get', resource(item), item['metadata']['name'], '-o', 'json']
        if item['metadata'].get('namespace'):
            argv += ['-n', item['metadata']['namespace']]
        return json.loads(executor.command(argv).stdout)
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(read, objects))


def preflight(executor, objects, namespace, state_name):
    checks = []
    for item in objects:
        ns = item['metadata'].get('namespace')
        for verb in ['get', 'patch', 'update'] + (['bind', 'escalate'] if item['kind'] in {'Role', 'ClusterRole'} else []):
            checks.append(([verb, resource(item) + '/' + item['metadata']['name']] + (['-n', ns] if ns else []), 'yes'))
    checks += [([verb, 'configmap/' + state_name, '-n', namespace], 'yes') for verb in ['get', 'patch', 'update']]
    checks += [(['get', 'secrets', '-n', namespace], 'no'), (['list', 'secrets', '-A'], 'no'),
               (['create', 'serviceaccounts/token', '-n', namespace], 'no'),
               (['impersonate', 'users'], 'no'), (['get', 'pods/log', '-n', namespace], 'no'),
               (['patch', 'deployments', '-n', namespace], 'no'), (['create', 'roles', '-n', namespace], 'no'),
               (['create', 'clusterroles'], 'no'), (['delete', 'roles', '-n', namespace], 'no'),
               (['patch', 'role/unrelated-root-profile', '-n', namespace], 'no')]
    def check(pair):
        args, expected = pair
        verb, target, *scope = args
        kind, _, name = target.partition('/')
        kinds = {'Role': ('rbac.authorization.k8s.io', 'roles'), 'RoleBinding': ('rbac.authorization.k8s.io', 'rolebindings'),
                 'ClusterRole': ('rbac.authorization.k8s.io', 'clusterroles'), 'ClusterRoleBinding': ('rbac.authorization.k8s.io', 'clusterrolebindings'),
                 'ConfigMap': ('', 'configmaps'), 'role': ('rbac.authorization.k8s.io', 'roles'),
                 'roles': ('rbac.authorization.k8s.io', 'roles'), 'clusterroles': ('rbac.authorization.k8s.io', 'clusterroles'),
                 'configmap': ('', 'configmaps'), 'secrets': ('', 'secrets'), 'serviceaccounts': ('', 'serviceaccounts'),
                 'pods': ('', 'pods'), 'users': ('', 'users'), 'deployments': ('apps', 'deployments')}
        # resource(item) includes the API group; the exact kind mapping fixes it.
        group, plural = kinds[kind.split('.')[0]]
        attributes = {'verb': verb, 'group': group, 'resource': plural}
        if kind in {'serviceaccounts', 'pods'} and name:
            attributes['subresource'] = name
        elif name:
            attributes['name'] = name
        if scope and scope[0] == '-n':
            attributes['namespace'] = scope[1]
        review = {'apiVersion': 'authorization.k8s.io/v1', 'kind': 'SelfSubjectAccessReview',
                  'spec': {'resourceAttributes': attributes}}
        response = json.loads(executor.command(['kubectl', 'create', '--raw',
            '/apis/authorization.k8s.io/v1/selfsubjectaccessreviews', '-f', '-'], json.dumps(review)).stdout)
        status = response.get('status', {})
        if status.get('evaluationError') or not isinstance(status.get('allowed'), bool):
            raise ValueError('root authorization evaluation failed')
        observed = 'yes' if status['allowed'] else 'no'
        if observed != expected:
            raise ValueError('root authority preflight mismatch: ' + ' '.join(args))
        return {'request': args, 'expected': expected, 'observed': observed}
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(check, checks))


def accepted_replay(executor, contract, operation, bundle, state_dir, accepted, objects):
    if not (accepted.get('acceptedDigest') == accepted.get('appliedDigest') == operation['bundle']['digest']
            and accepted.get('payloadDigest') == digest(bundle.read_bytes())
            and accepted.get('inventoryDigest') == contract['spec']['inventory']['digest']
            and accepted.get('bundleReference') == operation['bundle']['reference']):
        return False
    executor.validate(contract, operation, bundle, Store(state_dir, contract['metadata']['name']))
    try:
        exact_readback(objects, read_objects(executor, objects))
    except ValueError:
        return False
    return True


def execute(profile: str, oci_digest: str, artifact: Path, output: Path, apply: bool):
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', oci_digest):
        raise ValueError('immutable OCI digest required')
    contract_path, contract = checked_contract(profile)
    bundle, metadata = artifact / 'release.bundle', artifact / 'bundle-metadata.json'
    validate_bundle(profile, bundle, metadata)
    provenance = contract['spec']['provenance']
    if (os.environ.get('GITHUB_REPOSITORY') != provenance['repository'] or
            os.environ.get('GITHUB_REF') != provenance['ref'] or
            os.environ.get('GITHUB_WORKFLOW_REF') != provenance['repository'] + '/' + provenance['workflow'] + '@' + provenance['ref'] or
            os.environ.get('EXECUTOR_AUDIENCE') != provenance['audience']):
        raise ValueError('root execution workflow context mismatch')
    output.mkdir(parents=True, exist_ok=True)
    executor = Executor()
    executor.bind_cluster_target(contract)
    objects = source(profile)
    namespace = contract['spec']['target']['namespace']
    release_id = contract['metadata']['name']
    state_name = state_configmap_name(release_id)
    reference = 'oci://ghcr.io/re8ch/service-backend-release/' + release_id
    proofs = preflight(executor, objects, namespace, state_name)
    (output / 'preflight.json').write_bytes(canonical(proofs))
    # The fence includes hydration, preview, apply, readback and durable persistence.
    with hold(executor.command):
        cm = json.loads(executor.command(['kubectl', 'get', 'configmap/' + state_name, '-n', namespace, '-o', 'json']).stdout)
        cm_path = output / 'original-state.json'
        cm_path.write_bytes(canonical(cm))
        hydrate(cm_path, output / 'apply', release_id)
        hydrate(cm_path, output / 'preview', release_id)
        force = contract['spec']['authorization']['forceConflictObjects']
        action = 'force-reconcile' if force else 'reconcile'
        if cm.get('data', {}).get('accepted-state.json'):
            if replay_decision(cm_path, contract_path) != 'eligible':
                raise ValueError('root release is blocked or suspended')
        for phase in ['preview'] + (['apply'] if apply else []):
            state_dir = output / phase
            operation_path = output / (phase + '-operation.json')
            request(contract_path, metadata, state_dir, reference, oci_digest, operation_path,
                    action=action, force_objects=force)
            operation = json.loads(operation_path.read_text())
            # Validate signatures even on same-digest fast paths.
            if phase == 'preview':
                executor.verify_signature(operation)
            if phase == 'apply' and cm.get('data', {}).get('accepted-state.json'):
                accepted = json.loads(cm['data']['accepted-state.json'])
                if accepted_replay(executor, contract, operation, bundle, state_dir, accepted, objects):
                    (output / 'result.json').write_bytes(canonical({'outcome': 'unchanged', 'acceptedDigest': oci_digest,
                        'operationId': operation['operationId'], 'acceptedOperationId': accepted['lastOperationId'],
                        'readbackVerified': True}))
                    return
            executor.apply_only = phase == 'apply'
            result = executor.reconcile(contract, operation, bundle, state_dir, verify_signature=False, observe_only=phase == 'preview')
            result_path = output / (phase + '-result.json')
            result_path.write_bytes(canonical(result))
            expected_outcome = 'applied' if phase == 'apply' else 'healthy'
            if result['outcome'] != expected_outcome:
                raise ValueError('root ' + phase + ' did not pass')
            if phase == 'apply':
                exact_readback(objects, read_objects(executor, objects))
                patch = output / 'state-patch.json'
                state_patch(cm_path, state_dir, release_id, result_path, patch)
                if patch.exists():
                    executor.command(['kubectl', 'patch', 'configmap/' + state_name, '-n', namespace,
                        '--type=merge', '-p', patch.read_text()])
                live_state = json.loads(executor.command(['kubectl', 'get', 'configmap/' + state_name, '-n', namespace, '-o', 'json']).stdout)
                if json.loads(live_state['data']['accepted-state.json'])['acceptedDigest'] != oci_digest:
                    raise ValueError('durable accepted digest readback mismatch')
                (output / 'result.json').write_bytes(canonical(result))
        (output / 'readback.json').write_bytes(canonical({'inventory': [object_identity(item) for item in objects],
            'verified': apply, 'acceptedDigest': oci_digest, 'consumerVerified': False}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--profile', required=True, choices=PROFILES)
    parser.add_argument('--digest', required=True)
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    execute(args.profile, args.digest, args.artifact, args.output, args.execute)
