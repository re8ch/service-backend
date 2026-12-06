#!/usr/bin/env python3
"""Reviewed integration: platform intent delegates to the independent Rust owner.

No manifests, Kubernetes writes, credential substitution or legacy SSA fallback.
"""
import argparse
import base64
import tempfile
from urllib.parse import urlsplit
import yaml
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import tarfile

RELEASE = 'installer-v0.1.0-candidate.3'
SOURCE = '9e77eb25e39c74686d67f3755974340064b39c3f'
MANIFEST_SHA = '66e9a69bd296776bb015e30ff0a6bee92acab71a39d11728ba7f600ad8f94e2f'
INSTALLER = 'ghcr.io/pillars-infra/pillars-installer@sha256:35bf3309c1fe61695c9b6bba083bc10174d19286200f396e606c7ef0708d356b'
TASK = 'ghcr.io/pillars-infra/pillars-task@sha256:e9be017febde70eef527010f674a281b61c65b0164df5a81a9017b53d0ad7eb7'
NATIVE_PROGRAMS = ('pillars-installer', 'pillars-task', 'pillars-adoption')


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
    # The reviewed manifest digest is the runtime trust anchor. Its release-time
    # provenance is verified during prepare/CI, not via an implicit user account.
    metadata = json.loads((root / 'release.json').read_text())
    if (sha((root / 'release.json').read_bytes()) != expected['release.json'] or metadata['release'] != RELEASE
            or metadata['sourceCommit'] != SOURCE or metadata['installerImage'] != INSTALLER or metadata['taskImage'] != TASK):
        raise ValueError('release identity differs from reviewed tuple')
    if metadata.get('customerProfile') != 'customer' or metadata.get('adoptionProfile') != 'legacy-adoption':
        raise ValueError('reviewed release lacks explicit customer/adoption capabilities')
    for program in NATIVE_PROGRAMS:
        archive = program + '-linux-' + arch + '.tar.gz'
        declared = [x for x in metadata.get('nativeAssets', []) if x.get('program') == program and x.get('os') == 'linux' and x.get('architecture') == arch]
        if len(declared) != 1 or declared[0].get('asset') != archive or declared[0].get('sha256') != expected.get(archive):
            raise ValueError('native asset declaration differs from reviewed manifest')
        verified_native_binary(root, installation, arch, program)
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


def verified_native_binary(root, installation, arch, program):
    if program not in NATIVE_PROGRAMS:
        raise ValueError('unsupported native program')
    manifest = (root / 'SHA256SUMS').read_bytes()
    if sha(manifest) != MANIFEST_SHA:
        raise ValueError('release manifest differs from reviewed digest')
    expected = {}
    for line in manifest.decode().splitlines():
        digest, name = line.split(None, 1)
        if name in expected:
            raise ValueError('duplicate manifest entry')
        expected[name] = digest
    archive = installation / (program + '-linux-' + arch + '.tar.gz')
    if archive.name not in expected or not archive.is_file() or sha(archive.read_bytes()) != expected[archive.name]:
        raise ValueError('reviewed native asset unavailable or digest mismatch; no installer fallback')
    with tarfile.open(archive, 'r:gz') as tar:
        members = tar.getmembers()
        if sorted(x.name for x in members) != ['LICENSE', program] or any(not x.isfile() for x in members):
            raise ValueError('unexpected native archive contents')
        binary = next(x for x in members if x.name == program)
        if tar.extractfile(binary).read() != (installation / program).read_bytes():
            raise ValueError('native binary differs from verified archive')
    return installation / program


def verified_adoption_binary(root, installation, arch):
    # One-time adoption is a distinct owner program, never ordinary install fallback.
    return verified_native_binary(root, installation, arch, 'pillars-adoption')


def project_kubeconfig(path, server_override=''):
    """Flatten supported current-context file references without changing identity.

    No exec, auth-provider, impersonation or HTTP broker relay is executed/adopted.
    Caller writes these bytes only to a scoped 0600 temporary file.
    """
    path = Path(path).resolve()
    document = yaml.safe_load(path.read_text())
    context_name = document['current-context']
    context = next(x for x in document['contexts'] if x['name'] == context_name)['context']
    cluster_name, user_name = context['cluster'], context['user']
    cluster = dict(next(x for x in document['clusters'] if x['name'] == cluster_name)['cluster'])
    user = dict(next(x for x in document['users'] if x['name'] == user_name)['user'])
    if cluster.get('insecure-skip-tls-verify') or any(x in cluster for x in ['proxy-url', 'tls-server-name']):
        raise ValueError('unsupported cluster TLS/proxy semantics; explicit native-compatible identity required')
    if any(x in user for x in ['exec', 'auth-provider', 'as', 'as-groups', 'username', 'password']):
        raise ValueError('credential plugins/impersonation/basic auth unsupported; no credential replacement')
    if urlsplit(cluster['server']).scheme != 'https':
        raise ValueError('HTTP broker relay kubeconfig unsupported; no target override fallback')
    server = server_override or cluster['server']
    endpoint = urlsplit(server)
    if endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
        raise ValueError('native product requires the exact reviewed HTTPS endpoint; HTTP broker relay unsupported')
    cluster['server'] = server
    def read(reference):
        file = Path(reference)
        if not file.is_absolute():
            file = path.parent / file
        value = file.read_bytes()
        if not value or len(value) > 1024 * 1024:
            raise ValueError('credential file absent, empty or exceeds bound')
        return value
    for target, keys in [(cluster, ['certificate-authority']), (user, ['client-certificate', 'client-key'])]:
        for key in keys:
            if key + '-data' not in target and key in target:
                target[key + '-data'] = base64.b64encode(read(target[key])).decode()
            target.pop(key, None)
    if 'tokenFile' in user:
        if user.get('token'):
            raise ValueError('ambiguous token and tokenFile; review one credential source')
        user['token'] = read(user.pop('tokenFile')).decode().strip()
    if not cluster.get('certificate-authority-data') or not (user.get('token') or (user.get('client-certificate-data') and user.get('client-key-data'))):
        raise ValueError('native-compatible CA and identity are required')
    return json.dumps({'apiVersion': 'v1', 'kind': 'Config', 'current-context': context_name,
                       'clusters': [{'name': cluster_name, 'cluster': cluster}],
                       'users': [{'name': user_name, 'user': user}],
                       'contexts': [{'name': context_name, 'context': context}]}).encode()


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
    adoption = config.get('profile') == 'legacy-adoption'
    program = 'pillars-adoption' if adoption else 'pillars-installer'
    if adoption:
        verified_adoption_binary(a.release_dir.resolve(), a.installation_dir.resolve(), a.arch)
        if a.docker_network:
            p.error('adoption requires native runtime; no Docker-host execution')
    effective_server = getattr(a.kubeconfig, 'server_override', os.environ.get('KUBERNETES_SERVER_OVERRIDE', ''))
    projected = project_kubeconfig(a.kubeconfig, effective_server)
    with tempfile.TemporaryDirectory(prefix='network-product-identity-') as directory:
        private = Path(directory) / 'kubeconfig'
        descriptor = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(projected)
        a.kubeconfig = private
        native = ['plan' if a.action == 'plan' else ('reconcile' if adoption else 'install')]
        a.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if a.state_dir.is_symlink() or stat.S_IMODE(a.state_dir.stat().st_mode) & 0o077:
            raise ValueError('native state directory must be private, mode 0700')
        a.receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if a.docker_network:
            # The caller chooses identity and target. Mount exact files, never the platform inventory.
            cmd = ['docker', 'run', '--rm', '--network', a.docker_network, '--entrypoint', '/native/pillars-installer',
                   '-e', 'PILLARS_BUNDLE_CACHE_DIR=/native/bundle-cache', '-e', 'PILLARS_PROFILE_LOCK=/native/profiles/lock.json', '-e', 'PILLARS_PROFILE_LOCK_SHA256=' + lock_sha,
                   '-v', str(a.installation_dir.resolve()) + ':/native:ro',
                   '-v', str(a.kubeconfig.resolve()) + ':/caller/kubeconfig:ro', '-v', str(a.config.resolve()) + ':/caller/config.json:ro',
                   '-v', str(a.state_dir.resolve()) + ':/state', '-v', str(a.receipt.parent.resolve()) + ':/receipt', INSTALLER,
                   *native, '--kubeconfig', '/caller/kubeconfig', '--config', '/caller/config.json', '--state-dir', '/state', '--receipt', '/receipt/' + a.receipt.name]
        else:
            cmd = [str(a.installation_dir.resolve() / program), *native, '--kubeconfig', str(a.kubeconfig.resolve()), '--config', str(a.config.resolve()), '--state-dir', str(a.state_dir.resolve()), '--receipt', str(a.receipt.resolve())]
        if a.action == 'reconcile':
            cmd += ['--approve', '--expect-digest', a.expect_digest]
        env = dict(os.environ, PILLARS_PROFILE_LOCK=str(a.installation_dir.resolve() / 'profiles/lock.json'), PILLARS_PROFILE_LOCK_SHA256=lock_sha, PILLARS_BUNDLE_CACHE_DIR=str(a.installation_dir.resolve() / 'bundle-cache'))
        result = subprocess.run(cmd, env=env, check=False)
        raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
