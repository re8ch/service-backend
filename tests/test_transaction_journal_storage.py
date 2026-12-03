import importlib.util
import io
import json
from pathlib import Path
import urllib.error

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('transaction_journal_proxy', ROOT/'operations/cloud-platform/transaction_journal_proxy.py')
proxy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proxy)


class Response(io.BytesIO):
    status = 200


def test_proxy_fixed_destination_and_no_auth_substitution(monkeypatch):
    monkeypatch.setenv('GITOPS_TRANSACTION_ORIGIN', proxy.JOURNAL_ORIGIN)
    monkeypatch.delenv('GITOPS_TRANSACTION_ROLE', raising=False)
    seen = []
    class Opener:
        def open(self, req, timeout):
            seen.append((req, timeout))
            return Response(b'{"state":"Draft"}')
    monkeypatch.setattr(proxy.urllib.request, 'build_opener', lambda *handlers: Opener())
    path = '/v1/gitops/transactions/txn_'+'a'*64
    assert proxy.request('GET', path, {'Authorization': 'Bearer fixture', 'X-Tenant': 'other'}) == (200, {'state': 'Draft'})
    req, timeout = seen[0]
    assert req.full_url == proxy.JOURNAL_ORIGIN+path and timeout == 15
    assert req.get_header('Authorization') == 'Bearer fixture'
    assert req.get_header('X-tenant') is None
    assert proxy.request('GET', path+'/../../mcp', {})[0] == 404
    monkeypatch.setenv('GITOPS_TRANSACTION_ORIGIN', 'http://caller-controlled')
    assert proxy.request('GET', path, {})[0] == 503
    assert len(seen) == 1


def test_proxy_rejects_redirect_and_never_loops(monkeypatch):
    monkeypatch.setenv('GITOPS_TRANSACTION_ORIGIN', proxy.JOURNAL_ORIGIN)
    monkeypatch.setenv('GITOPS_TRANSACTION_ROLE', 'journal')
    assert proxy.request('GET', '/v1/gitops/transactions', {})[0] == 503
    assert proxy.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://elsewhere') is None


def test_proxy_bounds_response_and_sanitizes_transport_failures(monkeypatch):
    monkeypatch.setenv('GITOPS_TRANSACTION_ORIGIN', proxy.JOURNAL_ORIGIN)
    monkeypatch.delenv('GITOPS_TRANSACTION_ROLE', raising=False)
    class Opener:
        def open(self, *args, **kwargs):
            return Response(b'x'*(proxy.MAX_BODY+1))
    monkeypatch.setattr(proxy.urllib.request, 'build_opener', lambda *handlers: Opener())
    assert proxy.request('GET', '/v1/gitops/transactions', {}) == (503, {'error':'transaction_journal_response_too_large'})
    class Failed:
        def open(self, *args, **kwargs):
            raise OSError('private upstream secret')
    monkeypatch.setattr(proxy.urllib.request, 'build_opener', lambda *handlers: Failed())
    result = proxy.request('GET', '/v1/gitops/transactions', {})
    assert result[0] == 503 and 'private upstream' not in str(result)


def test_runtime_uses_one_durable_journal_without_main_replica_reduction():
    docs = list(yaml.safe_load_all((ROOT/'platform/cloud-platform/transaction-journal.yaml').read_text()))
    by_kind = {doc['kind']: doc for doc in docs}
    deployment = by_kind['Deployment']['spec']
    assert deployment['replicas'] == 1 and deployment['strategy'] == {'type': 'Recreate'}
    pod = deployment['template']['spec']
    assert pod['automountServiceAccountToken'] is False
    assert pod['serviceAccountName'] == 're8ch-release-journal'
    assert not any('secret' in volume or 'projected' in volume for volume in pod['volumes'])
    assert by_kind['PersistentVolumeClaim']['spec']['storageClassName'] == 'rbd-r640'
    env = {v['name']:v['value'] for v in pod['containers'][0]['env']}
    assert env['GITOPS_TRANSACTION_DATABASE'].startswith('/var/lib/re8ch-release-journal/')
    assert env['GITOPS_TRANSACTION_ROLE'] == 'journal'
    main = next(d for d in yaml.safe_load_all((ROOT/'platform/cloud-platform/runtime.yaml').read_text()) if d['kind']=='Deployment' and d['metadata']['name']=='re8ch-cloud-platform')
    assert main['spec']['replicas'] == 2
    assert any(e.get('value') == proxy.JOURNAL_ORIGIN for e in main['spec']['template']['spec']['containers'][0]['env'])
    ingress = by_kind['NetworkPolicy']['spec']['ingress']
    assert ingress[0]['from'] == [{'podSelector': {'matchLabels': {'app': 're8ch-cloud-platform'}}}]


def test_journal_bootstrap_and_active_release_are_exact_and_update_only():
    import sys
    sys.path.insert(0, str(ROOT/'operations/releases'))
    import compile_transaction_journal_seed as seed
    assert seed.OUTPUT.read_text() == seed.compile_seed()
    bootstrap = list(yaml.safe_load_all(seed.OUTPUT.read_text()))
    assert len(bootstrap) == 6
    assert {doc['kind'] for doc in bootstrap} == {'PersistentVolumeClaim','ServiceAccount','Deployment','Service','NetworkPolicy','Role'}
    role = next(doc for doc in bootstrap if doc['kind']=='Role')
    assert all(rule.get('resourceNames') and 'create' not in rule['verbs'] for rule in role['rules'])
    pvc_rule = next(rule for rule in role['rules'] if rule['resources']==['persistentvolumeclaims'])
    assert pvc_rule['resourceNames']==['re8ch-release-journal']
    assert set(pvc_rule['verbs'])=={'get','patch','update'}
    contract = yaml.safe_load((ROOT/'contracts/releases/main-domain/main-tenant-runtime-ai-operations.yaml').read_text())
    assert contract['spec']['authorization']['requireExisting'] is True
    assert 'core/PersistentVolumeClaim/ai-operations/re8ch-release-journal' not in contract['spec']['lifecycle']['deletionAllowlist']
    active = list(yaml.safe_load_all((ROOT/'operations/releases/main-domain-ssa/main-tenant-runtime-ai-operations/resources.yaml').read_text()))
    assert {doc['kind'] for doc in active if doc['metadata']['name']=='re8ch-release-journal'} == seed.KINDS
