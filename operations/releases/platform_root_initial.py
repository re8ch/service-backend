#!/usr/bin/env python3
"""Fixed signed first-install profiles executed only by an audited native owner.

The normal root workflow remains existing-only. This entry consumes no uploaded
manifests, role rules, API URL or commands and uses the same bounded Executor.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import yaml

from operation_materialize import hydrate, request, state_configmap_name, state_patch, replay_state, replay_decision
from ssa_executor import Executor as SharedExecutor, Store, load_archive, atomic_json
from unified_bundle import canonical, compile_bundle, digest, object_identity, validate_schema

ROOT = Path(__file__).resolve().parents[2]
PROFILES = {
    'initial-journal-install': ('release-transaction-journal-bootstrap.yaml', 'ai-operations'),
    'initial-projection-consumer': ('release-projection-consumer-bootstrap.yaml', 'api-conformance-runners'),
    'initial-conformance-crd-handoff': ('release-projection-controller-bootstrap.yaml', 'api-conformance-system'),
    'initial-identity-cli-access': ('identity-access-supabase-identity-executor-access.yaml', 'supabase-identity'),
    'initial-broker-network': ('broker-network-bootstrap.yaml', 'tenant-infrastructure'),
    'initial-projection-controller': ('release-projection-controller-bootstrap.yaml', 'api-conformance-system'),
}
from initial_root_trust import PROFILES as ROOT_TRUST_PROFILES
PROFILES.update(ROOT_TRUST_PROFILES)

REGISTRY = 'oci://ghcr.io/re8ch/service-backend-release/platform-root-'
WORKFLOW = '.github/workflows/platform-root-bootstrap.yml'
OWNER_CREDENTIAL = 'X509SHA256=9606ff2724c7cf23573d0cc9e678193571fa73b3a11c090ba442e458d28701f1'
KUBECONFIG = '/etc/rancher/k3s/k3s.yaml'
STATE_ROOT = Path('/var/lib/re8ch-platform-initial')


BROKER_POLICY = 'networking.k8s.io/NetworkPolicy/tenant-infrastructure/agent-federation-controller'

EXISTING_TARGETS={'initial-broker-network':(BROKER_POLICY,'broker_policy_uid'),
                  'initial-identity-cli-access':('rbac.authorization.k8s.io/Role/supabase-identity/identity-access-domain-supabase-identity','identity_role_uid')}


class Executor(SharedExecutor):
    """The shared executor with one fixed policy's existing-object precondition."""
    def apply(self, objects, field_manager, dry_run, force_objects=None, require_existing=False):
        profile=getattr(self,'initial_profile',None)
        if profile in EXISTING_TARGETS:
            target,attribute=EXISTING_TARGETS[profile]
            guarded=[]
            for item in objects:
                if object_identity(item)==target:
                    item=json.loads(json.dumps(item))
                    if profile=='initial-identity-cli-access':
                        from identity_cli_access import verify_existing
                        _,observed=verify_existing(self,item)
                        if getattr(self,attribute,observed['uid'])!=observed['uid']:
                            raise ValueError('existing identity Role was replaced')
                        item['metadata'].update(observed)
                    else:
                        if getattr(self,attribute,None):
                            item['metadata']['uid']=getattr(self,attribute)
                        item=self.with_existing_versions([item])[0]
                    setattr(self,attribute,item['metadata']['uid'])
                guarded.append(item)
            objects=guarded
        return super().apply(objects,field_manager,dry_run,force_objects,require_existing)


def objects(profile):
    if profile not in PROFILES:
        raise ValueError('unknown fixed initial profile')
    filename, namespace = PROFILES[profile]
    if profile in ROOT_TRUST_PROFILES:
        from initial_root_trust import objects as trust_objects
        docs = trust_objects(profile)
        state = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {
            'namespace': namespace, 'name': state_configmap_name('platform-root-' + profile),
            'labels': {'delivery.re8ch.com/state': 'accepted', 'delivery.re8ch.com/authority-domain': 'platform-root'}}}
        return sorted(docs + [state], key=object_identity)
    docs = [d for d in yaml.safe_load_all((ROOT/'operations/releases/platform-root-seed'/filename).read_text()) if d]
    if profile=='initial-conformance-crd-handoff':
        docs=[d for d in docs if d['kind']=='CustomResourceDefinition' and d['metadata']['name']=='apiconformanceruns.conformance.re8ch.com']
    if profile == 'initial-journal-install':
        expected = {f'{group}/{kind}/ai-operations/{name}' for group, kind, name in [
            ('apps','Deployment','re8ch-release-journal'), ('core','PersistentVolumeClaim','re8ch-release-journal'),
            ('core','Service','re8ch-release-journal'), ('core','ServiceAccount','re8ch-release-journal'),
            ('networking.k8s.io','NetworkPolicy','re8ch-release-journal'),
            ('rbac.authorization.k8s.io','Role','main-tenant-runtime-ai-operations')]}
    elif profile=='initial-projection-consumer':
        expected = {f'{group}/{kind}/api-conformance-runners/release-projection-consumer' for group, kind in
                    [('core','ServiceAccount'), ('rbac.authorization.k8s.io','Role'), ('rbac.authorization.k8s.io','RoleBinding')]}
    elif profile in EXISTING_TARGETS:
        expected = {EXISTING_TARGETS[profile][0]}
    elif profile=='initial-conformance-crd-handoff':
        from crd_ownership_handoff import IDENTITY
        expected={IDENTITY}
    else:
        expected = {'apiextensions.k8s.io/CustomResourceDefinition/_/apiconformanceruns.conformance.re8ch.com',
                    'core/ConfigMap/api-conformance-system/api-conformance-code-c7m4gf45g6',
                    'rbac.authorization.k8s.io/Role/api-conformance-system/agent-runtime-domain-api-conformance-system'}
    if len(docs) != len(expected) or {object_identity(d) for d in docs} != expected:
        raise ValueError('fixed initial inventory differs')
    state = {'apiVersion':'v1','kind':'ConfigMap','metadata':{
        'namespace':namespace,'name':state_configmap_name('platform-root-'+profile),
        'labels':{'delivery.re8ch.com/state':'accepted','delivery.re8ch.com/authority-domain':'platform-root'}}}
    return sorted(docs+[state],key=object_identity)


def contract(profile):
    docs = objects(profile)
    name = 'platform-root-'+profile
    result={'apiVersion':'delivery.re8ch.com/v1alpha1','kind':'ReleaseContract','metadata':{'name':name},'spec':{
        'authorityDomain':'platform-root','target':{'cluster':'re8ch','namespace':PROFILES[profile][1]},
        'source':{'renderer':'kustomize','revision':digest(canonical(docs)),'repository':'re8ch/service-backend',
                  'path':('operations/releases/platform-root-trust.yaml' if profile in ROOT_TRUST_PROFILES else 'operations/releases/platform-root-seed/'+PROFILES[profile][0])},
        'provenance':{'repository':'re8ch/service-backend','workflow':WORKFLOW,'ref':'refs/heads/main',
            'environment':'release-executor-platform-root','audience':'https://kube-api.re8ch.com/release-executor-platform-root',
            'signer':'https://github.com/re8ch/service-backend/'+WORKFLOW+'@refs/heads/main',
            'issuer':'https://token.actions.githubusercontent.com'},
        'authorization':{'fieldManager':('re8ch-release/main-tenant-runtime-ai-operations' if profile=='initial-journal-install'
                                         else 're8ch-release/platform-root-'+profile),
            'resources':sorted({object_identity(d).split('/')[0]+'/'+d['kind'] for d in docs}),
            'objectNames':sorted({d['metadata']['name'] for d in docs}),'allowClusterScoped':profile=='initial-projection-controller' or profile=='initial-root-trust-cluster','requireExisting':False,
            'forceConflictObjects':[object_identity(d) for d in docs if d['kind']=='Role' or (profile in ROOT_TRUST_PROFILES and d['kind']=='ClusterRole') or (profile=='initial-broker-network' and object_identity(d)==BROKER_POLICY)]},
        'inventory':{'digest':digest(canonical([object_identity(d) for d in docs]))},
        'lifecycle':{'prune':False,'healthTimeoutSeconds':300,'protectedKinds':['Namespace','Secret','PersistentVolumeClaim'],
                     'deletionAllowlist':[]}}}
    if profile in ROOT_TRUST_PROFILES:
        kinds = {d['kind'] for d in docs}
        ordered = [(['PersistentVolumeClaim','ConfigMap','ServiceAccount','Lease'], 'storage-class'),
                   (['Role','ClusterRole'], 'cluster-rbac'), (['RoleBinding','ClusterRoleBinding'], 'custom-resources'),
                   (['NetworkPolicy','Service','Deployment'], 'runtime'),
                   (['ValidatingAdmissionPolicy'], 'crd-schema'), (['ValidatingAdmissionPolicyBinding'], 'health-acceptance')]
        result['spec']['lifecycle']['stages'] = [{'name': name, 'kinds': [kind for kind in group if kind in kinds]}
                                                for group, name in ordered if kinds.intersection(group)]
    if profile=='initial-conformance-crd-handoff':
        from crd_ownership_handoff import policy, NEW_MANAGER, POLICY_PATH
        locked=policy()
        result['spec']['source']['path']=POLICY_PATH
        result['spec']['source']['revision']=digest(canonical({'objects':docs,'handoff':locked}))
        result['spec']['authorization'].update(fieldManager=NEW_MANAGER,allowClusterScoped=True,
            ownershipHandoff={'policyPath':POLICY_PATH,'policyDigest':digest(canonical(locked))})
    return result


def generate(check=False):
    from compile_broker_network_seed import generate as broker_generate
    broker_generate(check)
    from initial_root_trust import generation_snapshot
    with generation_snapshot():
        for profile in PROFILES:
            path=ROOT/'contracts/releases/platform-root'/(profile+'.yaml')
            expected=yaml.safe_dump(contract(profile),sort_keys=False)
            if check:
                if not path.is_file() or path.read_text()!=expected:
                    raise ValueError('fixed initial contract drift')
            else:
                path.parent.mkdir(parents=True,exist_ok=True);path.write_text(expected)


def compile_profile(profile, output):
    generate(check=True)
    archive, metadata=compile_bundle(contract(profile),yaml.safe_dump_all(objects(profile),sort_keys=False).encode())
    output.mkdir(parents=True,exist_ok=True)
    (output/'release.bundle').write_bytes(archive)
    metadata['payloadDigest']=digest(archive)
    (output/'bundle-metadata.json').write_bytes(canonical(metadata))
    return metadata


def validate_bundle(profile,bundle,metadata):
    generate(check=True)
    manifest,docs=load_archive(bundle)
    value=contract(profile)
    if docs!=objects(profile) or manifest['contractDigest']!=digest(canonical(value)):
        raise ValueError('signed initial bundle differs from fixed merged source')
    if json.loads(metadata.read_text())!={**manifest,'payloadDigest':digest(bundle.read_bytes())}:
        raise ValueError('initial bundle metadata differs')
    return value


def verified_source(revision,publisher_run, *, run=subprocess.run):
    if not re.fullmatch('[0-9a-f]{40}',revision) or not re.fullmatch('[1-9][0-9]*',publisher_run):
        raise ValueError('exact merged source and publisher run required')
    head=run(['git','rev-parse','HEAD'],cwd=ROOT,text=True,capture_output=True,check=True).stdout.strip()
    dirty=run(['git','status','--porcelain','--untracked-files=all'],cwd=ROOT,text=True,capture_output=True,check=True).stdout
    if head!=revision or dirty:
        raise ValueError('initializer checkout must be clean at the reviewed source revision')


def owner_target(executor):
    review={'apiVersion':'authentication.k8s.io/v1','kind':'SelfSubjectReview'}
    identity=json.loads(executor.command(['kubectl','create','--raw','/apis/authentication.k8s.io/v1/selfsubjectreviews','-f','-'],json.dumps(review)).stdout)['status']['userInfo']
    if (identity.get('username')!='system:admin'
            or identity.get('extra',{}).get('authentication.kubernetes.io/credential-id')!=[OWNER_CREDENTIAL]):
        raise ValueError('initial establishment requires the exact reviewed native owner identity')
    binding=json.loads((ROOT/'platform/cloud-platform/cluster-bindings.json').read_text())['clusters']['re8ch']
    service=json.loads(executor.command(['kubectl','get','service','kubernetes','-n','default','-o','json']).stdout)
    if service['metadata']['uid']!=binding['apiServiceRef']['uid']:
        raise ValueError('initial target is not the exact reviewed main cluster')
    return {'clusterRef':'re8ch','apiServiceUID':binding['apiServiceRef']['uid'],
            'actor':identity['username'],'credentialDigest':OWNER_CREDENTIAL}


def prepare(profile,oci_digest,revision,publisher_run,approval_ref,ownership_ref,artifact,executor):
    if (profile not in PROFILES or not re.fullmatch('sha256:[0-9a-f]{64}',oci_digest)
            or approval_ref != ('issue://re8ch/service-backend/3712' if profile in ROOT_TRUST_PROFILES else 'issue://re8ch/service-backend/4140')
            or not re.fullmatch(r'audit://[A-Za-z0-9/_:-]+',ownership_ref)):
        raise ValueError('fixed initial profile, digest, owner approval and audited ownership reference required')
    value=validate_bundle(profile,artifact/'release.bundle',artifact/'bundle-metadata.json')
    signatures=executor.command(['cosign','verify','--certificate-identity',value['spec']['provenance']['signer'],
        '--certificate-oidc-issuer',value['spec']['provenance']['issuer'],
        '--certificate-github-workflow-sha',revision,(REGISTRY+profile).removeprefix('oci://')+'@'+oci_digest],timeout=120)
    claims=json.loads(signatures.stdout)
    if not any(c.get('critical',{}).get('identity',{}).get('docker-reference')==(REGISTRY+profile).removeprefix('oci://')
               and c.get('critical',{}).get('image',{}).get('docker-manifest-digest')==oci_digest for c in claims):
        raise ValueError('signature does not bind the fixed initial repository and digest')
    from publisher_receipt import verify_completed_receipt
    completion=verify_completed_receipt(profile,oci_digest,revision,publisher_run,executor.command)
    target=owner_target(executor)
    existing=[]
    if profile in EXISTING_TARGETS:
        existing_target,attribute=EXISTING_TARGETS[profile]
        desired=next(d for d in objects(profile) if object_identity(d)==existing_target)
        if profile=='initial-identity-cli-access':
            from identity_cli_access import verify_existing
            role_binding,observed=verify_existing(executor,desired)
            current=json.loads(json.dumps(desired));current['metadata'].update(observed)
        else:
            current=executor.with_existing_versions([desired])[0]
        setattr(executor,attribute,current['metadata']['uid'])
        existing=[{'object':existing_target,'uid':current['metadata']['uid']}]
    body={'profile':profile,'artifactDigest':oci_digest,'sourceRevision':revision,'publisherRun':publisher_run,
          'approvalRef':approval_ref,'ownershipRef':ownership_ref,'target':target,
          'inventory':[object_identity(d) for d in objects(profile)],
          'contractDigest':digest(canonical(value)),'runtimeWriter':'bounded-cloud-ssa',
          'publisherRunAttempt':completion['runAttempt'],'publisherReceiptDigest':completion['receiptPredicateDigest'],
          'executionIdentity':'audited-native-owner','ownershipMode':'owner-reviewed-initial-establishment','publisherIdentity':value['spec']['provenance']['signer']}
    if profile == 'initial-root-trust-cluster':
        from initial_root_trust import verify_prerequisites
        body['rootTrustPrerequisites'] = verify_prerequisites(executor)
    if existing:
        body['existingObjects']=existing
    if profile=='initial-identity-cli-access':
        body['identityAccess']=role_binding
    if profile=='initial-conformance-crd-handoff':
        from crd_ownership_handoff import plan_binding
        body['ownershipHandoff'],observed_stage=plan_binding(executor)
    return {**body,'planHash':digest(canonical(body))}


def readback(executor, profile):
    """Prove each fixed desired field; RBAC authority is compared without defaults."""
    def contains(actual, desired):
        if isinstance(desired, dict):
            return isinstance(actual, dict) and all(key in actual and contains(actual[key], value) for key, value in desired.items())
        if isinstance(desired, list):
            return isinstance(actual, list) and len(actual) == len(desired) and all(contains(a, b) for a, b in zip(actual, desired))
        return actual == desired
    identities = []
    for desired in objects(profile):
        meta = desired['metadata']
        live = json.loads(executor.command(['kubectl','get',desired['kind'],meta['name'],*(['-n',meta['namespace']] if meta.get('namespace') else []),'-o','json']).stdout)
        if not live.get('metadata', {}).get('uid') or not contains(live, desired):
            raise ValueError('fixed initial readback differs: '+object_identity(desired))
        if profile=='initial-broker-network' and desired['kind']=='NetworkPolicy':
            if live.get('spec')!=desired['spec'] or live['metadata']['uid']!=getattr(executor,'broker_policy_uid',None):
                raise ValueError('fixed broker network policy differs or was replaced')
        if desired['kind']=='ConfigMap' and 'data' in desired:
            if live.get('data')!=desired['data'] or live.get('binaryData'):
                raise ValueError('initial controller code bytes differ')
        if desired['kind']=='CustomResourceDefinition':
            if [(v['name'],v.get('schema')) for v in live['spec']['versions']] != [(v['name'],v.get('schema')) for v in desired['spec']['versions']]:
                raise ValueError('initial CRD schema differs')
        if profile=='initial-identity-cli-access' and desired['kind']=='Role' and live['metadata']['uid']!=getattr(executor,'identity_role_uid',None):
            raise ValueError('existing identity Role was replaced')
        if desired['kind'] in {'Role','RoleBinding','ClusterRole','ClusterRoleBinding'}:
            for field in ['rules','subjects','roleRef']:
                if live.get(field) != desired.get(field):
                    raise ValueError('fixed initial RBAC authority differs')
            if live.get('aggregationRule'):
                raise ValueError('initial RBAC aggregation is forbidden')
            if any(k.startswith(('rbac.authorization.kubernetes.io/aggregate-to-', 'rbac.authorization.k8s.io/aggregate-to-')) for k in live['metadata'].get('labels', {})):
                raise ValueError('initial RBAC aggregation is forbidden')
        if desired['kind'] in {'ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding'}:
            def normalized(spec):
                result=json.loads(json.dumps(spec))
                constraints=result.get('matchConstraints')
                if constraints is not None:
                    constraints.setdefault('matchPolicy','Equivalent')
                    constraints.setdefault('namespaceSelector',{})
                    constraints.setdefault('objectSelector',{})
                    for group in ('resourceRules','excludeResourceRules'):
                        for rule in constraints.get(group,[]):
                            rule.setdefault('scope','*')
                return result
            if normalized(live['spec']) != normalized(desired['spec']):
                raise ValueError('initial trust admission boundary differs')
        if desired['kind']=='Lease':
            from writer_fence import PROTOCOL
            if (live['metadata'].get('annotations',{}).get(PROTOCOL) != 'disabled'
                    or live.get('spec',{}).get('holderIdentity')):
                raise ValueError('initial trust must leave an empty disabled writer fence')
        identities.append({'object':object_identity(desired),'uid':live['metadata']['uid']})
    return identities


def execute(profile,oci_digest,revision,publisher_run,approval_ref,ownership_ref,artifact,plan_hash=None,*,executor=None):
    # Only an opaque, node-owned reference is selected. No credential values are returned.
    os.environ['KUBECONFIG']=KUBECONFIG
    os.environ.pop('EXECUTOR_AUDIENCE',None)
    executor=executor or Executor()
    if profile in EXISTING_TARGETS and type(executor).apply is not Executor.apply:
        raise ValueError('fixed existing-object executor guard is required')
    if profile in EXISTING_TARGETS:
        executor.initial_profile=profile
    verified_source(revision,publisher_run)
    plan=prepare(profile,oci_digest,revision,publisher_run,approval_ref,ownership_ref,artifact,executor)
    if plan_hash is None:
        return plan
    if plan_hash!=plan['planHash']:
        raise ValueError('initial apply requires the exact reviewed current plan hash')
    root=STATE_ROOT/profile
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (STATE_ROOT/'native-owner.lock').open('a+') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        if profile=='initial-conformance-crd-handoff':
            from crd_ownership_handoff import execute as handoff_execute
            return handoff_execute(executor,plan,contract(profile),root)
        if (root/'in-flight.json').exists():
            raise ValueError('prior initial outcome requires audited reconciliation; do not retry')
        value=contract(profile);release=value['metadata']['name'];namespace=value['spec']['target']['namespace']
        state_name=state_configmap_name(release)
        original=None
        # A missing exact state object is valid only for first installation.
        result=executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'--ignore-not-found','-o','json'])
        if result.stdout.strip():
            original=json.loads(result.stdout)
        else:
            original={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':state_name,'namespace':namespace},'data':{}}
        original_path=root/'original-state.json';atomic_json(original_path,original)
        accepted_before=json.loads(original.get('data',{}).get('accepted-state.json','null'))
        if accepted_before:
            if profile in EXISTING_TARGETS:
                target,attribute=EXISTING_TARGETS[profile]
                bindings=json.loads(original.get('data',{}).get('initial-existing-objects.json','{}'))
                if set(bindings)!={target} or not isinstance(bindings[target],str) or not bindings[target]:
                    raise ValueError('durable existing-object identity binding is missing')
                if getattr(executor,attribute,bindings[target])!=bindings[target]:
                    raise ValueError('accepted existing object was replaced')
                setattr(executor,attribute,bindings[target])
            contract_path=ROOT/'contracts/releases/platform-root'/(profile+'.yaml')
            _,accepted_before,_=replay_state(original_path,contract_path)
            if (replay_decision(original_path,contract_path)!='eligible'
                    or accepted_before.get('clusterRef','re8ch')!='re8ch'
                    or accepted_before.get('acceptedDigest')!=oci_digest
                    or accepted_before.get('healthyDigest') not in {None,oci_digest}
                    or accepted_before.get('payloadDigest')!=digest((artifact/'release.bundle').read_bytes())
                    or accepted_before.get('appliedDigest')!=oci_digest):
                raise ValueError('initial establishment already accepted another digest; use the steady-state writer')
            evidence=readback(executor,profile)
            return {**plan,'outcome':'no-op','acceptedDigest':oci_digest,'objects':evidence,
                    'consumerVerified':False,'runtimeHealthVerified':False,'ownershipReturnRequired':True}
        original_path=root/'original-state.json';atomic_json(original_path,original)
        context={'GITHUB_REPOSITORY':'re8ch/service-backend','GITHUB_REF':'refs/heads/main','GITHUB_SHA':revision,'GITHUB_RUN_ID':publisher_run}
        # These fields identify the verified artifact publisher, not this native execution.
        with environment(context):
            for phase in ['preview','apply']:
                state=root/phase;hydrate(original_path,state,release)
                operation_path=root/(phase+'-operation.json')
                request(ROOT/'contracts/releases/platform-root'/(profile+'.yaml'),artifact/'bundle-metadata.json',state,
                        REGISTRY+profile,oci_digest,operation_path,action='force-reconcile',
                        force_objects=value['spec']['authorization']['forceConflictObjects'],approval_ref=approval_ref)
                operation=json.loads(operation_path.read_text())
                if phase=='apply':
                    atomic_json(root/'in-flight.json',plan)
                executor.apply_only=True
                if phase=='preview':
                    _, preview_objects, _=executor.validate(value,operation,artifact/'release.bundle',Store(state,release))
                    executor.apply(executor.with_audit(preview_objects,operation),value['spec']['authorization']['fieldManager'],
                                   dry_run=True,force_objects=set(value['spec']['authorization']['forceConflictObjects']),require_existing=False)
                    result={'outcome':'previewed','operationId':operation['operationId'],'mutation':False}
                else:
                    result=executor.reconcile(value,operation,artifact/'release.bundle',state,verify_signature=False)
                atomic_json(root/(phase+'-result.json'),result)
                if result['outcome'] not in ({'previewed'} if phase=='preview' else {'applied'}):
                    raise ValueError('initial executor did not prove '+phase+' success')
        evidence=readback(executor,profile)
        # Same bounded persistence primitive used by protected delivery workflows.
        live=json.loads(executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'-o','json']).stdout)
        atomic_json(original_path,live)
        patch=root/'state-patch.json'
        state_patch(original_path,root/'apply',release,root/'apply-result.json',patch)
        if profile in EXISTING_TARGETS:
            target,attribute=EXISTING_TARGETS[profile]
            state_patch_value=json.loads(patch.read_text())
            state_patch_value['data']['initial-existing-objects.json']=json.dumps({target:getattr(executor,attribute)},sort_keys=True)
            atomic_json(patch,state_patch_value)
        executor.command(['kubectl','patch','configmap',state_name,'-n',namespace,'--type=merge','--patch-file',str(patch)])
        confirmed=json.loads(executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'-o','json']).stdout)
        accepted=json.loads(confirmed['data']['accepted-state.json'])
        if profile in EXISTING_TARGETS and json.loads(confirmed['data'].get('initial-existing-objects.json','{}'))!={EXISTING_TARGETS[profile][0]:getattr(executor,EXISTING_TARGETS[profile][1])}:
            raise ValueError('existing object identity was not durably read back')
        if accepted['appliedDigest']!=oci_digest:
            raise ValueError('initial accepted digest was not durably read back')
        receipt={**plan,'outcome':'applied','operationId':operation['operationId'],
                 'acceptedDigest':oci_digest,'objects':evidence,'consumerVerified':False,'runtimeHealthVerified':False,'ownershipReturnRequired':True}
        atomic_json(root/'receipt.json',receipt)
        (root/'in-flight.json').unlink()
        return receipt


@contextlib.contextmanager
def environment(values):
    before={key:os.environ.get(key) for key in values}
    os.environ.update(values)
    try:yield
    finally:
        for key,value in before.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['generate','check','compile','validate','plan','apply'])
    parser.add_argument('--profile',choices=PROFILES)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--artifact',type=Path)
    parser.add_argument('--digest')
    parser.add_argument('--revision')
    parser.add_argument('--publisher-run')
    parser.add_argument('--approval-ref')
    parser.add_argument('--ownership-ref')
    parser.add_argument('--plan-hash')
    args=parser.parse_args()
    if args.command in {'generate','check'}:generate(args.command=='check')
    elif args.command=='compile':print(json.dumps(compile_profile(args.profile,args.output)))
    elif args.command=='validate':validate_bundle(args.profile,args.artifact/'release.bundle',args.artifact/'bundle-metadata.json')
    else:
        if args.command=='apply' and not args.plan_hash:parser.error('apply requires --plan-hash')
        if args.artifact:parser.error('native plan/apply accepts only a fixed digest pull, never a local artifact')
        if args.profile not in PROFILES or not re.fullmatch(r'sha256:[0-9a-f]{64}',args.digest or ''):
            parser.error('exact fixed profile and OCI digest required')
        with tempfile.TemporaryDirectory(prefix='re8ch-fixed-initial-') as temporary:
            artifact=Path(temporary)/'artifact'
            artifact.mkdir(mode=0o700)
            subprocess.run(['gitops','artifact','pull',REGISTRY+args.profile+'@'+args.digest,'--output',str(artifact)],check=True)
            print(json.dumps(execute(args.profile,args.digest,args.revision,args.publisher_run,args.approval_ref,args.ownership_ref,
                                     artifact,args.plan_hash if args.command=='apply' else None),sort_keys=True))


if __name__=='__main__':main()
