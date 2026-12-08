"""One exact metadata-read Role expansion; no generic RBAC or Secret writer."""
import copy
import json
from pathlib import Path
import re
from ssa_executor import atomic_json,Executor as SharedExecutor
from unified_bundle import canonical,digest,object_identity

PROFILE='initial-agent-runtime-metadata-read'
NAMESPACE='re8ch-default'
NAME='tenant-api-agent-runtime-read'
STATE='ssa-state-platform-root-'+PROFILE
MANAGER='re8ch-release/platform-root-'+PROFILE
POLICY='issue://re8ch/service-backend/4497'
ROLE_ID='rbac.authorization.k8s.io/Role/'+NAMESPACE+'/'+NAME
STATE_ID='core/ConfigMap/'+NAMESPACE+'/'+STATE
DESCRIPTOR=Path(__file__).with_name('agent-runtime-metadata-read.json')


def require(value,message):
    if not value:raise ValueError(message)


def policy():
    p=json.loads(DESCRIPTOR.read_text())
    old=[{'apiGroups':['tenancy.re8ch.com'],'resources':['tenantserviceinstances'],
          'resourceNames':['centurion-aurora','centurion-eclipse'],'verbs':['get']}]
    require(p.get('schemaVersion')==1 and p.get('profile')==PROFILE and p.get('namespace')==NAMESPACE
            and p.get('roleName')==NAME and p.get('bindingName')==NAME and p.get('oldRules')==old
            and p.get('serviceAccount')=={'name':'tenant-api','namespace':'tenant-infrastructure'},'fixed runtime-read descriptor differs')
    rules=p.get('newRules');require(isinstance(rules,list) and len(rules)==1,'fixed named metadata rule required')
    names=rules[0].get('resourceNames',[])
    require(len(names)==50 and names==sorted(set(names)) and all(re.fullmatch('centurion-[a-z]+',n) for n in names)
            and {'centurion-aurora','centurion-eclipse'}<=set(names)
            and rules==[{**old[0],'resourceNames':names}]
            and digest(canonical(names))==p.get('rosterNamesDigest'),'exact fifty-name get-only rule required')
    require(all(re.fullmatch('sha256:[a-f0-9]{64}',p.get(k,'')) for k in ('roleUIDDigest','roleResourceVersionDigest')),'fixed role identity commitments required')
    return p


def desired_object():
    return {'apiVersion':'rbac.authorization.k8s.io/v1','kind':'Role',
            'metadata':{'name':NAME,'namespace':NAMESPACE},'rules':policy()['newRules']}


def journal_object():
    return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':STATE,'namespace':NAMESPACE,
            'labels':{'delivery.re8ch.com/state':'accepted','delivery.re8ch.com/authority-domain':'platform-root'}},
            'data':{'descriptor-digest':digest(DESCRIPTOR.read_bytes()),'executor-digest':digest(Path(__file__).read_bytes())}}


def command(executor,argv,stdin=None):
    require(getattr(executor.command,'__func__',None) is SharedExecutor.command,'shared guarded command path required')
    failed=False
    try:result=executor.command(argv,stdin)
    except Exception:failed=True
    if failed:raise ValueError('bounded runtime-read API operation failed; inspect the durable outcome')
    return result


def read(executor,kind,name,missing=False):
    argv=['kubectl','get',kind,name,'-n',NAMESPACE,'-o','json']
    if missing:argv+=['--ignore-not-found']
    result=command(executor,argv)
    if missing and not result.stdout.strip():return None
    failed=False
    try:value=json.loads(result.stdout)
    except Exception:failed=True
    if failed:raise ValueError('runtime-read API metadata is invalid')
    expected={'role':'Role','rolebinding':'RoleBinding','configmap':'ConfigMap'}[kind]
    m=value.get('metadata',{})
    require(value.get('kind')==expected and m.get('name')==name and m.get('namespace')==NAMESPACE
            and m.get('uid') and m.get('resourceVersion'),'fixed runtime-read object missing or replaced')
    return value


def preserved(role):
    value=copy.deepcopy(role);value.pop('rules',None)
    for k in ('resourceVersion','managedFields','generation'):value['metadata'].pop(k,None)
    return digest(canonical(value))


def binding(executor):
    value=read(executor,'rolebinding',NAME);p=policy()
    require(value.get('apiVersion')=='rbac.authorization.k8s.io/v1'
            and value.get('roleRef')=={'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':NAME}
            and value.get('subjects')==[{'kind':'ServiceAccount',**p['serviceAccount']}],
            'existing runtime-read RoleBinding identity differs')
    # Include UID/RV and all fields: the binding is read-only throughout.
    return digest(canonical(value))


def role(executor,new=False):
    value=read(executor,'role',NAME);p=policy();m=value['metadata']
    require(value.get('apiVersion')=='rbac.authorization.k8s.io/v1'
            and digest(m['uid'].encode())==p['roleUIDDigest'] and not value.get('aggregationRule')
            and value.get('rules')==p['newRules' if new else 'oldRules'],
            'existing Role identity or exact rules differ')
    if not new:require(digest(m['resourceVersion'].encode())==p['roleResourceVersionDigest'],'original Role resourceVersion changed')
    return value


def journal(executor):
    value=read(executor,'configmap',STATE,missing=True)
    if value is None:return None,None
    require(value.get('data',{}).get('descriptor-digest')==digest(DESCRIPTOR.read_bytes())
            and value.get('data',{}).get('executor-digest')==digest(Path(__file__).read_bytes())
            and set(value.get('data',{}))=={'descriptor-digest','executor-digest','projection.json'}
            and not value.get('binaryData'),'runtime-read journal descriptor differs')
    failed=False
    try:record=json.loads(value['data']['projection.json'])
    except Exception:failed=True
    if failed:raise ValueError('runtime-read journal is invalid')
    require(record.get('phase') in {'prepared','completed'} and isinstance(record.get('plan'),dict),
            'runtime-read durable outcome is unknown')
    return value,record


def inspect(executor,proof):
    value=role(executor,new=True)
    require(preserved(value)==proof['preservedRoleDigest'] and binding(executor)==proof['roleBindingDigest'],
            'unrelated Role or RoleBinding state changed')
    return value


def prepare(executor,base,revision):
    require(base.get('profile')==PROFILE and set(base.get('inventory',[]))=={ROLE_ID,STATE_ID}
            and base.get('approvalRef')==POLICY and base.get('sourceRevision')==revision,
            'fixed runtime-read profile admission required')
    j,record=journal(executor)
    if j:
        old=record['plan']
        require(all(old.get(k)==v for k,v in base.items()) and old.get('planHash')==digest(canonical({k:v for k,v in old.items() if k!='planHash'})),
                'runtime-read journal belongs to another admitted plan')
        inspect(executor,old['runtimeMetadataRead'])
        return old
    value=role(executor);p=policy()
    proof={'descriptorDigest':digest(DESCRIPTOR.read_bytes()),'roleUIDDigest':p['roleUIDDigest'],
           'oldResourceVersionDigest':p['roleResourceVersionDigest'],
           'oldRulesDigest':digest(canonical(p['oldRules'])),'newRulesDigest':digest(canonical(p['newRules'])),
           'preservedRoleDigest':preserved(value),'roleBindingDigest':binding(executor)}
    body={**base,'runtimeMetadataRead':proof}
    return {**body,'planHash':digest(canonical(body))}


def execute(executor,plan,contract,root):
    require(plan.get('planHash')==digest(canonical({k:v for k,v in plan.items() if k!='planHash'}))
            and plan.get('profile')==PROFILE and plan.get('approvalRef')==POLICY
            and set(plan.get('inventory',[]))=={ROLE_ID,STATE_ID}
            and contract['spec']['authorization']['fieldManager']==MANAGER
            and not contract['spec']['authorization']['forceConflictObjects'],
            'fixed unforced runtime-read plan required')
    proof=plan['runtimeMetadataRead'];require(proof['descriptorDigest']==digest(DESCRIPTOR.read_bytes()),'runtime-read source descriptor changed')
    j,record=journal(executor);mutated=j is None
    if j:
        require(record['plan']==plan,'runtime-read durable plan differs')
        value=inspect(executor,proof) # Prepared+old/unknown never repeats a write.
    else:
        require(not (root/'in-flight.json').exists(),'unknown local runtime-read outcome; inspect only')
        value=role(executor)
        require(preserved(value)==proof['preservedRoleDigest'] and binding(executor)==proof['roleBindingDigest'],
                'runtime-read dependencies changed before mutation')
        p=policy();patch=[{'op':'test','path':'/metadata/uid','value':value['metadata']['uid']},
          {'op':'test','path':'/metadata/resourceVersion','value':value['metadata']['resourceVersion']},
          {'op':'test','path':'/rules','value':p['oldRules']},{'op':'replace','path':'/rules','value':p['newRules']}]
        path=root/'runtime-read-patch.json';atomic_json(path,patch)
        argv=['kubectl','patch','role',NAME,'-n',NAMESPACE,'--type=json','--field-manager='+MANAGER,'--patch-file',str(path),'-o','name']
        command(executor,argv+['--dry-run=server'])
        record={'phase':'prepared','plan':plan,'patchDigest':digest(canonical(patch))};state=journal_object()
        state['data']['projection.json']=json.dumps(record,sort_keys=True,separators=(',',':'))
        command(executor,['kubectl','create','--field-manager='+MANAGER,'-f','-','-o','name'],json.dumps(state))
        _,saved=journal(executor);require(saved==record,'runtime-read prepared journal not durable')
        atomic_json(root/'in-flight.json',{'planHash':plan['planHash']})
        command(executor,argv) # Exactly one target mutation; unknown means inspect.
        value=inspect(executor,proof)
    receipt={'profile':PROFILE,'sourceRevision':plan['sourceRevision'],'artifactDigest':plan['artifactDigest'],
             'planHash':plan['planHash'],'operationId':'runtime-read-'+plan['planHash'].split(':')[-1][:32],
             'outcome':'agent-runtime-metadata-read-established','roleUIDDigest':proof['roleUIDDigest'],
             'newRulesDigest':proof['newRulesDigest'],'roleMutation':mutated,'roleBindingMutation':False,
             'permissions':{'verb':'get','resource':'tenantserviceinstances','namedRuntimes':50},
             'runtimeHealthVerified':False,'consumerVerified':False}
    if record['phase']!='completed':
        j,again=journal(executor);require(again==record,'runtime-read journal changed before completion')
        completed={**record,'phase':'completed','receipt':receipt}
        patch=[{'op':'test','path':'/metadata/uid','value':j['metadata']['uid']},
          {'op':'test','path':'/metadata/resourceVersion','value':j['metadata']['resourceVersion']},
          {'op':'test','path':'/data/projection.json','value':j['data']['projection.json']},
          {'op':'replace','path':'/data/projection.json','value':json.dumps(completed,sort_keys=True,separators=(',',':'))}]
        path=root/'runtime-read-receipt-patch.json';atomic_json(path,patch)
        command(executor,['kubectl','patch','configmap',STATE,'-n',NAMESPACE,'--type=json','--field-manager='+MANAGER,'--patch-file',str(path),'-o','name'])
    _,saved=journal(executor);require(saved.get('phase')=='completed' and saved['plan']==plan
            and saved.get('receipt',{}).get('planHash')==plan['planHash'],'runtime-read completion not proved')
    inspect(executor,proof);atomic_json(root/'receipt.json',saved['receipt'])
    marker=root/'in-flight.json'
    if marker.exists():marker.replace(root/'completed-in-flight.json')
    return {**saved['receipt'],'roleMutation':mutated}
