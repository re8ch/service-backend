import datetime as dt
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/gitops-intent'))
from cloud_operations import Store
from release_transaction import Transactions

NOW = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
D = 'sha256:' + 'a' * 64


def inputs(authority='identity', artifact='a'):
    return {'releaseId': 'identity', 'clusterRef': 're8ch', 'clusterBindingDigest': D,
            'authority': authority, 'contractDigest': D, 'dependencyLockDigest': D,
            'artifact': {'reference': 'oci://registry.example/identity@sha256:' + artifact * 64,
                         'payloadDigest': D, 'sourceCommit': 'a' * 40, 'signer': 'reviewed-signer',
                         'issuer': 'https://token.actions.githubusercontent.com'},
            'inventory': ['batch/Job/auth/schema-v2']}


def journal(tmp_path):
    return Transactions(Store(tmp_path / 'cloud.sqlite'), lambda: NOW)


def preflight(tx, blockers=None):
    return {'transactionDigest': tx['transactionDigest'], 'dependencyLockDigest': D,
            'observedAt': NOW.isoformat(), 'expiresAt': (NOW + dt.timedelta(minutes=2)).isoformat(),
            'evidenceRef': 'verified-preflight-1', 'blockers': blockers or []}


def approval(tx):
    return {'id': 'approval-1', 'transactionDigest': tx['transactionDigest'], 'stage': 'execute',
            'actor': 'operator', 'policy': 'single-operator', 'policyRef': 'reviewed-policy@v1',
            'approvedAt': NOW.isoformat(), 'expiresAt': (NOW + dt.timedelta(minutes=10)).isoformat(),
            'evidenceRef': 'github-environment-review-1'}


def signed(j, tenant='tenant-a', **kw):
    tx = j.create(tenant, inputs(**kw))
    tid = tx['transactionId']
    j.advance(tenant, tid, 'Validated', 'validation-1')
    return j.advance(tenant, tid, 'Signed', 'cosign-verified-1')


def ready(j, tenant='tenant-a', **kw):
    tx = signed(j, tenant, **kw)
    j.preflight(tenant, tx['transactionId'], preflight(tx))
    return j.approve(tenant, tx['transactionId'], approval(tx))


def resume(j, tx, key='request-0000000001', tenant='tenant-a'):
    return j.resume(tenant, tx['transactionId'], tx['transactionDigest'], key)


def test_rbac_prerequisite_preserves_signature_and_approval_after_restart(tmp_path):
    j = journal(tmp_path)
    tx = ready(j)
    attempt = resume(j, tx)['attempt']
    j.result('tenant-a', tx['transactionId'], attempt['id'],
             'prerequisite-denied-before-mutation', 'exact-job-patch-forbidden')
    j = journal(tmp_path)
    state = j.status('tenant-a', tx['transactionId'])
    assert state['state'] == 'AwaitingPrerequisite' and not state['canResume']
    assert state['inputs'] == tx['inputs'] and state['approvals'] == tx['approvals']
    assert not resume(j, tx)['dispatch']
    j.preflight('tenant-a', tx['transactionId'], preflight(tx))
    assert resume(j, tx, 'request-0000000002')['dispatch']
    assert [e['to'] for e in j.get('tenant-a', tx['transactionId'])['events']].count('Signed') == 1


def test_machine_checks_precede_approval_and_expired_checks_block_resume(tmp_path):
    j = journal(tmp_path)
    tx = signed(j)
    blocker = {'code': 'missing-exact-job-permission', 'owner': 'platform-root',
               'evidenceRef': 'subject-access-review-1', 'nextAction': 'advance root seed pin'}
    j.preflight('tenant-a', tx['transactionId'], preflight(tx, [blocker]))
    with pytest.raises(ValueError, match='prerequisites'):
        j.approve('tenant-a', tx['transactionId'], approval(tx))
    assert j.status('tenant-a', tx['transactionId'])['blockers'] == [blocker]
    j.preflight('tenant-a', tx['transactionId'], preflight(tx))
    j.approve('tenant-a', tx['transactionId'], approval(tx))
    j.now = lambda: NOW + dt.timedelta(minutes=3)
    assert not j.status('tenant-a', tx['transactionId'])['canResume']
    with pytest.raises(ValueError, match='prerequisites'):
        resume(j, tx)


def test_content_changes_create_new_transaction_without_downstream_approval(tmp_path):
    j = journal(tmp_path)
    first = ready(j)
    second = j.create('tenant-a', inputs(artifact='b'))
    assert first['transactionDigest'] != second['transactionDigest']
    assert second['approvals'] == [] and second['state'] == 'Draft'
    with pytest.raises(ValueError, match='another immutable'):
        j.approve('tenant-a', second['transactionId'], approval(first))
    assert j.create('tenant-a', inputs()) == first


def test_tenant_isolation_and_exact_lock_binding(tmp_path):
    j = journal(tmp_path)
    tx = signed(j)
    with pytest.raises(ValueError, match='unknown in this organization'):
        j.status('tenant-b', tx['transactionId'])
    evidence = {**preflight(tx), 'dependencyLockDigest': 'sha256:' + 'b' * 64}
    with pytest.raises(ValueError, match='another dependency lock'):
        j.preflight('tenant-a', tx['transactionId'], evidence)


def test_unknown_partial_apply_never_retries_or_releases_authority(tmp_path):
    j = journal(tmp_path)
    tx = ready(j)
    attempt = resume(j, tx)['attempt']
    j.result('tenant-a', tx['transactionId'], attempt['id'], 'partial-or-unknown', 'timeout-1')
    assert not resume(j, tx)['dispatch']
    with pytest.raises(ValueError, match='do not retry'):
        resume(j, tx, 'request-0000000002')
    with pytest.raises(ValueError, match='unknown result'):
        j.preflight('tenant-a', tx['transactionId'], preflight(tx))
    with pytest.raises(ValueError, match='mutation-boundary'):
        j.cancel('tenant-a', tx['transactionId'], 'cancel-1')
    other = ready(j, 'tenant-b')
    with pytest.raises(ValueError, match='unresolved execution'):
        resume(j, other, tenant='tenant-b')
    # Only authenticated executor readback can resolve an unknown outcome.
    j.result('tenant-a', tx['transactionId'], attempt['id'], 'applied', 'executor-readback-1')
    assert resume(j, other, tenant='tenant-b')['dispatch']


def test_concurrent_process_connections_reserve_one_authority(tmp_path):
    j = journal(tmp_path)
    a = ready(j)
    b = ready(j, 'tenant-b')
    def claim(pair):
        tenant, tx = pair
        worker = journal(tmp_path)
        try:
            return worker.resume(tenant, tx['transactionId'], tx['transactionDigest'], 'concurrent-key-0001')['dispatch']
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, [('tenant-a', a), ('tenant-b', b)])) == [False, True]


def test_independent_authorities_can_execute_without_global_reservation(tmp_path):
    j = journal(tmp_path)
    a = ready(j)
    b = ready(j, 'tenant-b', authority='observability')
    assert resume(j, a)['dispatch']
    assert resume(j, b, tenant='tenant-b')['dispatch']
    assert j.db.execute('SELECT count(*) FROM release_reservations').fetchone()[0] == 2


def test_revoked_approval_can_enqueue_but_cannot_start_mutation(tmp_path):
    j = journal(tmp_path)
    tx = ready(j)
    j.revoke('tenant-a', tx['transactionId'], 'approval-1', 'revocation-1')
    attempt = resume(j, tx)['attempt']
    assert attempt['state'] == 'AwaitingApproval'
    with pytest.raises(ValueError, match='immutable'):
        j.execute_start('tenant-a', tx['transactionId'], attempt['id'], approval(tx), 'run-1')
    with pytest.raises(ValueError, match='immutable'):
        j.approve('tenant-a', tx['transactionId'], approval(tx))


def test_completion_requires_real_consumer_and_negative_authorization(tmp_path):
    j = journal(tmp_path)
    tx = ready(j)
    attempt = resume(j, tx)['attempt']
    j.result('tenant-a', tx['transactionId'], attempt['id'], 'applied', 'executor-1')
    proof = {'transactionDigest': tx['transactionDigest'], 'attemptId': attempt['id'],
             'observedAt': NOW.isoformat(), 'readback': True, 'consumerProbe': False,
             'negativeAuthorizationProbe': False, 'evidenceRef': 'readback-1'}
    assert j.verify('tenant-a', tx['transactionId'], proof)['state'] == 'ReadBackVerified'
    proof['consumerProbe'] = True
    assert j.verify('tenant-a', tx['transactionId'], proof)['state'] == 'ReadBackVerified'
    proof['negativeAuthorizationProbe'] = True
    assert j.verify('tenant-a', tx['transactionId'], proof)['state'] == 'ConsumerVerified'
    assert not j.status('tenant-a', tx['transactionId'])['canResume']
    with pytest.raises(ValueError):
        resume(j, tx, 'request-0000000002')


def test_cancel_before_mutation_and_no_fabricated_rollback(tmp_path):
    j = journal(tmp_path)
    tx = ready(j)
    assert j.cancel('tenant-a', tx['transactionId'], 'operator-cancel-1')['state'] == 'Cancelled'
    with pytest.raises(ValueError):
        resume(j, tx)
    # RolledBack/Compensated cannot be asserted from a failed migration result.
    with pytest.raises(ValueError, match='unsupported executor'):
        j.result('tenant-a', tx['transactionId'], 'missing', 'compensated', 'migration-1')


def test_api_lost_dispatch_ack_is_unknown_and_duplicate_does_not_dispatch(tmp_path):
    j = journal(tmp_path)
    tx = ready(j)
    body = {'transactionDigest': tx['transactionDigest'], 'idempotencyKey': 'request-0000000001'}
    calls = []
    def dispatch(attempt):
        calls.append(attempt)
        raise TimeoutError('private upstream response')
    status = j.request('tenant-a', 'POST', tx['transactionId'], body, dispatch=dispatch)
    assert status['state'] == 'OutcomeUnknown'
    assert 'private upstream' not in str(status)
    j.request('tenant-a', 'POST', tx['transactionId'], body, dispatch=dispatch)
    assert len(calls) == 1
    assert calls[0]['inputs'] == tx['inputs']
    assert j.request('tenant-a', 'GET', tx['transactionId'])['mutationBoundary'] == inputs()['inventory']


def test_missing_resume_adapter_fails_before_reserving(tmp_path):
    j = journal(tmp_path)
    tx = ready(j)
    with pytest.raises(ValueError, match='adapter is unavailable'):
        j.request('tenant-a', 'POST', tx['transactionId'], {
            'transactionDigest': tx['transactionDigest'], 'idempotencyKey': 'request-0000000001'})
    assert j.get('tenant-a', tx['transactionId'])['attempts'] == []


def test_noop_replay_requires_fresh_comparison_and_never_dispatches(tmp_path):
    j = journal(tmp_path)
    tx = ready(j)
    attempt = resume(j, tx)['attempt']
    j.result('tenant-a', tx['transactionId'], attempt['id'], 'applied', 'executor-1')
    proof = {'transactionDigest': tx['transactionDigest'], 'attemptId': attempt['id'],
             'observedAt': NOW.isoformat(), 'readback': True, 'consumerProbe': True,
             'negativeAuthorizationProbe': True, 'evidenceRef': 'verified-consumer-and-denial'}
    j.verify('tenant-a', tx['transactionId'], proof)
    body = {'transactionDigest': tx['transactionDigest'], 'idempotencyKey': 'noop-request-000001'}
    with pytest.raises(ValueError, match='comparison'):
        j.request('tenant-a', 'POST', tx['transactionId'], body)
    def never_dispatch(_):
        pytest.fail('no-op replay must never dispatch a workflow')
    result = j.request('tenant-a', 'POST', tx['transactionId'], body,
                       dispatch=never_dispatch, compare=lambda _: proof)
    assert result['disposition'] == 'no-op' and len(result['attempts']) == 1
    j.now = lambda: NOW + dt.timedelta(minutes=2)
    with pytest.raises(ValueError, match='fresh aligned'):
        j.request('tenant-a', 'POST', tx['transactionId'], body, compare=lambda _: proof)


def test_closure_adapter_binds_exact_target_and_product(tmp_path):
    j = journal(tmp_path)
    source = {**inputs(), 'namespace': 'auth'}
    tx = j.create('tenant-a', source)
    tid = tx['transactionId']
    j.advance('tenant-a', tid, 'Validated', 'validation')
    j.advance('tenant-a', tid, 'Signed', 'signature')
    report = {'productDigest': D, 'lockDigest': D, 'attemptId': 'preflight-1',
              'scope': {'organization': 'tenant-a', 'cluster': 're8ch', 'namespace': 'auth',
                        'clusterBindingDigest': D},
              'checkedAt': NOW.timestamp(), 'ready': True, 'failures': []}
    assert j.closure_preflight('tenant-a', tid, report, 'closure-1')['state'] == 'ReadyToExecute'
    with pytest.raises(ValueError, match='another release'):
        j.closure_preflight('tenant-a', tid, {**report, 'productDigest': 'sha256:' + 'b'*64}, 'closure-2')
    with pytest.raises(ValueError, match='another release'):
        j.closure_preflight('tenant-a', tid, {**report, 'checkedAt': float('nan')}, 'closure-2')


def test_returned_page_epoch_is_not_consumer_acceptance(tmp_path):
    j = journal(tmp_path)
    expected = {'descriptorEpoch': D, 'schemaHash': 'a'*64, 'tool': 'harmless-read'}
    tx = j.create('tenant-a', {**inputs(), 'consumerExpectation': expected})
    tid = tx['transactionId']
    j.advance('tenant-a', tid, 'Validated', 'validation')
    j.advance('tenant-a', tid, 'Signed', 'signature')
    j.preflight('tenant-a', tid, preflight(tx))
    j.approve('tenant-a', tid, approval(tx))
    attempt = resume(j, tx)['attempt']
    j.result('tenant-a', tid, attempt['id'], 'applied', 'executor')
    proof = {'transactionDigest': tx['transactionDigest'], 'attemptId': attempt['id'],
             'observedAt': NOW.isoformat(), 'readback': True, 'consumerProbe': True,
             'negativeAuthorizationProbe': True, 'evidenceRef': 'probe-1'}
    with pytest.raises(ValueError, match='consumer epoch'):
        j.verify('tenant-a', tid, proof)
    proof['consumer'] = {**expected, 'freshSession': True, 'consumerAcknowledged': True,
                         'invocationPassed': True, 'denialPassed': True, 'catalogComplete': True,
                         'sessionRef': 'session-fresh', 'invocationRef': 'invoke-1', 'denialRef': 'deny-1'}
    assert j.verify('tenant-a', tid, proof)['state'] == 'ConsumerVerified'


def test_queue_claim_is_durable_and_protected_start_pins_attempt_and_run(tmp_path):
    j = journal(tmp_path)
    tx = signed(j)
    j.preflight('tenant-a', tx['transactionId'], preflight(tx))
    queued = resume(j, tx)
    attempt = queued['attempt']['id']
    assert queued['attempt']['state'] == 'AwaitingApproval'
    assert j.claim_dispatch('tenant-a', tx['transactionId'], tx['transactionDigest'], attempt) == {'claimed': True}
    j = journal(tmp_path)
    with pytest.raises(ValueError, match='already claimed'):
        j.claim_dispatch('tenant-a', tx['transactionId'], tx['transactionDigest'], attempt)
    j.execute_start('tenant-a', tx['transactionId'], attempt, approval(tx), 'verified-run-1')
    assert j.get('tenant-a', tx['transactionId'])['state'] == 'Executing'
    with pytest.raises(ValueError, match='approval or attempt differs'):
        j.execute_start('tenant-a', tx['transactionId'], 'different-attempt', approval(tx), 'verified-run-1')
    with pytest.raises(ValueError):
        j.execute_start('tenant-a', tx['transactionId'], attempt, approval(tx), 'another-run')
