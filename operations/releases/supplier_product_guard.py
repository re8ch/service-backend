"""Reject backend publication of product contracts owned by independent suppliers."""
import argparse
import json
from pathlib import Path
import yaml
ROOT = Path(__file__).resolve().parents[2]

def validate(path):
    contract = yaml.safe_load(Path(path).read_text())
    return validate_value(contract)

def validate_value(contract, only_owner=None):
    authority = json.loads((ROOT / 'operations/releases/supplier-product-authority.json').read_text())
    if (only_owner in (None, authority['owner']) and (contract['metadata']['name'] in authority['retiredReleaseIds']
            or contract['spec'].get('authorityDomain') in authority['retiredAuthorityDomains']
            or set(contract['spec'].get('authorization', {}).get('objectNames', []))
                & set(authority.get('retiredObjectNames', [])))):
        raise ValueError('product publication belongs to ' + authority['owner'])
    for supplier in authority.get('additionalSupplierAuthorities', []):
        if only_owner and supplier['owner'] != only_owner:
            continue
        if (contract['metadata']['name'] in supplier.get('releaseIds', [])
                or contract['spec'].get('target', {}).get('namespace') in supplier.get('namespaces', [])
                or set(contract['spec'].get('authorization', {}).get('objectNames', []))
                    & set(supplier.get('objectNames', []))
                or ('core/Namespace' in contract['spec'].get('authorization', {}).get('resources', [])
                    and set(contract['spec'].get('authorization', {}).get('objectNames', []))
                        & set(supplier.get('namespaces', [])))):
            raise ValueError('product publication belongs to ' + supplier['owner'])

def validate_bootstrap(profile):
    authority = json.loads((ROOT / 'operations/releases/supplier-product-authority.json').read_text())
    if profile in authority['retiredBootstrapProfiles']:
        raise ValueError('product bootstrap belongs to ' + authority['owner'])

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--contract', type=Path)
    selection.add_argument('--bootstrap-profile')
    args = parser.parse_args()
    if args.bootstrap_profile:
        validate_bootstrap(args.bootstrap_profile)
    else:
        validate(args.contract)
