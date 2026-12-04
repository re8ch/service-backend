"""Exact namespace cohorts for signed first establishment of root trust.

The final cluster cohort is allowed only after every namespaced cohort has a
matching durable acceptance and exact readback. No caller selects manifests.
"""
import contextlib
import contextvars
from pathlib import Path
import json


SNAPSHOT = contextvars.ContextVar('initial_root_trust_generation_snapshot', default=None)

ROOT = Path(__file__).resolve().parents[2]
NAMESPACES = ('ai-operations', 'api-conformance-runners', 'auth', 're8ch-default',
              'supabase-identity', 'supabase-pg-re8ch', 'tenant-infrastructure', 'toolhive-system')
PREFIX = 'initial-root-trust-'
CLUSTER = PREFIX + 'cluster'
PROFILES = {PREFIX + namespace: ('platform-root-trust.yaml', namespace) for namespace in NAMESPACES}
PROFILES[CLUSTER] = ('platform-root-trust.yaml', 'tenant-infrastructure')


def declarations():
    if SNAPSHOT.get() is not None:
        return SNAPSHOT.get()
    from unified_bundle import object_identity
    from platform_root_bootstrap import trust_seed
    from writer_fence_seed import declarations as writer_declarations
    result = {}
    for item in trust_seed() + writer_declarations():
        identity = object_identity(item)
        if identity in result and result[identity] != item:
            raise ValueError('conflicting fixed root trust declarations: ' + identity)
        result[identity] = item
    if {item['metadata']['namespace'] for item in result.values() if item['metadata'].get('namespace')} != set(NAMESPACES):
        raise ValueError('root trust namespace inventory changed; review the fixed cohort list')
    return sorted(result.values(), key=object_identity)


@contextlib.contextmanager
def generation_snapshot():
    token = SNAPSHOT.set(declarations())
    try:
        yield
    finally:
        SNAPSHOT.reset(token)


def objects(profile):
    if profile not in PROFILES:
        raise ValueError('unknown initial root trust cohort')
    namespace = PROFILES[profile][1]
    selected = [item for item in declarations() if
                (not item['metadata'].get('namespace') if profile == CLUSTER else item['metadata'].get('namespace') == namespace)]
    if not selected:
        raise ValueError('empty initial root trust cohort')
    return selected


def verify_prerequisites(executor):
    """Bind final guard activation to accepted exact namespaced source cohorts."""
    import yaml
    from unified_bundle import canonical, digest, compile_bundle
    from operation_materialize import state_configmap_name, replay_state, replay_decision
    from platform_root_initial import contract, readback
    import tempfile
    evidence = []
    for namespace in NAMESPACES:
        profile = PREFIX + namespace
        value = contract(profile)
        release = value['metadata']['name']
        state_name = state_configmap_name(release)
        cm = json.loads(executor.command(['kubectl', 'get', 'configmap', state_name, '-n', namespace, '-o', 'json']).stdout)
        with tempfile.TemporaryDirectory(prefix='re8ch-trust-prerequisite-') as directory:
            path = Path(directory) / 'accepted.json'
            path.write_bytes(canonical(cm))
            contract_path = ROOT / 'contracts/releases/platform-root' / (profile + '.yaml')
            _, state, _ = replay_state(path, contract_path)
            if replay_decision(path, contract_path) != 'eligible' or state.get('clusterRef') != 're8ch':
                raise ValueError('root trust prerequisite is not durably accepted: ' + profile)
            from platform_root_initial import objects as full_objects
            archive, _ = compile_bundle(value, yaml.safe_dump_all(full_objects(profile), sort_keys=False).encode())
            if state['payloadDigest'] != digest(archive):
                raise ValueError('root trust prerequisite uses another reviewed source: ' + profile)
        readback(executor, profile)
        evidence.append({'profile': profile, 'acceptedDigest': state['appliedDigest'],
                         'payloadDigest': state['payloadDigest'], 'lastOperationId': state['lastOperationId']})
    return evidence
