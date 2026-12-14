"""Two reviewed existing Role deltas; callers cannot supply policy or namespace."""
import copy
import json
from unified_bundle import canonical,digest

PROFILE='initial-identity-cli-access'
ROLE='rbac.authorization.k8s.io/Role/supabase-identity/identity-access-domain-supabase-identity'
NAME='supabase-oauth-client-gitops-cli-v1'
USER_HUB_PROFILE='initial-user-hub-access'
POLICIES={
    PROFILE:('supabase-identity','identity-access-domain-supabase-identity',[
        (['batch'],['jobs'],NAME),([''],['configmaps'],NAME)]),
    USER_HUB_PROFILE:('auth','auth-gateway-runtime-release',[
        (['apps'],['deployments'],'re8ch-user-center'),([''],['configmaps'],'ssa-state-user-hub-runtime')]),
}


def rules_binding(desired,profile=PROFILE):
    if profile not in POLICIES:
        raise ValueError('unknown fixed existing Role policy')
    namespace,name,delta=POLICIES[profile]
    if desired.get('kind')!='Role' or desired.get('metadata',{}).get('namespace')!=namespace or desired['metadata'].get('name')!=name:
        raise ValueError('fixed existing Role target differs')
    baseline=copy.deepcopy(desired['rules'])
    changes=[]
    for rule in baseline:
        matches=[(g,r,n) for g,r,n in delta if n in rule.get('resourceNames',[])
                 and (rule.get('apiGroups'),rule.get('resources'))==(g,r)]
        if any(n in rule.get('resourceNames',[]) for _,_,n in delta) and not matches:
            raise ValueError('fixed access cannot add unreviewed resources')
        for groups,resources,name in matches:
            if rule['verbs'] != ['get','patch','update']:
                raise ValueError('fixed access can add only reviewed named get/patch/update verbs')
            changes.append((tuple(groups),tuple(resources),name))
            rule['resourceNames'].remove(name)
            if not rule['resourceNames']:
                raise ValueError('fixed access must extend existing named rules')
    expected={(tuple(g),tuple(r),n) for g,r,n in delta}
    if set(changes)!=expected or len(changes)!=len(expected):
        raise ValueError('exact fixed access delta is unavailable')
    return baseline,{'baseRulesDigest':digest(canonical(baseline)),
                     'desiredRulesDigest':digest(canonical(desired['rules']))}


def verify_existing(executor,desired,profile=PROFILE):
    baseline,binding=rules_binding(desired,profile)
    namespace,name,_=POLICIES[profile]
    current=json.loads(executor.command(['kubectl','get','role',
        name,'-n',namespace,'-o','json']).stdout)
    if (current.get('kind')!='Role' or current.get('metadata',{}).get('namespace')!=namespace
            or current['metadata'].get('name')!=name
            or any(not isinstance(current['metadata'].get(key),str) or not current['metadata'][key]
                   or len(current['metadata'][key])>1024 for key in ['uid','resourceVersion'])
            or current.get('rules') not in [baseline,desired['rules']]):
        raise ValueError('existing identity Role drifted; only the reviewed CLI delta may be applied')
    return binding,{'uid':current['metadata']['uid'],'resourceVersion':current['metadata']['resourceVersion']}
