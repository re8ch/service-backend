"""Fixed existing identity Role delta: one Job and ConfigMap, no other grant change."""
import copy
import json
from unified_bundle import canonical,digest

PROFILE='initial-identity-cli-access'
ROLE='rbac.authorization.k8s.io/Role/supabase-identity/identity-access-domain-supabase-identity'
NAME='supabase-oauth-client-gitops-cli-v1'


def rules_binding(desired):
    baseline=copy.deepcopy(desired['rules'])
    changes=[]
    for rule in baseline:
        if NAME in rule.get('resourceNames',[]):
            if (rule['apiGroups'],rule['resources'],rule['verbs']) not in [
                (['batch'],['jobs'],['get','patch','update']),([''],['configmaps'],['get','patch','update'])]:
                raise ValueError('CLI access can add only exact Job/ConfigMap named verbs')
            changes.append((tuple(rule['apiGroups']),tuple(rule['resources'])))
            rule['resourceNames'].remove(NAME)
            if not rule['resourceNames']:
                raise ValueError('CLI access must extend existing named rules')
    if set(changes)!={(('batch',),('jobs',)),(('',),('configmaps',))} or len(changes)!=2:
        raise ValueError('exact CLI access delta is unavailable')
    return baseline,{'baseRulesDigest':digest(canonical(baseline)),
                     'desiredRulesDigest':digest(canonical(desired['rules']))}


def verify_existing(executor,desired):
    baseline,binding=rules_binding(desired)
    current=json.loads(executor.command(['kubectl','get','role',
        'identity-access-domain-supabase-identity','-n','supabase-identity','-o','json']).stdout)
    if (current.get('kind')!='Role' or current.get('metadata',{}).get('namespace')!='supabase-identity'
            or current['metadata'].get('name')!='identity-access-domain-supabase-identity'
            or any(not isinstance(current['metadata'].get(key),str) or not current['metadata'][key]
                   or len(current['metadata'][key])>1024 for key in ['uid','resourceVersion'])
            or current.get('rules') not in [baseline,desired['rules']]):
        raise ValueError('existing identity Role drifted; only the reviewed CLI delta may be applied')
    return binding,{'uid':current['metadata']['uid'],'resourceVersion':current['metadata']['resourceVersion']}
