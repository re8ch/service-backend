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
import authentication_config_handoff as h
import platform_root_initial as initial
from unified_bundle import canonical,digest


def original():
    return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':h.NAME,'namespace':h.NAMESPACE,'uid':'fixed-cm','resourceVersion':'1',
        'labels':{'preserve':'yes'},'annotations':{h.ANNOTATION:'old-revision','other':'preserved'},'managedFields':[
        {'manager':h.OLD['data'],'operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1','fieldsV1':{'f:data':{'f:'+h.KEY:{}}}},
        {'manager':h.OLD['revision'],'operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1','fieldsV1':{'f:metadata':{'f:annotations':{'f:'+h.ANNOTATION:{}}}}}]},
        'data':{h.KEY:'old reviewed authentication','other':'preserved'}}


def daemonset():
    return {'apiVersion':'apps/v1','kind':'DaemonSet','metadata':{'name':h.DAEMONSET,'namespace':h.NAMESPACE,'uid':'fixed-ds','resourceVersion':'1'},'spec':{'fixture':'never mutated'}}


def base():
    return {'profile':h.PROFILE,'artifactDigest':'sha256:'+'a'*64,'sourceRevision':'b'*40,'publisherRun':'123',
        'approvalRef':h.POLICY,'ownershipRef':'audit://fixture','inventory':[h.CM_ID,h.STATE_ID],
        'contractDigest':'sha256:'+'c'*64,'target':{'credentialDigest':initial.OWNER_CREDENTIAL}}


def pointer(value,path):
    keys=[k.replace('~1','/').replace('~0','~') for k in path.split('/')[1:]]
    current=value
    for k in keys[:-1]:current=current[k]
    return current,keys[-1]


class Fake:
    def __init__(self):
        self.live={h.NAME:original(),h.DAEMONSET:daemonset()};self.writes=[];self.lose_patch=False;self.lose_receipt=False
    def command(self,argv,stdin=None,timeout=60):
        assert '--force-conflicts' not in argv
        verb=argv[1]
        if verb=='get':return SimpleNamespace(stdout=json.dumps(self.live[argv[3]]) if argv[3] in self.live else '')
        if verb=='apply':
            assert '--dry-run=server' in argv
            value=__import__('yaml').safe_load(stdin);assert value['kind']=='DaemonSet' and value['metadata']['name']==h.DAEMONSET
            return SimpleNamespace(stdout=json.dumps(value))
        if verb=='create':
            value=json.loads(stdin);name=value['metadata']['name'];assert name==h.STATE and name not in self.live
            value['metadata'].update(uid='state-uid',resourceVersion='1');self.live[name]=value;self.writes.append('journal-create')
            return SimpleNamespace(stdout=json.dumps(value))
        assert verb=='patch' and argv[2]=='configmap' and '--type=json' in argv
        name=argv[3];p=json.loads(Path(argv[argv.index('--patch-file')+1]).read_text());value=copy.deepcopy(self.live[name])
        for operation in p:
            obj,key=pointer(value,operation['path'])
            if operation['op']=='test':assert obj[key]==operation['value'],'API CAS precondition rejected'
            else:
                assert operation['op']=='replace' and 'managedFields' not in operation['path']
                obj[key]=operation['value']
        if '--dry-run=server' not in argv:
            value['metadata']['resourceVersion']=str(int(value['metadata']['resourceVersion'])+1)
            if name==h.NAME:
                assert [o['path'] for o in p if o['op']=='replace']==h.source_binding('b'*40)['mutationPaths']
                for e in value['metadata']['managedFields']:e['manager']=h.MANAGER
                # Kubernetes combines one Update manager's changed fields.
                value['metadata']['managedFields']=[{'manager':h.MANAGER,'operation':'Update','apiVersion':'v1','fieldsType':'FieldsV1','fieldsV1':{'f:data':{'f:'+h.KEY:{}},'f:metadata':{'f:annotations':{'f:'+h.ANNOTATION:{}}}}}]
                self.writes.append('authentication-patch')
            else:self.writes.append('receipt-patch')
            self.live[name]=value
            if name==h.NAME and self.lose_patch:self.lose_patch=False;raise RuntimeError('lost authentication response')
            if name==h.STATE and self.lose_receipt:self.lose_receipt=False;raise RuntimeError('lost receipt response')
        return SimpleNamespace(stdout=json.dumps(value))


def test_exact_cas_handoff_preserves_unrelated_and_original_daemonset(tmp_path):
    e=Fake();before=copy.deepcopy(e.live[h.DAEMONSET]);p=h.prepare(e,base(),'b'*40)
    result=h.execute(e,p,initial.contract(h.PROFILE),tmp_path)
    assert result['outcome']=='authentication-fields-handed-off' and result['authenticationMutation']
    assert e.writes==['journal-create','authentication-patch','receipt-patch'] and e.live[h.DAEMONSET]==before
    assert e.live[h.NAME]['data']['other']=='preserved' and e.live[h.NAME]['metadata']['labels']=={'preserve':'yes'}
    assert (tmp_path/'completed-in-flight.json').exists() and not (tmp_path/'in-flight.json').exists()
    p2=h.prepare(e,base(),'b'*40);assert p2==p
    assert not h.execute(e,p2,initial.contract(h.PROFILE),tmp_path)['authenticationMutation']
    assert e.writes==['journal-create','authentication-patch','receipt-patch']


@pytest.mark.parametrize('lost',['authentication','receipt'])
def test_lost_reply_inspects_and_persists_without_replaying_authentication(tmp_path,lost):
    e=Fake();p=h.prepare(e,base(),'b'*40);setattr(e,'lose_patch' if lost=='authentication' else 'lose_receipt',True)
    with pytest.raises(RuntimeError,match='lost'):h.execute(e,p,initial.contract(h.PROFILE),tmp_path)
    assert e.writes.count('authentication-patch')==1 and (tmp_path/'in-flight.json').exists()
    recovered=h.prepare(e,base(),'b'*40);assert recovered==p
    h.execute(e,recovered,initial.contract(h.PROFILE),tmp_path)
    assert e.writes.count('authentication-patch')==1 and e.writes.count('receipt-patch')==1


@pytest.mark.parametrize('fault',['uid','rv','data','revision','owner','unrelated','daemonset','approval','force','source'])
def test_drift_never_mutates_authentication(tmp_path,fault):
    e=Fake();p=h.prepare(e,base(),'b'*40);c=initial.contract(h.PROFILE)
    if fault=='uid':e.live[h.NAME]['metadata']['uid']='replaced'
    if fault=='rv':e.live[h.NAME]['metadata']['resourceVersion']='2'
    if fault=='data':e.live[h.NAME]['data'][h.KEY]='other'
    if fault=='revision':e.live[h.NAME]['metadata']['annotations'][h.ANNOTATION]='other'
    if fault=='owner':e.live[h.NAME]['metadata']['managedFields'][0]['manager']='unknown'
    if fault=='unrelated':e.live[h.NAME]['data']['other']='changed'
    if fault=='daemonset':e.live[h.DAEMONSET]['metadata']['uid']='replaced'
    if fault=='approval':p['approvalRef']='issue://other'
    if fault=='force':c['spec']['authorization']['forceConflictObjects']=[h.CM_ID]
    if fault=='source':p['authenticationHandoff']['source']['desiredDataDigest']='sha256:bad'
    with pytest.raises((ValueError,AssertionError)):h.execute(e,p,c,tmp_path)
    assert not e.writes


def test_prepared_but_unproven_outcome_never_reissues_patch(tmp_path):
    e=Fake();p=h.prepare(e,base(),'b'*40)
    e.live[h.STATE]={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':h.STATE,'namespace':h.NAMESPACE,'uid':'state','resourceVersion':'1'},
        'data':{'source.json':h.journal_descriptor(),'handoff.json':json.dumps({'phase':'prepared','plan':p,'patchDigest':'sha256:unknown'})}}
    with pytest.raises(ValueError,match='not proved'):h.prepare(e,base(),'b'*40)
    assert not e.writes


def test_initial_publication_is_fixed_and_force_free(tmp_path):
    initial.generate(check=True)
    initial.compile_profile(h.PROFILE,tmp_path/'artifact')
    c=initial.contract(h.PROFILE);assert c['spec']['authorization']['resources']==['core/ConfigMap']
    assert c['spec']['authorization']['objectNames']==sorted([h.NAME,h.STATE])
    assert not c['spec']['authorization']['forceConflictObjects']


def test_actual_loopback_api_nonforce_update_ownership_and_cas(monkeypatch,tmp_path):
    cfg=os.getenv('AUTH_CONFIG_HANDOFF_TEST_KUBECONFIG') or os.getenv('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not cfg:pytest.skip('requires explicit isolated loopback API')
    config=json.loads(subprocess.check_output(['kubectl','--kubeconfig',cfg,'config','view','--minify','-o','json']))
    assert config['current-context'] in {'kind-auth-config-handoff-4459','kind-codex-4140-handoff'}
    assert config['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    calls=[]
    class Local:
        lose_auth_once=False
        def command(self,argv,stdin=None,timeout=60):
            assert '--force-conflicts' not in argv
            result=subprocess.run(['kubectl','--kubeconfig',cfg,*argv[1:]],input=stdin,text=True,capture_output=True,check=True,timeout=timeout)
            if argv[1] in {'patch','create','apply'} and '--dry-run=server' not in argv:
                calls.append(argv)
                if self.lose_auth_once and argv[1:4]==['patch','configmap',h.NAME]:
                    self.lose_auth_once=False;raise RuntimeError('lost real API patch response')
            return result
    e=Local();old=original();old['metadata']={k:v for k,v in old['metadata'].items() if k not in {'uid','resourceVersion','managedFields'}};old['metadata']['annotations'][h.ANNOTATION]='initial-old'
    ds={'apiVersion':'apps/v1','kind':'DaemonSet','metadata':{'name':h.DAEMONSET,'namespace':h.NAMESPACE},'spec':{
        'selector':{'matchLabels':{'test':'auth-config-handoff'}},'template':{'metadata':{'labels':{'test':'auth-config-handoff'}},'spec':{
            'nodeSelector':{'auth-config-handoff.test/never-schedule':'true'},'containers':[{'name':'fixture','image':'registry.k8s.io/pause:3.10','volumeMounts':[{'name':'config','mountPath':'/fixture','readOnly':True}]}],
            'volumes':[{'name':'config','configMap':{'name':h.NAME}}]}}}}
    monkeypatch.setattr(h,'desired_daemonset',lambda:copy.deepcopy(ds))
    for kind,name in [('configmap',h.NAME),('configmap',h.STATE),('daemonset',h.DAEMONSET)]:
        exists=e.command(['kubectl','get',kind,name,'-n',h.NAMESPACE,'--ignore-not-found','-o','name']).stdout
        assert not exists,'isolated fixture target already exists'
    try:
        e.command(['kubectl','create','--field-manager='+h.OLD['data'],'-f','-'],stdin=json.dumps(old))
        e.command(['kubectl','patch','configmap',h.NAME,'-n',h.NAMESPACE,'--type=merge','--field-manager='+h.OLD['revision'],'-p',json.dumps({'metadata':{'annotations':{h.ANNOTATION:'old-revision'}}})])
        e.command(['kubectl','create','-f','-'],stdin=json.dumps(ds));calls.clear()
        p=h.prepare(e,base(),'b'*40);before=h.read(e,'daemonset',h.DAEMONSET)
        # A real API JSONPatch rejects a changed RV; no desired authentication write.
        stale=copy.deepcopy(p['authenticationHandoff']);cm=h.read(e,'configmap',h.NAME);ops=h.patch(cm,stale,'b'*40)
        e.command(['kubectl','annotate','configmap',h.NAME,'-n',h.NAMESPACE,'extra=changed'])
        path=tmp_path/'stale.json';path.write_text(json.dumps(ops))
        with pytest.raises(subprocess.CalledProcessError):e.command(['kubectl','patch','configmap',h.NAME,'-n',h.NAMESPACE,'--type=json','--patch-file',str(path)])
        calls.clear();p=h.prepare(e,base(),'b'*40);e.lose_auth_once=True
        with pytest.raises(RuntimeError,match='lost real API'):h.execute(e,p,initial.contract(h.PROFILE),tmp_path)
        assert (tmp_path/'in-flight.json').exists()
        recovered=h.prepare(e,base(),'b'*40);assert recovered==p
        result=h.execute(e,recovered,initial.contract(h.PROFILE),tmp_path)
        assert result['outcome']=='authentication-fields-handed-off' and not result['authenticationMutation']
        assert len([a for a in calls if a[1:4]==['patch','configmap',h.NAME]])==1
        after=h.read(e,'daemonset',h.DAEMONSET);assert before['metadata']['uid']==after['metadata']['uid'] and before['spec']==after['spec']
        assert h.read(e,'configmap',h.NAME)['data'][h.KEY]==h.desired_object()['data'][h.KEY]
        h.prepare(e,base(),'b'*40);h.execute(e,p,initial.contract(h.PROFILE),tmp_path)
        assert len([a for a in calls if a[1:4]==['patch','configmap',h.NAME]])==1
        # Normal non-force SSA can now adopt the same two values.
        desired=h.desired_object();desired['metadata']['annotations']={h.ANNOTATION:'b'*40}
        e.command(['kubectl','apply','--server-side','--field-manager='+h.MANAGER,'-f','-'],stdin=json.dumps(desired))
        desired['metadata']['annotations'][h.ANNOTATION]='c'*40
        desired['data'][h.KEY]+='\n'
        # Update/Apply are distinct manager identities. This one-shot profile
        # promises current-source convergence, not retirement for future values.
        with pytest.raises(subprocess.CalledProcessError):
            e.command(['kubectl','apply','--server-side','--dry-run=server','--field-manager='+h.MANAGER,'-f','-'],stdin=json.dumps(desired))
        assert not result['ssaOwnershipHandoffComplete'] and result['futureChangesRequireGuardedCAS']
    finally:
        for kind,name in [('configmap',h.NAME),('configmap',h.STATE),('daemonset',h.DAEMONSET)]:
            e.command(['kubectl','delete',kind,name,'-n',h.NAMESPACE,'--ignore-not-found','--wait=false'])


@pytest.mark.parametrize('fault',['name','namespace','resource','manager','descriptor'])
def test_exact_manager_schema_exception_cannot_be_used_by_other_contracts(tmp_path,fault):
    from unified_bundle import validate_schema
    c=initial.contract(h.PROFILE)
    if fault=='name':c['metadata']['name']='unreviewed'
    elif fault=='namespace':c['spec']['target']['namespace']='other'
    elif fault=='resource':c['spec']['authorization']['resources'].append('rbac.authorization.k8s.io/Role')
    elif fault=='manager':c['spec']['authorization']['fieldManager']='arbitrary-writer'
    else:
        e=Fake();p=h.prepare(e,base(),'b'*40);h.execute(e,p,c,tmp_path);e.live[h.STATE]['data']['source.json']='{}'
        with pytest.raises(ValueError,match='descriptor'):h.prepare(e,base(),'b'*40)
        return
    with pytest.raises(Exception):validate_schema(c,'release-contract.schema.json')


def test_penrose_authentication_denies_changed_baseline_and_owner(monkeypatch):
    profile = h.SCHEDULING_PROFILE
    fake = Fake()
    cm = fake.live[h.NAME]
    cm['metadata']['uid'] = h.IMMUTABLE_CM_UID
    cm['metadata']['annotations'][h.ANNOTATION] = h.SCHEDULING_REVISION
    for field in cm['metadata']['managedFields']:
        field['manager'] = 'strata-storage-invitation'
    args = (fake, {**base(), 'profile': profile}, 'b'*40, profile)
    with pytest.raises(ValueError, match='exact accepted customer baseline'):
        h.prepare(*args)
    monkeypatch.setattr(h, 'SCHEDULING_BASELINE', digest(cm['data'][h.KEY].encode()))
    plan = h.prepare(*args)
    assert plan['authenticationHandoff']['source']['desiredDataDigest'] == h.SCHEDULING_DIGEST
    cm['metadata']['managedFields'][0]['manager'] = 'other'
    with pytest.raises(ValueError, match='owners'):
        h.prepare(*args)
    assert not fake.writes
