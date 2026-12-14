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
    data = {'profiles/lock.json': catalog, 'test.bundle.json': bundle,
            'profiles.tar.gz': archive({'profiles/lock.json': catalog, 'profiles/test.bundle.json': bundle})}
    for program in product.NATIVE_PROGRAMS:
        data[program + '-linux-amd64.tar.gz'] = archive({program: ('native ' + program + ' fixture').encode(), 'LICENSE': b'license'})
    metadata = {'release': product.RELEASE, 'sourceCommit': product.SOURCE, 'installerImage': product.INSTALLER, 'taskImage': product.TASK,
                'adoptionProfile': 'legacy-adoption', 'customerProfile': 'customer',
                'nativeAssets': [{'program': program, 'os': 'linux', 'architecture': 'amd64', 'asset': program + '-linux-amd64.tar.gz',
                                  'sha256': product.sha(data[program + '-linux-amd64.tar.gz'])} for program in product.NATIVE_PROGRAMS]}
    data['release.json'] = json.dumps(metadata).encode()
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


def test_all_three_reviewed_programs_are_prepared_readonly(tmp_path, assets):
    root = tmp_path / 'native'
    result = prepare.prepare(root, 'amd64', assets.__getitem__)
    assert result['adoptionAssetAvailable'] is True and result['taskAssetAvailable'] is True
    assert set(result['nativePrograms']) == set(product.NATIVE_PROGRAMS)
    for program in product.NATIVE_PROGRAMS:
        assert product.verified_native_binary(root, root, 'amd64', program) == root / program
        assert (root / program).stat().st_mode & 0o777 == 0o555


@pytest.mark.parametrize('program', product.NATIVE_PROGRAMS)
def test_missing_reviewed_program_has_no_fallback_or_partial_install(tmp_path, assets, monkeypatch, program):
    del assets[program + '-linux-amd64.tar.gz']
    sums = ''.join(product.sha(value) + '  ' + name + '\n' for name, value in assets.items() if name != 'SHA256SUMS').encode()
    assets['SHA256SUMS'] = sums; monkeypatch.setattr(product, 'MANIFEST_SHA', product.sha(sums))
    with pytest.raises(ValueError, match='missing'):
        prepare.prepare(tmp_path / 'native', 'amd64', assets.__getitem__)
    assert not (tmp_path / 'native').exists()


def test_explicit_adoption_dispatches_reconcile_and_never_installer_install(tmp_path, assets, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / 'native'; prepare.prepare(root, 'amd64', assets.__getitem__)
    config = tmp_path / 'config.json'; config.write_text(json.dumps({'profile': 'legacy-adoption'}))
    monkeypatch.setattr(product, 'project_kubeconfig', lambda *a: b'no actual credential in routing fixture')
    calls = []; environments = []
    def execute(command, **kw):
        calls.append(command); environments.append(kw['env']); return SimpleNamespace(returncode=0)
    monkeypatch.setattr(product.subprocess, 'run', execute)
    monkeypatch.setattr(sys, 'argv', ['network_product.py', 'reconcile', '--release-dir', str(root), '--installation-dir', str(root), '--config', str(config), '--state-dir', str(tmp_path / 'state'), '--receipt', str(tmp_path / 'receipt.json'), '--kubeconfig', str(tmp_path / 'unused'), '--arch', 'amd64', '--approve', '--expect-digest', 'a' * 64])
    with pytest.raises(SystemExit) as exit:
        product.main()
    assert exit.value.code == 0
    assert calls[0][:2] == [str(root / 'pillars-adoption'), 'reconcile']
    assert calls[0][-3:] == ['--approve', '--expect-digest', 'a' * 64]
    assert environments[0]['PILLARS_BUNDLE_CACHE_DIR'] == str(root / 'bundle-cache')
    assert all('pillars-installer' not in x and x != 'install' for x in calls[0])


def test_customer_dispatches_ordinary_installer_not_separate_adoption_program(tmp_path, assets, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / 'native'; prepare.prepare(root, 'amd64', assets.__getitem__)
    config = tmp_path / 'customer.json'; config.write_text(json.dumps({'profile': 'customer', 'customer': {'targetUID': 'explicit-customer-target'}}))
    monkeypatch.setattr(product, 'project_kubeconfig', lambda *a: b'caller identity fixture')
    monkeypatch.setattr(product, 'verified_adoption_binary', lambda *a: pytest.fail('customer must not select adoption'))
    calls = []; environments = []
    def execute(command, **kw):
        calls.append(command); environments.append(kw['env']); return SimpleNamespace(returncode=0)
    monkeypatch.setattr(product.subprocess, 'run', execute)
    monkeypatch.setattr(sys, 'argv', ['network_product.py', 'reconcile', '--release-dir', str(root), '--installation-dir', str(root), '--config', str(config), '--state-dir', str(tmp_path / 'state'), '--receipt', str(tmp_path / 'receipt.json'), '--kubeconfig', str(tmp_path / 'unused'), '--arch', 'amd64', '--approve', '--expect-digest', 'a' * 64])
    with pytest.raises(SystemExit) as exit:
        product.main()
    assert exit.value.code == 0
    assert calls[0][:2] == [str(root / 'pillars-installer'), 'install']
    assert calls[0][-3:] == ['--approve', '--expect-digest', 'a' * 64]
    assert environments[0]['PILLARS_BUNDLE_CACHE_DIR'] == str(root / 'bundle-cache')


@pytest.mark.parametrize('program', product.NATIVE_PROGRAMS)
def test_native_metadata_must_match_the_manifest_for_each_program(tmp_path, assets, monkeypatch, program):
    metadata = json.loads(assets['release.json'])
    next(x for x in metadata['nativeAssets'] if x['program'] == program)['sha256'] = '0' * 64
    assets['release.json'] = json.dumps(metadata).encode()
    sums = ''.join(product.sha(value) + '  ' + name + '\n' for name, value in assets.items() if name != 'SHA256SUMS').encode()
    assets['SHA256SUMS'] = sums; monkeypatch.setattr(product, 'MANIFEST_SHA', product.sha(sums))
    with pytest.raises(ValueError, match='declaration'):
        prepare.prepare(tmp_path / 'native', 'amd64', assets.__getitem__)
    assert not (tmp_path / 'native').exists()


@pytest.mark.parametrize('phase', ['start', 'status'])
def test_async_native_contract_uses_stdin_and_readonly_status(tmp_path, assets, monkeypatch, phase):
    from types import SimpleNamespace
    root = tmp_path / 'native'; prepare.prepare(root, 'amd64', assets.__getitem__)
    state = tmp_path / 'state'; state.mkdir(mode=0o700)
    config = tmp_path / 'customer.json'; config.write_text(json.dumps({'profile': 'customer'}))
    ref = 'aa967024-33e2-4b85-a580-c797a5796085'
    credentials = b'synthetic existing caller identity'
    calls = []
    def project(*args):
        assert phase == 'start'; return credentials
    monkeypatch.setattr(product, 'project_kubeconfig', project)
    def native(command, **kwargs):
        calls.append(command)
        assert command[1] == ('install-start' if phase == 'start' else 'job-status')
        assert '--kubeconfig' not in command and '--receipt' not in command
        if phase == 'start':
            assert kwargs['input'] == credentials and '--credential-stdin' in command
            assert command[command.index('--timeout') + 1] == '1800'
        else:
            assert 'input' not in kwargs and '--config' not in command
        return SimpleNamespace(returncode=0, stdout=json.dumps({'jobRef': ref, 'status': 'submitted'}).encode())
    monkeypatch.setattr(product.subprocess, 'run', native)
    args = ['network_product.py', phase, '--release-dir', str(root), '--installation-dir', str(root), '--state-dir', str(state), '--receipt', str(tmp_path / 'reply.json'), '--arch', 'amd64']
    args += (['--request-id', ref, '--approve', '--expect-digest', 'a' * 64, '--config', str(config), '--kubeconfig', str(tmp_path / 'caller')] if phase == 'start' else ['--job-ref', ref])
    monkeypatch.setattr(sys, 'argv', args)
    with pytest.raises(SystemExit) as result:
        product.main()
    assert result.value.code == 0 and len(calls) == 1
    assert list(state.iterdir()) == []  # The adapter creates no jobs, credentials or queue.
    assert json.loads((tmp_path / 'reply.json').read_text())['jobRef'] == ref
