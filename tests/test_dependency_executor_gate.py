import pytest

from test_ssa_release_executor import prepare, Runner, NOW, executor


def test_executor_calls_gate_inside_writer_lock_after_signature_before_mutation(tmp_path):
    contract, operation, bundle = prepare(tmp_path)
    runner = Runner()
    seen = []

    def gate(actual_contract, actual_operation, objects):
        assert actual_contract == contract and actual_operation == operation
        assert objects[0]['kind'] == 'Deployment'
        assert [call[0][0] for call in runner.calls] == ['cosign']
        assert not (tmp_path / 'state/state/demo.json').exists()
        seen.append(actual_operation['operationId'])
        return {'ready': True, 'productDigest': operation['bundle']['digest'],
                'attemptId': operation['operationId'], 'scope': {'cluster': 're8ch', 'namespace': 'demo'},
                'checkedAt': NOW.timestamp()}

    instance = executor.Executor(runner=runner, now=lambda: NOW, sleeper=lambda _: None, dependency_gate=gate)
    assert instance.reconcile(contract, operation, bundle, tmp_path / 'state')['outcome'] == 'healthy'
    assert seen == [operation['operationId']]
    count = len(runner.calls)
    # A completed idempotent operation does not perform another write or preflight.
    assert instance.reconcile(contract, operation, bundle, tmp_path / 'state')['outcome'] == 'healthy'
    assert len(runner.calls) == count and len(seen) == 1


@pytest.mark.parametrize('report', [None, {'ready': False}, {'ready': True},
                                  {'ready': True, 'productDigest': 'other', 'attemptId': 'other'}])
def test_executor_cannot_mutate_after_negative_or_misbound_gate(tmp_path, report):
    contract, operation, bundle = prepare(tmp_path)
    runner = Runner()
    instance = executor.Executor(runner=runner, now=lambda: NOW,
                                 dependency_gate=lambda *_: report)
    with pytest.raises(executor.Rejected, match='dependency admission'):
        instance.reconcile(contract, operation, bundle, tmp_path / 'state')
    assert [call[0][0] for call in runner.calls] == ['cosign']
    assert not (tmp_path / 'state/state/demo.json').exists()


def test_prerequisite_exception_cannot_reach_apply(tmp_path):
    contract, operation, bundle = prepare(tmp_path)
    runner = Runner()

    def blocked(*_):
        raise ValueError('prerequisite missing')

    instance = executor.Executor(runner=runner, now=lambda: NOW, dependency_gate=blocked)
    with pytest.raises(ValueError, match='prerequisite'):
        instance.reconcile(contract, operation, bundle, tmp_path / 'state')
    assert [call[0][0] for call in runner.calls] == ['cosign']


@pytest.mark.parametrize('fault', ['expired', 'wrong-target', 'wrong-attempt'])
def test_executor_rejects_stale_or_cross_target_ready_report(tmp_path, fault):
    contract, operation, bundle = prepare(tmp_path)
    runner = Runner()
    report = {'ready': True, 'productDigest': operation['bundle']['digest'],
              'attemptId': operation['operationId'], 'scope': {'cluster': 're8ch', 'namespace': 'demo'},
              'checkedAt': NOW.timestamp()}
    if fault == 'expired':
        report['checkedAt'] -= 61
    elif fault == 'wrong-target':
        report['scope']['namespace'] = 'other'
    else:
        report['attemptId'] = 'other'
    instance = executor.Executor(runner=runner, now=lambda: NOW, dependency_gate=lambda *_: report)
    with pytest.raises(executor.Rejected, match='dependency admission'):
        instance.reconcile(contract, operation, bundle, tmp_path / 'state')
    assert [call[0][0] for call in runner.calls] == ['cosign']


@pytest.mark.parametrize('action', ['suspend', 'resume', 'reset'])
def test_dependency_gate_does_not_block_existing_state_only_controls(tmp_path, action):
    contract, operation, bundle = prepare(tmp_path)
    runner = Runner()
    instance = executor.Executor(runner=runner, now=lambda: NOW, sleeper=lambda _: None)
    instance.reconcile(contract, operation, bundle, tmp_path / 'state')
    contract, control, bundle = prepare(tmp_path, sequence=2, previous=operation['bundle']['digest'])
    control['action'] = action

    def blocked(*_):
        pytest.fail('state-only control reached workload dependency admission')

    instance.dependency_gate = blocked
    start = len(runner.calls)
    assert instance.reconcile(contract, control, bundle, tmp_path / 'state')['outcome'] == 'healthy'
    assert [call[0][0] for call in runner.calls[start:]] == ['cosign']


@pytest.mark.parametrize('outcome,expected', [('healthy', 0), ('degraded', 1), ('failed', 1)])
def test_cli_preview_cannot_report_success_for_rejected_dry_run(tmp_path, monkeypatch, capsys, outcome, expected):
    import json
    from types import SimpleNamespace
    contract, operation, bundle = prepare(tmp_path)
    contract_path = tmp_path / 'contract.json'
    operation_path = tmp_path / 'operation.json'
    contract_path.write_text(json.dumps(contract))
    operation_path.write_text(json.dumps(operation))
    instance = SimpleNamespace(reconcile=lambda *args, **kwargs: {'outcome': outcome})
    monkeypatch.setattr(executor, 'Executor', lambda: instance)
    monkeypatch.setattr('sys.argv', ['ssa_executor.py', '--observe-only', '--contract', str(contract_path),
        '--operation', str(operation_path), '--bundle', str(bundle), '--state-dir', str(tmp_path / 'state')])
    assert executor.main() == expected
    assert json.loads(capsys.readouterr().out)['outcome'] == outcome


def test_stage_gate_excludes_unselected_objects_before_any_mutation(tmp_path):
    from test_ssa_release_executor import staged_release, operation_for
    contract, archive, manifest, bundle = staged_release(tmp_path, 'staged', 'v1', 'value')
    operation = operation_for(contract, archive, manifest, 1)
    runner = Runner()
    seen = []
    def check(value, request, objects):
        assert [call[0][0] for call in runner.calls] == ['cosign']
        seen.extend(obj['kind'] for obj in objects)
        return {'ready': True, 'productDigest': request['bundle']['digest'],
                'attemptId': request['operationId'], 'scope': {'cluster': 're8ch', 'namespace': 'demo'},
                'checkedAt': NOW.timestamp()}
    instance = executor.Executor(runner=runner, now=lambda: NOW, sleeper=lambda _: None, dependency_gate=check)
    result = instance.reconcile(contract, operation, bundle, tmp_path / 'state', stages={'runtime'}, finalize=False)
    assert result['outcome'] == 'healthy'
    assert seen == ['Deployment']
