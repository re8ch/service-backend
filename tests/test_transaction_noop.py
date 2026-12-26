"""Real journal/HTTP/readback adapters; verification never dispatches execution."""
import copy
import datetime as dt
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'operations/cloud-platform'), str(ROOT/'operations/gitops-intent'), str(ROOT/'operations/releases')]
from transaction_noop import NoopComparison, VerificationPending
from transaction_noop_readback import compare
from transaction_consumer_runtime import collect
from unified_bundle import canonical, compile_bundle, digest
from test_transaction_consumer_runtime import ConsumerService, NOW, D, ATTEMPT, UID, JOBUID
import yaml


def fixed():
    contract = yaml.safe_load((ROOT/'contracts/releases/api-conformance-runner-projection.yaml').read_text())
    desired = {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'api-conformance-runner-projection-contract','namespace':'api-conformance-runners'},'data':{'authority':'flux-system-policy-boundary'}}
    archive, manifest = compile_bundle(contract,json.dumps(desired).encode())
    inputs = {'releaseId':contract['metadata']['name'],'namespace':'api-conformance-runners','clusterRef':'re8ch',
              'clusterBindingDigest':json.loads((ROOT/'operations/releases/transaction-closures/api-conformance-runner-projection.json').read_text())['scope']['clusterBindingDigest'],'authority':'api-conformance','contractDigest':manifest['contractDigest'],
              'artifact':{'reference':'oci://ghcr.io/re8ch/service-backend-release/api-conformance-runner-projection@'+D,
                          'payloadDigest':digest(archive),'sourceCommit':'a'*40,'signer':contract['spec']['provenance']['signer'],
                          'issuer':contract['spec']['provenance']['issuer']},'inventory':manifest['inventory'],
              'dependencyLockDigest':D,'consumerExpectation':{'kind':'release-projection','schemaHash':'c'*64}}
    from dependency_closure import Resolver
    graph=json.loads((ROOT/'operations/releases/transaction-closures/api-conformance-runner-projection.json').read_text())
    inputs['consumerExpectation']=graph['consumerExpectation']
    inputs['dependencyLockDigest']=Resolver(lambda key:canonical(graph['nodes'][key])).resolve(graph['selectedContract'],D,graph['scope'])['lockDigest']
    state = {'schemaVersion':'delivery.re8ch.com/accepted-state/v1alpha1','releaseId':inputs['releaseId'],
             'clusterRef':'re8ch','clusterBindingDigest':inputs['clusterBindingDigest'].removeprefix('sha256:'),'lastOperationId':'11111111-2222-4333-8444-555555555555',
             'requestDigest':D,'bundleReference':inputs['artifact']['reference'].rsplit('@',1)[0],
             'payloadDigest':inputs['artifact']['payloadDigest'],'appliedDigest':D,'acceptedDigest':D,
             'inventoryDigest':manifest['inventoryDigest'],'inventory':manifest['inventory'],
             'objectRefs':[{'apiVersion':'v1','kind':'ConfigMap','namespace':'api-conformance-runners','name':desired['metadata']['name']}],
             'sequence':1,'updatedAt':NOW.isoformat(),'blocked':False}
    desired['metadata'].update(uid=UID,managedFields=[{'manager':contract['spec']['authorization']['fieldManager'],
        'operation':'Apply','fieldsV1':{'f:data':{'f:authority':{}}}}])
    envelope={'metadata':{'uid':JOBUID,'name':'re8ch-release-state-api-conformance-runner-projection','namespace':'api-conformance-runners'},'data':{'accepted-state.json':json.dumps(state)}}
    return inputs,desired,envelope


class LiveService(ConsumerService):
    def __init__(self, inputs, attempt, projection, envelope):
        super().__init__(inputs,attempt)
        self.projection,self.envelope=projection,envelope
    def kubectl_exec(self,argv,stdin=None,timeout=None):
        if argv[:2]==['get','configmap']:
            value=self.envelope if argv[2].startswith('re8ch-release-state-') else self.projection
            value=copy.deepcopy(value)
            # Match real kubectl's client-side managedFields filtering.
            if '--show-managed-fields=true' not in argv:value['metadata'].pop('managedFields',None)
            return {'exitCode':0,'stdout':json.dumps(value)}
        result=super().kubectl_exec(argv,stdin,timeout)
        if self.run and self.run.get('status',{}).get('releaseProjectionProof'):
            if argv[0]=='create' and getattr(self,'clock',None):
                created=self.clock().isoformat()
                self.run['metadata']['creationTimestamp']=created
                self.run['status']['releaseProjectionProof'].update(runCreatedAt=created,startedAt=created,observedAt=created)
            self.run['status']['releaseProjectionProof']['schemaHash']=self.inputs['consumerExpectation']['schemaHash']
            result['stdout']=json.dumps(self.run)
        return result
    def cluster_bindings(self):
        return type('Bindings',(),{'resolve':lambda _,ref:{'bindingDigest':self.inputs['clusterBindingDigest'].removeprefix('sha256:')}})()


def transaction():
    inputs,projection,envelope=fixed()
    attempt={'id':ATTEMPT,'startedAt':(NOW-dt.timedelta(minutes=10)).isoformat(),'runRef':'run-1','state':'Applied'}
    tx={'transactionId':'txn_'+'a'*64,'transactionDigest':D,'inputs':inputs,'attempts':[attempt],
        'verification':{'observedAt':(NOW-dt.timedelta(minutes=5)).isoformat()}}
    return tx,LiveService(inputs,attempt,projection,envelope)


def test_actual_fixed_payload_accepted_state_and_ssa_ownership_compare():
    tx,service=transaction()
    assert compare(service,ROOT,tx['inputs']).startswith('sha256:')
    # Actual accepted-state binding is bare hex; inputs bind sha256-prefixed.
    assert json.loads(service.envelope['data']['accepted-state.json'])['clusterBindingDigest']==tx['inputs']['clusterBindingDigest'].removeprefix('sha256:')


@pytest.mark.parametrize('fault',['blocked','wrong-reference','wrong-inventory','data','manager','binding','object-ref','missing-uid'])
def test_live_drift_denies_before_any_probe_creation(fault):
    tx,service=transaction();state=json.loads(service.envelope['data']['accepted-state.json'])
    if fault=='blocked':state['blocked']=True
    elif fault=='wrong-reference':state['bundleReference']='oci://ghcr.io/other/release'
    elif fault=='wrong-inventory':state['inventoryDigest']='sha256:'+'e'*64
    elif fault=='binding':state['clusterBindingDigest']='e'*64
    elif fault=='object-ref':state['objectRefs'][0]['name']='other'
    elif fault=='data':service.projection['data']['authority']='drift'
    elif fault=='manager':service.projection['metadata']['managedFields'][0]['manager']='other'
    elif fault=='missing-uid':service.projection['metadata'].pop('uid')
    service.envelope['data']['accepted-state.json']=json.dumps(state)
    with pytest.raises(ValueError):
        collect(service,tx['inputs'],D,tx['attempts'][-1],verification={'id':'d'*64,'allowCreate':True},repository_root=ROOT)
    assert not service.calls


def test_expired_proof_creates_one_independent_verification_run_and_replays(tmp_path):
    tx,service=transaction();before=copy.deepcopy(tx['attempts']);calls=[]
    def consumer(current,verification):
        calls.append(dict(verification))
        return collect(service,current['inputs'],D,current['attempts'][-1],verification=verification,repository_root=ROOT)
    adapter=NoopComparison(tmp_path/'db',consumer,now=lambda:NOW)
    first=adapter.for_request('request-00000001')(tx)
    assert first['observedAt']==NOW.isoformat()
    assert adapter.for_request('request-00000001')(tx)==first
    assert [x['allowCreate'] for x in calls]==[True,False]
    assert len([a for a,b in service.calls if a[0]=='create'])==1
    assert service.run['metadata']['name'].startswith('release-projection-check-')
    assert service.run['spec']['releaseProjection']['attemptId']==ATTEMPT
    assert tx['attempts']==before


def test_fresh_original_proof_is_not_freshened_or_recreated(tmp_path):
    tx,service=transaction()
    original=collect(service,tx['inputs'],D,tx['attempts'][-1]);tx['verification']=original
    def consumer(current,verification):return collect(service,current['inputs'],D,current['attempts'][-1],verification=verification,repository_root=ROOT)
    actual=NoopComparison(tmp_path/'db',consumer,now=lambda:NOW).for_request('request-fresh001')(tx)
    assert actual['observedAt']==original['observedAt'] and actual==original
    assert len([a for a,b in service.calls if a[0]=='create'])==1


def test_unknown_submission_polls_same_identity_without_new_create_after_restart(tmp_path):
    tx,service=transaction();seen=[]
    def consumer(current,verification):
        seen.append(dict(verification))
        if len(seen)==1:raise TimeoutError('response lost')
        return {'pending':True,'snapshotDigest':D,'runRef':'same-run'}
    db=tmp_path/'db'
    for _ in range(2):
        with pytest.raises(VerificationPending):NoopComparison(db,consumer,now=lambda:NOW).for_request('request-unknown1')(tx)
    assert seen[0]['id']==seen[1]['id'] and [x['allowCreate'] for x in seen]==[True,False]


def test_terminal_denial_and_expired_completed_proof_block_same_key(tmp_path):
    tx,_=transaction();calls=[]
    def consumer(current,verification):calls.append(verification);raise ValueError('denied')
    adapter=NoopComparison(tmp_path/'db',consumer,now=lambda:NOW)
    for _ in range(2):
        with pytest.raises(ValueError):adapter.for_request('request-denied01')(tx)
    assert len(calls)==1 and adapter.status(tx['transactionId'])['state']=='Blocked'


@pytest.mark.parametrize('write_order',['pending-first','blocked-first'])
def test_concurrent_changed_snapshots_cannot_overwrite_cas(tmp_path,monkeypatch,write_order):
    import sqlite3
    tx,_=transaction();barrier=threading.Barrier(2);results=[];first_snapshots=[]
    pending_saved=threading.Event();blocked_saved=threading.Event()
    record=NoopComparison.record
    def ordered_record(db,request_id,report,*,failed=False):
        # Pause after the winning snapshot CAS, not before either live read.
        if report['state']=='Pending':
            first_snapshots.append((threading.current_thread().name,db.execute(
                'SELECT live_snapshot FROM release_noop_verifications WHERE request_id=?',(request_id,)).fetchone()[0]))
            if write_order=='blocked-first':assert blocked_saved.wait(timeout=5)
            record(db,request_id,report,failed=failed)
            pending_saved.set()
        else:
            if write_order=='pending-first':assert pending_saved.wait(timeout=5)
            record(db,request_id,report,failed=failed)
            blocked_saved.set()
    monkeypatch.setattr(NoopComparison,'record',staticmethod(ordered_record))
    def consumer(current,verification):
        barrier.wait(timeout=5)
        return {'pending':True,'snapshotDigest':threading.current_thread().name,'runRef':'same-run'}
    adapter=NoopComparison(tmp_path/'db',consumer,now=lambda:NOW)
    def worker():
        try:adapter.for_request('request-concurrent')(tx)
        except Exception as error:results.append(type(error))
    threads=[threading.Thread(target=worker,name=str(i)) for i in range(2)]
    for t in threads:t.start()
    for t in threads:t.join(timeout=8)
    assert all(not t.is_alive() for t in threads)
    expected=[ValueError,VerificationPending] if write_order=='pending-first' else [ValueError,ValueError]
    assert sorted(x.__name__ for x in results)==sorted(x.__name__ for x in expected)
    assert len(first_snapshots)==1
    winner,snapshot=first_snapshots[0]
    assert snapshot==winner
    assert adapter.status(tx['transactionId'])['state']=='Blocked'
    with sqlite3.connect(tmp_path/'db') as db:
        row=db.execute('SELECT request_id,live_snapshot,failure,report,run_ref FROM release_noop_verifications').fetchall()
        assert len(row)==1
        request_id,live_snapshot,failure,report,run_ref=row[0]
        assert live_snapshot==snapshot and failure==1 and run_ref=='same-run'
        assert json.loads(report)=={'state':'Blocked','blockers':['live-snapshot-changed']}
        # Neither a late Pending nor a late success may revive a failed CAS.
        for state in ['Pending','ProofAvailable']:
            with pytest.raises(ValueError,match='concurrently blocked'):
                record(db,request_id,{'state':state})
        assert db.execute('SELECT request_id,live_snapshot,failure,report,run_ref FROM release_noop_verifications').fetchall()==row
    with pytest.raises(ValueError,match='key changed or failed'):
        adapter.for_request('request-concurrent')(tx)
    assert adapter.status(tx['transactionId'])['state']=='Blocked'


def test_actual_local_kubernetes_managed_fields_and_recreated_uid(tmp_path):
    import os, subprocess, urllib.parse
    kubeconfig=os.getenv('HANDOFF_TEST_KUBECONFIG')
    if not kubeconfig:pytest.skip('real local API test requires HANDOFF_TEST_KUBECONFIG')
    context='kind-codex-4140-handoff'
    base=['kubectl','--kubeconfig',kubeconfig,'--context',context]
    server=subprocess.check_output([*base,'config','view','--minify','-o','jsonpath={.clusters[0].cluster.server}'],text=True)
    assert urllib.parse.urlsplit(server).hostname in {'127.0.0.1','localhost'},'test may only use loopback local Kubernetes'
    namespace='api-conformance-runners'
    assert not subprocess.check_output([*base,'get','namespace',namespace,'--ignore-not-found','-o','name'],text=True).strip(),'refuse to modify an existing test namespace'
    subprocess.run([*base,'create','namespace',namespace],check=True,capture_output=True)
    namespace_uid=subprocess.check_output([*base,'get','namespace',namespace,'-o','jsonpath={.metadata.uid}'],text=True)
    tx,service=transaction()
    projection=copy.deepcopy(service.projection);projection['metadata'].pop('uid');projection['metadata'].pop('managedFields')
    envelope=copy.deepcopy(service.envelope);envelope['apiVersion']='v1';envelope['kind']='ConfigMap';envelope['metadata'].pop('uid')
    manager='re8ch-release/api-conformance-runner-projection'
    def apply(value):subprocess.run([*base,'apply','--server-side','--field-manager='+manager,'-f','-'],input=json.dumps(value),text=True,check=True,capture_output=True)
    class LocalTarget:
        def kubectl_exec(self,argv,timeout=None):
            result=subprocess.run([*base,*argv],capture_output=True,text=True,timeout=timeout)
            return {'exitCode':result.returncode,'stdout':result.stdout}
    try:
        apply(projection);apply(envelope)
        first=compare(LocalTarget(),ROOT,tx['inputs'])
        hidden=json.loads(subprocess.check_output([*base,'get','configmap',projection['metadata']['name'],'-n',namespace,'-o','json'],text=True))
        assert 'managedFields' not in hidden['metadata']
        subprocess.run([*base,'annotate','configmap',projection['metadata']['name'],'-n',namespace,'unowned-note=changed'],check=True,capture_output=True)
        assert compare(LocalTarget(),ROOT,tx['inputs'])==first,'unowned annotation must not change no-op identity'
        projection['data']['authority']='drift';apply(projection)
        with pytest.raises(ValueError,match='projection drift'):compare(LocalTarget(),ROOT,tx['inputs'])
        projection['data']['authority']='flux-system-policy-boundary';apply(projection)
        subprocess.run([*base,'delete','configmap',projection['metadata']['name'],'-n',namespace],check=True,capture_output=True)
        apply(projection)
        assert compare(LocalTarget(),ROOT,tx['inputs'])!=first,'recreated object must change bound snapshot'
    finally:
        current=subprocess.check_output([*base,'get','namespace',namespace,'-o','jsonpath={.metadata.uid}'],text=True)
        assert current==namespace_uid
        subprocess.run([*base,'delete','namespace',namespace,'--wait=true'],check=True,capture_output=True)


def test_configured_journal_http_resume_runs_real_main_adapter_and_polls_once(tmp_path,monkeypatch):
    import contextlib, importlib.util, urllib.request, urllib.error
    from http.server import ThreadingHTTPServer
    from cloud_operations import Store
    from release_transaction import Transactions
    import transaction_api
    # Model a slow suite without sleeping: collection was two minutes ago,
    # while the controller creates its verification Run at execution time.
    collected_at=dt.datetime.now(dt.timezone.utc)-dt.timedelta(seconds=120)
    monkeypatch.setattr(sys.modules[ConsumerService.__module__],'NOW',collected_at)
    monkeypatch.setattr(sys.modules[__name__],'NOW',collected_at)
    tx,service=transaction();db=tmp_path/'journal.sqlite'
    store=Store(db);journal=Transactions(store,now=lambda:NOW)
    value=journal.create('admin',tx['inputs']);tid=value['transactionId'];dg=value['transactionDigest']
    journal.advance('admin',tid,'Validated','validated');journal.advance('admin',tid,'Signed','signed')
    journal.preflight('admin',tid,{'transactionDigest':dg,'dependencyLockDigest':tx['inputs']['dependencyLockDigest'],
        'observedAt':NOW.isoformat(),'expiresAt':(NOW+dt.timedelta(minutes=2)).isoformat(),'evidenceRef':'trusted-preflight','blockers':[]})
    attempt=journal.resume('admin',tid,dg,'initial-request-001')['attempt']
    journal.result('admin',tid,attempt['id'],'applied','trusted-executor')
    original=collect(service,tx['inputs'],dg,attempt)
    journal.verify('admin',tid,original)
    with journal.edit('admin',tid) as value:value['verification']['observedAt']=(NOW-dt.timedelta(minutes=5)).isoformat()
    before=journal.status('admin',tid)['attempts'];store.connection.close()
    service.run=None;service.calls=[]
    # Controller evidence is minted when this Run is created, not when pytest
    # collected the module (the complete suite can take longer than 60 seconds).
    service.clock=lambda:dt.datetime.now(dt.timezone.utc)
    saved_exec=service.kubectl_exec
    def pending_exec(argv,stdin=None,timeout=None):
        result=saved_exec(argv,stdin,timeout)
        if argv[0]=='create':
            service.run['status']['phase']='Running';result['stdout']=json.dumps(service.run)
        return result
    service.kubectl_exec=pending_exec
    spec=importlib.util.spec_from_file_location('noop_http_server',ROOT/'operations/cloud-platform/server.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    monkeypatch.setattr(module,'WORKSPACE_ROOT',ROOT)
    monkeypatch.setattr(module,'authenticate',lambda header,**kw:module.Identity('human',(module.ADMIN_GROUP,)) if header=='Bearer admin' else None)
    monkeypatch.setenv('GITOPS_TRANSACTION_DATABASE',str(db));monkeypatch.delenv('GITOPS_TRANSACTION_ROLE',raising=False)
    monkeypatch.setattr(transaction_api,'metadata_binding',lambda _:service.cluster_bindings().resolve('re8ch'))
    httpd=ThreadingHTTPServer(('127.0.0.1',0),module.Handler);httpd.service=service
    origin='http://127.0.0.1:'+str(httpd.server_port)
    monkeypatch.setattr(transaction_api.RuntimeConsumer,'ORIGIN',origin)
    httpd.transaction_api_factory=lambda:transaction_api.configured_api(service,ROOT,'Bearer admin')
    thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
    def request(body=None):
        path='/v1/gitops/transactions/'+tid+('/resume' if body else '')
        req=urllib.request.Request(origin+path,data=json.dumps(body).encode() if body else None,headers={'Authorization':'Bearer admin'})
        with urllib.request.urlopen(req,timeout=10) as response:return response.status,json.load(response)
    body={'transactionDigest':dg,'idempotencyKey':'human-noop-request-001'}
    try:
        status,pending=request(body)
        assert status==202 and pending['disposition']=='verification-pending'
        assert pending['state']=='ConsumerVerified' and pending['noopVerification']['state']=='Pending'
        assert pending['noopVerification']['elapsedSeconds']>=0
        assert request()[1]['noopVerification']['state']=='Pending'
        assert request(body)[0]==202
        assert len([a for a,b in service.calls if a[0]=='create'])==1
        service.run['status']['phase']='Succeeded'
        status,done=request(body)
        assert status==200 and done['disposition']=='no-op' and done['attempts']==before
        minted=dt.datetime.fromisoformat(service.run['status']['releaseProjectionProof']['observedAt'])
        assert (minted-collected_at).total_seconds()>=120
        assert request()[1]['attempts']==before
        assert len([a for a,b in service.calls if a[0]=='create'])==1
        assert all(a[0] in {'get','create'} for a,b in service.calls)
    finally:httpd.shutdown();thread.join();httpd.server_close()


def test_vanished_verification_run_is_unknown_and_never_recreated(tmp_path):
    tx,service=transaction()
    def consumer(current,verification):return collect(service,current['inputs'],D,current['attempts'][-1],verification=verification,repository_root=ROOT)
    adapter=NoopComparison(tmp_path/'db',consumer,now=lambda:NOW)
    adapter.for_request('request-vanished01')(tx)
    service.run=None
    for _ in range(2):
        with pytest.raises(VerificationPending) as pending:adapter.for_request('request-vanished01')(tx)
        assert pending.value.report['state']=='OutcomeUnknown'
    assert len([a for a,b in service.calls if a[0]=='create'])==1


def test_completed_but_expired_new_verification_requires_explicit_new_key(tmp_path):
    tx,service=transaction()
    def consumer(current,verification):
        report=collect(service,current['inputs'],D,current['attempts'][-1],verification=verification,repository_root=ROOT)
        report['observedAt']=(NOW-dt.timedelta(seconds=61)).isoformat()
        return report
    adapter=NoopComparison(tmp_path/'db',consumer,now=lambda:NOW)
    for _ in range(2):
        with pytest.raises(ValueError):adapter.for_request('request-expired01')(tx)
    assert len([a for a,b in service.calls if a[0]=='create'])==1
    assert adapter.status(tx['transactionId'])['state']=='Blocked'


def test_recreated_verification_run_uid_cannot_replace_same_request(tmp_path):
    tx,service=transaction()
    def consumer(current,verification):return collect(service,current['inputs'],D,current['attempts'][-1],verification=verification,repository_root=ROOT)
    adapter=NoopComparison(tmp_path/'db',consumer,now=lambda:NOW)
    adapter.for_request('request-recreated01')(tx)
    service.run['metadata']['uid']='99999999-2222-4333-8444-555555555555'
    service.run['status']['releaseProjectionProof']['runUid']=service.run['metadata']['uid']
    with pytest.raises(ValueError):adapter.for_request('request-recreated01')(tx)


@pytest.mark.parametrize('initial_unknown',[False,True])
def test_known_verification_uid_survives_unknown_response_and_name_only_ref(tmp_path,initial_unknown):
    tx,_=transaction();responses=[]
    name='apiconformance://api-conformance-system/release-projection-check-'+'d'*32
    known=name+'/'+UID;other=name+'/'+JOBUID
    if initial_unknown:responses.append({'pending':True,'state':'OutcomeUnknown','snapshotDigest':D,'runRef':name})
    responses.extend([{'pending':True,'snapshotDigest':D,'runRef':known},TimeoutError(),
                      {'pending':True,'snapshotDigest':D,'runRef':other}])
    def consumer(*args):
        result=responses.pop(0)
        if isinstance(result,Exception):raise result
        return result
    adapter=NoopComparison(tmp_path/'db',consumer,now=lambda:NOW)
    key='request-persistent-uid'
    if initial_unknown:
        with pytest.raises(VerificationPending):adapter.for_request(key)(tx)
    with pytest.raises(VerificationPending):adapter.for_request(key)(tx)
    assert adapter.status(tx['transactionId'])['runRef']==known
    with pytest.raises(VerificationPending):adapter.for_request(key)(tx)
    assert adapter.status(tx['transactionId'])['runRef']==known
    with pytest.raises(ValueError):adapter.for_request(key)(tx)


def test_fresh_fast_path_key_cannot_turn_into_a_new_job_after_expiry(tmp_path):
    tx,service=transaction();tx['verification']=collect(service,tx['inputs'],D,tx['attempts'][-1])
    clock=[NOW]
    def consumer(current,verification):return collect(service,current['inputs'],D,current['attempts'][-1],verification=verification,repository_root=ROOT)
    adapter=NoopComparison(tmp_path/'db',consumer,now=lambda:clock[0])
    adapter.for_request('request-fast-key001')(tx)
    clock[0]=NOW+dt.timedelta(seconds=61)
    with pytest.raises(ValueError):adapter.for_request('request-fast-key001')(tx)
    assert len([a for a,b in service.calls if a[0]=='create'])==1
