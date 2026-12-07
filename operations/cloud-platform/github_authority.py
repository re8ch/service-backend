"""Provider-held, fixed-repository Git authority reads. Credentials stay in RAM."""
import base64
from datetime import datetime, timezone
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

REPOSITORY='re8ch/service-backend'
REPOSITORY_ID=1367237854
OWNER_ID=283958313
API='https://api.github.com'
SECRET_NAMESPACE='tenant-infrastructure'
SECRET_NAME='github-enterprise-delivery-app'

class GitAuthorityError(RuntimeError): pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise GitAuthorityError('Git authority redirects are forbidden')

def private_app(kubeconfig):
    # Deliberately bypass the public OperationRunner result envelope: the raw
    # Secret must never become a tool result, phase field, log or disk file.
    from plugin_http_transport import kubectl_prefix
    try:
        result=subprocess.run([*kubectl_prefix(kubeconfig),'get','secret',SECRET_NAME,'-n',SECRET_NAMESPACE,'-o','json'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=15,check=False)
        if result.returncode or len(result.stdout)>65536: raise ValueError()
        secret=json.loads(result.stdout)
        if secret['metadata']['name']!=SECRET_NAME or secret['metadata']['namespace']!=SECRET_NAMESPACE: raise ValueError()
        data=secret['data']
        if set(data)!={'app-id','private-key'}: raise ValueError()
        app_id=base64.b64decode(data['app-id'],validate=True).decode().strip()
        private_key=base64.b64decode(data['private-key'],validate=True)
        if not re.fullmatch('[0-9]{1,20}',app_id): raise ValueError()
        return app_id,private_key
    except Exception:
        raise GitAuthorityError('fixed Git authority App custody unavailable') from None

class GitAuthorityReader:
    def __init__(self,kubeconfig,allowed_paths,*,credentials=None,opener=None,clock=time.time):
        self.kubeconfig=kubeconfig
        self.allowed_paths=frozenset(allowed_paths)
        self.credentials=credentials or private_app
        self.opener=opener or urllib.request.build_opener(NoRedirect()).open
        self.clock=clock
        self._token=None
        self._deadline=0

    def _request(self,path,credential,*,method='GET',body=None,raw=False,limit=1048576):
        if not path.startswith('/') or path.startswith('//') or any(c in path for c in '\r\n'):
            raise GitAuthorityError('Git authority path rejected')
        request=urllib.request.Request(API+path,method=method,data=json.dumps(body).encode() if body is not None else None,headers={'Accept':'application/vnd.github.raw+json' if raw else 'application/vnd.github+json','Authorization':'Bearer '+credential,'User-Agent':'RE8CH-Control-Plane-Reconciler/2.0','X-GitHub-Api-Version':'2022-11-28','Content-Type':'application/json'})
        try:
            with self.opener(request,timeout=15) as response:
                if response.status not in (200,201): raise ValueError()
                payload=response.read(limit+1)
            if len(payload)>limit: raise ValueError()
            return payload if raw else json.loads(payload)
        except Exception:
            # Never return the upstream body, credential-bearing request, or
            # exception context through the public operation error.
            raise GitAuthorityError('authenticated Git authority read unavailable') from None

    def _installation_token(self):
        if self._token and self.clock()<self._deadline:return self._token
        from cryptography.hazmat.primitives import hashes,serialization
        from cryptography.hazmat.primitives.asymmetric import padding,rsa
        app_id,private_key=self.credentials(self.kubeconfig)
        try:
            key=serialization.load_pem_private_key(private_key,password=None)
            if not isinstance(key,rsa.RSAPrivateKey) or key.key_size<2048:raise ValueError()
            encode=lambda b:base64.urlsafe_b64encode(b).decode().rstrip('=')
            issued=int(self.clock())
            unsigned=encode(b'{"alg":"RS256","typ":"JWT"}')+'.'+encode(json.dumps({'iat':issued-60,'exp':issued+540,'iss':app_id},separators=(',',':')).encode())
            jwt=unsigned+'.'+encode(key.sign(unsigned.encode(),padding.PKCS1v15(),hashes.SHA256()))
        except Exception:
            raise GitAuthorityError('fixed Git authority App custody invalid') from None
        installation=self._request('/repos/'+REPOSITORY+'/installation',jwt)
        if (not isinstance(installation,dict) or str(installation.get('app_id'))!=app_id or not isinstance(installation.get('id'),int) or installation['id']<=0 or installation.get('account',{}).get('id')!=OWNER_ID or installation.get('account',{}).get('login','').lower()!='re8ch'):
            raise GitAuthorityError('fixed Git authority installation mismatch')
        result=self._request('/app/installations/'+str(installation['id'])+'/access_tokens',jwt,method='POST',body={'repository_ids':[REPOSITORY_ID],'permissions':{'contents':'read'}})
        try:
            credential=result['token'];permissions=result['permissions'];expiry=datetime.fromisoformat(result['expires_at'].replace('Z','+00:00')).timestamp()
            if not isinstance(credential,str) or not credential or permissions.get('contents')!='read' or any(k not in ('contents','metadata') or v!='read' for k,v in permissions.items()) or not 60<expiry-self.clock()<=3660:raise ValueError()
        except Exception:
            raise GitAuthorityError('bounded Git authority installation token rejected') from None
        repository=self._request('/repos/'+REPOSITORY,credential)
        if not isinstance(repository,dict) or repository.get('id')!=REPOSITORY_ID or repository.get('full_name','').lower()!=REPOSITORY or repository.get('owner',{}).get('id')!=OWNER_ID:
            raise GitAuthorityError('fixed Git authority repository mismatch')
        self._token=credential;self._deadline=min(expiry-60,self.clock()+300)
        return credential

    def read(self,url,*,json_body=False,limit=1048576):
        parsed=urllib.parse.urlsplit(url)
        if parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise GitAuthorityError('Git authority URL rejected')
        if url==API+'/repos/'+REPOSITORY+'/commits/main' and json_body:
            path='/repos/'+REPOSITORY+'/commits/main'
        else:
            match=re.fullmatch(r'https://raw\.githubusercontent\.com/re8ch/service-backend/([0-9a-f]{40})/(.+)',url)
            if json_body or not match or match[2] not in self.allowed_paths:
                raise GitAuthorityError('Git authority URL rejected')
            path='/repos/'+REPOSITORY+'/contents/'+urllib.parse.quote(match[2],safe='/')+'?ref='+match[1]
        if not 0<limit<=1048576:raise GitAuthorityError('Git authority size bound rejected')
        result=self._request(path,self._installation_token(),raw=not json_body,limit=limit)
        if json_body:return result
        try:return result.decode('utf-8')
        except UnicodeDecodeError:raise GitAuthorityError('Git authority source rejected') from None
