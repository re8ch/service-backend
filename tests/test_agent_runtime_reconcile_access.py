"""Reject executor permissions that make agent-runtime-reconcile refuse to run.

8iops/agent-gitops runs one shared group for every agent-runtime release. Its
reconcile job proves that the group lacks the permissions below and stops when
one is present, so a Role for any single release can stop all of them.
"""
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
LOADER = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
GROUP = 're8ch:release-executor:agent-runtime'
# Namespaces of the releases in agent-gitops operations/releases/scheduled-reconcile.yaml.
NAMESPACES = {'api-conformance-runners', 'tenant-infrastructure', 'toolhive-system'}
# Mirrors the "expected no" checks in agent-gitops .github/workflows/agent-runtime-reconcile.yml.
DENIED = [('', 'configmaps', 'create'), ('', 'secrets', 'get'), ('', 'namespaces', 'create'),
          ('', 'pods/log', 'get'), ('', 'serviceaccounts/token', 'create'), ('', 'users', 'impersonate')]


def grants(rule, group, resource, verb):
    """A rule limited to named objects does not answer an unnamed access review."""
    def has(key, value):
        return bool({value, '*'} & set(rule.get(key) or []))
    resources = set(rule.get('resources') or [])
    subresource = '*/' + resource.split('/')[1] if '/' in resource else resource
    return (not rule.get('resourceNames') and has('apiGroups', group) and has('verbs', verb)
            and bool({resource, subresource, '*'} & resources))


def violations(objects):
    """Resolve each binding against the Roles declared in the same source file."""
    found = []
    for source, docs in objects.items():
        roles = {(d['kind'], d['metadata'].get('namespace'), d['metadata']['name']): d.get('rules') or []
                 for d in docs if d.get('kind') in {'Role', 'ClusterRole'}}
        for binding in docs:
            if binding.get('kind') not in {'RoleBinding', 'ClusterRoleBinding'}:
                continue
            if not any(s.get('kind') == 'Group' and s.get('name') == GROUP for s in binding.get('subjects') or []):
                continue
            namespace = binding['metadata'].get('namespace')
            if binding['kind'] == 'RoleBinding' and namespace not in NAMESPACES:
                continue
            ref = binding['roleRef']
            rules = roles.get((ref['kind'], namespace if ref['kind'] == 'Role' else None, ref['name']), [])
            found += [f'{source}: {ref["name"]} grants {verb} {resource}' for rule in rules
                      for group, resource, verb in DENIED if grants(rule, group, resource, verb)]
    return sorted(set(found))


def declared():
    paths = subprocess.run(['git', 'grep', '-l', '-F', GROUP, '--', '*.yaml', '*.yml'],
                           cwd=ROOT, text=True, capture_output=True, check=True).stdout.split()
    result = {}
    for path in paths:
        docs = [d for d in yaml.load_all((ROOT / path).read_text(), Loader=LOADER) if isinstance(d, dict)]
        result[path] = [item for d in docs for item in
                        (d['items'] if str(d.get('kind')).endswith('List') else [d])]
    return result


def test_no_declared_role_stops_the_agent_runtime_reconcile():
    objects = declared()
    assert 'operations/releases/tenant-platform-bootstrap/pg-re8ch-exact-access/resources.yaml' in objects
    assert violations(objects) == []


@pytest.mark.parametrize('rule,blocked', [
    ({'apiGroups': [''], 'resources': ['configmaps', 'services'], 'verbs': ['create']}, True),
    ({'apiGroups': ['*'], 'resources': ['*'], 'verbs': ['*']}, True),
    ({'apiGroups': [''], 'resources': ['pods/log'], 'verbs': ['get']}, True),
    ({'apiGroups': [''], 'resources': ['configmaps'], 'resourceNames': ['one'], 'verbs': ['get', 'patch']}, False),
    ({'apiGroups': [''], 'resources': ['services'], 'verbs': ['create']}, False),
])
def test_only_unnamed_denied_permissions_are_rejected(rule, blocked):
    metadata = {'name': 'sample', 'namespace': 'tenant-infrastructure'}
    docs = [{'kind': 'Role', 'metadata': metadata, 'rules': [rule]},
            {'kind': 'RoleBinding', 'metadata': metadata, 'roleRef': {'kind': 'Role', 'name': 'sample'},
             'subjects': [{'kind': 'Group', 'name': GROUP}]}]
    assert bool(violations({'sample.yaml': docs})) == blocked
