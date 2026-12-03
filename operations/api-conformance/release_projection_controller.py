"""Use the existing conformance execution controller for one fixed reader probe."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re

from release_projection_probe import IMAGE, NAMESPACE, SERVICE_ACCOUNT, request


def submit(run, kube, patch):
    expected = request(run)
    name = run['metadata']['name']
    if not re.fullmatch(r'[a-z0-9]([-a-z0-9]*[a-z0-9])?', name) or len(name) > 63:
        raise ValueError('invalid probe run name')
    patch('apiconformanceruns', name, {'phase': 'Starting', 'startedAt': dt.datetime.now(dt.timezone.utc).isoformat()})
    source = Path(__file__).with_name('release_projection_probe.py').read_text()
    # The sealed source is projected by reviewed controller ConfigMap, never caller code.
    command = "import pathlib; p=pathlib.Path('/tmp/release_projection_probe.py'); p.write_text(" + repr(source) + "); exec(compile(p.read_text(),str(p),'exec'),{'__name__':'__main__','__file__':str(p)})"
    labels = {'conformance.re8ch.com/run': name, 'conformance.re8ch.com/profile': 'release-projection'}
    job = {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': {'name': name, 'namespace': NAMESPACE, 'labels': labels},
           'spec': {'suspend': True, 'backoffLimit': 0, 'activeDeadlineSeconds': 90, 'ttlSecondsAfterFinished': 3600,
                    'template': {'metadata': {'labels': labels}, 'spec': {
                        'serviceAccountName': SERVICE_ACCOUNT, 'automountServiceAccountToken': True,
                        'restartPolicy': 'Never', 'securityContext': {'runAsNonRoot': True, 'runAsUser': 65532,
                        'runAsGroup': 65532, 'seccompProfile': {'type': 'RuntimeDefault'}},
                        'containers': [{'name': 'runner', 'image': IMAGE, 'command': ['python', '-c', command],
                            'env': [{'name': 'PROBE_REQUEST', 'value': json.dumps(expected, sort_keys=True)}],
                            'resources': {'requests': {'cpu': '10m', 'memory': '32Mi'}, 'limits': {'cpu': '100m', 'memory': '64Mi'}},
                            'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                                'capabilities': {'drop': ['ALL']}},
                            'volumeMounts': [{'name': 'tmp', 'mountPath': '/tmp'}]}],
                        'volumes': [{'name': 'tmp', 'emptyDir': {'sizeLimit': '1Mi'}}]}}}}
    created = kube('POST', '/apis/batch/v1/namespaces/' + NAMESPACE + '/jobs', job)
    policy = {'apiVersion': 'cilium.io/v2', 'kind': 'CiliumNetworkPolicy',
              'metadata': {'name': name, 'namespace': NAMESPACE, 'ownerReferences': [{'apiVersion': 'batch/v1',
                  'kind': 'Job', 'name': name, 'uid': created['metadata']['uid'], 'controller': True, 'blockOwnerDeletion': True}]},
              'spec': {'endpointSelector': {'matchLabels': {'conformance.re8ch.com/run': name}},
                       'egress': [{'toEntities': ['kube-apiserver'], 'toPorts': [{'ports': [
                           {'port': '443', 'protocol': 'TCP'}, {'port': '6443', 'protocol': 'TCP'}]}]}]}}
    kube('POST', '/apis/cilium.io/v2/namespaces/' + NAMESPACE + '/ciliumnetworkpolicies', policy)
    kube('PATCH', '/apis/batch/v1/namespaces/' + NAMESPACE + '/jobs/' + name, {'spec': {'suspend': False}}, 'application/merge-patch+json')
    patch('apiconformanceruns', name, {'phase': 'Running', 'jobRef': name, 'jobUid': created['metadata']['uid']})


def collect(run, job, kube, patch):
    expected = request(run)
    name = run['metadata']['name']
    pods = kube('GET', '/api/v1/namespaces/' + NAMESPACE + '/pods?labelSelector=conformance.re8ch.com%2Frun%3D' + name).get('items', [])
    try:
        pod, = [p for p in pods if any(r.get('uid') == job['metadata']['uid'] and r.get('kind') == 'Job'
                    for r in p.get('metadata', {}).get('ownerReferences', []))]
        status, = [c for c in pod['status']['containerStatuses'] if c['name'] == 'runner']
        terminated = status['state']['terminated']
        proof = json.loads(terminated['message'])
        if (terminated['exitCode'] != 0 or proof.get('status') != 'passed'
                or any(proof.get(k) != v for k, v in expected.items())
                or proof.get('schemaHash') != hashlib.sha256(Path(__file__).with_name('release_projection_probe.py').read_bytes()).hexdigest()
                or any(proof.get(k) is not True for k in ('readbackPassed', 'invocationPassed', 'denialPassed'))
                or not proof.get('startedAt') or not proof.get('observedAt')):
            raise ValueError('consumer evidence differs')
        started = dt.datetime.fromisoformat(proof['startedAt'].replace('Z', '+00:00'))
        observed = dt.datetime.fromisoformat(proof['observedAt'].replace('Z', '+00:00'))
        created = dt.datetime.fromisoformat(expected['runCreatedAt'].replace('Z', '+00:00'))
        if not created <= started <= observed <= dt.datetime.now(dt.timezone.utc):
            raise ValueError('consumer evidence timestamp differs')
        proof.update(jobUid=job['metadata']['uid'], sourceCommit=run['spec']['commit'])
        completion = {'phase': 'Succeeded', 'releaseProjectionProof': proof}
    except Exception:
        completion = {'phase': 'Failed', 'reason': 'bounded_consumer_evidence_invalid'}
    patch('apiconformanceruns', name, {**completion, 'finishedAt': dt.datetime.now(dt.timezone.utc).isoformat()})
