import base64
import json
from pathlib import Path
import sys
import uuid

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/cloud-platform'))
import native_gitops_auth as auth

SUB=str(uuid.uuid4());SESSION=str(uuid.uuid4())

def claims(**changes):
    value={'iss':auth.ISSUER,'client_id':auth.CLIENT_ID,'aud':'authenticated',
           'resource_audience':auth.RESOURCE,'token_use':'access','role':'authenticated',
           'is_anonymous':False,'sub':SUB,'session_id':SESSION,'iat':1000,'exp':1300}
    value.update(changes);return value

def token(**changes):
    return 'header.'+base64.urlsafe_b64encode(json.dumps(claims(**changes)).encode()).decode().rstrip('=')+'.signature'

class Opener:
    def __init__(self,**changes):
        self.calls=[]
        self.identity={'subject':SUB,'sessionId':SESSION,'issuer':auth.ISSUER,
                       'clientId':auth.CLIENT_ID,'resource':auth.RESOURCE,'tokenUse':'access','platformAdmin':True}
        self.identity.update(changes)
    def open(self,request,timeout):
        self.calls.append(request)
        class Response:
            def __enter__(inner):return inner
            def __exit__(inner,*a):pass
            def read(inner,limit):return json.dumps(self.identity).encode()
        return Response()

def test_one_bounded_authoritative_rpc_no_cached_admin_decision():
    opener=Opener();credential=token()
    assert auth.verify(credential,opener=opener,now=1100)=={'sub':SUB,'groups':[auth.ADMIN_GROUP]}
    assert opener.calls[0].full_url==auth.IDENTITY_RPC
    assert opener.calls[0].get_header('Authorization')=='Bearer '+credential
    assert opener.calls[0].data==b'{}'
    opener.identity['platformAdmin']=False
    with pytest.raises(ValueError):auth.verify(credential,opener=opener,now=1100)
    assert len(opener.calls)==2

@pytest.mark.parametrize('changes',[{'iss':'https://auth.re8ch.com'}, {'client_id':str(uuid.uuid4())},
 {'aud':'other'}, {'resource_audience':'https://other.invalid'}, {'token_use':'id'},
 {'resource_audience':None}, {'session_id':None}, {'role':'service_role'}, {'is_anonymous':True},
 {'exp':1400}, {'iat':1200}, {'exp':1099}, {'exp':float('nan')}])
def test_mismatched_or_generic_db_tokens_are_rejected_before_network(changes):
    opener=Opener()
    with pytest.raises(ValueError):auth.verify(token(**changes),opener=opener,now=1100)
    assert not opener.calls

@pytest.mark.parametrize('changes',[{'subject':str(uuid.uuid4())}, {'sessionId':str(uuid.uuid4())},
 {'platformAdmin':False}, {'clientId':'other'}, {'resource':'other'}, {'issuer':'other'}, {'tokenUse':'id'}])
def test_verified_response_is_bound_to_same_session_and_client(changes):
    with pytest.raises(ValueError):auth.verify(token(),opener=Opener(**changes),now=1100)


def test_native_human_http_routes_and_original_internal_hops(monkeypatch):
    import importlib.util
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    sys.path.insert(0,str(ROOT/'operations/gitops-intent'))
    import transaction_api,transaction_observer,transaction_consumer_runtime
    spec=importlib.util.spec_from_file_location('native_route_server',ROOT/'operations/cloud-platform/server.py')
    server=importlib.util.module_from_spec(spec);spec.loader.exec_module(server)
    opener=Opener();original=auth.verify
    monkeypatch.setattr(auth,'verify',lambda credential:original(credential,opener=opener,now=1100))
    monkeypatch.setattr(transaction_api.ProtectedResumeDispatcher,'validate_inputs',lambda *a:('',{},''))
    monkeypatch.setattr(transaction_api,'reviewed_lock',lambda *a:{'verified':True})
    observed=[]
    monkeypatch.setattr(transaction_observer,'observe',lambda service,root,inputs,lock:observed.append(('observe',inputs)) or {'ready':True})
    monkeypatch.setattr(transaction_consumer_runtime,'collect',lambda service,inputs,digest,attempt:observed.append(('consumer',inputs)) or {'pending':True})
    calls=[]
    class API:
        def request(self,method,path,body):calls.append((method,path,body));return 200,{'ok':True}
    httpd=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
    httpd.transaction_api_factory=lambda:API()
    resolver=type('Resolver',(),{'resolve':lambda *a:{}})()
    httpd.service=type('Service',(),{'cluster_bindings':lambda *a:resolver})()
    thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
    origin='http://127.0.0.1:'+str(httpd.server_port)
    credential=token();header='Bearer '+credential
    monkeypatch.setattr(transaction_api.RuntimeObserver,'ORIGIN',origin)
    monkeypatch.setattr(transaction_api.RuntimeConsumer,'ORIGIN',origin)
    def request(path,body=None):
        req=urllib.request.Request(origin+path,data=None if body is None else json.dumps(body).encode(),headers={'Authorization':header})
        with urllib.request.urlopen(req) as response:return response.status,json.load(response)
    try:
        tid='txn_'+'a'*64
        assert request('/v1/gitops/transactions/'+tid)[0]==200
        assert request('/v1/gitops/transactions/'+tid+'/resume',{'transactionDigest':'sha256:'+'a'*64,'idempotencyKey':'stable-request'})[0]==200
        with pytest.raises(urllib.error.HTTPError) as main_claim:
            request('/v1/gitops/transactions/'+tid+'/dispatch-claim',{'transactionDigest':'sha256:'+'a'*64,'attemptId':'attempt-1'})
        assert main_claim.value.code==404  # Claim is exposed only by the private journal role.
        with monkeypatch.context() as role:
            role.setenv('GITOPS_TRANSACTION_ROLE','journal')
            assert request('/v1/gitops/transactions/'+tid+'/dispatch-claim',{'transactionDigest':'sha256:'+'a'*64,'attemptId':'attempt-1'})[0]==200
        assert transaction_api.RuntimeObserver(header)({'releaseId':'reviewed'})=={'ready':True}
        assert transaction_api.RuntimeConsumer(header)({'inputs':{'releaseId':'reviewed'},'transactionDigest':'sha256:'+'a'*64,'attempts':[{'id':'attempt-1'}]})=={'pending':True}
        assert observed==[('observe',{'releaseId':'reviewed'}),('consumer',{'releaseId':'reviewed'})]
        assert len(opener.calls)==5  # Exactly one authority RPC per original HTTP request.
        assert server.authenticate(header) is None  # Native resource never authorizes MCP/k8s.
        assert len(opener.calls)==5
        opener.identity['platformAdmin']=False
        with pytest.raises(urllib.error.HTTPError) as failure:request('/v1/gitops/transactions/'+tid)
        assert failure.value.code==401
    finally:
        httpd.shutdown();thread.join();httpd.server_close()


def test_fixed_broker_dispatch_reuses_native_admin_boundary(monkeypatch):
    import importlib.util
    spec=importlib.util.spec_from_file_location('native_release_broker',ROOT/'clusters/re8ch/components/ai-operations/agent_federation_controller.py')
    broker=importlib.util.module_from_spec(spec);spec.loader.exec_module(broker)
    opener=Opener();original=auth.verify
    monkeypatch.setattr(auth,'verify',lambda credential:original(credential,opener=opener,now=1100))
    assert broker.release_admin_identity('Bearer '+token()) is True
    opener.identity['platformAdmin']=False
    assert broker.release_admin_identity('Bearer '+token()) is False
    assert len(opener.calls)==2


def test_broker_shared_runtime_copy_inputs_trigger_its_existing_image_release():
    import fnmatch
    import shlex
    import yaml
    workflow=yaml.safe_load((ROOT/'.github/workflows/tenant-release.yml').read_text())
    paths=workflow.get('on',workflow.get(True))['push']['paths']
    shared=[]
    for line in (ROOT/'clusters/re8ch/components/ai-operations/Dockerfile').read_text().splitlines():
        if not line.startswith('COPY '):
            continue
        words=shlex.split(line)
        if words and words[0]=='COPY':shared.extend(value for value in words[1:-1] if value.startswith('operations/cloud-platform/'))
    assert 'operations/cloud-platform/native_gitops_auth.py' in shared
    for source in shared:
        assert any(fnmatch.fnmatchcase(source,pattern) for pattern in paths),source
