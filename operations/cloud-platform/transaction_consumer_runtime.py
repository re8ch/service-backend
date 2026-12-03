"""Run the fixed read-only sandbox consumer through the existing conformance controller."""
import contextlib
import datetime as dt
import json
import time

API = 'apiconformanceruns.conformance.re8ch.com'
NAMESPACE = 'api-conformance-system'
IMAGE_DIGEST = 'sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d'


def collect(service, inputs, transaction_digest, attempt, *, deadline_seconds=0, clock=time.monotonic, sleep=time.sleep):
    if (inputs['releaseId'] != 'api-conformance-runner-projection' or inputs['clusterRef'] != 're8ch'
            or inputs['namespace'] != 'api-conformance-runners'
            or inputs.get('consumerExpectation', {}).get('kind') != 'release-projection'):
        raise ValueError('fixed sandbox consumer profile required')
    expected = {'transactionDigest': transaction_digest, 'attemptId': attempt['id'],
                'artifactDigest': inputs['artifact']['reference'].rsplit('@', 1)[1],
                'payloadDigest': inputs['artifact']['payloadDigest'], 'clusterBindingDigest': inputs['clusterBindingDigest']}
    name = 'release-projection-' + attempt['id'].removeprefix('attempt_')[:32]
    spec = {'targetRef': 'release-projection', 'mode': 'probe', 'trigger': 'manual',
            'commit': inputs['artifact']['sourceCommit'], 'imageDigest': IMAGE_DIGEST, 'releaseProjection': expected}
    desired = {'apiVersion': 'conformance.re8ch.com/v1alpha1', 'kind': 'APIConformanceRun',
               'metadata': {'name': name, 'namespace': NAMESPACE}, 'spec': spec}
    selected = (service.for_cluster(inputs['clusterRef'], expected_digest=inputs['clusterBindingDigest'].removeprefix('sha256:'))
                if hasattr(service, 'for_cluster') else contextlib.nullcontext((service, {})))
    with selected as (target, _):
        def get():
            result = target.kubectl_exec(['get', API, name, '-n', NAMESPACE, '-o', 'json', '--ignore-not-found=true'], timeout=3)
            if result.get('exitCode') or result.get('truncated'):
                raise ValueError('consumer run read unavailable; do not resubmit')
            return json.loads(result['stdout']) if result.get('stdout', '').strip() else None
        run = get()
        if run is None:
            created = target.kubectl_exec(['create', '-f', '-', '-o', 'json'], stdin=json.dumps(desired), timeout=3)
            run = get() if created.get('exitCode') else json.loads(created['stdout'])
        if run is None or run.get('spec') != spec or run.get('metadata', {}).get('name') != name or run['metadata'].get('namespace') != NAMESPACE:
            raise ValueError('consumer run identity differs')
        uid, created_at = run['metadata'].get('uid'), run['metadata'].get('creationTimestamp')
        if not uid or not created_at:
            raise ValueError('consumer run identity unavailable')
        end = clock() + deadline_seconds
        while True:
            if run.get('metadata', {}).get('uid') != uid or run.get('spec') != spec:
                raise ValueError('consumer run changed')
            status = run.get('status', {})
            if status.get('phase') == 'Succeeded':
                proof = status.get('releaseProjectionProof', {})
                if (proof.get('kind') != 'release-projection' or proof.get('status') != 'passed'
                        or proof.get('runUid') != uid or proof.get('runCreatedAt') != created_at
                        or proof.get('schemaHash') != inputs['consumerExpectation']['schemaHash']
                        or proof.get('sourceCommit') != inputs['artifact']['sourceCommit']
                        or proof.get('jobUid') != status.get('jobUid')
                        or any(proof.get(k) != v for k, v in expected.items())
                        or any(proof.get(k) is not True for k in ('readbackPassed', 'invocationPassed', 'denialPassed'))):
                    raise ValueError('consumer proof differs from exact run')
                return {'transactionDigest': transaction_digest, 'attemptId': attempt['id'],
                        'observedAt': proof['observedAt'], 'readback': True, 'consumerProbe': True,
                        'negativeAuthorizationProbe': True, 'evidenceRef': 'apiconformance://' + NAMESPACE + '/' + name + '/' + uid,
                        'consumer': proof}
            if status.get('phase') in {'Failed', 'Rejected', 'Cancelled'}:
                raise ValueError('consumer probe failed')
            if clock() >= end:
                return {'pending': True, 'runRef': 'apiconformance://' + NAMESPACE + '/' + name + '/' + uid}
            sleep(min(2, max(0, end - clock())))
            run = get()
            if run is None:
                raise ValueError('consumer run disappeared')
