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
            outcome='applied', profile=profile, objects=refs, readerDependencies=binding, acceptedDigest='v1',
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
    cert = live['certificate', 'workload-inputs-reader']
    cert['metadata'].update(resourceVersion='22', generation=1, annotations={
        'delivery.re8ch.com/artifact-digest': 'v1',
        'delivery.re8ch.com/release-id': 'platform-root-' + resources,
    })
    assert initial.contract(initial.READER_CERT)['spec']['authorization']['forceConflictObjects'] == [
        initial.READER_CERT_ID]
    cert['metadata']['managedFields'] = [{
        'manager': 're8ch-release/platform-root-initial-reader-storage', 'operation': 'Update',
        'fieldsV1': {'f:spec': {'f:dnsNames': {}}, 'f:metadata': {'f:annotations': {
            'f:delivery.re8ch.com/artifact-digest': {}, 'f:delivery.re8ch.com/release-id': {}}}}}]
    cert['status'] = {'conditions': [{'type': 'Ready', 'status': 'False', 'reason': 'DoesNotExist'}]}
    change = initial.READER_CERT
    desired = next(d for d in initial.objects(change) if d['kind'] == 'Certificate')
    with pytest.raises(FileNotFoundError):
        bind(seed)
    assert initial.reader_certificate_version(Fake(), desired)['resourceVersion'] == '22'
    cert['metadata']['managedFields'].append({
        'manager': 'other', 'operation': 'Apply', 'fieldsV1': {'f:spec': {'f:dnsNames': {}}}})
    with pytest.raises(ValueError, match='owner drift'):
        initial.reader_certificate_version(Fake(), desired)
    cert['metadata']['managedFields'].pop()
    existing = 'secret/workload-inputs-reader-tls'
    with pytest.raises(ValueError, match='already exists'):
        initial.reader_certificate_version(Fake(), desired)
    existing = ''
    cert['spec'] = desired['spec']
    cert['metadata']['annotations']['delivery.re8ch.com/artifact-digest'] = 'v2'
    with pytest.raises(ValueError, match='changed'):
        initial.reader_certificate_version(Fake(), desired)
    (tmp_path / change).mkdir()
    (tmp_path / change / 'receipt.json').write_text(json.dumps(dict(
        outcome='applied', profile=change, acceptedDigest='v2', objects=[
            dict(object=initial.READER_CERT_ID, uid=cert['metadata']['uid'])],
        contractDigest=initial.digest(initial.canonical(initial.contract(change))))))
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
