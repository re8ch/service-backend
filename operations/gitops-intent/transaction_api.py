"""Authenticated host adapter for the existing release journal and protected workflow."""
from __future__ import annotations

import contextlib
import json
import os
import re
import urllib.request
from pathlib import Path

import yaml

from cloud_operations import GitHubDispatcher, Store
from plan import canonical, digest, validate
from release_transaction import Transactions
from transaction_noop import VerificationPending

ROUTE = re.compile(r'^/v1/gitops/transactions/(txn_[0-9a-f]{64})(/resume|/dispatch-claim)?$')
MAX_BODY = 16 * 1024

def reviewed_lock(repository_root, inputs):
    from dependency_closure import Resolver, canonical
    path = Path(repository_root) / "operations/releases/transaction-closures" / (inputs["releaseId"] + ".json")
    config = json.loads(path.read_text())
    if set(config) != {"selectedContract", "nodes", "scope", "consumerExpectation"}:
        raise ValueError("reviewed closure configuration is invalid")
    from transaction_consumer import consumer_expectation
    if inputs.get("consumerExpectation") != consumer_expectation(config):
        raise ValueError("reviewed consumer expectation differs from transaction")
    lock = Resolver(lambda key: canonical(config["nodes"][key])).resolve(
        config["selectedContract"], inputs["artifact"]["reference"].rsplit("@", 1)[1], config["scope"])
    if (lock["lockDigest"] != inputs["dependencyLockDigest"]
            or config["scope"] != {"organization": "admin", "cluster": inputs["clusterRef"],
                                   "namespace": inputs.get("namespace"), "clusterBindingDigest": inputs["clusterBindingDigest"]}
            or config["nodes"][config["selectedContract"]]["valueDigest"] != inputs["contractDigest"]):
        raise ValueError("reviewed closure differs from transaction")
    return lock



class ProtectedResumeDispatcher:
    def __init__(self, repository_root, dispatcher, resolve_binding):
        self.root = Path(repository_root)
        self.dispatcher = dispatcher
        self.resolve_binding = resolve_binding

    def validate_inputs(self, inputs):
        validate(inputs, 'release-transaction-input.schema.json')
        release_id = inputs['releaseId']
        if not re.fullmatch(r'[a-z0-9]([-a-z0-9]*[a-z0-9])?', release_id):
            raise ValueError('invalid release identity')
        relative = ('contracts/releases/api-conformance-runner-projection.yaml'
                    if release_id == 'api-conformance-runner-projection'
                    else 'contracts/releases/main-domain/' + release_id + '.yaml')
        path = self.root / relative
        if path.is_symlink() or not path.is_file():
            raise ValueError('reviewed release contract is unavailable')
        contract = yaml.safe_load(path.read_text())
        validate(contract, 'release-contract.schema.json')
        spec = contract['spec']
        provenance = spec['provenance']
        artifact = inputs['artifact']
        expected_reference = 'oci://ghcr.io/re8ch/service-backend-release/' + release_id
        reference, artifact_digest = artifact['reference'].rsplit('@', 1)
        binding = self.resolve_binding(inputs['clusterRef'])
        if (contract['metadata']['name'] != release_id
                or digest(canonical(contract)) != inputs['contractDigest']
                or spec['target']['cluster'] != inputs['clusterRef']
                or 'sha256:' + binding['bindingDigest'].removeprefix('sha256:') != inputs['clusterBindingDigest']
                or spec.get('authorityDomain', 'api-conformance' if release_id == 'api-conformance-runner-projection' else None) != inputs['authority']
                or spec['inventory']['digest'] != digest(canonical(sorted(inputs['inventory'])))
                or reference != expected_reference
                or artifact['signer'] != provenance['signer']
                or artifact['issuer'] != provenance['issuer']
                or provenance['repository'] != 're8ch/service-backend'
                or provenance['workflow'] != ('.github/workflows/unified-release.yml' if release_id == 'api-conformance-runner-projection' else '.github/workflows/main-domain-release.yml')
                or provenance['ref'] != 'refs/heads/main'):
            raise ValueError('transaction no longer matches reviewed execution authority')
        reviewed_lock(self.root, inputs)
        return relative, provenance, artifact_digest

    def __call__(self, reservation):
        inputs = reservation['inputs']
        relative, provenance, artifact_digest = self.validate_inputs(inputs)
        dispatch_inputs = {
            'contract': relative, 'execute': True,
            'reuse_digest': artifact_digest,
            'reuse_source_commit': inputs['artifact']['sourceCommit'],
            'transaction_id': 'txn_' + reservation['transactionDigest'].removeprefix('sha256:'),
            'transaction_digest': reservation['transactionDigest'],
            'transaction_attempt_id': reservation['attempt']['id'],
        }
        if provenance['workflow'] == '.github/workflows/main-domain-release.yml':
            dispatch_inputs['mode'] = 'publish'
        self.dispatcher.dispatch(provenance['repository'], provenance['workflow'], dispatch_inputs)
        return 'github-workflow-dispatch:' + reservation['attempt']['id']


class TransactionAPI:
    """One connection per HTTP request; callers cannot choose a journal tenant."""
    def __init__(self, database, dispatch=None, compare=None, refresh=None):
        self.database = Path(database)
        self.dispatch, self.compare, self.refresh = dispatch, compare, refresh

    def request(self, method, path, body=None):
        match = ROUTE.fullmatch(path)
        if not match or (method == 'POST') != bool(match[2]) or method not in {'GET', 'POST'}:
            return 404, {'error': 'not_found'}
        if not self.database.is_file():
            return 503, {'error': 'transaction_store_unavailable'}
        try:
            with contextlib.closing(Store(self.database).connection) as connection:
                store = type('RequestStore', (), {'connection': connection})()
                journal = Transactions(store)
                if match[2] == '/dispatch-claim':
                    if not isinstance(body, dict) or set(body) != {'transactionDigest', 'attemptId'}:
                        raise ValueError('unsupported dispatch claim request')
                    return 200, journal.claim_dispatch('admin', match[1], body['transactionDigest'], body['attemptId'])
                if method == 'POST' and self.dispatch is not None:
                    current = journal.get('admin', match[1])
                    if self.refresh and current['state'] in {'Signed', 'AwaitingPrerequisite', 'ReadyToExecute'}:
                        journal.closure_preflight('admin', match[1], self.refresh(current['inputs']), 'trusted-preapproval-observation')
                    validator = getattr(self.dispatch, 'validate_inputs', None)
                    if validator:
                        validator(current['inputs'])
                compare = self.compare
                if method == 'POST' and isinstance(body, dict) and compare is not None and hasattr(compare, 'for_request'):
                    compare = compare.for_request(body.get('idempotencyKey'))
                result = journal.request('admin', method, match[1], body,
                                         dispatch=self.dispatch, compare=compare)
            if self.compare is not None and hasattr(self.compare, 'status'):
                view = self.compare.status(match[1])
                if view:
                    result['noopVerification'] = view
            return 200, result
        except VerificationPending as pending:
            with contextlib.closing(Store(self.database).connection) as pending_connection:
                pending_journal = Transactions(type('RequestStore', (), {'connection': pending_connection})())
                return 202, {**pending_journal.status('admin', match[1]), 'noopVerification': pending.report, 'disposition': 'verification-pending'}
        except ValueError as error:
            # Journal messages are fixed protocol text; never return adapter diagnostics.
            message = str(error)
            if message == 'transaction is unknown in this organization':
                return 404, {'error': 'transaction_not_found'}
            return 409, {'error': 'transaction_not_resumable',
                         'guidance': 'Inspect transaction status and refresh its reviewed prerequisites.'}
        except Exception:
            return 503, {'error': 'transaction_backend_unavailable'}


def configured_api(service, repository_root, authorization=""):
    database = os.getenv('GITOPS_TRANSACTION_DATABASE', '')
    if not database:
        return None
    if os.getenv('GITOPS_TRANSACTION_ROLE') == 'journal' and Path(database).parent.is_dir():
        Store(Path(database)).connection.close()
    dispatch = None
    if authorization:
        broker = DeliveryAppBroker(authorization)
        dispatch = ProtectedResumeDispatcher(repository_root, broker, metadata_binding)
    from transaction_noop import NoopComparison
    return TransactionAPI(database, dispatch, compare=NoopComparison(database, RuntimeConsumer(authorization)),
                          refresh=RuntimeObserver(authorization))



class WorkflowIntake:
    def __init__(self, database, dispatcher, observer=None, consumer=None):
        self.database = Path(database)
        self.dispatcher = dispatcher
        self.observer = observer
        self.consumer = consumer

    def request(self, path, body, claims):
        import datetime as dt
        from transaction_oidc import require_environment
        if not self.database.is_file():
            return 503, {'error': 'transaction_store_unavailable'}
        with contextlib.closing(Store(self.database).connection) as connection:
            journal = Transactions(type('RequestStore', (), {'connection': connection})())
            run_ref = ('https://github.com/re8ch/service-backend/actions/runs/' + str(claims['run_id'])
                       + '/attempts/' + str(claims['run_attempt']))
            if path == '/v1/gitops/transactions':
                if not isinstance(body, dict) or set(body) != {'inputs'}:
                    raise ValueError('unsupported registration request')
                _, provenance, _ = self.dispatcher.validate_inputs(body['inputs'])
                require_environment(claims, provenance['environment'], provenance.get('workflow'))
                value = journal.create('admin', body['inputs'])
                if value['state'] == 'Draft':
                    journal.advance('admin', value['transactionId'], 'Validated', run_ref)
                    journal.advance('admin', value['transactionId'], 'Signed', run_ref)
                if self.observer and value['state'] in {'Draft', 'Validated', 'Signed', 'AwaitingPrerequisite', 'ReadyToExecute'}:
                    report = self.observer(body['inputs'])
                    journal.closure_preflight('admin', value['transactionId'], report, run_ref)
                return 200, journal.status('admin', value['transactionId'])
            match = re.fullmatch(r'/v1/gitops/transactions/(txn_[0-9a-f]{64})/checkpoints', path)
            if not match or not isinstance(body, dict):
                raise ValueError('unsupported checkpoint request')
            tid = match[1]
            current = journal.get('admin', tid)
            _, provenance, _ = self.dispatcher.validate_inputs(current['inputs'])
            require_environment(claims, provenance['environment'], provenance.get('workflow'))
            if body.get('transactionDigest') != current['transactionDigest']:
                raise ValueError('checkpoint digest mismatch')
            action = body.get('action')
            if action in {'preflight', 'refresh-preflight'} and set(body) == {'action', 'transactionDigest'}:
                if self.observer is None:
                    raise ValueError('trusted runtime observer unavailable')
                journal.closure_preflight('admin', tid, self.observer(current['inputs']), run_ref)
            elif action == 'execute-start' and set(body) == {'action', 'transactionDigest', 'attemptId'}:
                if self.observer is None:
                    raise ValueError('trusted runtime observer unavailable')
                if current['state'] != 'Executing':
                    report = self.observer(current['inputs'])
                    journal.closure_preflight('admin', tid, report, run_ref)
                    if not report['ready']:
                        if body['attemptId'] and current['attempts'] and current['attempts'][-1]['id'] == body['attemptId']:
                            journal.result('admin', tid, body['attemptId'], 'prerequisite-denied-before-mutation', run_ref)
                        return 409, journal.status('admin', tid)
                if not body['attemptId']:
                    queued = journal.resume('admin', tid, current['transactionDigest'],
                                            'native-run-' + str(claims['run_id']) + '-' + str(claims['run_attempt']))
                    body = dict(body, attemptId=queued['attempt']['id'])
                    current = journal.get('admin', tid)
                if not current['attempts'] or current['attempts'][-1]['id'] != body['attemptId']:
                    raise ValueError('approval attempt mismatch')
                # Native Environment identity proves the protected job was admitted;
                # it does not identify a human reviewer. Do not fabricate one.
                now = dt.datetime.now(dt.timezone.utc)
                journal.execute_start('admin', tid, body['attemptId'], {
                    'id': 'environment-run-' + str(claims['run_id']) + '-' + str(claims['run_attempt']),
                    'transactionDigest': current['transactionDigest'], 'stage': 'execute',
                    'actor': 'github-environment-gate:' + claims['actor'],
                    'policy': 'protected-environment', 'policyRef': provenance['environment'],
                    'approvedAt': now.isoformat(), 'expiresAt': dt.datetime.fromtimestamp(claims['exp'], dt.timezone.utc).isoformat(),
                    'evidenceRef': run_ref}, run_ref)
            elif action == 'result' and set(body) == {'action', 'transactionDigest', 'attemptId', 'outcome'}:
                if not current['attempts'] or current['attempts'][-1].get('runRef') != run_ref:
                    raise ValueError('checkpoint belongs to another workflow run')
                journal.result('admin', tid, body['attemptId'], body['outcome'], run_ref)
            elif action == 'verify' and set(body) == {'action', 'transactionDigest'}:
                if (current['inputs'].get('consumerExpectation', {}).get('kind') != 'release-projection'
                        or self.consumer is None or not current['attempts']
                        or current['attempts'][-1].get('runRef') != run_ref):
                    raise ValueError('trusted real consumer adapter is unavailable or run differs')
                proof = self.consumer(current)
                if proof.get('pending') is True:
                    with journal.edit('admin', tid) as value:
                        value['consumerVerification'] = {'state': 'Pending', 'runRef': proof['runRef']}
                    return 202, journal.status('admin', tid)
                journal.verify('admin', tid, proof)
                with journal.edit('admin', tid) as value:
                    value.pop('consumerVerification', None)
            elif action == 'verify' and set(body) == {'action', 'transactionDigest', 'proof'}:
                if not current['attempts'] or current['attempts'][-1].get('runRef') != run_ref:
                    raise ValueError('checkpoint belongs to another workflow run')
                if current['inputs'].get('consumerExpectation', {}).get('kind') == 'release-projection':
                    raise ValueError('client-supplied sandbox consumer proof is forbidden')
                proof = dict(body['proof'], evidenceRef=run_ref)
                journal.verify('admin', tid, proof)
            else:
                raise ValueError('unsupported checkpoint action')
            status = journal.status('admin', tid)
            if action == 'execute-start':
                status['attemptId'] = status['attempts'][-1]['id']
            return 200, status


def configured_intake(service, repository_root, authorization=""):
    database = os.getenv('GITOPS_TRANSACTION_DATABASE', '')
    if not database:
        return None
    if os.getenv('GITOPS_TRANSACTION_ROLE') == 'journal' and Path(database).parent.is_dir():
        Store(Path(database)).connection.close()
    validator = ProtectedResumeDispatcher(repository_root, None, metadata_binding)
    return WorkflowIntake(database, validator, RuntimeObserver(authorization), RuntimeConsumer(authorization))


class DeliveryAppBroker:
    ORIGIN = 'http://agent-federation-controller.tenant-infrastructure.svc.cluster.local'

    def __init__(self, authorization):
        self.authorization = authorization

    def dispatch(self, repository, workflow, inputs):
        from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        request = urllib.request.Request(self.ORIGIN + '/v1/releases/dispatch', method='POST',
            data=json.dumps({'repository': repository, 'workflow': Path(workflow).name,
                             'ref': 'main', 'inputs': inputs}).encode(),
            headers={'Authorization': self.authorization, 'Content-Type': 'application/json'})
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=20) as response:
            result = json.loads(response.read(4096))
            expected = 'github-workflow-dispatch:' + inputs['transaction_attempt_id']
            if response.status != 202 or result != {'dispatchRef': expected}:
                raise ValueError('protected workflow dispatch acknowledgement is invalid')
        return expected


def metadata_binding(cluster_ref):
    from cluster_bindings import binding_digest
    document = json.loads(Path(os.environ['CLUSTER_BINDINGS_FILE']).read_text())
    binding = document['clusters'][cluster_ref]
    if binding.get('clusterRef') != cluster_ref:
        raise ValueError('reviewed cluster binding differs')
    return {'bindingDigest': binding_digest(binding)}


class RuntimeObserver:
    ORIGIN = 'http://re8ch-cloud-platform.ai-operations.svc.cluster.local:19443'

    def __init__(self, authorization):
        self.authorization = authorization

    def __call__(self, inputs):
        from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        req = urllib.request.Request(self.ORIGIN + '/v1/gitops/transaction-observations', method='POST',
            data=json.dumps({'inputs': inputs}).encode(),
            headers={'Authorization': self.authorization, 'Content-Type': 'application/json'})
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=45) as response:
            if response.status != 200:
                raise ValueError('trusted runtime observation unavailable')
            return json.loads(response.read(1024 * 1024))


class RuntimeConsumer:
    ORIGIN = RuntimeObserver.ORIGIN

    def __init__(self, authorization):
        self.authorization = authorization

    def __call__(self, transaction, verification=None):
        from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        body = {'inputs': transaction['inputs'], 'transactionDigest': transaction['transactionDigest'],
                'attempt': transaction['attempts'][-1]}
        if verification is not None:
            body['verification'] = verification
        req = urllib.request.Request(self.ORIGIN + '/v1/gitops/transaction-consumers', method='POST',
            data=json.dumps(body).encode(),
            headers={'Authorization': self.authorization, 'Content-Type': 'application/json'})
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=10) as response:
            if response.status not in {200, 202}:
                raise ValueError('trusted real consumer observation unavailable')
            return json.loads(response.read(1024 * 1024))
