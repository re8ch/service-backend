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


def role():return copy.deepcopy(next(d for d in initial.objects(access.PROFILE) if d['kind']=='Role'))


def test_fixed_native_access_contains_only_existing_role_and_own_state():
    docs=initial.objects(access.PROFILE)
    assert {initial.object_identity(d) for d in docs}=={
        access.ROLE,'core/ConfigMap/supabase-identity/ssa-state-platform-root-initial-identity-cli-access'}
    auth=initial.contract(access.PROFILE)['spec']['authorization']
    assert auth['forceConflictObjects']==[access.ROLE]
    assert auth['resources']==['core/ConfigMap','rbac.authorization.k8s.io/Role']
    assert not auth['allowClusterScoped']


@pytest.mark.parametrize('drift',['unrelated-grant','missing-grant','create','namespace','uid','empty-uid','empty-rv','missing-rv','nonstring-rv'])
def test_existing_role_drift_blocks_before_any_apply(drift):
    desired=role();current=copy.deepcopy(desired)
    current['rules']=access.rules_binding(desired)[0]
    current['metadata'].update(uid='original',resourceVersion='7')
    if drift=='unrelated-grant':current['rules'].append({'apiGroups':[''],'resources':['secrets'],'verbs':['get']})
    elif drift=='missing-grant':current['rules'].pop()
    elif drift=='create':current['rules'].append({'apiGroups':[''],'resources':['serviceaccounts/token'],'verbs':['create']})
    elif drift=='namespace':current['metadata']['namespace']='other'
    elif drift=='uid':current['metadata']['uid']='replacement'
    elif drift=='empty-uid':current['metadata']['uid']=''
    elif drift=='empty-rv':current['metadata']['resourceVersion']=''
    elif drift=='missing-rv':current['metadata'].pop('resourceVersion')
    else:current['metadata']['resourceVersion']=7
    class Fake(initial.Executor):
        def command(self,argv,*args,**kwargs):
            assert argv[1]=='get','must fail before mutation'
            return SimpleNamespace(stdout=json.dumps(current))
    executor=Fake();executor.initial_profile=access.PROFILE;executor.identity_role_uid='original'
    with pytest.raises(ValueError):executor.apply(initial.objects(access.PROFILE),'fixed',False,{access.ROLE})


def test_source_delta_cannot_add_arbitrary_resources():
    desired=role()
    next(r for r in desired['rules'] if access.NAME in r.get('resourceNames',[]))['verbs'].append('delete')
    with pytest.raises(ValueError):access.rules_binding(desired)


LOCAL_CONFIG=os.environ.get('HANDOFF_TEST_KUBECONFIG','')


def test_real_api_native_role_delta_replay_keeps_all_existing_grants(monkeypatch,tmp_path):
    if not LOCAL_CONFIG:pytest.skip('explicit local real API server required')
    from test_crd_ownership_handoff import LocalExecutor
    executor=LocalExecutor(LOCAL_CONFIG)
    config=json.loads(executor.command(['kubectl','config','view','--minify','-o','json']).stdout)
    assert config['current-context']=='kind-codex-4140-handoff'
    assert config['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    desired=role();baseline,binding=access.rules_binding(desired)
    executor.command(['kubectl','apply','--server-side','--field-manager=local-fixture','-f','-'],json.dumps({'apiVersion':'v1','kind':'Namespace','metadata':{'name':'supabase-identity'}}))
    for kind,name in [('role','identity-access-domain-supabase-identity'),('configmap','ssa-state-platform-root-initial-identity-cli-access')]:
        executor.command(['kubectl','delete',kind,name,'-n','supabase-identity','--ignore-not-found'])
    old=copy.deepcopy(desired);old['rules']=baseline
    executor.command(['kubectl','apply','--server-side','--field-manager=local-previous-owner','-f','-'],json.dumps(old))
    artifact=tmp_path/'artifact';initial.compile_profile(access.PROFILE,artifact)
    monkeypatch.setattr(initial,'STATE_ROOT',tmp_path/'state')
    monkeypatch.setattr(initial,'verified_source',lambda *args:None)
    monkeypatch.setattr(initial,'prepare',lambda *args:{'planHash':'sha256:reviewed','identityAccess':binding})
    args=(access.PROFILE,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/4140','audit://local-test',artifact,'sha256:reviewed')
    try:
        result=initial.execute(*args,executor=executor)
        assert result['outcome']=='applied' and result['consumerVerified'] is False
        observed=json.loads(executor.command(['kubectl','get','role','identity-access-domain-supabase-identity','-n','supabase-identity','-o','json']).stdout)
        assert observed['rules']==desired['rules']
        assert initial.execute(*args,executor=LocalExecutor(LOCAL_CONFIG))['outcome']=='no-op'
    finally:
        for kind,name in [('role','identity-access-domain-supabase-identity'),('configmap','ssa-state-platform-root-initial-identity-cli-access')]:
            executor.command(['kubectl','delete',kind,name,'-n','supabase-identity','--ignore-not-found'])


def test_role_plan_retains_exact_cluster_and_native_actor_binding(monkeypatch,tmp_path):
    import publisher_receipt
    initial.compile_profile(access.PROFILE,tmp_path)
    desired=role();current=copy.deepcopy(desired);current['rules']=access.rules_binding(desired)[0]
    current['metadata'].update(uid='runtime-role-id',resourceVersion='7')
    reviewed={'clusterRef':'re8ch','apiServiceUID':'reviewed-service','actor':'system:admin','credentialDigest':initial.OWNER_CREDENTIAL}
    monkeypatch.setattr(initial,'owner_target',lambda *_:reviewed)
    monkeypatch.setattr(publisher_receipt,'verify_completed_receipt',lambda *args:{'runAttempt':1,'receiptPredicateDigest':'sha256:'+'c'*64})
    class Fake:
        def command(self,argv,**kwargs):
            if argv[0]=='cosign':
                return SimpleNamespace(stdout=json.dumps([{'critical':{'identity':{'docker-reference':(initial.REGISTRY+access.PROFILE).removeprefix('oci://')},'image':{'docker-manifest-digest':'sha256:'+'a'*64}}}]))
            assert argv[:3]==['kubectl','get','role']
            return SimpleNamespace(stdout=json.dumps(current))
    plan=initial.prepare(access.PROFILE,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/4140','audit://local',tmp_path,Fake())
    assert plan['target']==reviewed
    assert plan['existingObjects']==[{'object':access.ROLE,'uid':'runtime-role-id'}]
    assert plan['identityAccess']==access.rules_binding(desired)[1]
