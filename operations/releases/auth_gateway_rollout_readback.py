"""Fixed GET-only Auth Gateway rollout and accepted-transition verification.

This observer never applies, patches, grants access or changes release state.
Executor outcome, workflow outcome and this Kubernetes observation stay distinct.
"""
from __future__ import annotations
import argparse
import copy
import json
import re
import time
from pathlib import Path
from ssa_executor import Executor, atomic_json, load_archive
from unified_bundle import canonical, digest, validate_schema
import auth_gateway_custody_handoff as custody
from auth_gateway_custody_handoff import require, container, JOURNAL, KEY

NAME='re8ch-auth-gateway'
RELEASE='auth-gateway-runtime'
REFERENCE='oci://ghcr.io/re8ch/service-backend-release/auth-gateway-runtime'
IMAGE=r'ghcr.io/re8ch/service-backend-auth-gateway@sha256:[a-f0-9]{64}'


def get(executor,kind,name):
    value=json.loads(executor.command(['kubectl','get',kind,name,'-n','auth','-o','json']).stdout)
    m=value.get('metadata',{})
    require(m.get('name')==name and m.get('namespace')=='auth' and m.get('uid') and m.get('resourceVersion'),
            'fixed readback object missing identity')
    return value


def target(executor):
    value=get(executor,'deployment',NAME)
    require(value.get('apiVersion')=='apps/v1' and value.get('kind')=='Deployment','fixed Deployment required')
    m=value['metadata'];c=container(value)
    require(type(m.get('generation')) is int and m['generation']>0,'generation required')
    n=value['spec'].get('replicas',1)
    require(type(n) is int and n>=0,'invalid replica intent')
    return value,{'replicas':n,'observedGeneration':value.get('status',{}).get('observedGeneration'),'uid':m['uid'],'resourceVersion':m['resourceVersion'],'generation':m['generation'],
                  'image':c['image'],'specSha256':digest(canonical(value['spec'])),'statusSha256':digest(canonical(value.get('status',{})))}


def desired(objects):
    require(len(objects)==1 and objects[0].get('apiVersion')=='apps/v1' and objects[0].get('kind')=='Deployment' and
            objects[0]['metadata'].get('name')==NAME and objects[0]['metadata'].get('namespace')=='auth','fixed signed inventory required')
    value=objects[0];image=container(value)['image'];n=value['spec'].get('replicas',1)
    require(isinstance(image,str) and re.fullmatch(IMAGE,image) and type(n) is int and n>=0,'immutable image/replicas required')
    return image,n


def signed_spec_equal(value, signed):
    observed=copy.deepcopy(value['spec'])
    actual=observed['template']['spec'];declared=signed['spec']['template']['spec']
    require(type(actual.get('hostNetwork',False)) is bool and actual.get('hostNetwork',False) is False and
            type(declared.get('hostNetwork',False)) is bool and declared.get('hostNetwork',False) is False,
            'signed readback requires PodSpec hostNetwork boolean false')
    if 'hostNetwork' in declared and 'hostNetwork' not in actual:actual['hostNetwork']=False
    require(custody.declared_equal(observed,signed['spec']),'live spec differs from signed declared intent')


def converged(value,image,n,uid,min_generation):
    m=value['metadata'];s=value.get('status',{});spec=value['spec']
    require(m['uid']==uid,'Deployment was replaced')
    require(type(m.get('generation')) is int and m['generation']>=min_generation,'generation regressed')
    require(container(value)['image']==image and spec.get('replicas',1)==n,'approved image or replica intent differs')
    counts={k:s.get(k,0) for k in ('replicas','updatedReplicas','readyReplicas','availableReplicas','unavailableReplicas')}
    require(all(type(x) is int and x>=0 for x in counts.values()),'invalid rollout counters')
    require(type(s.get('observedGeneration',0)) is int,'invalid observed generation')
    return (s.get('observedGeneration',0)==m['generation'] and counts['replicas']==counts['updatedReplicas']==n and
            counts['readyReplicas']>=n and counts['availableReplicas']>=n and counts['unavailableReplicas']==0 and
            (n==0 or any(c.get('type')=='Available' and c.get('status')=='True' for c in s.get('conditions',[]))) and
            not any(c.get('type')=='Progressing' and c.get('status')=='False' for c in s.get('conditions',[])))


def checkpoint(cm):
    require(cm.get('kind')=='ConfigMap' and cm['metadata'].get('name')==JOURNAL and cm['metadata'].get('namespace')=='auth',
            'fixed accepted ConfigMap required')
    state=json.loads(cm.get('data',{}).get('accepted-state.json','null'))
    result=json.loads(cm.get('data',{}).get('last-result.json','null'))
    try:
        validate_schema(state,'release-accepted-state.schema.json');validate_schema(result,'release-operation-result.schema.json')
    except Exception:
        raise ValueError('invalid executor checkpoint schema') from None
    refs=state.get('objectRefs')
    base={'apiVersion':'apps/v1','kind':'Deployment','name':NAME,'namespace':'auth'}
    require(isinstance(refs,list) and len(refs)==1 and isinstance(refs[0],dict) and
            {k:v for k,v in refs[0].items() if k!='uid'}==base and
            ('uid' not in refs[0] or (isinstance(refs[0]['uid'],str) and bool(refs[0]['uid']))),
            'executor checkpoint object identity differs')
    require(state['releaseId']==result['releaseId']==RELEASE and state.get('blocked') is False and state.get('clusterRef')=='re8ch' and
            state.get('inventory')==['apps/Deployment/auth/'+NAME] and
            state.get('bundleReference')==REFERENCE and type(state.get('sequence')) is int and state['sequence']>0 and
            state.get('appliedDigest')==state.get('healthyDigest')==result.get('approvedDigest')==result.get('observedDigest') and
            state.get('lastOperationId')==result.get('operationId') and state.get('requestDigest')==result.get('requestDigest') and
            state.get('inventoryDigest')==result.get('inventoryDigest') and result.get('outcome')=='healthy' and
            result.get('health',{}).get('status')=='healthy','executor checkpoint is not an exact healthy accepted release')
    return state,result


def written(executor,before,objects,result,cm,*,timeout=300,clock=time.monotonic,sleep=time.sleep):
    state,accepted=checkpoint(cm)
    require(result==accepted,'executor result differs from persisted checkpoint')
    require(state['objectRefs'][0].get('uid',before['uid'])==before['uid'],'executor checkpoint target UID differs')
    image,n=desired(objects)
    deadline=clock()+timeout
    while True:
        value,_=target(executor)
        signed_spec_equal(value,objects[0])
        if converged(value,image,n,before['uid'],before['generation']):
            return {'deployment':'auth/'+NAME,'image':image,'rollout':'available','verification':'fixed-get-readback',
                    'uidSha256':digest(before['uid'].encode()),'generation':value['metadata']['generation'],
                    'observedGeneration':value['status']['observedGeneration'],'requiredReplicas':n,
                    'executorOutcome':result['outcome'],'operationId':result['operationId'],'approvedDigest':state['appliedDigest'],'observedDigest':result['observedDigest']}
        require(clock()<deadline,'GET rollout convergence timed out')
        sleep(min(5,max(0,deadline-clock())))


def accepted_plan(executor):
    cm=get(executor,'configmap',JOURNAL);state,result=checkpoint(cm)
    journal=json.loads(cm.get('data',{}).get(KEY,'null'))
    require(isinstance(journal,dict) and journal.get('phase')=='released' and journal.get('outcome')=='confirmed' and
            journal.get('pending') is None,'accepted transition retirement proof incomplete')
    identity=journal['identity'];image=identity.get('targetImage','')
    require(set(identity)=={'object','uid','beforeHash','otherOwnersHash','policyHash','sourceRevision','bundleDigest','targetImage','journalUID'} and
            all(isinstance(identity.get(k),str) and re.fullmatch('sha256:[a-f0-9]{64}',identity[k])
                for k in ('beforeHash','otherOwnersHash','policyHash','bundleDigest')), 'retirement identity is incomplete')
    require(identity.get('object')=='apps/Deployment/auth/'+NAME and identity.get('journalUID')==cm['metadata']['uid'] and
            identity.get('bundleDigest')==state['appliedDigest'] and identity.get('policyHash')==digest(canonical(custody.policy())) and isinstance(identity.get('sourceRevision'),str) and
            re.fullmatch('[a-f0-9]{40}',identity['sourceRevision']) and re.fullmatch(IMAGE,image),'accepted transition binding differs')
    require(state['objectRefs'][0].get('uid',identity['uid'])==identity['uid'],'executor checkpoint target UID differs')
    value,t=target(executor);n=value['spec'].get('replicas',1)
    require(converged(value,image,n,identity['uid'],t['generation']),'accepted Deployment is not fully converged')
    return {'profile':'auth-accepted-retirement-get/v1','reference':REFERENCE,'digest':state['appliedDigest'],
            'payloadDigest':state['payloadDigest'],'observedDigest':result['observedDigest'],'inventoryDigest':state['inventoryDigest'],'sourceRevision':identity['sourceRevision'],'sequence':state['sequence'],
            'operationId':result['operationId'],'cmUID':cm['metadata']['uid'],'cmRV':cm['metadata']['resourceVersion'],
            'checkpointSha256':digest(canonical({'state':state,'result':result,'journal':journal})),'target':t}


def verify_accepted(executor,plan,bundle,metadata,signature):
    require(metadata.get('payloadDigest')==plan['payloadDigest']==digest(bundle.read_bytes()) and
            metadata.get('inventoryDigest')==plan['inventoryDigest'],'accepted payload differs')
    require(isinstance(signature,list) and signature and all(
        s.get('critical',{}).get('image',{}).get('docker-manifest-digest')==plan['digest'] and
        s.get('critical',{}).get('identity',{}).get('docker-reference')==REFERENCE.removeprefix('oci://') and
        s.get('critical',{}).get('type')=='cosign container image signature' for s in signature),
        'successful native signature output does not bind accepted digest')
    _,objects=load_archive(bundle);image,n=desired(objects)
    require(image==plan['target']['image'] and n==plan['target']['replicas'],'accepted signed image or replicas differ')
    current=accepted_plan(executor)
    require(current==plan,'accepted checkpoint or target changed during verification')
    value,t=target(executor)
    require(t==plan['target'],'accepted target changed during signed intent verification')
    signed_spec_equal(value,objects[0])
    return {'verification':'accepted-retirement-get-only','workflowMode':'verify_accepted','readOnly':True,
            'deployment':'auth/'+NAME,'image':image,'rollout':'available','approvedDigest':plan['digest'],'observedDigest':plan['observedDigest'],
            'payloadDigest':plan['payloadDigest'],'acceptedSourceRevision':plan['sourceRevision'],'sourceEvidence':'accepted-retirement-journal','sequence':plan['sequence'],
            'operationId':plan['operationId'],'generation':plan['target']['generation'],
            'observedGeneration':plan['target']['observedGeneration'],'requiredReplicas':plan['target']['replicas'],
            'uidSha256':digest(plan['target']['uid'].encode()),'canonicalDnsMigrationComplete':False,
            'businessVerified':False}


def main():
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest='command',required=True)
    capture=sub.add_parser('capture-target');capture.add_argument('--output',type=Path,required=True)
    w=sub.add_parser('written')
    for k in ('before','objects','result','configmap','output'):w.add_argument('--'+k,type=Path,required=True)
    a=sub.add_parser('accepted-plan');a.add_argument('--output',type=Path,required=True)
    v=sub.add_parser('verify-accepted')
    for k in ('plan','bundle','metadata','signature','output'):v.add_argument('--'+k,type=Path,required=True)
    args=p.parse_args();e=Executor()
    if args.command=='capture-target':_,output=target(e)
    elif args.command=='accepted-plan':output=accepted_plan(e)
    elif args.command=='written':output=written(e,json.loads(args.before.read_text()),json.loads(args.objects.read_text()),
        json.loads(args.result.read_text()),json.loads(args.configmap.read_text()))
    else:output=verify_accepted(e,json.loads(args.plan.read_text()),args.bundle,json.loads(args.metadata.read_text()),json.loads(args.signature.read_text()))
    atomic_json(args.output,output)

if __name__=='__main__':main()
