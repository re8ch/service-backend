import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
import receiver_initial as receiver


def test_receiver_inventory_scopes():
    for profile, (_, namespace) in receiver.PROFILES.items():
        docs = receiver.desired_objects(profile)
        assert {obj['metadata']['namespace'] for obj in docs} == {namespace}
        if profile == 'initial-receiver-service':
            deployment, = [obj for obj in docs if obj['kind'] == 'Deployment']
            assert deployment['spec']['replicas'] == 1
            pod = deployment['spec']['template']['spec']
            assert pod['serviceAccountName'] == 'session-custody'
            assert pod['containers'][0]['image'].startswith('ghcr.io/re8ch/session-custody@sha256:')
            continue
        role, = [obj for obj in docs if obj['kind'] == 'Role']
        rule, = role['rules']
        if profile == 'initial-receiver-inventory':
            assert rule == {'apiGroups': ['tenancy.re8ch.com'], 'resources': ['tenantserviceinstances'],
                            'verbs': ['get', 'list']}
            continue
        assert rule['verbs'] == ['get']
        assert len(rule['resourceNames']) == 1
        binding, = [obj for obj in docs if obj['kind'] == 'RoleBinding']
        assert binding['roleRef']['name'] == role['metadata']['name']
        assert binding['subjects'] == [{'kind': 'ServiceAccount', 'name': 'session-custody',
                                        'namespace': 'tenant-infrastructure'}]


def test_receiver_inventory_rejects_drift(monkeypatch):
    docs = list(yaml.safe_load_all((receiver.ROOT / receiver.SOURCE / 'access.yaml').read_text()))
    role = next(d for d in docs if d['kind'] == 'Role')
    role['rules'][0]['verbs'].append('list')
    monkeypatch.setattr(receiver.yaml, 'safe_load_all', lambda _: docs)
    with pytest.raises(ValueError, match='reviewed source'):
        receiver.desired_objects('initial-receiver-runtime')
    docs.append({'metadata': {'namespace': 'default'}})
    with pytest.raises(ValueError, match='unexpected receiver namespace'):
        receiver.desired_objects('initial-receiver-runtime')


def test_membership_resolver_only_uses_identity_read_replica():
    policy, = [d for d in receiver.desired_objects('initial-receiver-runtime')
               if d['kind'] == 'CiliumNetworkPolicy']
    rules = [r for r in policy['spec']['egress'] if 'rest-ro' in str(r)]
    assert rules == [{
        'toEndpoints': [{'matchLabels': {
            'k8s:io.kubernetes.pod.namespace': 'supabase-identity',
            'k8s:app.kubernetes.io/component': 'rest-ro'}}],
        'toPorts': [{'ports': [{'port': '3000', 'protocol': 'TCP'}]}],
    }]
