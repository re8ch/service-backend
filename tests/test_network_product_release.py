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
