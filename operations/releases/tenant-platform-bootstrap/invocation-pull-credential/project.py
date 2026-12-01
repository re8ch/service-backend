"""One bounded native Harbor projection; credential bytes stay in the owner."""
import argparse
import base64
import hashlib
import hmac
import json
import re
import sys
import time
import uuid

CONTRACT = 'invocation-platform-image-pull-v1'
BROKER_NAMESPACE = 'credential-broker'
TARGET_NAMESPACE = 'supabase-billing'
TARGET_NAME = 'tenant-invocation-harbor-pull'
CREDENTIAL_ID = uuid.uuid5(uuid.NAMESPACE_URL, 're8ch:' + CONTRACT).hex
BROKER_NAME = 'harbor-' + CREDENTIAL_ID
REFERENCE = 'credential://harbor/admin/' + CREDENTIAL_ID
REGISTRY = 'registry.re8ch.com'
PROJECT = 'image'
IMAGE = REGISTRY + '/image/re8ch-ai-operations@sha256:c405d550bbb548e8e4e6985ec6089686e46c14fe41f54eb95d06ca226dae0399'
LABELS = {'app.kubernetes.io/managed-by': 'invocation-pull-projection',
          'credentials.re8ch.com/provider': 'harbor',
          'credentials.re8ch.com/contract': CONTRACT}
PREFIX = 'credentials.re8ch.com/'


def broker_seed():
    return {'apiVersion': 'v1', 'kind': 'Secret',
            'metadata': {'name': BROKER_NAME, 'namespace': BROKER_NAMESPACE,
                         'labels': {**LABELS, PREFIX + 'tenant': 'admin',
                                    PREFIX + 'project': PROJECT, PREFIX + 'type': 'robot'}},
            'type': 'Opaque'}


def target_seed():
    # Kubernetes validates this typed Secret's key on create. This public empty
    # configuration is rendered only at the bounded executor; it grants no access.
    return {'apiVersion': 'v1', 'kind': 'Secret',
            'metadata': {'name': TARGET_NAME, 'namespace': TARGET_NAMESPACE, 'labels': LABELS},
            'type': 'kubernetes.io/dockerconfigjson',
            'stringData': {'.dockerconfigjson': json.dumps({'auths': {}}, separators=(',', ':'))}}


def owned(value):
    if any(value.get('metadata', {}).get('labels', {}).get(key) != expected for key, expected in LABELS.items()):
        raise PermissionError('exact managed projection object required')


def metadata(value):
    m = value['metadata']
    return {key: m[key] for key in ('name', 'namespace', 'uid', 'resourceVersion')}


def objects(kube):
    source = kube.get('secrets', BROKER_NAME, BROKER_NAMESPACE, 'api/v1')
    target = kube.get('secrets', TARGET_NAME, TARGET_NAMESPACE, 'api/v1')
    for value in (source, target): owned(value)
    labels = source['metadata']['labels']
    if any(labels.get(PREFIX + field) != expected for field, expected in
           {'tenant': 'admin', 'project': PROJECT, 'type': 'robot'}.items()):
        raise PermissionError('canonical broker ownership mismatch')
    if source.get('type') != 'Opaque' or target.get('type') != 'kubernetes.io/dockerconfigjson':
        raise PermissionError('projection Secret type mismatch')
    return source, target


def plan(source, target, key):
    if not re.fullmatch(r'[a-zA-Z0-9_.:-]{8,128}', key):
        raise ValueError('bounded idempotency key required')
    intent = {'contract': CONTRACT, 'source': metadata(source), 'target': metadata(target),
              'project': PROJECT, 'permission': 'pull', 'durationDays': 30,
              'image': IMAGE, 'idempotencyKey': key}
    return hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def patch(kube, value, body):
    m = value['metadata']
    update = {'metadata': {'resourceVersion': m['resourceVersion'], **body.pop('metadata', {})}, **body}
    return kube.patch('secrets', m['name'], update, m['namespace'], 'api/v1')


def material_from(source):
    data = source.get('data') or {}
    return {key: base64.b64decode(data[key], validate=True).decode() for key in ('username', 'password', 'project', 'robot_id')}


def verify(client, material, source_uid):
    if material.get('project') != PROJECT:
        raise PermissionError('canonical robot project mismatch')
    robot = client.robot(int(material['robot_id']))
    permissions = robot.get('permissions') or []
    access = {(a.get('resource'), a.get('action')) for p in permissions for a in p.get('access', [])}
    if (robot.get('disable') or robot.get('level') != 'project'
            or robot.get('description') != CONTRACT + ':' + source_uid
            or not permissions or any(p.get('namespace') != PROJECT for p in permissions)
            or access != {('repository', 'list'), ('repository', 'pull')}
            or not int(time.time()) < int(robot.get('expires_at') or 0) <= int(time.time()) + 31 * 86400):
        raise PermissionError('native robot ownership, scope or finite lifetime mismatch')
    client.probe_robot_credential(material['username'], material['password'], PROJECT)
    return robot


def execute(kube, client, key, apply=False, plan_hash=None):
    source, target = objects(kube)
    annotations = source['metadata'].get('annotations') or {}
    digest = plan(source, target, key)
    if not apply:
        return {'state': 'planned', 'planHash': digest, 'credentialRef': REFERENCE,
                'target': metadata(target), 'project': PROJECT, 'permission': 'pull',
                'durationDays': 30, 'credentialMaterialReturned': False}
    if getattr(client, 'base_url', '') != 'https://' + REGISTRY + '/api/v2.0':
        raise PermissionError('canonical registry authority required')
    replay = (annotations.get(PREFIX + 'idempotency-key') == key
              and annotations.get(PREFIX + 'plan-hash') == plan_hash
              and annotations.get(PREFIX + 'target-uid') == target['metadata']['uid'])
    if not plan_hash or not (hmac.compare_digest(digest, plan_hash) or replay):
        raise PermissionError('projection changed; preview again')
    phase = annotations.get(PREFIX + 'state')
    if phase == 'reserved':
        raise RuntimeError('uncertain native creation requires owner recovery')
    material = None
    if source.get('data'):
        material = material_from(source)
        verify(client, material, source['metadata']['uid'])
    else:
        source = patch(kube, source, {'metadata': {'annotations': {
            PREFIX + 'idempotency-key': key, PREFIX + 'plan-hash': plan_hash,
            PREFIX + 'state': 'reserved', PREFIX + 'target-uid': target['metadata']['uid']}}})
        robot_id = None
        try:
            robot, token = client.create_robot(PROJECT, 'invocation-pull-' + CREDENTIAL_ID[:12],
                                              'pull', 30, description=CONTRACT + ':' + source['metadata']['uid'])
            robot_id = int(robot['id'])
            material = {'username': str(robot['name']), 'password': token, 'project': PROJECT, 'robot_id': str(robot_id)}
            verify(client, material, source['metadata']['uid'])
            source = patch(kube, source, {'stringData': material, 'metadata': {'annotations': {PREFIX + 'state': 'projecting'}}})
        except Exception:
            if robot_id is not None:
                client.disable_robot(robot_id, True)
            raise RuntimeError('native credential bootstrap requires owner recovery') from None
    auth = base64.b64encode((material['username'] + ':' + material['password']).encode()).decode()
    config = json.dumps({'auths': {REGISTRY: {'username': material['username'], 'password': material['password'], 'auth': auth}}}, separators=(',', ':'))
    target = patch(kube, target, {'stringData': {'.dockerconfigjson': config},
        'metadata': {'annotations': {PREFIX + 'source-ref': REFERENCE}}})
    source, target = objects(kube)
    projected = base64.b64decode(target['data']['.dockerconfigjson'], validate=True).decode()
    if not hmac.compare_digest(projected, config):
        raise RuntimeError('native projection readback mismatch')
    source = patch(kube, source, {'metadata': {'annotations': {
        PREFIX + 'state': 'ready', PREFIX + 'idempotency-key': key,
        PREFIX + 'plan-hash': plan_hash, PREFIX + 'target-uid': target['metadata']['uid']}}})
    return {'state': 'ready', 'planHash': plan_hash, 'credentialRef': REFERENCE,
            'source': metadata(source), 'target': {**metadata(target), 'type': target['type']},
            'project': PROJECT, 'permission': 'pull', 'credentialMaterialReturned': False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--idempotency-key')
    parser.add_argument('--seed-target', action='store_true')
    parser.add_argument('--seed-broker', action='store_true')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--plan-hash')
    args = parser.parse_args()
    if args.seed_target or args.seed_broker:
        if (args.seed_target and args.seed_broker) or args.idempotency_key or args.apply or args.plan_hash:
            parser.error('public target seed accepts no credential operation')
        print(json.dumps(target_seed() if args.seed_target else broker_seed()))
        return 0
    if not args.idempotency_key:
        parser.error('--idempotency-key is required')
    # Execute only in the existing credential-owner runtime, never in the agent shell.
    sys.path.insert(0, '/app')
    import tenant_control_controller as control
    import tenant_provider_reconciler as provider
    kube = control.Kubernetes()
    control.KUBE = kube
    try:
        client = provider.harbor_client(kube) if args.apply else None
        result = execute(kube, client, args.idempotency_key, args.apply, args.plan_hash)
    except Exception as error:
        print(json.dumps({'state': 'recovery_required', 'errorType': type(error).__name__,
                          'credentialMaterialReturned': False}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
