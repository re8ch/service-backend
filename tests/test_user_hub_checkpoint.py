import copy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import user_hub_checkpoint as checkpoint
from operation_materialize import request
from unified_bundle import canonical,compile_bundle,digest


@pytest.fixture
def case(tmp_path,monkeypatch):
    contract=ROOT/'contracts/releases/user-hub-runtime.yaml'
    archive,metadata=compile_bundle(yaml.safe_load(contract.read_text()),(ROOT/'operations/releases/user-hub/runtime/resources.yaml').read_bytes())
    metadata['payloadDigest']=digest(archive)
    metadata_path=tmp_path/'metadata.json';metadata_path.write_text(json.dumps(metadata))
    for key,value in {'GITHUB_REPOSITORY':'re8ch/service-backend','GITHUB_REF':'refs/heads/main','GITHUB_SHA':'b'*40,'GITHUB_RUN_ID':'123'}.items():monkeypatch.setenv(key,value)
    operation=tmp_path/'operation.json';state=tmp_path/'executor';state.mkdir()
    request(contract,metadata_path,state,'oci://ghcr.io/re8ch/service-backend-release/user-hub-runtime','sha256:'+'a'*64,operation)
    cm=tmp_path/'original.json';cm.write_text(json.dumps({'apiVersion':'v1','kind':'ConfigMap',
        'metadata':{'name':checkpoint.NAME,'namespace':'auth','uid':'original-uid','resourceVersion':'7'},'data':{'unrelated':'preserved'}}))
    return tmp_path,operation,state,cm


def load(path):return json.loads(path.read_text())


def begin_case(case):
    root,operation,state,original=case
    patch=root/'begin.json';checkpoint.begin(original,operation,1,patch)
    confirmed=copy.deepcopy(load(original));confirmed['metadata']['resourceVersion']='8';confirmed['data'].update(load(patch)['data'])
    baseline=root/'checkpoint.json';baseline.write_text(json.dumps(confirmed))
    checkpoint.confirm_started(original,baseline,operation,1)
    return patch,baseline


def result_for(case,healthy):
    root,operation,state,_=case;op=load(operation)
    result={'apiVersion':'delivery.re8ch.com/release-result/v1alpha1','operationId':op['operationId'],
        'releaseId':checkpoint.RELEASE,'requestDigest':digest(canonical(op)),'approvedDigest':op['bundle']['digest'],
        'observedDigest':op['bundle']['digest'] if healthy else None,'inventoryDigest':op['inventoryDigest'],
        'startedAt':op['issuedAt'],'finishedAt':op['issuedAt'],'outcome':'healthy' if healthy else 'failed',
        'health':{'status':'healthy' if healthy else 'unknown'}}
    if not healthy:result['application']={'status':'partial-or-unknown','attemptedInventory':[],'appliedInventory':[]}
    path=root/'result.json';path.write_text(json.dumps(result))
    if healthy:
        accepted={'schemaVersion':'delivery.re8ch.com/accepted-state/v1alpha1','releaseId':checkpoint.RELEASE,
            'clusterRef':'re8ch','lastOperationId':op['operationId'],'requestDigest':result['requestDigest'],
            'bundleReference':op['bundle']['reference'],'payloadDigest':op['bundle']['payloadDigest'],
            'appliedDigest':op['bundle']['digest'],'healthyDigest':op['bundle']['digest'],'inventoryDigest':op['inventoryDigest'],
            'inventory':['apps/Deployment/auth/re8ch-user-center'],'objectRefs':[{'apiVersion':'apps/v1','kind':'Deployment','name':'re8ch-user-center','namespace':'auth'}],
            'sequence':1,'updatedAt':op['issuedAt'],'blocked':False}
        (state/'state').mkdir();(state/'state/user-hub-runtime.json').write_text(json.dumps(accepted))
    return path


def test_killed_runner_marker_blocks_new_operation_even_without_result(case):
    _,baseline=begin_case(case);root,operation,_,_=case
    mark=json.loads(load(baseline)['data'][checkpoint.KEY])
    assert mark['sourceRevision']=='b'*40 and mark['publisherRun']=='123' and mark['runAttempt']==1
    assert mark['artifactDigest']=='sha256:'+'a'*64
    with pytest.raises(ValueError,match='do not retry'):checkpoint.begin(baseline,operation,2,root/'retry.json')


@pytest.mark.parametrize('healthy',[False,True])
def test_result_is_durable_and_marker_clears_only_for_matching_healthy_accepted_state(case,healthy):
    _,baseline=begin_case(case);root,operation,state,_=case;result=result_for(case,healthy)
    output=root/'finish.json';checkpoint.finish(baseline,operation,1,state,result,output)
    patch=load(output)
    assert patch['metadata']['uid']=='original-uid' and patch['metadata']['resourceVersion']=='8'
    assert json.loads(patch['data']['last-result.json'])==load(result)
    if healthy:assert patch['data'][checkpoint.KEY] is None
    else:assert json.loads(patch['data'][checkpoint.KEY])['status']=='blocked'
    after=copy.deepcopy(load(baseline));after['metadata']['resourceVersion']='9'
    for key,value in patch['data'].items():
        if value is None:after['data'].pop(key,None)
        else:after['data'][key]=value
    confirmed=root/'confirmed.json';confirmed.write_text(json.dumps(after))
    checkpoint.confirm_finished(baseline,output,confirmed)
    assert after['data']['unrelated']=='preserved'


def test_result_attempt_and_missing_accepted_state_do_not_clear_unknown_marker(case):
    _,baseline=begin_case(case);root,operation,state,_=case;result=result_for(case,True)
    with pytest.raises(ValueError,match='exact operation'):checkpoint.finish(baseline,operation,2,state,result,root/'bad.json')
    (state/'state/user-hub-runtime.json').unlink()
    with pytest.raises(ValueError,match='lacks durable'):checkpoint.finish(baseline,operation,1,state,result,root/'bad.json')
    assert checkpoint.KEY in load(baseline)['data']


def test_workflow_failure_capture_and_original_checkpoint_cas_are_not_replaced_by_fresh_read():
    workflow=(ROOT/'.github/workflows/auth-gateway-runtime-release.yml').read_text()
    assert '> "$RUNNER_TEMP/result.json" || executor_status=$?' in workflow
    assert 'user_hub_checkpoint.py begin' in workflow and 'user_hub_checkpoint.py confirm ' in workflow
    assert 'user_hub_checkpoint.py finish --configmap "$RUNNER_TEMP/checkpoint-state-cm.json"' in workflow
    assert 'current-state-cm.json' not in workflow
    assert 'if [[ -s "$RUNNER_TEMP/state-patch.json" ]]' in workflow


@pytest.mark.parametrize('race',['update','replacement'])
def test_real_api_final_cas_rejects_external_state_change_and_preserves_unknown(case,race):
    config=os.getenv('HANDOFF_TEST_KUBECONFIG','')
    if not config:pytest.skip('explicit isolated local API server required')
    from test_crd_ownership_handoff import LocalExecutor
    executor=LocalExecutor(config)
    cfg=json.loads(executor.command(['kubectl','config','view','--minify','-o','json']).stdout)
    assert cfg['current-context']=='kind-codex-4140-handoff' and cfg['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    executor.command(['kubectl','apply','--server-side','--field-manager=local-fixture','-f','-'],json.dumps({'apiVersion':'v1','kind':'Namespace','metadata':{'name':'auth'}}))
    executor.command(['kubectl','delete','configmap',checkpoint.NAME,'-n','auth','--ignore-not-found'])
    root,operation,state,original=case
    try:
        initial=load(original);initial['metadata']={k:v for k,v in initial['metadata'].items() if k not in {'uid','resourceVersion'}}
        executor.command(['kubectl','apply','--server-side','--field-manager=local-fixture','-f','-'],json.dumps(initial))
        original.write_text(executor.command(['kubectl','get','configmap',checkpoint.NAME,'-n','auth','-o','json']).stdout)
        patch=root/'begin.json';checkpoint.begin(original,operation,1,patch)
        baseline=root/'checkpoint.json';baseline.write_text(executor.command(['kubectl','patch','configmap',checkpoint.NAME,'-n','auth','--type=merge','--patch-file',str(patch),'-o','json']).stdout)
        checkpoint.confirm_started(original,baseline,operation,1)
        with pytest.raises(ValueError,match='do not retry'):checkpoint.begin(baseline,operation,2,root/'retry.json')
        result=result_for(case,False);finished=root/'finish.json';checkpoint.finish(baseline,operation,1,state,result,finished)
        if race=='replacement':
            executor.command(['kubectl','delete','configmap',checkpoint.NAME,'-n','auth'])
            executor.command(['kubectl','apply','--server-side','--field-manager=local-other','-f','-'],json.dumps(initial))
        else:executor.command(['kubectl','patch','configmap',checkpoint.NAME,'-n','auth','--type=merge','-p',json.dumps({'data':{'unrelated':'external-update'}})])
        with pytest.raises(subprocess.CalledProcessError):
            executor.command(['kubectl','patch','configmap',checkpoint.NAME,'-n','auth','--type=merge','--patch-file',str(finished)])
        actual=json.loads(executor.command(['kubectl','get','configmap',checkpoint.NAME,'-n','auth','-o','json']).stdout)
        assert 'last-result.json' not in actual['data']
        if race=='update':assert actual['data']['unrelated']=='external-update' and checkpoint.KEY in actual['data']
    finally:executor.command(['kubectl','delete','configmap',checkpoint.NAME,'-n','auth','--ignore-not-found'])
