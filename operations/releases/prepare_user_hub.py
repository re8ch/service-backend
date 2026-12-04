"""Package the reviewed, already-validated User Hub website for its existing image builder."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import zipfile
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / 'operations/releases/user-hub/payload-lock.json'
WEBROOT = '/usr/share/nginx/user-hub-release'


def sha(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def public_files(source):
    files = {}
    for path in sorted((source / 'public').rglob('*')):
        relative = path.relative_to(source / 'public')
        if path.is_symlink() or any(part.startswith('.') for part in relative.parts):
            raise ValueError('unreviewed public file type or hidden path')
        if path.is_file():
            files[relative.as_posix()] = path.read_bytes()
    if not {'index.html', 'app.js', 'qrcode.js'}.issubset(files):
        raise ValueError('validated public website is incomplete')
    return files



def verify_artifact(archive, lock_path=LOCK):
    """Audit the original Actions download once without GitHub credentials or execution."""
    lock = json.loads(Path(lock_path).read_text())
    archive = Path(archive)
    if sha(archive.read_bytes()) != lock['validation']['artifactDigest']:
        raise ValueError('validated Actions artifact digest differs')
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        if len(names) != len(set(names)) or bundle.read('revision').decode().strip() != lock['revision']:
            raise ValueError('validated Actions artifact revision or inventory differs')
        rows = []
        for name in sorted(names):
            if not name.startswith('public/') or name.endswith('/'):
                continue
            relative = Path(name).relative_to('public')
            if '..' in relative.parts or any(part.startswith('.') for part in relative.parts):
                raise ValueError('validated Actions artifact path differs')
            rows.append([relative.as_posix(), sha(bundle.read(name))])
    if sha(canonical(rows)) != lock['publicTreeDigest']:
        raise ValueError('validated Actions artifact public tree differs')
    return lock['publicTreeDigest']


def prepare(source, output, *, lock_path=LOCK):
    source, output = Path(source).resolve(), Path(output).resolve()
    lock = json.loads(Path(lock_path).read_text())
    revision = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    if revision != lock['revision']:
        raise ValueError('User Hub source differs from the reviewed validated revision')
    raw = public_files(source)
    if sha(canonical([[name, sha(data)] for name, data in raw.items()])) != lock['publicTreeDigest']:
        raise ValueError('public files differ from the validated website artifact')
    for name, expected in lock['configurationDigests'].items():
        path = source / name
        if path.is_symlink() or sha(path.read_bytes()) != expected:
            raise ValueError('User Hub container or publisher configuration differs')
    if output.exists() and any(output.iterdir()):
        raise ValueError('prepared build context must be empty')
    if source == output or source in output.parents or output in source.parents:
        raise ValueError('build context must be isolated from the source checkout')
    # Reuse exactly the validated publisher's existing content-versioning function;
    # loading its SDK or executing its cloud publication entrypoint is unnecessary.
    publisher = ast.parse((source / 'scripts/publish_cos.py').read_text())
    function = [node for node in publisher.body if isinstance(node, ast.FunctionDef) and node.name == 'versioned_index']
    if len(function) != 1:
        raise ValueError('reviewed static versioning function is unavailable')
    namespace = {'re': re, 'hashlib': hashlib}
    exec(compile(ast.Module(body=function, type_ignores=[]), 'reviewed-versioned-index', 'exec'), namespace)
    contents = dict(raw)
    contents['app.js'] = raw['qrcode.js'] + b'\n' + raw['app.js']
    contents['index.html'] = namespace['versioned_index'](contents)
    output.mkdir(parents=True, exist_ok=True)
    for name, data in contents.items():
        path = output / 'public' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    configuration = {}
    for name in ['Dockerfile', 'nginx-main.conf', 'nginx.conf']:
        data = (source / name).read_bytes()
        if name in {'Dockerfile', 'nginx.conf'}:
            if b'/usr/share/nginx/html' not in data:
                raise ValueError('reviewed legacy webroot is unavailable')
            data = data.replace(b'/usr/share/nginx/html', WEBROOT.encode())
        (output / name).write_bytes(data)
        configuration[name] = sha(data)
    evidence = {'schemaVersion': lock['schemaVersion'], 'repository': lock['repository'],
        'revision': revision, 'validation': lock['validation'], 'publicTreeDigest': lock['publicTreeDigest'],
        'preparedTreeDigest': sha(canonical([[name, sha(data)] for name, data in sorted(contents.items())])),
        'indexDigest': sha(contents['index.html']), 'appDigest': sha(contents['app.js']),
        'webroot': WEBROOT, 'preparedConfigurationDigests': configuration,
        'files': {name: sha(data) for name, data in sorted(contents.items())}}
    evidence['criticalFiles'] = {name: sha(contents[name]) for name in ['index.html', 'app.js', 'platform-users.js', 'qrcode.js', 'style.css'] if name in contents}
    evidence['buildConfigDigest'] = sha(canonical({'public': evidence['preparedTreeDigest'], 'configuration': configuration}))
    if lock.get('packaging') and any(evidence.get(key) != value for key, value in lock['packaging'].items()):
        raise ValueError('prepared payload or container configuration differs from the reviewed lock')
    (output / 'payload-evidence.json').write_bytes(canonical(evidence) + b'\n')
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--validated-artifact', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.validated_artifact:
        print(verify_artifact(args.validated_artifact))
        return
    if not args.source or not args.output:
        parser.error('source and output are required for packaging')
    evidence = prepare(args.source, args.output)
    print(json.dumps({key: evidence[key] for key in ['revision', 'publicTreeDigest', 'preparedTreeDigest', 'indexDigest', 'appDigest', 'buildConfigDigest']}, sort_keys=True))


if __name__ == '__main__':
    main()
