import copy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import identity_cli_access as access
import platform_root_initial as initial
from unified_bundle import validate_schema

PROFILE='initial-user-hub-access'
ROLE='rbac.authorization.k8s.io/Role/auth/auth-gateway-runtime-release'
STATE='core/ConfigMap/auth/ssa-state-user-hub-runtime'


def desired():return next(d for d in initial.objects(PROFILE) if d['kind']=='Role')


def test_user_hub_bootstrap_adds_only_two_names_and_preserves_empty_seed_semantics():
    docs=initial.objects(PROFILE)
    assert {initial.object_identity(d) for d in docs}=={ROLE,STATE,'core/ConfigMap/auth/ssa-state-platform-root-'+PROFILE}
    assert all('data' not in d for d in docs if d['kind']=='ConfigMap')
    baseline,binding=access.rules_binding(desired(),PROFILE)
    assert baseline==[
        {'apiGroups':['apps'],'resources':['deployments'],'resourceNames':['re8ch-auth-gateway'],'verbs':['get','patch','update']},
        {'apiGroups':[''],'resources':['configmaps'],'resourceNames':['ssa-state-auth-gateway-runtime'],'verbs':['get','patch','update']}]
    contract=initial.contract(PROFILE);validate_schema(contract,'release-contract.schema.json')
    auth=contract['spec']['authorization']
    assert auth['forceConflictObjects']==[ROLE] and not auth['allowClusterScoped']
    assert auth['resources']==['core/ConfigMap','rbac.authorization.k8s.io/Role']
    runtime=json.loads(json.dumps(__import__('yaml').safe_load((ROOT/'contracts/releases/user-hub-runtime.yaml').read_text())))
    assert runtime['spec']['authorization']['requireExisting'] is True
    assert set(runtime['spec']['authorization']['objectNames'])=={'re8ch-user-center','ssa-state-user-hub-runtime'}
    assert runtime['spec']['authorization']['forceConflictObjects']==['apps/Deployment/auth/re8ch-user-center']


@pytest.mark.parametrize('mutation',['extra-grant','replaced','missing-rv','wrong-target'])
def test_user_hub_existing_role_guard_fails_before_mutation(mutation):
    role=copy.deepcopy(desired());role['rules']=access.rules_binding(role,PROFILE)[0]
    role['metadata'].update(uid='original',resourceVersion='7')
    if mutation=='extra-grant':role['rules'].append({'apiGroups':[''],'resources':['secrets'],'verbs':['get']})
    elif mutation=='replaced':role['metadata']['uid']='different'
    elif mutation=='missing-rv':role['metadata'].pop('resourceVersion')
    else:role['metadata']['namespace']='supabase-identity'
    class Fake(initial.Executor):
        def command(self,argv,*args,**kwargs):
            assert argv[1]=='get'
            return SimpleNamespace(stdout=json.dumps(role))
    executor=Fake();executor.initial_profile=PROFILE;executor.user_hub_role_uid='original'
    with pytest.raises(ValueError):executor.apply(initial.objects(PROFILE),'fixed',False,{ROLE})


def test_real_api_user_hub_access_preserves_existing_steady_state(monkeypatch,tmp_path):
    config=os.getenv('HANDOFF_TEST_KUBECONFIG','')
    if not config:pytest.skip('explicit isolated local API server required')
    from test_crd_ownership_handoff import LocalExecutor
    executor=LocalExecutor(config)
    current=json.loads(executor.command(['kubectl','config','view','--minify','-o','json']).stdout)
    assert current['current-context']=='kind-codex-4140-handoff'
    assert current['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    executor.command(['kubectl','apply','--server-side','--field-manager=local-fixture','-f','-'],json.dumps({'apiVersion':'v1','kind':'Namespace','metadata':{'name':'auth'}}))
    names=[('role','auth-gateway-runtime-release'),('configmap','ssa-state-user-hub-runtime'),('configmap','ssa-state-platform-root-'+PROFILE)]
    for kind,name in names:executor.command(['kubectl','delete',kind,name,'-n','auth','--ignore-not-found'])
    role=copy.deepcopy(desired());role['rules']=access.rules_binding(role,PROFILE)[0]
    executor.command(['kubectl','apply','--server-side','--field-manager=local-old-owner','-f','-'],json.dumps(role))
    preserved={'accepted-state.json':'{"existingRuntimeHistory":"must remain unchanged"}'}
    executor.command(['kubectl','apply','--server-side','--field-manager=local-runtime','-f','-'],json.dumps({'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'ssa-state-user-hub-runtime','namespace':'auth'},'data':preserved}))
    artifact=tmp_path/'artifact';initial.compile_profile(PROFILE,artifact)
    monkeypatch.setattr(initial,'STATE_ROOT',tmp_path/'state')
    monkeypatch.setattr(initial,'verified_source',lambda *args:None)
    monkeypatch.setattr(initial,'prepare',lambda *args:{'planHash':'sha256:reviewed'})
    args=(PROFILE,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/3797','audit://local-test',artifact,'sha256:reviewed')
    try:
        assert initial.execute(*args,executor=executor)['outcome']=='applied'
        assert initial.execute(*args,executor=LocalExecutor(config))['outcome']=='no-op'
        observed=json.loads(executor.command(['kubectl','get','configmap','ssa-state-user-hub-runtime','-n','auth','-o','json']).stdout)
        assert observed['data']==preserved
        observed=json.loads(executor.command(['kubectl','get','role','auth-gateway-runtime-release','-n','auth','-o','json']).stdout)
        assert observed['rules']==desired()['rules']
    finally:
        for kind,name in names:executor.command(['kubectl','delete',kind,name,'-n','auth','--ignore-not-found'])
