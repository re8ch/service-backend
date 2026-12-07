import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import platform_root_initial as initial


def route(uid='route-uid'):
    return {'apiVersion':'gateway.networking.k8s.io/v1','kind':'HTTPRoute','metadata':{'name':'agent-session-custody','namespace':'tenant-infrastructure','uid':uid,'resourceVersion':'1'},'spec':{}}


def test_route_uid_guard_precedes_any_rbac_write():
    calls=[]
    class Fake(initial.Executor):
        def command(self,argv,stdin=None,timeout=60):
            calls.append(argv);assert argv[1]=='get'
            return SimpleNamespace(stdout=json.dumps(route('replacement')))
    e=Fake();e.initial_profile=initial.ROUTE_PROFILE;e.custody_route_uid='original'
    with pytest.raises(ValueError,match='replaced'):e.apply(initial.objects(initial.ROUTE_PROFILE),'re8ch-release/test',False)
    assert len(calls)==1 and calls[0][2]=='httproute.gateway.networking.k8s.io'


def test_route_profile_is_separate_force_free_and_has_no_route_mutation(tmp_path):
    c=initial.contract(initial.ROUTE_PROFILE);initial.compile_profile(initial.ROUTE_PROFILE,tmp_path)
    assert c['spec']['authorization']['forceConflictObjects']==[]
    assert {x['kind'] for x in initial.objects(initial.ROUTE_PROFILE)}=={'Role','RoleBinding','ConfigMap'}
    assert all(x['metadata']['namespace']=='tenant-infrastructure' for x in initial.objects(initial.ROUTE_PROFILE))
    class Fake:
        def command(self,argv):return SimpleNamespace(stdout=json.dumps(route()))
    assert initial.existing_custody_route(Fake())=={'object':initial.ROUTE_ID,'uid':'route-uid'}


def test_actual_api_named_route_rbac_and_replacement_denial():
    cfg=os.getenv('AUTH_CONFIG_HANDOFF_TEST_KUBECONFIG') or os.getenv('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not cfg:pytest.skip('requires explicitly selected isolated loopback API')
    v=json.loads(subprocess.check_output(['kubectl','--kubeconfig',cfg,'config','view','--minify','-o','json']))
    assert v['current-context'] in {'kind-auth-config-handoff-4459','kind-codex-4140-handoff'}
    assert v['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    class Local(initial.Executor):
        def command(self,argv,stdin=None,timeout=60):
            assert '--force-conflicts' not in argv
            return subprocess.run(['kubectl','--kubeconfig',cfg,*argv[1:]],input=stdin,text=True,capture_output=True,check=True,timeout=timeout)
    e=Local();ns='tenant-infrastructure';crdname='httproutes.gateway.networking.k8s.io'
    owned_namespace=False;owned_crd=False;owned_objects=[]
    if not e.command(['kubectl','get','namespace',ns,'--ignore-not-found','-o','name']).stdout:
        e.command(['kubectl','create','namespace',ns]);owned_namespace=True
    if not e.command(['kubectl','get','crd',crdname,'--ignore-not-found','-o','name']).stdout:
        crd={'apiVersion':'apiextensions.k8s.io/v1','kind':'CustomResourceDefinition','metadata':{'name':crdname,'annotations':{'api-approved.kubernetes.io':'unapproved, isolated authorization fixture'}},'spec':{'group':'gateway.networking.k8s.io','scope':'Namespaced','names':{'plural':'httproutes','singular':'httproute','kind':'HTTPRoute'},'versions':[{'name':'v1','served':True,'storage':True,'schema':{'openAPIV3Schema':{'type':'object','properties':{'spec':{'type':'object','x-kubernetes-preserve-unknown-fields':True}}}}}]}}
        e.command(['kubectl','create','-f','-'],stdin=json.dumps(crd));owned_crd=True
        e.command(['kubectl','wait','--for=condition=Established','crd/'+crdname,'--timeout=30s'])
    docs=initial.objects(initial.ROUTE_PROFILE)
    # Refuse existing fixture identities instead of touching another test's state.
    for item in docs+[route()]:
        assert not e.command(['kubectl','get',item['kind'],item['metadata']['name'],'-n',ns,'--ignore-not-found','-o','name']).stdout
    try:
        value=route();value['metadata'].pop('uid');value['metadata'].pop('resourceVersion')
        e.command(['kubectl','create','-f','-'],stdin=json.dumps(value));owned_objects.append(('httproute','agent-session-custody'))
        proof=initial.existing_custody_route(e);e.initial_profile=initial.ROUTE_PROFILE;e.custody_route_uid=proof['uid']
        e.apply(copy.deepcopy(docs),initial.contract(initial.ROUTE_PROFILE)['spec']['authorization']['fieldManager'],True)
        e.apply(copy.deepcopy(docs),initial.contract(initial.ROUTE_PROFILE)['spec']['authorization']['fieldManager'],False)
        owned_objects.extend((d['kind'],d['metadata']['name']) for d in docs)
        assert initial.existing_custody_route(e)==proof
        impersonate=['--as=route-access-fixture','--as-group=re8ch:release-executor:agent-runtime']
        for verb,resource,want in [('get','httproutes.gateway.networking.k8s.io/agent-session-custody','yes'),('patch','httproutes.gateway.networking.k8s.io/agent-session-custody','yes'),('get','httproutes.gateway.networking.k8s.io/unrelated','no'),('list','httproutes.gateway.networking.k8s.io','no'),('create','httproutes.gateway.networking.k8s.io','no'),('update','httproutes.gateway.networking.k8s.io/agent-session-custody','no'),('delete','httproutes.gateway.networking.k8s.io/agent-session-custody','no'),('get','secrets','no')]:
            r=subprocess.run(['kubectl','--kubeconfig',cfg,*impersonate,'auth','can-i',verb,resource,'-n',ns],text=True,capture_output=True)
            assert r.stdout.strip()==want,(verb,resource,r.stdout,r.stderr)
        e.command(['kubectl','delete','httproute','agent-session-custody','-n',ns,'--wait=true'])
        e.command(['kubectl','create','-f','-'],stdin=json.dumps(value))
        with pytest.raises(ValueError,match='replaced'):e.apply(copy.deepcopy(docs),initial.contract(initial.ROUTE_PROFILE)['spec']['authorization']['fieldManager'],False)
    finally:
        for kind,name in owned_objects:e.command(['kubectl','delete',kind,name,'-n',ns,'--ignore-not-found','--wait=false'])
        if owned_namespace:e.command(['kubectl','delete','namespace',ns,'--wait=false'])
        if owned_crd:e.command(['kubectl','delete','crd',crdname,'--wait=false'])
