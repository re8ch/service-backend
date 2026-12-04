import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
import initial_root_trust as trust
import platform_root_initial as initial
import platform_root_bootstrap as root
from unified_bundle import canonical, digest, object_identity


def test_trust_cohorts_are_complete_disjoint_and_do_not_enable_writer():
    from writer_fence import PROTOCOL
    expected = {object_identity(item): item for item in trust.declarations()}
    actual = {}
    for profile, (_, namespace) in trust.PROFILES.items():
        for item in trust.objects(profile):
            identity = object_identity(item)
            assert identity not in actual
            assert (not item['metadata'].get('namespace')) if profile == trust.CLUSTER else item['metadata'].get('namespace') == namespace
            actual[identity] = item
    assert actual == expected
    lease = next(item for item in actual.values() if item['kind'] == 'Lease')
    assert lease['metadata']['annotations'][PROTOCOL] == 'disabled'
    assert not lease['spec'].get('holderIdentity')
    assert not any(item['kind'] in {'Secret', 'Namespace'} for item in actual.values())


def test_policy_bindings_are_installed_only_in_last_cluster_cohort():
    initial.generate(check=True)
    policies = trust.objects(trust.CLUSTER)
    assert len([item for item in policies if item['kind'] == 'ValidatingAdmissionPolicyBinding']) == 2
    assert all(item['metadata'].get('namespace') is None for item in policies)
    contract = initial.contract(trust.CLUSTER)
    stages = contract['spec']['lifecycle']['stages']
    assert stages[-1]['kinds'] == ['ValidatingAdmissionPolicyBinding']
    for profile in trust.PROFILES:
        if profile != trust.CLUSTER:
            assert not initial.contract(profile)['spec']['authorization']['allowClusterScoped']


def test_initial_trust_rejects_arbitrary_and_cross_namespace_inventory(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match='unknown'):
        trust.objects('initial-root-trust-other')
    docs = trust.declarations()
    docs[0] = copy.deepcopy(docs[0])
    docs[0]['metadata']['namespace'] = 'unrelated'
    monkeypatch.setattr(root, 'trust_seed', lambda: docs)
    with pytest.raises(ValueError, match='namespace inventory'):
        trust.declarations()


def test_all_namespaced_cohorts_apply_readback_then_guard_prerequisites_and_noop(monkeypatch, tmp_path):
    live, writes = {}, []
    class Fake(initial.Executor):
        def command(self, argv, stdin=None, timeout=60):
            if argv[1] == 'get':
                kind, name = argv[2:4]
                namespace = argv[argv.index('-n') + 1] if '-n' in argv else ''
                found = next((value for value in live.values() if value['kind'].lower() == kind.split('.')[0].lower()
                    and value['metadata']['name'] == name and value['metadata'].get('namespace', '') == namespace), None)
                if found is None and '--ignore-not-found' in argv:
                    return SimpleNamespace(stdout='')
                assert found is not None, argv
                return SimpleNamespace(stdout=json.dumps(found), returncode=0)
            if argv[1] == 'apply':
                desired = json.loads(stdin)
                if '--dry-run=server' not in argv:
                    desired['metadata'].update(uid='fixed-uid', resourceVersion='1')
                    previous = live.get(object_identity(desired), {})
                    # SSA with no data field must preserve state owned by another manager.
                    if 'data' in previous and 'data' not in desired:
                        desired['data'] = previous['data']
                    live[object_identity(desired)] = desired
                    writes.append(object_identity(desired))
                return SimpleNamespace(stdout='{}')
            if argv[1] == 'patch':
                patch = json.loads(Path(argv[-1]).read_text())
                namespace = argv[argv.index('-n') + 1]
                found = next(value for value in live.values() if value['kind'] == 'ConfigMap'
                    and value['metadata']['name'] == argv[3] and value['metadata']['namespace'] == namespace)
                assert found['metadata']['resourceVersion'] == patch['metadata']['resourceVersion']
                found.setdefault('data', {}).update(patch['data'])
                writes.append('state')
                return SimpleNamespace(stdout='{}')
            raise AssertionError(argv)
    monkeypatch.setattr(initial, 'STATE_ROOT', tmp_path / 'state')
    monkeypatch.setattr(initial, 'verified_source', lambda *args: None)
    monkeypatch.setattr(initial, 'prepare', lambda *args: {'planHash': 'sha256:reviewed'})
    for profile in trust.PROFILES:
        artifact = tmp_path / profile
        initial.compile_profile(profile, artifact)
        args = (profile, 'sha256:' + 'a' * 64, 'a' * 40, '1', 'issue://re8ch/service-backend/3712',
                'audit://owner-window', artifact, 'sha256:reviewed')
        if profile == trust.CLUSTER:
            prerequisites = trust.verify_prerequisites(Fake())
            assert {item['profile'] for item in prerequisites} == set(trust.PROFILES) - {trust.CLUSTER}
        result = initial.execute(*args, executor=Fake())
        assert result['outcome'] == 'applied'
        writes.clear()
        result = initial.execute(*args, executor=Fake())
        assert result['outcome'] == 'no-op'
        assert not writes
    state_object = next(value for value in live.values() if value['kind'] == 'ConfigMap'
        and value['metadata']['name'] == initial.state_configmap_name('platform-root-' + trust.PREFIX + 'auth'))
    original_state = state_object['data']['accepted-state.json']
    accepted = json.loads(original_state)
    accepted['payloadDigest'] = 'sha256:' + 'b' * 64
    state_object['data']['accepted-state.json'] = json.dumps(accepted)
    with pytest.raises(ValueError, match='another reviewed source'):
        trust.verify_prerequisites(Fake())
    state_object['data']['accepted-state.json'] = original_state
    name = next(identity for identity in live if identity.startswith('rbac.authorization.k8s.io/Role/auth/'))
    live[name]['rules'][0]['verbs'].append('delete')
    with pytest.raises(ValueError, match='readback'):
        trust.verify_prerequisites(Fake())


@pytest.mark.parametrize('mutation', [None, 'excludeResourceRules'])
def test_initial_trust_admission_readback_accepts_only_native_defaults(mutation):
    docs = initial.objects(trust.CLUSTER)
    live = {object_identity(item): copy.deepcopy(item) for item in docs}
    for item in live.values():
        item['metadata']['uid'] = 'fixed-uid'
        if item['kind'] == 'ValidatingAdmissionPolicy':
            constraints = item['spec']['matchConstraints']
            constraints.update(matchPolicy='Equivalent', namespaceSelector={}, objectSelector={})
            for rule in constraints['resourceRules']:
                rule['scope'] = '*'
            if mutation:
                constraints['excludeResourceRules'] = copy.deepcopy(constraints['resourceRules'])
    class Fake:
        def command(self, argv):
            kind, name = argv[2:4]
            namespace = argv[argv.index('-n') + 1] if '-n' in argv else ''
            item = next(value for value in live.values() if value['kind'] == kind
                and value['metadata']['name'] == name and value['metadata'].get('namespace', '') == namespace)
            return SimpleNamespace(stdout=json.dumps(item))
    if mutation:
        with pytest.raises(ValueError, match='admission boundary'):
            initial.readback(Fake(), trust.CLUSTER)
    else:
        assert initial.readback(Fake(), trust.CLUSTER)
