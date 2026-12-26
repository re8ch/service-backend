"""Stale kustomize hash-suffixed ConfigMaps are prunable only beside their successor."""
import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
SPEC = importlib.util.spec_from_file_location('prune_generated_executor', ROOT / 'operations/releases/ssa_executor.py')
module = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(module)

NEW = 'core/ConfigMap/scheduling-system/penrose-controller-source-52879hc8gk'
OLD = 'core/ConfigMap/scheduling-system/penrose-controller-source-5f7tbkh9db'


def test_superseded_hash_is_authorized():
    assert module.superseded_generated_configmap(OLD, {NEW})


@pytest.mark.parametrize('identity', [
    'core/ConfigMap/other-ns/penrose-controller-source-5f7tbkh9db',
    'core/Secret/scheduling-system/penrose-controller-source-5f7tbkh9db',
    'core/ConfigMap/scheduling-system/penrose-controller-5f7tbkh9db',
    'core/ConfigMap/scheduling-system/penrose-controller-source',
    'core/ConfigMap/scheduling-system/node-reservation-profiles',
    NEW,
])
def test_other_objects_are_not_authorized(identity):
    assert not module.superseded_generated_configmap(identity, {NEW})


def test_prune_deletes_superseded_and_rejects_unrelated(monkeypatch):
    executor = module.Executor.__new__(module.Executor)
    deleted = []
    monkeypatch.setattr(executor, 'delete_bound', lambda ref, manager=None: deleted.append(ref['name']), raising=False)
    contract = {'spec': {'lifecycle': {'prune': True, 'deletionAllowlist': [NEW], 'protectedKinds': []}}}
    ref = lambda name: {'apiVersion': 'v1', 'kind': 'ConfigMap', 'namespace': 'scheduling-system', 'name': name}
    previous = {'inventory': [OLD], 'objectRefs': [ref('penrose-controller-source-5f7tbkh9db')]}
    executor.prune(previous, {NEW}, contract, 'manager')
    assert deleted == ['penrose-controller-source-5f7tbkh9db']
    previous = {'inventory': ['core/ConfigMap/scheduling-system/unrelated'], 'objectRefs': [ref('unrelated')]}
    with pytest.raises(module.Rejected):
        executor.prune(previous, {NEW}, contract, 'manager')
