from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_unified_release_publishes_and_verifies_exact_oci_digest():
    workflow = (ROOT / ".github/workflows/unified-release.yml").read_text()
    assert "workflow_dispatch:" in workflow
    assert "gitops artifact push" in workflow
    assert "flux push artifact" not in workflow
    assert 'oci_digest="$(jq -r .digest' in workflow
    assert "cosign sign --yes \"$immutable\"" in workflow
    assert "unified-release.yml@refs/heads/main" in workflow
    assert "payloadDigest" in workflow
    assert "ghcr.io/re8ch/service-backend-release" in workflow
    assert "EXECUTOR_AUDIENCE" in workflow
    assert "operation_materialize.py hydrate" in workflow
    assert "ssa_executor.py" in workflow
    assert "get secrets -n api-conformance-runners" in workflow
    assert "rollback_drill" in workflow
    assert "rollback-drill-invalid" in workflow


def test_explicit_rollback_consumes_only_cloud_signed_accepted_history():
    workflow = (ROOT / ".github/workflows/unified-release.yml").read_text()
    assert "rollback_authorization" in workflow
    assert "GITOPS_ROLLBACK_AUTHORIZATION_KEY" in workflow
    assert "rollback_authorization.py" in workflow
    assert "operation_args=(--action rollback --approval-ref" in workflow
    assert 'executor_args=(--current-bundle "$RUNNER_TEMP/current/release.bundle" --rollback-stage runtime)' in workflow
    assert 'gitops artifact pull "${reference}@${oci_digest}"' in workflow


def test_canary_contract_is_exactly_namespaced_and_non_pruning():
    contract = yaml.safe_load((ROOT / "contracts/releases/api-conformance-runner-projection.yaml").read_text())
    assert contract["spec"]["target"]["namespace"] == "api-conformance-runners"
    assert contract["spec"]["authorization"]["resources"] == ["core/ConfigMap"]
    assert contract["spec"]["authorization"]["objectNames"] == ["api-conformance-runner-projection-contract"]
    assert contract["spec"]["lifecycle"]["prune"] is False
    assert contract["spec"]["lifecycle"]["healthChecks"][0]["jsonPointer"] == "/data/authority"


def test_sandbox_transactions_reuse_original_protected_signer_without_rebuild():
    jobs=yaml.safe_load((ROOT/'.github/workflows/unified-release.yml').read_text())['jobs']
    reuse=jobs['verify-reuse']
    assert 'environment' not in reuse and reuse['permissions']=={'contents':'read','packages':'read'}
    verify=next(step for step in reuse['steps'] if step.get('id')=='verify')
    assert verify['env']['SIGNER']=='https://github.com/re8ch/service-backend/.github/workflows/unified-release.yml@refs/heads/main'
    assert '--certificate-github-workflow-sha' in verify['run'] and 'cosign sign' not in verify['run']
    assert jobs['execute']['environment']=='release-api-conformance'
    assert 'verify-reuse' in jobs['execute']['needs']
    execute='\n'.join(s.get('run','') for s in jobs['execute']['steps'])
    assert 'transaction_workflow.py execute-start' in execute and 'transaction_workflow.py result' in execute
    assert "inputs.reuse_digest == ''" in jobs['compile-sign']['if']


def test_sandbox_state_patch_uses_original_name_and_resource_version(tmp_path):
    import json
    import sys
    import uuid
    sys.path.insert(0,str(ROOT/'operations/releases'))
    from operation_materialize import state_configmap_name,state_patch
    release='api-conformance-runner-projection'
    original={'metadata':{'name':'re8ch-release-state-'+release,'namespace':'api-conformance-runners','resourceVersion':'42'},'data':{}}
    cm=tmp_path/'original.json';cm.write_text(json.dumps(original))
    result={'apiVersion':'delivery.re8ch.com/release-result/v1alpha1','operationId':str(uuid.uuid4()),'releaseId':release,
            'requestDigest':'sha256:'+'a'*64,'approvedDigest':'sha256:'+'b'*64,'observedDigest':None,'inventoryDigest':'sha256:'+'c'*64,
            'startedAt':'2026-01-01T00:00:00Z','finishedAt':'2026-01-01T00:00:01Z','outcome':'failed','health':{'status':'unknown'},
            'application':{'status':'partial-or-unknown','attemptedInventory':[],'appliedInventory':[]}}
    rp=tmp_path/'result.json';rp.write_text(json.dumps(result));out=tmp_path/'patch.json'
    state_patch(cm,tmp_path/'state',release,rp,out)
    patch=json.loads(out.read_text())
    assert state_configmap_name(release)==original['metadata']['name']
    assert patch['metadata']=={'resourceVersion':'42','labels':{'delivery.re8ch.com/accepted-state':'true'}}
    assert 'rook-ceph' not in out.read_text() and 'name' not in patch['metadata'] and 'namespace' not in patch['metadata']
    workflow=(ROOT/'.github/workflows/unified-release.yml').read_text()
    assert 'operation_materialize.py state-patch --configmap' in workflow
    assert 'operation_materialize.py persist' not in workflow
