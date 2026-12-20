"""Private projection for the two sponsored reads. The bundle holds no records."""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

PROFILE = 'initial-eighti-receipts'
NAME = 'eighti-receipts-v1'
SUPPLIER = 'd08fa36d21dc17d9e6f1534e45db323d4882bc5d'
QUERY = Path('/var/lib/re8ch-platform-initial') / SUPPLIER / 'eighti_receipt.sql'
QUERY_SHA = 'ef15997603daf81a6561720d7d9c2cdf4812ca148991caf29ef23d5e7e5b8ab2'
APPROVED = {
    '8iops/agent-runtime.v1': 'fe23441731f13e1b9b19a7e356d53f9186c30f08de9a031cae8038748716984f',
    '8iops/tool-catalog.v1': '7e8a0ece0c561f9cf9ea65cd56838b990525f087bd2b848121c5c389bd8f5ec0',
}


def window(ref):
    match = re.fullmatch(r'audit://ssh-broker/ssh_[0-9a-f]{32}/([0-9]{10})', ref)
    if not match or not 0 <= time.time() - int(match[1]) < 900:
        raise ValueError('audited 15-minute registration window required')
    return int(match[1]) + 900


def verified(rows):
    if len(rows) != 2 or {r['service']: hashlib.sha256(json.dumps(
            r, sort_keys=True, separators=(',', ':')).encode()).hexdigest() for r in rows} != APPROVED:
        raise ValueError('eligible receipt pair differs from authorization')
    return rows


def snapshot():
    query = QUERY.read_bytes()
    if hashlib.sha256(query).hexdigest() != QUERY_SHA:
        raise ValueError('unverified supplier query')
    try:
        result = subprocess.run([
            '/usr/sbin/runuser', '-u', 'postgres', '--', '/usr/bin/env', 'PGOPTIONS=-c default_transaction_read_only=on',
            '/usr/bin/psql', '-XAtq', '-v', 'ON_ERROR_STOP=1', '-d', 're8ch_billing'],
            input=query, capture_output=True, check=True, timeout=12)
        return verified([json.loads(line) for line in result.stdout.splitlines()])
    except Exception:
        raise ValueError('private receipt eligibility check failed') from None


def preflight(executor, ref):
    window(ref)
    account = executor.command(['kubectl', 'get', 'serviceaccount', 'birfucate-metering',
                                '-n', 'observability-ai', '-o', 'jsonpath={.metadata.uid}']).stdout
    if account != '25af7ec1-6e15-4f89-99e3-343c447baa00':
        raise ValueError('collector identity changed')
    snapshot()
    executor.receipt_window = ref


def projection(ref):
    rows = snapshot()
    expires = window(ref)
    return {'receipts.json': base64.b64encode(json.dumps(rows).encode()).decode(),
            'expires': base64.b64encode(str(expires).encode()).decode()}


def create(executor, args, item):
    if item.get('data') or item.get('stringData') or item['metadata']['name'] != NAME or not item.get('immutable'):
        raise ValueError('only an empty signed private input placeholder is accepted')
    data = projection(executor.receipt_window)
    try:
        result = json.loads(executor.command(args, json.dumps(dict(item, data=data)), timeout=30).stdout)
        if result.pop('data', None) != data:
            raise ValueError()
        return result
    except Exception:
        raise ValueError('private input creation or confirmation failed') from None
