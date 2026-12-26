import copy
import json
from pathlib import Path

import jsonschema
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / 'contracts/supplier-consumers/registry.json'
SCHEMA = ROOT / 'contracts/supplier-consumers/schema.json'


def validate(value):
    jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text())).validate(value)


def test_requested_consumer_matrix_and_actual_delivery_authority():
    registry = json.loads(REGISTRY.read_text())
    validate(registry)
    authority = yaml.safe_load((ROOT / 'operations/delivery/authority.yaml').read_text())['spec']
    assert authority['supplierConsumersRef'] == str(REGISTRY.relative_to(ROOT))
    assert {c: set(v['suppliers']) for c, v in registry['consumers'].items()} == {
        're8ch': {'8i', 'biziops', 'strata-silica'}, 're8ch-atlantic': {'8i'}}
    for name, supplier in registry['suppliers'].items():
        domain = authority['domains'][supplier['domain']]
        assert domain['supplier'] == name
        assert domain['repository'] == 'https://github.com/' + supplier['repository']
    identity = registry['suppliers']['biziops']
    assert identity['repository'] == 'biziops/identity-gitops'
    assert identity['migration'] == {'state': 'independent-repository', 'previousRepository': 're8ch/identity-gitops'}


@pytest.mark.parametrize('mutation', ['atlantic-identity', 'credential', 'customer-data', 'runtime-grant'])
def test_declaration_cannot_expand_subscription_or_carry_customer_payload(mutation):
    value = copy.deepcopy(json.loads(REGISTRY.read_text()))
    if mutation == 'atlantic-identity':
        value['consumers']['re8ch-atlantic']['suppliers']['biziops'] = copy.deepcopy(
            value['consumers']['re8ch']['suppliers']['biziops'])
    elif mutation == 'credential':
        value['consumers']['re8ch']['suppliers']['8i']['token'] = 'synthetic-secret'
    elif mutation == 'customer-data':
        value['consumers']['re8ch']['identityMappings'] = {'synthetic-user': 'synthetic-id'}
    else:
        value['activation'] = 'active'
    with pytest.raises(jsonschema.ValidationError):
        validate(value)


def test_supplier_failures_are_separate_from_customer_receipts_and_incidents():
    policy = json.loads((ROOT / 'operations/github-maintenance/gitops-reconcile-recording.json').read_text())
    sources = {s['repository'] for s in policy['sources']}
    external = {repo for s in policy['externalStatus'] for repo in (s['repository'], *s.get('aliases', []))}
    assert {'8iops/agent-gitops', 're8ch/identity-gitops', 'biziops/identity-gitops'} <= external
    assert sources.isdisjoint(external)


def delivery_validator():
    import importlib.util
    spec = importlib.util.spec_from_file_location('supplier_delivery_validation', ROOT / 'operations/delivery/validate.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_delivery_validator_accepts_current_supplier_authority():
    delivery_validator().main()


def test_delivery_validator_rejects_stale_repository_authority(tmp_path, monkeypatch):
    module = delivery_validator()
    authority = yaml.safe_load(module.AUTHORITY.read_text())
    authority['spec']['domains']['identity-access']['repository'] = 'https://github.com/re8ch/identity-gitops'
    path = tmp_path / 'authority.yaml'
    path.write_text(yaml.safe_dump(authority))
    monkeypatch.setattr(module, 'AUTHORITY', path)
    with pytest.raises(AssertionError):
        module.main()
