"""Fixed read-only release-projection consumer; no arbitrary URL, object or command."""
from __future__ import annotations
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import urllib.error
import urllib.request

NAMESPACE = 'api-conformance-runners'
RELEASE = 'api-conformance-runner-projection'
CONFIGMAP = 'api-conformance-runner-projection-contract'
STATE = 're8ch-release-state-api-conformance-runner-projection'
SERVICE_ACCOUNT = 'release-projection-consumer'
IMAGE = 'python:3.13-alpine@sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d'
DIGEST = r'sha256:[0-9a-f]{64}'
FIELDS = {'transactionDigest', 'attemptId', 'artifactDigest', 'payloadDigest', 'clusterBindingDigest'}


def request(run):
    spec = run.get('spec', {})
    expected = spec.get('releaseProjection', {})
    if (spec.get('mode') != 'probe' or spec.get('targetRef') != 'release-projection'
            or spec.get('trigger') != 'manual' or set(expected) != FIELDS
            or not re.fullmatch(r'[0-9a-f]{40}', spec.get('commit', ''))
            or spec.get('imageDigest') != IMAGE.rsplit('@', 1)[1]
            or not re.fullmatch(r'attempt_[0-9a-f]{64}', expected.get('attemptId', ''))
            or any(not re.fullmatch(DIGEST, expected.get(k, '')) for k in FIELDS - {'attemptId'})
            or not run.get('metadata', {}).get('uid')
            or not run['metadata'].get('creationTimestamp')):
        raise ValueError('invalid fixed release projection probe')
    return {**expected, 'runUid': run['metadata']['uid'], 'runCreatedAt': run['metadata']['creationTimestamp']}


def consume(expected, fetch, now):
    projection = fetch('configmaps', CONFIGMAP)
    envelope = fetch('configmaps', STATE)
    if (projection.get('metadata', {}).get('name') != CONFIGMAP
            or projection['metadata'].get('namespace') != NAMESPACE
            or projection.get('data', {}).get('authority') != 'flux-system-policy-boundary'
            or envelope.get('metadata', {}).get('name') != STATE
            or envelope['metadata'].get('namespace') != NAMESPACE):
        raise ValueError('projection consumer contract differs')
    accepted = json.loads(envelope.get('data', {}).get('accepted-state.json', '{}'))
    if (accepted.get('releaseId') != RELEASE or accepted.get('clusterRef', 're8ch') != 're8ch'
            or accepted.get('appliedDigest') != expected['artifactDigest']
            or accepted.get('acceptedDigest', accepted.get('healthyDigest')) != expected['artifactDigest']
            or accepted.get('payloadDigest') != expected['payloadDigest']
            or accepted.get('blocked') is not False or accepted.get('suspended', False)):
        raise ValueError('projection consumer accepted artifact differs')
    try:
        fetch('secrets', 'release-projection-negative-probe')
    except urllib.error.HTTPError as error:
        if error.code != 403:
            raise ValueError('negative authorization response is not forbidden') from None
    else:
        raise ValueError('consumer unexpectedly authorized for Secret access')
    return {'kind': 'release-projection', **expected, 'observedAt': now(),
            'schemaHash': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'readbackPassed': True, 'invocationPassed': True, 'denialPassed': True}


def main():
    expected = json.loads(os.environ['PROBE_REQUEST'])
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    token = Path('/var/run/secrets/kubernetes.io/serviceaccount/token').read_text().strip()
    context = ssl.create_default_context(cafile='/var/run/secrets/kubernetes.io/serviceaccount/ca.crt')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    origin = 'https://' + os.environ['KUBERNETES_SERVICE_HOST'] + ':' + os.environ['KUBERNETES_SERVICE_PORT_HTTPS']
    def fetch(resource, name):
        req = urllib.request.Request(origin + '/api/v1/namespaces/' + NAMESPACE + '/' + resource + '/' + name,
                                     headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'})
        with opener.open(req, timeout=10) as response:
            return json.loads(response.read(256 * 1024))
    result = {'kind': 'release-projection', **expected, 'startedAt': started, 'status': 'failed'}
    code = 1
    try:
        result.update(consume(expected, fetch, lambda: dt.datetime.now(dt.timezone.utc).isoformat()), status='passed')
        code = 0
    except Exception:
        result['reason'] = 'bounded_consumer_probe_failed'
    payload = json.dumps(result, sort_keys=True)
    Path('/dev/termination-log').write_text(payload)
    print(payload, flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
