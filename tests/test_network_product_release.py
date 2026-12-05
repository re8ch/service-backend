import importlib.util
import io
import json
from pathlib import Path
import tarfile
import pytest

SPEC = importlib.util.spec_from_file_location('network_product_delivery', Path(__file__).parents[1] / 'operations/delivery/network_product.py')
product = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(product)


@pytest.fixture
def verified_tuple(tmp_path, monkeypatch):
    binary = b'synthetic native binary for hash-bound fixture'
    archive = tmp_path / 'pillars-installer-linux-arm64.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        member = tarfile.TarInfo('pillars-installer'); member.size = len(binary)
        tar.addfile(member, io.BytesIO(binary))
    (tmp_path / 'pillars-installer').write_bytes(binary)
    (tmp_path / 'profiles').mkdir()
    (tmp_path / 'profiles/lock.json').write_text(json.dumps({'localOnly': False, 'taskImage': product.TASK, 'components': []}))
    (tmp_path / 'release.json').write_text(json.dumps({'release': product.RELEASE, 'sourceCommit': product.SOURCE, 'installerImage': product.INSTALLER, 'taskImage': product.TASK}))
    sums = ''.join(product.sha((tmp_path / n).read_bytes()) + '  ' + n + '\n' for n in ['release.json', archive.name, 'profiles/lock.json'])
    (tmp_path / 'SHA256SUMS').write_text(sums)
    monkeypatch.setattr(product, 'MANIFEST_SHA', product.sha(sums.encode()))
    def forbidden(*args, **kwargs):
        raise AssertionError('runtime trust verification must not invoke gh or another process')
    monkeypatch.setattr(product.subprocess, 'run', forbidden)
    return tmp_path


def test_reviewed_hash_chain_requires_no_github_account_or_subprocess(verified_tuple):
    assert product.verified_release(verified_tuple, verified_tuple, 'arm64') == product.sha((verified_tuple / 'profiles/lock.json').read_bytes())


@pytest.mark.parametrize('name', ['SHA256SUMS', 'release.json', 'pillars-installer-linux-arm64.tar.gz', 'pillars-installer', 'profiles/lock.json'])
def test_mutated_release_native_or_catalog_never_executes(verified_tuple, name):
    with (verified_tuple / name).open('ab') as file:
        file.write(b'\nmodified')
    with pytest.raises((ValueError, json.JSONDecodeError)):
        product.verified_release(verified_tuple, verified_tuple, 'arm64')


def test_file_identity_projection_keeps_current_context_endpoint_and_bytes(tmp_path):
    import base64
    import yaml
    (tmp_path / 'ca.pem').write_bytes(b'synthetic CA')
    (tmp_path / 'cert.pem').write_bytes(b'synthetic cert')
    (tmp_path / 'key.pem').write_bytes(b'synthetic key')
    config = {'current-context': 'caller', 'contexts': [{'name': 'caller', 'context': {'cluster': 'cluster', 'user': 'user', 'namespace': 'caller-ns'}}], 'clusters': [{'name': 'cluster', 'cluster': {'server': 'https://caller.invalid:6443', 'certificate-authority': 'ca.pem'}}], 'users': [{'name': 'user', 'user': {'client-certificate': 'cert.pem', 'client-key': 'key.pem'}}]}
    file = tmp_path / 'kubeconfig';file.write_text(yaml.safe_dump(config))
    value = json.loads(product.project_kubeconfig(file))
    assert value['current-context'] == 'caller'
    assert value['contexts'] == config['contexts']
    assert value['clusters'][0]['cluster']['server'] == 'https://caller.invalid:6443'
    assert base64.b64decode(value['users'][0]['user']['client-key-data']) == b'synthetic key'
    (tmp_path / 'token').write_text('synthetic existing identity\n')
    config['users'][0]['user'] = {'tokenFile': 'token'};file.write_text(yaml.safe_dump(config))
    assert json.loads(product.project_kubeconfig(file))['users'][0]['user'] == {'token': 'synthetic existing identity'}


@pytest.mark.parametrize('user,server', [({'exec': {'command': 'must-not-run'}}, 'https://caller.invalid'), ({'auth-provider': {'name': 'must-not-run'}}, 'https://caller.invalid'), ({'token': 'synthetic'}, 'http://127.0.0.1:1234')])
def test_plugins_or_http_relay_never_downgrade_or_override(tmp_path, user, server):
    file = tmp_path / 'kubeconfig'
    file.write_text(json.dumps({'current-context': 'c', 'contexts': [{'name': 'c', 'context': {'cluster': 'c', 'user': 'u'}}], 'clusters': [{'name': 'c', 'cluster': {'server': server, 'certificate-authority-data': 'c3ludGhldGlj'}}], 'users': [{'name': 'u', 'user': user}]}))
    with pytest.raises(ValueError):
        product.project_kubeconfig(file, 'https://must-not-fallback.invalid')
