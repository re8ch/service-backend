import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest
import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import crd_ownership_handoff as handoff
import platform_root_initial as initial
from unified_bundle import canonical,digest,validate_schema


def baseline():
    value=yaml.safe_load((ROOT/handoff.BASELINE_PATH).read_text())
    value['metadata']['labels']={'kustomize.toolkit.fluxcd.io/name':'service-backend','kustomize.toolkit.fluxcd.io/namespace':'flux-system'}
    return value


def fixture_object():
    value=baseline();value['spec']=handoff.normalize_spec(value['spec'])
    value['metadata'].update(uid=str(uuid.uuid4()),resourceVersion='1',managedFields=[{
        'manager':handoff.OLD_MANAGER,'operation':'Apply','apiVersion':'apiextensions.k8s.io/v1',
        'fieldsType':'FieldsV1','fieldsV1':handoff.policy()['oldFieldsV1']}])
    value['status']={'storedVersions':['v1alpha1']}
    return value


def test_typed_policy_contract_and_projection_are_exact():
    policy=handoff.policy();value=fixture_object()
    assert handoff.classify(value)=='original'
    value['metadata']['managedFields'].append({'manager':handoff.NEW_MANAGER,'operation':'Apply','apiVersion':'apiextensions.k8s.io/v1','fieldsType':'FieldsV1','fieldsV1':{'f:spec':{'f:versions':{}}}})
    intent,manager=handoff.intent_for(value,'release')
    assert manager==handoff.OLD_MANAGER and 'versions' not in intent['spec']
    assert set(intent['spec'])=={'group','names','scope'}
    assert intent['metadata']['labels']==value['metadata']['labels']
    assert not {'status','managedFields'}.intersection(intent)
    contract=initial.contract(handoff.PROFILE)
    validate_schema(contract,'release-contract.schema.json')
    assert contract['spec']['authorization']['forceConflictObjects']==[]
    assert contract['spec']['authorization']['ownershipHandoff']['policyDigest']==digest(canonical(policy))
    assert handoff.NAME in contract['spec']['authorization']['objectNames']
    assert contract['spec']['authorization']['fieldManager']==handoff.NEW_MANAGER


@pytest.mark.parametrize('mutation',['Update','version','fieldset','metadata','schema','third','storedVersions'])
def test_unrecognized_or_changed_ownership_blocks(mutation):
    value=fixture_object()
    if mutation=='Update':value['metadata']['managedFields'][0]['operation']='Update'
    elif mutation=='version':value['metadata']['managedFields'][0]['apiVersion']='apiextensions.k8s.io/v1beta1'
    elif mutation=='fieldset':value['metadata']['managedFields'][0]['fieldsV1']['f:spec']['f:versions']={'k:{}':{}}
    elif mutation=='metadata':value['metadata']['labels']['extra']='unreviewed'
    elif mutation=='schema':value['spec']['versions'][0]['served']=False
    elif mutation=='third':value['metadata']['managedFields'].append({'manager':'third','operation':'Apply','fieldsType':'FieldsV1','apiVersion':'apiextensions.k8s.io/v1','fieldsV1':{'f:spec':{'f:versions':{}}}})
    else:value['status']['storedVersions']=['old']
    with pytest.raises(ValueError):handoff.classify(value)


def test_projection_rejects_unreviewed_list_topology():
    with pytest.raises(ValueError):handoff.project_fields({'spec':[]},{'f:spec':{'k:{}':{}}})


@pytest.mark.parametrize('mutation',['profile','manager','target','force','resources'])
def test_handoff_schema_cannot_be_reused_for_generic_authority(mutation):
    contract=initial.contract(handoff.PROFILE)
    if mutation=='profile':contract['metadata']['name']='another-profile'
    elif mutation=='manager':contract['spec']['authorization']['fieldManager']='kustomize-controller'
    elif mutation=='target':contract['spec']['target']['namespace']='other'
    elif mutation=='force':contract['spec']['authorization']['forceConflictObjects']=[handoff.IDENTITY]
    else:contract['spec']['authorization']['resources'].append('core/Secret')
    with pytest.raises(Exception):validate_schema(contract,'release-contract.schema.json')


LOCAL_CONFIG=os.environ.get('HANDOFF_TEST_KUBECONFIG','')


class LocalExecutor(initial.Executor):
    def __init__(self,config):
        super().__init__();self.config=config;self.crd_writes=[];self.after_apply=None;self.before_apply=None
    def command(self,argv,stdin=None,timeout=60):
        assert argv[0]=='kubectl'
        if argv[1]=='apply' and stdin and json.loads(stdin)['kind']=='CustomResourceDefinition' and self.before_apply:
            callback=self.before_apply;self.before_apply=None;callback()
        result=subprocess.run(argv,input=stdin,text=True,capture_output=True,timeout=timeout,
                              env={**os.environ,'KUBECONFIG':self.config})
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode,argv,result.stdout,result.stderr)
        if argv[1]=='apply' and '--dry-run=server' not in argv and stdin:
            value=json.loads(stdin)
            if value['kind']=='CustomResourceDefinition':
                assert '--force-conflicts' not in argv
                self.crd_writes.append((argv,value))
                if self.after_apply:self.after_apply(len(self.crd_writes))
        return result


@pytest.fixture
def local_executor():
    if not LOCAL_CONFIG:pytest.skip('requires explicitly selected local real API server')
    assert Path(LOCAL_CONFIG).is_absolute()
    executor=LocalExecutor(LOCAL_CONFIG)
    config=json.loads(executor.command(['kubectl','config','view','--minify','-o','json']).stdout)
    assert config['current-context']=='kind-codex-4140-handoff'
    assert config['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    executor.command(['kubectl','delete','customresourcedefinition',handoff.NAME,'--ignore-not-found','--wait=true','--timeout=30s'])
    executor.command(['kubectl','apply','--server-side','--field-manager=test-namespace','-f','-'],json.dumps({'apiVersion':'v1','kind':'Namespace','metadata':{'name':'api-conformance-system'}}))
    executor.command(['kubectl','delete','configmap','ssa-state-platform-root-'+handoff.PROFILE,'-n','api-conformance-system','--ignore-not-found'])
    executor.command(['kubectl','apply','--server-side','--field-manager='+handoff.OLD_MANAGER,'-f','-'],json.dumps(baseline()))
    executor.command(['kubectl','wait','--for=condition=Established','--timeout=30s','crd/'+handoff.NAME])
    executor.crd_writes.clear()
    yield executor
    executor.after_apply=None
    executor.command(['kubectl','delete','customresourcedefinition',handoff.NAME,'--ignore-not-found','--wait=true','--timeout=30s'])


def local_plan(executor):
    binding,state=handoff.plan_binding(executor)
    assert state=='original'
    return {'planHash':'sha256:'+'a'*64,'artifactDigest':'sha256:'+'b'*64,'sourceRevision':'a'*40,
            'publisherRun':'1','ownershipHandoff':binding}


def test_real_api_coownership_relinquish_desired_replay(local_executor,tmp_path):
    executor=local_executor;plan=local_plan(executor)
    original=handoff.read_crd(executor)
    receipt=handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)
    assert receipt['outcome']=='applied' and not receipt['consumerVerified']
    assert len(executor.crd_writes)==3
    progress=json.loads((tmp_path/'handoff-progress.json').read_text())
    confirmed={event['operation']['operationId']:event['operation'] for event in progress['history'] if event.get('operation',{}).get('outcome')=='confirmed'}
    assert len(confirmed)==3
    assert {op['stage'] for op in confirmed.values()}=={'share','release','desired'}
    assert [op['fieldManager'] for op in confirmed.values() if op['stage']=='release']==[handoff.OLD_MANAGER]
    assert all(op['before']['uid']==plan['ownershipHandoff']['uid']==op['after']['uid'] for op in confirmed.values())
    share,release,desired=[value for _,value in executor.crd_writes]
    assert share['spec']['versions']==original['spec']['versions']
    assert 'versions' not in release['spec']
    assert executor.crd_writes[1][0][3]=='--field-manager='+handoff.OLD_MANAGER
    observed=handoff.read_crd(executor,plan['ownershipHandoff']['uid'])
    assert handoff.classify(observed)=='desired'
    assert handoff.user_metadata(observed)==handoff.user_metadata(original)
    assert observed['status']['storedVersions']==original['status']['storedVersions']
    count=len(executor.crd_writes)
    assert handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)['outcome']=='no-op'
    assert len(executor.crd_writes)==count


@pytest.mark.parametrize('interrupt_after',[1,2,3])
def test_real_api_unknown_after_write_resumes_only_observed_exact_stage(local_executor,tmp_path,interrupt_after):
    executor=local_executor;plan=local_plan(executor)
    def interrupt(count):
        if count==interrupt_after:raise TimeoutError('simulated lost response after API committed')
    executor.after_apply=interrupt
    with pytest.raises(TimeoutError):handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)
    assert (tmp_path/'in-flight.json').is_file()
    executor.after_apply=None
    confirmed=len(executor.crd_writes)
    assert handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)['outcome']=='applied'
    assert len(executor.crd_writes)==3  # committed stages were observed, never blindly resent
    assert confirmed==interrupt_after
    progress=json.loads((tmp_path/'handoff-progress.json').read_text())
    assert progress['recovery']['interruptedOperation']['stage']==['share','release','desired'][interrupt_after-1]
    assert not (tmp_path/'in-flight.json').exists()


@pytest.mark.parametrize('drift',['metadata','third-owner','replacement'])
def test_real_api_drift_after_unknown_never_blindly_resumes(local_executor,tmp_path,drift):
    executor=local_executor;plan=local_plan(executor)
    executor.after_apply=lambda count: (_ for _ in ()).throw(TimeoutError('lost share response')) if count==1 else None
    with pytest.raises(TimeoutError):handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)
    executor.after_apply=None
    if drift=='metadata':
        executor.command(['kubectl','label','crd',handoff.NAME,'unexpected-drift=true'])
    elif drift=='third-owner':
        value=handoff.read_crd(executor)
        executor.command(['kubectl','apply','--server-side','--field-manager=unreviewed-third-owner','-f','-'],json.dumps({
            'apiVersion':value['apiVersion'],'kind':value['kind'],'metadata':{'name':handoff.NAME},'spec':{'versions':value['spec']['versions']}}))
    else:
        executor.command(['kubectl','delete','crd',handoff.NAME,'--wait=true','--timeout=30s'])
        executor.command(['kubectl','apply','--server-side','--field-manager='+handoff.OLD_MANAGER,'-f','-'],json.dumps(baseline()))
        executor.command(['kubectl','wait','--for=condition=Established','--timeout=30s','crd/'+handoff.NAME])
    before=len(executor.crd_writes)
    with pytest.raises(ValueError):handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)
    assert len(executor.crd_writes)==before and (tmp_path/'in-flight.json').is_file()


def test_real_api_active_retired_writer_blocks_before_handoff(local_executor,tmp_path):
    executor=local_executor;plan=local_plan(executor)
    executor.command(['kubectl','apply','--server-side','--field-manager=test-namespace','-f','-'],json.dumps({'apiVersion':'v1','kind':'Namespace','metadata':{'name':'flux-system'}}))
    deployment={'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'kustomize-controller','namespace':'flux-system'},'spec':{'replicas':0,'selector':{'matchLabels':{'app':'kustomize-controller'}},'template':{'metadata':{'labels':{'app':'kustomize-controller'}},'spec':{'containers':[{'name':'controller','image':'registry.k8s.io/pause:3.10'}]}}}}
    executor.command(['kubectl','apply','--server-side','--field-manager=test-legacy-controller','-f','-'],json.dumps(deployment))
    try:
        with pytest.raises(ValueError,match='still present'):
            handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)
        assert not executor.crd_writes
    finally:executor.command(['kubectl','delete','deployment','kustomize-controller','-n','flux-system','--wait=true'])


def test_real_api_resource_version_race_is_not_automatically_retried(local_executor,tmp_path):
    executor=local_executor;plan=local_plan(executor)
    def status_race():
        value=handoff.read_crd(executor)
        conditions=value['status'].get('conditions',[])+[{'type':'HandoffTest','status':'True','reason':'ResourceVersionRace','message':'isolated local test'}]
        executor.command(['kubectl','patch','crd',handoff.NAME,'--subresource=status','--type=merge','-p',json.dumps({'status':{'conditions':conditions}})])
    executor.before_apply=status_race
    with pytest.raises(subprocess.CalledProcessError):
        handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)
    assert not executor.crd_writes and (tmp_path/'in-flight.json').is_file()
    assert handoff.classify(handoff.read_crd(executor))=='original'
    assert handoff.execute(executor,plan,initial.contract(handoff.PROFILE),tmp_path)['outcome']=='applied'
    assert len(executor.crd_writes)==3


def test_module_rejects_contract_scope_before_any_api_call(tmp_path):
    contract=initial.contract(handoff.PROFILE)
    contract['spec']['target']['namespace']='unreviewed'
    class NoCalls:
        def command(self,*args,**kwargs):raise AssertionError('must reject before API')
    plan={'ownershipHandoff':{'object':handoff.IDENTITY,'uid':'runtime-only','policyDigest':digest(canonical(handoff.policy()))}}
    with pytest.raises(Exception):handoff.execute(NoCalls(),plan,contract,tmp_path)
