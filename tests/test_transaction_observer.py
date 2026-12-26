import importlib.util
import json
import sys
from pathlib import Path

import pytest
from test_dependency_closure import fixture, m, PRODUCT

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
spec = importlib.util.spec_from_file_location('transaction_observer', ROOT/'operations/cloud-platform/transaction_observer.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def setup(tmp_path, timestamp=100):
    scope={'organization':'admin','cluster':'re8ch','namespace':'sandbox','clusterBindingDigest':'sha256:'+'b'*64}
    blobs,root,_=fixture()
    lock=m.Resolver(blobs.__getitem__).resolve(root,PRODUCT,scope)
    inputs={'releaseId':'sandbox','clusterRef':'re8ch','namespace':'sandbox','clusterBindingDigest':scope['clusterBindingDigest']}
    profiles={n['id']:{'namespace':'sandbox','name':'evidence','key':n['id']} for n in lock['nodes']}
    evidence={n['id']:json.dumps({'scope':scope,'observedAt':timestamp,'valueDigest':n['valueDigest'],
                                'revision':n['revision'],'permitted':True,'driftFree':True}) for n in lock['nodes']}
    path=tmp_path/'operations/releases/transaction-observations';path.mkdir(parents=True)
    (path/'sandbox.json').write_text(json.dumps(profiles))
    calls=[]
    class Service:
        cluster_ref='re8ch'
        def cluster_bindings(self):return self
        def resolve(self,ref):assert ref=='re8ch';return {'bindingDigest':'b'*64}
        def kubectl_exec(self,argv,timeout):
            calls.append(argv)
            assert argv==['get','configmap','evidence','-n','sandbox','-o','json']
            return {'exitCode':0,'stdout':json.dumps({'metadata':{'name':'evidence','namespace':'sandbox'},'data':evidence})}
    return Service(),inputs,lock,calls


def test_reads_exact_reviewed_evidence_and_never_mutates(tmp_path):
    service,inputs,lock,calls=setup(tmp_path)
    result=module.observe(service,tmp_path,inputs,lock,now=100)
    assert result['ready'] and len(calls)==5


def test_old_accepted_evidence_is_not_made_fresh_by_reading(tmp_path):
    service,inputs,lock,_=setup(tmp_path,timestamp=1)
    result=module.observe(service,tmp_path,inputs,lock,now=100)
    assert not result['ready']
    assert {f['reason'] for f in result['failures']}=={'expired-observation'}


def test_absent_profiles_block_with_dependency_owner(tmp_path):
    service,inputs,lock,calls=setup(tmp_path)
    (tmp_path/'operations/releases/transaction-observations/sandbox.json').unlink()
    result=module.observe(service,tmp_path,inputs,lock,now=100)
    assert not result['ready'] and calls==[]
    assert all(f['repository']=='re8ch/identity-gitops' for f in result['failures'])


def test_wrong_target_fails_before_read(tmp_path):
    service,inputs,lock,calls=setup(tmp_path)
    inputs['clusterBindingDigest']='sha256:'+'c'*64
    with pytest.raises(ValueError,match='target mismatch'):
        module.observe(service,tmp_path,inputs,lock,now=100)
    assert calls==[]
