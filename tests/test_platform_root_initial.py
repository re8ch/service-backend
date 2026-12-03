import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
import platform_root_initial as initial
import platform_root_bootstrap as root
from unified_bundle import validate_schema


@pytest.mark.parametrize('profile', initial.PROFILES)
def test_fixed_initial_profile_roundtrip(profile, tmp_path):
    metadata = root.compile_profile(profile, tmp_path)
    contract = initial.validate_bundle(profile, tmp_path/'release.bundle', tmp_path/'bundle-metadata.json')
    validate_schema(contract, 'release-contract.schema.json')
    assert contract['spec']['authorization']['requireExisting'] is False
    assert contract['spec']['authorization']['allowClusterScoped'] is False
    assert contract['spec']['lifecycle']['prune'] is False
    assert metadata['payloadDigest'].startswith('sha256:')
    assert profile not in root.PROFILES


def test_reject_arbitrary_profile():
    with pytest.raises(ValueError):
        initial.objects('../other')


def test_initial_source_tamper_fails_before_mutation(tmp_path):
    profile = 'initial-projection-consumer'
    initial.compile_profile(profile, tmp_path)
    metadata = tmp_path/'bundle-metadata.json'
    value = json.loads(metadata.read_text())
    value['payloadDigest'] = 'sha256:'+'0'*64
    metadata.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='metadata differs'):
        initial.validate_bundle(profile, tmp_path/'release.bundle', metadata)


def test_owner_and_cluster_are_exact():
    identity = {'username': 'system:admin', 'extra': {'authentication.kubernetes.io/credential-id': [initial.OWNER_CREDENTIAL]}}
    binding = json.loads((ROOT/'platform/cloud-platform/cluster-bindings.json').read_text())['clusters']['re8ch']
    class Fake:
        def command(self, argv, *args):
            return SimpleNamespace(stdout=json.dumps({'status': {'userInfo': identity}} if 'create' in argv
                                                      else {'metadata': {'uid': binding['apiServiceRef']['uid']}}))
    assert initial.owner_target(Fake())['clusterRef'] == 're8ch'
    identity['extra']['authentication.kubernetes.io/credential-id'] = ['other']
    with pytest.raises(ValueError, match='exact reviewed native owner'):
        initial.owner_target(Fake())


def test_wrong_plan_never_creates_local_operation(monkeypatch, tmp_path):
    monkeypatch.setattr(initial, 'verified_source', lambda *args: None)
    monkeypatch.setattr(initial, 'prepare', lambda *args: {'planHash': 'sha256:expected'})
    monkeypatch.setattr(initial, 'STATE_ROOT', tmp_path/'state')
    with pytest.raises(ValueError, match='exact reviewed current plan'):
        initial.execute('initial-journal-install', 'digest', 'revision', '1', 'approval', 'ownership', tmp_path,
                        'sha256:wrong', executor=object())
    assert not (tmp_path/'state').exists()


def test_unknown_inflight_refuses_blind_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(initial, 'verified_source', lambda *args: None)
    monkeypatch.setattr(initial, 'prepare', lambda *args: {'planHash': 'sha256:expected'})
    monkeypatch.setattr(initial, 'STATE_ROOT', tmp_path)
    state = tmp_path/'initial-journal-install'
    state.mkdir()
    (state/'in-flight.json').write_text('{}')
    with pytest.raises(ValueError, match='do not retry'):
        initial.execute('initial-journal-install', 'digest', 'revision', '1', 'approval', 'ownership', tmp_path,
                        'sha256:expected', executor=object())


def test_native_entry_uses_only_fixed_digest_pull_and_workflow_cannot_execute():
    source = (ROOT/'operations/releases/platform_root_initial.py').read_text()
    assert "parser.error('native plan/apply accepts only a fixed digest pull" in source
    assert "REGISTRY+args.profile+'@'+args.digest" in source
    workflow = (ROOT/'.github/workflows/platform-root-bootstrap.yml').read_text()
    assert "!startsWith(inputs.profile, 'initial-')" in workflow


def test_readback_rejects_authority_widening_and_missing_fields():
    docs = initial.objects('initial-projection-consumer')
    live = {d['kind']: copy.deepcopy(d) for d in docs}
    for doc in live.values():
        doc['metadata']['uid'] = 'fixed-object-uid'
    class Fake:
        def command(self, argv):
            return SimpleNamespace(stdout=json.dumps(live[argv[2]]))
    assert len(initial.readback(Fake(), 'initial-projection-consumer')) == 4
    live['Role']['rules'][0]['verbs'].append('list')
    with pytest.raises(ValueError):
        initial.readback(Fake(), 'initial-projection-consumer')


def test_cli_creates_fixed_pull_output_before_transport(monkeypatch, tmp_path, capsys):
    calls = []
    def run(argv, **kwargs):
        assert argv[:3] == ['gitops', 'artifact', 'pull']
        assert argv[3] == initial.REGISTRY+'initial-journal-install@sha256:'+'a'*64
        assert Path(argv[-1]).is_dir()
        calls.append(argv)
    monkeypatch.setattr(initial.subprocess, 'run', run)
    monkeypatch.setattr(initial, 'execute', lambda *args: {'outcome':'planned'})
    monkeypatch.setattr(sys, 'argv', ['initial', 'plan','--profile','initial-journal-install','--digest','sha256:'+'a'*64])
    initial.main()
    assert len(calls) == 1
    assert json.loads(capsys.readouterr().out)['outcome'] == 'planned'
