"""Check exact product permissions through the current executor identity."""
import json
import time
from concurrent.futures import ThreadPoolExecutor


def gate(executor, on_report=lambda report: None):
    def check(contract, operation, objects):
        started = time.monotonic()
        target = contract['spec']['target']
        checks = set()
        for obj in objects:
            group = obj['apiVersion'].split('/')[0] if '/' in obj['apiVersion'] else ''
            # Discovery supplies the canonical plural; do not guess Kind plurals.
            version = obj['apiVersion']
            path = '/api/' + version if not group else '/apis/' + version
            checks.add((path, obj['kind']))
        resources = {}
        for path in sorted({p for p, _ in checks}):
            discovery = json.loads(executor.command(['kubectl', 'get', '--raw', path]).stdout)
            for resource in discovery['resources']:
                if '/' not in resource['name']:
                    resources[(path, resource['kind'])] = resource
        def object_requests(obj):
            requests = set()
            version = obj['apiVersion']
            group = version.split('/')[0] if '/' in version else ''
            path = '/api/' + version if not group else '/apis/' + version
            resource = resources[(path, obj['kind'])]
            namespace = obj['metadata'].get('namespace', '')
            if resource['namespaced'] and namespace != target['namespace']:
                raise ValueError('prerequisite namespace differs from contract')
            for verb in ('get', 'patch'):
                requests.add((group, resource['name'], namespace, obj['metadata']['name'], verb))
            if not contract['spec']['authorization'].get('requireExisting', False):
                qualified = resource['name'] + ('.' + group if group else '')
                argv = ['kubectl', 'get', qualified + '/' + obj['metadata']['name'], '--ignore-not-found', '-o', 'name']
                if namespace:
                    argv += ['-n', namespace]
                if not executor.command(argv).stdout.strip():
                    requests.add((group, resource['name'], namespace, '', 'create'))
            return requests
        with ThreadPoolExecutor(max_workers=8) as pool:
            requests = set().union(*pool.map(object_requests, objects))
        def review_permission(request):
            group, resource, namespace, name, verb = request
            attributes = {'group': group, 'resource': resource, 'verb': verb}
            if namespace:
                attributes['namespace'] = namespace
            if name:
                attributes['name'] = name
            review = {'apiVersion': 'authorization.k8s.io/v1', 'kind': 'SelfSubjectAccessReview',
                      'spec': {'resourceAttributes': attributes}}
            response = json.loads(executor.command(['kubectl', 'create', '--raw',
                '/apis/authorization.k8s.io/v1/selfsubjectaccessreviews', '-f', '-'], json.dumps(review)).stdout)
            status = response.get('status', {})
            if status.get('allowed') is not True or status.get('evaluationError'):
                return attributes
            return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            failures = [failure for failure in pool.map(review_permission, sorted(requests)) if failure is not None]
        scope = {'cluster': target['cluster'], 'namespace': target['namespace']}
        if target.get('clusterBindingDigest'):
            scope['clusterBindingDigest'] = 'sha256:' + target['clusterBindingDigest']
        report = {'ready': not failures, 'scope': scope, 'productDigest': operation['bundle']['digest'],
                  'attemptId': operation['operationId'], 'checkedAt': executor.now().timestamp(),
                  'failures': failures, 'checkedObjects': len(objects),
                  'checkedPermissions': len(requests), 'durationMs': round((time.monotonic() - started) * 1000)}
        on_report(report)
        check.last_report = report
        return report
    check.last_report = None
    return check
