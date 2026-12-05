#!/usr/bin/env python3
"""Reviewed integration: platform intent delegates to the independent Rust owner.

No manifests, Kubernetes writes, credential substitution or legacy SSA fallback.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tarfile

RELEASE = 'installer-v0.1.0-candidate.1'
SOURCE = '503142c1329a46ac783134026a068fc803214219'
MANIFEST_SHA = '23fd9369e683776dbd65afb4f46e8bdc19adc3e3b8a7056e7243113d17112309'
INSTALLER = 'ghcr.io/pillars-infra/pillars-installer@sha256:1fc7715dff2979c2b51e01d7b053a00943af0a101041cf1aba554c8184ffad6e'
TASK = 'ghcr.io/pillars-infra/pillars-task@sha256:d378bba5966c862f764fd81495424b1664efa8728a1f98cedcd8c0ec30797fce'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verified_release(root, installation, arch):
    manifest = root / 'SHA256SUMS'
    if sha(manifest.read_bytes()) != MANIFEST_SHA:
        raise ValueError('release manifest differs from reviewed digest')
    expected = {}
    for line in manifest.read_text().splitlines():
        digest, name = line.split(None, 1)
        if name in expected:
            raise ValueError('duplicate manifest entry')
        expected[name] = digest
    for name in ['SHA256SUMS', 'release.json']:
        check = subprocess.run(['gh', 'attestation', 'verify', str(root / name), '--repo', 'pillars-infra/network-gitops', '--format', 'json'], capture_output=True, text=True, timeout=120)
        if check.returncode:
            raise ValueError('release attestation failed; no fallback')
        result = json.loads(check.stdout)
        if not result:
            raise ValueError('release attestation missing')
    metadata = json.loads((root / 'release.json').read_text())
    if (sha((root / 'release.json').read_bytes()) != expected['release.json'] or metadata['release'] != RELEASE
            or metadata['sourceCommit'] != SOURCE or metadata['installerImage'] != INSTALLER or metadata['taskImage'] != TASK):
        raise ValueError('release identity differs from reviewed tuple')
    archive = installation / ('pillars-installer-linux-' + arch + '.tar.gz')
    if sha(archive.read_bytes()) != expected[archive.name]:
        raise ValueError('native archive digest mismatch')
    with tarfile.open(archive, 'r:gz') as tar:
        members = [m for m in tar if m.isfile() and Path(m.name).name == 'pillars-installer']
        if len(members) != 1 or tar.extractfile(members[0]).read() != (installation / 'pillars-installer').read_bytes():
            raise ValueError('native binary differs from verified archive')
    lock = installation / 'profiles/lock.json'
    if sha(lock.read_bytes()) != expected['profiles/lock.json']:
        raise ValueError('catalog digest mismatch')
    catalog = json.loads(lock.read_text())
    if catalog.get('localOnly') is not False or catalog['taskImage'] != TASK:
        raise ValueError('only reviewed public product catalog allowed')
    for component in catalog['components']:
        if 'bundleUrl' in component:
            name = component['bundleUrl'].rsplit('/', 1)[-1]
            if component['bundleUrl'] != 'https://github.com/pillars-infra/network-gitops/releases/download/' + RELEASE + '/' + name:
                raise ValueError('bundle URL outside reviewed release')
            if component['bundleSha256'] != 'sha256:' + expected[name]:
                raise ValueError('bundle digest differs from reviewed manifest')
    return expected['profiles/lock.json']


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['plan', 'reconcile'])
    for name in ['release-dir', 'installation-dir', 'kubeconfig', 'config', 'state-dir', 'receipt']:
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--expect-digest')
    p.add_argument('--approve', action='store_true')
    p.add_argument('--docker-network', help='explicit isolated runner network; no default platform target')
    p.add_argument('--arch', choices=['amd64', 'arm64'], default='arm64' if platform.machine() in ['arm64', 'aarch64'] else 'amd64')
    a = p.parse_args()
    if a.action == 'reconcile' and (not a.approve or not a.expect_digest or len(a.expect_digest) != 64 or any(x not in '0123456789abcdef' for x in a.expect_digest)):
        p.error('reconcile requires explicit --approve and reviewed --expect-digest')
    if a.action == 'plan' and (a.approve or a.expect_digest):
        p.error('plan does not accept approval')
    lock_sha = verified_release(a.release_dir.resolve(), a.installation_dir.resolve(), a.arch)
    config = json.loads(a.config.read_text())
    if 'kubeconfig' in config:
        p.error('credentials belong in caller kubeconfig file')
    native = ['plan' if a.action == 'plan' else 'install']
    a.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    a.receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if a.docker_network:
        # The caller chooses identity and target. Mount exact files, never the platform inventory.
        cmd = ['docker', 'run', '--rm', '--network', a.docker_network, '--entrypoint', '/native/pillars-installer',
               '-e', 'PILLARS_PROFILE_LOCK=/native/profiles/lock.json', '-e', 'PILLARS_PROFILE_LOCK_SHA256=' + lock_sha,
               '-v', str(a.installation_dir.resolve()) + ':/native:ro',
               '-v', str(a.kubeconfig.resolve()) + ':/caller/kubeconfig:ro', '-v', str(a.config.resolve()) + ':/caller/config.json:ro',
               '-v', str(a.state_dir.resolve()) + ':/state', '-v', str(a.receipt.parent.resolve()) + ':/receipt', INSTALLER,
               *native, '--kubeconfig', '/caller/kubeconfig', '--config', '/caller/config.json', '--state-dir', '/state', '--receipt', '/receipt/' + a.receipt.name]
    else:
        cmd = [str(a.installation_dir.resolve() / 'pillars-installer'), *native, '--kubeconfig', str(a.kubeconfig.resolve()), '--config', str(a.config.resolve()), '--state-dir', str(a.state_dir.resolve()), '--receipt', str(a.receipt.resolve())]
    if a.action == 'reconcile':
        cmd += ['--approve', '--expect-digest', a.expect_digest]
    env = dict(os.environ, PILLARS_PROFILE_LOCK=str(a.installation_dir.resolve() / 'profiles/lock.json'), PILLARS_PROFILE_LOCK_SHA256=lock_sha)
    result = subprocess.run(cmd, env=env, check=False)
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
