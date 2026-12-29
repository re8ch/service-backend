import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
import platform_root_initial as initial

PROFILE = 'initial-catalog-desktop-access'
NS = 're8ch-desktop'
VM = 'catalog-662f6c7993fb8e3fe5802b98'
POLICY = 'catalog-desktop-isolation'


def test_private_catalog_desktop_authority():
    docs = {o['kind']: o for o in initial.objects(PROFILE)}
    assert set(docs) == {'Role', 'RoleBinding', 'ConfigMap', 'CiliumNetworkPolicy'}
    assert all(doc['metadata']['namespace'] == NS for doc in docs.values())
    assert PROFILE in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[PROFILE] == 'issue://re8ch/service-backend/6076'
    assert initial.contract(PROFILE)['spec']['authorization']['forceConflictObjects'] == []
    assert docs['CiliumNetworkPolicy']['metadata']['name'] == POLICY
    assert docs['CiliumNetworkPolicy']['spec'] == {
        'endpointSelector': {}, 'egressDeny': [{'toEntities': ['all']}],
        'ingressDeny': [{'fromEntities': ['all']}]}
    role, binding = docs['Role'], docs['RoleBinding']
    assert role['rules'] == [
        {'apiGroups': ['kubevirt.io'], 'resources': ['virtualmachines'], 'verbs': ['create']},
        {'apiGroups': ['kubevirt.io'], 'resources': ['virtualmachines'],
         'resourceNames': [VM], 'verbs': ['get', 'update', 'delete']},
        {'apiGroups': [''], 'resources': ['persistentvolumeclaims'],
         'resourceNames': [VM + '-linux'], 'verbs': ['get']},
        {'apiGroups': ['cilium.io'], 'resources': ['ciliumnetworkpolicies'],
         'resourceNames': [POLICY], 'verbs': ['get']}]
    assert binding['subjects'] == [{'kind': 'ServiceAccount', 'namespace': 'tenant-infrastructure',
                                    'name': 'workload-executor'}]
    assert binding['roleRef'] == {'kind': 'Role', 'apiGroup': 'rbac.authorization.k8s.io',
                                  'name': role['metadata']['name']}


class Fake:
    def __init__(self):
        self.state = {
            'namespace': {'metadata': {'uid': 'ns', 'labels': {'tenancy.re8ch.com/tenant': 're8ch'}}},
            'serviceaccount': {'metadata': {'uid': 'sa'}}}

    def command(self, args):
        assert args[:2] == ['kubectl', 'get']
        if args[2] == 'serviceaccount':
            assert args[3:6] == ['workload-executor', '-n', 'tenant-infrastructure']
        elif args[2] != 'namespace':
            assert args[3:5] == ['-n', NS]
        return SimpleNamespace(stdout=json.dumps(self.state.get(args[2], {'items': []})))


@pytest.mark.parametrize('resource', ['pods', 'virtualmachines.kubevirt.io',
                                      'virtualmachineinstances.kubevirt.io', 'rolebindings'])
def test_access_rejects_existing_workloads_and_dangling_bindings(resource):
    fake = Fake()
    assert initial.desktop_prerequisites(fake, initial.DESKTOP_WINDOW) == {'namespaceUID': 'ns', 'executorUID': 'sa'}
    fake.state[resource] = {'items': [{'roleRef': {'kind': 'Role', 'name': 'catalog-desktop-executor'}}]}
    with pytest.raises(ValueError):
        initial.desktop_prerequisites(fake, initial.DESKTOP_WINDOW)


def test_access_requires_owner_and_live_subject():
    fake = Fake()
    with pytest.raises(ValueError, match='window'):
        initial.desktop_prerequisites(fake, 'audit://other')
    for resource in ('namespace', 'serviceaccount'):
        bad = copy.deepcopy(fake)
        bad.state[resource]['metadata']['deletionTimestamp'] = 'now'
        with pytest.raises(ValueError, match='identity'):
            initial.desktop_prerequisites(bad, initial.DESKTOP_WINDOW)
    fake.state['namespace']['metadata']['labels'].clear()
    with pytest.raises(ValueError, match='identity'):
        initial.desktop_prerequisites(fake, initial.DESKTOP_WINDOW)


@pytest.mark.parametrize('kind,field', [('Role', 'rules'), ('RoleBinding', 'subjects'),
                                        ('CiliumNetworkPolicy', 'spec')])
def test_admission_cannot_change_executor_or_isolation(kind, field):
    executor = initial.Executor()
    executor.initial_profile = PROFILE
    item = next(o for o in initial.objects(PROFILE) if o['kind'] == kind)
    executor.create_only_expected = {initial.object_identity(item): item}
    altered = copy.deepcopy(item)
    altered[field] = None
    executor.command = lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(altered))
    with pytest.raises(ValueError, match='admission'):
        executor.create_exact_seed([item], 're8ch-release/platform-root-' + PROFILE, True, set(), False)
