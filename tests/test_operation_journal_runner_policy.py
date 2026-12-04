"""The new PostgreSQL integration job is a bounded cloud test exception."""
import copy
import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
PATH = Path('.github/workflows/tenant-operation-journal.yml')
SPEC = importlib.util.spec_from_file_location('journal_runner_policy', ROOT / 'tests/check_no_github_hosted_runners.py')
policy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(policy)


def document():
    return yaml.safe_load((ROOT / PATH).read_text())


def test_disposable_postgres_job_has_only_the_exact_read_only_exception():
    doc = document(); job = doc['jobs']['postgres-journal']
    assert policy.isolated_operation_journal(PATH, 'postgres-journal', doc, job)
    assert not policy.isolated_operation_journal(PATH, 'release', doc, job)
    assert not policy.isolated_operation_journal(Path('.github/workflows/other.yml'), 'postgres-journal', doc, job)
    # The broad delivery allowlist must not hide a failed boundary check.
    assert not policy.reviewed_cloud_job(PATH, 'postgres-journal', job)


@pytest.mark.parametrize('case', ['runner', 'job_write', 'oidc', 'top_write', 'environment', 'conditional_skip',
                                 'workflow_dispatch', 'unreviewed_branch', 'service_image', 'service_volume',
                                 'remote_dsn', 'secret', 'bracket_secret', 'job_env', 'global_env'])
def test_journal_exception_rejects_authority_or_database_boundary_expansion(case):
    doc = copy.deepcopy(document()); job = doc['jobs']['postgres-journal']
    if case == 'runner': job['runs-on'] = 'ubuntu-latest'
    if case == 'job_write': job['permissions'] = {'contents': 'write'}
    if case == 'oidc': job['permissions']['id-token'] = 'write'
    if case == 'top_write': doc['permissions'] = {'contents': 'write'}
    if case == 'environment': job['environment'] = 'production'
    if case == 'conditional_skip': job['if'] = 'false'
    if case == 'workflow_dispatch': doc.get('on', doc.get(True))['workflow_dispatch'] = {}
    if case == 'unreviewed_branch': doc.get('on', doc.get(True))['push']['branches'] = ['feature']
    if case == 'service_image': job['services']['postgres']['image'] = 'postgres:latest'
    if case == 'service_volume': job['services']['postgres']['volumes'] = ['/host:/container']
    if case == 'remote_dsn': job['steps'][-1]['env']['OPERATION_JOURNAL_TEST_DSN'] = 'postgres://outside.invalid/shared'
    if case == 'secret': job['steps'][-1]['run'] += '\necho "${{ secrets.PRODUCTION_TOKEN }}"'
    if case == 'bracket_secret': job['steps'][0]['with'] = {'token': "${{ secrets['PRODUCTION_TOKEN'] }}"}
    if case == 'job_env': job['env'] = {'EXTRA': 'value'}
    if case == 'global_env': doc['env'] = {'EXTRA': 'value'}
    assert not policy.isolated_operation_journal(PATH, 'postgres-journal', doc, job)
