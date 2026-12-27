"""Expand the fixed two-account browser seed without accepting caller inputs."""
from pathlib import Path

import yaml


def objects():
    root = Path(__file__).resolve().parent
    source = (root/'platform-root-seed/merchant-pair.yaml').read_text()
    common, claims = source.split('---\napiVersion: v1\nkind: PersistentVolumeClaim\n')
    docs = list(yaml.safe_load_all(common))
    docs[-1]['data'] = {name: (root/'merchant'/name).read_text()
                        for name in ('console.html', 'controller.mjs')}
    for slot, port in [('a', '18761'), ('b', '18762')]:
        pair = 'apiVersion: v1\nkind: PersistentVolumeClaim\n' + claims
        docs.extend(yaml.safe_load_all(pair.replace('ACCOUNT', slot)
                    .replace('SLOT', slot.upper()).replace('FORWARD_PORT', port)))
    return docs
