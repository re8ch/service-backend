import sys
import json
import subprocess
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/releases"))

import native_writer_fence as native
import writer_fence
from runtime import CloudPlatform, Inventory, OperationRunner, OperationError

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fenced(monkeypatch):
    monkeypatch.setenv('CLOUD_SSA_WRITER_PROTOCOL', 'shared-v1')
    lease = {'metadata': {'uid': 'same', 'resourceVersion': '1', 'annotations': {writer_fence.PROTOCOL: 'shared-v1'}}, 'spec': {}}
    calls = []
    identity = {'username': native.NATIVE_USERNAME, 'extra': {'authentication.kubernetes.io/credential-id': [native.NATIVE_CREDENTIAL_ID]}}
    def run(argv, **kwargs):
        calls.append(argv)
        if '/apis/authentication.k8s.io/v1/selfsubjectreviews' in argv:
            result = {'status': {'userInfo': identity}}
        elif 'lease.coordination.k8s.io' in argv:
            if 'patch' in argv:
                patch = json.loads(argv[-1])
                assert patch['metadata']['resourceVersion'] == lease['metadata']['resourceVersion']
                lease['spec'].update(patch['spec'])
                lease['metadata']['resourceVersion'] = str(int(lease['metadata']['resourceVersion']) + 1)
            result = lease
        else:
            assert lease['spec']['holderIdentity'] == native.NATIVE_USERNAME
            result = {'ok': True}
        return subprocess.CompletedProcess(argv, 0, json.dumps(result), '')
    service = CloudPlatform(Inventory([ROOT / 'tests/fixtures/synthetic-nodes.yaml']), OperationRunner(run), kubeconfig='x', ssh_config='y')
    return service, lease, identity, calls


def test_native_mutation_uses_bound_shared_fence(fenced):
    service, lease, identity, calls = fenced
    service.kubectl_exec(['patch', 'configmap/exact', '-p', '{}'])
    assert lease['spec']['holderIdentity'] is None
    assert sum('patch' in argv and 'lease.coordination.k8s.io' in argv for argv in calls) == 2


@pytest.mark.parametrize('fault', ['occupied', 'identity', 'credential', 'disabled'])
def test_native_mutation_fails_before_write(fenced, fault):
    service, lease, identity, calls = fenced
    if fault == 'occupied': lease['spec']['holderIdentity'] = 'github-actions:peer:1'
    elif fault == 'identity': identity['username'] = 'system:serviceaccount:wrong:writer'
    elif fault == 'credential': identity['extra']['authentication.kubernetes.io/credential-id'] = ['other']
    else: lease['metadata']['annotations'][writer_fence.PROTOCOL] = 'disabled'
    with pytest.raises(OperationError):
        service.kubectl_exec(['patch', 'configmap/exact', '-p', '{}'])
    assert not any('configmap/exact' in argv for argv in calls)


def test_native_unknown_result_keeps_fence(fenced):
    service, lease, identity, calls = fenced
    with pytest.raises(OperationError, match='inspect before recovery'):
        with native.hold(service):
            native.require_success({'exitCode': 1})
    assert lease['spec']['holderIdentity'] == native.NATIVE_USERNAME


def test_http_mutation_uses_same_fence(fenced, monkeypatch):
    service, lease, identity, calls = fenced
    def http(*args):
        assert lease['spec']['holderIdentity'] == native.NATIVE_USERNAME
        return {'status': 200}
    monkeypatch.setattr('plugin_http_transport.request', http)
    assert service._plugin_http_request('PATCH', '/apis/example/v1/test', b'{}')['status'] == 200
    assert lease['spec']['holderIdentity'] is None


@pytest.mark.parametrize('argv', [['get', 'pods'], ['auth', 'whoami'], ['logs', 'exact']])
def test_read_only_verbs_do_not_require_writer(argv):
    assert not native.kubectl_mutates(argv)


@pytest.mark.parametrize('argv', [['apply', '-f', '-'], ['exec', 'pod', '--', 'sh'], ['create', '-f', '-'], ['auth', 'reconcile', '-f', '-'], ['unknown']])
def test_unknown_and_connect_commands_require_writer(argv):
    assert native.kubectl_mutates(argv)
