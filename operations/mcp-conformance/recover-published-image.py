#!/usr/bin/env python3
"""Attest a narrowly identified post-push failure; never turn it into run success."""
import argparse
import json
import re
import subprocess
from pathlib import Path


def verify(run, jobs, log, repository, run_id, source, digest):
    if repository != 're8ch/service-backend' or not re.fullmatch(r'[0-9]+', run_id):
        raise ValueError('Recovery repository/run invalid')
    if not re.fullmatch(r'[0-9a-f]{40}', source) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
        raise ValueError('Recovery source/digest invalid')
    expected = {'id': int(run_id), 'name': 'cloud-platform-release', 'path': '.github/workflows/cloud-platform-release.yml',
                'head_branch': 'main', 'head_sha': source, 'status': 'completed', 'conclusion': 'failure'}
    if any(run.get(k) != v for k, v in expected.items()) or run.get('repository', {}).get('full_name') != repository:
        raise ValueError('Original failed run identity does not match recovery request')
    if run.get('event') not in ('push', 'workflow_dispatch'):
        raise ValueError('Original run was not an authorized main publication')
    validate = [j for j in jobs if j['name'] == 'validate' and j['conclusion'] == 'success']
    release = [j for j in jobs if j['name'] == 'release' and j['conclusion'] == 'failure']
    if len(validate) != 1 or len(release) != 1:
        raise ValueError('Original validate/release job evidence missing')
    push = re.escape(source) + r': digest: ' + re.escape(digest) + r' size: [0-9]+'
    if not re.search(push, log) or 'not found' not in log:
        raise ValueError('Original successful push and subsequent readback failure not demonstrated')
    return {'repository': repository, 'originalRunId': run_id, 'source': source, 'digest': digest,
            'originalRunConclusion': 'failure', 'originalValidateConclusion': 'success',
            'recoveryRequiresRegistryEvidence': True}


def main():
    p = argparse.ArgumentParser()
    for name in ('repository', 'run', 'source', 'digest', 'output'):
        p.add_argument('--' + name, required=True)
    a = p.parse_args()
    def api(path):
        return json.loads(subprocess.check_output(['gh', 'api', path]))
    run = api(f'repos/{a.repository}/actions/runs/{a.run}')
    jobs = api(f'repos/{a.repository}/actions/runs/{a.run}/jobs?per_page=100')['jobs']
    release = next((j for j in jobs if j['name'] == 'release'), None)
    if not release:
        raise SystemExit('Original release job missing')
    # GitHub returns masked logs; never publish or print their raw contents.
    log = subprocess.check_output(['gh', 'run', 'view', a.run, '--repo', a.repository,
                                   '--job', str(release['id']), '--log'], text=True)
    result = verify(run, jobs, log, a.repository, a.run, a.source, a.digest)
    subprocess.run(['git', 'merge-base', '--is-ancestor', a.source, 'HEAD'], check=True)
    Path(a.output).write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
