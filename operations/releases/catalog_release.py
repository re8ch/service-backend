"""Reviewed Catalog delivery occurrence. Inputs are locked in main, never workflow options."""
import json
import re
from pathlib import Path

import yaml

from unified_bundle import canonical, digest

ROOT = Path(__file__).resolve().parent
IMAGE = r'ghcr\.io/biziops/catalog@sha256:[a-f0-9]{64}'
GENERATION = 'delivery.re8ch.com/catalog-occurrence'
LEGACY = {
    'initial-catalog-group-restore': 'sha256:a2fcdfdb47a793005d51b6f5fa62661e44d4733b880675d0f30a988465e45f09',
    'initial-catalog-group-retire-r2': 'sha256:5650c5759f1b054c689243303d79f2a145ffd92a48d230738768adb76ec3b1ad',
    'initial-catalog-image-guard-r5': 'sha256:8eb248f7263c30eba3927ccf46b36ba1f311a0b0072ffacdaed642e302aa5903',
}


def lock():
    value = json.loads((ROOT / 'customer-catalog-release.json').read_text())
    if (set(value) != {'issue', 'target', 'rollback', 'previousGuard'}
            or type(value['issue']) is not int or value['issue'] < 5615
            or not re.fullmatch(IMAGE, value['target']) or not re.fullmatch(IMAGE, value['rollback'])
            or value['target'] == value['rollback']
            or not re.fullmatch('sha256:[a-f0-9]{64}', value['previousGuard'])):
        raise ValueError('invalid Catalog promotion lock')
    deployment = yaml.safe_load((ROOT / 'customer-catalog/resources.yaml').read_text())
    if deployment['spec']['template']['spec']['containers'] != [{'name': 'catalog', 'image': value['target']}]:
        raise ValueError('Catalog lock does not match deployment')
    return value


def guard_spec(docs, release):
    # Pin the entire policy independently of the two allowed images.
    template = canonical(docs)
    for field in ('target', 'rollback'):
        value = release[field].encode()
        if template.count(value) != 2:
            raise ValueError('Catalog guard does not match promotion')
        template = template.replace(value, field.encode())
    if digest(template) != 'sha256:8005a15504f41d93097c0ce136d7dc96888b10d6f9eca0fb5eb5698fd2110158':
        raise ValueError('customer catalog image admission differs from reviewed constraints')
    return digest(canonical(docs[0]['spec']))


def marker(release):
    return str(release['issue']) + '-' + digest(canonical(release)).split(':')[1]


def advance(profile, original, accepted, release):
    """Only a newer reviewed occurrence may replace a healthy, identity-bound receipt."""
    prior = original['metadata'].get('annotations', {}).get(GENERATION)
    if prior is None:
        if accepted['acceptedDigest'] != LEGACY[profile]:
            raise ValueError('unknown legacy Catalog receipt')
        return True
    if prior == marker(release):
        return False
    if not re.fullmatch(r'[1-9][0-9]*-[a-f0-9]{64}', prior) or int(prior.split('-')[0]) >= release['issue']:
        raise ValueError('superseded or conflicting Catalog occurrence')
    return True


def promote(issue, target):
    """Generate the ordinary promotion diff from a reviewed issue and an immutable image."""
    current = lock()
    if issue <= current['issue'] or not re.fullmatch(IMAGE, target) or target == current['target']:
        raise ValueError('expected a new issue and a different Catalog image')
    policy = ROOT / 'platform-root-seed/catalog-image-guard.yaml'
    guard = policy.read_text()
    previous = guard_spec(list(yaml.safe_load_all(guard)), current)
    replacement = dict(issue=issue, target=target, rollback=current['target'], previousGuard=previous)
    changed = guard.replace(current['target'], 'NEXT_IMAGE').replace(current['rollback'], current['target'])
    changed = changed.replace('NEXT_IMAGE', target)
    guard_spec(list(yaml.safe_load_all(changed)), replacement)
    source = ROOT / 'customer-catalog/resources.yaml'
    source.write_text(source.read_text().replace(current['target'], target))
    policy.write_text(changed)
    (ROOT / 'customer-catalog-release.json').write_text(json.dumps(replacement, indent=2) + '\n')


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description=promote.__doc__)
    parser.add_argument('--issue', type=int, required=True)
    parser.add_argument('--target', required=True)
    args = parser.parse_args()
    promote(args.issue, args.target)
    from platform_root_initial import generate
    generate()
