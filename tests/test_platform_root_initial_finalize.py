"""Complete first-install checkpoints without replaying any desired-state write."""
import copy
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import platform_root_initial as initial
from unified_bundle import object_identity


@pytest.fixture
def admitted(monkeypatch,tmp_path):
    profile='initial-agent-town-codex-access'
    artifact=tmp_path/'artifact';initial.compile_profile(profile,artifact)
    plan={'profile':profile,'inventory':[object_identity(d) for d in initial.objects(profile)],'existingObjects':[{'object':initial.SUPERVISOR_BINDING,'uid':'uid-old-writer'}],'planHash':'sha256:original'}
    live={};writes=[]
    binding=copy.deepcopy(next(d for d in initial.objects(profile) if object_identity(d)==initial.SUPERVISOR_BINDING))
    binding['subjects']=[{'kind':'Group','name':'old-writer','apiGroup':'rbac.authorization.k8s.io'}]
    binding['metadata'].update(uid='uid-old-writer',resourceVersion='1');live[object_identity(binding)]=binding
    class Fake(initial.Executor):
        fail_confirm=False
        def command(self,argv,stdin=None,timeout=60):
            if argv[1]=='get':
                kind,name=argv[2:4]
                found=next((v for v in live.values() if v['kind'].lower()==kind.split('.')[0].lower() and v['metadata']['name']==name),None)
                if found is None and '--ignore-not-found' in argv:return SimpleNamespace(stdout='')
                assert found is not None,argv
                if any(a.startswith('jsonpath=') for a in argv):
                    return SimpleNamespace(stdout=found['metadata']['uid']+' '+found['metadata']['resourceVersion'],returncode=0)
                if self.fail_confirm and writes and writes[-1]=='accepted-state':
                    self.fail_confirm=False;raise RuntimeError('lost confirmation')
                return SimpleNamespace(stdout=json.dumps(found),returncode=0)
            if argv[1]=='apply':
                item=json.loads(stdin);identity=object_identity(item)
                item['metadata'].update(uid=live.get(identity,{}).get('metadata',{}).get('uid','uid-'+item['metadata']['name']),resourceVersion='1')
                if '--dry-run=server' not in argv:
                    for field in ('data','subjects'):
                        if item.get(field) in ({},[]):item.pop(field,None)
                    live[identity]=item;writes.append(identity)
                return SimpleNamespace(stdout=json.dumps(item))
            assert argv[1:3]==['patch','configmap'],argv
            item=next(v for v in live.values() if v['kind']=='ConfigMap' and v['metadata']['name']==argv[3])
            patch=json.loads(Path(argv[-1]).read_text())
            assert patch['metadata']['resourceVersion']==item['metadata']['resourceVersion']
            if patch['metadata'].get('uid'):assert patch['metadata']['uid']==item['metadata']['uid']
            item.setdefault('data',{}).update(patch['data']);item['metadata']['resourceVersion']=str(int(item['metadata']['resourceVersion'])+1)
            writes.append('accepted-state');return SimpleNamespace(stdout='{}')
    monkeypatch.setattr(initial,'STATE_ROOT',tmp_path/'state')
    monkeypatch.setattr(initial,'verified_source',lambda *_:None)
    monkeypatch.setattr(initial,'prepare',lambda *args: (setattr(args[-1],'supervisor_binding_uid','uid-old-writer') or copy.deepcopy(plan)))
    original_readback=initial.readback
    monkeypatch.setattr(initial,'readback',lambda *args: (_ for _ in ()).throw(ValueError('old empty map reader failed')))
    args=(profile,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/4140','audit://original',artifact)
    with pytest.raises(ValueError,match='old empty map'):
        initial.execute(*args,plan_hash=plan['planHash'],executor=Fake())
    monkeypatch.setattr(initial,'readback',original_readback)
    writes.clear()
    root=initial.STATE_ROOT/profile
    return SimpleNamespace(args=args,root=root,live=live,writes=writes,executor=Fake(),plan=plan)


def test_finalization_only_persists_exact_state_and_preserves_original_admission(admitted):
    a=admitted;old=(a.root/'in-flight.json').read_bytes()
    recovery=initial.finalization(*a.args,'b'*40,executor=a.executor)
    assert not a.writes and recovery['mutation']=='accepted-state-only'
    receipt=initial.finalization(*a.args,'b'*40,recovery['planHash'],executor=a.executor)
    assert receipt['outcome']=='finalized' and not receipt['consumerVerified'] and not receipt['runtimeHealthVerified']
    assert a.writes==['accepted-state']
    assert not (a.root/'in-flight.json').exists() and (a.root/'finalized-in-flight.json').read_bytes()==old
    a.writes.clear()
    again=initial.finalization(*a.args,'b'*40,executor=a.executor)
    assert again['alreadyPersisted']
    initial.finalization(*a.args,'b'*40,again['planHash'],executor=a.executor)
    assert not a.writes


@pytest.mark.parametrize('fault',['wrong-plan','partial','uid','live-uid','restored-writer','plan-tamper','missing-result','foreign-accepted','cm-payload','secret-payload','cluster','sequence'])
def test_recovery_faults_preserve_inflight_without_writes(admitted,fault):
    a=admitted
    if fault=='partial':
        p=a.root/'apply-result.json';d=json.loads(p.read_text());d['application']['status']='partial-or-unknown';p.write_text(json.dumps(d))
    elif fault in {'cluster','sequence'}:
        p=next((a.root/'apply/state').glob('*.json'));d=json.loads(p.read_text());d['clusterRef' if fault=='cluster' else 'sequence']='foreign' if fault=='cluster' else 99;p.write_text(json.dumps(d))
    elif fault=='uid':
        p=next((a.root/'apply/state').glob('*.json'));d=json.loads(p.read_text());d['objectRefs'][0]['uid']='replacement';p.write_text(json.dumps(d))
    elif fault=='live-uid':next(iter(a.live.values()))['metadata']['uid']='replacement'
    elif fault=='restored-writer':a.live[initial.SUPERVISOR_BINDING]['subjects']=[{'kind':'User','name':'unreviewed','apiGroup':'rbac.authorization.k8s.io'}]
    elif fault=='plan-tamper':(a.root/'in-flight.json').write_text('{}')
    elif fault=='missing-result':next((a.root/'apply/results').glob('*/*.json')).unlink()
    elif fault=='foreign-accepted':
        state=next(v for v in a.live.values() if v['kind']=='ConfigMap' and v['metadata']['name'].startswith('ssa-state-platform-root'))
        state['data']={'accepted-state.json':'{"appliedDigest":"foreign"}'}
    elif fault=='cm-payload':a.live['core/ConfigMap/tenant-infrastructure/agent-town-codex-config']['data']={'unexpected':'fixture'}
    elif fault=='secret-payload':a.live['core/Secret/tenant-infrastructure/agent-town-codex-aurora']['data']={'unexpected':'Zml4dHVyZQ=='}
    with pytest.raises((ValueError,FileNotFoundError)):
        initial.finalization(*a.args,'b'*40,'sha256:wrong' if fault=='wrong-plan' else None,executor=a.executor)
    assert not a.writes and (a.root/'in-flight.json').exists()


def test_lost_confirmation_recovers_without_second_state_mutation(admitted):
    a=admitted;p=initial.finalization(*a.args,'b'*40,executor=a.executor);a.executor.fail_confirm=True
    with pytest.raises(RuntimeError,match='lost confirmation'):
        initial.finalization(*a.args,'b'*40,p['planHash'],executor=a.executor)
    assert a.writes==['accepted-state'] and (a.root/'in-flight.json').exists()
    a.writes.clear();p=initial.finalization(*a.args,'b'*40,executor=a.executor)
    initial.finalization(*a.args,'b'*40,p['planHash'],executor=a.executor)
    assert not a.writes and not (a.root/'in-flight.json').exists()


def test_actual_api_omitted_empty_fields_and_uid_guards(monkeypatch):
    config=os.environ.get('INITIAL_FINALIZE_TEST_KUBECONFIG') or os.environ.get('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not config:pytest.skip('requires an explicitly selected isolated loopback API')
    cfg=json.loads(subprocess.check_output(['kubectl','--kubeconfig',config,'config','view','--minify','-o','json']))
    assert cfg['current-context'] in {'kind-codex-4140-handoff','kind-agenttown-finalize-4449'}
    assert cfg['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    class Local(initial.Executor):
        def command(self,argv,stdin=None,timeout=60):
            return subprocess.run(['kubectl','--kubeconfig',config,*argv[1:]],input=stdin,text=True,capture_output=True,check=True,timeout=timeout)
    e=Local();ns='initial-finalize-'+uuid.uuid4().hex[:10]
    e.command(['kubectl','create','namespace',ns])
    docs=[{'apiVersion':'v1','kind':k,'metadata':{'name':'empty','namespace':ns},'data':{}} for k in ('ConfigMap','Secret')]
    docs[1]['type']='Opaque'
    docs.append({'apiVersion':'rbac.authorization.k8s.io/v1','kind':'RoleBinding','metadata':{'name':'empty','namespace':ns},'subjects':[],
                 'roleRef':{'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':'nonexistent-no-authority'}})
    try:
        e.apply(copy.deepcopy(docs),'initial-finalize-test',False)
        monkeypatch.setattr(initial,'objects',lambda _:copy.deepcopy(docs))
        evidence=initial.readback(e,'api-fixture');uids={x['object']:x['uid'] for x in evidence}
        for kind in ('ConfigMap','Secret'):
            v=json.loads(e.command(['kubectl','get',kind,'empty','-n',ns,'-o','json']).stdout)
            assert 'data' not in v
            e.command(['kubectl','patch',kind,'empty','-n',ns,'--type=merge','-p',json.dumps({'data':{'unreviewed':'Zml4dHVyZQ==' if kind=='Secret' else 'fixture'}})])
            with pytest.raises(ValueError):initial.readback(e,'api-fixture',uids)
            e.command(['kubectl','patch',kind,'empty','-n',ns,'--type=merge','-p','{"data":null}'])
        binding=json.loads(e.command(['kubectl','get','rolebinding','empty','-n',ns,'-o','json']).stdout)
        assert 'subjects' not in binding
        e.command(['kubectl','patch','rolebinding','empty','-n',ns,'--type=merge','-p','{"subjects":[{"kind":"User","name":"unreviewed","apiGroup":"rbac.authorization.k8s.io"}]}'])
        with pytest.raises(ValueError):initial.readback(e,'api-fixture',uids)
        e.command(['kubectl','patch','rolebinding','empty','-n',ns,'--type=merge','-p','{"subjects":null}'])
        e.command(['kubectl','delete','configmap','empty','-n',ns])
        e.apply([copy.deepcopy(docs[0])],'initial-finalize-test',False)
        with pytest.raises(ValueError,match='replaced'):initial.readback(e,'api-fixture',uids)
    finally:
        e.command(['kubectl','delete','namespace',ns,'--wait=false'])


def test_actual_api_applied_checkpoint_finalizes_without_object_replay(monkeypatch,tmp_path):
    config=os.environ.get('INITIAL_FINALIZE_TEST_KUBECONFIG') or os.environ.get('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not config:pytest.skip('requires explicitly selected isolated loopback API')
    cfg=json.loads(subprocess.check_output(['kubectl','--kubeconfig',config,'config','view','--minify','-o','json']))
    assert cfg['current-context'] in {'kind-codex-4140-handoff','kind-agenttown-finalize-4449'}
    assert cfg['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    writes=[]
    class Local(initial.Executor):
        def command(self,argv,stdin=None,timeout=60):
            result=subprocess.run(['kubectl','--kubeconfig',config,*argv[1:]],input=stdin,text=True,capture_output=True,check=True,timeout=timeout)
            if argv[1] in ('apply','patch','delete') and '--dry-run=server' not in argv:writes.append(argv)
            return result
    e=Local();ns='tenant-infrastructure'
    observed=e.command(['kubectl','get','namespace',ns,'--ignore-not-found','-o','json'])
    if observed.stdout.strip():pytest.skip('fixture namespace is owned by another test')
    e.command(['kubectl','create','namespace',ns])
    profile='initial-agent-town-codex-access';artifact=tmp_path/'artifact';initial.compile_profile(profile,artifact)
    binding=copy.deepcopy(next(d for d in initial.objects(profile) if object_identity(d)==initial.SUPERVISOR_BINDING))
    binding['subjects']=[{'kind':'Group','name':'old-fixture-writer','apiGroup':'rbac.authorization.k8s.io'}]
    e.command(['kubectl','apply','-f','-'],json.dumps(binding))
    binding=json.loads(e.command(['kubectl','get','rolebinding',binding['metadata']['name'],'-n',ns,'-o','json']).stdout)
    uid=binding['metadata']['uid'];plan={'profile':profile,'inventory':[object_identity(d) for d in initial.objects(profile)],
        'existingObjects':[{'object':initial.SUPERVISOR_BINDING,'uid':uid}],'planHash':'sha256:api-original'}
    monkeypatch.setattr(initial,'STATE_ROOT',tmp_path/'state')
    monkeypatch.setattr(initial,'verified_source',lambda *_:None)
    monkeypatch.setattr(initial,'prepare',lambda *args:(setattr(args[-1],'supervisor_binding_uid',uid) or copy.deepcopy(plan)))
    original=initial.readback
    monkeypatch.setattr(initial,'readback',lambda *args:(_ for _ in ()).throw(ValueError('interrupted old reader')))
    args=(profile,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/4140','audit://local-api',artifact)
    try:
        with pytest.raises(ValueError,match='interrupted old reader'):
            initial.execute(*args,plan['planHash'],executor=e)
        monkeypatch.setattr(initial,'readback',original);writes.clear()
        p=initial.finalization(*args,'b'*40,executor=e)
        assert not writes
        initial.finalization(*args,'b'*40,p['planHash'],executor=e)
        assert len(writes)==1 and writes[0][1:3]==['patch','configmap']
        assert writes[0][3]=='ssa-state-platform-root-initial-agent-town-codex-access'
        writes.clear();p=initial.finalization(*args,'b'*40,executor=e)
        initial.finalization(*args,'b'*40,p['planHash'],executor=e);assert not writes
        e.command(['kubectl','delete','configmap','agent-town-codex-config','-n',ns])
        desired=next(d for d in initial.objects(profile) if d['kind']=='ConfigMap' and d['metadata']['name']=='agent-town-codex-config')
        e.command(['kubectl','apply','-f','-'],json.dumps(desired));writes.clear()
        with pytest.raises(ValueError,match='replaced'):
            initial.finalization(*args,'b'*40,executor=e)
        assert not writes
    finally:
        e.command(['kubectl','delete','namespace',ns,'--wait=false'])


def test_tenant_schema_finalization_only_writes_checkpoint(tmp_path, monkeypatch):
    import operation_materialize

    cap = initial.tenant_limit
    profile = cap.SCHEMA
    artifact = tmp_path / "artifact"
    initial.compile_profile(profile, artifact)
    plan = {"profile": profile, "planHash": cap.SCHEMA_PLAN,
            "existingObjects": [{"object": cap.CRD, "uid": cap.CRD_UID}],
            "inventory": [object_identity(obj) for obj in initial.objects(profile)]}
    args = (profile, "sha256:" + "a"*64, "a"*40, "1", initial.EXACT_APPROVALS[profile],
            "audit://re8ch/service-backend/6113/" + profile, artifact)
    monkeypatch.setattr(operation_materialize.uuid, "uuid4", lambda: cap.SCHEMA_OPERATION)
    monkeypatch.setattr(initial, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(initial, "verified_source", lambda *_: None)
    monkeypatch.setattr(initial, "prepare", lambda *a, **kw: plan)
    crd = cap.desired(cap.SCHEMA)
    crd["metadata"]["resourceVersion"] = "52"
    crd["status"] = {"conditions": [{"type": c, "status": "True"} for c in ("NamesAccepted", "Established")]}
    schema = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
    schema["required"] = ["spec"]
    before = cap.desired(cap.REVERT)
    before["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["required"] = ["spec"]
    monkeypatch.setattr(cap, "SCHEMA_BASE", cap.fingerprint(before["spec"]))
    writes = []
    cm = {}

    class Fake(initial.Executor):
        limit_uid = cap.CRD_UID

        def command(self, argv, stdin=None, timeout=60):
            if argv[1] == "get":
                result = crd if argv[2] == "CustomResourceDefinition" else cm
                if not result:
                    assert "--ignore-not-found" in argv
                    return SimpleNamespace(stdout="")
            elif argv[1] == "apply":
                result = json.loads(stdin)
                assert result["kind"] == "ConfigMap"
                result["metadata"].update(uid=cap.SCHEMA_STATE_UID, resourceVersion="2")
                if "--dry-run=server" not in argv:
                    cm.update(result)
                    writes.append("create")
            else:
                assert argv[1:4] == ["patch", "configmap", "ssa-state-platform-root-initial-tenant-schema"]
                patch = json.loads(Path(argv[-1]).read_text())
                for field in ("uid", "resourceVersion"):
                    assert patch["metadata"][field] == cm["metadata"][field]
                assert set(patch["data"]) == {"accepted-state.json", "last-result.json", "initial-existing-objects.json"}
                cm.update(data=patch["data"])
                writes.append("checkpoint")
                result = cm
            return SimpleNamespace(stdout=json.dumps(result), returncode=0)

    executor = Fake()
    with monkeypatch.context() as m:
        m.setattr(cap, "patch", lambda *_: None)
        def interrupted(*_):
            raise RuntimeError("interrupted")
        m.setattr(initial, "readback", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            initial.execute(*args, plan["planHash"], executor=executor)
    assert writes == ["create"]
    writes.clear()

    def finalize(key=None):
        return initial.finalization(*args, "b"*40, key, executor=executor)

    with pytest.raises(ValueError, match="reviewed applied"):
        finalize()
    monkeypatch.setattr(cap, "SCHEMA_EVIDENCE", {
        path: cap.hashlib.sha256((tmp_path / profile / path).read_bytes()).hexdigest()
        for path in cap.SCHEMA_EVIDENCE})
    for obj, key, value, reason in [
        (schema, "required", [], "complete reviewed spec"),
        (crd["status"], "conditions", [], "not established"),
        (cm, "data", {"unrelated": "data"}, "checkpoint"),
        (cm["metadata"], "uid", "replaced", "replaced"),
    ]:
        with monkeypatch.context() as m:
            m.setitem(obj, key, value)
            with pytest.raises(ValueError, match=reason):
                finalize()
    recovery = finalize()
    with pytest.raises(ValueError, match="plan hash"):
        finalize("wrong")
    assert not writes
    assert finalize(recovery["planHash"])["outcome"] == "finalized"
    assert json.loads(cm["data"]["initial-existing-objects.json"]) == {cap.CRD: cap.CRD_UID}
    assert finalize(finalize()["planHash"])["alreadyPersisted"]
    assert writes == ["checkpoint"]
