"""Loopback-only runtime harness for Go/PG/HTTP/Kubernetes contract tests.

This test helper never accepts arbitrary Kubernetes commands or production
contexts. It exercises the real runtime module against a disposable local API.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/cloud-platform'))
import conformance_read_runtime as runtime

p=argparse.ArgumentParser();p.add_argument('--kubeconfig',required=True);p.add_argument('--authority',required=True)
p.add_argument('--fault',choices=['none','lost-after-create','absent-unknown'],default='none');args=p.parse_args()
assert args.authority.startswith('http://127.0.0.1:')
config=json.loads(subprocess.run(['kubectl','--kubeconfig',args.kubeconfig,'config','view','--minify','-o','json'],capture_output=True,text=True,check=True).stdout)
assert config['current-context']=='kind-codex-4140-handoff' and config['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
os.environ['CONFORMANCE_READ_INTAKE_ENABLED']='true'
counts={'creates':0,'effects':0}


class Service:
    def kubectl_exec(self,argv,stdin=None,timeout=10):
        assert argv[0] in ('get','create','exec')
        if argv[0]=='create':
            value=json.loads(stdin)
            assert argv in (['create','-f','-','-o','json'],['create','--dry-run=server','-f','-','-o','json']) and value['kind']=='APIConformanceRun'
            assert value['metadata']['namespace']==runtime.NS and value['spec']['targetRef']==runtime.TARGET
            assert value['spec']['mode']=='read' and value['spec']['trigger']=='manual' and isinstance(value['spec']['operationBinding'],dict)
            if '--dry-run=server' not in argv:counts['creates']+=1
        elif argv[0]=='exec':
            assert argv==['exec','-n',runtime.NS,argv[3],'-c','controller','--','sha256sum','/app/controller.py'] and argv[3].startswith('api-conformance-controller-')
        elif argv[:3]==['get','pods','-n']:
            assert argv==['get','pods','-n',runtime.NS,'-l','app.kubernetes.io/name=api-conformance-controller','-o','json']
        else:
            assert argv[1] in ('apiconformancetargets.conformance.re8ch.com','apiconformanceruns.conformance.re8ch.com','deployments.apps','replicasets.apps','pods')
            assert argv[3:]==['-n',runtime.NS,'-o','json','--ignore-not-found=true']
            if argv[1].startswith('apiconformancetargets.'):assert argv[2]==runtime.TARGET
            elif argv[1].startswith('apiconformanceruns.'):assert argv[2].startswith('identity-read-')
            elif argv[1]=='deployments.apps':assert argv[2]=='api-conformance-controller'
            else:assert argv[2].startswith('api-conformance-controller-')
        out=subprocess.run(['kubectl','--kubeconfig',args.kubeconfig,*argv],input=stdin,capture_output=True,text=True,timeout=timeout)
        return {'exitCode':out.returncode,'stdout':out.stdout,'stderr':out.stderr,'truncated':False}


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        assert self.path=='/fixture-counts';self.send_response(200);self.end_headers();self.wfile.write(json.dumps(counts).encode())
    def do_POST(self):
        assert self.path=='/v1/gitops/conformance-read-runtime'
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        try:
            if body['action']=='effect':
                counts['effects']+=1
                if args.fault=='absent-unknown':
                    grant=runtime.journal_grant(args.authority,self.headers.get('Authorization',''),body['operationId'],True)
                    runtime.validate_grant(grant,body['operationId']);self.send_response(503);self.end_headers();return
            value=runtime.execute(Service(),self.headers.get('Authorization',''),body,authority=args.authority)
            if body['action']=='effect' and args.fault=='lost-after-create':self.send_response(503);self.end_headers();return
            self.send_response(200);self.end_headers();self.wfile.write(json.dumps(value).encode())
        except Exception:
            self.send_response(503);self.end_headers();self.wfile.write(b'{"error":"fixture-unconfirmed"}')


server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
print(json.dumps({'url':'http://127.0.0.1:'+str(server.server_port)}),flush=True)
server.serve_forever()
