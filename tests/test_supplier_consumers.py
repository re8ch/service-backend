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
        're8ch': {'8i', 'biziops'}, 're8ch-atlantic': {'8i'}}
    for name, supplier in registry['suppliers'].items():
        domain = authority['domains'][supplier['domain']]
        assert domain['supplier'] == name
        assert domain['repository'] == 'https://github.com/' + supplier['repository']
    identity = registry['suppliers']['biziops']
    assert identity['repository'] == 're8ch/identity-gitops'
    assert identity['migration'] == {'state': 'planned', 'targetRepository': 'biziops/identity-gitops'}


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
