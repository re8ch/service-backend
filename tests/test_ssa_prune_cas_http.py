"""Real kubectl sends native DeleteOptions to an HTTP Kubernetes fixture."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
SPEC=importlib.util.spec_from_file_location('prune_cas_executor',ROOT/'operations/releases/ssa_executor.py')
module=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(module)

@pytest.mark.parametrize('change',['none','uid','version','missing','missing_uid','before_get','no_prior_uid'])
def test_actual_kubectl_prune_uses_server_side_preconditions(tmp_path,monkeypatch,change):
    received=[];deletes=[];state={'uid':'replacement-uid' if change=='before_get' else 'original-uid','resourceVersion':'42','deleted':False}
    class API(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def send(self,status,obj):
            self.send_response(status);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(json.dumps(obj).encode())
        def do_GET(self):
            self.path=urlsplit(self.path).path
            if self.path=='/api':return self.send(200,{'kind':'APIVersions','versions':['v1'],'serverAddressByClientCIDRs':[]})
            if self.path=='/apis':return self.send(200,{'kind':'APIGroupList','groups':[{'name':'apps','versions':[{'groupVersion':'apps/v1','version':'v1'}],'preferredVersion':{'groupVersion':'apps/v1','version':'v1'}}]})
            if self.path=='/apis/apps/v1':return self.send(200,{'kind':'APIResourceList','groupVersion':'apps/v1','resources':[{'name':'deployments','singularName':'deployment','namespaced':True,'kind':'Deployment','verbs':['get','delete']}]})
            if self.path=='/api/v1':return self.send(200,{'kind':'APIResourceList','groupVersion':'v1','resources':[]})
            if self.path.startswith('/apis/apps/v1/namespaces/mail-system/deployments/demo'):
                if change=='missing' or state['deleted']:return self.send(404,{'kind':'Status','apiVersion':'v1','status':'Failure','reason':'NotFound','code':404,'message':'not found'})
                obj={'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'demo','namespace':'mail-system','uid':state['uid'],'resourceVersion':state['resourceVersion']}}
                if change=='missing_uid':del obj['metadata']['uid']
                received.append(obj)
                return self.send(200,obj)
            self.send(404,{'kind':'Status','status':'Failure','reason':'NotFound','code':404})
        def do_DELETE(self):
            raw=b''
            if self.headers.get('Transfer-Encoding')=='chunked':
                while True:
                    size=int(self.rfile.readline().strip(),16)
                    if not size:self.rfile.readline();break
                    raw+=self.rfile.read(size);self.rfile.read(2)
            else:raw=self.rfile.read(int(self.headers['Content-Length']))
            body=json.loads(raw);deletes.append((self.path,body))
            if change=='uid':state['uid']='replacement-uid'
            if change=='version':state['resourceVersion']='43'
            pre=body.get('preconditions',{})
            if pre!={'uid':state['uid'],'resourceVersion':state['resourceVersion']}:
                return self.send(409,{'apiVersion':'v1','kind':'Status','status':'Failure','reason':'Conflict','message':'preconditions failed','code':409})
            state['deleted']=True
            self.send(200,{'apiVersion':'v1','kind':'Status','status':'Success','code':200})
    server=ThreadingHTTPServer(('127.0.0.1',0),API);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    config=tmp_path/'kubeconfig';config.write_text(json.dumps({'apiVersion':'v1','kind':'Config','clusters':[{'name':'fixture','cluster':{'server':f'http://127.0.0.1:{server.server_port}'}}],'users':[{'name':'fixture','user':{}}],'contexts':[{'name':'fixture','context':{'cluster':'fixture','user':'fixture'}}],'current-context':'fixture'}))
    monkeypatch.setenv('KUBECONFIG',str(config))
    for key in ('ACTIONS_ID_TOKEN_REQUEST_URL','ACTIONS_ID_TOKEN_REQUEST_TOKEN','EXECUTOR_AUDIENCE'):monkeypatch.delenv(key,raising=False)
    contract={'spec':{'lifecycle':{'prune':True,'deletionAllowlist':['apps/Deployment/mail-system/demo'],'protectedKinds':[]}}}
    previous={'inventory':['apps/Deployment/mail-system/demo'],'objectRefs':[{'apiVersion':'apps/v1','kind':'Deployment','name':'demo','namespace':'mail-system',**({} if change=='no_prior_uid' else {'uid':'original-uid'})}]}
    try:
        instance=module.Executor()
        if change in ('uid','version','missing_uid','before_get','no_prior_uid'):
            with pytest.raises(module.Rejected):instance.prune(previous,set(),contract,'reviewed-manager')
        else:instance.prune(previous,set(),contract,'reviewed-manager')
        assert len(deletes)==(0 if change in ('missing','missing_uid','before_get','no_prior_uid') else 1)
        if deletes:
            path,body=deletes[0]
            assert path=='/apis/apps/v1/namespaces/mail-system/deployments/demo'
            assert body=={'apiVersion':'v1','kind':'DeleteOptions','propagationPolicy':'Background','preconditions':{'uid':'original-uid','resourceVersion':'42'}}
        assert state['deleted']==(change=='none')
        if change=='uid':assert state['uid']=='replacement-uid'
    finally:server.shutdown();server.server_close();thread.join(timeout=3)
