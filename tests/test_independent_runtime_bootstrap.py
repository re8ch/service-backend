import contextlib
import copy
import http.server
import json
from pathlib import Path
import socketserver
import sys
import threading
import tempfile
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
import independent_runtime_bootstrap as runtime
import runtime_projection_metadata as metadata
import platform_root_initial as initial
from operation_materialize import state_configmap_name
from unified_bundle import digest, object_identity


def pom(name, *, persisted=True):
    meta = {'name': name, 'namespace': metadata.NAMESPACE,
            'labels': {runtime.OWNER_LABEL: runtime.INVENTORY}}
    if persisted:
        meta.update(uid='uid-' + name, resourceVersion='5')
    return {'apiVersion': 'meta.k8s.io/v1', 'kind': 'PartialObjectMetadata', 'metadata': meta}


@pytest.fixture
def api(tmp_path, monkeypatch):
    calls = []
    state = {'status': 200, 'kind': 'metadata', 'persisted': True}
    class Handler(http.server.BaseHTTPRequestHandler):
        def request(self):
            size = int(self.headers.get('Content-Length', '0'))
            payload = json.loads(self.rfile.read(size)) if size else None
            calls.append((self.command, self.path, dict(self.headers), payload))
            name = payload['metadata']['name'] if payload else self.path.split('?', 1)[0].rsplit('/', 1)[1]
            value = pom(name, persisted=state['persisted'])
            if state['kind'] == 'full':
                value = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': value['metadata'],
                         'data': {'fixture': 'not-real-material'}}
            value['metadata']['annotations'] = {'historical': 'not-retained'}
            value['metadata']['managedFields'] = [{'manager': 'not-retained'}]
            raw = json.dumps(value).encode()
            self.send_response(201 if self.command=='POST' and state['status']==200 else state['status'])
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        do_GET = request
        do_POST = request
        def log_message(self, *args):
            pass
    # macOS AF_UNIX has a short pathname limit; pytest's nested path is longer.
    directory = tempfile.TemporaryDirectory(prefix='ir-')
    path = Path(directory.name) / 'api.sock'
    server = socketserver.UnixStreamServer(str(path), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    @contextlib.contextmanager
    def fixed_proxy(target, method):
        assert target in {'/api/v1/namespaces/tenant-infrastructure/secrets/' + n for n in metadata.NAMES} | {'/api/v1/namespaces/tenant-infrastructure/secrets'}
        assert method in {'GET', 'POST'}
        yield path
    monkeypatch.setattr(metadata, 'proxy', fixed_proxy)
    try:
        yield state, calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        directory.cleanup()


def test_metadata_wire_get_and_apply_never_return_values(api):
    state, calls = api
    name = 'catalog-read-adapter-database'
    observed = metadata.request(name)
    assert set(observed) == {'name', 'namespace', 'uid', 'resourceVersion', 'labels'}
    desired = next(d for d in runtime.desired_objects(runtime.INVENTORY) if d['kind'] == 'Secret')
    metadata.request(name, desired=desired)
    assert [c[0] for c in calls] == ['GET', 'POST']
    assert all(c[2]['Accept'] == metadata.ACCEPT for c in calls)
    assert 'force' not in calls[1][1]
    assert calls[1][2]['Content-Type'] == 'application/json'
    assert not {'data', 'stringData'} & calls[1][3].keys()


def test_server_dry_run_does_not_require_a_persisted_uid(api):
    state, calls = api
    state['persisted'] = False
    desired = next(d for d in runtime.desired_objects(runtime.INVENTORY) if d['kind'] == 'Secret')
    metadata.request(desired['metadata']['name'], desired=desired, dry_run=True)
    assert 'dryRun=All' in calls[0][1]
    with pytest.raises(ValueError, match='identity differs'):
        metadata.request(desired['metadata']['name'])


@pytest.mark.parametrize('mode', ['full', '406'])
def test_metadata_has_no_response_fallback(api, mode):
    state, calls = api
    if mode == 'full':
        state['kind'] = 'full'
    else:
        state['status'] = 406
    with pytest.raises(ValueError):
        metadata.request('catalog-read-adapter-database')
    assert len(calls) == 1


def test_unknown_secret_or_value_payload_cannot_reach_transport(api):
    _, calls = api
    with pytest.raises(ValueError):
        metadata.request('github-enterprise-governance-app')
    desired = next(d for d in runtime.desired_objects(runtime.INVENTORY) if d['kind'] == 'Secret')
    desired['stringData'] = {'fixture': 'not-real-material'}
    with pytest.raises(ValueError):
        metadata.request(desired['metadata']['name'], desired=desired)
    assert calls == []


def test_projection_creation_conflict_is_not_an_upsert_or_retry(api):
    state, calls = api
    state['status'] = 409
    desired = next(d for d in runtime.desired_objects(runtime.INVENTORY) if d['kind'] == 'Secret')
    with pytest.raises(ValueError, match='409'):
        metadata.request(desired['metadata']['name'], desired=desired)
    assert len(calls) == 1 and calls[0][0] == 'POST'


def test_existing_native_projection_is_never_patched_and_retains_uid(api):
    _, calls = api
    item = next(d for d in runtime.desired_objects(runtime.INVENTORY) if d['kind'] == 'Secret')
    executor = initial.Executor()
    executor.initial_profile = runtime.INVENTORY
    executor.runtime_binding = {'dependencies': {}, 'existing': {object_identity(item): 'uid-' + item['metadata']['name']}}
    executor.apply([item], metadata.MANAGER, False)
    assert item['metadata']['uid'] == 'uid-' + item['metadata']['name']
    assert [c[0] for c in calls] == ['GET']


def test_object_appearing_after_plan_is_not_adopted_even_with_matching_labels(api):
    _, calls = api
    item = next(d for d in runtime.desired_objects(runtime.INVENTORY) if d['kind'] == 'Secret')
    executor = initial.Executor()
    executor.initial_profile = runtime.INVENTORY
    executor.runtime_binding = {'dependencies': {}, 'existing': {}}
    with pytest.raises(ValueError, match='appeared or changed'):
        executor.apply([item], metadata.MANAGER, False)
    assert [c[0] for c in calls] == ['GET']


def test_access_is_additive_and_never_uses_force():
    for profile in runtime.PROFILES:
        contract = initial.contract(profile)
        assert contract['spec']['authorization']['forceConflictObjects'] == []
        for item in runtime.desired_objects(profile):
            if item['kind'] == 'Role':
                assert item['rules'][0]['verbs'] == ['get', 'patch']
                assert '*' not in json.dumps(item['rules'])
                assert item['metadata']['name'] not in {'postgresql-provider-catalog-projection',
                                                       'postgresql-provider-catalog-broker-patch'}
            if item['kind'] == 'Secret':
                assert set(item) == {'apiVersion', 'kind', 'metadata', 'type'}
    inventory = initial.contract(runtime.INVENTORY)
    assert inventory['spec']['authorization']['fieldManager'] == metadata.MANAGER
    for item in runtime.desired_objects(runtime.PROJECTION):
        if item['kind'] == 'RoleBinding' and item['metadata']['name'].startswith('agent-runtime'):
            assert item['subjects'] == [{'kind': 'Group', 'apiGroup': 'rbac.authorization.k8s.io',
                                         'name': runtime.GROUP}]


def test_existing_authority_and_identity_cannot_be_silently_adopted():
    role = next(d for d in runtime.desired_objects(runtime.PROJECTION) if d['kind'] == 'Role')
    live = copy.deepcopy(role)
    live['metadata'].update(uid='original', resourceVersion='1')
    runtime.check_live(role, live, uid='original')
    with pytest.raises(ValueError, match='UID differs'):
        runtime.check_live(role, live, uid='replacement')
    live['rules'][0]['verbs'].append('list')
    with pytest.raises(ValueError):
        runtime.check_live(role, live)
    live = copy.deepcopy(role)
    live['metadata'].update(uid='original', resourceVersion='1')
    live['metadata']['labels'] = {}
    with pytest.raises(ValueError, match='ownership'):
        runtime.check_live(role, live)


def test_binding_rejects_existing_objects_without_an_accepted_receipt():
    class Existing:
        def command(self, argv, *args, **kwargs):
            kind, name = argv[2:4]
            if kind == 'ConfigMap':
                return SimpleNamespace(stdout='')
            if kind in {'Namespace', 'ServiceAccount'}:
                return SimpleNamespace(stdout=json.dumps({'kind': kind, 'metadata': {'name': name, 'uid': 'dependency'}}))
            item = copy.deepcopy(next(d for d in runtime.desired_objects(runtime.PROJECTION)
                                      if d['metadata']['name'] == name and d['kind'] == kind))
            item['metadata'].update(uid='preexisting', resourceVersion='5')
            return SimpleNamespace(stdout=json.dumps(item))
    with pytest.raises(ValueError, match='cannot adopt an existing'):
        runtime.binding(Existing(), runtime.PROJECTION)


def test_first_readback_rejects_replacement_of_the_uid_returned_by_apply(api):
    item = next(d for d in runtime.desired_objects(runtime.INVENTORY) if d['kind'] == 'Secret')
    expected = {object_identity(d): 'the-uid-returned-by-apply' for d in runtime.desired_objects(runtime.INVENTORY)}
    with pytest.raises(ValueError, match='UID differs'):
        runtime.readback(object(), runtime.INVENTORY, expected)


def test_accepted_projection_replay_is_metadata_only_and_has_no_writes(api, tmp_path, monkeypatch):
    _, calls = api
    profile = runtime.INVENTORY
    desired = runtime.desired_objects(profile)
    uids = {object_identity(d): ('uid-' + d['metadata']['name']) for d in desired}
    bundle = tmp_path / 'release.bundle'
    bundle.write_bytes(b'reviewed-fixture')
    artifact_digest = 'sha256:' + 'a' * 64
    dependencies = {'provider': 'fixed-provider-uid'}
    accepted = {'acceptedDigest': artifact_digest, 'appliedDigest': artifact_digest,
                'payloadDigest': digest(bundle.read_bytes()), 'clusterRef': 're8ch'}
    state = {'apiVersion': 'v1', 'kind': 'ConfigMap',
             'metadata': {'name': state_configmap_name('platform-root-' + profile), 'namespace': 'tenant-infrastructure'},
             'data': {'accepted-state.json': json.dumps(accepted),
                      'initial-runtime-identities.json': json.dumps(uids),
                      'initial-runtime-dependencies.json': json.dumps(dependencies)}}
    class Recorder(initial.Executor):
        def command(self, argv, *args, **kwargs):
            assert argv[0:2] == ['kubectl', 'get'], 'replay attempted a write'
            assert argv[2] != 'Secret', 'replay attempted a full Secret read'
            if argv[2] == 'configmap':
                return SimpleNamespace(stdout=json.dumps(state))
            item = copy.deepcopy(next(d for d in desired if d['metadata']['name'] == argv[3]))
            item['metadata'].update(uid=uids[object_identity(item)], resourceVersion='10')
            return SimpleNamespace(stdout=json.dumps(item))
    monkeypatch.setattr(initial, 'verified_source', lambda *a: None)
    monkeypatch.setattr(initial, 'prepare', lambda *a: {'planHash': 'reviewed',
        'runtimeBinding': {'dependencies': dependencies, 'existing': uids}})
    monkeypatch.setattr(initial, 'replay_state', lambda *a: (None, accepted, None))
    monkeypatch.setattr(initial, 'replay_decision', lambda *a: 'eligible')
    monkeypatch.setattr(initial, 'STATE_ROOT', tmp_path / 'state')
    result = initial.execute(profile, artifact_digest, 'source', '1', runtime.APPROVAL,
                             'audit://reviewed-window', tmp_path, 'reviewed', executor=Recorder())
    assert result['outcome'] == 'no-op'
    assert len(calls) == 2 and all(c[0] == 'GET' and c[2]['Accept'] == metadata.ACCEPT for c in calls)
    assert all(e.get('credentialMaterialReturned') is False for e in result['objects'] if '/Secret/' in e['object'])


def test_unknown_secret_cannot_fall_back_to_generic_executor():
    executor = initial.Executor()
    executor.initial_profile = runtime.INVENTORY
    executor.runtime_binding = {'existing': {}, 'dependencies': {}}
    unknown = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'unreviewed', 'namespace': metadata.NAMESPACE}}
    with pytest.raises(ValueError, match='unknown object'):
        executor.apply([unknown], metadata.MANAGER, True)
