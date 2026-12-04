#!/usr/bin/env python3
"""Project an Auth executor result without copying command or cluster payloads."""
import argparse
import json
from pathlib import Path
import re


def project(path):
    receipt = {'apiVersion': 'delivery.re8ch.com/auth-executor-receipt/v1alpha1',
               'outcome': 'unknown', 'health': 'unknown', 'application': 'unknown',
               'category': 'unavailable'}
    try:
        result = json.loads(path.read_text())
        if not isinstance(result, dict):
            return receipt
        for key, allowed in [('outcome', {'healthy', 'applied', 'rolled-back', 'failed'}),
                             ('health', {'healthy', 'unhealthy', 'unknown'}),
                             ('application', {'complete', 'partial-or-unknown'})]:
            value = result.get(key) if key == 'outcome' else result.get(key, {}).get('status')
            if value in allowed:
                receipt[key] = value
        reason = result.get('health', {}).get('reason', '')
        match = re.search(r'\((forbidden|conflict|invalid|not-found|timeout|rejected)(?:;|\))', reason) if isinstance(reason, str) else None
        receipt['category'] = match[1] if match else 'unclassified'
        for key in ('approvedDigest', 'observedDigest', 'inventoryDigest', 'requestDigest'):
            value = result.get(key)
            if isinstance(value, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', value):
                receipt[key] = value
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--result', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workflow-status', choices=['success', 'failure', 'cancelled'], required=True)
    args = parser.parse_args()
    receipt = project(args.result)
    receipt['workflowStatus'] = args.workflow_status
    args.output.write_text(json.dumps(receipt, sort_keys=True) + '\n')
