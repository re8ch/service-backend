#!/usr/bin/env python3
"""Resolve one immutable contract closure without rendering or network access."""
import argparse
import copy
import hashlib
import json
import re
from pathlib import Path

PIN = re.compile(r'sha256:[0-9a-f]{64}')
KINDS = {'contract', 'authority', 'renderer', 'root-seed', 'runtime-image',
         'permission-schema', 'migration-schema', 'consumer-schema'}
VERSION = 'delivery.re8ch.com/dependency-lock/v1alpha1'


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n').encode()


def digest(raw):
    return 'sha256:' + hashlib.sha256(raw).hexdigest()


def pin(value):
    if not isinstance(value, str) or not PIN.fullmatch(value):
        raise ValueError('immutable sha256 digest required')
    return value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


class Resolver:
    """Cache hash-verified immutable nodes only, never runtime authorization.

    load must use an authorized CAS. Digests establish integrity, not trust or
    permission to access a private blob. Use one Resolver per authorized session.
    """
    def __init__(self, load):
        self.load = load
        self._cache = {}

    def node(self, reference):
        pin(reference)
        if reference not in self._cache:
            raw = self.load(reference)
            if len(raw) > 1024 * 1024 or digest(raw) != reference:
                raise ValueError('dependency content digest mismatch or oversized node')
            node = json.loads(raw, object_pairs_hook=unique_object)
            if canonical(node) != raw:
                raise ValueError('dependency node must use canonical JSON')
            if not isinstance(node, dict) or set(node) != {
                'id', 'kind', 'repository', 'workflow', 'revision', 'valueDigest', 'dependencies'
            }:
                raise ValueError('invalid dependency node fields')
            patterns = {'id': r'[a-z0-9][a-z0-9./_-]{0,127}',
                        'repository': r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',
                        'workflow': r'\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml',
                        'revision': r'[0-9a-f]{40}'}
            for field, pattern in patterns.items():
                if not isinstance(node[field], str) or not re.fullmatch(pattern, node[field]):
                    raise ValueError('invalid immutable dependency ' + field)
            if node['kind'] not in KINDS:
                raise ValueError('unknown dependency kind')
            pin(node['valueDigest'])
            edges = node['dependencies']
            if not isinstance(edges, list) or len(edges) > 512:
                raise ValueError('invalid dependency edges')
            for edge in edges:
                pin(edge)
            if len(set(edges)) != len(edges):
                raise ValueError('duplicate dependency digests')
            self._cache[reference] = node
        return copy.deepcopy(self._cache[reference])

    def resolve(self, selected, product_digest, scope):
        pin(product_digest)
        if set(scope) != {'organization', 'cluster', 'namespace', 'clusterBindingDigest'}:
            raise ValueError('exact tenant and target scope required')
        if any(not isinstance(v, str) or not v for v in scope.values()):
            raise ValueError('empty target scope')
        pin(scope['clusterBindingDigest'])
        nodes, active, ids = {}, set(), set()

        def visit(reference):
            if reference in active:
                raise ValueError('dependency cycle')
            if reference in nodes:
                return
            if len(nodes) + len(active) >= 512:
                raise ValueError('dependency closure exceeds 512 nodes')
            active.add(reference)
            node = self.node(reference)
            if node['id'] in ids:
                raise ValueError('duplicate dependency id')
            ids.add(node['id'])
            for edge in node['dependencies']:
                visit(edge)
            active.remove(reference)
            nodes[reference] = node

        visit(selected)
        if nodes[selected]['kind'] != 'contract':
            raise ValueError('selected root must be a ReleaseContract')
        if sum(n['kind'] == 'contract' for n in nodes.values()) != 1:
            raise ValueError('unrelated ReleaseContract in selected closure')
        missing = KINDS - {n['kind'] for n in nodes.values()}
        if missing:
            raise ValueError('missing dependency kinds: ' + ', '.join(sorted(missing)))
        body = {'schemaVersion': VERSION, 'selectedContract': selected,
                'productDigest': product_digest, 'scope': copy.deepcopy(scope),
                'nodes': [{'nodeDigest': key, **nodes[key]} for key in sorted(nodes)]}
        return {**body, 'lockDigest': digest(canonical(body))}


def preflight(lock, observe, *, attempt_id, now, max_age=60):
    """Read fresh trusted accepted-state, effective permissions and drift proof.

    observe is an adapter to existing accepted-state/executor facilities, never
    caller-supplied evidence. Invoke before signing and again before execution.
    """
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', attempt_id) or not 0 < max_age <= 300:
        raise ValueError('invalid execution attempt or freshness budget')
    body = {k: v for k, v in lock.items() if k != 'lockDigest'}
    if lock.get('schemaVersion') != VERSION or digest(canonical(body)) != lock.get('lockDigest'):
        raise ValueError('dependency lock digest mismatch')
    # Rebuild the selected closure rather than trusting a self-consistent lock hash.
    blobs = {n['nodeDigest']: canonical({k: v for k, v in n.items() if k != 'nodeDigest'})
             for n in lock['nodes']}
    if len(blobs) != len(lock['nodes']):
        raise ValueError('duplicate lock node digest')
    rebuilt = Resolver(blobs.__getitem__).resolve(lock['selectedContract'], lock['productDigest'], lock['scope'])
    if rebuilt != lock:
        raise ValueError('lock contains unrelated or inconsistent dependency nodes')
    failures, evidence, observations = [], [], []
    for node in lock['nodes']:
        if node['kind'] not in {'authority', 'root-seed', 'permission-schema', 'migration-schema', 'consumer-schema'}:
            continue
        try:
            state = observe(copy.deepcopy(node), copy.deepcopy(lock['scope']))
        except Exception:
            state = {'unavailable': True}
        observations.append((node, state))
    # Judge every observation at completion, not before potentially slow reads.
    checked_at = now() if callable(now) else now
    for node, state in observations:
        reason = None
        if state is None:
            reason = 'missing'
        elif not isinstance(state, dict) or state.get('unavailable') is True:
            reason = 'observation-unavailable'
        elif state.get('scope') != lock['scope']:
            reason = 'wrong-target'
        elif type(state.get('observedAt')) not in (int, float) or not 0 <= checked_at - state['observedAt'] <= max_age:
            reason = 'expired-observation'
        elif state.get('valueDigest') != node['valueDigest'] or state.get('revision') != node['revision']:
            reason = 'stale-dependency'
        elif state.get('permitted') is not True or state.get('driftFree') is not True:
            reason = 'runtime-proof-failed'
        if not reason:
            item = {'id': node['id'], 'valueDigest': state['valueDigest'], 'revision': state['revision']}
            operation = state.get('operationId')
            if isinstance(operation, str) and re.fullmatch(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', operation):
                item['operationId'] = operation
            evidence.append(item)
        if reason:
            failure = {key: node[key] for key in
                       ('id', 'kind', 'repository', 'workflow', 'valueDigest', 'revision')}
            failure['reason'] = reason
            # Never echo arbitrary backend errors or unreviewed payloads.
            for key, pattern in (('valueDigest', PIN), ('revision', re.compile(r'[0-9a-f]{40}'))):
                value = state.get(key) if isinstance(state, dict) else None
                if isinstance(value, str) and pattern.fullmatch(value):
                    failure['observed' + key[0].upper() + key[1:]] = value
            failures.append(failure)
    return {'productDigest': lock['productDigest'], 'lockDigest': lock['lockDigest'],
            'attemptId': attempt_id, 'scope': copy.deepcopy(lock['scope']),
            'checkedAt': checked_at, 'ready': not failures, 'failures': failures, 'evidence': evidence}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cas', required=True, type=Path)
    parser.add_argument('--selected-contract', required=True)
    parser.add_argument('--product-digest', required=True)
    parser.add_argument('--scope', required=True, type=Path)
    args = parser.parse_args()
    resolver = Resolver(lambda ref: (args.cas / (pin(ref).split(':')[1] + '.json')).read_bytes())
    lock = resolver.resolve(args.selected_contract, args.product_digest, json.loads(args.scope.read_text()))
    print(canonical(lock).decode(), end='')


if __name__ == '__main__':
    main()
