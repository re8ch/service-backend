"""Fixed runtime trusts only the PG-owning Go authority, never caller receipts."""
import copy
import importlib.util
import json
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path

import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/cloud-platform'))
import conformance_read_runtime as r
OP='op_11111111-1111-4111-8111-111111111111'
UID='22222222-2222-4222-8222-222222222222'


def target():
    return {'apiVersion':'conformance.re8ch.com/v1alpha1','kind':'APIConformanceTarget','metadata':{'name':r.TARGET,'namespace':r.NS,'uid':UID,'generation':2,'resourceVersion':'7'},
        'spec':{'repository':r.PUBLICATION['repository'],'branch':'master','commit':r.COMMIT,'imageDigest':r.IMAGE,'suspend':False,
        'network':{'allowedHosts':['api.re8ch.com']},'baseUrl':'https://api.re8ch.com/auth','schema':{'url':'https://api.re8ch.com/auth/v2/openapi.yaml','sha256':r.SCHEMA},'github':{'installationId':'171153917'},
        'operations':{'readOperationIds':['listUsers','listOrganizations'],'mutationOperationIds':[],'allowGeneratedMutations':False}}}


def grant(value):
    command={'version':2,'action':'conformance_read_request','resourceRef':'conformance://admin/re8ch/'+r.TARGET,'serviceClass':'platform.api-conformance.read.v1',
        'parameters':{},'precondition':{'uid':UID,'generation':2},'conformance':{'scopeKind':'platform','clusterRef':'re8ch','targetRef':r.TARGET,
        'targetSpecSha256':r.hash_spec(value['spec']),'publication':r.PUBLICATION}}
    run={'apiVersion':'conformance.re8ch.com/v1alpha1','kind':'APIConformanceRun','metadata':{'name':'identity-read-'+OP[3:].replace('-',''),'namespace':r.NS,
        'labels':{'conformance.re8ch.com/target':r.TARGET},'annotations':{'conformance.re8ch.com/request-profile':r.PROFILE,'conformance.re8ch.com/operation-id':OP,
        'conformance.re8ch.com/request-hash':'sha256:'+'a'*64,'conformance.re8ch.com/target-uid':UID,'conformance.re8ch.com/target-generation':'2',
        'conformance.re8ch.com/target-spec-sha256':command['conformance']['targetSpecSha256']}},
        'spec':{'operationBinding':{'profile':r.PROFILE,'operationId':OP,'requestHash':'sha256:'+'a'*64,'targetUID':UID,'targetGeneration':2,'targetSpecSha256':command['conformance']['targetSpecSha256']},'targetRef':r.TARGET,'mode':'read','trigger':'manual','commit':r.COMMIT,'imageDigest':r.IMAGE,'publication':r.PUBLICATION}}
    return {'operationId':OP,'requestHash':'sha256:'+'a'*64,'command':command,'mode':'Execute','run':run,'attempt':1}


class Provider:
    def __init__(self):
        self.target=target();self.run=None;self.calls=[];self.prune_binding=False;self.actual_hash=r.controller_source_hash()
        self.dep={'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'api-conformance-controller','uid':'deployment-uid','resourceVersion':'10','generation':1},
                  'status':{'observedGeneration':1,'replicas':1,'updatedReplicas':1,'readyReplicas':1,'availableReplicas':1,'conditions':[{'type':'Available','status':'True'}]}}
        self.pod={'apiVersion':'v1','kind':'Pod','metadata':{'name':'api-conformance-controller-fixture-pod','uid':'pod-uid','resourceVersion':'11',
                 'ownerReferences':[{'kind':'ReplicaSet','name':'api-conformance-controller-fixture','uid':'rs-uid','controller':True}]},
            'spec':{'containers':[{'name':'controller','image':r.CONTROLLER_IMAGE,'command':['python','/app/controller.py'],'volumeMounts':[{'name':'code','mountPath':'/app','readOnly':True}]}],
                    'volumes':[{'name':'code','configMap':{'name':'fixture','optional':False,'items':[{'key':'controller-'+r.controller_source_hash()+'.py','path':'controller.py'}]}}]},
            'status':{'phase':'Running','containerStatuses':[{'name':'controller','ready':True}]}}
        self.rs={'apiVersion':'apps/v1','kind':'ReplicaSet','metadata':{'uid':'rs-uid','ownerReferences':[{'kind':'Deployment','name':'api-conformance-controller','uid':'deployment-uid','controller':True}]}}
    def kubectl_exec(self,argv,stdin=None,timeout=None):
        self.calls.append(argv)
        assert argv[0] in ('get','create','exec')
        if argv[0]=='exec':
            assert argv==['exec','-n',r.NS,self.pod['metadata']['name'],'-c','controller','--','sha256sum','/app/controller.py']
            return {'exitCode':0,'stdout':self.actual_hash+'  /app/controller.py\n'}
        if argv[0]=='create':
            value=json.loads(stdin)
            if '--dry-run=server' in argv:
                if self.prune_binding:value['spec'].pop('operationBinding')
                return {'exitCode':0,'stdout':json.dumps(value)}
            assert self.run is None
            self.run=value;self.run['metadata'].update(uid='33333333-3333-4333-8333-333333333333',resourceVersion='8')
            return {'exitCode':0,'stdout':json.dumps(self.run)}
        if argv[:3]==['get','pods','-n']:value={'items':[self.pod]}
        else:
            assert argv[3:]==['-n',r.NS,'-o','json','--ignore-not-found=true']
            value={'apiconformancetargets.conformance.re8ch.com':self.target,'apiconformanceruns.conformance.re8ch.com':self.run,
                   'deployments.apps':self.dep,'replicasets.apps':self.rs,'pods':self.pod}[argv[1]]
        return {'exitCode':0,'stdout':json.dumps(value) if value is not None else ''}


@pytest.fixture
def authority(monkeypatch):
    monkeypatch.setenv('CONFORMANCE_READ_INTAKE_ENABLED','true')
    state={'claimed':False,'requests':[],'grant':grant(target())}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):self.answer(False)
        def do_POST(self):
            assert self.rfile.read(int(self.headers['Content-Length']))==b'{}';self.answer(True)
        def answer(self,consume):
            state['requests'].append((self.command,self.path))
            assert self.path=='/internal/conformance-read/'+OP+('/dispatch-consume' if consume else '')
            if self.headers.get('Authorization')!='Bearer local-fixture-only':self.send_response(401);self.end_headers();return
            out=copy.deepcopy(state['grant']);out['mode']='Execute' if consume and not state['claimed'] else 'Reconcile'
            if consume:state['claimed']=True
            self.send_response(200);self.end_headers();self.wfile.write(json.dumps(out).encode())
    http=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
    yield state,'http://127.0.0.1:'+str(http.server_port)
    http.shutdown();thread.join();http.server_close()


def invoke(p,origin,action='effect',token='local-fixture-only'):
    return r.execute(p,'Bearer '+token,{'action':action,'operationId':OP},authority=origin)


def test_real_http_authority_consumes_once_then_only_get(authority):
    state,origin=authority;p=Provider()
    assert invoke(p,origin)=={'disposition':'creation-attempted'}
    assert invoke(p,origin)['run']['spec']==state['grant']['run']['spec']
    assert sum(x[0]=='create' and '--dry-run=server' not in x for x in p.calls)==1
    assert invoke(p,origin,'observe')['run']['metadata']['uid']=='33333333-3333-4333-8333-333333333333'


def test_unknown_absent_request_never_recreates(authority):
    state,origin=authority;state['claimed']=True;p=Provider()
    assert invoke(p,origin)=={'run':None}
    assert all(x[0]=='get' for x in p.calls)


@pytest.mark.parametrize('fault',['uid','generation','spec'])
def test_fresh_precondition_drift_consumes_but_cannot_write(authority,fault):
    state,origin=authority;p=Provider()
    if fault=='spec':p.target['spec']['limits']={'maxRequests':999}
    else:p.target['metadata'][fault]=3 if fault=='generation' else 'different'
    with pytest.raises(ValueError):invoke(p,origin)
    assert state['claimed'] is True and not any(x[0]=='create' and '--dry-run=server' not in x for x in p.calls)
    assert invoke(p,origin)=={'run':None}
    assert not any(x[0]=='create' and '--dry-run=server' not in x for x in p.calls)


@pytest.mark.parametrize('fault',['action','class','publication','parameters','run-mode','run-status','extra-field','bad-generation'])
def test_untrusted_or_different_authority_command_rejected(authority,fault):
    state,origin=authority;g=state['grant'];c=g['command'];p=Provider()
    if fault=='action':c['action']='mutation'
    elif fault=='class':c['serviceClass']='other'
    elif fault=='publication':c['conformance']['publication']={**r.PUBLICATION,'commit':'a'*40}
    elif fault=='parameters':c['parameters']={'token':'fake-value-must-not-be-accepted'}
    elif fault=='run-mode':g['run']['spec']['mode']='mutation'
    elif fault=='run-status':g['run']['status']={'phase':'Succeeded'}
    elif fault=='extra-field':c['result']={'success':True}
    else:c['precondition']['generation']=True
    with pytest.raises(ValueError):invoke(p,origin)
    assert p.calls==[]


def test_invalid_actor_and_default_closed_do_not_touch_provider(authority,monkeypatch):
    state,origin=authority;p=Provider()
    with pytest.raises(urllib.error.HTTPError):invoke(p,origin,token='different')
    assert p.calls==[]
    monkeypatch.setenv('CONFORMANCE_READ_INTAKE_ENABLED','false')
    with pytest.raises(ValueError):invoke(p,origin)
    assert p.calls==[]


@pytest.mark.parametrize('origin',['','http://unreviewed.example','https://user:password@example.com','https://example.com/path','https://example.com?q=x','https://example.com#x'])
def test_missing_or_unsafe_callback_configuration_fails_closed(monkeypatch,origin):
    monkeypatch.setenv('CONFORMANCE_READ_JOURNAL_ORIGIN',origin)
    with pytest.raises(ValueError):r.configured_authority()


def load_controller(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/'operations/api-conformance'))
    spec=importlib.util.spec_from_file_location('manual_read_profile_controller',ROOT/'operations/api-conformance/controller.py')
    c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c);return c


@pytest.mark.parametrize('fault',['uid','generation','spec','mode','operation','profile','request-hash'])
def test_controller_rejects_admitted_read_after_identity_or_policy_change(monkeypatch,fault):
    c=load_controller(monkeypatch);t=target();run=grant(t)['run'];assert c.admitted_read_matches(run,t)
    if fault=='spec':t['spec']['limits']={'maxRequests':999}
    elif fault in ('uid','generation'):t['metadata'][fault]='different'
    elif fault=='mode':run['spec']['mode']='mutation'
    else:run['spec']['operationBinding'][{'operation':'operationId','profile':'profile','request-hash':'requestHash'}[fault]]='different'
    assert not c.admitted_read_matches(run,t)
    assert c.admitted_read_matches({'metadata':{},'spec':{}},t) is True  # existing v1 path unchanged

def test_status_only_rv_change_is_not_a_material_precondition(authority):
    state,origin=authority;p=Provider();p.target['metadata']['resourceVersion']='8'
    assert invoke(p,origin)=={'disposition':'creation-attempted'}
    assert sum(x[0]=='create' and '--dry-run=server' not in x for x in p.calls)==1


def test_metadata_is_trace_not_publication_authority(monkeypatch):
    c=load_controller(monkeypatch);t=target();run=grant(t)['run']
    run['metadata']['annotations']={'conformance.re8ch.com/request-profile':'changed-trace'}
    assert c.admitted_read_matches(run,t)
    assert c.current_publication(run,t)
    t['metadata']['uid']='recreated'
    assert not c.current_publication(run,t)


def test_old_schema_pruning_fails_before_any_run_creation(authority):
    state,origin=authority;p=Provider();p.prune_binding=True
    with pytest.raises(ValueError):invoke(p,origin)
    assert p.run is None and not any(x[0]=='create' and '--dry-run=server' not in x for x in p.calls)
    assert invoke(p,origin)=={'run':None}


@pytest.mark.parametrize('fault',['old-pod-code','unready','old-required-alias','wrong-owner','different-command'])
def test_activation_requires_actual_controller_feature(authority,fault):
    state,origin=authority;p=Provider()
    if fault=='old-pod-code':p.actual_hash='0'*64
    elif fault=='unready':p.dep['status']['readyReplicas']=0
    elif fault=='old-required-alias':p.pod['spec']['volumes'][0]['configMap']['items'][0]['key']='old.py'
    elif fault=='wrong-owner':p.rs['metadata']['ownerReferences'][0]['uid']='other'
    else:p.pod['spec']['containers'][0]['command']=['python','/app/old.py']
    with pytest.raises(ValueError):invoke(p,origin)
    assert p.run is None and not any(x[0]=='create' for x in p.calls)


def test_reviewed_origin_is_required_and_environment_cannot_replace_it(monkeypatch,tmp_path):
    policy=tmp_path/'authority.json';policy.write_text(json.dumps({'profile':r.PROFILE,'enabled':True,'journalOrigin':'https://approved-go.example.invalid'}))
    monkeypatch.setattr(r,'AUTHORITY_PATH',policy)
    monkeypatch.setenv('CONFORMANCE_READ_JOURNAL_ORIGIN','https://different.example.invalid')
    with pytest.raises(ValueError):r.configured_authority()
    monkeypatch.setenv('CONFORMANCE_READ_JOURNAL_ORIGIN','https://approved-go.example.invalid')
    assert r.configured_authority()=='https://approved-go.example.invalid'
    policy.write_text(json.dumps({'profile':r.PROFILE,'enabled':False,'journalOrigin':'https://approved-go.example.invalid'}))
    with pytest.raises(ValueError):r.configured_authority()


@pytest.mark.parametrize('value',[1.0,float('nan'),float('inf'),2**63])
def test_noncanonical_target_numbers_fail_closed(value):
    with pytest.raises(ValueError):r.hash_spec({'number':value})


def test_old_crd_marker_cannot_downgrade_to_legacy_manual(monkeypatch):
    c=load_controller(monkeypatch);t=target();run=grant(t)['run'];run['spec'].pop('operationBinding')
    assert not c.admitted_read_matches(run,t)


@pytest.mark.parametrize('fault',['uid','generation','spec'])
def test_finish_cannot_promote_an_old_binding_to_current_target(monkeypatch,fault):
    c=load_controller(monkeypatch);t=target();run=grant(t)['run'];t['status']={'consecutivePasses':10}
    if fault=='spec':t['spec']['limits']={'maxRequests':201}
    elif fault=='generation':t['metadata']['generation']=3
    else:t['metadata']['uid']='recreated'
    patches=[];published=[]
    monkeypatch.setattr(c,'patch_status',lambda *a,**k:patches.append((a,k)))
    monkeypatch.setattr(c,'publish',lambda *a:published.append(a))
    report=c.failed_report(run);report.update(status='passed',exitCode=0,lifecycle={'setup':'not_run','test':'passed','cleanup':'not_run','reversal':'not_run'})
    report['counts'].update(generated=6,operationsTotal=2,operationsSelected=2,operationsTested=2)
    report=c.project_report(report,run)
    c.finish_run(run,report,t)
    assert all(x[0][0]=='apiconformanceruns' for x in patches)
    assert published[0][2]==0
    assert published[0][0]['spec']['commit']==r.COMMIT
    assert t['status']['consecutivePasses']==10


def test_slow_dryrun_cannot_use_a_successor_reconciliation_lease(authority):
    state,origin=authority;p=Provider();base=p.kubectl_exec
    def slow(argv,**kwargs):
        value=base(argv,**kwargs)
        if '--dry-run=server' in argv:state['grant']['attempt']=2
        return value
    p.kubectl_exec=slow
    with pytest.raises(ValueError):invoke(p,origin)
    assert p.run is None and not any(x[0]=='create' and '--dry-run=server' not in x for x in p.calls)
