import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
from auth_runtime_receipt import project
from ssa_executor import Executor, Rejected


def test_receipt_drops_payloads_and_untrusted_diagnostics(tmp_path):
    path = tmp_path / 'result.json'
    path.write_text(json.dumps({'outcome': 'failed', 'approvedDigest': 'sha256:'+'a'*64,
        'health': {'status': 'unknown', 'reason': 'secret-token forbidden URL https://private (conflict; object=private)'},
        'application': {'status': 'partial-or-unknown', 'attemptedInventory': ['private']},
        'token': 'secret-token', 'manifest': {'data': {'password': 'private'}}}))
    value = project(path)
    assert value == {'apiVersion': 'delivery.re8ch.com/auth-executor-receipt/v1alpha1',
        'outcome': 'failed', 'health': 'unknown', 'application': 'partial-or-unknown',
        'category': 'conflict', 'approvedDigest': 'sha256:'+'a'*64}
    assert 'secret-token' not in json.dumps(value) and 'private' not in json.dumps(value)


@pytest.mark.parametrize('content', [None, '', '{', '[]', '{"health": null}', '{"outcome": "secret"}'])
def test_missing_or_malformed_receipt_never_claims_success(tmp_path, content):
    path = tmp_path / 'result.json'
    if content is not None:
        path.write_text(content)
    assert project(path)['outcome'] == 'unknown'


def test_actual_executor_reproduces_missing_cross_step_audience(monkeypatch):
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_URL', 'https://not-contacted.invalid')
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'fake-nonsecret')
    monkeypatch.delenv('EXECUTOR_AUDIENCE', raising=False)
    calls = []
    executor = Executor(runner=lambda *args, **kwargs: calls.append(args))
    with pytest.raises(Rejected, match='incomplete Actions OIDC refresh configuration'):
        executor.command(['kubectl', 'get', '--raw', '/apis/apps/v1'])
    assert calls == []


def test_auth_workflow_persists_audience_and_retains_failure_receipt():
    workflow = yaml.safe_load((ROOT / '.github/workflows/auth-gateway-runtime-release.yml').read_text())
    steps = workflow['jobs']['execute']['steps']
    acquire = next(s for s in steps if s.get('name') == 'Acquire bounded identity and prove denials')
    assert acquire['env']['EXECUTOR_AUDIENCE'] == 'https://kube-api.re8ch.com/release-executor-auth-gateway'
    assert 'echo "EXECUTOR_AUDIENCE=$EXECUTOR_AUDIENCE" >> "$GITHUB_ENV"' in acquire['run']
    writer = next(s['run'] for s in steps if s.get('name') == 'Verify signed bundle, reconcile and read back rollout')
    assert writer.count('> "$RUNNER_TEMP/result.json" || executor_status=$?') == 2
    receipt = next(s for s in steps if s.get('name') == 'Preserve sanitized executor receipt')
    assert receipt['if'] == 'always()'
    assert '--workflow-status "${{ job.status }}"' in receipt['run']
    upload = next(s for s in reversed(steps) if 'upload-artifact@' in s.get('uses', ''))
    assert upload['if'] == 'always()'
    assert upload['with']['path'].split() == ['auth-gateway-runtime-result.json', 'auth-gateway-executor-receipt.json']


def test_gateway_failed_executor_keeps_result_and_nonzero_exit(tmp_path):
    import subprocess
    workflow = yaml.safe_load((ROOT / '.github/workflows/auth-gateway-runtime-release.yml').read_text())
    writer = next(s['run'] for s in workflow['jobs']['execute']['steps'] if s.get('name') == 'Verify signed bundle, reconcile and read back rollout')
    import re
    branch = re.search(r'else\n\s*(python operations/releases/ssa_executor.py.*?)\n\s*fi\n', writer, re.S)[1]
    script = '''set -euo pipefail
python() {
  if [[ "$1" == operations/releases/ssa_executor.py ]]; then
    echo '{"outcome":"failed"}'
    return 1
  fi
  return 0
}
executor_status=0
root=unused
CONTRACT=unused
''' + branch + '\nif (( executor_status != 0 )); then exit "$executor_status"; fi\ntouch "$RUNNER_TEMP/false-success"\n'
    import os
    run = subprocess.run(['bash', '-c', script], env={**os.environ, 'RUNNER_TEMP': str(tmp_path)}, capture_output=True, text=True)
    assert run.returncode == 1
    assert json.loads((tmp_path / 'result.json').read_text()) == {'outcome': 'failed'}
    assert not (tmp_path / 'false-success').exists()


def test_gateway_uses_cas_state_patch_for_first_failure():
    workflow = yaml.safe_load((ROOT / '.github/workflows/auth-gateway-runtime-release.yml').read_text())
    writer = next(s['run'] for s in workflow['jobs']['execute']['steps'] if s.get('name') == 'Verify signed bundle, reconcile and read back rollout')
    assert 'operation_materialize.py persist ' not in writer
    assert 'operation_materialize.py state-patch --configmap "$RUNNER_TEMP/state-cm.json"' in writer
