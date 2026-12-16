"""Namespace-scoped initial inventory for the ordinary UserHub receiver."""
from pathlib import Path

import yaml

from unified_bundle import canonical, digest, object_identity

SOURCE = 'operations/releases/tenant-platform-bootstrap/session-custody'
ROOT = Path(__file__).resolve().parents[2]
PROFILES = {
    'initial-receiver-inventory': ('resources.yaml', 're8ch-default'),
    'initial-receiver-service': ('resources.yaml', 'tenant-infrastructure'),
    'initial-receiver-broker': ('access.yaml', 'credential-broker'),
    'initial-receiver-cube': ('access.yaml', 'cube-trial'),
    'initial-receiver-runtime': ('access.yaml', 'tenant-infrastructure'),
}
SERVICE_LOCKS = {
    're8ch-default': 'sha256:606974b0f0ffc5ed45f6db4b4e11db5af185649165119b37100a2080d3ae1682',
    'tenant-infrastructure': 'sha256:b83bbabcaa86fbc75ac7d1127f10b219cb41c7b6954045221045cc853f2e09eb',
}
ACCESS_LOCKS = {
    'credential-broker': 'sha256:a15c26ae2d5999e8d5a494f9f3ce577f104e77cd2006d5ea455750957cbe8d7b',
    'cube-trial': 'sha256:22cf6426c9d2d6cb283e759f3782af1f5f39924980c79d428a1699edc1487812',
    'tenant-infrastructure': 'sha256:c2a2be7c0f23868c20865bee1294cc857ca4189ad1f31e36cb6aca73c33b86ba',
}


def desired_objects(profile):
    filename, namespace = PROFILES[profile]
    locks = SERVICE_LOCKS if filename == 'resources.yaml' else ACCESS_LOCKS
    grouped = {key: [] for key in locks}
    for obj in yaml.safe_load_all((ROOT / SOURCE / filename).read_text()):
        target = obj['metadata'].get('namespace')
        if target not in grouped:
            raise ValueError('unexpected receiver namespace')
        grouped[target].append(obj)
    for name, items in grouped.items():
        items.sort(key=object_identity)
        if digest(canonical(items)) != locks[name]:
            raise ValueError('receiver inventory differs from reviewed source')
    return grouped[namespace]
