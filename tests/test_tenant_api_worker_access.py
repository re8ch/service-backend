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
import tenant_api_worker_access as access


def fixture(kind,name,ns,**extra):
    return {'apiVersion':'rbac.authorization.k8s.io/v1' if kind=='Role' else 'v1','kind':kind,'metadata':{'name':name,'namespace':ns,'uid':name+'-uid'},**extra}


def dependencies():
    docs=[fixture('ServiceAccount','tenant-api','tenant-infrastructure'),fixture('Role','cube-egress-maintenance','cube-trial',rules=copy.deepcopy(access.CUBE_RULES)),fixture('Pod',access.CUBE_POD,'cube-trial',spec={'nodeName':'r640'}),fixture('Secret','agent-town-codex-aurora','tenant-infrastructure',type='Opaque',data={'key':'PRIVATE-MARKER'})]
    return {(d['kind'],d['metadata']['name']):d for d in docs}


class Fake(initial.Executor):
    def __init__(self):self.docs=dependencies();self.calls=[]
    def command(self,argv,stdin=None,timeout=60):
        self.calls.append(argv);assert argv[1]=='get'
        return SimpleNamespace(stdout=json.dumps(self.docs[tuple(argv[2:4])]))


@pytest.mark.parametrize('profile',sorted(access.PROFILES))
def test_separate_profiles_have_no_force_or_credential_projection(profile,tmp_path):
    docs=initial.objects(profile);c=initial.contract(profile)
    initial.compile_profile(profile,tmp_path)
    assert c['spec']['authorization']['forceConflictObjects']==[]
    assert {d['metadata']['namespace'] for d in docs}==({'cube-trial'} if profile==access.CUBE else {'tenant-infrastructure'})
    assert {d['kind'] for d in docs}==({'RoleBinding','ConfigMap'} if profile==access.CUBE else {'Role','RoleBinding','ConfigMap'})
    b=next(d for d in docs if d['kind']=='RoleBinding')
    assert b['subjects']==[{'kind':'ServiceAccount','name':'tenant-api','namespace':'tenant-infrastructure'}]
    if profile==access.MODEL:
        assert next(d for d in docs if d['kind']=='Role')['rules']==[{'apiGroups':[''],'resources':['secrets'],'resourceNames':['agent-town-codex-aurora'],'verbs':['get']}]
    e=Fake();proof=access.binding(e,profile)
    assert 'PRIVATE-MARKER' not in json.dumps(proof)
    access.verify(e,profile,proof)
    e.initial_profile=profile;e.worker_dependencies=proof
    e.docs[('ServiceAccount','tenant-api')]['metadata']['uid']='replacement'
    with pytest.raises(ValueError,match='replaced'):e.apply(docs,'re8ch-release/test',False)
    assert all(call[1]=='get' for call in e.calls)


def test_existing_role_scope_and_original_node_are_not_relaxed():
    e=Fake();e.docs[('Role','cube-egress-maintenance')]['rules'][0]['verbs'].append('list')
    with pytest.raises(ValueError,match='reviewed'):access.binding(e,access.CUBE)
    e=Fake();e.docs[('Pod',access.CUBE_POD)]['spec']['nodeName']='other'
    with pytest.raises(ValueError,match='reviewed node'):access.binding(e,access.CUBE)


def test_real_api_rbac_and_dependency_fencing():
    cfg=os.getenv('AUTH_CONFIG_HANDOFF_TEST_KUBECONFIG') or os.getenv('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not cfg:pytest.skip('requires explicitly selected isolated loopback API')
    v=json.loads(subprocess.check_output(['kubectl','--kubeconfig',cfg,'config','view','--minify','-o','json']))
    assert v['current-context'] in {'kind-auth-config-handoff-4459','kind-codex-4140-handoff'}
    assert v['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    class Local(initial.Executor):
        def command(self,argv,stdin=None,timeout=60):
            assert '--force-conflicts' not in argv
            return subprocess.run(['kubectl','--kubeconfig',cfg,*argv[1:]],input=stdin,text=True,capture_output=True,check=True,timeout=timeout)
    e=Local();owned=[];namespaces=[]
    docs=list(dependencies().values())
    for d in docs:d['metadata'].pop('uid')
    docs[-1]['data']={'key':'cHJpdmF0ZS1tYXJrZXI='}
    docs[2]['spec']['terminationGracePeriodSeconds']=0
    docs[2]['spec']['containers']=[{'name':'fixture','image':'registry.k8s.io/pause:3.10'}]
    try:
        for ns in ['cube-trial','tenant-infrastructure']:
            if not e.command(['kubectl','get','namespace',ns,'--ignore-not-found','-o','name']).stdout:
                e.command(['kubectl','create','namespace',ns]);namespaces.append(ns)
        all_docs=docs+[d for p in sorted(access.PROFILES) for d in initial.objects(p)]
        for d in all_docs:
            m=d['metadata'];assert not e.command(['kubectl','get',d['kind'],m['name'],'-n',m['namespace'],'--ignore-not-found','-o','name']).stdout
        for d in docs:
            e.command(['kubectl','create','-f','-'],stdin=json.dumps(d));owned.append(d)
        proofs={p:access.binding(e,p) for p in access.PROFILES}
        for p in sorted(access.PROFILES):
            e.initial_profile=p;e.worker_dependencies=proofs[p]
            values=initial.objects(p)
            e.apply(values,initial.contract(p)['spec']['authorization']['fieldManager'],True)
            e.apply(values,initial.contract(p)['spec']['authorization']['fieldManager'],False);owned.extend(values)
            access.verify(e,p,proofs[p])
        cases=[('cube-trial','get','pods/'+access.CUBE_POD,'yes'),('cube-trial','create','pods/'+access.CUBE_POD,'yes','exec'),('cube-trial','get','pods/other','no'),('cube-trial','list','pods','no'),('cube-trial','create','pods','no'),('cube-trial','get','secrets','no'),('tenant-infrastructure','get','secrets/agent-town-codex-aurora','yes'),('tenant-infrastructure','get','secrets/other','no'),('tenant-infrastructure','list','secrets','no'),('tenant-infrastructure','patch','secrets/agent-town-codex-aurora','no'),('tenant-infrastructure','update','secrets/agent-town-codex-aurora','no'),('tenant-infrastructure','delete','secrets/agent-town-codex-aurora','no')]
        for ns,verb,resource,want,*sub in cases:
            args=['kubectl','--kubeconfig',cfg,'--as=system:serviceaccount:tenant-infrastructure:tenant-api','auth','can-i',verb,resource,'-n',ns]+(['--subresource='+sub[0]] if sub else [])
            r=subprocess.run(args,text=True,capture_output=True);assert r.stdout.strip()==want,(args,r.stdout,r.stderr)
        e.command(['kubectl','patch','role','cube-egress-maintenance','-n','cube-trial','--type=json','-p',json.dumps([{'op':'add','path':'/rules/0/verbs/-','value':'list'}])])
        e.initial_profile=access.CUBE;e.worker_dependencies=proofs[access.CUBE]
        with pytest.raises(ValueError,match='reviewed'):e.apply(initial.objects(access.CUBE),'re8ch-release/test',False)
        secret=docs[-1];e.command(['kubectl','delete','secret','agent-town-codex-aurora','-n','tenant-infrastructure','--wait=true'])
        e.command(['kubectl','create','-f','-'],stdin=json.dumps(secret))
        with pytest.raises(ValueError,match='replaced'):access.verify(e,access.MODEL,proofs[access.MODEL])
    finally:
        for d in reversed(owned):
            m=d['metadata'];e.command(['kubectl','delete',d['kind'],m['name'],'-n',m['namespace'],'--ignore-not-found','--wait=false']+(['--grace-period=0','--force'] if d['kind']=='Pod' else []))
        for ns in namespaces:e.command(['kubectl','delete','namespace',ns,'--wait=true','--timeout=45s'])
