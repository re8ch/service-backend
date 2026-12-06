#!/usr/bin/env python3
"""Prepare only the reviewed independent release; never contact a cluster."""
import argparse
import json
from pathlib import Path, PurePosixPath
import platform
import tarfile
import tempfile
from urllib.request import urlopen

import network_product as product


def manifest_entries(data):
    if product.sha(data) != product.MANIFEST_SHA:
        raise ValueError('release manifest differs from reviewed digest')
    entries = {}
    for line in data.decode().splitlines():
        digest, name = line.split(None, 1)
        path = PurePosixPath(name)
        if (name in entries or path.is_absolute() or '..' in path.parts or str(path) != name
                or len(digest) != 64 or any(x not in '0123456789abcdef' for x in digest)):
            raise ValueError('invalid release manifest entry')
        entries[name] = digest
    return entries


def prepare(destination, arch, read=None):
    if arch not in ('amd64', 'arm64'):
        raise ValueError('unsupported native architecture')
    destination = Path(destination)
    if destination.exists():
        raise ValueError('prepared destination must not already exist')
    base = 'https://github.com/pillars-infra/network-gitops/releases/download/' + product.RELEASE + '/'
    if read is None:
        def read(name):
            with urlopen(base + name, timeout=120) as response:
                data = response.read(128 * 1024 * 1024 + 1)
            if len(data) > 128 * 1024 * 1024:
                raise ValueError('release asset exceeds size bound')
            return data
    sums = read('SHA256SUMS')
    entries = manifest_entries(sums)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.network-product-', dir=destination.parent) as temporary:
        root = Path(temporary) / 'assets'
        root.mkdir()
        (root / 'SHA256SUMS').write_bytes(sums)
        def asset(name):
            if name not in entries:
                raise ValueError('reviewed release asset missing: ' + name)
            data = read(name)
            if product.sha(data) != entries[name]:
                raise ValueError('release asset digest mismatch: ' + name)
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return data
        metadata = json.loads(asset('release.json'))
        if (metadata['release'], metadata['sourceCommit'], metadata['installerImage'], metadata['taskImage']) != (product.RELEASE, product.SOURCE, product.INSTALLER, product.TASK):
            raise ValueError('release identity differs from reviewed tuple')
        def native_asset(program):
            archive = program + '-linux-' + arch + '.tar.gz'
            asset(archive)
            with tarfile.open(root / archive, 'r:gz') as tar:
                members = tar.getmembers()
                if sorted(x.name for x in members) != ['LICENSE', program] or any(not x.isfile() or x.size > 128 * 1024 * 1024 for x in members):
                    raise ValueError('unexpected native archive contents')
                for member in members:
                    (root / member.name).write_bytes(tar.extractfile(member).read())
        for program in product.NATIVE_PROGRAMS:
            native_asset(program)
            product.verified_native_binary(root, root, arch, program)
        asset('profiles.tar.gz')
        with tarfile.open(root / 'profiles.tar.gz', 'r:gz') as tar:
            members = tar.getmembers()
            if any(not (x.isfile() or x.isdir()) or '..' in PurePosixPath(x.name).parts or PurePosixPath(x.name).is_absolute() for x in members):
                raise ValueError('unexpected catalog archive contents')
            lock_members = [x for x in members if x.isfile() and x.name == 'profiles/lock.json']
            if len(lock_members) != 1:
                raise ValueError('catalog archive requires one lock')
            lock = tar.extractfile(lock_members[0]).read(1024 * 1024 + 1)
            if len(lock) > 1024 * 1024 or product.sha(lock) != entries['profiles/lock.json']:
                raise ValueError('catalog digest mismatch')
            catalog = json.loads(lock)
            names = {'profiles/lock.json'}
            for component in catalog['components']:
                if component.get('bundleUrl'):
                    names.add('profiles/' + component['bundleUrl'].rsplit('/', 1)[-1])
            files = [x for x in members if x.isfile()]
            if len(files) != len(names) or {x.name for x in files} != names:
                raise ValueError('catalog archive has missing, duplicate or unexpected files')
            (root / 'profiles').mkdir()
            for member in files:
                name = member.name if member.name == 'profiles/lock.json' else PurePosixPath(member.name).name
                data = tar.extractfile(member).read(8 * 1024 * 1024 + 1)
                if len(data) > 8 * 1024 * 1024 or product.sha(data) != entries[name]:
                    raise ValueError('catalog member digest mismatch')
                (root / member.name).write_bytes(data)
        product.verified_release(root, root, arch)
        (root / 'bundle-cache').mkdir()
        for component in catalog['components']:
            if component.get('bundleUrl'):
                name = component['bundleUrl'].rsplit('/', 1)[-1]
                data = (root / 'profiles' / name).read_bytes()
                bundle = json.loads(data)
                if bundle.get('componentId') != component['componentId'] or bundle.get('schemaVersion') != 1:
                    raise ValueError('component bundle identity mismatch')
                (root / 'bundle-cache' / (component['bundleSha256'].removeprefix('sha256:') + '.bundle.json')).write_bytes(data)
        prepared = {'release': product.RELEASE, 'sourceCommit': product.SOURCE, 'manifestSHA256': product.MANIFEST_SHA,
                    'architecture': arch, 'adoptionAssetAvailable': True, 'taskAssetAvailable': True,
                    'nativePrograms': {name: product.sha((root / name).read_bytes()) for name in product.NATIVE_PROGRAMS}, 'nativeSHA256': product.sha((root / 'pillars-installer').read_bytes()),
                    'catalogSHA256': entries['profiles/lock.json'], 'bundleCount': sum(bool(x.get('bundleUrl')) for x in catalog['components'])}
        (root / 'prepared.json').write_text(json.dumps(prepared, sort_keys=True) + '\n')
        for path in root.rglob('*'):
            path.chmod(0o555 if path.is_dir() else (0o555 if path.name in product.NATIVE_PROGRAMS else 0o444))
        root.rename(destination)
        destination.chmod(0o555)
    return prepared


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--arch', choices=['amd64', 'arm64'], default='arm64' if platform.machine() in ('arm64', 'aarch64') else 'amd64')
    args = parser.parse_args()
    print(json.dumps(prepare(args.destination, args.arch), sort_keys=True))


if __name__ == '__main__':
    main()
