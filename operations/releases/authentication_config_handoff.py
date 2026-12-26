"""One exact non-force projection of two authentication ConfigMap fields.

Only the signed native initial profile calls this module. The original
DaemonSet is previewed and identity-bound, never changed here. No managedFields
patch, arbitrary resource, uploaded manifest, old-manager impersonation or
force-conflicts route exists. This Update projection permits same-value SSA
co-ownership; it does not retire Update ownership for future value changes.
"""
from __future__ import annotations
import copy
import json
from pathlib import Path
import yaml
from ssa_executor import atomic_json
from unified_bundle import canonical, digest

ROOT=Path(__file__).resolve().parents[2]
PROFILE='initial-authentication-config-handoff'
NAMESPACE='kube-system'
NAME='re8ch-kube-apiserver-authentication-config'
KEY='dex-dual-issuer-authentication.yaml'
ANNOTATION='gitops.re8ch.com/revision'
DAEMONSET='re8ch-authentication-config-reconciler'
MANAGER='re8ch-auth-config-self-service'
STATE='ssa-state-platform-root-'+PROFILE
CM_ID='core/ConfigMap/'+NAMESPACE+'/'+NAME
STATE_ID='core/ConfigMap/'+NAMESPACE+'/'+STATE
POLICY='issue://re8ch/service-backend/4459'
OLD={'data':'re8ch-platform-bootstrap','revision':'kubectl-patch'}
IMMUTABLE_PROFILE='initial-agent-town-immutable-oidc-subject'
IMMUTABLE_CM_UID='40b86a47-7c1f-4e31-b759-d6fa05e9092b'
IMMUTABLE_BASELINE='sha256:94c72a8241ebe7f04065828b0ee2e3a34ce624e62f9d9b2c545e43bb68e3db0b'
IMMUTABLE_OLD_SUB='repo:8iops/agent-gitops:environment:re8ch-agent-town'
IMMUTABLE_NEW_SUB='repo:8iops@334604670/agent-gitops@1435935941:environment:re8ch-agent-town'
SCHEDULING_PROFILE='initial-penrose-authentication'
SCHEDULING_BASELINE='sha256:cd41dede6598d658b55bfe3893097a3f8a5b9de93db942fc448e26c96f073cff'
SCHEDULING_REVISION='d8c0bd73af303b28edeaeab7277681288c3b9d2b'
SCHEDULING_DIGEST='sha256:8cf76d62689e70e9a38a446873d0dc415a4430427197e662e11528169c39127d'
SUPPLIER_PROFILE='initial-identity-supplier-transfer'
SUPPLIER_BASELINE='sha256:018d5887247fd5a93f85140c82c70be2903ac5f973534d19fbcbadcadbf89017'
SUPPLIER_OLD_REVISION='800f4679110e2730c240b1dedd08eaba5b7ad2c0'
FROZEN_SOURCE=ROOT/'operations/releases/platform-root-seed/authentication-before-biziops.yaml'
FROZEN_SUPPLIER_SOURCE=ROOT/'operations/releases/platform-root-seed/authentication-after-biziops.yaml'



def profile_state(profile):
    require(profile in {PROFILE,IMMUTABLE_PROFILE,SUPPLIER_PROFILE,SCHEDULING_PROFILE},'fixed authentication profile required')
    return 'ssa-state-platform-root-'+profile


def validate_immutable_source():
    text=desired_object()['data'][KEY]
    require(text.count(IMMUTABLE_NEW_SUB)==5 and IMMUTABLE_OLD_SUB not in text and
            digest(text.replace(IMMUTABLE_NEW_SUB,IMMUTABLE_OLD_SUB).encode())==IMMUTABLE_BASELINE,
            'immutable subject update may change only the five exact subject comparisons')


def validate_supplier_source():
    text=desired_object(SUPPLIER_PROFILE)['data'][KEY]
    old_pair="claims.repository_id == '1423312101' && claims.repository_owner_id == '283958313'"
    new_pair=old_pair.replace('283958313','334604683')
    old_multiline=old_pair.replace(' && ', ' &&\n           ')
    new_multiline=old_multiline.replace('283958313','334604683')
    require(text.count('biziops/identity-gitops')==12 and text.count(new_pair)==5 and text.count(new_multiline)==1 and
            're8ch/identity-gitops' not in text and old_pair not in text and
            digest(text.replace('biziops/identity-gitops','re8ch/identity-gitops').replace(new_pair,old_pair).replace(new_multiline,old_multiline).encode())==SUPPLIER_BASELINE,
            'supplier handoff may change only the exact repository and owner comparisons')


def expected_old_owners(profile):
    if profile==SCHEDULING_PROFILE:
        return {k:[{'manager':'strata-storage-invitation','operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1'}] for k in OLD}
    if profile==SUPPLIER_PROFILE:
        return {k:[{'manager':MANAGER,'operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1'}] for k in OLD}
    if profile==IMMUTABLE_PROFILE:
        return {k:[{'manager':MANAGER,'operation':op,'apiVersion':'v1','fieldsType':'FieldsV1'}
                   for op in ('Apply','Update')] for k in OLD}
    return {k:[{'manager':v,'operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1'}] for k,v in OLD.items()}



def require(value,message):
    if not value:raise ValueError(message)


def desired_object(profile=PROFILE):
    # Retired one-time handoff evidence must not track evolving customer trust.
    path=FROZEN_SUPPLIER_SOURCE if profile==SUPPLIER_PROFILE else FROZEN_SOURCE
    if profile==SCHEDULING_PROFILE:
        path=ROOT/'operations/releases/platform-root-seed/authentication-penrose.yaml'
        require(digest(path.read_bytes())==SCHEDULING_DIGEST,'reviewed scheduling source required')
    text=path.read_text()
    require(text and len(text.encode())<524288,'fixed authentication source unavailable')
    return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':NAME,'namespace':NAMESPACE},'data':{KEY:text}}


def desired_daemonset():
    value=yaml.safe_load((ROOT/'clusters/re8ch/components/ops/authentication-config-reconciler.yaml').read_text())
    require(value.get('apiVersion')=='apps/v1' and value.get('kind')=='DaemonSet' and
            value.get('metadata',{}).get('name')==DAEMONSET and value['metadata'].get('namespace')==NAMESPACE,
            'fixed source DaemonSet identity differs')
    require(value.get('spec',{}).get('template',{}).get('spec',{}).get('volumes') and
            any(v.get('configMap',{}).get('name')==NAME for v in value['spec']['template']['spec']['volumes']),
            'fixed source DaemonSet does not consume the ConfigMap')
    return value


def read(executor,kind,name,missing=False):
    argv=['kubectl','get',kind,name,'-n',NAMESPACE,'--show-managed-fields','-o','json']
    if missing:argv.append('--ignore-not-found')
    raw=executor.command(argv).stdout
    if not raw.strip():return None
    value=json.loads(raw);meta=value.get('metadata',{})
    require(value.get('apiVersion')==('apps/v1' if kind=='daemonset' else 'v1') and
            value.get('kind')==('DaemonSet' if kind=='daemonset' else 'ConfigMap') and
            meta.get('name')==name and meta.get('namespace')==NAMESPACE and
            meta.get('uid') and meta.get('resourceVersion'),'fixed existing object identity unavailable')
    return value


def values(value):
    data=value.get('data',{});annotations=value.get('metadata',{}).get('annotations',{})
    require(KEY in data and isinstance(data[KEY],str) and ANNOTATION in annotations and
            isinstance(annotations[ANNOTATION],str),'two existing authentication fields required')
    return data[KEY],annotations[ANNOTATION]


def owners(value):
    result={'data':[],'revision':[]}
    for e in value['metadata'].get('managedFields',[]):
        if e.get('subresource'):continue
        f=e.get('fieldsV1',{})
        for field,present in [('data','f:'+KEY in f.get('f:data',{})),
                              ('revision','f:'+ANNOTATION in f.get('f:metadata',{}).get('f:annotations',{}))]:
            if present:
                require(e.get('fieldsType')=='FieldsV1' and e.get('apiVersion')=='v1',
                        'unsupported ownership topology')
                result[field].append({'manager':e.get('manager'),'operation':e.get('operation'),
                                      'apiVersion':e.get('apiVersion'),'fieldsType':e.get('fieldsType')})
    return {k:sorted(v,key=lambda x:canonical(x)) for k,v in result.items()}


def stable(value):
    value=copy.deepcopy(value);meta=value['metadata']
    for k in ('resourceVersion','managedFields'):meta.pop(k,None)
    meta.get('annotations',{}).pop(ANNOTATION,None)
    value.get('data',{}).pop(KEY,None)
    return digest(canonical(value))


def source_binding(revision,profile=PROFILE):
    profile_state(profile)
    if profile==IMMUTABLE_PROFILE:validate_immutable_source()
    if profile==SUPPLIER_PROFILE:validate_supplier_source()
    return {'sourceRevision':revision,'desiredDataDigest':digest(desired_object(profile)['data'][KEY].encode()),
            'desiredDaemonSetDigest':digest(canonical(desired_daemonset())),'fieldManager':MANAGER,
            'mutationPaths':['/metadata/annotations/gitops.re8ch.com~1revision','/data/'+KEY],
            **({'requiredOldDataDigest':SCHEDULING_BASELINE} if profile==SCHEDULING_PROFILE else {'requiredOldDataDigest':IMMUTABLE_BASELINE} if profile==IMMUTABLE_PROFILE else {'requiredOldDataDigest':SUPPLIER_BASELINE} if profile==SUPPLIER_PROFILE else {})}


def journal_descriptor(profile=PROFILE):
    value=source_binding('',profile);value.pop('sourceRevision')
    return json.dumps(value,sort_keys=True,separators=(',',':'))


def journal_object(profile=PROFILE):
    state=profile_state(profile)
    return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':state,'namespace':NAMESPACE,
            'labels':{'delivery.re8ch.com/state':'accepted','delivery.re8ch.com/authority-domain':'platform-root'}},
            'data':{'source.json':journal_descriptor(profile)}}


def validate_journal_source(value,profile=PROFILE):
    require(value.get('data',{}).get('source.json')==journal_descriptor(profile),'signed source descriptor differs')


def inspect(executor,binding,revision,profile=PROFILE):
    cm=read(executor,'configmap',NAME);ds=read(executor,'daemonset',DAEMONSET)
    require(cm['metadata']['uid']==binding['uid'] and stable(cm)==binding['preservedDigest'],
            'authentication object was replaced or unrelated fields changed')
    require(ds['metadata']['uid']==binding['daemonSetUID'] and digest(canonical(ds.get('spec')))==binding['daemonSetSpecDigest'],
            'original DaemonSet identity or spec changed')
    data,rev=values(cm);o=owners(cm)
    expected={k:[{'manager':MANAGER,'operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1'}] for k in OLD}
    require(data==desired_object(profile)['data'][KEY] and rev==revision and o==expected,
            'exact published values and new Update owner not proved')
    return cm,ds


def prepare(executor,base,revision,profile=PROFILE):
    state=profile_state(profile)
    require(base.get('profile')==profile,'profile admission differs')
    journal=read(executor,'configmap',state,missing=True)
    if journal:
        validate_journal_source(journal,profile)
        record=json.loads(journal.get('data',{}).get('handoff.json','null'))
        require(isinstance(record,dict) and record.get('phase') in {'prepared','completed'},'unknown durable handoff state')
        plan=record.get('plan',{})
        require(all(plan.get(k)==v for k,v in base.items()) and
                plan.get('planHash')==digest(canonical({k:v for k,v in plan.items() if k!='planHash'})),
                'durable handoff belongs to another signed admission')
        require(plan['authenticationHandoff']['source']==source_binding(revision,profile),'reviewed source changed')
        inspect(executor,plan['authenticationHandoff'],revision,profile)
        return plan
    cm=read(executor,'configmap',NAME);ds=read(executor,'daemonset',DAEMONSET)
    data,rev=values(cm);o=owners(cm)
    expected=expected_old_owners(profile)
    require(o==expected,'exact two retired Update owners required')
    if profile==IMMUTABLE_PROFILE:
        validate_immutable_source()
        require(digest(data.encode())==IMMUTABLE_BASELINE and rev=='43f67d208cca6e60566d85aa1349817c82f57335' and cm['metadata']['uid']==IMMUTABLE_CM_UID,
                'immutable subject update requires the exact previously accepted source and ConfigMap')
    if profile==SUPPLIER_PROFILE:
        validate_supplier_source()
        require(digest(data.encode())==SUPPLIER_BASELINE and rev==SUPPLIER_OLD_REVISION and cm['metadata']['uid']==IMMUTABLE_CM_UID,
                'supplier handoff requires the exact accepted authentication baseline')
    if profile==SCHEDULING_PROFILE:
        require(digest(data.encode())==SCHEDULING_BASELINE and rev==SCHEDULING_REVISION and cm['metadata']['uid']==IMMUTABLE_CM_UID,
                'scheduling trust requires the exact accepted customer baseline')
    require(data!=desired_object(profile)['data'][KEY] and rev!=revision,'initial handoff requires the reviewed changed values')
    binding={'object':CM_ID,'uid':cm['metadata']['uid'],'resourceVersion':cm['metadata']['resourceVersion'],
             'oldDataDigest':digest(data.encode()),'oldRevision':rev,'oldOwners':o,'preservedDigest':stable(cm),
             'daemonSetUID':ds['metadata']['uid'],'daemonSetSpecDigest':digest(canonical(ds.get('spec'))),
             'source':source_binding(revision,profile)}
    value={**base,'authenticationHandoff':binding}
    return {**value,'planHash':digest(canonical(value))}


def patch(cm,binding,revision,profile=PROFILE):
    data,rev=values(cm)
    require(cm['metadata']['uid']==binding['uid'] and cm['metadata']['resourceVersion']==binding['resourceVersion'] and
            digest(data.encode())==binding['oldDataDigest'] and rev==binding['oldRevision'] and
            owners(cm)==binding['oldOwners'] and stable(cm)==binding['preservedDigest'],
            'stale ConfigMap baseline or field ownership')
    return [{'op':'test','path':'/metadata/uid','value':binding['uid']},
            {'op':'test','path':'/metadata/resourceVersion','value':binding['resourceVersion']},
            {'op':'test','path':'/metadata/annotations/gitops.re8ch.com~1revision','value':rev},
            {'op':'test','path':'/data/'+KEY,'value':data},
            {'op':'replace','path':'/metadata/annotations/gitops.re8ch.com~1revision','value':revision},
            {'op':'replace','path':'/data/'+KEY,'value':desired_object(profile)['data'][KEY]}]


def execute(executor,plan,contract,root,profile=PROFILE):
    state_name=profile_state(profile)
    state_id='core/ConfigMap/'+NAMESPACE+'/'+state_name
    approval='issue://re8ch/service-backend/5582' if profile==SCHEDULING_PROFILE else 'issue://re8ch/service-backend/4544' if profile==SUPPLIER_PROFILE else 'issue://re8ch/service-backend/4472' if profile==IMMUTABLE_PROFILE else POLICY
    require(plan.get('profile')==profile,'profile admission differs')
    require(contract['metadata']['name']=='platform-root-'+profile and
            contract['spec']['authorization']['fieldManager']==MANAGER and
            not contract['spec']['authorization']['forceConflictObjects'] and
            set(plan['inventory'])=={CM_ID,state_id} and plan['approvalRef']==approval,
            'fixed signed authentication handoff contract required')
    b=plan['authenticationHandoff'];revision=plan['sourceRevision']
    require(b['source']==source_binding(revision,profile),'fixed verified source differs')
    journal=read(executor,'configmap',state_name,missing=True)
    record=None
    mutated=journal is None
    if journal:
        validate_journal_source(journal,profile)
        record=json.loads(journal.get('data',{}).get('handoff.json','null'))
        require(isinstance(record,dict) and record.get('plan')==plan,'durable admission differs')
        inspect(executor,b,revision,profile)
    else:
        require(not (root/'in-flight.json').exists(),'unknown local handoff; inspect without retry')
        cm=read(executor,'configmap',NAME);ds=read(executor,'daemonset',DAEMONSET)
        require(ds['metadata']['uid']==b['daemonSetUID'] and digest(canonical(ds.get('spec')))==b['daemonSetSpecDigest'],
                'DaemonSet changed before preview')
        p=patch(cm,b,revision,profile);patch_path=root/'authentication-patch.json';atomic_json(patch_path,p)
        ds_preview=desired_daemonset();ds_preview['metadata'].update(uid=ds['metadata']['uid'],resourceVersion=ds['metadata']['resourceVersion'])
        executor.command(['kubectl','apply','--server-side','--dry-run=server','--field-manager='+MANAGER,'-f','-','-o','json'],
                         stdin=yaml.safe_dump(ds_preview,sort_keys=False))
        argv=['kubectl','patch','configmap',NAME,'-n',NAMESPACE,'--type=json','--field-manager='+MANAGER,'--patch-file',str(patch_path),'-o','json']
        executor.command(argv+['--dry-run=server'])
        record={'phase':'prepared','plan':plan,'patchDigest':digest(canonical(p))}
        state=journal_object(profile)
        state['data']['handoff.json']=json.dumps(record,sort_keys=True,separators=(',',':'))
        executor.command(['kubectl','create','--field-manager='+MANAGER,'-f','-','-o','json'],stdin=json.dumps(state))
        durable=read(executor,'configmap',state_name)
        require(json.loads(durable['data']['handoff.json'])==record,'prepared admission not durably read back')
        atomic_json(root/'in-flight.json',plan)
        # Exactly one authentication mutation. If the response is lost, retain
        # the admission and inspect values/owners; never reissue this patch.
        executor.command(argv)
        inspect(executor,b,revision,profile)
    cm,ds=inspect(executor,b,revision,profile)
    receipt={**plan,'operationId':'authcfg-'+plan['planHash'].split(':')[-1][:32],'outcome':'authentication-fields-handed-off','authenticationMutation':mutated,
             'consumerVerified':False,'runtimeHealthVerified':False,'objects':[
                 {'object':CM_ID,'uid':cm['metadata']['uid'],'resourceVersion':cm['metadata']['resourceVersion']},
                 {'object':'apps/DaemonSet/'+NAMESPACE+'/'+DAEMONSET,'uid':ds['metadata']['uid']}],
             'ownershipReturnRequired':True,'ssaOwnershipHandoffComplete':False,
             'futureChangesRequireGuardedCAS':True}
    if record['phase']!='completed':
        journal=read(executor,'configmap',state_name)
        require(json.loads(journal['data']['handoff.json'])==record,'journal changed during handoff')
        record={'phase':'completed','plan':plan,'patchDigest':record['patchDigest'],'receipt':receipt}
        patch_value=[{'op':'test','path':'/metadata/uid','value':journal['metadata']['uid']},
                     {'op':'test','path':'/metadata/resourceVersion','value':journal['metadata']['resourceVersion']},
                     {'op':'test','path':'/data/handoff.json','value':journal['data']['handoff.json']},
                     {'op':'replace','path':'/data/handoff.json','value':json.dumps(record,sort_keys=True,separators=(',',':'))}]
        path=root/'receipt-patch.json';atomic_json(path,patch_value)
        executor.command(['kubectl','patch','configmap',state_name,'-n',NAMESPACE,'--type=json','--field-manager='+MANAGER,'--patch-file',str(path),'-o','json'])
    durable=read(executor,'configmap',state_name)
    saved=json.loads(durable['data']['handoff.json'])
    require(saved.get('phase')=='completed' and saved.get('plan')==plan and saved.get('receipt',{}).get('planHash')==plan['planHash'],
            'durable completion receipt not proved')
    atomic_json(root/'receipt.json',saved['receipt'])
    marker=root/'in-flight.json'
    if marker.exists():marker.replace(root/'completed-in-flight.json')
    return {**saved['receipt'],'authenticationMutation':mutated}
