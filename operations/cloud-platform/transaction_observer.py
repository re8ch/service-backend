"""Read exact reviewed dependency evidence through the existing cluster binding.

Accepted-state alone is not a live permission or drift proof. Each reviewed
projection must carry its own fresh observation and explicit successful proof.
"""
import json
import re
import time
from pathlib import Path

from dependency_closure import preflight


def observe(service, repository_root, inputs, lock, *, now=None):
    now = time.time() if now is None else now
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
    target = service.for_cluster(scope['cluster']) if hasattr(service, 'for_cluster') else service
    if scope['cluster'] != getattr(target, 'cluster_ref', 're8ch'):
        raise ValueError('explicit target observation adapter unavailable')
    def read(node, exact_scope):
        projection = projections.get(node['id'])
        if projection is None:
            return None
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
    return preflight(lock, read, attempt_id='preflight_' + release, now=now)
