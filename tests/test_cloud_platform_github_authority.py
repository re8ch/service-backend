import base64
from datetime import datetime,timezone
import importlib.util
import json
from pathlib import Path
import sys
import urllib.error

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/cloud-platform'))
import github_authority as authority

SOURCE='clusters/re8ch/components/ops/dex-dual-issuer-authentication.yaml'
SHA='a'*40
NOW=1796611200

class Response:
    status=200
    def __init__(self,data):self.data=data if isinstance(data,bytes) else json.dumps(data).encode()
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def read(self,size):return self.data[:size]

@pytest.fixture
def fixture():
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    pem=key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
    calls=[];custody=[]
    def credentials(config):custody.append(config);return '1234',pem
    def opener(request,**kwargs):
        calls.append(request)
        path=request.full_url.removeprefix(authority.API)
        if path.endswith('/installation'):return Response({'id':5678,'app_id':1234,'account':{'id':authority.OWNER_ID,'login':'re8ch'}})
        if path=='/app/installations/5678/access_tokens':
            assert json.loads(request.data)=={'repository_ids':[authority.REPOSITORY_ID],'permissions':{'contents':'read'}}
            return Response({'token':'fixture-only-installation-token','permissions':{'contents':'read','metadata':'read'},'expires_at':datetime.fromtimestamp(NOW+3600,timezone.utc).isoformat()})
        if path=='/repos/re8ch/service-backend':return Response({'id':authority.REPOSITORY_ID,'full_name':authority.REPOSITORY,'owner':{'id':authority.OWNER_ID}})
        if path.endswith('/commits/main'):return Response({'sha':SHA,'commit':{'verification':{'verified':True}}})
        if '/contents/' in path:return Response(b'reviewed source')
        raise AssertionError(path)
    reader=authority.GitAuthorityReader('provider-config',[SOURCE],credentials=credentials,opener=opener,clock=lambda:NOW)
    return reader,calls,custody

def test_authenticated_fixed_repo_and_public_raw_origin_mapping(fixture,capsys):
    reader,calls,custody=fixture
    assert reader.read(authority.API+'/repos/re8ch/service-backend/commits/main',json_body=True)['sha']==SHA
    assert reader.read('https://raw.githubusercontent.com/re8ch/service-backend/'+SHA+'/'+SOURCE)=='reviewed source'
    assert custody==['provider-config']
    assert sum('/access_tokens' in request.full_url for request in calls)==1
    assert all(request.full_url.startswith('https://api.github.com/') and request.headers['Authorization'].startswith('Bearer ') for request in calls)
    assert calls[-1].full_url.endswith('/contents/'+SOURCE+'?ref='+SHA)
    assert not capsys.readouterr().out

@pytest.mark.parametrize('url,json_body',[
 ('https://api.github.com/repos/other/service-backend/commits/main',True),
 ('https://api.github.com.evil.invalid/repos/re8ch/service-backend/commits/main',True),
 ('https://api.github.com/repos/re8ch/service-backend/commits/main?extra=true',True),
 ('http://api.github.com/repos/re8ch/service-backend/commits/main',True),
 ('https://raw.githubusercontent.com/re8ch/service-backend/'+SHA+'/other.yaml',False),
 ('https://raw.githubusercontent.com/re8ch/service-backend/main/'+SOURCE,False),
])
def test_no_cross_origin_repo_branch_or_path_fallback(fixture,url,json_body):
    reader,calls,custody=fixture
    with pytest.raises(authority.GitAuthorityError):reader.read(url,json_body=json_body)
    assert not calls and not custody

def test_installation_boundary_and_failure_never_anonymous(fixture):
    reader,calls,_=fixture
    def unavailable(request,**kwargs):
        calls.append(request)
        raise urllib.error.HTTPError(request.full_url,403,'body-must-not-escape',{},None)
    reader.opener=unavailable
    with pytest.raises(authority.GitAuthorityError) as error:reader.read(authority.API+'/repos/re8ch/service-backend/commits/main',json_body=True)
    assert str(error.value)=='authenticated Git authority read unavailable'
    assert len(calls)==1 and 'Authorization' in calls[0].headers

def test_wrong_installation_stops_before_token_mint(fixture):
    reader,calls,_=fixture
    def wrong(request,**kwargs):calls.append(request);return Response({'id':5678,'app_id':1,'account':{'id':authority.OWNER_ID,'login':'re8ch'}})
    reader.opener=wrong
    with pytest.raises(authority.GitAuthorityError,match='installation mismatch'):reader.read(authority.API+'/repos/re8ch/service-backend/commits/main',json_body=True)
    assert len(calls)==1

def test_redirect_cannot_forward_app_jwt_or_token():
    with pytest.raises(authority.GitAuthorityError):authority.NoRedirect().redirect_request(None,None,302,None,None,'https://other.invalid')

@pytest.mark.parametrize('fault',['write-token','other-repo','expired'])
def test_mint_result_and_repository_boundaries_fail_closed(fixture,fault):
    reader,calls,_=fixture
    original=reader.opener
    def changed(request,**kwargs):
        response=original(request,**kwargs)
        if fault=='other-repo' and request.full_url==authority.API+'/repos/'+authority.REPOSITORY:
            return Response({'id':1,'full_name':authority.REPOSITORY,'owner':{'id':authority.OWNER_ID}})
        if '/access_tokens' in request.full_url:
            data=json.loads(response.data)
            if fault=='write-token':data['permissions']['contents']='write'
            if fault=='expired':data['expires_at']=datetime.fromtimestamp(NOW-1,timezone.utc).isoformat()
            return Response(data)
        return response
    reader.opener=changed
    with pytest.raises(authority.GitAuthorityError):reader.read(authority.API+'/repos/'+authority.REPOSITORY+'/commits/main',json_body=True)
    assert not any(request.full_url.endswith('/commits/main') for request in calls)
