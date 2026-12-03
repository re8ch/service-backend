import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
import platform_root_bootstrap as root
from unified_bundle import validate_schema


@pytest.mark.parametrize('profile', root.PROFILES)
def test_fixed_profile_roundtrip(profile, tmp_path):
    root.generate(check=True)
    metadata = root.compile_profile(profile, tmp_path)
    contract = root.validate_bundle(profile, tmp_path / 'release.bundle', tmp_path / 'bundle-metadata.json')
    validate_schema(contract, 'release-contract.schema.json')
    assert contract['spec']['authorization']['requireExisting']
    assert metadata['payloadDigest'].startswith('sha256:')


def test_arbitrary_profile_rejected():
    with pytest.raises(ValueError):
        root.source('../unreviewed')


@pytest.mark.parametrize('mutation', ['name', 'rules', 'subjects', 'aggregationRule'])
def test_readback_rejects_broader_authority(mutation):
    expected = root.source('auth-gateway-runtime-access')
    actual = copy.deepcopy(expected)
    role = next(item for item in actual if item['kind'] == 'Role')
    binding = next(item for item in actual if item['kind'] == 'RoleBinding')
    if mutation == 'name':
        role['metadata']['name'] = 'unrelated'
    elif mutation == 'rules':
        role['rules'][0]['verbs'].append('delete')
    elif mutation == 'subjects':
        binding['subjects'][0]['name'] = 'unrelated'
    else:
        role['aggregationRule'] = {'clusterRoleSelectors': [{}]}
    with pytest.raises(ValueError):
        root.exact_readback(expected, actual)


def test_root_grants_never_create_or_read_secrets():
    seed = root.trust_seed()
    for item in seed:
        if item['kind'] in {'Role', 'ClusterRole'} and item['metadata']['name'] == 'github-platform-root-bootstrap':
            for rule in item['rules']:
                assert rule['resourceNames']
                assert not set(rule['verbs']) & {'create', 'delete', 'impersonate'}
                assert not set(rule['resources']) & {'secrets', '*', 'serviceaccounts/token'}


def test_writer_competition_and_failure_retains_fence():
    import contextvars
    import json
    from types import SimpleNamespace
    import writer_fence as fence
    lease = {'metadata': {'uid': 'fixed', 'resourceVersion': '1', 'annotations': {fence.PROTOCOL: 'shared-v1'}}, 'spec': {}}
    def command(argv):
        if 'patch' in argv:
            patch = json.loads(argv[-1])
            assert patch['metadata']['resourceVersion'] == lease['metadata']['resourceVersion']
            lease['spec'].update(patch['spec'])
            lease['metadata']['resourceVersion'] = str(int(lease['metadata']['resourceVersion']) + 1)
        return SimpleNamespace(stdout=json.dumps(lease))
    def compete():
        with pytest.raises(ValueError, match='occupied'):
            with fence.hold(command, holder='second'):
                pytest.fail('overlapping writer')
    with fence.hold(command, holder='first'):
        contextvars.Context().run(compete)
    assert lease['spec']['holderIdentity'] is None
    with pytest.raises(RuntimeError):
        with fence.hold(command, holder='failed'):
            raise RuntimeError('unknown write outcome')
    assert lease['spec']['holderIdentity'] == 'failed'
    contextvars.Context().run(compete)


@pytest.mark.parametrize('fault', [None, 'digest', 'readback', 'validation'])
def test_accepted_replay_requires_exact_digest_validation_and_readback(tmp_path, monkeypatch, fault):
    from types import SimpleNamespace
    import platform_root_execute as execute
    from unified_bundle import digest
    profile = 'auth-gateway-runtime-access'
    metadata = root.compile_profile(profile, tmp_path)
    contract = root.contract(profile)
    bundle = tmp_path / 'release.bundle'
    operation = {'bundle': {'digest': 'sha256:' + 'a' * 64, 'reference': 'oci://fixed'}}
    accepted = {'acceptedDigest': operation['bundle']['digest'], 'appliedDigest': operation['bundle']['digest'],
                'bundleReference': 'oci://fixed', 'payloadDigest': digest(bundle.read_bytes()),
                'inventoryDigest': contract['spec']['inventory']['digest']}
    calls = []
    def validate(*args):
        calls.append('validate')
        if fault == 'validation':
            raise ValueError('expired operation')
    objects = root.source(profile)
    live = copy.deepcopy(objects)
    if fault == 'digest':
        accepted['acceptedDigest'] = 'sha256:' + 'b' * 64
    if fault == 'readback':
        next(item for item in live if item['kind'] == 'Role')['rules'] = []
    monkeypatch.setattr(execute, 'read_objects', lambda *_: live)
    executor = SimpleNamespace(validate=validate)
    if fault == 'validation':
        with pytest.raises(ValueError, match='expired'):
            execute.accepted_replay(executor, contract, operation, bundle, tmp_path, accepted, objects)
    else:
        assert execute.accepted_replay(executor, contract, operation, bundle, tmp_path, accepted, objects) == (fault is None)
    assert calls == ([] if fault == 'digest' else ['validate'])
