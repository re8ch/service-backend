import importlib.util
from pathlib import Path
import pytest


@pytest.mark.parametrize('organization,denied,expected', [('re8ch', True, 0), ('admin', True, 1), ('re8ch', False, 1)])
def test_direct_probe_requires_exact_organization_and_denial(monkeypatch, organization, denied, expected):
    path = Path(__file__).resolve().parents[1] / 'operations/tenant-provider-acceptance'
    monkeypatch.syspath_prepend(str(path))
    spec = importlib.util.spec_from_file_location('catalog_probe_test_target', path / 'catalog_probe.py')
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    monkeypatch.setenv('TENANT_ACCESS_TOKEN', 'local-fixture-token')
    monkeypatch.setattr(probe, 'protected_resource', lambda _: {'resource': probe.CATALOG})
    class Client:
        def call(self, *_args):
            return {'isError': denied}
    monkeypatch.setattr(probe, 'MCP', lambda *_: Client())
    monkeypatch.setattr(probe, 'tool_names', lambda _: {'tenant_access_status'})
    monkeypatch.setattr(probe, 'call_tool', lambda *_: {'authenticated': True, 'tenantAuthorized': True, 'organizationRef': organization})
    assert probe.main() == expected
