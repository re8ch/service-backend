import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
import platform_root_initial as initial


def test_reader_requires_original_bound_fixture_and_completed_job(tmp_path, monkeypatch):
    monkeypatch.setattr(initial, 'STATE_ROOT', tmp_path)
    live = {}
    existing = ''
    ready = {'conditions': [{'type': 'Ready', 'status': 'True'}]}
    storage = dict(metadata={'uid': 'sc'}, reclaimPolicy='Retain', provisioner='rook-ceph.cephfs.csi.ceph.com')
    live['storageclass', 'cephfs-r640'] = storage
    live['clusterissuer', 're8ch-service-dns01'] = dict(metadata={'uid': 'issuer'}, status=ready)

    class Fake:
        def command(self, args):
            key = (args[2].lower(), args[3])
            return SimpleNamespace(stdout=existing if key[0] == 'secret' else json.dumps(live[key]))

    def bind(profile):
        return initial.reader_dependencies(Fake(), profile)

    def install(profile):
        refs = []
        binding = bind(profile)
        for obj in initial.objects(profile):
            uid = initial.object_identity(obj)
            obj['metadata']['uid'] = uid
            live[obj['kind'].lower(), obj['metadata']['name']] = obj
            refs.append(dict(object=uid, uid=uid))
        (tmp_path / profile).mkdir()
        (tmp_path / profile / 'receipt.json').write_text(json.dumps(dict(
            outcome='applied', profile=profile, objects=refs, readerDependencies=binding,
            contractDigest=initial.digest(initial.canonical(initial.contract(profile))))))

    resources, seed, runtime = initial.READER_PROFILES
    existing = 'secret/workload-inputs-reader-tls'
    with pytest.raises(ValueError, match='TLS target'):
        bind(resources)
    existing = ''
    storage['reclaimPolicy'] = 'Delete'
    with pytest.raises(ValueError, match='retained'):
        bind(resources)
    storage['reclaimPolicy'] = 'Retain'
    install(resources)
    with pytest.raises(ValueError, match='not ready'):
        bind(seed)
    pvc = live['persistentvolumeclaim', 'workload-inputs-fixture']
    pvc['status'] = {'phase': 'Bound'}
    live['certificate', 'workload-inputs-reader']['status'] = ready
    install(seed)
    with pytest.raises(ValueError, match='not complete'):
        bind(runtime)
    live['job', 'workload-inputs-fixture-v1']['status'] = {'conditions': [{'type': 'Complete', 'status': 'True'}]}
    assert seed in bind(runtime)
    pvc['metadata']['uid'] = 'replacement'
    with pytest.raises(ValueError, match='replaced'):
        bind(runtime)


def test_reader_dns_only_adds_validation_cname_to_suspended_baseline():
    desired = next(d for d in initial.objects(initial.READER_DNS)
                   if initial.object_identity(d) == initial.READER_DNS_ID)
    assert initial.contract(initial.READER_DNS)['spec']['authorization']['forceConflictObjects'] == [
        initial.READER_DNS_ID]
    live = json.loads(json.dumps(desired))
    live['metadata'].update(uid='first', resourceVersion='32')
    state = {'suspended': True}

    class Fake:
        reader_dns_uid = 'first'

        def command(self, args):
            record = live if args[3] == 'public-edge-manager-records' else {
                'data': {'accepted-state.json': json.dumps(state)}}
            return SimpleNamespace(stdout=json.dumps(record))

    def version():
        return initial.reader_dns_version(Fake(), desired)

    assert version() == {'uid': 'first', 'resourceVersion': '32'}
    previous = json.loads(live['data']['records.json'])
    previous['externalRecords'].pop('_acme-challenge.workload-inputs-reader.service.re8ch.com.')
    live['data']['records.json'] = json.dumps(previous, sort_keys=True, separators=(',', ':'))
    assert version()['uid'] == 'first'
    state['suspended'] = False
    with pytest.raises(ValueError, match='suspended'):
        version()
    state['suspended'] = True
    live['metadata']['uid'] = 'other'
    with pytest.raises(ValueError, match='replaced'):
        version()
    live['metadata']['uid'] = 'first'
    live['data']['records.json'] = '{}'
    with pytest.raises(ValueError, match='drift'):
        version()
