#!/usr/bin/env python3
"""Permit reviewed cloud delivery jobs and Linux build workers."""

from pathlib import Path
import re

import yaml


ROOTS = (
    Path(".github/workflows"),
    Path("operations/ci/workflows"),
    Path("operations/migrations/github-first-control-plane/landing-zone/workflows"),
)

CLOUD_JOBS = {
    ".github/workflows/mirror-public-edge.yml": {"mirror"},
    ".github/workflows/workload-executor-release.yml": {"publish"},
    ".github/workflows/reusable-public-site-browser-gate.yml": {"browser-gate"},
    ".github/workflows/publication-audit.yml": {"audit"},
    ".github/workflows/public-site-runtime-verify.yml": {"plan", "edge", "coverage"},
    ".github/workflows/github-enterprise-governance-auth.yml": {"verify"},
    ".github/workflows/github-enterprise-app-rollout.yml": {"rollout"},
    ".github/workflows/github-bot-merge.yml": {"merge"},
    ".github/workflows/full-regression.yml": {"regression"},
    ".github/workflows/conformance-runner-inspect.yml": {"inspect"},
    ".github/workflows/compocv-mail-feedback.yml": {"intake"},
    ".github/workflows/agent-git-identity-evidence.yml": {"publish"},
    ".github/workflows/agent-gateway.yml": {"act"},
    ".github/workflows/adapter-release.yml": {"release"},
    ".github/workflows/arc-agent-runtime-contract.yml": {"contract"},
    ".github/workflows/conformance-result-proxy.yml": {"boundary"},
    ".github/workflows/public-site-browser-gate-contract.yml": {"contract"},
    ".github/workflows/session-custody.yml": {"verify", "publish"},
    ".github/workflows/retired-interfaces.yml": {"check"},
    ".github/workflows/agent-merge-broker.yml": {"merge"},
    ".github/workflows/owner-dispatch.yml": {"coordinator", "test", "publish", "reconcile", "verified_receipt"},
    ".github/workflows/cloud-release-pages.yml": {"validate", "deploy"},
    ".github/workflows/gitops-cli-cache.yml": {"warm"},
    ".github/workflows/secretary-read-tools.yml": {"api"},
    ".github/workflows/secretary-watcher-release.yml": {"publish"},
    ".github/workflows/crd-handoff-api.yml": {"api-semantics"},
    ".github/workflows/platform-root-publisher-receipt.yml": {"attest"},
    ".github/workflows/platform-root-bootstrap.yml": {"artifact", "bootstrap"},
    ".github/workflows/headlamp-public-edge-check.yml": {"model-and-build"},
    ".github/workflows/main-unit-baseline.yml": {"unit"},
    ".github/workflows/gitops-maintenance-summary.yml": {"summarize"},
    ".github/workflows/gitops-observation.yml": {"record", "summarize"},
    ".github/workflows/biziops-observe.yml": {"observe"},
    ".github/workflows/gitops-event-preflight.yml": {"inspect"},
    ".github/workflows/gitops-receipt-observation.yml": {"receipts", "observe"},
    ".github/workflows/gitops-maintenance-callback.yml": {"configure"},
    ".github/workflows/k6-contracts.yml": {"contracts"},
    ".github/workflows/node-contract-observer.yml": {"recover", "config", "topology", "observe", "governance", "runtime", "diagnostics-e2e", "diagnostics", "diagnostics-retention"},
    ".github/workflows/github-diagnostics.yml": {"query"},
    ".github/workflows/github-presence.yml": {"presence"},
    ".github/workflows/environment-gates.yml": {"gates"},
    ".github/workflows/github-policy-reviewer.yml": {"review"},
    ".github/workflows/portfolio-registry-sync.yml": {"sync"},
    ".github/workflows/product-version-pr.yml": {"open"},
    ".github/workflows/ci.yml": {
        "impact", "contract", "k6-contracts", "schema", "unit", "render",
        "secret-scan", "dependency-review", "supply-chain", "policy",
        "tenant-select", "tenant-contract", "control-plane-validate",
    },
    ".github/workflows/github-security-checks.yml": {"dependency-review"},
    ".github/workflows/transaction-context.yml": {"validate"},
    ".github/workflows/transaction-context-intake.yml": {"reconcile"},
    ".github/workflows/gitops-transaction-context-intake.yml": {"reconcile", "product-navigation", "siren-product-navigation"},
    ".github/workflows/cross-org-transaction-context.yml": {"publish"},
    ".github/workflows/catalog-runtime-release.yml": {"publish"},
    ".github/workflows/tenant-go-release.yml": {"tenant-go-validate"},
    ".github/workflows/postgresql-provider-release.yml": {"validate", "release"},
    ".github/workflows/public-exposure-release.yml": {"validate", "release"},
    ".github/workflows/main-domain-release.yml": {"validate", "verify-reuse", "compile-sign", "execute"},
    ".github/workflows/unified-release.yml": {"compile-sign", "execute", "validate", "verify-reuse"},
    ".github/workflows/main-domain-reconcile.yml": {"select", "reconcile"},
    ".github/workflows/main-domain-auto-release.yml": {"dispatch"},
    ".github/workflows/atlantic-reconcile.yml": {"render", "reconcile"},
    ".github/workflows/commerce-go-release.yml": {"release"},
    ".github/workflows/auth-gateway-image-release.yml": {"release"},
    ".github/workflows/auth-gateway-release.yml": {"release"},
    ".github/workflows/auth-gateway-runtime-release.yml": {"select", "compile-sign", "execute"},
    ".github/workflows/conformance-result-release.yml": {"release"},
    ".github/workflows/conformance-runner-release.yml": {"release"},
    ".github/workflows/mirror-supabase-auth.yml": {"mirror"},
    ".github/workflows/stagehand-service-release.yml": {"validate", "release"},
    ".github/workflows/toolhive-cloud-ui-release.yml": {"validate", "release"},
    ".github/workflows/user-hub-release.yml": {"publish"},
    ".github/workflows/headlamp-runtime-release.yml": {"mirror"},
    ".github/workflows/tenant-provider-contracts.yml": {"tenant-ci"},
    ".github/workflows/public-edge-authority.yml": {"external-dns-overseas"},
    ".github/workflows/tenant-platform-bootstrap.yml": {"bootstrap"},
    ".github/workflows/cloud-platform-release.yml": {"validate", "release", "finalize"},
    ".github/workflows/tenant-release.yml": {"release", "finalize", "canary"},
    ".github/workflows/payment-registry-release.yml": {"finalize"},
    ".github/workflows/studio-toolkit-release.yml": {"verify-release", "build-hosted", "publish"},
    ".github/workflows/workspace-memory-audit.yml": {"audit"},
    ".github/workflows/project-navigation.yml": {"navigation"},
    ".github/workflows/architecture-ledger-publish.yml": {"publish"},
    ".github/workflows/agent-town.yml": {"route", "effect"},
    ".github/workflows/reusable-static-site-build.yml": {"build"},
    ".github/workflows/reusable-static-site-select.yml": {"select"},
}


def reviewed_cloud_job(path: Path, job_name: str, job: dict) -> bool:
    if path == Path(".github/workflows/alignment-probe.yml") and job_name == "probe":
        # Never load workspace credentials on shared untrusted build runners.
        doc = yaml.safe_load(path.read_text())
        steps = job.get("steps", [])
        return (
            job.get("runs-on") == "ubuntu-24.04"
            and doc.get("on", doc.get(True)) == "workflow_dispatch"
            and doc.get("permissions") == {} and job.get("permissions", {}) == {}
            and job.get("if") == "github.ref == 'refs/heads/main' && github.run_attempt == '1'"
            and len(steps) == 1 and steps[0].get("shell") == "python"
            and "uses" not in steps[0] and job.get("timeout-minutes") == 7
        )
    if path == Path('.github/workflows/secretary-read-tools.yml') and job_name == 'native':
        return (job.get('runs-on') == '${{ matrix.runner }}'
                and job.get('strategy', {}).get('matrix') == {'include': [
                    {'runner': 'ubuntu-24.04', 'platform': 'linux-amd64'},
                    {'runner': 'ubuntu-24.04-arm', 'platform': 'linux-arm64'},
                ]}
                and job.get('permissions') == {'contents': 'read', 'id-token': 'write', 'attestations': 'write'}
                and 'environment' not in job)
    if path == Path('.github/workflows/auth-gateway-runtime-release.yml') and job_name == 'verify-accepted':
        return (job.get('runs-on') == 'ubuntu-24.04' and job.get('environment') == 'release-executor-auth-gateway'
                and job.get('permissions') == {'contents':'read','id-token':'write','packages':'read'}
                and job.get('needs') == 'select' and job.get('timeout-minutes') == 10
                and job.get('if') == "inputs.verify_accepted && github.ref == 'refs/heads/main'")
    if path == Path(".github/workflows/product-alignment.yml") and job_name == "project-thread":
        # Keep workspace and signing credentials off shared untrusted build runners.
        doc = yaml.safe_load(path.read_text())
        steps = job.get("steps", [])
        mint = "actions/create-github-app-token@bcd2ba49218906704ab6c1aa796996da409d3eb1"
        return (
            list(doc.get("on", doc.get(True))) == ["workflow_dispatch"]
            and doc.get("permissions") == {} and job.get("permissions") == {"contents": "read"}
            and job.get("needs") == "route" and job.get("runs-on") == "ubuntu-24.04"
            and job.get("timeout-minutes") == 35 and "environment" not in job
            and len(steps) == 4 and steps[2].get("if") == (
                "needs.route.outputs.build == 'true' || contains(format(',{0},', vars.AGY_PRIVATE_PRODUCTS), format(',{0},', inputs.product))")
            and job.get("if") == ("(needs.route.outputs.build == 'true' || needs.route.outputs.consult == 'true') && github.ref == 'refs/heads/main' "
                                  "&& github.actor == 're8ch-enterprise-delivery[bot]'")
            and [step.get("uses") for step in steps] == [
                "actions/checkout@11d5960a326750d5838078e36cf38b85af677262", mint, mint, None]
            and steps[0].get("with") == {"persist-credentials": False, "sparse-checkout": "operations/project-thread"}
            and all(step["with"]["owner"] == "${{ inputs.product }}" for step in steps[1:3])
            and steps[1]["with"]["repositories"] == "product-prd"
            and steps[2]["with"]["repositories"] == (
                "${{ inputs.product == 'pillars-infra' && 'hotchecks' || 'storage-gitops-hotcheck' }}")
            and [{k: v for k, v in step["with"].items() if k.startswith("permission-")}
                 for step in steps[1:3]] == [{"permission-issues": "write"},
                                            {"permission-contents": "${{ needs.route.outputs.build == 'true' && 'write' || 'read' }}",
                                             "permission-pull-requests": "${{ needs.route.outputs.build == 'true' && 'write' || '' }}"}]
            and steps[3].get("run") == "python3 operations/project-thread/run.py"
        )
    if path == Path(".github/workflows/product-alignment.yml") and job_name == "coordinate":
        steps = job.get("steps", [])
        return (
            job.get("needs") == "route" and job.get("runs-on") == "ubuntu-24.04"
            and job.get("permissions") == {"contents": "read"} and len(steps) == 3
            and job.get("if", "").startswith(
                "github.ref == 'refs/heads/main' && github.actor == 're8ch-enterprise-delivery[bot]' && "
                "!cancelled() && (needs.route.result == 'success' || "
                "(needs.route.result == 'failure' && needs.route.outputs.credits_blocked == 'true')) && ")
            and steps[2].get("env", {}).get("BOARD_ONLY") == "${{ needs.route.result != 'success' }}"
            and steps[0]["uses"] == "actions/checkout@11d5960a326750d5838078e36cf38b85af677262"
            and steps[0]["with"] == {"persist-credentials": False, "sparse-checkout": "operations/portfolio"}
            and steps[1]["uses"] == "actions/create-github-app-token@bcd2ba49218906704ab6c1aa796996da409d3eb1"
            and steps[1]["with"] == {
                "app-id": "${{ vars.RE8CH_ENTERPRISE_COLLABORATION_APP_ID }}",
                "private-key": "${{ secrets.RE8CH_ENTERPRISE_COLLABORATION_APP_PRIVATE_KEY }}",
                "owner": "${{ inputs.product }}", "repositories": "product-prd",
                "permission-issues": "${{ needs.route.result == 'success' && 'write' || 'read' }}",
                "permission-discussions": "${{ needs.route.result == 'success' && 'write' || 'read' }}",
                "permission-organization-projects": "write", "permission-pull-requests": "read"}
            and steps[2]["run"] == "python3 operations/portfolio/coordinate.py"
        )
    if path == Path(".github/workflows/product-alignment.yml") and job_name == "route":
        doc = yaml.safe_load(path.read_text())
        steps = job.get("steps", [])
        return (
            job.get("runs-on") == "ubuntu-24.04"
            and list(doc.get("on", doc.get(True))) == ["workflow_dispatch"]
            and doc.get("permissions") == {} and job.get("permissions") == {}
            and job.get("if") == "github.ref == 'refs/heads/main' && github.actor == 're8ch-enterprise-delivery[bot]'"
            and len(steps) == 1 and steps[0].get("shell") == "python"
            and "uses" not in steps[0] and job.get("timeout-minutes") == 7
        )
    if path == Path('.github/workflows/tenant-image-source-inspect.yml'):
        read_only = job.get('permissions') == {'contents': 'read'}
        hosted = job.get('runs-on') == 'ubuntu-24.04'
        if job_name == 'validate':
            return hosted and read_only and 'environment' not in job
        if job_name == 'inspect':
            return (hosted and read_only and job.get('environment') == 'production'
                    and job.get('needs') == 'validate'
                    and job.get('if') == "github.event_name == 'workflow_dispatch' && github.repository == 're8ch/service-backend' && github.ref == 'refs/heads/main'")
        return False
    if path == Path(".github/workflows/platform-db.yml") and job_name == "database":
        # Run untrusted migration SQL only on disposable hosted workers.
        return (job.get("runs-on") == "ubuntu-24.04"
                and job.get("permissions") == {"contents": "read"}
                and "environment" not in job
                and "secrets." not in str(job).lower())
    return (job_name in CLOUD_JOBS.get(path.as_posix(), set())
            and job.get("runs-on") == "ubuntu-24.04")


def labels(value: object) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return set(value)
    if (isinstance(value, dict) and isinstance(value.get('group'), str)
            and isinstance(value.get('labels'), str)):
        return {value['labels']}
    raise AssertionError(f"unsupported runs-on declaration: {value!r}")


def isolated_worker_copy(path: Path, job_name: str, document: dict, job: dict) -> bool:
    triggers = document.get('on', document.get(True))
    if not isinstance(triggers, dict) or set(triggers) != {'workflow_dispatch'}:
        return False
    dispatch = triggers['workflow_dispatch']
    inputs = dispatch.get('inputs', {}) if isinstance(dispatch, dict) else {}
    if path == Path('.github/workflows/compocv-processor-promotion.yml'):
        return (
            job_name == 'mirror' and job.get('runs-on') == 'ubuntu-24.04'
            and document.get('permissions') == {}
            and job.get('permissions') == {'contents': 'read', 'id-token': 'write'}
            and job.get('environment') == 'production'
            and job.get('if') == ("github.repository == 're8ch/service-backend' && "
                                  "github.ref == 'refs/heads/main' && github.ref_protected")
            and set(inputs) == {'run_id', 'digest', 'publish'}
            and inputs['publish'].get('type') == 'boolean'
            and inputs['publish'].get('default') is False
            and job.get('env', {}).get('DEST') == 'registry.re8ch.com/compocv/processor-compocv-api'
            and job.get('env', {}).get('SOURCE') == 're8ch/cloud-functions'
            and job['steps'][-1].get('if') == 'inputs.publish'
        )
    return (
        path == Path('.github/workflows/harbor-supply-chain-promote.yml')
        and job_name == 'promote'
        and job.get('runs-on') == 'ubuntu-24.04'
        and document.get('permissions') == {'contents': 'read'}
        and job.get('permissions') == {'contents': 'read', 'id-token': 'write', 'packages': 'read'}
        and job.get('environment') == 'production'
        and job.get('if') == "github.ref == 'refs/heads/main'"
        and set(inputs) == {'execute', 'component'}
        and isinstance(inputs['execute'], dict)
        and inputs['execute'].get('type') == 'boolean'
        and inputs['execute'].get('required') is True
        and inputs['execute'].get('default') is False
        and inputs['component'] == {'description': 'Exact separately reviewed platform component',
                                    'required': True, 'default': 'worker', 'type': 'choice',
                                    'options': ['worker', 'source-broker']}
    )


def isolated_private_docs(path: Path, job_name: str, document: dict, job: dict) -> bool:
    # Private Project bodies and the App key must not share the PR build pool.
    # Keep this exception restricted to the reviewed manual, protected-main job.
    triggers = document.get('on', document.get(True))
    return (
        path == Path('.github/workflows/private-operations-docs.yml')
        and job_name == 'verify'
        and job.get('runs-on') == 'ubuntu-latest'
        and isinstance(triggers, dict) and set(triggers) == {'workflow_dispatch'}
        and document.get('permissions') == {'contents': 'read'}
        and job.get('permissions', {'contents': 'read'}) == {'contents': 'read'}
        and job.get('if') == "github.ref == 'refs/heads/main'"
        and job.get('environment') == 'gitops-merge'
    )


def isolated_operation_journal(path: Path, job_name: str, document: dict, job: dict) -> bool:
    """One read-only CI job against a disposable, locally published database."""
    triggers = document.get('on', document.get(True))
    services = job.get('services') or {}
    postgres = services.get('postgres') or {}
    steps = job.get('steps') or []
    dsn = 'postgres://postgres@127.0.0.1:${{ job.services.postgres.ports[5432] }}/journal_test?sslmode=disable'
    return (
        path == Path('.github/workflows/tenant-operation-journal.yml')
        and job_name == 'postgres-journal'
        and isinstance(triggers, dict) and set(triggers) == {'pull_request', 'push'}
        and triggers.get('push', {}).get('branches') == ['main']
        and document.get('permissions') == {'contents': 'read'}
        and job.get('permissions') == {'contents': 'read'}
        and job.get('runs-on') == 'ubuntu-24.04'
        and job.get('timeout-minutes') == 10
        and 'environment' not in document and 'environment' not in job
        and 'env' not in document and 'env' not in job
        and 'if' not in job
        and set(services) == {'postgres'}
        and set(postgres) <= {'image', 'env', 'ports', 'options'}
        and postgres.get('image') == 'docker.io/library/postgres:17-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73'
        and postgres.get('env') == {'POSTGRES_DB': 'journal_test', 'POSTGRES_HOST_AUTH_METHOD': 'trust'}
        and postgres.get('ports') == ['5432/tcp']
        and len(steps) == 3
        and steps[-1].get('env') == {'OPERATION_JOURNAL_TEST_DSN': dsn}
        and re.search(r'\bsecrets\s*(?:\.|\[)', yaml.safe_dump(document), re.IGNORECASE) is None
    )


def tenant_cutover_gate(path: Path, job_name: str, document: dict, job: dict) -> bool:
    """Keep short-lived cutover tokens off persistent untrusted runners."""
    triggers = document.get('on', document.get(True))
    dispatch = triggers.get('workflow_dispatch') if isinstance(triggers, dict) else None
    mode = ((dispatch or {}).get('inputs') or {}).get('mode') if isinstance(dispatch, dict) else None
    expected_condition = {
        'catalog-probe': (
            "github.ref == 'refs/heads/main' && github.event_name == 'workflow_dispatch' "
            "&& inputs.mode == 'catalog-probe'"
        ),
        'cutover': (
            "github.ref == 'refs/heads/main' && github.event_name == 'workflow_dispatch' "
            "&& inputs.mode == 'cutover'"
        ),
        'repair-platform-oauth': (
            "github.ref == 'refs/heads/main' && github.event_name == 'workflow_dispatch' "
            "&& inputs.mode == 'repair-platform-oauth'"
        ),
    }
    return (
        path == Path('.github/workflows/tenant-provider-contracts.yml')
        and job_name in expected_condition
        and isinstance(triggers, dict) and set(triggers) == {'schedule', 'workflow_dispatch'}
        and isinstance(mode, dict) and job_name in (mode.get('options') or [])
        and document.get('permissions') == {'contents': 'read'}
        and job.get('permissions', {'contents': 'read'}) == {'contents': 'read'}
        and job.get('if') == expected_condition[job_name]
        and job.get('environment') == 'production'
        and job.get('runs-on') == 'ubuntu-24.04'
    )


def arc_scale_set_smoke(path: Path, job_name: str, document: dict, job: dict) -> bool:
    triggers = document.get('on', document.get(True))
    if path == Path('.github/workflows/s3-consumer.yml'):
        return (
            job_name == 'read'
            and triggers == {'workflow_dispatch': {}}
            and job.get('if') == "github.ref == 'refs/heads/main'"
            and job.get('runs-on') == {'group': 'RE8CH Self-Hosted',
                                       'labels': 're8ch-self-hosted-ephemeral'}
            and document.get('permissions') == {'contents': 'read', 'id-token': 'write'}
            and 'permissions' not in job
            and job.get('timeout-minutes') == 10
            and job.get('container', {}).get('image') ==
            'python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f'
        )
    app_issue_materialize = (
        path == Path('.github/workflows/agent-town-issue-materialize.yml')
        and job_name == 'materialize'
        and isinstance(triggers, dict) and set(triggers) == {'workflow_dispatch'}
        and document.get('permissions') == {}
    )
    byok_smoke = (
        path == Path('.github/workflows/copilot-byok-arc-smoke.yml')
        and job_name == 'byok-model'
        and isinstance(triggers, dict)
        and set(triggers) == {'push', 'workflow_dispatch'}
        and triggers.get('push') == {
            'branches': ['main'],
            'paths': [
                '.github/workflows/copilot-byok-arc-smoke.yml',
                'clusters/re8ch/components/llm-gateway/litellm.yaml',
                'clusters/re8ch/components/arc-agent-runtime/**',
                'operations/agent-runtime/**',
            ],
        }
        and job.get('environment') == 'copilot-byok'
    )
    # Agent town model jobs: BYOK key only, no GitHub token (effects run in `effect`).
    town_agent = (
        path == Path('.github/workflows/agent-town.yml')
        and job_name == 'agent'
        and job.get('environment') == 'copilot-byok'
        and job.get('permissions') == {}
    )
    if town_agent:
        return (job.get('runs-on') == {'group': 'RE8CH Self-Hosted',
                                       'labels': 're8ch-self-hosted-ephemeral'}
                and document.get('permissions') == {'contents': 'read'})
    federation_task = (
        path == Path('.github/workflows/agent-federation-task.yml')
        and job_name == 'analyze'
        and isinstance(triggers, dict) and set(triggers) == {'workflow_dispatch'}
        and job.get('environment') == 'copilot-byok'
    )
    return (
        (path == Path('.github/workflows/arc-agent-runtime-smoke.yml')
         and job_name == 'ephemeral-boundary'
         and isinstance(triggers, dict) and set(triggers) == {'workflow_dispatch'})
        or byok_smoke or federation_task or app_issue_materialize
    ) and (
        job.get('runs-on') == {
            'group': 'RE8CH Self-Hosted',
            'labels': 're8ch-self-hosted-ephemeral',
        }
        and (
            (app_issue_materialize and job.get('permissions', {}) == {})
            or (
                not app_issue_materialize
                and document.get('permissions') == {'contents': 'read'}
                and job.get('permissions', {'contents': 'read'}) == {'contents': 'read'}
            )
        )
    )


def persistent_pull_request_job(document: dict, job: dict, runner_labels: set[str]) -> bool:
    """Pull request code must not reach a persistent self-hosted runner."""
    triggers = document.get('on', document.get(True)) or {}
    return ('self-hosted' in runner_labels
            and any(event in triggers for event in ('pull_request', 'pull_request_target'))
            and "github.ref == 'refs/heads/main'" not in str(job.get('if', '')))


def main() -> None:
    failures: list[str] = []
    for root in ROOTS:
        for path in sorted((*root.glob("*.yml"), *root.glob("*.yaml"))):
            document = yaml.safe_load(path.read_text()) or {}
            for job_name, job in (document.get("jobs") or {}).items():
                if not isinstance(job, dict) or "runs-on" not in job:
                    continue
                try:
                    runner_labels = labels(job["runs-on"])
                except AssertionError as error:
                    failures.append(f"{path}:{job_name}: {error}")
                    continue
                if persistent_pull_request_job(document, job, runner_labels):
                    failures.append(
                        f"{path}:{job_name}: pull request jobs must not use a persistent self-hosted runner"
                    )
                if ("self-hosted" not in runner_labels
                        and not isolated_worker_copy(path, job_name, document, job)
                        and not isolated_private_docs(path, job_name, document, job)
                        and not tenant_cutover_gate(path, job_name, document, job)
                        and not isolated_operation_journal(path, job_name, document, job)
                        and not arc_scale_set_smoke(path, job_name, document, job)
                        and not reviewed_cloud_job(path, job_name, job)):
                    failures.append(
                        f"{path}:{job_name}: must target a self-hosted runner, got "
                        f"{sorted(runner_labels)!r}"
                    )
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    main()
