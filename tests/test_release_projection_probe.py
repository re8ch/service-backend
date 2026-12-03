import copy
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys
import urllib.error

import pytest
import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/api-conformance'))
import release_projection_probe as probe
import release_projection_controller as controller

NOW=dt.datetime(2026,1,4,tzinfo=dt.timezone.utc)
D='sha256:'+'a'*64


def run():
    return {'metadata':{'name':'release-projection-proof-123','uid':'run-uid-123','creationTimestamp':NOW.isoformat()},
            'spec':{'mode':'probe','targetRef':'release-projection','trigger':'manual','commit':'a'*40,
                    'imageDigest':probe.IMAGE.rsplit('@',1)[1],
                    'releaseProjection':{'transactionDigest':D,'attemptId':'attempt_'+'b'*64,
                                        'artifactDigest':D,'payloadDigest':D,'clusterBindingDigest':D}}}


def fetch(resource,name):
    if resource=='secrets':raise urllib.error.HTTPError('https://kubernetes.invalid',403,'Forbidden',{},None)
    if name==probe.CONFIGMAP:return {'metadata':{'name':name,'namespace':probe.NAMESPACE},'data':{'authority':'flux-system-policy-boundary'}}
    state={'releaseId':probe.RELEASE,'clusterRef':'re8ch','appliedDigest':D,'healthyDigest':D,'payloadDigest':D,'blocked':False}
    return {'metadata':{'name':name,'namespace':probe.NAMESPACE},'data':{'accepted-state.json':json.dumps(state)}}


def test_real_consumer_reads_acceptance_then_requires_denied_secret_request():
    expected=probe.request(run())
    calls=[]
    def observed(resource,name):calls.append((resource,name));return fetch(resource,name)
    proof=probe.consume(expected,observed,lambda:NOW.isoformat())
    assert calls==[('configmaps',probe.CONFIGMAP),('configmaps',probe.STATE),('secrets','release-projection-negative-probe')]
    assert proof['runUid']=='run-uid-123' and proof['transactionDigest']==D and proof['denialPassed']
    assert proof['payloadDigest']==D


@pytest.mark.parametrize('status',[200,401,404,500])
def test_negative_probe_requires_exact_forbidden_response(status):
    def wrong(resource,name):
        if resource!='secrets':return fetch(resource,name)
        if status==200:return {'data':{'sensitive':'never-serialized'}}
        raise urllib.error.HTTPError('https://kubernetes.invalid',status,'error',{},None)
    with pytest.raises(ValueError):probe.consume(probe.request(run()),wrong,lambda:NOW.isoformat())


@pytest.mark.parametrize('fault',['artifact','payload','authority','blocked'])
def test_probe_rejects_wrong_release_content(fault):
    def wrong(resource,name):
        value=fetch(resource,name)
        if name==probe.CONFIGMAP and fault=='authority':value['data']['authority']='unexpected'
        if name==probe.STATE:
            state=json.loads(value['data']['accepted-state.json'])
            if fault=='artifact':state['appliedDigest']='sha256:'+'c'*64
            if fault=='payload':state['payloadDigest']='sha256:'+'c'*64
            if fault=='blocked':state['blocked']=True
            value['data']['accepted-state.json']=json.dumps(state)
        return value
    with pytest.raises(ValueError):probe.consume(probe.request(run()),wrong,lambda:NOW.isoformat())


def test_existing_controller_creates_fixed_suspended_job_and_api_only_policy():
    calls=[];patches=[]
    def kube(method,path,body=None,*args):
        calls.append((method,path,body))
        return {'metadata':{'uid':'fresh-job-uid'}}
    controller.submit(run(),kube,lambda *args:patches.append(args))
    job=calls[0][2];pod=job['spec']['template']['spec']
    assert job['spec']['suspend'] is True and job['spec']['backoffLimit']==0 and job['spec']['activeDeadlineSeconds']==90
    assert pod['serviceAccountName']==probe.SERVICE_ACCOUNT and pod['containers'][0]['image']==probe.IMAGE
    assert len(calls)==3 and calls[1][2]['spec']['egress'][0]['toEntities']==['kube-apiserver']
    assert calls[2][2]=={'spec':{'suspend':False}}
    assert patches[0][2]['phase']=='Starting' and patches[-1][2]['jobUid']=='fresh-job-uid'


def test_consumer_bootstrap_has_only_two_exact_get_permissions():
    docs=list(yaml.safe_load_all((ROOT/'operations/releases/platform-root-seed/release-projection-consumer-bootstrap.yaml').read_text()))
    assert {d['kind'] for d in docs}=={'ServiceAccount','Role','RoleBinding'}
    role=next(d for d in docs if d['kind']=='Role')
    assert role['rules']==[{'apiGroups':[''],'resources':['configmaps'],'resourceNames':[probe.CONFIGMAP,probe.STATE],'verbs':['get']}]
    assert all(d['metadata']['namespace']==probe.NAMESPACE for d in docs)


def test_collect_requires_exact_job_owned_pod_and_original_proof_timestamp():
    value=run();expected=probe.request(value)
    proof=probe.consume(expected,fetch,lambda:NOW.isoformat())
    proof.update(status='passed',startedAt=NOW.isoformat())
    job={'metadata':{'uid':'fresh-job-uid'}}
    pod={'metadata':{'ownerReferences':[{'kind':'Job','uid':'fresh-job-uid'}]},
         'status':{'containerStatuses':[{'name':'runner','state':{'terminated':{'exitCode':0,'message':json.dumps(proof)}}}]}}
    updates=[]
    controller.collect(value,job,lambda *args:{'items':[pod]},lambda *args:updates.append(args))
    assert updates[-1][2]['phase']=='Succeeded' and updates[-1][2]['releaseProjectionProof']['runUid']==expected['runUid']
    pod['metadata']['ownerReferences'][0]['uid']='stale-job-uid'
    controller.collect(value,job,lambda *args:{'items':[pod]},lambda *args:updates.append(args))
    assert updates[-1][2]['phase']=='Failed'
