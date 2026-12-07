"""One reviewed recovery for the proven pre-write singleton-dispatch failure."""
import json
import os
from pathlib import Path
from unified_bundle import canonical,digest,object_identity,validate_schema
from ssa_executor import atomic_json,Store
import cube_network_activation_access as a

OLD_PLAN='sha256:d73561269e33ca86ab87f2bdf5c355fda3f35e10cea5faab55e7a85d598c0515'
OLD_DIGEST='sha256:55b39eb7b1a293297b89ba162a6279dacee463fa6f69181629220d95334eb616'
OLD_SOURCE='ed4e7878aa213c0a3e6d2d3a1632f3ee57580e00'
OLD_OPERATION_DIGEST='sha256:15a9979eff7b2ec3a7a778577f5b9ad1130187dc6f67dca648e26e6b10ea0088'
OLD_OPERATION_FILE_DIGEST='sha256:1e381ac85bb575c5580f6ebf8cae5ad83e79d0bb5db60bb14980046d2e71da66'
MARKER='zero-write-recovery.json'


def prove(root,plan,executor,objects):
    old=json.loads((root/'in-flight.json').read_text())
    operation_raw=(root/'apply-operation.json').read_bytes()
    if digest(operation_raw)!=OLD_OPERATION_FILE_DIGEST:raise ValueError('fixed original operation file digest differs')
    operation=json.loads(operation_raw)
    preview=json.loads((root/'preview-result.json').read_text())
    validate_schema(operation,'release-operation.schema.json')
    store=Store(root/'apply','platform-root-'+a.PROFILE)
    if store.state() is not None or store.result(operation['operationId']) is not None:
        raise ValueError('prior executor state or result exists; recovery is not zero-write')
    if (old.get('planHash')!=OLD_PLAN or old.get('artifactDigest')!=OLD_DIGEST or old.get('sourceRevision')!=OLD_SOURCE
        or old.get('profile')!=a.PROFILE or digest(operation.get('operationId','').encode())!=OLD_OPERATION_DIGEST
        or operation.get('bundle',{}).get('digest')!=OLD_DIGEST
        or operation.get('releaseId')!='platform-root-'+a.PROFILE or operation.get('sequence')!=1
        or operation.get('action')!='force-reconcile' or operation.get('target')!='re8ch/cube-trial'
        or operation.get('approvalRef')!='issue://re8ch/service-backend/4471'
        or operation.get('github',{}).get('commit')!=OLD_SOURCE
        or operation.get('github',{}).get('runId')!=old.get('publisherRun')
        or operation.get('contractDigest')!=old.get('contractDigest')
        or operation.get('inventoryDigest')!=digest(canonical(old.get('inventory')))
        or old.get('planHash')!=digest(canonical({k:v for k,v in old.items() if k!='planHash'})) or preview.get('outcome')!='previewed'
        or (root/'apply-result.json').exists() or (root/'receipt.json').exists()
        or old.get('existingActivation')!=plan.get('existingActivation')
        or a.binding(executor)!=old.get('existingActivation')):
        raise ValueError('fixed failed attempt or unchanged original dependencies are not proved')
    for desired in objects:
        if desired['kind']=='ValidatingAdmissionPolicy' and desired['metadata']['name']==a.POLICY:continue
        m=desired['metadata']
        value=executor.command(['kubectl','get',desired['kind'],m['name'],*(['-n',m['namespace']] if m.get('namespace') else []),'--ignore-not-found','-o','json']).stdout
        if value.strip():raise ValueError('zero-write recovery requires every new inventory object absent')
    files={}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():raise ValueError('recovery journal cannot contain symlinks')
        if path.is_file() and path.name!=MARKER:
            rel=str(path.relative_to(root))
            if rel.startswith(('zero-write-archive/','recovery-attempt/')):continue
            raw=path.read_bytes()
            if len(raw)>4*1024*1024:raise ValueError('recovery journal size exceeds bound')
            files[rel]=digest(raw)
    return {'profile':a.PROFILE,'oldPlanHash':OLD_PLAN,'oldOperationDigest':OLD_OPERATION_DIGEST,
            'oldArtifactDigest':OLD_DIGEST,'newPlanHash':plan['planHash'],'newSourceRevision':plan['sourceRevision'],
            'newArtifactDigest':plan['artifactDigest'],'files':files,'zeroTargetWrites':True}


def authorize(root,plan,executor,objects,expected_hash=None):
    body=prove(root,plan,executor,objects);body['recoveryPlanHash']=digest(canonical(body))
    if expected_hash is None:return body
    if expected_hash!=body['recoveryPlanHash'] or (root/MARKER).exists() or (root/'zero-write-archive').exists():
        raise ValueError('exact unused recovery plan required')
    archive=root/'zero-write-archive';archive.mkdir(mode=0o700)
    for rel,sha in body['files'].items():
        raw=(root/rel).read_bytes()
        if digest(raw)!=sha:raise ValueError('old attempt changed during archival')
        target=archive/rel;target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        with target.open('xb') as handle:
            os.chmod(target,0o600);handle.write(raw);handle.flush();os.fsync(handle.fileno())
    atomic_json(root/MARKER,{**body,'consumed':False})
    return {**body,'recoveryAuthorized':True,'clusterMutation':False}


def consume(root,plan,executor,objects):
    marker=json.loads((root/MARKER).read_text())
    if marker.get('consumed') is not False:raise ValueError('zero-write recovery was already consumed')
    fresh=prove(root,plan,executor,objects)
    if any(marker.get(k)!=v for k,v in fresh.items()):raise ValueError('zero-write recovery proof changed')
    for rel,sha in marker['files'].items():
        if digest((root/'zero-write-archive'/rel).read_bytes())!=sha:raise ValueError('original recovery archive changed')
    attempt=root/'recovery-attempt'/plan['planHash'].removeprefix('sha256:')
    if attempt.exists():raise ValueError('recovery execution directory already exists; inspect only')
    atomic_json(root/MARKER,{**marker,'consumed':True,'attempt':str(attempt.relative_to(root))})
    attempt.mkdir(parents=True,mode=0o700)
    return attempt
