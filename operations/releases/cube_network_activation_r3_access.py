"""Fixed r3 authority projection, preserving the failed Job and activation state."""
import copy
import json
import time
import os
import tempfile
from pathlib import Path
from unified_bundle import canonical,digest,object_identity
from cube_network_activation_access import baseline,get,normalized_spec,NAMESPACE,POD,STATE

PROFILE='initial-cube-network-activation-r3-access'
DESCRIPTOR=Path(__file__).with_name('cube-network-activation-r3-access.json')
PRIOR_STATE='ssa-state-platform-root-initial-cube-network-activation-access'
FAILED_JOB='cube-network-agent-activation-1a166319-r2'
NEW_CODE='cube-network-agent-activation-code-1a166319-r3'
POLICY='issue://8iops/agent-gitops/845'


def descriptor():
    d=json.loads(DESCRIPTOR.read_text())
    expected=[('ValidatingAdmissionPolicy','cube-network-activation-release-boundary',None,'/spec'),
              ('ValidatingAdmissionPolicy','cube-egress-maintenance-release-boundary',None,'/spec/matchConditions'),
              ('Role','agent-runtime-exact-cube-network-activation',NAMESPACE,'/rules')]
    if d.get('profile')!=PROFILE or [(t['kind'],t['name'],t['namespace'],t['path']) for t in d['targets']]!=expected:
        raise ValueError('fixed r3 projection inventory differs')
    for t in d['targets']:
        obj=t['desired'];value=obj
        for key in t['path'].strip('/').split('/'):value=value[key]
        if obj['kind']!=t['kind'] or obj['metadata']['name']!=t['name'] or obj['metadata'].get('namespace')!=t['namespace'] or value!=t['after']:
            raise ValueError('r3 bundle and projected fields differ')
    role=d['targets'][2]
    stripped=copy.deepcopy(role['after'])
    for rule in stripped:
        if 'resourceNames' in rule:
            rule['resourceNames']=[n for n in rule['resourceNames'] if n not in {'cube-network-agent-activation-1a166319-r3',NEW_CODE}]
    if stripped!=role['before']:
        raise ValueError('r3 may append only its exact named Job and code ConfigMap permissions')
    return d


def desired_objects():return [copy.deepcopy(t['desired']) for t in descriptor()['targets']]


def field(live,t):
    if t['path']=='/spec':return normalized_spec(live)
    value=live
    for key in t['path'].strip('/').split('/'):value=value[key]
    return value


def dependency(executor):
    accepted=get(executor,'ConfigMap',PRIOR_STATE,NAMESPACE)
    state=json.loads(accepted['data']['accepted-state.json'])
    if state.get('appliedDigest')!=descriptor()['originalDigest'] or state.get('acceptedDigest')!=descriptor()['originalDigest']:
        raise ValueError('the reviewed original activation bootstrap must be accepted')
    original=json.loads(accepted['data']['initial-existing-activation.json'])
    intent=get(executor,'ConfigMap',STATE,NAMESPACE)
    b=json.loads(intent.get('data',{}).get('baseline','null'))
    if intent.get('data',{}).get('phase')!='pending' or b!=original['baseline'] or baseline(get(executor,'Pod',POD,NAMESPACE))!=b:
        raise ValueError('r3 requires the unchanged pending baseline and original Pod')
    failed=get(executor,'Job',FAILED_JOB,NAMESPACE)
    if failed.get('status',{}).get('active',0) or not any(c.get('type')=='Failed' and c.get('status')=='True' for c in failed.get('status',{}).get('conditions',[])):
        raise ValueError('the preserved original Job must be terminal failed')
    refs=state.get('objectRefs',[])
    binding=get(executor,'RoleBinding','agent-runtime-exact-cube-network-activation',NAMESPACE)
    old=next(x for x in refs if x['kind']=='RoleBinding' and x['name']==binding['metadata']['name'])
    if binding['metadata']['uid']!=old.get('uid') or binding.get('roleRef')!={'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':binding['metadata']['name']} or binding.get('subjects')!=[{'kind':'Group','name':'re8ch:release-executor:agent-runtime','apiGroup':'rbac.authorization.k8s.io'}]:
        raise ValueError('existing release binding differs')
    prior=get(executor,'ConfigMap','ssa-state-platform-root-initial-cube-network-activat-439ebd5c01',NAMESPACE)
    prior_state=json.loads(prior['data']['accepted-state.json'])
    if prior_state.get('appliedDigest')!=descriptor()['priorDigest'] or prior_state.get('acceptedDigest')!=descriptor()['priorDigest']:
        raise ValueError('r3 requires accepted r2 authority')
    return {'r2AcceptedUID':prior['metadata']['uid'],'r2AcceptedDigest':descriptor()['priorDigest'],'acceptedUID':accepted['metadata']['uid'],'intentUID':intent['metadata']['uid'],
            'intentDataDigest':digest(canonical(intent['data'])),'failedJobUID':failed['metadata']['uid'],
            'bindingUID':binding['metadata']['uid'],'bindingDigest':digest(canonical({'roleRef':binding['roleRef'],'subjects':binding['subjects']})),
            'baseline':b,'refs':prior_state['objectRefs']}


def binding(executor):
    dep=dependency(executor);targets=[]
    for t in descriptor()['targets']:
        live=get(executor,t['kind'],t['name'],t['namespace'])
        ref=next(x for x in dep['refs'] if x['kind']==t['kind'] and x['name']==t['name'] and x.get('namespace')==t['namespace'])
        if live['metadata']['uid']!=ref.get('uid') or field(live,t)!=t['before']:
            raise ValueError('r3 target differs from the accepted original authority')
        raw=live
        for k in t['path'].strip('/').split('/'):raw=raw[k]
        targets.append({'uid':live['metadata']['uid'],'resourceVersion':live['metadata']['resourceVersion'],'rawBefore':raw})
    return {'dependency':dep,'targets':targets,'descriptorDigest':digest(DESCRIPTOR.read_bytes())}


def verify_dependencies(executor):
    if dependency(executor)!=executor.activation_r3_binding['dependency']:
        raise ValueError('r3 preserved dependencies changed')


def patch(executor,t,proof,manager,dry_run):
    live=get(executor,t['kind'],t['name'],t['namespace'])
    if live['metadata']['uid']!=proof['uid'] or live['metadata']['resourceVersion']!=proof['resourceVersion'] or field(live,t)!=t['before']:
        raise ValueError('r3 target changed before its exact CAS')
    p=[{'op':'test','path':'/metadata/uid','value':proof['uid']},
       {'op':'test','path':'/metadata/resourceVersion','value':proof['resourceVersion']},
       {'op':'test','path':t['path'],'value':proof['rawBefore']},
       {'op':'replace','path':t['path'],'value':t['after']}]
    with tempfile.TemporaryDirectory(prefix='re8ch-activation-r3-') as directory:
        os.chmod(directory,0o700)
        path=Path(directory)/'patch.json';path.write_text(json.dumps(p));os.chmod(path,0o600)
        args=['kubectl','patch',t['kind'],t['name'],*(['-n',t['namespace']] if t['namespace'] else []),
              '--type=json','--field-manager='+manager,'--patch-file',str(path),'-o','json']
        if dry_run:args+=['--dry-run=server']
        result=json.loads(executor.command(args).stdout)
    if result['metadata']['uid']!=proof['uid'] or field(result,t)!=t['after']:
        raise ValueError('r3 exact projection was not read back')


def active_boundary(executor):
    probe={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':NEW_CODE,'namespace':NAMESPACE},'data':{'activate.py':'invalid-r3-program-must-be-denied'}}
    for _ in range(20):
        try:executor.command(['kubectl','create','--dry-run=server','--as=activation-boundary-probe','--as-group=re8ch:release-executor:agent-runtime','-f','-','-o','json'],json.dumps(probe),timeout=3)
        except Exception as error:
            text=str(error)
            if 'cube-network-activation-release-boundary' in text and descriptor()['probeMessage'] in text:return
        time.sleep(.2)
    raise ValueError('r3 exact admission is not proven active; original exemption retained')


def apply_slice(executor,objects,manager,dry_run):
    d=descriptor();targets=d['targets'];ids={object_identity(t['desired']) for t in targets}
    if dry_run:
        verify_dependencies(executor)
        for t,p in zip(targets,executor.activation_r3_binding['targets']):patch(executor,t,p,manager,True)
        return [o for o in objects if object_identity(o) not in ids]
    inventory=getattr(executor,'activation_audited_objects',None)
    if inventory is None or len(inventory)!=4 or any(object_identity(o) not in {object_identity(x) for x in inventory} or canonical(o)!=canonical(next(x for x in inventory if object_identity(x)==object_identity(o))) for o in objects):
        raise ValueError('r3 requires the same validated complete reconcile inventory')
    if not getattr(executor,'activation_r3_complete',False):
        verify_dependencies(executor)
        for index,(t,p) in enumerate(zip(targets,executor.activation_r3_binding['targets'])):
            patch(executor,t,p,manager,False)
            if index==0:active_boundary(executor)
        executor.activation_r3_complete=True
    for t,p in zip(targets,executor.activation_r3_binding['targets']):
        live=get(executor,t['kind'],t['name'],t['namespace'])
        if live['metadata']['uid']!=p['uid'] or field(live,t)!=t['after']:
            raise ValueError('r3 authority changed during reconciliation')
        next(x for x in inventory if object_identity(x)==object_identity(t['desired']))['metadata']['uid']=p['uid']
    return [o for o in objects if object_identity(o) not in ids]
