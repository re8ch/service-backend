"""Read-only dependency admission over existing Cloud SSA accepted state.

The caller selects a reviewed root-profile location and verifies product/lock
provenance first. This consumer never creates a profile or grants permissions.
"""
import copy
import json
import re
from uuid import UUID

from dependency_closure import canonical, digest, pin, preflight, unique_object
from unified_bundle import validate_schema

SUMMARY_VERSION = 'delivery.re8ch.com/dependency-profile-summary/v1alpha1'
RUNTIME_KINDS = {'authority', 'root-seed', 'permission-schema', 'migration-schema', 'consumer-schema'}


def validate_binding(lock, *, contract, product_digest, scope, selected_contract, lock_digest):
    """Bind a verified lock to independent reviewed inputs, not its own claims."""
    if lock.get('lockDigest') != pin(lock_digest):
        raise ValueError('dependency lock differs from verified provenance')
    if lock.get('selectedContract') != pin(selected_contract):
        raise ValueError('selected dependency contract differs from reviewed policy')
    if lock.get('productDigest') != pin(product_digest) or lock.get('scope') != scope:
        raise ValueError('dependency product or tenant target mismatch')
    target = contract['spec']['target']
    if (scope['cluster'] != target['cluster'] or scope['namespace'] != target['namespace']
            or scope['clusterBindingDigest'] != 'sha256:' + target.get('clusterBindingDigest', '')):
        raise ValueError('dependency scope differs from the actual ReleaseContract')
    roots = [node for node in lock['nodes'] if node.get('nodeDigest') == selected_contract]
    if len(roots) != 1 or roots[0].get('valueDigest') != digest(canonical(contract)):
        raise ValueError('dependency root differs from the actual ReleaseContract digest')
    return copy.deepcopy(lock)


class AcceptedProfileObserver:
    """One fresh snapshot per attempt, shared by all nodes in that attempt.

    read_configmap reads an exact reviewed root-owned ConfigMap through the
    existing target-bound executor. prove(node, scope) returns current effective
    permission and drift verdicts. Neither snapshot flags nor uploaded reports
    can substitute for this live proof callback.
    """
    def __init__(self, read_configmap, prove, *, namespace, name, release_id, now):
        self.read_configmap = read_configmap
        self.prove = prove
        self.namespace = namespace
        self.name = name
        self.release_id = release_id
        self.now = now
        self._snapshot = None
        self._snapshot_failed = False

    def start(self):
        self._snapshot = None
        self._snapshot_failed = False

    def snapshot(self, scope):
        if self._snapshot_failed:
            raise ValueError('root-profile observation unavailable for this attempt')
        if self._snapshot is not None:
            return self._snapshot
        cm = self.read_configmap(self.namespace, self.name)
        metadata = cm.get('metadata', {})
        if (cm.get('apiVersion') != 'v1' or cm.get('kind') != 'ConfigMap'
                or metadata.get('namespace') != self.namespace or metadata.get('name') != self.name):
            raise ValueError('root-profile summary location mismatch')
        state = json.loads(cm['data']['accepted-state.json'], object_pairs_hook=unique_object)
        summary = json.loads(cm['data']['dependency-summary.json'], object_pairs_hook=unique_object)
        validate_schema(state, 'release-accepted-state.schema.json')
        validate_schema(summary, 'dependency-profile-summary.schema.json')
        if (summary.get('schemaVersion') != SUMMARY_VERSION or summary.get('scope') != scope
                or state.get('schemaVersion') != 'delivery.re8ch.com/accepted-state/v1alpha1'
                or state.get('releaseId') != self.release_id
                or state.get('clusterRef') != scope['cluster']
                or 'sha256:' + state.get('clusterBindingDigest', '') != scope['clusterBindingDigest']
                or state.get('blocked') is not False or state.get('suspended', False) is not False
                or state.get('acceptedDigest', state.get('healthyDigest')) != state.get('appliedDigest')
                or summary.get('profileDigest') != state.get('appliedDigest')):
            raise ValueError('root-profile summary is not accepted for this target')
        pin(summary['profileDigest'])
        indexed = {}
        for entry in summary['dependencies']:
            if entry['id'] in indexed:
                raise ValueError('duplicate root-profile dependency entry')
            indexed[entry['id']] = entry
        self._profile_operation = str(UUID(state['lastOperationId']))
        self._profile_digest = summary['profileDigest']
        self._snapshot = (indexed, self.now(), copy.deepcopy(scope))
        return self._snapshot

    def __call__(self, node, scope):
        try:
            entries, observed_at, observed_scope = self.snapshot(scope)
            if observed_scope != scope:
                raise ValueError('observer reused across target scopes')
            entry = entries.get(node['id'])
            if entry is None:
                return None
            entry = dict(entry)
            if node['kind'] == 'root-seed':
                # The applied profile digest is authoritative, not an entry's claim.
                entry['valueDigest'] = self._profile_digest
            permitted, drift_free = self.prove(copy.deepcopy(node), copy.deepcopy(scope))
            return {**entry, 'scope': copy.deepcopy(scope), 'observedAt': observed_at,
                    'permitted': permitted is True, 'driftFree': drift_free is True,
                    'operationId': self._profile_operation}
        except Exception:
            if self._snapshot is None:
                self._snapshot_failed = True
            # Command errors and backend responses may carry credentials.
            return {'scope': copy.deepcopy(scope), 'unavailable': True}


def admit(lock, observer, *, contract, product_digest, scope, selected_contract,
          lock_digest, attempt_id, now, max_age=60):
    bound = validate_binding(lock, contract=contract, product_digest=product_digest,
                             scope=scope, selected_contract=selected_contract, lock_digest=lock_digest)
    observer.start()
    return preflight(bound, observer, attempt_id=attempt_id, now=now, max_age=max_age)


def executor_summary_reader(executor, contract):
    """Use the existing cluster-bound executor transport for exact ConfigMap GETs."""
    executor.bind_cluster_target(contract)

    def read(namespace, name):
        for value in (namespace, name):
            if not isinstance(value, str) or not re.fullmatch(r'[a-z0-9]([-a-z0-9]*[a-z0-9])?', value) or len(value) > 63:
                raise ValueError('invalid reviewed summary location')
        result = executor.command(['kubectl', 'get', 'configmap', name, '-n', namespace, '-o', 'json'])
        return json.loads(result.stdout)

    return read


class DependencyBlocked(ValueError):
    def __init__(self, report):
        super().__init__('release prerequisites are not satisfied')
        self.report = copy.deepcopy(report)


def require_admission(*args, **kwargs):
    """Fail before a caller reaches signing/approval/apply on a negative report."""
    report = admit(*args, **kwargs)
    if not report['ready']:
        raise DependencyBlocked(report)
    return report


class ExecutorAdmission:
    """Compose with Executor(dependency_gate=...) without another writer.

    load_verified_lock must verify the separate lock's provenance and return
    (lock, verified_lock_digest). observer_factory receives only the verified
    contract/product objects and constructs the current read-only proof adapter.
    selected_contract and scope come from reviewed policy, not the operation.
    """
    def __init__(self, load_verified_lock, observer_factory, *, selected_contract, scope, now):
        self.load_verified_lock = load_verified_lock
        self.observer_factory = observer_factory
        self.selected_contract = pin(selected_contract)
        self.scope = copy.deepcopy(scope)
        self.now = now
        self.last_report = None

    def __call__(self, contract, operation, objects):
        self.last_report = None
        lock, verified_digest = self.load_verified_lock()
        bound = validate_binding(lock, contract=contract, product_digest=operation['bundle']['digest'],
                                 scope=self.scope, selected_contract=self.selected_contract,
                                 lock_digest=verified_digest)
        observer = self.observer_factory(copy.deepcopy(contract), copy.deepcopy(objects))
        observer.start()
        report = preflight(bound, observer, attempt_id=operation['operationId'], now=self.now)
        self.last_report = copy.deepcopy(report)
        return report


class ProfileObservers:
    """Route each dependency to its reviewed authoritative accepted-state reader.

    Root profiles prove only root-owned prerequisites. Consumer/migration schema
    entries may belong to another owner release; never mirror them under root.
    The mapping is platform policy, not a tenant-supplied backend selector.
    """
    def __init__(self, by_dependency_id):
        self.by_dependency_id = dict(by_dependency_id)

    def start(self):
        for source in {id(value): value for value in self.by_dependency_id.values()}.values():
            source.start()

    def __call__(self, node, scope):
        source = self.by_dependency_id.get(node['id'])
        return source(node, scope) if source is not None else None
