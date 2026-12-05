"""One fixed PG-authorized read request, executed by the existing runtime role.

This is separate from both native CLI authentication and release-projection
consumers. The fixed Go authority verifies the original user and its live PG
lease; no caller supplies a tenant, command, success result or Kubernetes argv.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.parse
import urllib.request
import re8ch_observability as observation

TARGET='identity-public-denial-contract'
NS='api-conformance-system'
PROFILE='identity-public-denial-read/v1'
COMMIT='7036d6c546ee28281ed956dd9c649f3972e7ea1c'
IMAGE='sha256:459e5c72a9163514ad85c226cd84f61614a155712b1c5c94bf3ed8a1a97f8138'
SCHEMA='1b56678cc792a5df52cab791bca88670b1fb5b9e13ea2bd4fbfc866680982878'
PUBLICATION={'repository':'re8ch/cloud-functions','branch':'master','commit':COMMIT,'imageDigest':IMAGE,'schemaSha256':SCHEMA,'installationId':'171153917'}
AUTHORITY_PATH=Path(__file__).with_name('conformance-read-authority.json')
ID=re.compile(r'op_[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')


def require(value):
    if not value:raise ValueError('fixed conformance read authority differs')


def hash_spec(value):
    def numbers(v):
        if type(v) is float:raise ValueError('non-integer conformance target number')
        if type(v) is int:require(-(2**63)<=v<2**63)
        elif isinstance(v,dict):
            for child in v.values():numbers(child)
        elif isinstance(v,list):
            for child in v:numbers(child)
    numbers(value)
    return 'sha256:'+hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def configured_authority():
    # The image contains one reviewed source authority. Environment variables
    # cannot substitute another server for the PG-owning Go verifier.
    policy=json.loads(AUTHORITY_PATH.read_text())
    require(isinstance(policy,dict) and set(policy)=={'profile','enabled','journalOrigin'} and
            policy['profile']==PROFILE and policy['enabled'] is True and isinstance(policy['journalOrigin'],str))
    origin=policy['journalOrigin']
    require(os.getenv('CONFORMANCE_READ_JOURNAL_ORIGIN','')==origin)
    p=urllib.parse.urlsplit(origin)
    require(origin and p.hostname and (p.port is None or 1<=p.port<=65535) and not p.username and not p.password and not p.query and not p.fragment and p.path=='' and
            (p.scheme=='https' or p.scheme=='http' and p.hostname and p.hostname.endswith('.svc.cluster.local')))
    return origin


def journal_grant(origin,authorization,operation_id,consume,*,opener=None):
    require(isinstance(authorization,str) and authorization.startswith('Bearer ') and len(authorization)<=32768)
    path='/internal/conformance-read/'+operation_id+('/dispatch-consume' if consume else '') if operation_id else '/internal/conformance-read/authorize'
    request=urllib.request.Request(origin+path,method='POST' if consume else 'GET',
        data=b'{}' if consume else None,headers={**observation.headers(),'Authorization':authorization,'Content-Type':'application/json'})
    opener=opener or urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    with opener.open(request,timeout=10) as response:
        require(response.status==200);raw=response.read(65537);require(len(raw)<=65536)
        return json.loads(raw)


def validate_grant(grant,operation_id):
    require(isinstance(grant,dict) and set(grant)=={'operationId','requestHash','command','mode','run','attempt'} and
            grant['operationId']==operation_id and type(grant['attempt']) is int and grant['attempt']>=1 and grant['mode'] in ('Execute','Reconcile') and
            re.fullmatch(r'sha256:[0-9a-f]{64}',grant['requestHash']))
    c=grant['command'];require(set(c)=={'version','action','resourceRef','serviceClass','parameters','precondition','conformance'})
    require(type(c['version']) is int and c['version']==2 and c['action']=='conformance_read_request' and
            c['resourceRef']=='conformance://admin/re8ch/'+TARGET and c['serviceClass']=='platform.api-conformance.read.v1' and c['parameters']=={})
    p=c['precondition'];require(set(p)=={'uid','generation'} and type(p['generation']) is int and p['generation']>0 and
            re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}',p['uid']))
    s=c['conformance'];require(set(s)=={'scopeKind','clusterRef','targetRef','targetSpecSha256','publication'} and
            s['scopeKind']=='platform' and s['clusterRef']=='re8ch' and s['targetRef']==TARGET and
            re.fullmatch(r'sha256:[0-9a-f]{64}',s['targetSpecSha256']) and s['publication']==PUBLICATION)
    name='identity-read-'+operation_id[3:].replace('-','')
    expected={'apiVersion':'conformance.re8ch.com/v1alpha1','kind':'APIConformanceRun',
        'metadata':{'name':name,'namespace':NS,'labels':{'conformance.re8ch.com/target':TARGET},'annotations':{
            'conformance.re8ch.com/request-profile':PROFILE,'conformance.re8ch.com/operation-id':operation_id,
            'conformance.re8ch.com/request-hash':grant['requestHash'],'conformance.re8ch.com/target-uid':p['uid'],
            'conformance.re8ch.com/target-spec-sha256':s['targetSpecSha256'],'conformance.re8ch.com/target-generation':str(p['generation'])}},
        'spec':{'operationBinding':{'profile':PROFILE,'operationId':operation_id,'requestHash':grant['requestHash'],'targetUID':p['uid'],'targetGeneration':p['generation'],'targetSpecSha256':s['targetSpecSha256']},'targetRef':TARGET,'mode':'read','trigger':'manual','commit':COMMIT,'imageDigest':IMAGE,'publication':PUBLICATION}}
    require(grant['run']==expected)
    return c,expected


def get(target,resource,name):
    result=target.kubectl_exec(['get',resource,name,'-n',NS,'-o','json','--ignore-not-found=true'],timeout=10)
    require(result.get('exitCode')==0 and not result.get('truncated'))
    return json.loads(result['stdout']) if result.get('stdout','').strip() else None


def projected(value):
    if value is None:return None
    return {k:value[k] for k in ('apiVersion','kind','metadata','spec')}


def target_matches(value,c):
    if not isinstance(value,dict):return False
    m=value.get('metadata',{});s=value.get('spec',{});p=c['precondition'];a=c['conformance'];ops=s.get('operations',{})
    publication={k:s.get(k) for k in ('repository','commit','branch','imageDigest')}
    publication.update(schemaSha256=s.get('schema',{}).get('sha256'),installationId=s.get('github',{}).get('installationId'))
    return (value.get('apiVersion')=='conformance.re8ch.com/v1alpha1' and value.get('kind')=='APIConformanceTarget' and
        m.get('name')==TARGET and m.get('namespace')==NS and m.get('uid')==p['uid'] and
        type(m.get('generation')) is int and m['generation']==p['generation'] and
        hash_spec(s)==a['targetSpecSha256'] and publication==PUBLICATION and 'authSecretRef' not in s and 'canary' not in s and
        s.get('baseUrl')=='https://api.re8ch.com/auth' and s.get('schema',{}).get('url')=='https://api.re8ch.com/auth/v2/openapi.yaml' and
        s.get('network',{}).get('allowedHosts')==['api.re8ch.com'] and s.get('suspend') is False and
        ops.get('readOperationIds')==['listUsers','listOrganizations'] and ops.get('mutationOperationIds')==[] and ops.get('allowGeneratedMutations') is False)


CONTROLLER_IMAGE='python:3.13-alpine@sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d'


def controller_source_hash():
    packaged=Path('/srv/service-backend/operations/api-conformance/controller.py')
    source=packaged if packaged.is_file() else Path(__file__).resolve().parents[1]/'api-conformance/controller.py'
    raw=source.read_bytes()
    require(b'operationBinding' in raw and b'admitted_read_matches' in raw)
    return hashlib.sha256(raw).hexdigest()


def controller_feature_ready(target):
    """Bind activation to the actual current Pod bytes, never CRD existence.

    All commands are fixed GETs or one sha256sum of this one controller file.
    No shell, Secret, arbitrary exec argument or new identity is accepted.
    """
    expected=controller_source_hash()
    deployment=get(target,'deployments.apps','api-conformance-controller')
    require(isinstance(deployment,dict) and deployment.get('apiVersion')=='apps/v1' and deployment.get('kind')=='Deployment')
    dm=deployment.get('metadata',{});status=deployment.get('status',{})
    require(isinstance(dm.get('uid'),str) and dm['uid'] and isinstance(dm.get('resourceVersion'),str) and dm['resourceVersion'] and type(dm.get('generation')) is int and type(status.get('observedGeneration')) is int and status.get('observedGeneration')==dm['generation'] and
            all(type(status.get(k)) is int and status[k]==1 for k in ('replicas','updatedReplicas','readyReplicas','availableReplicas')) and
            any(c.get('type')=='Available' and c.get('status')=='True' for c in status.get('conditions',[])))
    listed=target.kubectl_exec(['get','pods','-n',NS,'-l','app.kubernetes.io/name=api-conformance-controller','-o','json'],timeout=10)
    require(listed.get('exitCode')==0 and not listed.get('truncated'))
    pods=[x for x in json.loads(listed['stdout']).get('items',[]) if not x.get('metadata',{}).get('deletionTimestamp')]
    require(len(pods)==1);pod=pods[0];pm=pod.get('metadata',{});ps=pod.get('spec',{})
    require(isinstance(pm.get('uid'),str) and pm['uid'] and isinstance(pm.get('resourceVersion'),str) and pm['resourceVersion'] and re.fullmatch(r'api-conformance-controller-[a-z0-9-]+',pm.get('name','')) and pod.get('status',{}).get('phase')=='Running' and
            any(x.get('name')=='controller' and x.get('ready') is True for x in pod.get('status',{}).get('containerStatuses',[])))
    containers=[x for x in ps.get('containers',[]) if x.get('name')=='controller'];require(len(containers)==1)
    container=containers[0]
    require(container.get('image')==CONTROLLER_IMAGE and container.get('command')==['python','/app/controller.py'] and
            any(x.get('name')=='code' and x.get('mountPath')=='/app' and x.get('readOnly') is True for x in container.get('volumeMounts',[])))
    volumes=[x.get('configMap',{}) for x in ps.get('volumes',[]) if x.get('name')=='code'];require(len(volumes)==1)
    require(volumes[0].get('optional') is False and
            [x for x in volumes[0].get('items',[]) if x.get('path')=='controller.py']==[{'key':'controller-'+expected+'.py','path':'controller.py'}])
    owners=[x for x in pm.get('ownerReferences',[]) if x.get('kind')=='ReplicaSet' and x.get('controller') is True]
    require(len(owners)==1 and re.fullmatch(r'api-conformance-controller-[a-z0-9]+',owners[0].get('name','')))
    rs=get(target,'replicasets.apps',owners[0]['name'])
    require(rs and rs.get('metadata',{}).get('uid')==owners[0].get('uid') and
            any(x.get('kind')=='Deployment' and x.get('controller') is True and x.get('uid')==dm.get('uid') and x.get('name')=='api-conformance-controller'
                for x in rs.get('metadata',{}).get('ownerReferences',[])))
    result=target.kubectl_exec(['exec','-n',NS,pm['name'],'-c','controller','--','sha256sum','/app/controller.py'],timeout=10)
    require(result.get('exitCode')==0 and not result.get('truncated') and result.get('stdout','').split()==[expected,'/app/controller.py'])
    # A rolling/recreated Pod or changed Deployment cannot supply an as-of-now
    # feature proof based on an earlier object's bytes.
    after_pod=get(target,'pods',pm['name']);after_deployment=get(target,'deployments.apps','api-conformance-controller')
    require(after_pod and after_deployment and after_pod.get('metadata',{}).get('uid')==pm.get('uid') and
            after_pod['metadata'].get('resourceVersion')==pm.get('resourceVersion') and
            after_deployment.get('metadata',{}).get('uid')==dm.get('uid') and
            after_deployment['metadata'].get('resourceVersion')==dm.get('resourceVersion'))
    return {'controllerSourceSha256':expected}


def execute(service,authorization,body,*,authority=None,opener=None):
    require(os.getenv('CONFORMANCE_READ_INTAKE_ENABLED')=='true')
    require(isinstance(body,dict) and set(body)=={'action','operationId'} and body['action'] in ('target','effect','observe') and
            isinstance(body['operationId'],str) and (body['action']=='target' and not body['operationId'] or ID.fullmatch(body['operationId'])))
    origin=authority if authority is not None else configured_authority()
    if body['action']=='target' and not body['operationId']:
        scope=journal_grant(origin,authorization,'',False,opener=opener)
        require(scope=={'profile':PROFILE,'scopeKind':'platform','tenantRef':'admin','clusterRef':'re8ch','targetRef':TARGET})
        command=run=None
    else:
        grant=journal_grant(origin,authorization,body['operationId'],body['action']=='effect',opener=opener)
        command,run=validate_grant(grant,body['operationId'])
    selected=service.for_cluster('re8ch') if hasattr(service,'for_cluster') else contextlib.nullcontext((service,{}))
    with selected as (target,_):
        if body['action']=='target':
            feature=controller_feature_ready(target)
            return {'target':projected(get(target,'apiconformancetargets.conformance.re8ch.com',TARGET)),'controllerFeature':feature}
        if body['action']=='effect' and grant['mode']=='Execute':
            controller_feature_ready(target)
            require(target_matches(get(target,'apiconformancetargets.conformance.re8ch.com',TARGET),command))
            # Exactly one consumed dispatch may issue POST. Its return code is
            # not accepted as completion evidence; Go performs a fresh GET.
            dry=target.kubectl_exec(['create','--dry-run=server','-f','-','-o','json'],stdin=json.dumps(run),timeout=10)
            require(dry.get('exitCode')==0 and not dry.get('truncated'))
            predicted=json.loads(dry['stdout'])
            require(predicted.get('apiVersion')==run['apiVersion'] and predicted.get('kind')==run['kind'] and predicted.get('spec')==run['spec'])
            for k,v in run['metadata'].items():require(predicted.get('metadata',{}).get(k)==v)
            # Feature/API dry-run can take time. Recheck the original actor's
            # live PG lease/attempt immediately before POST; an expired, cleared
            # or successor reconciliation lease cannot complete this dispatch.
            fresh=journal_grant(origin,authorization,body['operationId'],False,opener=opener)
            fresh_command,fresh_run=validate_grant(fresh,body['operationId'])
            require(fresh['attempt']==grant['attempt'] and fresh['requestHash']==grant['requestHash'] and fresh_command==command and fresh_run==run)
            target.kubectl_exec(['create','-f','-','-o','json'],stdin=json.dumps(run),timeout=10)
            return {'disposition':'creation-attempted'}
        return {'run':projected(get(target,'apiconformanceruns.conformance.re8ch.com',run['metadata']['name']))}
