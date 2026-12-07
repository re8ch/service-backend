"""One fixed workload activation bootstrap; no Pod mutation is performed here."""
import copy
import hashlib
import json
import time
from pathlib import Path
from unified_bundle import canonical,digest

PROFILE='initial-cube-network-activation-access'
NAMESPACE='cube-trial'
POD='cube-recovery-node-27fls'
POLICY='cube-egress-maintenance-release-boundary'
STATE='agent-runtime-cube-network-activation-state'
OLD='ghcr.io/woomou/cubesandbox-network-agent@sha256:9d73285e757cd92d04803914e36b65acce1e207c43532e18ed9bd7253207e3e4'
ROOT=Path(__file__).resolve().parents[2]
LEGACY=ROOT/'operations/releases/cube-network-activation-legacy-policy.json'


def get(executor,kind,name,namespace=None):
    result=json.loads(executor.command(['kubectl','get',kind,name,*(['-n',namespace] if namespace else []),'-o','json']).stdout)
    meta=result.get('metadata',{})
    if result.get('kind')!=kind or meta.get('name')!=name or meta.get('namespace')!=namespace or not meta.get('uid'):
        raise ValueError('fixed activation dependency identity is missing')
    return result


def normalized_spec(value):
    spec=copy.deepcopy(value['spec']);constraints=spec.get('matchConstraints',{})
    if constraints.get('matchPolicy')=='Equivalent':constraints.pop('matchPolicy')
    for key in ('namespaceSelector','objectSelector'):
        if constraints.get(key)=={}:constraints.pop(key)
    for rule in constraints.get('resourceRules',[]):
        if rule.get('scope')=='*':rule.pop('scope')
    return spec


def baseline(pod):
    m,s=pod['metadata'],pod['spec']
    if (m.get('namespace')!=NAMESPACE or m.get('name')!=POD or not m.get('uid') or s.get('nodeName')!='r640' or s.get('hostNetwork',False) or m.get('deletionTimestamp')):
        raise ValueError('activation requires the original reviewed node Pod')
    owners=[x for x in m.get('ownerReferences',[]) if x.get('controller')]
    if len(owners)!=1 or owners[0].get('kind')!='DaemonSet' or owners[0].get('name')!='cube-recovery-node' or not owners[0].get('uid'):
        raise ValueError('activation requires the original DaemonSet owner')
    containers={x['name']:x for x in s['containers']}
    statuses={x['name']:x for x in pod.get('status',{}).get('containerStatuses',[])}
    cubelet=statuses.get('cubelet',{});network=statuses.get('network-agent',{})
    if (containers.get('network-agent',{}).get('image')!=OLD or not cubelet.get('ready')
        or not cubelet.get('containerID') or type(cubelet.get('restartCount')) is not int
        or not containers.get('cubelet',{}).get('image') or not network.get('containerID') or network.get('imageID')!=OLD):
        raise ValueError('activation baseline requires the old network image and healthy Cubelet')
    return {'podUID':m['uid'],'ownerUID':owners[0]['uid'],'cubeletID':cubelet['containerID'],
            'cubeletRestarts':cubelet['restartCount'],'cubeletImage':containers['cubelet']['image'],'networkContainerID':network['containerID'],
            'podSpecSHA256':hashlib.sha256(canonical(s)).hexdigest()}


def require_unused_state(executor):
    current=executor.command(['kubectl','get','configmap',STATE,'-n',NAMESPACE,'--ignore-not-found','-o','json']).stdout
    if current.strip():raise ValueError('activation intent already exists; never adopt or reset')


def binding(executor):
    require_unused_state(executor)
    pod=get(executor,'Pod',POD,NAMESPACE)
    policy=get(executor,'ValidatingAdmissionPolicy',POLICY)
    policy_binding=get(executor,'ValidatingAdmissionPolicyBinding',POLICY)
    if policy_binding['spec']!={'policyName':POLICY,'validationActions':['Deny']}:
        raise ValueError('legacy boundary must retain its exact active Deny binding')
    if normalized_spec(policy)!=json.loads(LEGACY.read_text())['spec']:
        raise ValueError('legacy admission boundary differs from the reviewed original')
    return {'baseline':baseline(pod),'policyBinding':{'uid':policy_binding['metadata']['uid'],'resourceVersion':policy_binding['metadata']['resourceVersion'],'specDigest':digest(canonical(policy_binding['spec']))},'policy':{'uid':policy['metadata']['uid'],
            'resourceVersion':policy['metadata']['resourceVersion'],'specDigest':digest(canonical(policy['spec']))}}


def require_active_boundary(executor):
    # Do not relax the legacy policy until the new policy is observed in the
    # API server's admission path, rather than merely present in storage.
    probe={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'cube-network-agent-activation-code-1a166319','namespace':NAMESPACE},'data':{'activate.py':'admission-probe-must-be-rejected'}}
    deadline=time.monotonic()+8
    for _ in range(20):
        try:
            executor.command(['kubectl','create','--dry-run=server','--as=activation-boundary-probe',
                '--as-group=re8ch:release-executor:agent-runtime','-f','-','-o','json'],json.dumps(probe),timeout=3)
        except Exception as error:
            message=str(error)
            if 'cube-network-activation-release-boundary' in message and 'activation code is the reviewed immutable program' in message:
                return
        if time.monotonic()>=deadline:break
        time.sleep(.2)
    raise ValueError('new admission boundary is not proven active; legacy boundary retained')


def apply_boundary(executor,objects,dry_run,field_manager):
    proof=executor.activation_binding
    require_unused_state(executor)
    if baseline(get(executor,'Pod',POD,NAMESPACE))!=proof['baseline']:
        raise ValueError('activation baseline changed before bootstrap')
    live=get(executor,'ValidatingAdmissionPolicy',POLICY)
    meta=live['metadata'];expected=proof['policy']
    if meta['uid']!=expected['uid'] or meta['resourceVersion']!=expected['resourceVersion'] or digest(canonical(live['spec']))!=expected['specDigest']:
        raise ValueError('legacy admission boundary changed before bootstrap')
    old_binding=get(executor,'ValidatingAdmissionPolicyBinding',POLICY);expected_binding=proof['policyBinding']
    if old_binding['metadata']['uid']!=expected_binding['uid'] or old_binding['metadata']['resourceVersion']!=expected_binding['resourceVersion'] or digest(canonical(old_binding['spec']))!=expected_binding['specDigest']:
        raise ValueError('legacy Deny binding changed before bootstrap')
    desired=next(d for d in objects if d['kind']=='ValidatingAdmissionPolicy' and d['metadata']['name']==POLICY)
    patch=[{'op':'test','path':'/metadata/uid','value':meta['uid']},
           {'op':'test','path':'/metadata/resourceVersion','value':meta['resourceVersion']},
           {'op':'test','path':'/spec/matchConditions','value':live['spec']['matchConditions']},
           {'op':'replace','path':'/spec/matchConditions','value':desired['spec']['matchConditions']}]
    boundary=[d for d in objects if d['kind'] in {'ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding'} and d['metadata']['name']=='cube-network-activation-release-boundary']
    if len(boundary)!=2:raise ValueError('independent replacement admission boundary required')
    if not dry_run:
        from ssa_executor import Executor as SharedExecutor
        SharedExecutor.apply(executor,boundary,field_manager,False,force_objects=set(),require_existing=False)
        require_active_boundary(executor)
    args=['kubectl','patch','validatingadmissionpolicy',POLICY,'--type=json','--field-manager='+field_manager,'-p',json.dumps(patch),'-o','json']
    if dry_run:args+=['--dry-run=server']
    result=json.loads(executor.command(args).stdout)
    if result['metadata']['uid']!=meta['uid'] or normalized_spec(result)!=desired['spec']:
        raise ValueError('exact admission boundary transition was not proven')
    return [d for d in objects if not (d['kind']=='ValidatingAdmissionPolicy' and d['metadata']['name']==POLICY) and (dry_run or d not in boundary)]


def apply_reconcile_slice(executor,objects,field_manager):
    # Shared reconcile dispatches one identity at a time. The boundary transition
    # needs the complete inventory from this same validated, audited operation.
    from unified_bundle import object_identity
    inventory=getattr(executor,'activation_audited_objects',None)
    if inventory is None:
        # Direct batch callers remain supported, but a singleton cannot invent
        # the missing policy or borrow an earlier operation's desired objects.
        inventory=objects
    expected={object_identity(d):d for d in inventory}
    if len(expected)!=11 or any(object_identity(d) not in expected or canonical(d)!=canonical(expected[object_identity(d)]) for d in objects):
        raise ValueError('activation reconcile slice lacks its exact validated full inventory')
    names={POLICY,'cube-network-activation-release-boundary'}
    boundary=[d for d in inventory if d['kind'] in {'ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding'} and d['metadata']['name'] in names]
    if len(boundary)!=3:
        raise ValueError('activation reconcile requires all three fixed boundary identities')
    if not getattr(executor,'activation_boundary_complete',False):
        apply_boundary(executor,inventory,False,field_manager)
        executor.activation_boundary_refs={object_identity(d):get(executor,d['kind'],d['metadata']['name'])['metadata']['uid'] for d in boundary}
        for desired in boundary:
            desired['metadata']['uid']=executor.activation_boundary_refs[object_identity(desired)]
        executor.activation_boundary_complete=True
    refs=executor.activation_boundary_refs
    for desired in boundary:
        live=get(executor,desired['kind'],desired['metadata']['name'])
        if live['metadata']['uid']!=refs[object_identity(desired)] or (normalized_spec(live) if desired['kind']=='ValidatingAdmissionPolicy' else live['spec'])!=desired['spec']:
            raise ValueError('activation boundary changed during singleton reconciliation')
    return [d for d in objects if object_identity(d) not in refs]


def initialize_state(executor):
    state=get(executor,'ConfigMap',STATE,NAMESPACE)
    if state.get('data') or state.get('binaryData'):
        raise ValueError('activation intent state must start empty, never reset')
    m=state['metadata'];data={'baseline':json.dumps(executor.activation_binding['baseline'],sort_keys=True,separators=(',',':')),'phase':'pending'}
    patch=[{'op':'test','path':'/metadata/uid','value':m['uid']},{'op':'test','path':'/metadata/resourceVersion','value':m['resourceVersion']},{'op':'add','path':'/data','value':data}]
    result=json.loads(executor.command(['kubectl','patch','configmap',STATE,'-n',NAMESPACE,'--type=json','--field-manager=re8ch-release/platform-root-'+PROFILE,'-p',json.dumps(patch),'-o','json']).stdout)
    if result['metadata']['uid']!=m['uid'] or result.get('data')!=data:
        raise ValueError('activation baseline was not durably initialized')
    executor.activation_state_uid=m['uid']


def verify(executor):
    if baseline(get(executor,'Pod',POD,NAMESPACE))!=executor.activation_binding['baseline']:
        raise ValueError('original Pod identity or specification changed')
    live=get(executor,'ValidatingAdmissionPolicy',POLICY)
    if live['metadata']['uid']!=executor.activation_binding['policy']['uid']:
        raise ValueError('legacy boundary was replaced')
    old_binding=get(executor,'ValidatingAdmissionPolicyBinding',POLICY);expected=executor.activation_binding['policyBinding']
    if old_binding['metadata']['uid']!=expected['uid'] or digest(canonical(old_binding['spec']))!=expected['specDigest']:
        raise ValueError('legacy Deny binding was replaced or changed')
    state=get(executor,'ConfigMap',STATE,NAMESPACE)
    if (state['metadata']['uid']!=executor.activation_state_uid or state.get('data')!={'baseline':json.dumps(executor.activation_binding['baseline'],sort_keys=True,separators=(',',':')),'phase':'pending'}):
        raise ValueError('durable activation baseline changed')
