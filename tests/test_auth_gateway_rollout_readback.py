"""GET-only observations preserve checkpoint truth without list/watch or SSA."""
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
import pytest
import yaml
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import auth_gateway_rollout_readback as r
import auth_gateway_custody_handoff as h
from test_auth_gateway_custody_handoff import real,fixture_object,desired,origin


def healthy_target():
    v=desired(fixture_object());v['metadata'].update(uid='fixture-uid',resourceVersion='7',generation=3)
    v['spec']['replicas']=1
    v['status']={'observedGeneration':3,'replicas':1,'updatedReplicas':1,'readyReplicas':1,'availableReplicas':1,
                 'conditions':[{'type':'Progressing','status':'True'},{'type':'Available','status':'True'}]}
    return v


@pytest.mark.parametrize('fault',['old-generation','old-image','replaced','old-replicas','not-ready','not-available','unavailable','progress-failed','availability-failed','bad-type'])
def test_fixed_get_convergence_rejects_incomplete_or_changed_rollout(fault):
    v=healthy_target();image=h.container(v)['image']
    if fault=='old-generation':v['status']['observedGeneration']=2
    elif fault=='old-image':h.container(v)['image']=h.policy()['oldImage']
    elif fault=='replaced':v['metadata']['uid']='other'
    elif fault=='old-replicas':v['status']['replicas']=2
    elif fault=='not-ready':v['status']['readyReplicas']=0
    elif fault=='not-available':v['status']['availableReplicas']=0
    elif fault=='unavailable':v['status']['unavailableReplicas']=1
    elif fault=='progress-failed':v['status']['conditions']=[{'type':'Progressing','status':'False'}]
    elif fault=='availability-failed':v['status']['conditions']=[{'type':'Available','status':'False'}]
    else:v['status']['updatedReplicas']=True
    try:assert not r.converged(v,image,1,'fixture-uid',3)
    except ValueError:pass


def test_observed_new_image_requires_old_replicas_gone():
    v=healthy_target();image=h.container(v)['image']
    assert r.converged(v,image,1,'fixture-uid',3)
    v['status']['replicas']=2
    assert not r.converged(v,image,1,'fixture-uid',3)


def test_modes_are_default_off_gateway_only_and_mutually_exclusive(tmp_path):
    workflow=yaml.safe_load((ROOT/'.github/workflows/auth-gateway-runtime-release.yml').read_text())
    inputs=workflow.get('on',workflow.get(True))['workflow_dispatch']['inputs']
    assert inputs['verify_accepted']['default'] is False
    script=workflow['jobs']['select']['steps'][0]['run']
    for target,execute,retire,adopt,valid in [('gateway','false','false','false',True),('user-hub','false','false','false',False),
        ('gateway','true','false','false',False),('gateway','false','true','false',False),('gateway','false','false','true',False)]:
        run=subprocess.run(['bash','-c',script],env={**os.environ,'TARGET':target,'VERIFY_ACCEPTED':'true',
            'EXECUTE':execute,'RETIRE_CUSTODY_IMAGE_INTENT':retire,'ADOPT_ONCE':adopt,'GITHUB_OUTPUT':str(tmp_path/'out')},capture_output=True,text=True)
        assert (run.returncode==0)==valid
    assert '!inputs.verify_accepted' in workflow['jobs']['compile-sign']['if']
    assert '!inputs.verify_accepted' in workflow['jobs']['execute']['if']
    verify=workflow['jobs']['verify-accepted']
    assert verify['environment']=='release-executor-auth-gateway' and verify['needs']=='select'
    body=next(s['run'] for s in verify['steps'] if s.get('name')=='Verify exact accepted transition using fixed GET snapshots')
    assert body.index('accepted-plan')<body.index('flux pull')<body.index('cosign verify')<body.index('verify-receipt')<body.index('verify-accepted')
    assert 'ssa_executor.py' not in body and 'kubectl patch' not in body and 'apply' not in body
    assert 'kubectl rollout status' not in (ROOT/'.github/workflows/auth-gateway-runtime-release.yml').read_text()


class GetOnly:
    def __init__(self,admin):self.config=admin.config;self.calls=[]
    def command(self,argv,stdin=None,timeout=60):
        assert argv[0]=='kubectl' and argv[1]=='get' and argv[2] in ('deployment','configmap') and stdin is None
        self.calls.append(argv)
        full=['kubectl','--kubeconfig',self.config,'--as=system:serviceaccount:auth:auth-get-only-test',*argv[1:]]
        result=subprocess.run(full,capture_output=True,text=True,timeout=timeout)
        if result.returncode:raise subprocess.CalledProcessError(result.returncode,full,result.stdout,result.stderr)
        return result


@pytest.fixture
def accepted(real,tmp_path,monkeypatch):
    import operation_materialize as m
    from unified_bundle import compile_bundle
    e=real;d=desired(fixture_object());contract_path=ROOT/'contracts/releases/auth-gateway-runtime.yaml'
    contract=yaml.safe_load(contract_path.read_text());archive,meta=compile_bundle(contract,json.dumps(d).encode())
    bundle=tmp_path/'release.bundle';bundle.write_bytes(archive);meta={**meta,'payloadDigest':h.digest(archive)}
    p=h.prepare(e,d,'a'*40,h.digest(archive));h.execute(e,p,d,tmp_path/'handoff',origin())
    for k,value in {'GITHUB_REPOSITORY':'re8ch/service-backend','GITHUB_REF':'refs/heads/main','GITHUB_SHA':'a'*40,'GITHUB_RUN_ID':'123'}.items():monkeypatch.setenv(k,value)
    meta_path=tmp_path/'metadata.json';meta_path.write_text(json.dumps(meta));operation=tmp_path/'operation.json';root=tmp_path/'executor'
    m.request(contract_path,meta_path,root,r.REFERENCE,h.digest(archive),operation)
    result=e.reconcile(contract,json.loads(operation.read_text()),bundle,root,verify_signature=False)
    assert result['outcome']=='healthy'
    from ssa_executor import Store
    state=Store(root,r.RELEASE).state()
    e.command(['kubectl','patch','configmap',h.JOURNAL,'-n','auth','--type=merge','-p',json.dumps({'data':{
        'accepted-state.json':json.dumps(state),'last-result.json':json.dumps(result)}})])
    objs=[{'apiVersion':'v1','kind':'ServiceAccount','metadata':{'name':'auth-get-only-test','namespace':'auth'}},
        {'apiVersion':'rbac.authorization.k8s.io/v1','kind':'Role','metadata':{'name':'auth-get-only-test','namespace':'auth'},'rules':[
            {'apiGroups':['apps'],'resources':['deployments'],'resourceNames':[r.NAME],'verbs':['get']},
            {'apiGroups':[''],'resources':['configmaps'],'resourceNames':[h.JOURNAL],'verbs':['get']}]},
        {'apiVersion':'rbac.authorization.k8s.io/v1','kind':'RoleBinding','metadata':{'name':'auth-get-only-test','namespace':'auth'},
         'subjects':[{'kind':'ServiceAccount','name':'auth-get-only-test','namespace':'auth'}],
         'roleRef':{'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':'auth-get-only-test'}}]
    for obj in objs:e.command(['kubectl','apply','-f','-'],json.dumps(obj))
    reader=GetOnly(e)
    yield e,reader,d,bundle,meta,state,result
    for kind in ('rolebinding','role','serviceaccount'):
        e.command(['kubectl','delete',kind,'auth-get-only-test','-n','auth','--ignore-not-found'])


def test_real_get_only_role_reproduces_watch_forbidden_but_postcheck_passes(accepted):
    e,reader,d,bundle,meta,state,result=accepted
    legacy=subprocess.run(['kubectl','--kubeconfig',e.config,'--as=system:serviceaccount:auth:auth-get-only-test',
        'rollout','status','deployment/'+r.NAME,'-n','auth','--timeout=1s'],capture_output=True,text=True,timeout=10)
    assert legacy.returncode!=0 and 'cannot list resource' in legacy.stderr
    _,before=r.target(reader);cm=r.get(reader,'configmap',h.JOURNAL)
    proof=r.written(reader,before,[d],result,cm,timeout=0)
    assert proof['executorOutcome']=='healthy' and proof['rollout']=='available'
    assert 'application' not in proof and all(a[1]=='get' for a in reader.calls)


def test_real_accepted_check_is_readonly_and_bound_to_exact_checkpoint(accepted):
    e,reader,d,bundle,meta,state,result=accepted
    cm_before=r.get(reader,'configmap',h.JOURNAL)
    plan=r.accepted_plan(reader)
    proof=r.verify_accepted(reader,plan,bundle,meta,[{'critical':{'image':{'docker-manifest-digest':plan['digest']},'identity':{'docker-reference':r.REFERENCE.removeprefix('oci://')},'type':'cosign container image signature'}}])
    cm_after=r.get(reader,'configmap',h.JOURNAL)
    assert cm_before==cm_after
    assert proof['readOnly'] is True and proof['canonicalDnsMigrationComplete'] is False and proof['businessVerified'] is False
    assert proof['sourceEvidence']=='accepted-retirement-journal' and proof['acceptedSourceRevision']=='a'*40
    assert 'application' not in proof


@pytest.mark.parametrize('fault',['checkpoint-change','target-change','missing-source','wrong-signature','wrong-payload'])
def test_real_accepted_check_rejects_toctou_and_missing_evidence(accepted,fault):
    e,reader,d,bundle,meta,state,result=accepted
    plan=r.accepted_plan(reader);signature=[{'critical':{'image':{'docker-manifest-digest':plan['digest']},'identity':{'docker-reference':r.REFERENCE.removeprefix('oci://')},'type':'cosign container image signature'}}]
    if fault=='checkpoint-change':e.command(['kubectl','annotate','configmap',h.JOURNAL,'-n','auth','changed=true'])
    elif fault=='target-change':e.command(['kubectl','annotate','deployment',r.NAME,'-n','auth','changed=true'])
    elif fault=='missing-source':
        cm=r.get(e,'configmap',h.JOURNAL);j=json.loads(cm['data'][h.KEY]);del j['identity']['sourceRevision']
        e.command(['kubectl','patch','configmap',h.JOURNAL,'-n','auth','--type=merge','-p',json.dumps({'data':{h.KEY:json.dumps(j)}})])
    elif fault=='wrong-signature':signature[0]['critical']['image']['docker-manifest-digest']='sha256:'+'0'*64
    else:meta['payloadDigest']='sha256:'+'0'*64
    with pytest.raises(ValueError):r.verify_accepted(reader,plan,bundle,meta,signature)


@pytest.mark.parametrize('fault',['blocked','wrong-cluster','wrong-observed','wrong-operation','missing-policy'])
def test_real_accepted_checkpoint_inconsistency_never_claims_verified(accepted,fault):
    e,reader,d,bundle,meta,state,result=accepted
    cm=r.get(e,'configmap',h.JOURNAL);s=json.loads(cm['data']['accepted-state.json']);out=json.loads(cm['data']['last-result.json'])
    if fault=='blocked':s['blocked']=True
    elif fault=='wrong-cluster':s['clusterRef']='different'
    elif fault=='wrong-observed':out['observedDigest']='sha256:'+'0'*64
    elif fault=='wrong-operation':out['operationId']='11111111-2222-4333-8444-555555555555'
    else:
        j=json.loads(cm['data'][h.KEY]);del j['identity']['policyHash'];cm['data'][h.KEY]=json.dumps(j)
    cm['data']['accepted-state.json']=json.dumps(s);cm['data']['last-result.json']=json.dumps(out)
    e.command(['kubectl','patch','configmap',h.JOURNAL,'-n','auth','--type=merge','-p',json.dumps({'data':cm['data']})])
    with pytest.raises(ValueError):r.accepted_plan(reader)


def test_real_written_does_not_override_generic_application_unknown(accepted):
    e,reader,d,bundle,meta,state,result=accepted
    _,before=r.target(reader);cm=r.get(reader,'configmap',h.JOURNAL)
    assert 'application' not in result
    altered={**result,'outcome':'failed'}
    with pytest.raises(ValueError,match='persisted checkpoint'):r.written(reader,before,[d],altered,cm,timeout=0)
    assert 'application' not in r.written(reader,before,[d],result,cm,timeout=0)


def test_readonly_mode_reuses_exact_protected_identity_acquisition():
    workflow=yaml.safe_load((ROOT/'.github/workflows/auth-gateway-runtime-release.yml').read_text())
    def acquisition(job):return next(s for s in workflow['jobs'][job]['steps'] if s.get('name')=='Acquire bounded identity and prove denials')
    assert acquisition('verify-accepted')==acquisition('execute')
    assert workflow['jobs']['verify-accepted']['permissions']==workflow['jobs']['execute']['permissions']


@pytest.mark.parametrize('mode',['written','verify-accepted'])
@pytest.mark.parametrize('fault',['env','probe'])
def test_real_stable_preexisting_unsigned_spec_drift_is_rejected(accepted,mode,fault):
    e,reader,d,bundle,meta,state,result=accepted
    drift=copy.deepcopy(d);c=h.container(drift)
    if fault=='env':c['env'][0]['value']='unsigned-fixture-value'
    else:c['readinessProbe']={'httpGet':{'path':'/unsigned-fixture','port':8080}}
    e.command(['kubectl','patch','deployment',r.NAME,'-n','auth','--type=merge','-p',json.dumps({'spec':drift['spec']})])
    value=r.get(e,'deployment',r.NAME)
    e.command(['kubectl','patch','deployment',r.NAME,'-n','auth','--subresource=status','--type=merge','-p',json.dumps({'status':{'observedGeneration':value['metadata']['generation']}})])
    if mode=='written':
        _,before=r.target(reader);cm=r.get(reader,'configmap',h.JOURNAL)
        with pytest.raises(ValueError,match='signed declared intent'):r.written(reader,before,[d],result,cm,timeout=0)
    else:
        plan=r.accepted_plan(reader)
        signature=[{'critical':{'image':{'docker-manifest-digest':plan['digest']},'identity':{'docker-reference':r.REFERENCE.removeprefix('oci://')},'type':'cosign container image signature'}}]
        with pytest.raises(ValueError,match='signed declared intent'):r.verify_accepted(reader,plan,bundle,meta,signature)


@pytest.mark.parametrize("mode", ["written", "accepted-plan"])
def test_real_checkpoint_ref_uid_must_match_handoff_target(accepted, mode):
    e,reader,d,bundle,meta,state,result=accepted
    state=copy.deepcopy(state)
    state['objectRefs'][0]['uid']='replaced-target'
    e.command(['kubectl','patch','configmap',h.JOURNAL,'-n','auth','--type=merge','-p',json.dumps({'data':{'accepted-state.json':json.dumps(state)}})])
    with pytest.raises(ValueError,match='checkpoint target UID differs'):
        if mode=='written':
            _,before=r.target(reader)
            r.written(reader,before,[d],result,r.get(reader,'configmap',h.JOURNAL),timeout=0)
        else:
            r.accepted_plan(reader)
