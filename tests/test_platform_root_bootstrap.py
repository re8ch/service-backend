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


def test_readback_preserves_source_pin_and_rejects_binary_payload():
    expected = root.source('identity-supabase-access')
    actual = copy.deepcopy(expected)
    actual[0]['metadata']['annotations']['delivery.re8ch.com/source-revision'] = 'unreviewed'
    with pytest.raises(ValueError, match='source metadata'):
        root.exact_readback(expected, actual)
    expected = root.source('auth-gateway-runtime-access')
    actual = copy.deepcopy(expected)
    next(item for item in actual if item['kind'] == 'ConfigMap')['binaryData'] = {'payload': 'YQ=='}
    with pytest.raises(ValueError, match='binaryData'):
        root.exact_readback(expected, actual)


def test_execute_persists_readback_then_replays_without_object_writes(tmp_path, monkeypatch):
    import contextlib
    import json
    from types import SimpleNamespace
    import platform_root_execute as execute
    from operation_materialize import state_configmap_name
    from unified_bundle import object_identity
    profile = 'auth-gateway-runtime-access'
    artifact = tmp_path / 'artifact'
    root.compile_profile(profile, artifact)
    contract = root.contract(profile)
    release_id = contract['metadata']['name']
    namespace = contract['spec']['target']['namespace']
    state_name = state_configmap_name(release_id)
    objects = root.source(profile)
    state = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'namespace': namespace, 'name': state_name}}
    live = {object_identity(item): copy.deepcopy(item) for item in objects + [state]}
    for value in live.values():
        value['metadata'].update(uid='11111111-2222-3333-4444-555555555555', resourceVersion='1')
    writes, signatures = [], []
    def locate(resource, name):
        kind = resource.split('.')[0].split('/')[0].lower()
        return next(value for value in live.values() if value['kind'].lower() == kind and value['metadata']['name'] == name)
    def command(self, argv, stdin=None, timeout=60):
        if argv[0] == 'cosign':
            signatures.append(argv)
            return SimpleNamespace(stdout='{}')
        if '--raw' in argv:
            attrs = json.loads(stdin)['spec']['resourceAttributes']
            allowed = (attrs['verb'] in {'get', 'patch', 'update', 'bind', 'escalate'}
                       and attrs.get('name') in {item['metadata']['name'] for item in objects + [state]})
            return SimpleNamespace(stdout=json.dumps({'status': {'allowed': allowed}}))
        if argv[1] == 'get':
            resource = argv[2]
            if '/' in resource:
                resource, name = resource.split('/', 1)
            else:
                name = argv[3]
            value = locate(resource, name)
            result = value['metadata']['uid'] + ' ' + value['metadata']['resourceVersion'] if any(item.startswith('jsonpath=') for item in argv) else json.dumps(value)
            return SimpleNamespace(stdout=result, returncode=0)
        if argv[1] == 'apply':
            desired = json.loads(stdin)
            value = live[object_identity(desired)]
            if '--dry-run=server' not in argv:
                writes.append(object_identity(desired))
                value.update(desired)
            return SimpleNamespace(stdout=json.dumps(value))
        if argv[1] == 'patch':
            value = live['core/ConfigMap/' + namespace + '/' + state_name]
            patch = json.loads(argv[-1])
            assert value['metadata']['resourceVersion'] == patch['metadata']['resourceVersion']
            value.setdefault('data', {}).update(patch['data'])
            value['metadata']['resourceVersion'] = str(int(value['metadata']['resourceVersion']) + 1)
            writes.append('state')
            return SimpleNamespace(stdout='{}')
        raise AssertionError(argv)
    monkeypatch.setattr(execute.Executor, 'command', command)
    monkeypatch.setattr(execute, 'hold', lambda *_: contextlib.nullcontext())
    for key, value in {'GITHUB_REPOSITORY': 're8ch/service-backend', 'GITHUB_REF': 'refs/heads/main',
        'GITHUB_WORKFLOW_REF': 're8ch/service-backend/' + root.WORKFLOW + '@refs/heads/main',
        'GITHUB_SHA': 'a' * 40, 'GITHUB_RUN_ID': '1', 'EXECUTOR_AUDIENCE': root.AUDIENCE}.items():
        monkeypatch.setenv(key, value)
    oci_digest = 'sha256:' + 'a' * 64
    execute.execute(profile, oci_digest, artifact, tmp_path / 'first', True)
    accepted_before = copy.deepcopy(live['core/ConfigMap/' + namespace + '/' + state_name])
    assert json.loads(accepted_before['data']['accepted-state.json'])['acceptedDigest'] == oci_digest
    assert len(writes) == len(objects) + 1
    writes.clear()
    execute.execute(profile, oci_digest, artifact, tmp_path / 'second', True)
    assert not writes
    assert len(signatures) == 2
    assert live['core/ConfigMap/' + namespace + '/' + state_name] == accepted_before
    assert json.loads((tmp_path / 'second/result.json').read_text())['outcome'] == 'unchanged'


def test_cluster_scoped_admission_excludes_namespace():
    item = next(item for item in root.source('tenant-platform-access') if item['kind'] == 'ClusterRole')
    assert '(!has(object.metadata.namespace) || object.metadata.namespace == "")' in root.admission_term(item)


@pytest.mark.parametrize('status,expected', [(404, ''), (401, None), (403, None), (500, None), (200, 'sha256:' + 'a' * 64)])
def test_registry_first_publish_and_errors(status, expected, monkeypatch):
    import io
    import json
    import urllib.error
    import platform_root_registry as registry
    from types import SimpleNamespace
    import contextlib
    monkeypatch.setenv('GITHUB_ACTOR', 'fixture')
    monkeypatch.setenv('GITHUB_TOKEN', 'synthetic-fixture')
    seen = []
    def open_url(request, timeout):
        seen.append(request.full_url)
        if len(seen) == 1:
            return contextlib.closing(io.StringIO(json.dumps({'token': 'synthetic-bearer'})))
        assert request.method == 'HEAD'
        if status != 200:
            raise urllib.error.HTTPError(request.full_url, status, 'fixture', {}, None)
        return contextlib.nullcontext(SimpleNamespace(headers={'Docker-Content-Digest': expected}))
    if expected is None:
        with pytest.raises(ValueError, match='no publish attempted'):
            registry.resolve('auth-gateway-runtime-access', 'sha256:' + 'b' * 64, open_url=open_url)
    else:
        assert registry.resolve('auth-gateway-runtime-access', 'sha256:' + 'b' * 64, open_url=open_url) == expected
    assert len(seen) == 2


def test_journal_profile_reuses_exact_access_without_runtime_write_authority():
    profile = 'release-transaction-journal-access'
    objects = root.source(profile)
    assert len(objects) == 1 and objects[0]['kind'] == 'Role'
    assert objects[0]['metadata'] == {'name': 'main-tenant-runtime-ai-operations', 'namespace': 'ai-operations',
                                     'labels': {'delivery.re8ch.com/rbac-profile': 'tenant-runtime'}}
    assert not any('create' in rule['verbs'] for rule in objects[0]['rules'])
    pvc = next(rule for rule in objects[0]['rules'] if rule['resources'] == ['persistentvolumeclaims'])
    assert pvc['resourceNames'] == ['re8ch-release-journal'] and set(pvc['verbs']) == {'get','patch','update'}
    seed = root.trust_seed()
    runtime = [item for item in seed if item['metadata'].get('name') == 're8ch-release-journal']
    assert len(runtime) == 5 and {item['kind'] for item in runtime} == {'PersistentVolumeClaim','ServiceAccount','Deployment','Service','NetworkPolicy'}
    for authority in seed:
        if authority['kind'] in {'Role','ClusterRole'} and authority['metadata']['name']=='github-platform-root-bootstrap':
            assert all(not (set(rule['resources']) & {'deployments','persistentvolumeclaims','services','serviceaccounts','networkpolicies'}) for rule in authority['rules'])
    contract = root.contract(profile)
    assert contract['spec']['authorization']['requireExisting']
    assert contract['spec']['lifecycle']['prune'] is False


def test_normal_failed_result_retains_cluster_ownership(monkeypatch, tmp_path):
    import contextvars
    import json
    from types import SimpleNamespace
    import writer_fence as fence
    import ssa_executor
    from test_ssa_release_executor import prepare, NOW
    contract, operation, bundle = prepare(tmp_path)
    lease = {'metadata': {'uid':'lease-id','resourceVersion':'1','annotations':{fence.PROTOCOL:'shared-v1'}}, 'spec':{}}
    commands=[]
    def command(argv,*args,**kwargs):
        commands.append(argv)
        if 'patch' in argv:
            lease['spec'].update(json.loads(argv[-1])['spec'])
            lease['metadata']['resourceVersion']=str(int(lease['metadata']['resourceVersion'])+1)
        return SimpleNamespace(stdout=json.dumps(lease))
    executor=ssa_executor.Executor(now=lambda:NOW)
    monkeypatch.setattr(executor,'command',command)
    failed={'outcome':'failed','application':{'status':'partial-or-unknown'}}
    monkeypatch.setattr(executor,'_reconcile_locked',lambda *args:failed)
    # Test the executor's actual optional fence boundary, including normal dict return.
    @__import__('contextlib').contextmanager
    def wrapper(command,observe_only=False):
        with fence.hold(command,holder='github-actions:failed-native'):
            yield
    monkeypatch.setattr(ssa_executor,'optional_hold',wrapper)
    assert executor.reconcile(contract,operation,bundle,tmp_path)==failed
    assert lease['spec']['holderIdentity']=='github-actions:failed-native'
    assert len([c for c in commands if 'patch' in c])==1
    def contender():
        with pytest.raises(ValueError,match='occupied'):
            with fence.hold(command,holder='github-actions:second'):
                pytest.fail('failed native writer was handed off')
    contextvars.Context().run(contender)


def test_root_clusterrole_cannot_join_an_aggregated_builtin_role():
    objects=root.source('tenant-platform-access')
    cluster=next(item for item in objects if item['kind']=='ClusterRole')
    term=root.admission_term(cluster)
    assert '!has(object.aggregationRule)' in term
    assert 'rbac.authorization.k8s.io/aggregate-to-' in term
    assert '!object.metadata.labels.exists' in term
    for target in ['view','edit','admin']:
        live=copy.deepcopy(objects)
        role=next(item for item in live if item['kind']=='ClusterRole')
        role['metadata'].setdefault('labels',{})['rbac.authorization.k8s.io/aggregate-to-'+target]='true'
        with pytest.raises(ValueError,match='aggregation labels'):
            root.exact_readback(objects,live)


def test_owner_activation_is_only_empty_disabled_to_shared_transition():
    import writer_fence_seed
    from writer_fence import PROTOCOL
    policy=writer_fence_seed.declarations()[0]
    for rule in policy['spec']['validations'][1:]:
        text=rule['expression']
        assert "request.userInfo.username == 'system:admin'" in text
        assert 'X509SHA256=9606ff2724c7cf23573d0cc9e678193571fa73b3a11c090ba442e458d28701f1' in text
        assert "oldObject.metadata.annotations['"+PROTOCOL+"'] == 'disabled'" in text
        assert "object.metadata.annotations['"+PROTOCOL+"'] == 'shared-v1'" in text
        assert 'object.metadata.annotations.size() == oldObject.metadata.annotations.size()' in text
        assert 'object.metadata.annotations[k] == oldObject.metadata.annotations[k]' in text
        assert "!has(oldObject.spec.holderIdentity)" in text
        assert "!has(object.spec.holderIdentity)" in text


def test_owner_activation_preserves_executor_audit_annotations():
    from writer_fence import PROTOCOL
    old = {PROTOCOL: 'disabled', 'delivery.re8ch.com/release-id': 'seed', 'delivery.re8ch.com/artifact-digest': 'sha256:fixed'}
    def transition(new):
        return (old[PROTOCOL] == 'disabled' and new[PROTOCOL] == 'shared-v1' and len(new) == len(old)
                and all(k == PROTOCOL or (k in new and new[k] == old[k]) for k in old))
    assert transition({**old, PROTOCOL: 'shared-v1'})
    assert not transition({**old, PROTOCOL: 'shared-v1', 'delivery.re8ch.com/release-id': 'changed'})
    assert not transition({**old, PROTOCOL: 'shared-v1', 'extra': 'added'})
