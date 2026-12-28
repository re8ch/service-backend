"""Offline schema preflight or check a filtered tools/list result for one account."""
import json
import sys
from pathlib import Path

def verify(tools, accounts):
    expected = {f'merchant_{account}_{action}' for account in accounts
                for action in ('observe', 'home', 'open')}
    names = [t['name'] for t in tools if t['name'].startswith('merchant_')]
    if set(names) != expected or len(names) != len(expected):
        raise ValueError('missing, duplicate or unauthorized merchant tool')
    for t in tools:
        if t['name'] not in expected:
            continue
        if t['inputSchema'] != {'type':'object','properties':{},'additionalProperties':False}:
            raise ValueError('caller-controlled arguments are forbidden')
        if t['annotations']['readOnlyHint'] is not t['name'].endswith('_observe'):
            raise ValueError('incorrect action classification')

if __name__ == '__main__':
    if len(sys.argv) == 1:
        verify(json.loads(Path(__file__).with_name('tools.json').read_text()), 'ab')
    elif len(sys.argv) == 2 and sys.argv[1] in ('a','b','ab'):
        verify(json.load(sys.stdin)['result']['tools'], sys.argv[1])
    else:
        raise SystemExit('verify.py [a|b|ab] < tools-list.json')
