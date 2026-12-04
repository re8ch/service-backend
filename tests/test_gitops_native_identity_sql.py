"""Run the exact two-owner migration and revocation checks in disposable PostgreSQL."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid

import pytest
import yaml

ROOT=Path(__file__).resolve().parents[1]
MANIFEST=ROOT/'tests/fixtures/native-gitops-auth/registration.yaml'
SUB='11111111-1111-4111-8111-111111111111'
SESSION='22222222-2222-4222-8222-222222222222'
CLIENT='2892bd14-c8f5-5c34-8eff-dddc446e55f5'
RESOURCE='https://operate.tools.re8ch.com/v1/gitops'
IMAGE='postgres:16.9-alpine@sha256:7c688148e5e156d0e86df7ba8ae5a05a2386aaec1e2ad8e6d11bdf10504b1fb7'

@pytest.fixture(scope='module')
def database():
    if not shutil.which('docker'):
        pytest.skip('disposable PostgreSQL requires Docker')
    if subprocess.run(['docker','info'],capture_output=True).returncode:
        if os.environ.get('CI'):pytest.fail('CI native identity regression requires Docker')
        pytest.skip('Docker daemon unavailable')
    name='gitops-native-sql-'+uuid.uuid4().hex[:12]
    subprocess.run(['docker','run','--rm','-d','--name',name,'-e','POSTGRES_HOST_AUTH_METHOD=trust',IMAGE],
                   check=True,capture_output=True,text=True)
    def sql(statement,fail=False):
        result=subprocess.run(['docker','exec','-i',name,'psql','-X','-U','postgres','-v','ON_ERROR_STOP=1','-Atq'],
                              input=statement,text=True,capture_output=True)
        if fail:assert result.returncode!=0;return result.stderr
        assert result.returncode==0,result.stderr
        return result.stdout.strip()
    try:
        for _ in range(60):
            if subprocess.run(['docker','exec',name,'pg_isready','-h','127.0.0.1','-U','postgres'],capture_output=True).returncode==0:break
            time.sleep(.1)
        else:pytest.fail('disposable PostgreSQL unavailable')
        sql(f'''
        create role supabase_admin; create role supabase_auth_admin;
        create role authenticated;create role anon;create role service_role;
        create schema auth authorization supabase_auth_admin;
        create schema api authorization supabase_admin;create schema core authorization supabase_admin;
        grant usage on schema api to authenticated;
        grant usage on schema auth to supabase_admin;
        set role supabase_auth_admin;
        create table auth.oauth_clients(id uuid primary key,client_secret_hash text,registration_type text,
          client_type text,token_endpoint_auth_method text,redirect_uris text,grant_types text,
          client_name text,client_uri text,deleted_at timestamptz);
        create table auth.sessions(id uuid primary key,user_id uuid,oauth_client_id uuid,revoked boolean default false);
        insert into auth.sessions values('{SESSION}','{SUB}','{CLIENT}',false);
        create function auth.platform_session_active() returns boolean language sql stable security definer
        set search_path=pg_catalog as $$ select exists(select 1 from auth.sessions s
         where s.id=(current_setting('request.jwt.claims')::jsonb->>'session_id')::uuid
          and s.user_id=(current_setting('request.jwt.claims')::jsonb->>'sub')::uuid and not s.revoked) $$;
        revoke all on function auth.platform_session_active() from public;
        grant execute on function auth.platform_session_active() to supabase_admin;
        reset role;set role supabase_admin;
        create table core.platform_members(user_id uuid,active boolean);
        insert into core.platform_members values('{SUB}',true);
        create function core.is_platform_admin(u uuid) returns boolean language sql stable as
         $$ select coalesce((select active from core.platform_members where user_id=u),false) $$;
        create function api.current_user_id() returns uuid language sql stable as
         $$ select (current_setting('request.jwt.claims')::jsonb->>'sub')::uuid $$;
        reset role;
        ''')
        cm,_=list(yaml.safe_load_all(MANIFEST.read_text()))
        sql('set role supabase_auth_admin;'+cm['data']['auth-owner.sql'])
        sql('set role supabase_admin;'+cm['data']['admin-owner.sql'])
        # Exact same reviewed SQL is safe on successful replay, no new rows/privileges.
        sql('set role supabase_auth_admin;'+cm['data']['auth-owner.sql'])
        sql.container_name=name
        yield sql
    finally:
        subprocess.run(['docker','rm','-f',name],check=True,capture_output=True)


def signed_claims(**changes):
    now=int(time.time())
    value={'iss':'https://db-rw.re8ch.com/auth/v1','sub':SUB,'session_id':SESSION,
           'client_id':CLIENT,'aud':'authenticated','role':'authenticated','is_anonymous':False,
           'iat':now,'exp':now+3600}
    value.update(changes);return value


def hook(database,value):
    raw=json.dumps({'claims':value})
    return json.loads(database("set role supabase_auth_admin;select auth.gitops_cli_access_token_hook('"+raw+"'::jsonb);"))['claims']


def rpc(database,value,fail=False):
    return database("set role authenticated;set request.jwt.claims='"+json.dumps(value)+"';select api.gitops_cli_identity();",fail=fail)


def test_hook_preserves_standard_audience_and_ordinary_tokens(database):
    value=signed_claims();bound=hook(database,value)
    assert bound['aud']=='authenticated' and bound['role']=='authenticated'
    assert bound['resource_audience']==RESOURCE and bound['token_use']=='access'
    assert bound['exp']==value['iat']+300
    other=signed_claims(client_id=str(uuid.uuid4()))
    assert hook(database,other)==other
    ordinary=signed_claims();ordinary.pop('client_id')
    assert hook(database,ordinary)==ordinary
    assert json.loads(rpc(database,bound))['platformAdmin'] is True


def test_membership_and_session_revocation_are_live(database):
    value=hook(database,signed_claims())
    database('set role supabase_admin;update core.platform_members set active=false;')
    assert json.loads(rpc(database,value))['platformAdmin'] is False
    database('set role supabase_admin;update core.platform_members set active=true;')
    database('set role supabase_auth_admin;update auth.sessions set revoked=true;')
    rpc(database,value,fail=True)
    database('set role supabase_auth_admin;update auth.sessions set revoked=false;')


@pytest.mark.parametrize('field,value',[('client_id','8be880e5-6a67-4d6c-86c1-094da8a11da4'),('resource_audience',None),
 ('iss','https://auth.re8ch.com'),('token_use','id'),('aud','other'),('role','service_role'),
 ('session_id','8cf12ec9-243d-41c4-99ee-14e144f47338'),('is_anonymous',True),('exp',1)])
def test_rpc_rejects_other_client_resource_idtoken_generic_and_expired(database,field,value):
    body=hook(database,signed_claims());body[field]=value
    rpc(database,body,fail=True)


def test_browser_roles_cannot_call_hook_or_read_sessions(database):
    database('set role authenticated;select auth.gitops_cli_access_token_hook(\'{}\');',fail=True)
    database('set role authenticated;select * from auth.sessions;',fail=True)
    database('set role anon;select api.gitops_cli_identity();',fail=True)


def test_real_postgrest_signature_and_live_rpc_chain(database):
    """Real JWKS validation preserves standard aud and rejects forged signatures."""
    import base64
    import sys
    import urllib.error
    import urllib.request
    from cryptography.hazmat.primitives.asymmetric import padding,rsa
    from cryptography.hazmat.primitives import hashes
    sys.path.insert(0,str(ROOT/'operations/cloud-platform'))
    import native_gitops_auth as native
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    public=key.public_key().public_numbers()
    def b64(value):return base64.urlsafe_b64encode(value).decode().rstrip('=')
    jwk={'kty':'RSA','alg':'RS256','kid':'native-cli-regression','use':'sig',
         'n':b64(public.n.to_bytes((public.n.bit_length()+7)//8,'big')),
         'e':b64(public.e.to_bytes((public.e.bit_length()+7)//8,'big'))}
    database('create role authenticator login noinherit;grant authenticated,anon to authenticator;grant usage on schema api to anon;')
    name='gitops-native-rest-'+uuid.uuid4().hex[:12]
    image='docker.io/postgrest/postgrest:v14.12@sha256:54000f24847d01a2c2302e0041cf0618b875c57fb48507d743cfa9aaa50bf43c'
    subprocess.run(['docker','run','--rm','-d','--name',name,'--link',database.container_name+':db',
        '-p','127.0.0.1::3000','-e','PGRST_DB_URI=postgresql://authenticator@db:5432/postgres',
        '-e','PGRST_DB_SCHEMAS=api','-e','PGRST_DB_ANON_ROLE=anon',
        '-e','PGRST_JWT_SECRET='+json.dumps({'keys':[jwk]}),image],check=True,capture_output=True)
    try:
        address=subprocess.check_output(['docker','port',name,'3000/tcp'],text=True).strip()
        origin='http://'+address
        local=urllib.request.build_opener(urllib.request.ProxyHandler({}),native.NoRedirect())
        for _ in range(100):
            try:
                with local.open(origin,timeout=.3):break
            except urllib.error.HTTPError as error:
                if error.code != 503:
                    pytest.fail('disposable PostgREST readiness returned HTTP '+str(error.code))
                time.sleep(.1)
            except (OSError,urllib.error.URLError):time.sleep(.1)
        else:pytest.fail('disposable PostgREST unavailable')
        rpc_results=[]
        class LocalOnly:
            def open(self,request,timeout):
                assert request.full_url==native.IDENTITY_RPC
                try:
                    return local.open(urllib.request.Request(origin+'/rpc/gitops_cli_identity',data=request.data,
                                      method=request.method,headers=dict(request.header_items())),timeout=timeout)
                except urllib.error.HTTPError as error:
                    try:code=json.loads(error.read(4096)).get('code')
                    except ValueError:code='non-json'
                    rpc_results.append({'status':error.code,'code':code})
                    raise
        value=hook(database,signed_claims())
        def signed(body):
            payload=b64(json.dumps({'alg':'RS256','typ':'JWT','kid':jwk['kid']}).encode())+'.'+b64(json.dumps(body).encode())
            return payload+'.'+b64(key.sign(payload.encode(),padding.PKCS1v15(),hashes.SHA256()))
        credential=signed(value)
        try:
            assert native.verify(credential,opener=LocalOnly())['sub']==SUB
        except ValueError:
            pytest.fail('disposable PostgREST signature/RPC chain rejected: '+json.dumps(rpc_results))
        parts=credential.split('.');parts[2]=('A' if parts[2][0]!='A' else 'B')+parts[2][1:]
        with pytest.raises(ValueError):native.verify('.'.join(parts),opener=LocalOnly())
        database('set role supabase_admin;update core.platform_members set active=false;')
        with pytest.raises(ValueError):native.verify(credential,opener=LocalOnly())
        database('set role supabase_admin;update core.platform_members set active=true;')
        database('set role supabase_auth_admin;update auth.sessions set revoked=true;')
        with pytest.raises(ValueError):native.verify(credential,opener=LocalOnly())
        database('set role supabase_auth_admin;update auth.sessions set revoked=false;')
    finally:
        subprocess.run(['docker','rm','-f',name],check=True,capture_output=True)
