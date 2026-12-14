import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/cloud-platform'))
import network_customer_release as release


def test_record_controls_progression(monkeypatch):
    encode = lambda x: json.dumps(x, sort_keys=True).encode()
    digest = lambda b: 'sha256:' + hashlib.sha256(b).hexdigest()
    recipes = [{'step': i} for i in range(6)]
    hashes = [digest(encode(r)) for r in recipes]
    monkeypatch.setattr(release, 'BASE', hashes[0])

    def generation(i):
        catalog = encode({'recipeSha256': hashes[i]})
        cfg = {'customer': {'recipeSha256': hashes[i], 'catalogSha256': digest(catalog)}}
        return {'config.json': encode(cfg), 'recipe.json': encode(recipes[i]), 'catalog.json': catalog}

    def verify(cfg, recipe, catalog, record):
        if not record['approved']:
            raise ValueError('not applied')

    def advance(cfg, recipe, *args):
        i = recipe['step']
        assert args[-2:] == ((b'manifest', None) if i < 2 else (b'api', 'verify'))
        return ['policy-only', 'image-only', 'policy-only', 'api-image', 'installation-verifier'][i], generation(i + 1)

    supplier = SimpleNamespace(encode=encode, digest=digest, verify_record=verify,
                               successor=advance, prepare=None, stage=advance)

    def select(sha, applied=True):
        record = {'data': {'installation.json': encode({'recipeSha256': sha})}, 'approved': applied}
        return release.select(supplier, json.loads(generation(0)['config.json']), recipes[0],
                              generation(0)['catalog.json'], record, b'manifest', b'api', 'verify')

    for step, successor in enumerate([1, 2, 3, 4, 5, 5]):
        assert select(hashes[step]) == generation(successor)
        with pytest.raises(ValueError, match='not applied'):
            select(hashes[step], False)
    with pytest.raises(ValueError, match='outside'):
        select('unknown')


def test_private_installation_receipt():
    payload = json.dumps({'targetUID': 'lab', 'runtimeReceipt': {'outcome': 'applied'}}, indent=2)
    response = {'exitCode': 0, 'stdout': 'pillars-installer\nlab\nrecord\n' + payload}

    def read(argv):
        assert argv[:6] == ['get', 'configmap', 'pillars-network-installation', '-n', 'kube-system', '-o']
        assert argv[6].endswith(r'{.data.installation\.json}')
        return response

    service = SimpleNamespace(_kubectl=read)
    record = release.installation_record(service)
    assert record['metadata']['uid'] == 'record'
    assert record['data'] == {'installation.json': payload}
    for bad in ('[REDACTED]', 'other\nlab\nrecord\n' + payload,
                'pillars-installer\nwrong\nrecord\n' + payload,
                'pillars-installer\nlab\nrecord\nnull'):
        with pytest.raises(ValueError):
            release.installation_record(SimpleNamespace(_kubectl=lambda _: dict(response, stdout=bad)))
    for change in [{'exitCode': 1}, {'truncated': True}]:
        with pytest.raises(ValueError):
            release.installation_record(SimpleNamespace(_kubectl=lambda _: response | change))
