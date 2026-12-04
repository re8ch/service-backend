from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load_preparer():
    path = ROOT / "operations/releases/prepare_tenant_mcp_authority.py"
    spec = importlib.util.spec_from_file_location("tenant_mcp_authority", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tenant_mcp_promotion_reuses_one_verified_artifact():
    workflow = (ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text()

    assert "operations/releases/tenant-mcp-image.yaml" in workflow
    assert 'test "$SOURCE_DIGEST" = "$desired"' in workflow
    assert "docker buildx imagetools create" not in workflow
    assert 'verify_tenant_mcp_promotion.py verify-source' in workflow
    assert 'docker pull --platform linux/amd64 "$source_content"' in workflow
    assert 'docker tag "$source_content" "$staging"' in workflow
    assert 'docker push --platform linux/amd64 "$staging"' in workflow
    assert 'verify_tenant_mcp_promotion.py receipt' in workflow
    assert '--source-revision "${{ steps.source.outputs.source-revision }}"' in workflow
    assert '--release-run "${{ steps.source.outputs.build-run }}"' in workflow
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
    assert "GITOPS_ENTERPRISE_MAINTENANCE_APP_ID" in workflow
    assert "prepare_tenant_mcp_authority.py" in workflow
    assert "authority_pr_gate.py" in workflow
    assert "gh pr merge \"$PR\" --repo siren-observer/observability-gitops --squash" in workflow
    assert "gh pr merge \"$PR\" --repo siren-observer/observability-gitops --auto" not in workflow
    assert "permission-actions: write" in workflow
    assert "gh workflow run static-release.yml" in workflow
    assert "kubectl apply" not in workflow


def test_authority_preparer_requires_one_reviewed_evidence_assignment():
    preparer = load_preparer()
    source = "tenant_mcp_image='old'\ntenant_mcp_release_run='run'\n"
    assert "tenant_mcp_image='new'" in preparer.replace_assignment(
        source, "tenant_mcp_image", "new"
    )
    with pytest.raises(RuntimeError, match="exactly one"):
        preparer.replace_assignment("tenant_mcp_image='a'\ntenant_mcp_image='b'\n", "tenant_mcp_image", "new")


def test_authority_preparer_requests_only_the_bounded_tenant_mcp_release():
    source = (ROOT / "operations/releases/prepare_tenant_mcp_authority.py").read_text()

    assert 'TENANT_MCP_RELEASE = "observability-chart-birfucate-metering-tenant-infrastructure"' in source
    assert '["python", str(generator), "--release", TENANT_MCP_RELEASE]' in source


def test_copy_only_mode_never_invokes_legacy_delivery_authority():
    import yaml

    workflow = yaml.safe_load((ROOT / '.github/workflows/tenant-mcp-harbor-promote.yml').read_text())
    job = workflow['jobs']['promote']
    assert "ubuntu-24.04" in job['runs-on']
    steps = job['steps']
    guarded = []
    for step in steps:
        if ('observability' in step.get('name', '').lower()
                or 'delivery authority' in step.get('name', '').lower()
                or 'Cloud SSA' in step.get('name', '')):
            assert '!inputs.copy_only' in step['if']
            guarded.append(step['name'])
    assert len(guarded) == 5
    copy = next(s for s in steps if s.get('name') == 'Copy the existing manifest without rebuilding')
    assert copy['if'] == 'inputs.execute'
    evidence = next(s for s in steps if s.get('uses', '').startswith('actions/upload-artifact@'))
    assert evidence['if'] == 'inputs.execute'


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
