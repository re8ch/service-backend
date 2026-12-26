import copy
import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('runner_policy', ROOT / 'tests/check_no_github_hosted_runners.py')
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
PATH = Path('.github/workflows/private-operations-docs.yml')


def test_cloud_delivery_allowlist_only_permits_reviewed_jobs():
    job = {"runs-on": "ubuntu-24.04"}
    assert policy.reviewed_cloud_job(Path(".github/workflows/main-domain-release.yml"), "execute", job)
    assert policy.reviewed_cloud_job(Path(".github/workflows/tenant-go-release.yml"), "tenant-go-validate", job)
    assert not policy.reviewed_cloud_job(Path(".github/workflows/tenant-go-release.yml"), "release", job)
    assert not policy.reviewed_cloud_job(Path(".github/workflows/tenant-go-release.yml"), "finalize", job)
    assert policy.reviewed_cloud_job(Path(".github/workflows/transaction-context.yml"), "validate", job)
    assert not policy.reviewed_cloud_job(Path(".github/workflows/tenant-go-release.yml"), "unknown", job)
    assert not policy.reviewed_cloud_job(Path(".github/workflows/unknown.yml"), "execute", job)
    assert not policy.reviewed_cloud_job(Path(".github/workflows/main-domain-release.yml"), "execute", {"runs-on": "ubuntu-latest"})


def test_transaction_context_prefers_github_hosted_runner():
    document = yaml.safe_load((ROOT / '.github/workflows/transaction-context.yml').read_text())
    assert document['jobs']['validate']['runs-on'] == 'ubuntu-24.04'


def test_retired_tenant_publisher_has_no_recovery_runner():
    expression = "${{ inputs.publisher != 'r640' && 'ubuntu-24.04' || fromJSON('[\"self-hosted\",\"Linux\",\"X64\",\"r640\",\"untrusted-build\"]') }}"
    job = {"runs-on": expression}
    assert not policy.reviewed_cloud_job(Path(".github/workflows/tenant-go-release.yml"), "release", job)
    assert not policy.reviewed_cloud_job(Path(".github/workflows/tenant-go-release.yml"), "finalize", job)


def test_pull_request_jobs_stay_off_persistent_runners():
    persistent = {'self-hosted', 'Linux', 'X64', 'untrusted-build'}
    document = {True: {'pull_request': {}, 'push': {'branches': ['main']}}}
    assert policy.persistent_pull_request_job(document, {}, persistent)
    assert policy.persistent_pull_request_job({True: 'pull_request'}, {}, persistent)
    assert policy.persistent_pull_request_job({True: {'pull_request_target': {}}}, {}, persistent)
    assert not policy.persistent_pull_request_job(document, {}, {'ubuntu-24.04'})
    assert not policy.persistent_pull_request_job(
        document, {'if': "github.event_name == 'push' && github.ref == 'refs/heads/main'"}, persistent)
    assert not policy.persistent_pull_request_job({True: {'workflow_dispatch': {}}}, {}, persistent)


def test_private_document_runner_exception_requires_every_boundary():
    document = yaml.safe_load((ROOT / PATH).read_text())
    job = document['jobs']['verify']
    assert policy.isolated_private_docs(PATH, 'verify', document, job)
    assert not policy.isolated_private_docs(Path('.github/workflows/ci.yml'), 'verify', document, job)
    assert not policy.isolated_private_docs(PATH, 'other', document, job)
    for key, value in [('if', None), ('environment', None), ('runs-on', 'windows-latest'),
                       ('permissions', {'contents': 'write'})]:
        changed = dict(job, **{key: value})
        assert not policy.isolated_private_docs(PATH, 'verify', document, changed)
    changed = copy.deepcopy(document)
    changed[True]['pull_request'] = {}
    assert not policy.isolated_private_docs(PATH, 'verify', changed, job)
