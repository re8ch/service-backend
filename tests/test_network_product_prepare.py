import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / 'operations/delivery'))
import network_product as product
import prepare_network_product as prepare


def archive(entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as tar:
        for name, data in entries.items():
            member = tarfile.TarInfo(name); member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return out.getvalue()


@pytest.fixture
def assets(monkeypatch):
    bundle = json.dumps({'schemaVersion': 1, 'componentId': 'test'}).encode()
    catalog = json.dumps({'localOnly': False, 'taskImage': product.TASK, 'components': [{'componentId': 'test', 'bundleUrl': 'https://github.com/pillars-infra/network-gitops/releases/download/' + product.RELEASE + '/test.bundle.json', 'bundleSha256': 'sha256:' + product.sha(bundle)}]}).encode()
    data = {'pillars-installer-linux-amd64.tar.gz': archive({'pillars-installer': b'native fixture', 'LICENSE': b'license'}),
            'profiles/lock.json': catalog, 'test.bundle.json': bundle,
            'profiles.tar.gz': archive({'profiles/lock.json': catalog, 'profiles/test.bundle.json': bundle}),
            'release.json': json.dumps({'release': product.RELEASE, 'sourceCommit': product.SOURCE, 'installerImage': product.INSTALLER, 'taskImage': product.TASK}).encode()}
    sums = ''.join(product.sha(value) + '  ' + name + '\n' for name, value in data.items()).encode()
    monkeypatch.setattr(product, 'MANIFEST_SHA', product.sha(sums)); data['SHA256SUMS'] = sums
    return data


def test_prepare_materializes_verified_readonly_native_and_complete_catalog(tmp_path, assets):
    root = tmp_path / 'native'
    result = prepare.prepare(root, 'amd64', assets.__getitem__)
    assert result['bundleCount'] == 1
    assert (root / 'pillars-installer').stat().st_mode & 0o777 == 0o555
    assert (root / 'profiles/test.bundle.json').read_bytes() == assets['test.bundle.json']
    assert (root / 'bundle-cache' / (product.sha(assets['test.bundle.json']) + '.bundle.json')).read_bytes() == assets['test.bundle.json']
    assert product.verified_release(root, root, 'amd64') == result['catalogSHA256']
    with pytest.raises(ValueError, match='already exist'):
        prepare.prepare(root, 'amd64', assets.__getitem__)


@pytest.mark.parametrize('name', ['SHA256SUMS', 'profiles.tar.gz', 'pillars-installer-linux-amd64.tar.gz', 'release.json'])
def test_tampering_leaves_no_prepared_destination(tmp_path, assets, name):
    assets[name] += b'modified'
    with pytest.raises(ValueError):
        prepare.prepare(tmp_path / 'native', 'amd64', assets.__getitem__)
    assert not (tmp_path / 'native').exists()


def test_manifest_paths_cannot_escape_destination(assets, monkeypatch):
    bad = b'0' * 64 + b'  ../outside\n'
    monkeypatch.setattr(product, 'MANIFEST_SHA', product.sha(bad))
    with pytest.raises(ValueError, match='manifest entry'):
        prepare.manifest_entries(bad)


def test_adoption_program_is_prepared_only_when_reviewed_manifest_publishes_it(tmp_path, assets, monkeypatch):
    data = archive({'pillars-adoption': b'explicit adoption native fixture', 'LICENSE': b'license'})
    assets['pillars-adoption-linux-amd64.tar.gz'] = data
    sums = assets['SHA256SUMS'] + (product.sha(data) + '  pillars-adoption-linux-amd64.tar.gz\n').encode()
    assets['SHA256SUMS'] = sums
    monkeypatch.setattr(product, 'MANIFEST_SHA', product.sha(sums))
    root = tmp_path / 'native'
    result = prepare.prepare(root, 'amd64', assets.__getitem__)
    assert result['adoptionAssetAvailable'] is True
    assert product.verified_adoption_binary(root, root, 'amd64') == root / 'pillars-adoption'
    assert (root / 'pillars-adoption').stat().st_mode & 0o777 == 0o555


def test_missing_adoption_asset_has_no_ordinary_installer_fallback(tmp_path, assets):
    root = tmp_path / 'native'
    result = prepare.prepare(root, 'amd64', assets.__getitem__)
    assert result['adoptionAssetAvailable'] is False
    with pytest.raises(ValueError, match='no installer fallback'):
        product.verified_adoption_binary(root, root, 'amd64')


def test_explicit_adoption_dispatches_reconcile_and_never_installer_install(tmp_path, assets, monkeypatch):
    from types import SimpleNamespace
    data = archive({'pillars-adoption': b'adoption fixture', 'LICENSE': b'license'})
    assets['pillars-adoption-linux-amd64.tar.gz'] = data
    sums = assets['SHA256SUMS'] + (product.sha(data) + '  pillars-adoption-linux-amd64.tar.gz\n').encode()
    assets['SHA256SUMS'] = sums
    monkeypatch.setattr(product, 'MANIFEST_SHA', product.sha(sums))
    root = tmp_path / 'native'; prepare.prepare(root, 'amd64', assets.__getitem__)
    config = tmp_path / 'config.json'; config.write_text(json.dumps({'profile': 'legacy-adoption'}))
    monkeypatch.setattr(product, 'project_kubeconfig', lambda *a: b'no actual credential in routing fixture')
    calls = []
    monkeypatch.setattr(product.subprocess, 'run', lambda command, **kw: calls.append(command) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(sys, 'argv', ['network_product.py', 'reconcile', '--release-dir', str(root), '--installation-dir', str(root), '--config', str(config), '--state-dir', str(tmp_path / 'state'), '--receipt', str(tmp_path / 'receipt.json'), '--kubeconfig', str(tmp_path / 'unused'), '--arch', 'amd64', '--approve', '--expect-digest', 'a' * 64])
    with pytest.raises(SystemExit) as exit:
        product.main()
    assert exit.value.code == 0
    assert calls[0][:2] == [str(root / 'pillars-adoption'), 'reconcile']
    assert calls[0][-3:] == ['--approve', '--expect-digest', 'a' * 64]
    assert all('pillars-installer' not in x and x != 'install' for x in calls[0])


def test_customer_dispatches_ordinary_native_installer_without_adoption_asset(tmp_path, assets, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / 'native'; prepare.prepare(root, 'amd64', assets.__getitem__)
    config = tmp_path / 'customer.json'; config.write_text(json.dumps({'profile': 'customer', 'customer': {'targetUID': 'explicit-customer-target'}}))
    monkeypatch.setattr(product, 'project_kubeconfig', lambda *a: b'caller identity fixture')
    monkeypatch.setattr(product, 'verified_adoption_binary', lambda *a: pytest.fail('customer must not select adoption'))
    calls = []
    monkeypatch.setattr(product.subprocess, 'run', lambda command, **kw: calls.append(command) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(sys, 'argv', ['network_product.py', 'reconcile', '--release-dir', str(root), '--installation-dir', str(root), '--config', str(config), '--state-dir', str(tmp_path / 'state'), '--receipt', str(tmp_path / 'receipt.json'), '--kubeconfig', str(tmp_path / 'unused'), '--arch', 'amd64', '--approve', '--expect-digest', 'a' * 64])
    with pytest.raises(SystemExit) as exit:
        product.main()
    assert exit.value.code == 0
    assert calls[0][:2] == [str(root / 'pillars-installer'), 'install']
    assert calls[0][-3:] == ['--approve', '--expect-digest', 'a' * 64]
