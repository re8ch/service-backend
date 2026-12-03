"""Bind native Kubernetes mutations to the same existing cluster writer Lease."""
from __future__ import annotations

import contextlib
import json
import os
from types import SimpleNamespace

from runtime import OperationError

NATIVE_USERNAME = 'system:admin'
NATIVE_CREDENTIAL_ID = 'X509SHA256=9606ff2724c7cf23573d0cc9e678193571fa73b3a11c090ba442e458d28701f1'
READ_VERBS = {'get', 'describe', 'logs', 'api-resources', 'api-versions', 'version',
              'cluster-info', 'explain', 'wait', 'completion', 'options'}


def kubectl_mutates(argv):
    # Runtime argv starts at the subcommand. Unknown commands fail closed.
    if argv[:2] in (['auth', 'whoami'], ['auth', 'can-i']):
        return False
    return not argv or argv[0] not in READ_VERBS


@contextlib.contextmanager
def hold(service):
    protocol = os.environ.get('CLOUD_SSA_WRITER_PROTOCOL', '')
    if not protocol:
        yield
        return
    if protocol != 'shared-v1':
        raise OperationError('WRITER_FENCE_REJECTED', 'Unsupported native writer protocol')
    from plugin_http_transport import kubectl_prefix
    from writer_fence import hold as shared_hold

    def command(argv, stdin=None, timeout=30):
        if not argv or argv[0] != 'kubectl':
            raise OperationError('WRITER_FENCE_REJECTED', 'Unexpected writer command')
        result = service.runner.run([*kubectl_prefix(service.kubeconfig), *argv[1:]],
            target=service.cluster_ref, timeout=timeout, stdin=stdin)
        if result.get('exitCode') != 0:
            raise OperationError('WRITER_FENCE_REJECTED', 'Native writer ownership could not be proven')
        return SimpleNamespace(stdout=result.get('stdout', ''))

    review = {'apiVersion': 'authentication.k8s.io/v1', 'kind': 'SelfSubjectReview'}
    response = command(['kubectl', 'create', '--raw',
        '/apis/authentication.k8s.io/v1/selfsubjectreviews', '-f', '-'], json.dumps(review))
    try:
        identity = json.loads(response.stdout)['status']['userInfo']
        if (identity['username'] != NATIVE_USERNAME or
                identity.get('extra', {}).get('authentication.kubernetes.io/credential-id') != [NATIVE_CREDENTIAL_ID]):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise OperationError('WRITER_FENCE_REJECTED', 'Native writer identity differs from its reviewed credential') from None
    try:
        with shared_hold(command, holder=NATIVE_USERNAME):
            yield
    except ValueError:
        raise OperationError('WRITER_FENCE_REJECTED', 'Native writer fence is unavailable or occupied') from None


def require_success(result):
    if not os.environ.get('CLOUD_SSA_WRITER_PROTOCOL'):
        return result
    if result.get('exitCode', 0) != 0 or ('status' in result and not 200 <= result['status'] < 300):
        # Keep the fence on rejected/unknown mutation outcomes; no automatic replay.
        raise OperationError('WRITER_RESULT_UNKNOWN', 'Native mutation did not complete successfully; inspect before recovery')
    return result
