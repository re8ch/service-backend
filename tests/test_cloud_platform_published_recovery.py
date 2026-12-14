import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('recover', ROOT / 'operations/mcp-conformance/recover-published-image.py')
recover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recover)
SOURCE = 'a' * 40
DIGEST = 'sha256:' + 'b' * 64


def original():
    return {'id': 123, 'name': 'cloud-platform-release', 'path': '.github/workflows/cloud-platform-release.yml',
            'head_branch': 'main', 'head_sha': SOURCE, 'status': 'completed', 'conclusion': 'failure',
            'event': 'push', 'repository': {'full_name': 're8ch/service-backend'}}


def test_failed_run_recovery_requires_exact_authority_and_push_evidence():
    jobs = [{'name': 'validate', 'conclusion': 'success'}, {'name': 'release', 'conclusion': 'failure'}]
    log = f'{SOURCE}: digest: {DIGEST} size: 857\nERROR: not found'
    def check(run=original(), js=jobs, text=log, source=SOURCE, digest=DIGEST):
        return recover.verify(run, js, text, 're8ch/service-backend', '123', source, digest)
    assert check()['originalRunConclusion'] == 'failure'
    for key, value in [('head_sha', 'c' * 40), ('head_branch', 'feature'), ('path', '.github/workflows/other.yml'),
                       ('conclusion', 'success'), ('event', 'pull_request'), ('repository', {'full_name': 'foreign/repo'})]:
        run = copy.deepcopy(original()); run[key] = value
        with pytest.raises(ValueError): check(run=run)
    with pytest.raises(ValueError): check(js=[{'name': 'validate', 'conclusion': 'failure'}, jobs[1]])
    with pytest.raises(ValueError): check(text=log.replace(DIGEST, 'sha256:' + 'c' * 64))
    with pytest.raises(ValueError): check(text=f'{SOURCE}: digest: {DIGEST} size: 857')


@pytest.mark.parametrize('permanent', [False, True])
def test_readback_retry_never_rebuilds_successfully_pushed_source(tmp_path, permanent):
    subject = 'sha256:' + 'b' * 64
    index = {'manifests': [{'digest': subject, 'platform': {'os': 'linux', 'architecture': 'amd64'}},
                          {'annotations': {'vnd.docker.reference.type': 'attestation-manifest',
                                           'vnd.docker.reference.digest': subject}}]}
    raw = json.dumps(index)
    digest = 'sha256:' + hashlib.sha256(raw.encode()).hexdigest()
    (tmp_path / 'index').write_text(raw)
    (tmp_path / 'provenance').write_text(json.dumps({'SLSA': {'buildType': 'https://mobyproject.org/buildkit@v1',
        'metadata': {'https://mobyproject.org/buildkit@v1#metadata': {'vcs': {'revision': SOURCE}, 'source': {'infos': [{}]}}}}}))
    (tmp_path / 'sbom').write_text(json.dumps({'SPDX': {'spdxVersion': 'SPDX-2.3', 'packages': [{}]}}))
    bin_dir = tmp_path / 'bin'; bin_dir.mkdir()
    docker = bin_dir / 'docker'
    docker.write_text('''#!/usr/bin/env python3
import os,sys,pathlib
p=pathlib.Path(os.environ['FIXTURE']);a=sys.argv[1:]
with (p/'calls').open('a')as f:f.write(' '.join(a)+'\\n')
if a[:2]==['buildx','build']:pass
elif a and a[0]=='push':print('tag: digest: '+os.environ['FIXTURE_DIGEST']+' size: 857')
elif a[:2]==['info','--format']:print('[["driver-type","io.containerd.snapshotter.v1"]]')
elif a[:3]==['buildx','imagetools','inspect']:
 c=p/'reads';n=int(c.read_text())+1 if c.exists()else 1;c.write_text(str(n))
 if '--raw'in a and (os.environ['PERMANENT']=='1'or n<=2):sys.exit(1)
 print((p/('index'if '--raw'in a else 'provenance'if 'Provenance'in a[-1]else 'sbom')).read_text(),end='')
'''); docker.chmod(0o755)
    sleep = bin_dir / 'sleep'; sleep.write_text('#!/bin/sh\nexit 0\n'); sleep.chmod(0o755)
    env = dict(os.environ, PATH=str(bin_dir) + ':' + os.environ['PATH'], FIXTURE=str(tmp_path), FIXTURE_DIGEST=digest,
        PERMANENT=str(int(permanent)), GITHUB_SHA=SOURCE, TENANT_IMAGE_REPOSITORY='example.invalid/runtime',
        TENANT_IMAGE_SKIP_FINALIZE='1', TENANT_IMAGE_DOCKER_PUSH='1', TENANT_IMAGE_REQUIRE_ATTESTATIONS='1',
        TENANT_IMAGE_ARTIFACT_NAME='fixture', TENANT_IMAGE_PUSH_ATTEMPTS='1',
        IMAGE_REGISTRY_USERNAME='fixture', IMAGE_REGISTRY_PASSWORD='fixture')
    env.pop('GITHUB_ACTIONS', None)
    result = subprocess.run(['bash', str(ROOT / 'operations/mcp-conformance/release-tenant-infrastructure.sh')],
                            cwd=tmp_path, env=env, capture_output=True, text=True)
    assert (result.returncode != 0) == permanent, result.stdout + result.stderr
    calls = (tmp_path / 'calls').read_text().splitlines()
    assert sum(c.startswith('buildx build ') for c in calls) == 1
    assert sum(c.startswith('push ') for c in calls) == 1
    assert all('@' + digest in c for c in calls if c.startswith('buildx imagetools inspect '))
    assert (tmp_path / 'fixture.image').read_text().strip() == 'example.invalid/runtime@' + digest
