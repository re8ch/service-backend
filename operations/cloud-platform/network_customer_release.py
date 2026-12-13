"""Reviewed Re8ch subscription. Supplier code owns recipe generation and validation."""
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

BASE = 'sha256:a37dbec10991e7969de623d409e7182974e000bda6616dbfb19af5cc601c46e0'
SOURCE = 'https://raw.githubusercontent.com/pillars-infra/network-gitops/e405c59c7378a6f4da96233ad80a02e94b95828d/installer/release/'
ASSETS = {
    'prepare_publicedge_upgrade.py': (SOURCE + 'prepare_publicedge_upgrade.py',
        'ea32c42d3e46be7f4f4e76b10d7052438f38ed3137013cdc7bc242376b8b8537'),
    'stage_customer_upgrade.py': (SOURCE + 'stage_customer_upgrade.py',
        '3b8d4f3b17fc8ec5ccb4a369a29acf777e4c212be7d6d790e40b1102b883fdff'),
    'publicedge-0.8.19.json': ('https://github.com/pillars-infra/public-edge-manager/releases/download/v0.8.19/release-manifest.json',
        '46d36602cec06caa4196b995a174750c09831c8c380cee91f9b240bf69d6078a'),
}


def install_assets(root):
    for name, (url, expected) in ASSETS.items():
        for attempt in range(3):
            try:
                with urlopen(url, timeout=60) as response:
                    data = response.read(1024 * 1024)
            except OSError:
                if attempt == 2:
                    raise
                continue
            if hashlib.sha256(data).hexdigest() == expected:
                break
        else:
            raise ValueError('supplier release input differs')
        with (root / name).open('xb') as output:
            output.write(data)
        (root / name).chmod(0o444)


def select(supplier, config, recipe, catalog, record, manifest):
    # Reconstruct at most two reviewed successors. A committed record, never a
    # local file or request, determines which baseline is eligible for upgrade.
    if config['customer']['recipeSha256'] != BASE or supplier.digest(supplier.encode(recipe)) != BASE:
        raise ValueError('unreviewed subscription base')
    live = json.loads(record['data']['installation.json'])['recipeSha256']
    phase, files = None, None
    for step in range(3):
        if (supplier.digest(catalog) != config['customer']['catalogSha256'] or
                json.loads(catalog)['recipeSha256'] != config['customer']['recipeSha256']):
            raise ValueError('catalog commitment mismatch')
        if live == config['customer']['recipeSha256']:
            supplier.verify_record(config, recipe, catalog, record)
            if files and phase == 'image-only':
                return files
            return supplier.stage(config, recipe, catalog, record, manifest)[1]
        if step == 2 or (files and phase == 'image-only'):
            break
        phase, files = supplier.successor(config, recipe, json.loads(catalog), manifest, supplier.prepare)
        config = json.loads(files['config.json'])
        recipe = json.loads(files['recipe.json'])
        catalog = files['catalog.json']
    raise ValueError('record outside approved release sequence')


def installation_record(service):
    # Generic response formatting redacts every data field. Request only the
    # fixed native receipt and its ownership proof, never other ConfigMap keys.
    projection = (r'{.metadata.annotations.infra\.pillars\.io/managed-by}{"\n"}'
                  r'{.metadata.annotations.infra\.pillars\.io/installation}{"\n"}'
                  r'{.metadata.uid}{"\n"}{.data.installation\.json}')
    response = service._kubectl(['get', 'configmap', 'pillars-network-installation',
                                 '-n', 'kube-system', '-o', 'jsonpath=' + projection])
    if response['exitCode'] or response.get('truncated'):
        raise ValueError('native record unavailable')
    manager, target, uid, payload = response['stdout'].split('\n', 3)
    live = json.loads(payload)
    if (not uid or not target or manager != 'pillars-installer' or not isinstance(live, dict)
            or live.get('targetUID') != target or not isinstance(live.get('runtimeReceipt'), dict)):
        raise ValueError('invalid native record')
    return {'kind': 'ConfigMap', 'metadata': {
        'namespace': 'kube-system', 'name': 'pillars-network-installation', 'uid': uid,
        'annotations': {'infra.pillars.io/installation': target, 'infra.pillars.io/managed-by': manager}},
        'data': {'installation.json': payload}}


def materialize(service, config, directory):
    import stage_customer_upgrade as supplier
    customer = config['customer']
    files = select(supplier, config, json.loads(Path(customer['recipeFile']).read_bytes()),
                   Path(customer['catalogFile']).read_bytes(), installation_record(service),
                   Path(__file__).with_name('publicedge-0.8.19.json').read_bytes())
    selected = json.loads(files.pop('config.json'))
    for key, name in [('recipeFile', 'recipe.json'), ('catalogFile', 'catalog.json'),
                      ('baselineRecipeFile', 'baseline-recipe.json')]:
        selected['customer'][key] = str(directory / name)
    files['config.json'] = supplier.encode(selected)
    for name, data in files.items():
        with (directory / name).open('xb') as out:
            out.write(data)
        (directory / name).chmod(0o600)
    return str(directory / 'config.json')


if __name__ == '__main__':
    install_assets(Path(__file__).parent)
