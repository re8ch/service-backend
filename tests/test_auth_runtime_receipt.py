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
