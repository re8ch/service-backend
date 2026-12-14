import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import threading
import urllib.parse
import urllib.request
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/gitops-intent'))
spec = importlib.util.spec_from_file_location('intent_login', ROOT / 'operations/gitops-intent/login.py')
login = importlib.util.module_from_spec(spec)
spec.loader.exec_module(login)
ENDPOINTS = {'issuer': login.ISSUER, 'authorization_endpoint': login.ISSUER+'/authorize',
             'token_endpoint': login.ISSUER+'/token', 'userinfo_endpoint': login.ISSUER+'/userinfo',
             'code_challenge_methods_supported': ['S256']}


def jwt(**changes):
    claims = dict(iss=login.ISSUER, aud='authenticated', sub='11111111-1111-4111-8111-111111111111',
                  client_id=login.CLIENT, resource_audience=login.native_auth.RESOURCE,
                  token_use='access', role='authenticated', is_anonymous=False,
                  session_id='22222222-2222-4222-8222-222222222222', iat=1000, exp=1300)
    claims.update(changes)
    return 'header.'+base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')+'.signature'


class Opener:
    def __init__(self, identity=None):
        self.identity = identity or {'subject':'11111111-1111-4111-8111-111111111111',
            'sessionId':'22222222-2222-4222-8222-222222222222', 'issuer':login.ISSUER,
            'clientId':login.CLIENT,'resource':login.native_auth.RESOURCE,'tokenUse':'access','platformAdmin':True}
        self.calls = []
    def open(self, request, timeout):
        self.calls.append(request)
        data = ENDPOINTS if 'openid-configuration' in request.full_url else self.identity
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, limit): return json.dumps(data).encode()
        return Response()


@pytest.mark.parametrize('changes', [{'token_use': 'id'}, {'aud': 'other'}, {'iss': 'https://evil.test'},
                                     {'exp': 999}, {'nbf': 2000}, {'sub': 'different'}])
def test_rejects_mismatched_native_claims_before_identity_request(changes):
    opener = Opener()
    token = jwt(**changes)
    with pytest.raises(login.LoginError):
        login.validate_token(opener, ENDPOINTS, {'access_token': token, 'token_type': 'Bearer'}, now=1000)
    assert not opener.calls


def test_rejects_non_admin_and_id_token_only():
    with pytest.raises(login.LoginError):
        login.validate_token(Opener({'platformAdmin':False}), ENDPOINTS,
                             {'access_token':jwt(),'token_type':'Bearer'}, now=1000)
    with pytest.raises(login.LoginError):
        login.validate_token(Opener(), ENDPOINTS, {'id_token':jwt(),'token_type':'Bearer'}, now=1000)


@pytest.mark.parametrize('url', ['http://operate.tools.re8ch.com', 'https://evil.test',
    'https://operate.tools.re8ch.com.evil.test', 'https://operate.tools.re8ch.com:444',
    'https://user@operate.tools.re8ch.com', 'https://operate.tools.re8ch.com/path',
    'https://operate.tools.re8ch.com?next=evil'])
def test_api_origin_cannot_redirect_token_to_arbitrary_host(url):
    with pytest.raises(login.LoginError): login.api_origin(url)


def test_discovery_rejects_cross_origin_endpoints(monkeypatch):
    monkeypatch.setattr(login, 'request_json', lambda *a, **k: {**ENDPOINTS,'token_endpoint':'https://evil.test/token'})
    with pytest.raises(login.LoginError): login.discovery(None)


def test_loopback_checks_state_path_and_pkce_then_closes(monkeypatch, capsys):
    observed = {}
    threads = []
    def browser(url):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        observed.update(query)
        redirect = query['redirect_uri'][0]
        def callbacks():
            for suffix in ['?state=wrong&code=SECRET_BAD', '?state='+query['state'][0]+'&state=duplicate&code=BAD',
                           '?state='+query['state'][0]+'&code=SECRET_CODE']:
                try:
                    with urllib.request.urlopen(redirect+suffix, timeout=3) as r: assert r.status==200
                except urllib.error.HTTPError as e: assert e.code==400
        t = threading.Thread(target=callbacks)
        threads.append(t); t.start()
        return True
    def exchange(opener, url, *, data):
        assert data['code']=='SECRET_CODE' and data['client_id']==login.CLIENT
        challenge=base64.urlsafe_b64encode(hashlib.sha256(data['code_verifier'].encode()).digest()).decode().rstrip('=')
        assert observed['code_challenge']==[challenge]
        assert observed['code_challenge_method']==['S256']
        assert 'offline_access' not in observed['scope'][0]
        return {'access_token':'MEMORY_ONLY'}
    monkeypatch.setattr(login, 'request_json', exchange)
    assert login.authorize(None, ENDPOINTS, open_browser=browser, timeout=5)=={'access_token':'MEMORY_ONLY'}
    for thread in threads: thread.join()
    parsed = urllib.parse.urlsplit(observed['redirect_uri'][0])
    with socket.socket() as s: assert s.connect_ex((parsed.hostname, parsed.port)) != 0
    output=capsys.readouterr()
    assert all(secret not in output.out+output.err for secret in ['SECRET_CODE','SECRET_BAD','MEMORY_ONLY'])


def test_timeout_closes_listener():
    seen=[]
    with pytest.raises(login.LoginError, match='timed out'):
        login.authorize(None, ENDPOINTS, open_browser=lambda u: seen.append(u) or True, timeout=0)
    parsed=urllib.parse.urlsplit(urllib.parse.parse_qs(urllib.parse.urlsplit(seen[0]).query)['redirect_uri'][0])
    with socket.socket() as s: assert s.connect_ex((parsed.hostname,parsed.port))!=0


def test_login_exec_only_fixed_client_memory_env_no_refresh(monkeypatch, capsys):
    monkeypatch.delenv('GITOPS_CLOUD_URL', raising=False)
    monkeypatch.setattr(login,'discovery',lambda o: ENDPOINTS)
    response={'access_token':'ACCESS_SECRET','refresh_token':'REFRESH_SECRET'}
    monkeypatch.setattr(login,'authorize',lambda *a,**k: response)
    monkeypatch.setattr(login,'validate_token',lambda *a,**k:'ACCESS_SECRET')
    seen={}
    def child(argv, *, env, check):
        seen.update(argv=argv, env=dict(env))
        return SimpleNamespace(returncode=0)
    before=dict(os.environ)
    assert login.run(['--','transaction','status','txn_abc'],opener=object(),child=child)==0
    assert seen['argv'][1:3]==['-I',str(ROOT/'operations/gitops-intent/cloud_client.py')]
    assert 'ACCESS_SECRET' not in str(seen['argv']) and 'REFRESH_SECRET' not in str(seen)
    assert seen['env']['GITOPS_TOKEN']=='ACCESS_SECRET'
    assert response=={} and dict(os.environ)==before
    assert 'SECRET' not in str(capsys.readouterr())
    with pytest.raises(SystemExit): login.run(['--','/bin/sh'],opener=object(),child=child)


def test_errors_never_include_upstream_token_or_body():
    class Broken:
        def open(self,*a,**k): raise ValueError('UPSTREAM_TOKEN_SECRET')
    with pytest.raises(login.LoginError) as error: login.request_json(Broken(),login.ISSUER+'/token')
    assert 'SECRET' not in str(error.value)
    with pytest.raises(login.LoginError): login.NoRedirect().redirect_request(None,None,None,None,None,None)


def test_accepts_current_verified_admin_access_token():
    token=jwt()
    assert login.validate_token(Opener(), ENDPOINTS, {'access_token':token,'token_type':'Bearer'}, now=1000)==token


def test_cloud_api_redirect_never_receives_bearer(monkeypatch):
    import http.server
    import cloud_client
    requests=[]
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path,self.headers.get('Authorization')))
            self.send_response(302)
            self.send_header('Location','http://127.0.0.1:'+str(self.server.server_port)+'/stolen')
            self.end_headers()
        def log_message(self,*a): pass
    server=http.server.HTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    monkeypatch.setenv('GITOPS_CLOUD_URL','http://127.0.0.1:'+str(server.server_port))
    monkeypatch.setenv('GITOPS_TOKEN','EPHEMERAL_SECRET')
    try:
        with pytest.raises(ValueError,match='redirect rejected'):
            cloud_client.call('GET','/status')
    finally:
        server.shutdown();thread.join();server.server_close()
    assert requests==[('/status','Bearer EPHEMERAL_SECRET')]


def test_denied_login_closes_without_token_exchange(monkeypatch):
    worker=[]
    redirect_seen=[]
    def browser(url):
        values=urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        redirect=values['redirect_uri'][0];redirect_seen.append(redirect)
        def callback():
            with urllib.request.urlopen(redirect+'?'+urllib.parse.urlencode({'state':values['state'][0], 'error':'access_denied','error_description':'SECRET_UPSTREAM'}),timeout=3): pass
        thread=threading.Thread(target=callback);worker.append(thread);thread.start()
        return True
    monkeypatch.setattr(login,'request_json',lambda *a,**k:pytest.fail('denied login must never exchange a code'))
    with pytest.raises(login.LoginError,match='denied') as error:
        login.authorize(None,ENDPOINTS,open_browser=browser,timeout=5)
    for thread in worker:thread.join()
    assert 'SECRET' not in str(error.value)
    parsed=urllib.parse.urlsplit(redirect_seen[0])
    with socket.socket() as s: assert s.connect_ex((parsed.hostname,parsed.port))!=0


def test_existing_browser_opens_tab_without_launch_or_window_creation(monkeypatch):
    monkeypatch.setattr(login.sys,'platform','darwin')
    seen={}
    def execute(argv,**kwargs):seen.update(argv=argv,kwargs=kwargs)
    monkeypatch.setattr(login.subprocess,'run',execute)
    assert login.open_existing_browser('https://auth.re8ch.com/authorize?state=NOT_A_TOKEN')
    script=seen['argv'][2]
    assert 'exists process "Google Chrome"' in script
    assert 'count of windows' in script and 'make new tab' in script
    assert 'make new window' not in script and 'activate' not in script
    assert seen['kwargs']['capture_output'] is True


def test_existing_browser_option_selects_bounded_opener_before_login(monkeypatch):
    observed={}
    monkeypatch.delenv('GITOPS_CLOUD_URL',raising=False)
    monkeypatch.setattr(login,'discovery',lambda o:ENDPOINTS)
    def authorize(o,e,*,open_browser):
        observed['opener']=open_browser
        raise login.LoginError('stop before authentication')
    monkeypatch.setattr(login,'authorize',authorize)
    with pytest.raises(login.LoginError):
        login.run(['--existing-browser','--','transaction','status','txn_abc'],opener=object())
    assert observed['opener'] is login.open_existing_browser
