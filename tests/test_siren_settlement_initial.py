import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
import platform_root_initial as initial


def test_signed_siren_installer_is_one_shot():
    profile = initial.SIREN_SETTLEMENT
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5793'
    resources = {d['kind']: d for d in initial.objects(profile) if not d['metadata']['name'].startswith('ssa-state-')}
    assert set(resources) == {'Job', 'ConfigMap', 'PersistentVolumeClaim'}
    claim = resources['PersistentVolumeClaim']
    assert claim['spec']['accessModes'] == ['ReadWriteOnce']
    config = resources['ConfigMap']
    assert config['immutable']
    assert 'unexpected Siren migration target' in config['data']['install.sql']
    job = resources['Job']['spec']
    assert job['backoffLimit'] == 0
    spec = job['template']['spec']
    assert spec['serviceAccountName'] == 'supabase-billing-schema-migrator'
    assert not spec['automountServiceAccountToken'] and spec['restartPolicy'] == 'Never'
    script = spec['containers'][0]['args'][0]
    assert script.index('pg_restore') < script.index('sha256sum -c') < script.index("'rollback'") < script.index('verify.sql')
    locks = initial.ROOT / 'contracts/releases/platform-root' / (profile + '.yaml')
    assert initial.contract(profile) == yaml.safe_load(locks.read_text())


def test_siren_rejects_replaced_installation_target():
    executor = SimpleNamespace(command=lambda _: SimpleNamespace(stdout=json.dumps({'metadata': {'uid': 'replacement'}})))
    with pytest.raises(ValueError, match='target has changed'):
        initial.siren_settlement_dependencies(executor)
