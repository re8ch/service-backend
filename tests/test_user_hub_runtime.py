import base64
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import urllib.parse

import pytest
import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import materialize_user_hub as materialize
import user_hub_image as image
import verify_user_hub_public as public
from unified_bundle import compile_bundle

WORKFLOW=ROOT/'.github/workflows/auth-gateway-runtime-release.yml'


def selector(tmp_path,target='gateway',adopt='false'):
    script=yaml.safe_load(WORKFLOW.read_text())['jobs']['select']['steps'][0]['run']
    output=tmp_path/'output'
    result=subprocess.run(['bash','-c',script],env={**os.environ,'TARGET':target,
        'ADOPT_ONCE':adopt,'GITHUB_OUTPUT':str(output)},capture_output=True,text=True)
    return result,dict(line.split('=',1) for line in output.read_text().splitlines()) if output.exists() else {}


def test_default_gateway_mapping_is_unchanged_and_user_hub_is_fixed(tmp_path):
    result,selected=selector(tmp_path)
    assert result.returncode==0 and selected['contract']=='contracts/releases/auth-gateway-runtime.yaml'
    assert selected['deployment']=='re8ch-auth-gateway' and selected['container']=='gateway'
    reference=image.REPOSITORY+'@sha256:'+'a'*64
    result,selected=selector(tmp_path,'user-hub','true')
    assert result.returncode==0 and selected['contract']=='contracts/releases/user-hub-runtime.yaml'
    assert selected['reference']=='oci://ghcr.io/re8ch/service-backend-release/user-hub-runtime'
    assert selected['state']=='ssa-state-user-hub-runtime' and selected['deployment']=='re8ch-user-center'


@pytest.mark.parametrize('target,adopt',[('other','false'),('gateway','true'),('user-hub; touch injected','false')])
def test_caller_cannot_swap_contract_or_force_gateway(tmp_path,target,adopt):
    result,selected=selector(tmp_path,target,adopt)
    assert result.returncode!=0 and not selected and not (tmp_path/'injected').exists()


def test_signed_image_materialization_uses_only_git_reviewed_image_in_exact_inventory(monkeypatch):
    reference=image.REPOSITORY+'@sha256:'+'a'*64
    calls=[];monkeypatch.setattr(materialize,'verify',lambda value:calls.append(value))
    original=list(yaml.safe_load_all(materialize.SOURCE.read_text()))
    prepared=materialize.render()
    expected=copy.deepcopy(original)
    assert calls==[original[0]['spec']['template']['spec']['containers'][0]['image']] and prepared==expected
    contract=yaml.safe_load((ROOT/'contracts/releases/user-hub-runtime.yaml').read_text())
    _,metadata=compile_bundle(contract,yaml.safe_dump_all(prepared).encode())
    assert metadata['inventory']==['apps/Deployment/auth/re8ch-user-center']
    assert contract['spec']['provenance']['workflow']=='.github/workflows/auth-gateway-runtime-release.yml'
    assert contract['spec']['authorization']['requireExisting'] is True


def test_public_http_200_old_body_never_counts_as_release_success(tmp_path):
    lock=tmp_path/'lock.json';expected={'index.html':b'new index','app.js':b'new application'}
    import hashlib
    lock.write_text(json.dumps({'packaging':{'criticalFiles':{name:'sha256:'+hashlib.sha256(body).hexdigest() for name,body in expected.items()}}}))
    state={'fresh':False,'calls':[]}
    class Response(io.BytesIO):
        def __enter__(self):return self
        def __exit__(self,*args):self.close()
    def open_url(request,timeout):
        state['calls'].append(request)
        assert request.full_url.startswith('https://auth.re8ch.com/') and request.get_header('User-agent').startswith('Mozilla/')
        path=urllib.parse.urlsplit(request.full_url).path.lstrip('/') or 'index.html'
        return Response(expected[path] if state['fresh'] else b'old HTTP 200 body')
    with pytest.raises(ValueError,match='do not report'):public.verify(open_url=open_url,wait=lambda _:None,lock_path=lock,attempts=2)
    assert len(state['calls'])==6
    public.verify(open_url=open_url,wait=lambda _:state.update(fresh=True),lock_path=lock,attempts=2)


def test_registry_reuse_is_bound_to_source_and_configuration_and_fails_closed():
    lock=json.loads(image.LOCK.read_text())
    tag=image.REPOSITORY+':ui-'+lock['revision']+'-'+lock['packaging']['buildConfigDigest'][7:]
    for message in ['unauthorized','connection refused','TLS handshake timeout']:
        with pytest.raises(ValueError,match='no build attempted'):
            image.resolve(tag,run=lambda *a,**k:SimpleNamespace(returncode=1,stderr=message))
    assert image.resolve(tag,run=lambda *a,**k:SimpleNamespace(returncode=1,stderr='ERROR: manifest unknown'))==''
    with pytest.raises(ValueError):image.resolve(tag+'different',run=lambda *a,**k:pytest.fail('must reject before registry'))


def test_workflow_preserves_identity_and_credential_boundaries():
    workflow=yaml.safe_load(WORKFLOW.read_text());jobs=workflow['jobs']
    assert jobs['execute']['environment']=='release-executor-auth-gateway'
    assert 'production' in jobs['compile-sign']['environment']
    assert 'user-hub' in jobs['compile-sign']['environment']
    selection=jobs['select']['steps'][0]['run']
    assert 'contracts/releases/$release.yaml' in selection
    assert 'inputs.user_hub_image' not in WORKFLOW.read_text()
    writes=next(s['run'] for s in jobs['execute']['steps'] if s.get('name')=='Verify signed bundle, reconcile and read back rollout')
    assert '--force-object apps/Deployment/auth/re8ch-user-center --approval-ref issue://re8ch/service-backend/3797' in writes
    assert 'test "$TARGET" = user-hub' in writes
    assert 'verify_user_hub_public.py' not in writes  # Public reads never hold the cluster writer fence.
    source=(ROOT/'.github/workflows/user-hub-release.yml').read_text()
    assert "if: github.ref == 'refs/heads/main'" in source and '"${{ inputs.revision }}"' not in source
    assert 'secrets.USER_HUB_REGISTRY_USERNAME' in source and 'secrets.USER_HUB_REGISTRY_PASSWORD' in source
    assert 'secrets.HARBOR_' not in source and 'TENANT_IMAGE_' not in source
    assert "if: steps.existing.outputs.digest == ''" in source
    assert source.index('Verify every published container')<source.index('Sign and verify immutable')


def test_valid_source_configuration_tag_reuses_verified_digest_without_build_or_sign():
    lock=json.loads(image.LOCK.read_text())
    tag=image.REPOSITORY+':ui-'+lock['revision']+'-'+lock['packaging']['buildConfigDigest'][7:]
    expected=image.predicate();calls=[]
    statement={'_type':'https://in-toto.io/Statement/v0.1','predicateType':image.TYPE,
               'subject':[{'name':image.REPOSITORY,'digest':{'sha256':'a'*64}}],'predicate':expected}
    def run(argv,**kwargs):
        calls.append(argv)
        if argv[:3]==['docker','buildx','imagetools']:
            return SimpleNamespace(returncode=0,stdout=json.dumps({'digest':'sha256:'+'a'*64}),stderr='')
        return SimpleNamespace(stdout=json.dumps({'payload':base64.b64encode(json.dumps(statement).encode()).decode()}))
    assert image.resolve(tag,run=run)=='sha256:'+'a'*64
    assert [command[:2] for command in calls]==[['docker','buildx'],['cosign','verify'],['cosign','verify-attestation']]


def test_legacy_git_image_cannot_be_rendered_when_new_payload_attestation_is_absent(monkeypatch):
    def rejected(_):raise ValueError('legacy image has no reviewed 47c payload/config attestation')
    monkeypatch.setattr(materialize,'verify',rejected)
    with pytest.raises(ValueError,match='legacy image'):materialize.render()


@pytest.mark.parametrize('updated,total,available,observed,expected', [
    (0,2,2,7,False), (2,3,2,7,False), (2,2,1,7,False),
    (2,2,2,6,False), (2,2,2,7,True),
])
def test_checkpoint_health_requires_complete_new_rollout(updated,total,available,observed,expected):
    from ssa_executor import Executor
    contract=yaml.safe_load((ROOT/'contracts/releases/user-hub-runtime.yaml').read_text())
    deployment=yaml.safe_load(materialize.SOURCE.read_text())
    assert deployment['spec']['replicas']==2
    live=copy.deepcopy(deployment)
    live['metadata']['generation']=7
    live['status']={'updatedReplicas':updated,'replicas':total,
                    'availableReplicas':available,'observedGeneration':observed}
    executor=Executor()
    executor.command=lambda _:SimpleNamespace(stdout=json.dumps(live))
    assert executor.healthy(deployment,contract['spec']['lifecycle']['healthChecks'])[0] is expected
