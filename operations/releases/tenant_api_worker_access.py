"""Existing identities bound to two separate server-worker grant profiles."""
import json
from unified_bundle import canonical,digest

CUBE='initial-tenant-api-cube-access'
MODEL='initial-tenant-api-aurora-key-read'
PROFILES={CUBE,MODEL}
CUBE_POD='cube-recovery-node-27fls'
CUBE_RULES=[{'apiGroups':[''],'resources':['pods'],'resourceNames':[CUBE_POD],'verbs':['get']},
            {'apiGroups':[''],'resources':['pods/exec'],'resourceNames':[CUBE_POD],'verbs':['create']}]


def read(executor,kind,name,namespace,api_version):
    value=json.loads(executor.command(['kubectl','get',kind,name,'-n',namespace,'-o','json']).stdout)
    meta=value.get('metadata',{})
    if (value.get('apiVersion')!=api_version or value.get('kind')!=kind or meta.get('name')!=name
            or meta.get('namespace')!=namespace or not meta.get('uid')):
        raise ValueError('existing fixed worker identity is missing or was replaced')
    return value,{'kind':kind,'namespace':namespace,'name':name,'uid':meta['uid']}


def binding(executor,profile):
    if profile not in PROFILES:raise ValueError('fixed worker access profile required')
    _,sa=read(executor,'ServiceAccount','tenant-api','tenant-infrastructure','v1')
    result={'serviceAccount':sa}
    if profile==CUBE:
        role,identity=read(executor,'Role','cube-egress-maintenance','cube-trial','rbac.authorization.k8s.io/v1')
        if role.get('rules')!=CUBE_RULES or role.get('aggregationRule'):
            raise ValueError('existing maintenance Role exceeds its reviewed named-Pod rules')
        identity['rulesDigest']=digest(canonical(CUBE_RULES));result['existingRole']=identity
        pod,identity=read(executor,'Pod',CUBE_POD,'cube-trial','v1')
        if pod.get('spec',{}).get('nodeName')!='r640':raise ValueError('original maintenance Pod is not on the reviewed node')
        identity['nodeName']='r640';result['existingPod']=identity
    else:
        secret,identity=read(executor,'Secret','agent-town-codex-aurora','tenant-infrastructure','v1')
        if secret.get('type','Opaque')!='Opaque':raise ValueError('scoped model credential must remain Opaque')
        result['existingSecret']=identity
    # Secret bytes and service-account tokens never enter plans or receipts.
    return result


def verify(executor,profile,expected):
    if binding(executor,profile)!=expected:raise ValueError('pre-existing worker dependency was replaced or changed')
