from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"operations/releases"))
import platform_root_initial as initial

PROFILE = "initial-desktop-bindings"

def test_disk_binding_is_read_only():
    docs = initial.objects(PROFILE)
    assert len(docs) == 4
    assert {o['metadata']['namespace'] for o in docs} == {'tenant-infrastructure'}
    data, = [o['data'] for o in docs if o.get('immutable') is True]
    assert data['catalog-662f6c7993fb8e3fe5802b98.service'] == 're8ch/merchant/desktop-a'
    assert data['catalog-662f6c7993fb8e3fe5802b98.disk'] == '9d77b2b7-f54a-4412-9c39-46078342ed2d'
    role, = [o for o in docs if o['kind'] == 'Role']
    assert role['rules'] == [{'apiGroups':[''],'resources':['configmaps'],'resourceNames':['catalog-desktop-bindings'],'verbs':['get']}]
    binding, = [o for o in docs if o['kind'] == 'RoleBinding']
    assert binding['subjects'] == [{'kind':'ServiceAccount','namespace':'tenant-infrastructure','name':'workload-executor'}]
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert PROFILE in initial.CREATE_ONLY_PROFILES
    assert initial.contract(PROFILE)['spec']['authorization']['forceConflictObjects'] == []

def test_binding_roundtrip(tmp_path):
    initial.compile_profile(PROFILE,tmp_path)
    initial.validate_bundle(PROFILE,tmp_path/'release.bundle',tmp_path/'bundle-metadata.json')

