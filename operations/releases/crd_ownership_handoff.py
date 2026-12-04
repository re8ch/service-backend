"""One reviewed CRD's value-preserving, non-force SSA ownership handoff.

FieldManager here is an ownership label, never an authentication principal. Only
this policy's legacy label can be used, and only with its unchanged projected
intent minus /spec/versions. Every API mutation uses the existing SSA executor.
"""
from __future__ import annotations
import copy
import json
import datetime as dt
import uuid
from pathlib import Path
import yaml
from ssa_executor import atomic_json
from unified_bundle import canonical, digest, validate_schema

ROOT=Path(__file__).resolve().parents[2]
PROFILE='initial-conformance-crd-handoff'
NAME='apiconformanceruns.conformance.re8ch.com'
IDENTITY='apiextensions.k8s.io/CustomResourceDefinition/_/'+NAME
POLICY_PATH='operations/releases/platform-root-seed/conformance-crd-handoff-policy.json'
BASELINE_PATH='operations/releases/platform-root-seed/conformance-crd-handoff-old.yaml'
NEW_MANAGER='re8ch-release/platform-root-initial-projection-controller'
OLD_MANAGER='kustomize-controller'


def normalize_spec(spec):
    value=copy.deepcopy(spec)
    value.setdefault('conversion',{'strategy':'None'})
    value['names'].setdefault('listKind',value['names']['kind']+'List')
    return value


def user_metadata(value):
    return {k:v for k,v in value['metadata'].items() if k not in {
        'uid','resourceVersion','generation','creationTimestamp','managedFields'}}


def policy():
    value=json.loads((ROOT/POLICY_PATH).read_text())
    validate_schema(value,'crd-ownership-handoff.schema.json')
    old=yaml.safe_load((ROOT/BASELINE_PATH).read_text())
    if digest(canonical(normalize_spec(old['spec'])['versions']))!=value['oldVersionsDigest']:
        raise ValueError('reviewed old CRD versions differ')
    if digest(canonical(normalize_spec(old['spec'])))!=value['oldSpecDigest']:
        raise ValueError('reviewed old CRD source differs')
    if digest(canonical(value['oldFieldsV1']))!=value['oldFieldsDigest']:
        raise ValueError('reviewed legacy fieldset differs')
    remaining=copy.deepcopy(value['oldFieldsV1']);del remaining['f:spec']['f:versions']
    if digest(canonical(remaining))!=value['remainingFieldsDigest']:
        raise ValueError('reviewed ownership release differs')
    if digest((ROOT/'operations/releases/flux-retirement-inventory.json').read_bytes())!=value['retirementInventoryDigest']:
        raise ValueError('retired writer inventory differs')
    return value


def desired_crd():
    docs=yaml.safe_load_all((ROOT/'operations/releases/platform-root-seed/release-projection-controller-bootstrap.yaml').read_text())
    value=next(d for d in docs if d and d['kind']=='CustomResourceDefinition' and d['metadata']['name']==NAME)
    locked=policy()
    old=normalize_spec(yaml.safe_load((ROOT/BASELINE_PATH).read_text())['spec'])
    new=normalize_spec(value['spec'])
    if digest(canonical(new))!=locked['desiredSpecDigest']:
        raise ValueError('reviewed desired CRD source differs')
    if ({k:v for k,v in old.items() if k!='versions'}!={k:v for k,v in new.items() if k!='versions'}
            or [(v['name'],v['served'],v['storage']) for v in old['versions']]!=[(v['name'],v['served'],v['storage']) for v in new['versions']]):
        raise ValueError('handoff cannot change CRD identity, conversion or storage topology')
    return value


def read_crd(executor,uid=None):
    value=json.loads(executor.command(['kubectl','get','customresourcedefinition',NAME,'--show-managed-fields','-o','json']).stdout)
    if (value.get('apiVersion')!='apiextensions.k8s.io/v1' or value.get('kind')!='CustomResourceDefinition'
            or value.get('metadata',{}).get('name')!=NAME or not value['metadata'].get('uid')
            or (uid is not None and value['metadata']['uid']!=uid)):
        raise ValueError('fixed CRD is missing or was replaced')
    return value


def main_entries(value):
    entries={}
    for entry in value['metadata'].get('managedFields',[]):
        if entry.get('subresource'):
            continue
        manager=entry.get('manager')
        if manager in entries:
            raise ValueError('ambiguous main-resource field manager')
        entries[manager]=entry
    return entries


def versions_owners(value):
    owners=set()
    for manager,entry in main_entries(value).items():
        fields=entry.get('fieldsV1',{}).get('f:spec',{})
        if 'f:versions' in fields:
            if (entry.get('operation')!='Apply' or entry.get('apiVersion')!='apiextensions.k8s.io/v1'
                    or entry.get('fieldsType')!='FieldsV1' or fields['f:versions']!={}):
                raise ValueError('unsupported versions ownership topology')
            owners.add(manager)
    return owners


def classify(value,locked=None):
    locked=locked or policy()
    if digest(canonical(user_metadata(value)))!=locked['metadataDigest']:
        raise ValueError('CRD user metadata drifted')
    if value.get('status',{}).get('storedVersions')!=locked['storedVersions']:
        raise ValueError('CRD stored-version compatibility drifted')
    spec_digest=digest(canonical(value['spec']))
    owners=versions_owners(value)
    entries=main_entries(value)
    if set(entries)-{OLD_MANAGER,NEW_MANAGER}:
        raise ValueError('unexpected third main-resource manager')
    old=entries.get(OLD_MANAGER)
    if old is None or old.get('operation')!='Apply' or old.get('apiVersion')!='apiextensions.k8s.io/v1' or old.get('fieldsType')!='FieldsV1':
        raise ValueError('exact retired Apply owner is required')
    old_digest=digest(canonical(old['fieldsV1']))
    if spec_digest==locked['oldSpecDigest']:
        if owners=={OLD_MANAGER} and old_digest==locked['oldFieldsDigest']:
            return 'original'
        if owners=={OLD_MANAGER,NEW_MANAGER} and old_digest==locked['oldFieldsDigest']:
            return 'shared'
        if owners=={NEW_MANAGER} and old_digest==locked['remainingFieldsDigest']:
            return 'released'
    if spec_digest==locked['desiredSpecDigest'] and owners=={NEW_MANAGER} and old_digest==locked['remainingFieldsDigest']:
        return 'desired'
    raise ValueError('unknown CRD value/ownership state; audited recovery required')


def project_fields(value,fields):
    """Support only the locked map/atomic f: topology, never infer list selectors."""
    if not isinstance(fields,dict):
        raise ValueError('unsupported FieldsV1 structure')
    if not fields:
        return copy.deepcopy(value)
    if not isinstance(value,dict):
        raise ValueError('fieldset does not match CRD shape')
    projected={}
    for edge,children in fields.items():
        if not edge.startswith('f:') or edge[2:] not in value:
            raise ValueError('unsupported FieldsV1 edge')
        projected[edge[2:]]=project_fields(value[edge[2:]],children)
    return projected


def intent_for(value,stage,locked=None):
    locked=locked or policy()
    if stage=='share':
        result={'spec':{'versions':copy.deepcopy(value['spec']['versions'])}}
        manager=NEW_MANAGER
    elif stage=='release':
        entries=main_entries(value)
        fields=entries[OLD_MANAGER]['fieldsV1']
        if fields!=locked['oldFieldsV1']:
            raise ValueError('retired applied intent differs')
        result=project_fields(value,fields)
        del result['spec']['versions']
        manager=OLD_MANAGER
    elif stage=='desired':
        result={'spec':copy.deepcopy(desired_crd()['spec'])}
        manager=NEW_MANAGER
    else:
        raise ValueError('unknown fixed handoff stage')
    result.update(apiVersion='apiextensions.k8s.io/v1',kind='CustomResourceDefinition')
    result.setdefault('metadata',{}).update(name=NAME,uid=value['metadata']['uid'],resourceVersion=value['metadata']['resourceVersion'])
    if stage=='release' and ('versions' in result.get('spec',{}) or result.get('status') or 'managedFields' in result['metadata']):
        raise ValueError('legacy manager can only relinquish unchanged intent')
    return result,manager


def retirement_evidence(executor):
    inventory=json.loads((ROOT/'operations/releases/flux-retirement-inventory.json').read_text())
    rows=sorted((r['namespace'],r['name']) for r in inventory['deployments'] if r['name']=='kustomize-controller')
    if len(rows)!=5:
        raise ValueError('fixed retired controller inventory differs')
    for namespace,name in rows:
        found=executor.command(['kubectl','get','deployment',name,'-n',namespace,'--ignore-not-found','-o','json']).stdout
        if found.strip():
            raise ValueError('retired Flux writer is still present')
        for selector in ['app=kustomize-controller','app.kubernetes.io/name=kustomize-controller']:
            pods=json.loads(executor.command(['kubectl','get','pods','-n',namespace,'-l',selector,'-o','json']).stdout)
            if pods.get('items'):
                raise ValueError('retired Flux controller Pod is still present')
    return {'inventoryDigest':policy()['retirementInventoryDigest'],'absentControllers':[namespace+'/'+name for namespace,name in rows]}


def plan_binding(executor):
    locked=policy();desired_crd();value=read_crd(executor)
    stage=classify(value,locked)
    # The approved hash stays stable across only these known value-preserving stages.
    return {'object':IDENTITY,'uid':value['metadata']['uid'],'policyDigest':digest(canonical(locked))},stage


def apply_stage(executor,value,stage):
    intent,manager=intent_for(value,stage)
    # UID/resourceVersion are optimistic preconditions; never refresh/retry after a race.
    executor.apply([intent],manager,dry_run=True,force_objects=set(),require_existing=False)
    executor.apply([intent],manager,dry_run=False,force_objects=set(),require_existing=False)


def state_proof(value):
    return {'uid':value['metadata']['uid'],'resourceVersion':value['metadata']['resourceVersion'],
            'specDigest':digest(canonical(value['spec'])),'metadataDigest':digest(canonical(user_metadata(value))),
            'versionsOwners':sorted(versions_owners(value))}


def execute(executor,plan,contract,root):
    locked=policy();binding=plan['ownershipHandoff']
    validate_schema(contract,'release-contract.schema.json')
    if (contract['metadata']['name']!='platform-root-'+PROFILE or
            contract['spec']['authorization'].get('ownershipHandoff')!={'policyPath':POLICY_PATH,'policyDigest':digest(canonical(locked))}):
        raise ValueError('explicit fixed handoff contract is required')
    if binding['object']!=IDENTITY or binding['policyDigest']!=digest(canonical(locked)):
        raise ValueError('reviewed handoff policy differs')
    uid=binding['uid'];manager=contract['spec']['authorization']['fieldManager']
    if manager!=NEW_MANAGER or contract['spec']['authorization'].get('forceConflictObjects'):
        raise ValueError('fixed handoff manager/force boundary differs')
    namespace=contract['spec']['target']['namespace'];state_name='ssa-state-'+contract['metadata']['name']
    def load_journal():
        found=executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'--ignore-not-found','-o','json']).stdout
        return json.loads(found) if found.strip() else None
    journal=load_journal()
    previous=json.loads(journal.get('data',{}).get('handoff-progress.json','null')) if journal else None
    identity={k:plan[k] for k in ['planHash','artifactDigest','sourceRevision','publisherRun']}
    identity.update(objectUID=uid,policyDigest=binding['policyDigest'])
    if previous and any(previous.get(k)!=v for k,v in identity.items()):
        raise ValueError('durable handoff belongs to another reviewed plan')
    marker=root/'in-flight.json'
    if marker.exists() and any(json.loads(marker.read_text()).get(k)!=v for k,v in identity.items()):
        raise ValueError('unknown in-flight handoff plan; audited recovery required')
    observed_initial=read_crd(executor,uid)
    state=classify(observed_initial,locked)
    if not previous and state!='original':
        raise ValueError('unrecorded partial handoff; audited adoption required')
    if previous and previous.get('outcome')=='completed':
        if state!='desired':
            raise ValueError('completed handoff drifted')
        return {**plan,'outcome':'no-op','stage':'desired','consumerVerified':False,'runtimeHealthVerified':False,'ownershipReturnRequired':True}
    retirement=retirement_evidence(executor)
    progress={**identity,'outcome':'in-progress','lastConfirmedState':state,'retirement':retirement,'history':previous.get('history',[]) if previous else []}
    progress['authorization']={k:plan[k] for k in ['approvalRef','ownershipRef','target','publisherRunAttempt','publisherReceiptDigest'] if k in plan}
    if previous and previous.get('pendingOperation'):
        progress['recovery']={'interruptedOperation':previous['pendingOperation'],'observedState':state,'proof':state_proof(observed_initial)}
    journal_uid=journal['metadata']['uid'] if journal else None
    def persist(phase,pending=None):
        nonlocal journal_uid
        progress['updatedAt']=dt.datetime.now(dt.timezone.utc).isoformat()
        progress['lastConfirmedState']=phase
        progress['pendingStage']=pending
        event={'observed':phase,'pending':pending,'at':progress['updatedAt']}
        if progress.get('pendingOperation'):event['operation']=copy.deepcopy(progress['pendingOperation'])
        elif progress.get('lastOperation'):event['operation']=copy.deepcopy(progress['lastOperation'])
        progress['history']=(progress['history']+[event])[-12:]
        atomic_json(marker,{**identity,'progress':progress})
        live=load_journal()
        if journal_uid and (not live or live['metadata']['uid']!=journal_uid):
            raise ValueError('handoff journal was replaced')
        obj={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':state_name,'namespace':namespace,
             'labels':{'delivery.re8ch.com/state':'accepted','delivery.re8ch.com/authority-domain':'platform-root'}},
             'data':{'handoff-progress.json':canonical(progress).decode()}}
        if live:
            obj['metadata'].update(uid=live['metadata']['uid'],resourceVersion=live['metadata']['resourceVersion'])
        executor.apply([obj],manager,dry_run=False,force_objects=set(),require_existing=False)
        confirmed=load_journal()
        if not confirmed or json.loads(confirmed['data']['handoff-progress.json'])!=progress:
            raise ValueError('handoff progress was not durably confirmed')
        journal_uid=confirmed['metadata']['uid']
        atomic_json(root/'handoff-progress.json',progress)
    # No blind stage replay: every next operation is chosen from fresh exact API state.
    stages={'original':('share','shared'),'shared':('release','released'),'released':('desired','desired')}
    persist(state)
    while state!='desired':
        operation,expected=stages[state]
        current=read_crd(executor,uid)
        if classify(current,locked)!=state:
            raise ValueError('handoff changed before next stage')
        if operation=='release':
            retirement_evidence(executor)
        intent,field_manager=intent_for(current,operation,locked)
        progress['pendingOperation']={'operationId':str(uuid.uuid4()),'stage':operation,'fieldManager':field_manager,
            'requestDigest':digest(canonical(intent)),'before':state_proof(current),'outcome':'pending'}
        persist(state,operation)
        apply_stage(executor,current,operation)
        observed=read_crd(executor,uid)
        if classify(observed,locked)!=expected:
            raise ValueError('handoff outcome unknown; retain journal and ownership')
        progress['lastOperation']={**progress.pop('pendingOperation'),'outcome':'confirmed','after':state_proof(observed)}
        state=expected;persist(state)
    progress['outcome']='completed';persist('desired')
    receipt={**plan,'outcome':'applied','stage':'desired','journalUID':journal_uid,
             'consumerVerified':False,'runtimeHealthVerified':False,'ownershipReturnRequired':True}
    atomic_json(root/'receipt.json',receipt);marker.unlink()
    return receipt
