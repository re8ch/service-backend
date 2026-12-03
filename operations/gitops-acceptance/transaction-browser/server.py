"""Disposable local HTTP fixture; never connects to GitHub or Kubernetes."""
import sys,tempfile,json,datetime as dt
from pathlib import Path
root=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(root/'tests'),str(root/'operations/cloud-platform'),str(root/'operations/gitops-intent')]
from test_transaction_api import server_module,ThreadingHTTPServer,TransactionAPI,Store,Transactions,inputs
p=Path(tempfile.mkdtemp())/'test.sqlite';s=Store(p);j=Transactions(s)
def ready(authority):
 v=j.create('admin',{**inputs(),'authority':authority});tid=v['transactionId'];j.advance('admin',tid,'Validated','local-validation');j.advance('admin',tid,'Signed','local-cosign-fixture');n=dt.datetime.now(dt.timezone.utc);j.preflight('admin',tid,{'transactionDigest':v['transactionDigest'],'dependencyLockDigest':v['inputs']['dependencyLockDigest'],'observedAt':n.isoformat(),'expiresAt':(n+dt.timedelta(minutes=30)).isoformat(),'evidenceRef':'local-preflight','blockers':[]});return v
v=ready('ready');u=ready('unknown');a=j.resume('admin',u['transactionId'],u['transactionDigest'],'unknown-request-0001')['attempt'];j.result('admin',u['transactionId'],a['id'],'partial-or-unknown','local-timeout');other=j.create('other',inputs());s.connection.close()
server_module.authenticate={'Bearer local-admin':server_module.Identity('local-human',(server_module.ADMIN_GROUP,)),'Bearer local-observer':server_module.Identity('observer',())}.get
h=ThreadingHTTPServer(('127.0.0.1',0),server_module.Handler);h.transaction_api_factory=lambda:TransactionAPI(p,dispatch=lambda r:'local-dispatch:'+r['attempt']['id'])
Path(sys.argv[1]).write_text(json.dumps({'port':h.server_port,'id':v['transactionId'],'foreign':other['transactionId'],'digest':v['transactionDigest'],'unknown':u['transactionId'],'unknownDigest':u['transactionDigest']}));print(h.server_port,flush=True);h.serve_forever()
