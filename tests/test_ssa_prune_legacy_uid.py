"""Legacy accepted refs without UID prune only objects this release's SSA manager owns."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
SPEC = importlib.util.spec_from_file_location('prune_legacy_executor', ROOT / 'operations/releases/ssa_executor.py')
module = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(module)

MANAGER = 're8ch-release/main-tenant-runtime-scheduling-system'
REF = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'namespace': 'scheduling-system', 'name': 'old'}


def executor(managers):
    live = {'metadata': {'name': 'old', 'namespace': 'scheduling-system', 'uid': 'live-uid', 'resourceVersion': '7',
                         'managedFields': [{'manager': m, 'operation': op} for m, op in managers]}}
    state = {'deleted': False, 'deletes': []}
    def command(argv, stdin=None, timeout=None):
        if argv[:2] == ['kubectl', 'delete']:
            state['deletes'].append(json.loads(stdin)); state['deleted'] = True
            return SimpleNamespace(stdout='')
        if argv[2].startswith('--raw='):
            return SimpleNamespace(stdout=json.dumps({'resources': [{'name': 'configmaps', 'kind': 'ConfigMap', 'namespaced': True}]}))
        shown = live if '--show-managed-fields' in argv else {'metadata': {k: v for k, v in live['metadata'].items() if k != 'managedFields'}}
        return SimpleNamespace(stdout='' if state['deleted'] else json.dumps(shown))
    item = module.Executor.__new__(module.Executor)
    item.command = command; item.sleeper = lambda _: None
    return item, state


def test_legacy_ref_owned_by_release_is_deleted_with_live_preconditions():
    item, state = executor([('kustomize-controller', 'Apply'), (MANAGER, 'Apply')])
    item.delete_bound(REF, MANAGER)
    assert state['deletes'][0]['preconditions'] == {'uid': 'live-uid', 'resourceVersion': '7'}


@pytest.mark.parametrize('managers,manager', [
    ([('kustomize-controller', 'Apply')], MANAGER),
    ([(MANAGER, 'Update')], MANAGER),
    ([(MANAGER, 'Apply')], None),
])
def test_legacy_ref_without_release_ownership_is_rejected(managers, manager):
    item, state = executor(managers)
    with pytest.raises(module.Rejected):
        item.delete_bound(REF, manager)
    assert state['deletes'] == []
