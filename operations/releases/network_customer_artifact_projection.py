"""Fixed private customer-artifact projection; never a network resource writer.

The signed profile carries only metadata and commitments. Private values are
read inside the executor, transformed in memory and sent via a 0600 patch file.
No Secret body, Kubernetes error body or private recipe enters a receipt.
"""
from __future__ import annotations
import base64
import copy
import json
import tempfile
from pathlib import Path
from ssa_executor import atomic_json
from unified_bundle import canonical,digest

PROFILE='initial-network-customer-artifact'
NAMESPACE='ai-operations'
NAME='network-product-customer-re8ch'
STATE='ssa-state-platform-root-'+PROFILE
SECRET_ID='core/Secret/'+NAMESPACE+'/'+NAME
STATE_ID='core/ConfigMap/'+NAMESPACE+'/'+STATE
MANAGER='re8ch-release/platform-root-'+PROFILE
POLICY='issue://re8ch/service-backend/4480'
RECORD_NAME='pillars-network-installation'
RECORD_NAMESPACE='kube-system'
UID_DIGEST='sha256:752500d41813f944e8bf3b3fc806c3d00c31d5a4bff2333fb5cd358e8ac43bf9'
RV_DIGEST='sha256:57def1f89715678d54ec605a389054805665f1f2a2d337a9583fcf3c4f8c8de1'
RECORD_UID_DIGEST='sha256:8d7e1f319eb53304475090314f88aa9f7d535bcd2c9bf1d5b2597d8b537abb37'
OLD_IMAGE='quay.io/cilium/operator-generic-ci:b790b432054017f157d678d9f6f1619ae0dc046c@sha256:5a003fb797d490c2f9557cbd0ef4129a7d6ef20cb803f66e668a4cd8d2a894fb'
NEW_IMAGE='quay.io/cilium/operator-generic-ci@sha256:5a003fb797d490c2f9557cbd0ef4129a7d6ef20cb803f66e668a4cd8d2a894fb'
IMAGE_POINTER='/spec/template/spec/containers/0/image'
CONFIG='pillars-re8ch-network.json'
RECIPE='recipe.json'
BASELINE='baseline-recipe.json'
CATALOG='catalog.json'
KEYS=(RECIPE,BASELINE,CATALOG,CONFIG)
OLD_DIGESTS={
 RECIPE:'sha256:e1a0c809c394f1026b054e3af15d9c025701e394f22ba3974bc363001b100802',
 BASELINE:'sha256:770f13b22d40cd0f02b6f61576b366c72249214d8937b45722187539f6acd935',
 CATALOG:'sha256:922184f6367e026613dba8b750a4d4b18037df943d09e4e0530d48d255396483',
 CONFIG:'sha256:d63850aeabad19c5a63c2ab55c87134bf87f4f7373e7ea58de0701e1f17f6a39'}
NEW_DIGESTS={
 RECIPE:'sha256:acfb9c0765c602845cbc9fafe5e60f1c388df5404e11b846525d632282370c37',
 BASELINE:OLD_DIGESTS[RECIPE],
 CATALOG:'sha256:622e322a7258a8074000323ccab676755b90675ac075400105abdb5449d097bc',
 CONFIG:'sha256:d1f14d2a6dffc4602c4af8b862b96eb9ea537efc6460f3ff71eb20399c59c13c'}


def require(value,message):
 if not value:raise ValueError(message)


def command(executor,argv,stdin=None):
 try:return executor.command(argv,stdin=stdin).stdout
 except Exception:pass
 raise ValueError('fixed private artifact API command rejected')


def parse(raw):
 try:return json.loads(raw)
 except Exception:pass
 raise ValueError('fixed artifact JSON rejected')


def read(executor,kind,name,namespace=NAMESPACE,missing=False):
 args=['kubectl','get',kind,name,'-n',namespace,'--show-managed-fields','-o','json']
 if missing:args.append('--ignore-not-found')
 raw=command(executor,args)
 if missing and not raw.strip():return None
 value=parse(raw);m=value.get('metadata',{})
 require(value.get('apiVersion')=='v1' and value.get('kind')=={'secret':'Secret','configmap':'ConfigMap'}[kind] and
         m.get('name')==name and m.get('namespace')==namespace and m.get('uid') and m.get('resourceVersion'),
         'fixed existing artifact identity unavailable')
 return value


def secret_object():
 return {'apiVersion':'v1','kind':'Secret','metadata':{'name':NAME,'namespace':NAMESPACE},'type':'Opaque'}


def source_binding(revision):
 return {'sourceRevision':revision,'fieldManager':MANAGER,'secretUIDDigest':UID_DIGEST,
         'initialResourceVersionDigest':RV_DIGEST,'productRecordUIDDigest':RECORD_UID_DIGEST,
         'oldFieldDigests':OLD_DIGESTS,'newFieldDigests':NEW_DIGESTS,
         'imageDigest':OLD_IMAGE.split('@',1)[1], 'transformation':'operator-image-reference-only-with-current-baseline',
         'mutationPaths':['/data/'+k.replace('~','~0').replace('/','~1') for k in KEYS]}


def journal_descriptor():
 b=source_binding('');b.pop('sourceRevision');return json.dumps(b,sort_keys=True,separators=(',',':'))


def journal_object():
 return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':STATE,'namespace':NAMESPACE,
         'labels':{'delivery.re8ch.com/state':'accepted','delivery.re8ch.com/authority-domain':'platform-root'}},
         'data':{'source.json':journal_descriptor()}}


def validate_journal(j):
 require(j.get('data',{}).get('source.json')==journal_descriptor(),'signed artifact descriptor differs')


def identity(value):
 m=value.get('metadata',{})
 require(value.get('type')=='Opaque' and value.get('immutable') in (None,False) and 'stringData' not in value and
         digest(m.get('uid','').encode())==UID_DIGEST,'fixed mutable customer artifact identity differs')
 require(not m.get('ownerReferences') and not m.get('annotations',{}).get('infra.pillars.io/installation') and not m.get('labels',{}).get('infra.pillars.io/installation') and
         not any(e.get('manager') in {'pillars-installer','pillars-legacy-adoption'} for e in m.get('managedFields',[])),
         'customer artifact must remain outside native runtime object ownership')
 data=value.get('data',{})
 require(isinstance(data,dict) and all(isinstance(k,str) and isinstance(v,str) for k,v in data.items()) and
         all(k in data for k in KEYS) and sum(len(v) for v in data.values())<1400000,
         'fixed customer artifact fields unavailable')
 return data


def decoded(value):
 data=identity(value);result={}
 for k in KEYS:
  try:result[k]=base64.b64decode(data[k],validate=True)
  except Exception:pass
  require(k in result,'fixed artifact encoding rejected')
 return result


def field_digests(value):return {k:digest(v) for k,v in decoded(value).items()}


def preserved(value):
 x=copy.deepcopy(value);m=x['metadata'];m.pop('resourceVersion',None);m.pop('managedFields',None)
 for k in KEYS:x['data'].pop(k,None)
 return digest(canonical(x))


def owners(value):
 result=[]
 for entry in value['metadata'].get('managedFields',[]):
  if entry.get('subresource'):continue
  fields=entry.get('fieldsV1',{}).get('f:data',{})
  if any('f:'+k in fields for k in KEYS):
   require(entry.get('apiVersion')=='v1' and entry.get('fieldsType')=='FieldsV1','unsupported artifact field ownership')
   result.append({'manager':entry.get('manager'),'operation':entry.get('operation'),
                  'keys':sorted(k for k in KEYS if 'f:'+k in fields)})
 return sorted(result,key=canonical)


def unrelated_owners(value):
 result=[]
 for e in value['metadata'].get('managedFields',[]):
  if e.get('subresource'):continue
  fields=copy.deepcopy(e.get('fieldsV1',{}));data=fields.get('f:data',{})
  for k in KEYS:data.pop('f:'+k,None)
  if not data or set(data)=={'.'}:fields.pop('f:data',None)
  if not fields:continue
  result.append({k:e.get(k) for k in ('manager','operation','apiVersion','fieldsType')}|{'fieldsV1':fields})
 return digest(canonical(sorted(result,key=canonical)))


def replace_once(raw,old,new):
 a=json.dumps(old).encode();b=json.dumps(new).encode()
 require(raw.count(a)==1,'fixed scalar is missing or ambiguous')
 return raw.replace(a,b)


def transform(value):
 raw=decoded(value)
 require({k:digest(v) for k,v in raw.items()}==OLD_DIGESTS,'reviewed artifact baseline differs')
 recipe=parse(raw[RECIPE]);config=parse(raw[CONFIG]);catalog=parse(raw[CATALOG]);customer=config.get('customer',{})
 require(config.get('profile')=='customer' and recipe.get('fieldManager')=='pillars-installer' and
         recipe.get('targetUID')==customer.get('targetUID') and
         customer.get('recipeSha256')==OLD_DIGESTS[RECIPE] and customer.get('catalogSha256')==OLD_DIGESTS[CATALOG] and
         customer.get('record',{}).get('name')==RECORD_NAME and customer['record'].get('namespace')==RECORD_NAMESPACE and
         digest(customer['record'].get('uid','').encode())==RECORD_UID_DIGEST and
         customer.get('recipeFile')=='/etc/re8ch-network-product/'+RECIPE and
         customer.get('baselineRecipeFile')=='/etc/re8ch-network-product/'+BASELINE and
         customer.get('catalogFile')=='/etc/re8ch-network-product/'+CATALOG and
         catalog.get('profile')=='customer' and catalog.get('recipeSha256')==OLD_DIGESTS[RECIPE],
         'fixed customer configuration scope differs')
 rows=[(i,r) for i,r in enumerate(recipe.get('resources',[])) if r.get('path')=='/apis/apps/v1/namespaces/kube-system/deployments/cilium-operator']
 require(len(rows)==1,'exact operator resource unavailable');i,r=rows[0];d=r.get('document',{})
 require(r.get('ownership')=='infra-managed' and r.get('retain') is False and r.get('upgradePointers')==[IMAGE_POINTER] and
         d.get('apiVersion')=='apps/v1' and d.get('kind')=='Deployment' and d.get('metadata',{}).get('name')=='cilium-operator' and
         d['metadata'].get('namespace')=='kube-system' and
         d['spec']['template']['spec']['containers'][0].get('image')==OLD_IMAGE and OLD_IMAGE.split('@')[1]==NEW_IMAGE.split('@')[1],
         'operator image update is outside existing customer authority')
 out={RECIPE:replace_once(raw[RECIPE],OLD_IMAGE,NEW_IMAGE),BASELINE:raw[RECIPE]}
 changed=parse(out[RECIPE]);changed['resources'][i]['document']['spec']['template']['spec']['containers'][0]['image']=OLD_IMAGE
 require(changed==recipe,'unrelated recipe values changed')
 out[CATALOG]=replace_once(raw[CATALOG],OLD_DIGESTS[RECIPE],NEW_DIGESTS[RECIPE])
 out[CONFIG]=replace_once(replace_once(raw[CONFIG],OLD_DIGESTS[RECIPE],NEW_DIGESTS[RECIPE]),OLD_DIGESTS[CATALOG],NEW_DIGESTS[CATALOG])
 c=parse(out[CONFIG]);c['customer']['recipeSha256']=OLD_DIGESTS[RECIPE];c['customer']['catalogSha256']=OLD_DIGESTS[CATALOG]
 ca=parse(out[CATALOG]);ca['recipeSha256']=OLD_DIGESTS[RECIPE]
 require(c==config and ca==catalog and {k:digest(v) for k,v in out.items()}==NEW_DIGESTS,
         'reviewed artifact transformation differs')
 data=copy.deepcopy(value['data']);data.update({k:base64.b64encode(v).decode() for k,v in out.items()})
 return data


def product_record(executor):
 r=read(executor,'configmap',RECORD_NAME,RECORD_NAMESPACE)
 require(digest(r['metadata']['uid'].encode())==RECORD_UID_DIGEST,'existing native record was replaced')
 v=parse(r.get('data',{}).get('installation.json','null'))
 require(isinstance(v,dict) and v.get('mode')=='customer' and v.get('state')=='ready' and
         v.get('recipeSha256')==OLD_DIGESTS[RECIPE],'native customer baseline is not current and ready')
 return {'uidDigest':digest(r['metadata']['uid'].encode()),'dataDigest':digest(canonical(r.get('data',{})))}


def inspect(executor,binding):
 value=read(executor,'secret',NAME)
 require(field_digests(value)==NEW_DIGESTS and digest(canonical(value['data']))==binding['newDataDigest'] and
         preserved(value)==binding['preservedDigest'] and unrelated_owners(value)==binding['unrelatedOwnershipDigest'],
         'private artifact outcome is not proved')
 require(owners(value)==[{'manager':MANAGER,'operation':'Update','keys':sorted(KEYS)}],
         'exact artifact field ownership not proved')
 return value


def prepare(executor,base,revision):
 require(base.get('profile')==PROFILE and set(base.get('inventory',[]))=={SECRET_ID,STATE_ID} and
         base.get('approvalRef')==POLICY,'fixed artifact profile admission required')
 j=read(executor,'configmap',STATE,missing=True)
 if j:
  validate_journal(j);record=parse(j.get('data',{}).get('projection.json','null'))
  require(isinstance(record,dict) and record.get('phase') in {'prepared','completed'},'unknown durable artifact state')
  plan=record.get('plan',{});require(all(plan.get(k)==v for k,v in base.items()) and
         plan.get('planHash')==digest(canonical({k:v for k,v in plan.items() if k!='planHash'})) and
         plan.get('customerArtifactProjection',{}).get('source')==source_binding(revision),'durable artifact admission differs')
  inspect(executor,plan['customerArtifactProjection']);return plan
 value=read(executor,'secret',NAME);new=transform(value)
 require(digest(value['metadata']['resourceVersion'].encode())==RV_DIGEST and
         owners(value)==[{'manager':'re8ch-platform-bootstrap','operation':'Update','keys':sorted(KEYS)}],
         'fixed initial artifact version or owner differs')
 binding={'secretUIDDigest':UID_DIGEST,'resourceVersionDigest':RV_DIGEST,
          'oldDataDigest':digest(canonical(value['data'])),'newDataDigest':digest(canonical(new)),
          'preservedDigest':preserved(value),'oldOwnersDigest':digest(canonical(owners(value))),
          'unrelatedOwnershipDigest':unrelated_owners(value),'productRecord':product_record(executor),'source':source_binding(revision)}
 plan={**base,'customerArtifactProjection':binding};return {**plan,'planHash':digest(canonical(plan))}


def patch(value,binding):
 require(digest(value['metadata']['resourceVersion'].encode())==binding['resourceVersionDigest'] and
         digest(value['metadata']['uid'].encode())==binding['secretUIDDigest'] and
         digest(canonical(value['data']))==binding['oldDataDigest'] and preserved(value)==binding['preservedDigest'] and
         digest(canonical(owners(value)))==binding['oldOwnersDigest'] and unrelated_owners(value)==binding['unrelatedOwnershipDigest'],
         'stale artifact identity, version or preserved fields')
 new=transform(value)
 require(digest(canonical(new))==binding['newDataDigest'],'reviewed candidate differs')
 return [{'op':'test','path':'/metadata/uid','value':value['metadata']['uid']},
         {'op':'test','path':'/metadata/resourceVersion','value':value['metadata']['resourceVersion']},
         {'op':'test','path':'/type','value':'Opaque'},
         {'op':'test','path':'/data','value':value['data']}]+[
         {'op':'replace','path':'/data/'+k,'value':new[k]} for k in KEYS]


def execute(executor,plan,contract,root):
 require(plan.get('profile')==PROFILE and plan.get('approvalRef')==POLICY and
         set(plan.get('inventory',[]))=={SECRET_ID,STATE_ID} and
         contract.get('metadata',{}).get('name')=='platform-root-'+PROFILE and
         contract.get('spec',{}).get('authorization',{}).get('fieldManager')==MANAGER and
         not contract['spec']['authorization'].get('forceConflictObjects') and
         plan.get('customerArtifactProjection',{}).get('source')==source_binding(plan.get('sourceRevision')) and
         plan.get('planHash')==digest(canonical({k:v for k,v in plan.items() if k!='planHash'})),
         'fixed signed artifact contract required')
 b=plan['customerArtifactProjection'];j=read(executor,'configmap',STATE,missing=True);mutated=j is None
 if j:
  validate_journal(j);record=parse(j.get('data',{}).get('projection.json','null'))
  require(isinstance(record,dict) and record.get('plan')==plan and record.get('phase') in {'prepared','completed'},'durable artifact plan differs')
  inspect(executor,b)
 else:
  require(not (root/'in-flight.json').exists(),'unknown local artifact operation; inspection required')
  require(product_record(executor)==b['productRecord'],'native record changed before artifact projection')
  value=read(executor,'secret',NAME);p=patch(value,b)
  # This private path is outside the result/artifact directory. The context
  # removes sensitive material on preview, journal and transport failures.
  with tempfile.TemporaryDirectory(prefix='re8ch-private-artifact-') as private:
   path=Path(private)/'patch.json';atomic_json(path,p)
   require(path.stat().st_mode&0o777==0o600,'private artifact patch permissions differ')
   argv=['kubectl','patch','secret',NAME,'-n',NAMESPACE,'--type=json','--field-manager='+MANAGER,'--patch-file',str(path),'-o=jsonpath={.metadata.uid}']
   command(executor,argv+['--dry-run=server'])
   record={'phase':'prepared','plan':plan,'patchDigest':digest(canonical(p))};state=journal_object()
   state['data']['projection.json']=json.dumps(record,sort_keys=True,separators=(',',':'))
   command(executor,['kubectl','create','--field-manager='+MANAGER,'-f','-','-o','name'],json.dumps(state))
   saved=read(executor,'configmap',STATE);require(parse(saved['data']['projection.json'])==record,'prepared artifact admission not durable')
   atomic_json(root/'in-flight.json',{'planHash':plan['planHash']})
   command(executor,argv)
  inspect(executor,b)
 receipt={'profile':PROFILE,'sourceRevision':plan['sourceRevision'],'artifactDigest':plan['artifactDigest'],
          'planHash':plan['planHash'],'operationId':'artifact-'+plan['planHash'].split(':')[-1][:32],
          'outcome':'customer-artifact-projected','hashOnly':True,'secretMutation':mutated,
          'secretUIDDigest':b['secretUIDDigest'],'oldFieldDigests':OLD_DIGESTS,'newFieldDigests':NEW_DIGESTS,
          'preservedDigest':b['preservedDigest'],'unrelatedOwnershipDigest':b['unrelatedOwnershipDigest'],
          'nativeReconcileRequired':True,'runtimeHealthVerified':False,'consumerVerified':False}
 if record['phase']!='completed':
  j=read(executor,'configmap',STATE);require(parse(j['data']['projection.json'])==record,'artifact journal changed')
  record={'phase':'completed','plan':plan,'patchDigest':record['patchDigest'],'receipt':receipt}
  p=[{'op':'test','path':'/metadata/uid','value':j['metadata']['uid']},
     {'op':'test','path':'/metadata/resourceVersion','value':j['metadata']['resourceVersion']},
     {'op':'test','path':'/data/projection.json','value':j['data']['projection.json']},
     {'op':'replace','path':'/data/projection.json','value':json.dumps(record,sort_keys=True,separators=(',',':'))}]
  path=root/'artifact-receipt-patch.json';atomic_json(path,p)
  command(executor,['kubectl','patch','configmap',STATE,'-n',NAMESPACE,'--type=json','--field-manager='+MANAGER,'--patch-file',str(path),'-o','name'])
 j=read(executor,'configmap',STATE);saved=parse(j['data']['projection.json'])
 require(saved.get('phase')=='completed' and saved.get('plan')==plan and saved.get('receipt',{}).get('planHash')==plan['planHash'],
         'durable artifact completion not proved')
 atomic_json(root/'receipt.json',saved['receipt']);marker=root/'in-flight.json'
 if marker.exists():marker.replace(root/'completed-in-flight.json')
 return {**saved['receipt'],'secretMutation':mutated}
