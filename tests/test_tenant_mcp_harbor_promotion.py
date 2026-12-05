from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_tenant_mcp_promotion_reuses_one_verified_artifact():
    workflow = (ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text()

    assert "operations/releases/tenant-mcp-image.yaml" in workflow
    assert 'test "$SOURCE_DIGEST" = "$desired"' in workflow
    assert "docker buildx imagetools create" not in workflow
    assert 'verify_tenant_mcp_promotion.py verify-source' in workflow
    assert 'docker pull --platform linux/amd64 "$source_content"' in workflow
    assert 'docker tag "$source_content" "$staging"' in workflow
    assert 'docker push --platform linux/amd64 "$staging"' in workflow
    assert 'timeout --signal=TERM --kill-after=30s 15m docker push --platform linux/amd64 "$staging"' in workflow
    assert 'registry_run docker push' not in workflow
    assert 'verify_tenant_mcp_promotion.py receipt' in workflow
    assert '--evidence source-evidence.json' in workflow
    assert '--source-revision "$GITHUB_SHA"' not in workflow
    assert '--promotion-revision "$GITHUB_SHA"' in workflow
    assert 'actions: read' in workflow
    assert "docker build " not in workflow
    assert "docker buildx build" not in workflow
    assert "environment: production" in workflow
    assert "NODE_USE_ENV_PROXY: '1'" in workflow
    assert "if: github.ref == 'refs/heads/main'" in workflow
    assert "TENANT_MCP_REGISTRY_USERNAME" in workflow
    assert "TENANT_MCP_REGISTRY_PASSWORD" in workflow
    assert "docker buildx inspect r640-mihomos" not in workflow
    assert "timeout --signal=TERM --kill-after=30s 8m" in workflow
    assert "for attempt in 1 2 3" in workflow
    assert "registry_capture source-manifest.json" in workflow
    assert "rm -f \"$temporary\"" in workflow
    assert "GITOPS_ENTERPRISE_MAINTENANCE_APP_ID" not in workflow
    assert "prepare_tenant_mcp_authority.py" not in workflow
    assert "gh pr merge" not in workflow
    assert "gh workflow run static-release.yml" not in workflow
    assert "kubectl apply" not in workflow


def test_copy_only_validation_fails_before_environment_and_cannot_reach_retired_writer(tmp_path):
    import os
    import subprocess
    import yaml
    workflow = yaml.safe_load((ROOT / '.github/workflows/tenant-mcp-harbor-promote.yml').read_text())
    inputs = workflow.get('on', workflow.get(True))['workflow_dispatch']['inputs']
    assert inputs['copy_only']['default'] is True
    assert inputs['publisher']['default'] == 'cloud'
    validate = workflow['jobs']['validate']
    assert 'environment' not in validate and validate['permissions'] == {'contents':'read'}
    job = workflow['jobs']['promote']
    assert job['needs'] == 'validate' and job['environment'] == 'production'
    script = validate['steps'][0]['run']
    for value in ('false', '', 'TRUE', 'true'):
        result = subprocess.run(['bash','-euo','pipefail','-c',script],env={**os.environ,'COPY_ONLY':value},capture_output=True,text=True)
        assert (result.returncode == 0) == (value == 'true')
        if value != 'true':
            assert '8iops/agent-gitops' in result.stdout
    text = str(workflow)
    for retired in ('siren-observer', 'observability-authority', 'create-pull-request', 'create-github-app-token', 'static-release.yml'):
        assert retired not in text
    assert not (ROOT/'operations/releases/prepare_tenant_mcp_authority.py').exists()


def test_cloud_copy_runner_exception_is_production_and_read_scoped():
    import copy
    import yaml

    path = ROOT / 'tests/check_no_github_hosted_runners.py'
    spec = importlib.util.spec_from_file_location('runner_policy', path)
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    workflow_path = Path('.github/workflows/tenant-mcp-harbor-promote.yml')
    job = yaml.safe_load((ROOT / workflow_path).read_text())['jobs']['promote']
    assert policy.reviewed_cloud_job(workflow_path, 'promote', job)
    for field, value in [('environment', 'unreviewed'), ('if', 'true'), ('runs-on', 'ubuntu-latest'), ('permissions', {'packages':'write'})]:
        changed = copy.deepcopy(job)
        changed[field] = value
        assert not policy.reviewed_cloud_job(workflow_path, 'promote', changed)
    assert not policy.reviewed_cloud_job(workflow_path, 'unreviewed-job', job)
