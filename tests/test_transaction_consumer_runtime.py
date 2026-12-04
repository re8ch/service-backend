import copy
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/cloud-platform'))
sys.path.insert(0,str(ROOT/'operations/gitops-intent'))
from transaction_consumer_runtime import collect, IMAGE_DIGEST
from test_release_transaction import inputs
from release_transaction import Transactions
from cloud_operations import Store

NOW=dt.datetime.now(dt.timezone.utc)
D='sha256:'+'a'*64
ATTEMPT='attempt_'+'b'*64
UID='11111111-2222-4333-8444-555555555555'
JOBUID='11111111-2222-4333-8444-666666666666'


def fixture():
    value={**inputs(), 'releaseId':'api-conformance-runner-projection','namespace':'api-conformance-runners',
           'consumerExpectation':{'kind':'release-projection','schemaHash':'c'*64}}
    attempt={'id':ATTEMPT,'startedAt':NOW.isoformat()}
    return value,attempt


class ConsumerService:
    cluster_ref='re8ch'
    def __init__(self, inputs, attempt):
        self.inputs,self.attempt=inputs,attempt
        self.calls=[]
        self.run=None
    def kubectl_exec(self,argv,stdin=None,timeout=None):
        self.calls.append((argv,stdin))
        if argv[0]=='create':
            self.run=json.loads(stdin)
            self.run['metadata'].update(uid=UID,creationTimestamp=NOW.isoformat())
            proof={'kind':'release-projection','status':'passed',**self.run['spec']['releaseProjection'],
                   'runUid':UID,'jobUid':JOBUID,'runCreatedAt':NOW.isoformat(),'startedAt':NOW.isoformat(),
                   'observedAt':NOW.isoformat(),'schemaHash':'c'*64,'sourceCommit':self.inputs['artifact']['sourceCommit'],
                   'readbackPassed':True,'invocationPassed':True,'denialPassed':True}
            self.run['status']={'phase':'Succeeded','jobUid':JOBUID,'releaseProjectionProof':proof}
        return {'exitCode':0,'stdout':json.dumps(self.run) if self.run else ''}


def test_fixed_controller_path_produces_real_run_bound_verification():
    inputs,attempt=fixture()
    service=ConsumerService(inputs,attempt)
    evidence=collect(service,inputs,D,attempt)
    assert evidence['consumer']['runUid']==UID and evidence['consumer']['jobUid']==JOBUID
    assert evidence['consumerProbe'] and evidence['negativeAuthorizationProbe']
    creates=[json.loads(body) for argv,body in service.calls if argv[0]=='create']
    assert len(creates)==1 and creates[0]['kind']=='APIConformanceRun'
    assert creates[0]['apiVersion']=='conformance.re8ch.com/v1alpha1'
    assert creates[0]['spec']['targetRef']=='release-projection'
    assert creates[0]['spec']['imageDigest']==IMAGE_DIGEST
    assert not any('Job' in str(argv) for argv,_ in service.calls)
    assert collect(service,inputs,D,attempt)==evidence
    assert len([a for a,b in service.calls if a[0]=='create'])==1


@pytest.mark.parametrize('field,value',[('artifactDigest','sha256:'+'d'*64),('runUid',JOBUID),
                                        ('jobUid',UID),('schemaHash','d'*64),('denialPassed',False)])
def test_controller_proof_wrong_identity_or_denial_fails(field,value):
    inputs,attempt=fixture();service=ConsumerService(inputs,attempt)
    collect(service,inputs,D,attempt)
    service.run['status']['releaseProjectionProof'][field]=value
    with pytest.raises(ValueError,match='proof differs'):
        collect(service,inputs,D,attempt)


def test_generic_proof_advances_only_own_immutable_attempt(tmp_path):
    value,_=fixture();store=Store(tmp_path/'journal.sqlite');j=Transactions(store,now=lambda:NOW)
    tx=j.create('admin',value);tid=tx['transactionId'];digest=tx['transactionDigest']
    j.advance('admin',tid,'Validated','v');j.advance('admin',tid,'Signed','s')
    j.preflight('admin',tid,{'transactionDigest':digest,'dependencyLockDigest':value['dependencyLockDigest'],
        'observedAt':NOW.isoformat(),'expiresAt':(NOW+dt.timedelta(minutes=5)).isoformat(),'evidenceRef':'sar','blockers':[]})
    attempt=j.resume('admin',tid,digest,'request-0000000001')['attempt']
    j.result('admin',tid,attempt['id'],'applied','run')
    proof=collect(ConsumerService(value,attempt),value,digest,attempt)
    assert j.verify('admin',tid,proof)['state']=='ConsumerVerified'
    wrong=copy.deepcopy(proof);wrong['consumer']['sourceCommit']='d'*40
    with pytest.raises(ValueError):j.verify('admin',tid,wrong)


def test_pending_verification_returns_immediately_and_reuses_exact_run():
    inputs,attempt=fixture()
    class Pending(ConsumerService):
        def kubectl_exec(self,argv,stdin=None,timeout=None):
            result=super().kubectl_exec(argv,stdin=stdin,timeout=timeout)
            if self.run:
                self.run['status']['phase']='Running'
                result['stdout']=json.dumps(self.run)
            return result
    service=Pending(inputs,attempt)
    first=collect(service,inputs,D,attempt,sleep=lambda _:pytest.fail('pending HTTP request must not block'))
    assert first=={'pending':True,'runRef':'apiconformance://api-conformance-system/release-projection-'+attempt['id'][8:40]+'/'+UID}
    assert collect(service,inputs,D,attempt)==first
    assert len([argv for argv,_ in service.calls if argv[0]=='create'])==1
    assert all('--ignore-not-found=true' in argv for argv,_ in service.calls if argv[0]=='get')


def test_unknown_read_never_recreates_probe():
    inputs,attempt=fixture()
    class Unavailable:
        def kubectl_exec(self,argv,**kwargs):
            assert argv[0]=='get'
            return {'exitCode':1,'stdout':''}
    with pytest.raises(ValueError,match='read unavailable'):
        collect(Unavailable(),inputs,D,attempt)
