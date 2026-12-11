"""Reject backend publication of product contracts owned by the IdP supplier."""
import argparse
import json
from pathlib import Path
import yaml
ROOT = Path(__file__).resolve().parents[2]

def validate(path):
    contract = yaml.safe_load(Path(path).read_text())
    authority = json.loads((ROOT / 'operations/releases/supplier-product-authority.json').read_text())
    if (contract['metadata']['name'] in authority['retiredReleaseIds']
            or contract['spec'].get('authorityDomain') in authority['retiredAuthorityDomains']):
        raise ValueError('product publication belongs to ' + authority['owner'])

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--contract', required=True, type=Path)
    validate(parser.parse_args().contract)
