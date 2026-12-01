import hashlib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / 'operations/supabase-identity/agent-session-bootstrap.yaml'


def test_bootstrap_migration_preserves_reviewed_owner_sql_and_fixed_identity_target():
    cm, job = list(yaml.safe_load_all(PATH.read_text()))
    assert [cm['kind'], job['kind']] == ['ConfigMap', 'Job']
    assert cm['immutable'] is True
    for item in (cm, job):
        assert item['metadata']['namespace'] == 'supabase-identity'
        assert item['metadata']['annotations']['delivery.re8ch.com/source-ref'].endswith(
            '/2d3275a892b4c413aa16f3941e556e2687b7e5da')
    assert cm['metadata']['name'] == job['metadata']['name']
    fingerprints = {
        'auth-owner.sql': '994017cee78e514f27e2c76123acfa4142195953',
        'identity-owner.sql': '3ac709be913e1525e2e1cbde03773b810fab8149',
    }
    for name, expected in fingerprints.items():
        content = cm['data'][name].encode()
        assert hashlib.sha1(f'blob {len(content)}\0'.encode() + content).hexdigest() == expected
    digest = hashlib.sha256(''.join(cm['data'][name] for name in
                                    ('auth-owner.sql', 'identity-owner.sql', 'readback.sql')).encode()).hexdigest()
    assert cm['metadata']['annotations']['delivery.re8ch.com/sql-sha256'] == digest
    assert cm['metadata']['name'].endswith(digest[:10])
    spec = job['spec']
    assert spec['backoffLimit'] == 0
    assert spec['activeDeadlineSeconds'] == 180
    pod = spec['template']['spec']
    assert pod['automountServiceAccountToken'] is False
    assert pod['restartPolicy'] == 'Never'
    auth = pod['initContainers'][0]
    identity = pod['containers'][0]
    assert '@sha256:' in auth['image'] and auth['image'] == identity['image']
    assert auth['env'] == [{'name': 'GOTRUE_DB_DATABASE_URL', 'valueFrom': {
        'secretKeyRef': {'name': 'supabase-identity-secrets', 'key': 'GOTRUE_DB_DATABASE_URL'}}}]
    env = {row['name']: row for row in identity['env']}
    assert env['PGDATABASE']['value'] == 're8ch_identity'
    assert env['PGUSER']['valueFrom']['secretKeyRef']['key'] == 'POSTGRES_USER_READ_WRITE'
    assert env['PGPASSWORD']['valueFrom']['secretKeyRef']['name'] == 'supabase-identity-secrets'
    assert 'readback.sql' in identity['args'][0]
    assert auth['args'][0].index("current_database()='re8ch_identity'") < auth['args'][0].index('/sql/auth-owner.sql')
    assert "current_user='supabase_auth_admin'" in auth['args'][0]
    assert identity['args'][0].index("current_user='supabase_admin'") < identity['args'][0].index('/sql/identity-owner.sql')
    assert 'credentialColumns' in cm['data']['readback.sql']
    assert 'pg_get_userbyid' in cm['data']['readback.sql']
