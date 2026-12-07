import base64
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import network_customer_artifact_projection as h
from unified_bundle import canonical,digest
from ssa_executor import Executor as SharedExecutor

SENTINEL='private-fixture-value-never-log'


def fixture(monkeypatch,uid='fixture-secret',rv='1',record_uid='fixture-record'):
 recipe={'schemaVersion':1,'kind':'CustomerNetworkRecipe','targetUID':'fixture-target','fieldManager':'pillars-installer',
  'resources':[{'id':'operator','path':'/apis/apps/v1/namespaces/kube-system/deployments/cilium-operator',
    'expectedUID':'fixture-operator','ownership':'infra-managed','retain':False,'upgradePointers':[h.IMAGE_POINTER],
    'document':{'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'cilium-operator','namespace':'kube-system'},
     'spec':{'replicas':3,'template':{'metadata':{'annotations':{'retained':'yes'}},'spec':{'containers':[{'name':'operator','image':h.OLD_IMAGE}]}}}}}],
  'existingSecretRefs':[]}
 oldrecipe=canonical(recipe);oldr=digest(oldrecipe)
 catalog={'schemaVersion':1,'profile':'customer','recipeSha256':oldr,'keep':'unchanged'}
 oldcatalog=json.dumps(catalog,indent=2).encode();oldc=digest(oldcatalog)
 config={'profile':'customer','customer':{'targetUID':'fixture-target','record':{'name':h.RECORD_NAME,'namespace':h.RECORD_NAMESPACE,'uid':record_uid},
   'recipeSha256':oldr,'recipeFile':'/etc/re8ch-network-product/'+h.RECIPE,
   'baselineRecipeFile':'/etc/re8ch-network-product/'+h.BASELINE,'catalogFile':'/etc/re8ch-network-product/'+h.CATALOG,'catalogSha256':oldc},
   'preserveOpaque':SENTINEL}
 oldconfig=json.dumps(config,indent=2).encode()
 raw={h.RECIPE:oldrecipe,h.BASELINE:b'{"prior":"retained baseline"}',h.CATALOG:oldcatalog,h.CONFIG:oldconfig}
 newrecipe=oldrecipe.replace(json.dumps(h.OLD_IMAGE).encode(),json.dumps(h.NEW_IMAGE).encode());newr=digest(newrecipe)
 newcatalog=oldcatalog.replace(json.dumps(oldr).encode(),json.dumps(newr).encode());newc=digest(newcatalog)
 newconfig=oldconfig.replace(json.dumps(oldr).encode(),json.dumps(newr).encode()).replace(json.dumps(oldc).encode(),json.dumps(newc).encode())
 expected={h.RECIPE:newrecipe,h.BASELINE:oldrecipe,h.CATALOG:newcatalog,h.CONFIG:newconfig}
 monkeypatch.setattr(h,'UID_DIGEST',digest(uid.encode()));monkeypatch.setattr(h,'RV_DIGEST',digest(rv.encode()))
 monkeypatch.setattr(h,'RECORD_UID_DIGEST',digest(record_uid.encode()))
 monkeypatch.setattr(h,'OLD_DIGESTS',{k:digest(v) for k,v in raw.items()});monkeypatch.setattr(h,'NEW_DIGESTS',{k:digest(v) for k,v in expected.items()})
 data={k:base64.b64encode(v).decode() for k,v in raw.items()};data['other']=base64.b64encode(SENTINEL.encode()).decode()
 secret={'apiVersion':'v1','kind':'Secret','type':'Opaque','metadata':{'name':h.NAME,'namespace':h.NAMESPACE,'uid':uid,'resourceVersion':rv,
  'labels':{'preserve':'yes'},'annotations':{'keep':'same'},'managedFields':[{'manager':'re8ch-platform-bootstrap','operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1',
   'fieldsV1':{'f:type':{},'f:metadata':{'f:labels':{'f:preserve':{}},'f:annotations':{'f:keep':{}}},'f:data':{'f:'+k:{} for k in data}}}]},'data':data}
 record={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':h.RECORD_NAME,'namespace':h.RECORD_NAMESPACE,'uid':record_uid,'resourceVersion':'1'},
  'data':{'installation.json':json.dumps({'mode':'customer','state':'ready','targetUID':'fixture-target','recipeSha256':oldr})}}
 return secret,record,expected


def base():
 return {'profile':h.PROFILE,'artifactDigest':'sha256:'+'a'*64,'sourceRevision':'b'*40,'publisherRun':'123',
  'approvalRef':h.POLICY,'ownershipRef':'fixture-only','inventory':[h.SECRET_ID,h.STATE_ID],'contractDigest':'sha256:'+'c'*64,'target':{'credentialDigest':'sha256:'+'d'*64}}


def contract():return {'metadata':{'name':'platform-root-'+h.PROFILE},'spec':{'authorization':{'fieldManager':h.MANAGER,'forceConflictObjects':[]}}}


def pointer(value,path):
 keys=[k.replace('~1','/').replace('~0','~') for k in path.split('/')[1:]];x=value
 for k in keys[:-1]:x=x[k]
 return x,keys[-1]


class Fake:
 def __init__(self,secret,record):
  self.live={h.NAME:copy.deepcopy(secret),h.RECORD_NAME:copy.deepcopy(record)};self.writes=[];self.lost='';self.seen_files=[];self.error_body=False
 def command(self,argv,stdin=None,timeout=60):
  assert '--force-conflicts' not in argv
  if argv[1]=='get':return SimpleNamespace(stdout=json.dumps(self.live[argv[3]]) if argv[3] in self.live else '')
  if argv[1]=='create':
   x=json.loads(stdin);assert x['kind']=='ConfigMap' and x['metadata']['name']==h.STATE
   x['metadata'].update(uid='fixture-journal',resourceVersion='1');self.live[h.STATE]=x;self.writes.append('journal');return SimpleNamespace(stdout=h.STATE)
  assert argv[1]=='patch' and '--patch-file' in argv and '--type=json' in argv
  path=Path(argv[argv.index('--patch-file')+1]);assert path.stat().st_mode&0o777==0o600;self.seen_files.append(path)
  patch=json.loads(path.read_text());name=argv[3];x=copy.deepcopy(self.live[name])
  if self.error_body:raise RuntimeError('Kubernetes error including '+SENTINEL+' '+base64.b64encode(SENTINEL.encode()).decode())
  for op in patch:
   parent,key=pointer(x,op['path'])
   if op['op']=='test':assert parent[key]==op['value'],'API CAS rejected'
   else:assert op['op']=='replace';parent[key]=op['value']
  if '--dry-run=server' in argv:return SimpleNamespace(stdout=x['metadata']['uid'])
  x['metadata']['resourceVersion']=str(int(x['metadata']['resourceVersion'])+1)
  if name==h.NAME:
   assert argv[2]=='secret' and '-o=jsonpath={.metadata.uid}' in argv
   assert [p['path'] for p in patch if p['op']=='replace']==['/data/'+k for k in h.KEYS]
   old=x['metadata']['managedFields'][0]
   for k in h.KEYS:old['fieldsV1']['f:data'].pop('f:'+k)
   x['metadata']['managedFields'].append({'manager':h.MANAGER,'operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1','fieldsV1':{'f:data':{'f:'+k:{} for k in h.KEYS}}})
   self.writes.append('secret')
  else:self.writes.append('receipt')
  self.live[name]=x
  if self.lost==('secret' if name==h.NAME else 'receipt'):
   self.lost='';raise RuntimeError('lost response '+SENTINEL)
  return SimpleNamespace(stdout=name)


def test_exact_four_field_projection_preserves_bytes_and_hash_only_outputs(monkeypatch,tmp_path):
 secret,record,expected=fixture(monkeypatch);e=Fake(secret,record);p=h.prepare(e,base(),'b'*40)
 result=h.execute(e,p,contract(),tmp_path)
 assert e.writes==['journal','secret','receipt'] and result['nativeReconcileRequired'] and not result['consumerVerified']
 assert {k:base64.b64decode(e.live[h.NAME]['data'][k]) for k in h.KEYS}==expected
 assert e.live[h.NAME]['data']['other']==secret['data']['other'] and e.live[h.NAME]['metadata']['labels']==secret['metadata']['labels']
 assert all(not path.exists() for path in e.seen_files if path.name=='patch.json')
 exported=json.dumps({'plan':p,'receipt':result,'journal':e.live[h.STATE]})
 assert SENTINEL not in exported and base64.b64encode(SENTINEL.encode()).decode() not in exported
 assert not any(p.name=='private-artifact-patch.json' for p in tmp_path.iterdir())
 h.execute(e,h.prepare(e,base(),'b'*40),contract(),tmp_path);assert e.writes.count('secret')==1


@pytest.mark.parametrize('lost',['secret','receipt'])
def test_unknown_outcome_is_inspected_without_replaying_secret(monkeypatch,tmp_path,lost):
 secret,record,_=fixture(monkeypatch);e=Fake(secret,record);p=h.prepare(e,base(),'b'*40);e.lost=lost
 with pytest.raises(ValueError,match='fixed private artifact API command rejected'):h.execute(e,p,contract(),tmp_path)
 assert e.writes.count('secret')==1 and all(not path.exists() for path in e.seen_files if path.name=='patch.json')
 result=h.execute(e,h.prepare(e,base(),'b'*40),contract(),tmp_path)
 assert not result['secretMutation'] and e.writes.count('secret')==1


@pytest.mark.parametrize('fault',['uid','rv','type','immutable','recipe','baseline','config','catalog','unrelated','owner','record','approval','force','source','product-owner','owner-reference'])
def test_stale_or_unreviewed_input_never_mutates(monkeypatch,tmp_path,fault):
 secret,record,_=fixture(monkeypatch);e=Fake(secret,record);p=h.prepare(e,base(),'b'*40);c=contract()
 if fault=='uid':e.live[h.NAME]['metadata']['uid']='different'
 if fault=='rv':e.live[h.NAME]['metadata']['resourceVersion']='2'
 if fault=='type':e.live[h.NAME]['type']='other'
 if fault=='immutable':e.live[h.NAME]['immutable']=True
 if fault in ('recipe','baseline','config','catalog'):
  k={'recipe':h.RECIPE,'baseline':h.BASELINE,'config':h.CONFIG,'catalog':h.CATALOG}[fault];e.live[h.NAME]['data'][k]=base64.b64encode(b'{}').decode()
 if fault=='unrelated':e.live[h.NAME]['data']['other']='b3RoZXI='
 if fault=='owner':e.live[h.NAME]['metadata']['managedFields'][0]['manager']='other'
 if fault=='record':e.live[h.RECORD_NAME]['data']['installation.json']='{}'
 if fault=='owner-reference':e.live[h.NAME]['metadata']['ownerReferences']=[{'uid':'unexpected'}]
 if fault=='product-owner':e.live[h.NAME]['metadata']['annotations']['infra.pillars.io/installation']='unexpected'
 if fault=='approval':p['approvalRef']='wrong'
 if fault=='force':c['spec']['authorization']['forceConflictObjects']=[h.SECRET_ID]
 if fault=='source':p['customerArtifactProjection']['source']['secretUIDDigest']='sha256:wrong'
 with pytest.raises(ValueError):h.execute(e,p,c,tmp_path)
 assert not e.writes


def test_private_api_error_and_preview_failure_are_redacted_and_cleaned(monkeypatch,tmp_path):
 secret,record,_=fixture(monkeypatch);e=Fake(secret,record);p=h.prepare(e,base(),'b'*40);e.error_body=True
 with pytest.raises(ValueError) as error:h.execute(e,p,contract(),tmp_path)
 assert SENTINEL not in str(error.value) and 'Kubernetes error' not in str(error.value) and error.value.__context__ is None
 assert all(not path.exists() for path in e.seen_files if path.name=='patch.json') and not e.writes


def test_prepared_but_unproven_result_never_reissues_secret_patch(monkeypatch,tmp_path):
 secret,record,_=fixture(monkeypatch);e=Fake(secret,record);p=h.prepare(e,base(),'b'*40);j=h.journal_object()
 j['metadata'].update(uid='fixture-journal',resourceVersion='1');j['data']['projection.json']=json.dumps({'phase':'prepared','plan':p,'patchDigest':'sha256:unknown'});e.live[h.STATE]=j
 with pytest.raises(ValueError,match='outcome is not proved'):h.prepare(e,base(),'b'*40)
 assert not e.writes


@pytest.mark.parametrize('scenario',['lost','race'])
def test_real_kind_scoped_cas_and_private_failure(monkeypatch,tmp_path,scenario):
 config_path=os.getenv('CUSTOMER_ARTIFACT_KIND_KUBECONFIG')
 if not config_path:pytest.skip('explicit isolated Kind fixture required')
 import yaml
 cfg=yaml.safe_load(Path(config_path).read_text())
 assert cfg['current-context'] in {'kind-customer-artifact-4480','kind-codex-4140-handoff','kind-auth-config-handoff-4459'}
 server=cfg['clusters'][0]['cluster']['server']
 assert server.startswith('https://127.0.0.1:')
 def admin(args,body=None,check=True):
  cp=subprocess.run(['kubectl','--kubeconfig',config_path,'--context',cfg['current-context'],*args],input=body,text=True,capture_output=True,timeout=30)
  if check and cp.returncode:raise RuntimeError('isolated fixture API command rejected')
  return cp
 def create(value,manager='fixture'):
  return json.loads(admin(['create','--field-manager='+manager,'-f','-','-o','json'],json.dumps(value)).stdout)
 admin(['delete','namespace',h.NAMESPACE,'--ignore-not-found','--wait=true'])
 admin(['delete','configmap',h.RECORD_NAME,'-n',h.RECORD_NAMESPACE,'--ignore-not-found'])
 create({'apiVersion':'v1','kind':'Namespace','metadata':{'name':h.NAMESPACE}})
 secret,record,_=fixture(monkeypatch)
 for k in ('uid','resourceVersion','managedFields'):record['metadata'].pop(k,None)
 record=create(record)
 secret,_,expected=fixture(monkeypatch,record_uid=record['metadata']['uid'])
 for k in ('uid','resourceVersion','managedFields'):secret['metadata'].pop(k,None)
 secret=create(secret,'re8ch-platform-bootstrap')
 fixture(monkeypatch,uid=secret['metadata']['uid'],rv=secret['metadata']['resourceVersion'],record_uid=record['metadata']['uid'])
 sa='customer-artifact-fixture'
 create({'apiVersion':'v1','kind':'ServiceAccount','metadata':{'name':sa,'namespace':h.NAMESPACE}})
 roles=[(h.NAMESPACE,[{'apiGroups':[''],'resources':['secrets'],'resourceNames':[h.NAME],'verbs':['get','patch']},
                    {'apiGroups':[''],'resources':['configmaps'],'resourceNames':[h.STATE],'verbs':['get','patch']},
                    {'apiGroups':[''],'resources':['configmaps'],'verbs':['create']}]),
        (h.RECORD_NAMESPACE,[{'apiGroups':[''],'resources':['configmaps'],'resourceNames':[h.RECORD_NAME],'verbs':['get']}])]
 for namespace,rules in roles:
  # The old kube-system fixture Role is replaced only in this isolated cluster.
  admin(['delete','role',sa,'-n',namespace,'--ignore-not-found']);admin(['delete','rolebinding',sa,'-n',namespace,'--ignore-not-found'])
  create({'apiVersion':'rbac.authorization.k8s.io/v1','kind':'Role','metadata':{'name':sa,'namespace':namespace},'rules':rules})
  create({'apiVersion':'rbac.authorization.k8s.io/v1','kind':'RoleBinding','metadata':{'name':sa,'namespace':namespace},
          'subjects':[{'kind':'ServiceAccount','name':sa,'namespace':h.NAMESPACE}],
          'roleRef':{'kind':'Role','name':sa,'apiGroup':'rbac.authorization.k8s.io'}})
 token=admin(['create','token',sa,'-n',h.NAMESPACE,'--duration=10m']).stdout.strip()
 scoped=copy.deepcopy(cfg);scoped['users']=[{'name':'fixture','user':{'token':token}}]
 for c in scoped['contexts']:c['context']['user']='fixture'
 tokenfile=tmp_path/'fixture.kubeconfig';tokenfile.write_text(yaml.safe_dump(scoped));tokenfile.chmod(0o600);token=''
 class Actual(SharedExecutor):
  def __init__(self):
   super().__init__(runner=self.local_runner)
   self.writes=0;self.files=[];self.did_race=False
  def actions_kube_token(self):return None  # explicit isolated fixture identity only
  def local_runner(self,argv,input=None,text=True,capture_output=True,timeout=60,check=False):
   assert argv[0]=='kubectl'
   stdin=input

   actual_secret=argv[1:4]==['patch','secret',h.NAME] and '--dry-run=server' not in argv
   if '--patch-file' in argv:self.files.append(Path(argv[argv.index('--patch-file')+1]))
   if actual_secret and scenario=='race' and not self.did_race:
    self.did_race=True
    admin(['annotate','secret',h.NAME,'-n',h.NAMESPACE,'fixture-race=changed','--overwrite'])
   cp=subprocess.run(['kubectl','--kubeconfig',str(tokenfile),'--context',cfg['current-context'],*argv[1:]],
                     input=stdin,text=True,capture_output=True,timeout=timeout)
   if actual_secret:self.writes+=1
   if cp.returncode:raise RuntimeError('fixture private API failure '+SENTINEL)
   if actual_secret and scenario=='lost':raise RuntimeError('fixture lost response '+SENTINEL)
   return cp
 e=Actual();plan=h.prepare(e,base(),'b'*40)
 with pytest.raises(ValueError,match='fixed private artifact API command rejected') as error:h.execute(e,plan,contract(),tmp_path)
 assert SENTINEL not in str(error.value) and error.value.__context__ is None and e.writes==1
 assert all(not f.exists() for f in e.files if f.name=='patch.json')
 if scenario=='lost':
  # Actual JSON Patch succeeded. Resume from the server-owned journal, without
  # another Secret patch, and prove unrelated Update ownership was preserved.
  result=h.execute(e,h.prepare(e,base(),'b'*40),contract(),tmp_path)
  assert result['hashOnly'] and not result['secretMutation'] and e.writes==1
  current=json.loads(admin(['get','secret',h.NAME,'-n',h.NAMESPACE,'-o','json']).stdout)
  assert {k:base64.b64decode(current['data'][k]) for k in h.KEYS}==expected
  assert current['data']['other']==secret['data']['other']
 else:
  # The actual API rejected a stale resourceVersion test; not one data key moved.
  current=json.loads(admin(['get','secret',h.NAME,'-n',h.NAMESPACE,'-o','json']).stdout)
  assert current['data']==secret['data']
  with pytest.raises(ValueError):h.prepare(e,base(),'b'*40)
 denied=subprocess.run(['kubectl','--kubeconfig',str(tokenfile),'get','secrets','-n',h.NAMESPACE],text=True,capture_output=True)
 assert denied.returncode!=0  # the fixture executor has no list/read-all authority
 # The very same production Executor.command must continue refusing a
 # product-owned Secret, before its real runner submits any API mutation.
 assert e.command.__func__ is SharedExecutor.command
 admin(['annotate','secret',h.NAME,'-n',h.NAMESPACE,'infra.pillars.io/installation=fixture-native-owner','--overwrite'])
 guard_patch=tmp_path/'owned-deny-patch.json';guard_patch.write_text(json.dumps([{'op':'test','path':'/metadata/uid','value':secret['metadata']['uid']}]))
 guard_patch.chmod(0o600);before_writes=e.writes
 try:
  with pytest.raises(Exception,match='network product owns'):
   e.command(['kubectl','patch','secret',h.NAME,'-n',h.NAMESPACE,'--type=json','--field-manager='+h.MANAGER,'--patch-file',str(guard_patch),'-o','name'])
 finally:guard_patch.unlink()
 assert e.writes==before_writes
 for path in tmp_path.glob('*.json'):
  assert SENTINEL not in path.read_text() and base64.b64encode(SENTINEL.encode()).decode() not in path.read_text()
 tokenfile.unlink()


def test_registered_profile_has_only_metadata_secret_and_hash_journal(tmp_path):
 import platform_root_initial as initial
 docs=initial.objects(h.PROFILE)
 assert {initial.object_identity(d) for d in docs}=={h.SECRET_ID,h.STATE_ID}
 secret=next(d for d in docs if d['kind']=='Secret')
 assert set(secret)=={'apiVersion','kind','metadata','type'} and secret['type']=='Opaque'
 spec=initial.contract(h.PROFILE)['spec']
 assert spec['authorization']['fieldManager']==h.MANAGER
 assert spec['authorization']['forceConflictObjects']==[]
 result=initial.compile_profile(h.PROFILE,tmp_path/'bundle')
 assert result


def test_registered_bundle_rejects_embedded_secret_data(tmp_path):
 import platform_root_initial as initial
 from unified_bundle import compile_bundle
 import yaml
 docs=initial.objects(h.PROFILE)
 next(d for d in docs if d['kind']=='Secret')['data']={'private':'Zml4dHVyZQ=='}
 with pytest.raises(ValueError,match='Secret payloads are forbidden'):
  compile_bundle(initial.contract(h.PROFILE),yaml.safe_dump_all(docs,sort_keys=False).encode())
