"""Exact first establishment of the two independent runtime DB consumers.

Access is additive. No existing Role is rewritten, no credential custody is
precreated, and the recurring Agent writer receives no Secret permissions.
"""
from __future__ import annotations

import copy
import json
import re

from unified_bundle import canonical, digest, object_identity, validate_schema
from operation_materialize import state_configmap_name
import runtime_projection_metadata as metadata

PROJECTION = 'initial-independent-runtime-projection-access'
CUSTODY = 'initial-independent-runtime-custody-access'
INVENTORY = 'initial-independent-runtime-inventory'
PROFILES = {PROJECTION: 'tenant-infrastructure', CUSTODY: 'credential-broker',
            INVENTORY: 'tenant-infrastructure'}
INSTANCES = {'catalog-read-adapter': 'catalog-read-adapter-v1',
             'runtime-source-broker': 'runtime-source-broker-v1'}
GROUP = 're8ch:release-executor:agent-runtime'
OWNER_LABEL = 'delivery.re8ch.com/initial-profile'
APPROVAL = 'issue://re8ch/service-backend/4665'


def desired_objects(profile):
    namespace = PROFILES[profile]
    labels = {OWNER_LABEL: profile}
    def obj(api, kind, name, **fields):
        return {'apiVersion': api, 'kind': kind,
                'metadata': {'namespace': namespace, 'name': name, 'labels': dict(labels)}, **fields}
    def grant(name, resources, names, subject):
        group = 'tenancy.re8ch.com' if resources == 'tenantserviceinstances' else ''
        role = obj('rbac.authorization.k8s.io/v1', 'Role', name,
                   rules=[{'apiGroups': [group], 'resources': [resources],
                           'resourceNames': sorted(names), 'verbs': ['get', 'patch']}])
        binding = obj('rbac.authorization.k8s.io/v1', 'RoleBinding', name,
                      roleRef={'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': name},
                      subjects=[subject])
        return [role, binding]
    provider = {'kind': 'ServiceAccount', 'name': 'postgresql-provider', 'namespace': 'tenant-infrastructure'}
    if profile == PROJECTION:
        return grant('postgresql-independent-runtime-projections', 'secrets', metadata.NAMES, provider) + grant(
            'agent-runtime-independent-database-instances', 'tenantserviceinstances', INSTANCES,
            {'kind': 'Group', 'apiGroup': 'rbac.authorization.k8s.io', 'name': GROUP})
    if profile == CUSTODY:
        return grant('postgresql-independent-runtime-custody', 'secrets',
                     ['postgresql-' + name for name in INSTANCES], provider)
    result = []
    for name, privilege in INSTANCES.items():
        result.append(obj('v1', 'Secret', name + '-database', type='Opaque'))
        instance = obj('tenancy.re8ch.com/v1alpha1', 'TenantServiceInstance', name,
                       spec={'tenantRef': 'platform', 'serviceClass': 'database.postgresql.shared.v1',
                             'plan': 'standard', 'lifecycle': 'Requested', 'parameters': {'profile': privilege}})
        instance['metadata']['labels']['tenancy.re8ch.com/tenant'] = 'platform'
        instance['metadata']['annotations'] = {'credentials.re8ch.com/rotation': '1',
            'tenancy.re8ch.com/idempotency-key': 'platform-' + privilege}
        result.append(instance)
    return result


def contains(actual, desired):
    if isinstance(desired, dict):
        return isinstance(actual, dict) and all(k in actual and contains(actual[k], v) for k, v in desired.items())
    if isinstance(desired, list):
        return isinstance(actual, list) and len(actual) == len(desired) and all(contains(a, b) for a, b in zip(actual, desired))
    return actual == desired


def get(executor, desired):
    meta = desired['metadata']
    if desired['kind'] == 'Secret':
        observed = metadata.request(meta['name'])
        return None if observed is None else {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': observed}
    result = executor.command(['kubectl', 'get', desired['kind'], meta['name'], '-n', meta['namespace'],
                               '--ignore-not-found', '-o', 'json'])
    return json.loads(result.stdout) if result.stdout.strip() else None


def check_live(desired, live, *, uid=None, metadata_only=False):
    meta = live.get('metadata', {})
    if (not meta.get('uid') or meta.get('deletionTimestamp')
            or (uid is not None and meta['uid'] != uid)
            or meta.get('labels', {}).get(OWNER_LABEL) != desired['metadata']['labels'][OWNER_LABEL]):
        raise ValueError('fixed runtime object ownership or UID differs: ' + object_identity(desired))
    expected = copy.deepcopy(desired)
    if metadata_only:
        expected.pop('type', None)
    if not contains(live, expected):
        raise ValueError('fixed runtime object fields differ: ' + object_identity(desired))
    if desired['kind'] in {'Role', 'RoleBinding'}:
        fields = ['rules'] if desired['kind'] == 'Role' else ['subjects', 'roleRef']
        if any(live.get(field) != desired[field] for field in fields):
            raise ValueError('fixed runtime authority is wider than reviewed')


def binding(executor, profile):
    """No writes; pin the existing provider identity and exact access receipts."""
    dependencies = {}
    for kind, namespace, name in [('ServiceAccount', 'tenant-infrastructure', 'postgresql-provider'),
                                   ('Namespace', None, PROFILES[profile])]:
        argv = ['kubectl', 'get', kind, name, *(['-n', namespace] if namespace else []), '-o', 'json']
        value = json.loads(executor.command(argv).stdout)
        meta = value.get('metadata', {})
        if value.get('kind') != kind or meta.get('name') != name or not meta.get('uid') or meta.get('deletionTimestamp'):
            raise ValueError('fixed runtime dependency is missing')
        dependencies[kind + '/' + (namespace or '_') + '/' + name] = meta['uid']
    if profile == INVENTORY:
        import platform_root_initial as initial
        for access in (PROJECTION, CUSTODY):
            name = state_configmap_name('platform-root-' + access)
            value = json.loads(executor.command(['kubectl', 'get', 'ConfigMap', name, '-n', PROFILES[access], '-o', 'json']).stdout)
            try:
                accepted = json.loads(value['data']['accepted-state.json'])
                identities = json.loads(value['data']['initial-runtime-identities.json'])
            except (ValueError, KeyError, TypeError):
                raise ValueError('fixed runtime access has no accepted receipt') from None
            approved = accepted.get('acceptedDigest')
            if (not isinstance(approved, str) or not re.fullmatch('sha256:[a-f0-9]{64}', approved)
                    or accepted.get('appliedDigest') != approved or accepted.get('blocked') or accepted.get('suspended')
                    or accepted.get('releaseId') != 'platform-root-' + access
                    or accepted.get('clusterRef') != 're8ch'
                    or accepted.get('inventoryDigest') != initial.contract(access)['spec']['inventory']['digest']):
                raise ValueError('fixed runtime access receipt does not bind the current contract')
            for desired in desired_objects(access):
                live = get(executor, desired)
                if live is None or not identities.get(object_identity(desired)):
                    raise ValueError('fixed runtime access identity is missing')
                check_live(desired, live, uid=identities[object_identity(desired)])
            dependencies[access] = approved
    journal_name = state_configmap_name('platform-root-' + profile)
    journal_result = executor.command(['kubectl', 'get', 'ConfigMap', journal_name,
                                      '-n', PROFILES[profile], '--ignore-not-found', '-o', 'json'])
    journal = json.loads(journal_result.stdout) if journal_result.stdout.strip() else {}
    try:
        accepted = json.loads(journal.get('data', {}).get('accepted-state.json', 'null'))
        accepted_uids = json.loads(journal.get('data', {}).get('initial-runtime-identities.json', 'null'))
    except (ValueError, TypeError):
        raise ValueError('fixed runtime accepted identity receipt is malformed') from None
    if accepted is not None and (not isinstance(accepted, dict) or not isinstance(accepted_uids, dict)):
        raise ValueError('fixed runtime accepted identity receipt is incomplete')
    if accepted:
        import platform_root_initial as initial
        validate_schema(accepted, 'release-accepted-state.schema.json')
        if (accepted.get('releaseId') != 'platform-root-' + profile or accepted.get('clusterRef') != 're8ch'
                or accepted.get('inventoryDigest') != initial.contract(profile)['spec']['inventory']['digest']
                or accepted.get('acceptedDigest') != accepted.get('appliedDigest')
                or not accepted.get('acceptedDigest') or accepted.get('blocked') or accepted.get('suspended')
                or set(accepted_uids) != {object_identity(d) for d in desired_objects(profile)}
                or any(not isinstance(v, str) or not v for v in accepted_uids.values())):
            raise ValueError('fixed runtime accepted identity receipt does not bind this profile')
    existing = {}
    for desired in desired_objects(profile):
        live = get(executor, desired)
        if live is not None:
            if not accepted or not accepted_uids.get(object_identity(desired)):
                raise ValueError('first runtime establishment cannot adopt an existing object')
            check_live(desired, live, uid=accepted_uids[object_identity(desired)],
                       metadata_only=desired['kind'] == 'Secret')
            existing[object_identity(desired)] = live['metadata']['uid']
    return {'dependencies': dependencies, 'existing': existing}


def readback(executor, profile, expected_uids=None):
    result = []
    for desired in desired_objects(profile):
        identity = object_identity(desired)
        live = get(executor, desired)
        if live is None or (expected_uids is not None and identity not in expected_uids):
            raise ValueError('fixed runtime object is missing from the accepted inventory')
        check_live(desired, live, uid=expected_uids.get(identity) if expected_uids is not None else None,
                   metadata_only=desired['kind'] == 'Secret')
        result.append({'object': identity, 'uid': live['metadata']['uid'],
                       'credentialMaterialReturned': False} if desired['kind'] == 'Secret'
                      else {'object': identity, 'uid': live['metadata']['uid']})
    return result
