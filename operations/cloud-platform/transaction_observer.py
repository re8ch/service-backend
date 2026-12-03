"""Read exact reviewed dependency evidence through the existing cluster binding.

Accepted-state alone is not a live permission or drift proof. Each reviewed
projection must carry its own fresh observation and explicit successful proof.
"""
import json
import contextlib
import re
import time
from pathlib import Path

from dependency_closure import preflight


def observe(service, repository_root, inputs, lock, *, now=None):
    clock = time.time if now is None else now if callable(now) else lambda: now
    release = inputs['releaseId']
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', release):
        raise ValueError('invalid release identity')
    scope = lock['scope']
    if (scope['organization'] != 'admin' or scope['cluster'] != inputs['clusterRef']
            or scope['namespace'] != inputs['namespace']
            or scope['clusterBindingDigest'] != inputs['clusterBindingDigest']):
        raise ValueError('observation target mismatch')
    binding = service.cluster_bindings().resolve(scope['cluster'])
    if 'sha256:' + binding['bindingDigest'].removeprefix('sha256:') != scope['clusterBindingDigest']:
        raise ValueError('cluster binding changed')
    source = Path(repository_root) / 'operations/releases/transaction-observations' / (release + '.json')
    projections = json.loads(source.read_text()) if source.is_file() else {}
    if not isinstance(projections, dict):
        raise ValueError('invalid reviewed observation projection')
    def read_from(target, node, exact_scope):
        projection = projections.get(node['id'])
        if projection is None:
            return None
        if 'source' in projection:
            from transaction_live_observation import accepted_state, permission_schema, consumer_probe, live_object, not_applicable, consumer_schema
            if projection['source'] == 'live-object':
                return live_object(target, projection, node, exact_scope, now=clock)
            if projection['source'] == 'not-applicable':
                return not_applicable(projection, node, exact_scope, inputs, now=clock)
            if projection['source'] == 'consumer-schema' and node['kind'] == 'consumer-schema':
                return consumer_schema(target, projection, node, exact_scope, inputs, now=clock)
            if projection['source'] == 'accepted-state':
                return accepted_state(target, projection, exact_scope)
            if projection['source'] == 'live-permissions' and node['kind'] == 'permission-schema':
                return permission_schema(target, projection, node, exact_scope, now=clock)
            if projection['source'] == 'consumer-probe' and node['kind'] == 'consumer-schema':
                return consumer_probe(target, projection, node, exact_scope, inputs)
            raise ValueError('unsupported live observation source')
        if set(projection) != {'namespace', 'name', 'key'}:
            raise ValueError('invalid reviewed evidence selector')
        if any(not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,253}', v) for v in projection.values()):
            raise ValueError('invalid reviewed evidence identity')
        result = target.kubectl_exec(['get', 'configmap', projection['name'], '-n', projection['namespace'], '-o', 'json'], timeout=10)
        if result.get('exitCode') or result.get('truncated'):
            return None
        cm = json.loads(result['stdout'])
        if cm['metadata']['name'] != projection['name'] or cm['metadata']['namespace'] != projection['namespace']:
            raise ValueError('observation identity mismatch')
        raw = cm.get('data', {}).get(projection['key'])
        if raw is None:
            return None
        evidence = json.loads(raw)
        # Preserve the observer's original timestamp and booleans. Reading old
        # accepted-state now must never make old runtime evidence fresh.
        return {k: evidence.get(k) for k in ('scope', 'observedAt', 'valueDigest', 'revision', 'permitted', 'driftFree')}
    if hasattr(service, 'for_cluster'):
        selected = service.for_cluster(scope['cluster'], expected_digest=binding['bindingDigest'])
    else:
        selected = contextlib.nullcontext((service, binding))
    with selected as (target, _):
        if scope['cluster'] != getattr(target, 'cluster_ref', 're8ch'):
            raise ValueError('explicit target observation adapter unavailable')
        return preflight(lock, lambda node, exact: read_from(target, node, exact),
                         attempt_id='preflight_' + release, now=clock)
