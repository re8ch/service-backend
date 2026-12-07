import copy
import hashlib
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
import cube_network_activation_access as activation


def pod():
    return {'apiVersion':'v1','kind':'Pod','metadata':{'name':activation.POD,'namespace':activation.NAMESPACE,'uid':'original','ownerReferences':[{'apiVersion':'apps/v1','kind':'DaemonSet','name':'cube-recovery-node','uid':'owner','controller':True}]},'spec':{'nodeName':'r640','containers':[{'name':'cubelet','image':'registry.k8s.io/pause:3.10'},{'name':'network-agent','image':activation.OLD}]},'status':{'containerStatuses':[{'name':'cubelet','containerID':'containerd://original','restartCount':0,'ready':True},{'name':'network-agent','containerID':'containerd://old-network','imageID':activation.OLD}]}}


def test_baseline_has_only_seven_immutable_fields_and_spec_commitment():
    p=pod();b=activation.baseline(p)
    assert set(b)=={'podUID','ownerUID','cubeletID','cubeletRestarts','cubeletImage','podSpecSHA256','networkContainerID'}
    assert b['podSpecSHA256']==hashlib.sha256(activation.canonical(p['spec'])).hexdigest()
    for mutate in [lambda p:p['spec'].update(hostNetwork=True),lambda p:p['spec']['containers'][1].update(image='unknown'),lambda p:p['status']['containerStatuses'][0].update(ready=False),lambda p:p['metadata']['ownerReferences'][0].update(name='other')]:
        p=pod();mutate(p)
        with pytest.raises(ValueError):activation.baseline(p)


def test_profile_permissions_are_independent_and_force_free(tmp_path):
    docs=initial.objects(activation.PROFILE);c=initial.contract(activation.PROFILE)
    initial.compile_profile(activation.PROFILE,tmp_path)
    assert c['spec']['authorization']['forceConflictObjects']==[]
    assert len(docs)==11 # 10 seed objects and the profile accepted-state CM
    role=next(d for d in docs if d['kind']=='Role' and d['metadata']['name']=='cube-network-agent-activation')
    assert role['rules']==[{'apiGroups':[''],'resources':['pods'],'resourceNames':[activation.POD],'verbs':['get','patch']},{'apiGroups':[''],'resources':['configmaps'],'resourceNames':[activation.STATE],'verbs':['get','patch']}]
    assert not any(d['kind']=='Role' and d['metadata']['name']=='cube-egress-maintenance' for d in docs)
    for d in docs:
        if d['kind']=='Role':
            assert not any(set(r['verbs']) & {'delete','bind','escalate','list','watch'} for r in d['rules'])
            assert not any('secrets' in r['resources'] for r in d['rules'])


def test_stale_policy_or_pod_prevents_any_boundary_write():
    p=pod();original=json.loads(activation.LEGACY.read_text());original['metadata'].update(uid='policy',resourceVersion='1')
    class Fake:
        activation_binding={'baseline':activation.baseline(p),'policy':{'uid':'policy','resourceVersion':'0','specDigest':activation.digest(activation.canonical(original['spec']))}}
        calls=[]
        def command(self,argv,*args,**kw):
            self.calls.append(argv);assert argv[1]=='get'
            if argv[2:4]==['configmap',activation.STATE]:return SimpleNamespace(stdout='')
            return SimpleNamespace(stdout=json.dumps(p if argv[2]=='Pod' else original))
    f=Fake()
    with pytest.raises(ValueError,match='changed'):activation.apply_boundary(f,initial.objects(activation.PROFILE),False,'manager')
    assert all(a[1]=='get' for a in f.calls)


def test_existing_intent_is_never_adopted_or_reset():
    class Fake:
        def command(self,argv,*args,**kw):
            assert argv[1:4]==['get','configmap',activation.STATE]
            return SimpleNamespace(stdout=json.dumps({'data':{'phase':'completed'}}))
    with pytest.raises(ValueError,match='never adopt or reset'):activation.binding(Fake())


def test_unrelated_denial_does_not_prove_the_new_boundary(monkeypatch):
    class Fake:
        def command(self,argv,stdin=None,timeout=60):
            assert '--dry-run=server' in argv
            raise ValueError('Forbidden: unrelated permission is missing')
    monkeypatch.setattr(activation.time,'sleep',lambda seconds:None)
    with pytest.raises(ValueError,match='legacy boundary retained'):activation.require_active_boundary(Fake())


@pytest.mark.parametrize('recover',[False,True])
def test_real_api_admission_and_exact_workload_rbac(monkeypatch,tmp_path,recover):
    cfg=os.getenv('AUTH_CONFIG_HANDOFF_TEST_KUBECONFIG') or os.getenv('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not cfg:pytest.skip('requires explicit isolated loopback API')
    v=json.loads(subprocess.check_output(['kubectl','--kubeconfig',cfg,'config','view','--minify','-o','json']))
    assert v['current-context'] in {'kind-auth-config-handoff-4459','kind-codex-4140-handoff'}
    assert v['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    from ssa_executor import Executor as SharedExecutor
    def runner(argv,**kwargs):
        assert argv[0]=='kubectl' and '--force-conflicts' not in argv
        return subprocess.run(['kubectl','--kubeconfig',cfg,*argv[1:]],**kwargs)
    e=initial.Executor(runner=runner);e.actions_kube_token=lambda:None
    assert e.command.__func__ is SharedExecutor.command
    docs=initial.objects(activation.PROFILE);owned=[];owned_ns=False
    def create(d):
        e.command(['kubectl','create','-f','-'],stdin=json.dumps(d));owned.append(d)
    def dryrun(d,allowed):
        args=['kubectl','--kubeconfig',cfg,'--as=activation-release-fixture','--as-group=re8ch:release-executor:agent-runtime','create','--dry-run=server','-f','-']
        r=subprocess.run(args,input=json.dumps(d),text=True,capture_output=True)
        assert (r.returncode==0)==allowed,(r.stdout,r.stderr)
        return r
    try:
        if not e.command(['kubectl','get','namespace','cube-trial','--ignore-not-found','-o','name']).stdout:
            e.command(['kubectl','create','namespace','cube-trial']);owned_ns=True
        old=json.loads(activation.LEGACY.read_text());p=pod();p['metadata'].pop('uid');p['metadata']['ownerReferences'][0]['uid']='e1d208ab-85dd-4648-949a-1ce475d37853';p.pop('status');p['spec']['terminationGracePeriodSeconds']=0
        for d in docs+[old,p]:
            m=d['metadata'];assert not e.command(['kubectl','get',d['kind'],m['name'],*(['-n',m['namespace']] if m.get('namespace') else []),'--ignore-not-found','-o','name']).stdout
        create(old)
        old_binding={'apiVersion':'admissionregistration.k8s.io/v1','kind':'ValidatingAdmissionPolicyBinding','metadata':{'name':activation.POLICY},'spec':{'policyName':activation.POLICY,'validationActions':['Deny']}}
        create(old_binding)
        # The isolated API has no r640 kubelet. A non-running orphan Pod is
        # adopted by an actual DaemonSet so controller ownership is real.
        node={'apiVersion':'v1','kind':'Node','metadata':{'name':'r640','labels':{'fixture':'activation'}}}
        assert not e.command(['kubectl','get','node','r640','--ignore-not-found','-o','name']).stdout
        create(node)
        p['metadata'].pop('ownerReferences');p['metadata']['labels']={'fixture':'activation'}
        create(p)
        ds={'apiVersion':'apps/v1','kind':'DaemonSet','metadata':{'name':'cube-recovery-node','namespace':'cube-trial'},'spec':{'updateStrategy':{'type':'OnDelete'},'selector':{'matchLabels':{'fixture':'activation'}},'template':{'metadata':{'labels':{'fixture':'activation'}},'spec':{'nodeSelector':{'fixture':'activation'},'containers':[{'name':'fixture','image':'registry.k8s.io/pause:3.10'}]}}}}
        create(ds)
        import time
        deadline=time.monotonic()+15
        while True:
            observed=json.loads(e.command(['kubectl','get','pod',activation.POD,'-n','cube-trial','-o','json']).stdout)
            if any(x.get('controller') for x in observed['metadata'].get('ownerReferences',[])):break
            assert time.monotonic()<deadline,'isolated DaemonSet did not adopt fixture'
            time.sleep(.2)
        e.command(['kubectl','patch','pod',activation.POD,'-n','cube-trial','--subresource=status','--type=merge','-p',json.dumps({'status':{'containerStatuses':[{'name':'cubelet','image':'registry.k8s.io/pause:3.10','imageID':'fixture','containerID':'containerd://original','restartCount':0,'ready':True,'started':True,'state':{'running':{}}},{'name':'network-agent','containerID':'containerd://old-network','image':activation.OLD,'imageID':activation.OLD,'restartCount':0,'ready':True,'state':{'running':{}}}]}})])
        # Reproduce the existing delivery RBAC so a denied same-name Binding is
        # an admission proof, rather than merely a missing create permission.
        import yaml
        legacy_docs=list(yaml.safe_load_all((ROOT/'operations/releases/platform-root-seed/cube-egress-maintenance-runtime-access.yaml').read_text()))
        for d in legacy_docs:
            if d['kind'] in {'Role','RoleBinding'}:create(d)
        old_role={'apiVersion':'rbac.authorization.k8s.io/v1','kind':'Role','metadata':{'name':'cube-egress-maintenance','namespace':'cube-trial'},'rules':__import__('tenant_api_worker_access').CUBE_RULES}
        create(old_role)
        e.activation_binding=activation.binding(e);e.initial_profile=activation.PROFILE
        artifact=tmp_path/'artifact'
        initial.compile_profile(activation.PROFILE,artifact)
        proof={'profile':activation.PROFILE,'planHash':'sha256:'+'d'*64,'sourceRevision':'b'*40,'artifactDigest':'sha256:'+'a'*64,'existingActivation':copy.deepcopy(e.activation_binding)}
        monkeypatch.setattr(initial,'STATE_ROOT',tmp_path/'native-state')
        monkeypatch.setattr(initial,'verified_source',lambda *args:None)
        # Only publisher/owner authentication is fixture-provided. Actual initial
        # execute, request, preview, Shared reconcile, singleton apply, API guard,
        # state initialization, accepted-state persistence and readback all run.
        monkeypatch.setattr(initial,'prepare',lambda *args:copy.deepcopy(proof))
        monkeypatch.setenv('KUBECONFIG',cfg)
        original_bytes=None
        if recover:
            import activation_zero_write_recovery as recovery
            old={**proof,'sourceRevision':recovery.OLD_SOURCE,'artifactDigest':recovery.OLD_DIGEST,
                'publisherRun':'1','contractDigest':activation.digest(activation.canonical(initial.contract(activation.PROFILE))),
                'inventory':sorted(initial.object_identity(d) for d in docs)}
            old.pop('planHash');old['planHash']=activation.digest(activation.canonical(old))
            monkeypatch.setattr(recovery,'OLD_PLAN',old['planHash'])
            monkeypatch.setattr(initial,'prepare',lambda *args:copy.deepcopy(old))
            fixed_slice=activation.apply_reconcile_slice
            monkeypatch.setattr(activation,'apply_reconcile_slice',lambda executor,objects,manager:activation.apply_boundary(executor,objects,False,manager))
            with pytest.raises(ValueError,match='replacement admission boundary'):
                initial.execute(activation.PROFILE,recovery.OLD_DIGEST,recovery.OLD_SOURCE,'1',
                    'issue://re8ch/service-backend/4471','audit://fixture',artifact,recovery.OLD_PLAN,executor=e)
            oldroot=initial.STATE_ROOT/activation.PROFILE
            original_bytes={str(path.relative_to(oldroot)):path.read_bytes() for path in oldroot.rglob('*') if path.is_file()}
            original_operation=json.loads((oldroot/'apply-operation.json').read_text())
            monkeypatch.setattr(recovery,'OLD_OPERATION_DIGEST',activation.digest(original_operation['operationId'].encode()))
            monkeypatch.setattr(recovery,'OLD_OPERATION_FILE_DIGEST',activation.digest((oldroot/'apply-operation.json').read_bytes()))
            monkeypatch.setattr(activation,'apply_reconcile_slice',fixed_slice)
            monkeypatch.setattr(initial,'prepare',lambda *args:copy.deepcopy(proof))
            new_policy=next(d for d in docs if d['kind']=='ValidatingAdmissionPolicy' and d['metadata']['name']=='cube-network-activation-release-boundary')
            e.command(['kubectl','create','-f','-'],stdin=json.dumps(new_policy))
            with pytest.raises(ValueError,match='every new inventory object absent'):
                recovery.authorize(oldroot,proof,e,docs)
            e.command(['kubectl','delete','validatingadmissionpolicy',new_policy['metadata']['name']])
            recovery_plan=recovery.authorize(oldroot,proof,e,docs)
            recovery.authorize(oldroot,proof,e,docs,recovery_plan['recoveryPlanHash'])
        result=initial.execute(activation.PROFILE,'sha256:'+'a'*64,'b'*40,'1',
            'issue://re8ch/service-backend/4471','audit://fixture',artifact,proof['planHash'],executor=e)
        assert result['outcome']=='applied'
        if original_bytes is not None:
            assert all((oldroot/rel).read_bytes()==raw for rel,raw in original_bytes.items())
            assert json.loads((oldroot/recovery.MARKER).read_text())['consumed'] is True
            with pytest.raises(ValueError,match='already consumed'):
                recovery.consume(oldroot,proof,e,docs)
        assert e.activation_boundary_complete
        state=json.loads(e.command(['kubectl','get','configmap',initial.state_configmap_name('platform-root-'+activation.PROFILE),'-n','cube-trial','-o','json']).stdout)
        accepted=json.loads(state['data']['accepted-state.json'])
        assert len(accepted['objectRefs'])==11 and all(ref.get('uid') for ref in accepted['objectRefs'])
        owned.extend(d for d in docs if d['metadata']['name']!=activation.POLICY)
        activation.verify(e);initial.readback(e,activation.PROFILE)
        # Preserve the original Pod specification and Cubelet identity throughout bootstrap.
        assert activation.baseline(activation.get(e,'Pod',activation.POD,'cube-trial'))==e.activation_binding['baseline']
        sa='system:serviceaccount:cube-trial:cube-network-agent-activation'
        for verb,resource,want in [('get','pods/'+activation.POD,'yes'),('patch','pods/'+activation.POD,'yes'),('patch','pods/other','no'),('delete','pods/'+activation.POD,'no'),('list','pods','no'),('get','configmaps/'+activation.STATE,'yes'),('patch','configmaps/'+activation.STATE,'yes'),('get','secrets','no')]:
            r=subprocess.run(['kubectl','--kubeconfig',cfg,'--as='+sa,'auth','can-i',verb,resource,'-n','cube-trial'],text=True,capture_output=True)
            assert r.stdout.strip()==want,(verb,resource,r.stdout)
        # Validate the exact published Job and program without scheduling a workload.
        resources=list(__import__('yaml').safe_load_all((ROOT/'operations/releases/cube-network-activation-release-fixture.yaml').read_text()))
        code=resources[0];job=resources[1]
        dryrun(code,True);dryrun(job,True)
        for name in ['cube-compocv-router','cube-recovery-cubevs-cidr-preflight','cube-recovery-proxy-entrypoint','cube-recovery-redis','cube-recovery-webui-config','cube-trial-values','ssa-state-agent-runtime-domain-cube-trial']:
            dryrun({'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':name,'namespace':'cube-trial'},'data':{'fixture':'existing accepted inventory'}},True)
        wrong=copy.deepcopy(code);wrong['data']['activate.py']='arbitrary program';dryrun(wrong,False)
        wrong=copy.deepcopy(code);wrong['metadata']['name']='unrelated';dryrun(wrong,False)
        # Exemptions are resource/name pairs; a same-name RoleBinding stays denied.
        wrong={'apiVersion':'rbac.authorization.k8s.io/v1','kind':'RoleBinding','metadata':{'name':job['metadata']['name'],'namespace':'cube-trial'},'roleRef':{'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':'cube-egress-maintenance'},'subjects':[{'kind':'ServiceAccount','name':'default','namespace':'cube-trial'}]}
        assert activation.POLICY in dryrun(wrong,False).stderr
        for mutate in [lambda d:d['spec']['template']['spec'].update(serviceAccountName='default'),lambda d:d['spec']['template']['spec']['containers'][0].update(image='python:latest'),lambda d:d['spec']['template']['spec']['containers'][0].update(env=[{'name':'INJECT','value':'x'}])]:
            wrong=copy.deepcopy(job);mutate(wrong);dryrun(wrong,False)
        with pytest.raises(ValueError,match='never reset'):activation.initialize_state(e)
    finally:
        for d in sorted(reversed(owned),key=lambda value:0 if value['kind']=='Pod' else 1):
            m=d['metadata'];e.command(['kubectl','delete',d['kind'],m['name'],*(['-n',m['namespace']] if m.get('namespace') else []),'--ignore-not-found','--wait=false']+(['--grace-period=0','--force'] if d['kind']=='Pod' else []))
        if owned_ns:e.command(['kubectl','delete','namespace','cube-trial','--wait=true','--timeout=45s'])
