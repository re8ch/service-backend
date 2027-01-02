import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
import platform_root_initial as initial
import platform_root_bootstrap as root
from unified_bundle import validate_schema


@pytest.mark.parametrize('profile', initial.PROFILES)
def test_fixed_initial_profile_roundtrip(profile, tmp_path):
    import publisher_receipt
    assert profile in publisher_receipt.PROFILES
    metadata = root.compile_profile(profile, tmp_path)
    contract = initial.validate_bundle(profile, tmp_path/'release.bundle', tmp_path/'bundle-metadata.json')
    validate_schema(contract, 'release-contract.schema.json')
    assert contract['spec']['authorization']['requireExisting'] is False
    assert contract['spec']['authorization']['allowClusterScoped'] is (profile in {'initial-kubevirt-foundation','initial-kubevirt-operator','initial-tenant-schema','initial-tenant-revert','initial-tenant-cap','initial-tenant-undo','initial-merchant-exposure-limit','initial-source-custody-space','initial-source-broker-access','initial-public-exposure-access','initial-siren-writer-space','initial-siren-payment-guard','initial-siren-placement','initial-merchant-quota','initial-catalog-image-guard-r5','initial-catalog-image-guard','initial-pillars-identity','initial-personal-network','initial-personal-database','initial-receipt-namespace','initial-workload-executor-access','initial-installation-reviewer','initial-projection-controller','initial-conformance-crd-handoff','initial-cube-egress-maintenance-access','initial-cube-network-activation-access','initial-agent-town-egress-access','initial-cube-network-activation-r2-access','initial-cube-network-activation-r3-access'})
    assert contract['spec']['lifecycle']['prune'] is False
    assert metadata['payloadDigest'].startswith('sha256:')
    assert profile not in root.PROFILES


def test_reject_arbitrary_profile():
    with pytest.raises(ValueError):
        initial.objects('../other')


def test_initial_source_tamper_fails_before_mutation(tmp_path):
    profile = 'initial-projection-consumer'
    initial.compile_profile(profile, tmp_path)
    metadata = tmp_path/'bundle-metadata.json'
    value = json.loads(metadata.read_text())
    value['payloadDigest'] = 'sha256:'+'0'*64
    metadata.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='metadata differs'):
        initial.validate_bundle(profile, tmp_path/'release.bundle', metadata)


def test_owner_and_cluster_are_exact(monkeypatch, tmp_path):
    identity = {'username': 'system:admin', 'extra': {'authentication.kubernetes.io/credential-id': [initial.OWNER_CREDENTIAL]}}
    binding = json.loads((ROOT/'platform/cloud-platform/cluster-bindings.json').read_text())['clusters']['re8ch']
    class Fake:
        def command(self, argv, *args):
            return SimpleNamespace(stdout=json.dumps({'status': {'userInfo': identity}} if 'create' in argv
                                                      else {'metadata': {'uid': binding['apiServiceRef']['uid']}}))
    assert initial.owner_target(Fake())['clusterRef'] == 're8ch'
    monkeypatch.setattr(initial, 'STATE_ROOT', tmp_path)
    monkeypatch.setattr(initial.time, 'time', lambda: 1798897900)
    identity['extra']['authentication.kubernetes.io/credential-id'] = [initial.CATALOG_OWNER]
    for profile, source in initial.CATALOG_OWNER_STEPS.items():
        assert initial.contract(profile)['spec']['source']['revision'] == source
        receipt = tmp_path/profile/'receipt.json'
        receipt.parent.mkdir()
        previous = json.dumps({'profile': profile, 'approvalRef': 'issue://re8ch/service-backend/6192'})
        receipt.write_text(previous)
        args = (profile, initial.CATALOG_WINDOW, source)
        assert initial.owner_target(Fake(), *args)['credentialDigest'] == initial.CATALOG_OWNER
        for bad in [(), ('initial-customer-catalog-access', *args[1:]), (profile, '', source), (*args[:2], '')]:
            with pytest.raises(ValueError, match='native owner'):
                initial.owner_target(Fake(), *bad)
        receipt.write_text(json.dumps({'profile': profile, 'approvalRef': initial.CATALOG_APPROVAL}))
        with pytest.raises(ValueError, match='native owner'):
            initial.owner_target(Fake(), *args)
        receipt.write_text(previous)
        for outside in (1798897799, 1798909200):
            with monkeypatch.context() as clock, pytest.raises(ValueError, match='native owner'):
                clock.setattr(initial.time, 'time', lambda: outside)
                initial.owner_target(Fake(), *args)
    identity['extra']['authentication.kubernetes.io/credential-id'] = ['other']
    with pytest.raises(ValueError, match='exact reviewed native owner'):
        initial.owner_target(Fake())


def test_wrong_plan_never_creates_local_operation(monkeypatch, tmp_path):
    monkeypatch.setattr(initial, 'verified_source', lambda *args: None)
    monkeypatch.setattr(initial, 'prepare', lambda *args: {'planHash': 'sha256:expected'})
    monkeypatch.setattr(initial, 'STATE_ROOT', tmp_path/'state')
    with pytest.raises(ValueError, match='exact reviewed current plan'):
        initial.execute('initial-journal-install', 'digest', 'revision', '1', 'approval', 'ownership', tmp_path,
                        'sha256:wrong', executor=object())
    assert not (tmp_path/'state').exists()


def test_unknown_inflight_refuses_blind_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(initial, 'verified_source', lambda *args: None)
    monkeypatch.setattr(initial, 'prepare', lambda *args: {'planHash': 'sha256:expected'})
    monkeypatch.setattr(initial, 'STATE_ROOT', tmp_path)
    state = tmp_path/'initial-journal-install'
    state.mkdir()
    (state/'in-flight.json').write_text('{}')
    with pytest.raises(ValueError, match='do not retry'):
        initial.execute('initial-journal-install', 'digest', 'revision', '1', 'approval', 'ownership', tmp_path,
                        'sha256:expected', executor=object())


def test_native_entry_uses_only_fixed_digest_pull_and_workflow_cannot_execute():
    source = (ROOT/'operations/releases/platform_root_initial.py').read_text()
    assert "parser.error('native plan/apply accepts only a fixed digest pull" in source
    assert "REGISTRY+args.profile+'@'+args.digest" in source
    workflow = (ROOT/'.github/workflows/platform-root-bootstrap.yml').read_text()
    assert "!startsWith(inputs.profile, 'initial-')" in workflow


def test_readback_rejects_authority_widening_and_missing_fields():
    docs = initial.objects('initial-projection-consumer')
    live = {d['kind']: copy.deepcopy(d) for d in docs}
    for doc in live.values():
        doc['metadata']['uid'] = 'fixed-object-uid'
    class Fake:
        def command(self, argv):
            return SimpleNamespace(stdout=json.dumps(live[argv[2]]))
    assert len(initial.readback(Fake(), 'initial-projection-consumer')) == 4
    live['Role']['rules'][0]['verbs'].append('list')
    with pytest.raises(ValueError):
        initial.readback(Fake(), 'initial-projection-consumer')


def test_cli_creates_fixed_pull_output_before_transport(monkeypatch, tmp_path, capsys):
    calls = []
    def run(argv, **kwargs):
        assert argv[:3] == ['gitops', 'artifact', 'pull']
        assert argv[3] == initial.REGISTRY+'initial-journal-install@sha256:'+'a'*64
        assert Path(argv[-1]).is_dir()
        calls.append(argv)
    monkeypatch.setattr(initial.subprocess, 'run', run)
    monkeypatch.setattr(initial, 'execute', lambda *args: {'outcome':'planned'})
    monkeypatch.setattr(sys, 'argv', ['initial', 'plan','--profile','initial-journal-install','--digest','sha256:'+'a'*64])
    initial.main()
    assert len(calls) == 1
    assert json.loads(capsys.readouterr().out)['outcome'] == 'planned'


@pytest.mark.parametrize('profile,mutation', [
    (profile, mutation)
    for profile in ['initial-projection-consumer','initial-projection-controller','initial-broker-network']
    for mutation in [None, 'blocked', 'suspended', 'payloadDigest', 'inventoryDigest', 'clusterRef', 'releaseId', 'acceptedDigest', 'bundleReference','brokerUID','brokerBinding']
] + [(initial.PILLARS, None), (initial.CATALOG_IMAGE, None), (initial.CATALOG_GUARD, None)])
def test_actual_first_apply_only_envelope_replays_without_writes(monkeypatch, tmp_path, mutation, profile):
    if mutation in {'brokerUID','brokerBinding'} and profile!='initial-broker-network':
        pytest.skip('broker-specific durable identity')
    from unified_bundle import object_identity
    artifact = tmp_path/'artifact'
    initial.compile_profile(profile, artifact)
    live, writes = {}, []
    if profile=='initial-broker-network':
        policy=copy.deepcopy(next(d for d in initial.objects(profile) if d['kind']=='NetworkPolicy'))
        policy['metadata'].update(uid='fixed-uid',resourceVersion='1')
        live[object_identity(policy)]=policy
    class Fake(initial.Executor):
        def command(self, argv, stdin=None, timeout=60):
            if argv[1] == 'get':
                kind, name = argv[2:4]
                if kind == "tenants.tenancy.re8ch.com":
                    kind = "Tenant"
                found = next((value for value in live.values() if value['kind'].lower() == kind.split('.')[0].lower() and value['metadata']['name'] == name), None)
                if found is None and '--ignore-not-found' in argv:
                    return SimpleNamespace(stdout='')
                assert found is not None, argv
                if any(arg.startswith('jsonpath=') for arg in argv):
                    return SimpleNamespace(stdout=found['metadata']['uid']+' '+found['metadata']['resourceVersion'],returncode=0)
                return SimpleNamespace(stdout=json.dumps(found), returncode=0)
            if argv[1] == ('create' if profile in {initial.PILLARS, initial.CATALOG_IMAGE, initial.CATALOG_GUARD} else 'apply'):
                desired = json.loads(stdin)
                if profile in {initial.PILLARS, initial.CATALOG_IMAGE, initial.CATALOG_GUARD}:
                    assert object_identity(desired) not in live
                    assert '--force-conflicts' not in argv
                if desired['kind']=='NetworkPolicy':
                    assert desired['metadata']['uid']=='fixed-uid' and desired['metadata']['resourceVersion']=='1'
                    assert '--force-conflicts' in argv
                if '--dry-run=server' not in argv:
                    desired['metadata'].update(uid='fixed-uid',resourceVersion='1')
                    live[object_identity(desired)] = desired
                    writes.append(object_identity(desired))
                return SimpleNamespace(stdout=json.dumps(desired))
            if argv[1] == 'patch':
                patch = json.loads(Path(argv[-1]).read_text())
                found = next(value for value in live.values() if value['kind'] == 'ConfigMap' and value['metadata']['name']==argv[3])
                found.setdefault('data',{}).update(patch['data'])
                writes.append('state')
                return SimpleNamespace(stdout='{}')
            raise AssertionError(argv)
    monkeypatch.setattr(initial,'STATE_ROOT',tmp_path/'state')
    monkeypatch.setattr(initial,'verified_source',lambda *args: None)
    monkeypatch.setattr(initial,'prepare',lambda *args: {'planHash':'sha256:reviewed'})
    executor = Fake()
    args = (profile,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/4140','audit://window',artifact,'sha256:reviewed')
    first = initial.execute(*args,executor=executor)
    assert first['outcome'] == 'applied' and first['consumerVerified'] is False
    if profile in {initial.PILLARS, initial.CATALOG_IMAGE, initial.CATALOG_GUARD}:
        assert writes == [object_identity(obj) for obj in initial.objects(profile)] + ['state']
        return
    state = json.loads(next(v for v in live.values() if v['kind']=='ConfigMap' and 'accepted-state.json' in v.get('data',{}))['data']['accepted-state.json'])
    assert 'healthyDigest' not in state
    assert state['acceptedDigest'] == state['appliedDigest'] == args[1]
    writes.clear()
    if mutation:
        if mutation=='brokerUID':
            live[initial.BROKER_POLICY]['metadata']['uid']='replacement-uid'
        elif mutation=='brokerBinding':
            next(v for v in live.values() if v['kind']=='ConfigMap')['data']['initial-existing-objects.json']='{}'
        else:
            state[mutation] = True if mutation in {'blocked','suspended'} else ('sha256:'+'b'*64 if mutation.endswith('Digest') else 'different')
        next(v for v in live.values() if v['kind']=='ConfigMap' and 'accepted-state.json' in v.get('data',{}))['data']['accepted-state.json'] = json.dumps(state)
        with pytest.raises(Exception):
            initial.execute(*args,executor=Fake())
        assert not writes
        return
    second = initial.execute(*args,executor=Fake())
    assert second['outcome'] == 'no-op'
    assert second['consumerVerified'] is False and second['runtimeHealthVerified'] is False
    assert not writes


def test_controller_seed_retains_reviewed_historical_code_and_crd():
    from unified_bundle import canonical, digest
    selected = initial.objects('initial-projection-controller')
    # First-install/handoff inputs are immutable reviewed history. These hashes
    # were checked against the exact b6e89e55ee557f8d089c710d8116f63de5dd0a7f
    # snapshot named by the seed, and remain usable in shallow CI checkouts.
    # Runtime upgrades must not rewrite that history to follow mutable main.
    snapshot = {
        'apiextensions.k8s.io/CustomResourceDefinition/_/apiconformanceruns.conformance.re8ch.com':
            'sha256:2f0842721c85b7d7f6dda2e7bd7f64ef4c3be7ade1cb18a06d38c407a6a2c51a',
        'core/ConfigMap/api-conformance-system/api-conformance-code-c7m4gf45g6':
            'sha256:7141638a1b74a69300196b72f178c96e3e74b3c87326d8ce10ccf8ef173b28b9',
    }
    observed = {}
    for desired in selected:
        if desired['kind']=='CustomResourceDefinition' or (desired['kind']=='ConfigMap' and 'data' in desired):
            observed[initial.object_identity(desired)] = digest(canonical(desired))
    assert observed == snapshot
    role = next(d for d in selected if d['kind']=='Role')
    assert all(not {'create','delete','*'}.intersection(rule['verbs']) for rule in role['rules'])
    contract = initial.contract('initial-projection-controller')
    assert contract['spec']['authorization']['allowClusterScoped'] is True
    assert contract['spec']['authorization']['forceConflictObjects'] == ['rbac.authorization.k8s.io/Role/api-conformance-system/agent-runtime-domain-api-conformance-system']
    assert [d['metadata']['name'] for d in selected if not d['metadata'].get('namespace')] == ['apiconformanceruns.conformance.re8ch.com']


def test_broker_profile_has_only_exact_policy_and_own_state():
    import compile_broker_network_seed as seed
    import yaml
    seed.generate(check=True)
    docs=initial.objects('initial-broker-network')
    assert {initial.object_identity(d) for d in docs}=={
        initial.BROKER_POLICY,'core/ConfigMap/tenant-infrastructure/ssa-state-platform-root-initial-broker-network'}
    assert next(d for d in docs if d['kind']=='NetworkPolicy')==yaml.safe_load(seed.compile_seed())
    value=initial.contract('initial-broker-network')['spec']
    assert value['target']=={'cluster':'re8ch','namespace':'tenant-infrastructure'}
    assert value['authorization']['forceConflictObjects']==[initial.BROKER_POLICY]
    assert value['authorization']['resources']==['core/ConfigMap','networking.k8s.io/NetworkPolicy']
    assert not value['authorization']['allowClusterScoped'] and not value['lifecycle']['prune']
    for profile in ['initial-journal-install','initial-projection-consumer','initial-projection-controller']:
        assert initial.BROKER_POLICY not in {initial.object_identity(d) for d in initial.objects(profile)}


@pytest.mark.parametrize('condition',['missing','replaced'])
def test_broker_existing_object_guard_rejects_before_any_apply(condition):
    writes=[]
    class Fake(initial.Executor):
        def command(self,argv,stdin=None,timeout=60):
            if argv[1]=='get':
                if condition=='missing':
                    raise ValueError('NotFound')
                return SimpleNamespace(stdout='replacement-uid 2',returncode=0)
            writes.append(argv)
            raise AssertionError('mutation must not execute')
    executor=Fake();executor.initial_profile='initial-broker-network';executor.broker_policy_uid='original-uid'
    with pytest.raises(Exception,match='missing or replaced'):
        executor.apply(initial.objects('initial-broker-network'),'fixed-manager',dry_run=False,force_objects={initial.BROKER_POLICY})
    assert not writes


def test_broker_prepare_binds_existing_uid_to_plan_hash(monkeypatch,tmp_path):
    import publisher_receipt
    monkeypatch.setattr(publisher_receipt,'verify_completed_receipt',lambda *args:{'runAttempt':1,'receiptPredicateDigest':'sha256:'+'c'*64})
    profile='initial-broker-network';initial.compile_profile(profile,tmp_path)
    monkeypatch.setattr(initial,'owner_target',lambda *_:{'clusterRef':'re8ch','apiServiceUID':'reviewed'})
    current=['original-uid']
    class Fake(initial.Executor):
        def command(self,argv,stdin=None,timeout=60):
            if argv[0]=='cosign':
                return SimpleNamespace(stdout=json.dumps([{'critical':{'identity':{'docker-reference':(initial.REGISTRY+profile).removeprefix('oci://')},'image':{'docker-manifest-digest':'sha256:'+'a'*64}}}]))
            assert argv[1]=='get'
            return SimpleNamespace(stdout=current[0]+' 1',returncode=0)
    args=(profile,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/4140','audit://window',tmp_path)
    first=initial.prepare(*args,Fake())
    current[0]='replacement-uid'
    second=initial.prepare(*args,Fake())
    assert first['target']=={'clusterRef':'re8ch','apiServiceUID':'reviewed'}
    assert second['target']==first['target']
    assert first['planHash']!=second['planHash']
    assert first['existingObjects']==[{'object':initial.BROKER_POLICY,'uid':'original-uid'}]


def test_broker_inventory_rejects_cross_namespace(monkeypatch,tmp_path):
    import yaml
    source=tmp_path/'operations/releases/platform-root-seed';source.mkdir(parents=True)
    policy=copy.deepcopy(next(d for d in initial.objects('initial-broker-network') if d['kind']=='NetworkPolicy'))
    policy['metadata']['namespace']='ai-operations'
    (source/'broker-network-bootstrap.yaml').write_text(yaml.safe_dump_all([policy]))
    monkeypatch.setattr(initial,'ROOT',tmp_path)
    with pytest.raises(ValueError,match='inventory differs'):
        initial.objects('initial-broker-network')


def test_broker_replaced_after_apply_cannot_pass_readback():
    docs=initial.objects('initial-broker-network')
    class Fake:
        broker_policy_uid='original-uid'
        def command(self,argv):
            value=copy.deepcopy(next(d for d in docs if d['kind']==argv[2]))
            value['metadata']['uid']='replacement-uid' if value['kind']=='NetworkPolicy' else 'state-uid'
            return SimpleNamespace(stdout=json.dumps(value))
    with pytest.raises(ValueError,match='replaced'):
        initial.readback(Fake(),'initial-broker-network')


def test_prepare_requires_completed_proof_after_artifact_signature(monkeypatch,tmp_path):
    import publisher_receipt
    profile='initial-projection-consumer';initial.compile_profile(profile,tmp_path)
    order=[]
    class Fake:
        def command(self,argv,**kwargs):
            assert argv[:2]==['cosign','verify'];order.append('artifact-signature')
            return SimpleNamespace(stdout=json.dumps([{'critical':{'identity':{'docker-reference':(initial.REGISTRY+profile).removeprefix('oci://')},'image':{'docker-manifest-digest':'sha256:'+'a'*64}}}]))
    def completed(*args):
        assert order==['artifact-signature'];order.append('completed-proof')
        return {'runAttempt':2,'receiptPredicateDigest':'sha256:'+'c'*64}
    monkeypatch.setattr(publisher_receipt,'verify_completed_receipt',completed)
    monkeypatch.setattr(initial,'owner_target',lambda *_:{'clusterRef':'re8ch'})
    plan=initial.prepare(profile,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/4140','audit://window',tmp_path,Fake())
    assert order==['artifact-signature','completed-proof']
    assert plan['publisherRunAttempt']==2 and plan['publisherReceiptDigest']=='sha256:'+'c'*64
    def reject(*args):raise ValueError('no completed signed proof')
    monkeypatch.setattr(publisher_receipt,'verify_completed_receipt',reject)
    with pytest.raises(ValueError,match='completed signed proof'):
        initial.prepare(profile,'sha256:'+'a'*64,'a'*40,'1','issue://re8ch/service-backend/4140','audit://window',tmp_path,Fake())


def test_native_source_verification_has_no_anonymous_api_fallback():
    source=(ROOT/'operations/releases/platform_root_initial.py').read_text()
    assert 'api.github.com' not in source and 'urllib.request' not in source

def test_installation_verifier_has_no_operator_or_issuance_rights():
    docs = initial.objects('initial-installation-reviewer')
    by_kind = {d['kind']: d for d in docs}
    assert len(docs) == len(by_kind) == 4
    account = by_kind['ServiceAccount']
    assert account['automountServiceAccountToken'] is False
    assert by_kind['ClusterRole']['rules'] == [
        {'apiGroups': ['authentication.k8s.io'], 'resources': ['tokenreviews'], 'verbs': ['create']}
    ]
    binding = by_kind['ClusterRoleBinding']
    assert binding['subjects'] == [{'kind': 'ServiceAccount', 'namespace': 'auth',
                                    'name': 'biziops-installation-reviewer'}]
    assert binding['roleRef'] == {'kind': 'ClusterRole', 'apiGroup': 'rbac.authorization.k8s.io',
                                  'name': by_kind['ClusterRole']['metadata']['name']}


@pytest.mark.parametrize('profile,names', [
    ('initial-tenant-agent-migrations', ['supabase-tenant-agent-directory-v1', 'supabase-tenant-agent-grants-v1']),
    ('initial-agent-enrollment-access', ['supabase-tenant-agent-enrollment-v1']),
    ('initial-siren-preflight-access', ['billing-siren-preflight-v1']),
    ('initial-node-device-access', ['supabase-identity-node-device-v1']),
    ('initial-sign-in-feedback-access', ['supabase-sign-in-feedback-rollback-v1', 'supabase-sign-in-feedback-v1']),
    ('initial-resource-tree-access', ['supabase-resource-tree-rollback-v1', 'supabase-resource-tree-v1']),
    ('initial-centurion-retire-access', ['supabase-centurion-retire-v1']),
    ('initial-agent-key-access', ['supabase-tenant-agent-key-v1']),
])
def test_customer_migration_grant_is_bounded(monkeypatch, profile, names):
    docs = {doc['kind']: doc for doc in initial.objects(profile)}
    assert set(docs) == {'Role', 'RoleBinding', 'ConfigMap'}
    namespace = 'supabase-pg-re8ch' if profile == 'initial-siren-preflight-access' else 'supabase-identity'
    assert all(d['metadata']['namespace'] == namespace for d in docs.values())
    assert docs['RoleBinding']['subjects'] == [{
        'kind': 'Group', 'apiGroup': 'rbac.authorization.k8s.io',
        'name': ('re8ch:release-executor:siren-preflight' if profile == 'initial-siren-preflight-access'
                 else 're8ch:release-executor:identity-access')}]
    assert docs['RoleBinding']['roleRef']['name'] == docs['Role']['metadata']['name']
    assert docs['Role']['rules'] == [
        {'apiGroups': [group], 'resources': [resource], 'verbs': ['get', 'patch'],
         'resourceNames': names}
        for group, resource in [('', 'configmaps'), ('batch', 'cronjobs' if profile == 'initial-eighti-mesh-v1-access' else 'jobs')]]
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == []
    docs['Role']['rules'][0]['verbs'].append('delete')
    monkeypatch.setattr(initial.yaml, 'safe_load_all', lambda _: [docs['Role'], docs['RoleBinding']])
    with pytest.raises(ValueError, match='approved scope'):
        initial.objects(profile)


@pytest.mark.parametrize('profile,namespace,resource_names', [
    ('initial-oauth-client-repair', 'supabase-identity', ['supabase-oauth-client-type-v1']),
    ('initial-agent-channel-access', 'supabase-identity', ['supabase-tenant-agent-channel-v1']),
    ('initial-catalog-approval-access', 'supabase-pg-re8ch', ['billing-catalog-approval-v1']),
    ('initial-catalog-invocation-access', 'supabase-pg-re8ch', ['billing-catalog-invocation-v1']),
    ('initial-catalog-native-mcp-access', 'supabase-pg-re8ch', ['billing-catalog-native-mcp-v1']),
    ('initial-eighti-catalog-supplier-access', 'supabase-pg-re8ch', ['billing-catalog-publication-v1', 'billing-eighti-services-v1']),
    ('initial-eighti-openapi-access', 'supabase-pg-re8ch', ['billing-catalog-direct-v1','billing-catalog-openapi-grant-v1']),
    ('initial-eighti-metered-access', 'supabase-pg-re8ch', ['billing-eighti-resolver-v2', 'billing-eighti-subscription-v1']),
    ('initial-eighti-resolver-access', 'supabase-pg-re8ch', ['billing-eighti-resolver-v1', 'billing-eighti-read-v1', 'billing-eighti-confirm-v1', 'billing-eighti-health-v1']),
    ('initial-harbor-dispatch-access', 'supabase-identity', ['supabase-harbor-membership-v4']),
    ('initial-harbor-session-access', 'supabase-identity', ['supabase-harbor-membership-v3']),
    ('initial-harbor-review-access', 'supabase-identity', ['supabase-harbor-membership-v2']),
    ('initial-harbor-membership-access', 'supabase-identity', ['supabase-harbor-membership-v1']),
    ('initial-eighti-publish-access', 'supabase-pg-re8ch', ['billing-catalog-eighti-meta-v1', 'billing-catalog-provider-v1', 'billing-eighti-meta-v1']),
    ('initial-eighti-install-access', 'supabase-pg-re8ch', ['billing-eighti-install-v1']),
    ('initial-eighti-inbox-v1-access', 'supabase-pg-re8ch', ['billing-eighti-inbox-v1']),
    ('initial-eighti-hive-v1-access', 'supabase-pg-re8ch', ['billing-eighti-hive-v1']),
    ('initial-eighti-hive-v2-access', 'supabase-pg-re8ch', ['billing-eighti-hive-v2']),
    ('initial-eighti-mesh-v1-access', 'supabase-pg-re8ch', ['billing-eighti-mesh-v1']),
    ('initial-eighti-renew-v1-access', 'supabase-pg-re8ch', ['billing-eighti-renew-v1']),
    ('initial-eighti-peer-v1-access', 'supabase-pg-re8ch', ['billing-eighti-peer-v1']),
    ('initial-eighti-maildiag-v1-access', 'supabase-pg-re8ch', ['billing-eighti-maildiag-v1']),
    ('initial-eighti-install-v2-access', 'supabase-pg-re8ch', ['billing-eighti-install-v2']),
    ('initial-billing-provider-access', 'supabase-pg-re8ch', ['billing-catalog-provider-v1', 'billing-eighti-meta-v1']),
])
def test_migration_grant_is_bounded(monkeypatch, profile, namespace, resource_names):
    docs = {doc['kind']: doc for doc in initial.objects(profile)}
    assert set(docs) == {'Role', 'RoleBinding', 'ConfigMap'}
    assert all(d['metadata']['namespace'] == namespace for d in docs.values())
    assert docs['RoleBinding']['subjects'] == [{
        'kind': 'Group', 'apiGroup': 'rbac.authorization.k8s.io',
        'name': 're8ch:release-executor:identity-access'}]
    assert docs['RoleBinding']['roleRef']['name'] == docs['Role']['metadata']['name']
    assert docs['Role']['rules'] == [
        {'apiGroups': [group], 'resources': [resource], 'verbs': ['get', 'patch', 'create'] if profile in {'initial-eighti-inbox-v1-access','initial-eighti-hive-v1-access','initial-eighti-hive-v2-access','initial-eighti-mesh-v1-access','initial-eighti-renew-v1-access','initial-eighti-peer-v1-access','initial-eighti-maildiag-v1-access','initial-eighti-install-v2-access','initial-eighti-install-access','initial-eighti-publish-access','initial-catalog-approval-access','initial-catalog-invocation-access','initial-catalog-native-mcp-access','initial-eighti-catalog-supplier-access','initial-eighti-openapi-access','initial-eighti-metered-access','initial-eighti-resolver-access','initial-harbor-dispatch-access','initial-harbor-session-access','initial-harbor-review-access','initial-harbor-membership-access'} else ['get', 'patch'],
         'resourceNames': resource_names}
        for group, resource in [('', 'configmaps'), ('batch', 'cronjobs' if profile == 'initial-eighti-mesh-v1-access' else 'jobs')]]
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == []
    docs['Role']['rules'][0]['verbs'].append('delete')
    monkeypatch.setattr(initial.yaml, 'safe_load_all', lambda _: [docs['Role'], docs['RoleBinding']])
    with pytest.raises(ValueError, match='approved scope'):
        initial.objects(profile)


def test_receipt_writer_requires_live_restricted_admission():
    live = {d['kind']: d for d in initial.objects('initial-receipt-namespace') if d['kind'] != 'ConfigMap'}
    for kind, doc in live.items():
        doc['metadata']['uid'] = kind
    live['Namespace']['status'] = {'phase': 'Active'}
    policy = live['ValidatingAdmissionPolicy']['spec']
    policy['matchConstraints'].update(matchPolicy='Equivalent', namespaceSelector={}, objectSelector={})
    executor = SimpleNamespace(command=lambda cmd: SimpleNamespace(stdout=json.dumps(live[cmd[2]])))
    assert initial.receipt_boundary(executor) == {kind: kind for kind in live}
    policy['matchConstraints']['objectSelector'] = {'matchLabels': {'optional': 'true'}}
    with pytest.raises(ValueError, match='admission policy differs'):
        initial.receipt_boundary(executor)
    assert initial.contract('initial-receipt-writer')['spec']['authorization']['forceConflictObjects'] == []


def test_receiver_membership_is_read_replica_only(monkeypatch):
    profile = 'initial-receiver-membership'
    policy, = [d for d in initial.objects(profile) if d['kind'] != 'ConfigMap']
    assert policy['kind'] == 'CiliumNetworkPolicy'
    assert policy['spec'] == {
        'endpointSelector': {'matchLabels': {'app': 'session-custody'}},
        'egress': [{'toEndpoints': [{'matchLabels': {
            'k8s:io.kubernetes.pod.namespace': 'supabase-identity',
            'k8s:app.kubernetes.io/component': 'rest-ro'}}],
            'toPorts': [{'ports': [{'port': '3000', 'protocol': 'TCP'}]}]}]}
    policy['spec']['egress'][0]['toEndpoints'] = [{}]
    monkeypatch.setattr(initial.yaml, 'safe_load_all', lambda _: [policy])
    with pytest.raises(ValueError, match='approved scope'):
        initial.objects(profile)


def test_invocation_rest_delivery_is_limited_to_named_objects():
    profile = 'initial-invocation-rest-access'
    docs = {doc['kind']: doc for doc in initial.objects(profile)}
    assert all(d['metadata']['namespace'] == 'supabase-billing' for d in docs.values())
    assert docs['Role']['rules'] == [
        {'apiGroups': [group], 'resources': [resource], 'verbs': ['get', 'patch'],
         'resourceNames': [name]}
        for group, resource, name in [
            ('apps', 'deployments', 'billing-invocation-rest'),
            ('', 'services', 'supabase-billing-rest-rw'),
            ('networking.k8s.io', 'networkpolicies', 'billing-invocation-rest')]]
    assert docs['RoleBinding']['subjects'] == [{
        'kind': 'Group', 'apiGroup': 'rbac.authorization.k8s.io',
        'name': 're8ch:release-executor:identity-access'}]
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == []


def test_pillars_requires_own_approval_and_never_adopts(tmp_path):
    profile = initial.PILLARS
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5438'
    with pytest.raises(ValueError, match='owner approval'):
        initial.prepare(profile, 'sha256:'+'a'*64, 'a'*40, '1',
                        'issue://re8ch/service-backend/4140', 'audit://test', tmp_path, None)
    spec = initial.contract(profile)['spec']
    assert spec['authorization']['forceConflictObjects'] == []
    assert set(spec['authorization']['resources']) == {
        'core/ConfigMap', 'core/Namespace', 'tenancy.re8ch.com/Tenant'}
    calls = []
    class Race(initial.Executor):
        def command(self, argv, stdin=None, timeout=60):
            calls.append(argv)
            assert argv[:2] == ['kubectl', 'create']
            raise RuntimeError('AlreadyExists')

    executor = Race()
    executor.initial_profile = profile
    executor.create_only_expected = {initial.object_identity(obj): obj for obj in initial.objects(profile)}
    tenant = next(obj for obj in initial.objects(profile) if obj['kind'] == 'Tenant')
    manager = spec['authorization']['fieldManager']
    changed = copy.deepcopy(tenant)
    changed['spec']['grants'] = [{'name': 'host-db'}]
    with pytest.raises(ValueError, match='create-only'):
        executor.apply([changed], manager, False)
    with pytest.raises(ValueError, match='create-only'):
        executor.apply([tenant], manager, False, {'anything'})
    assert not calls
    with pytest.raises(RuntimeError, match='AlreadyExists'):
        executor.apply([tenant], manager, False)
    assert len(calls) == 1


def test_customer_catalog_exact_permissions_and_approval():
    profile = initial.CATALOG_IMAGE
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5460'
    spec = initial.contract(profile)['spec']
    assert spec['authorization']['forceConflictObjects'] == []
    assert not spec['authorization']['allowClusterScoped']
    docs = initial.objects(profile)
    assert {d['metadata']['namespace'] for d in docs} == {'payments'}
    role, = [d for d in docs if d['kind'] == 'Role']
    assert role['rules'] == [
        {'apiGroups': ['apps'], 'resources': ['deployments'],
         'verbs': ['get','patch'], 'resourceNames': ['re8ch-catalog']},
        {'apiGroups': [''], 'resources': ['configmaps'],
         'verbs': ['get','patch'], 'resourceNames': ['ssa-state-main-commerce-billing-customer-catalog']},
    ]
    binding, = [d for d in docs if d['kind'] == 'RoleBinding']
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert binding['subjects'] == [{'kind': 'Group', 'apiGroup':'rbac.authorization.k8s.io',
                                    'name': 're8ch:release-executor:commerce-billing'}]


def test_catalog_access_requires_matching_checked_admission():
    items = {d['kind']: d for d in initial.objects(initial.CATALOG_GUARD)}
    policy = items['ValidatingAdmissionPolicy']
    binding = items['ValidatingAdmissionPolicyBinding']
    policy['metadata']['generation'] = 1
    policy['status'] = {'observedGeneration': 1, 'typeChecking': {}}

    class ReadOnly:
        def command(self, argv):
            assert argv[:2] == ['kubectl', 'get']
            return SimpleNamespace(stdout=json.dumps(items[argv[2]]))

    initial.verify_catalog_guard(ReadOnly())
    policy['status']['typeChecking']['expressionWarnings'] = ['invalid']
    with pytest.raises(ValueError, match='type check'):
        initial.verify_catalog_guard(ReadOnly())
    policy['status']['typeChecking'] = {}
    binding['spec']['validationActions'] = ['Audit']
    with pytest.raises(ValueError, match='altered'):
        initial.verify_catalog_guard(ReadOnly())


def test_catalog_guard_upgrade_is_existing_only_and_rejects_drift():
    profile = initial.GUARD_UPGRADE
    auth = initial.contract(profile)['spec']['authorization']
    assert auth['forceConflictObjects'] == [initial.GUARD_ID]
    assert initial.EXACT_APPROVALS[profile] == initial.CATALOG_APPROVAL
    docs = {d['kind']:d for d in initial.objects(initial.CATALOG_GUARD)}
    policy = docs['ValidatingAdmissionPolicy']
    policy['metadata'].update(uid='a3e03df4-ac8b-4c7f-b826-e582c4a735e3',resourceVersion='42')
    binding = docs['ValidatingAdmissionPolicyBinding']
    binding['metadata']['uid'] = '0f910836-707c-469b-929e-8eb284d5039f'
    class ReadOnly:
        def command(self, argv):
            assert argv[:2] == ['kubectl','get']
            return SimpleNamespace(stdout=json.dumps(docs[argv[2]]))
    assert initial.catalog_guard_version(ReadOnly())['resourceVersion'] == '42'
    binding['spec']['validationActions'] = ['Audit']
    with pytest.raises(ValueError,match='binding drift'):
        initial.catalog_guard_version(ReadOnly())
    binding['spec']['validationActions'] = ['Deny']
    policy['spec']['validations'].pop()
    with pytest.raises(ValueError,match='spec drift'):
        initial.catalog_guard_version(ReadOnly())


def test_tenant_workload_identity_has_no_token_or_grants():
    docs = initial.objects('initial-tenant-workload-account')
    assert len(docs) == 2
    account, = (obj for obj in docs if obj['kind'] == 'ServiceAccount')
    assert account == {'apiVersion': 'v1', 'kind': 'ServiceAccount',
                       'metadata': {'name': 'tenant-workload', 'namespace': 're8ch-default'},
                       'automountServiceAccountToken': False}
    assert {obj['kind'] for obj in docs} == {'ServiceAccount', 'ConfigMap'}


@pytest.mark.parametrize('image', sorted(initial.CATALOG_IMAGES))
def test_retire_catalog_exact_group_after_verified_delivery(image, monkeypatch):
    profile = initial.RETIRE_GROUP
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == [initial.RETIRE_ID]
    assert {initial.object_identity(d) for d in initial.objects(profile)} == {
        initial.RETIRE_ID, 'core/ConfigMap/payments/ssa-state-platform-root-initial-catalog-group-retire-r2'}
    assert next(d for d in initial.objects(profile) if d['kind']=='RoleBinding')['subjects'] == []
    monkeypatch.setattr(initial, 'verify_catalog_guard', lambda executor: None)
    release = initial.CATALOG_RELEASE
    artifact = 'sha256:'+'1'*64
    state = dict(releaseId=release, blocked=False, lastOperationId='abc', appliedDigest=artifact,
                 acceptedDigest=artifact, inventory=['apps/Deployment/payments/re8ch-catalog'])
    result = dict(releaseId=release, observedDigest=artifact, operationId='abc',
                  outcome='applied', application=dict(status='complete'))
    live = {d['kind']: d for d in initial.objects(initial.CATALOG_IMAGE) if d['kind'] != 'ConfigMap'}
    live['Role']['metadata']['uid'] = '23ed7405-f444-4e1d-aeb1-9a10a6249ed5'
    binding = live['RoleBinding']
    binding['metadata'].update(uid='b24f2b0f-d1ed-4117-bbb8-5099b669840e',resourceVersion='15')
    live['ConfigMap'] = dict(kind='ConfigMap',metadata=dict(namespace='payments',name='ssa-state-'+release),
                             data={'accepted-state.json':json.dumps(state),'last-result.json':json.dumps(result)})
    live['Deployment'] = dict(kind='Deployment',
        metadata=dict(name='re8ch-catalog',namespace='payments',generation=4,uid='a100e25c-102d-491b-9f02-86f1f6023b76',
                      annotations={'delivery.re8ch.com/artifact-digest':artifact,'delivery.re8ch.com/release-id':release}),
        spec=dict(replicas=1,template=dict(spec=dict(containers=[dict(name='catalog',image=image)]))),
        status=dict(observedGeneration=4,availableReplicas=1,replicas=1,updatedReplicas=1,readyReplicas=1))

    class Reader:
        def command(self, argv):
            assert argv[:2] == ['kubectl','get']
            return SimpleNamespace(stdout=json.dumps(live[argv[2]]))

    reader = Reader()
    proof = initial.catalog_retirement(reader)
    binding['subjects'].append(dict(kind='Group',name='extra'))
    with pytest.raises(ValueError,match='group drift'):
        initial.catalog_retirement(reader)
    binding.pop('subjects')
    with pytest.raises(ValueError,match='group drift'):
        initial.catalog_retirement(reader)
    assert initial.catalog_retirement(reader,after=True) == proof
    live['Deployment']['status']['readyReplicas'] = 0
    with pytest.raises(ValueError,match='incomplete'):
        initial.catalog_retirement(reader,after=True)
    live['Deployment']['status']['readyReplicas'] = 1
    live['ConfigMap']['data']['accepted-state.json'] = json.dumps(dict(state,blocked=True))
    with pytest.raises(ValueError,match='receipt'):
        initial.catalog_retirement(reader,after=True)


def test_eighti_invocation_private_transport():
    profile = 'initial-eighti-invocation-tls'
    resources = {r['kind']: r for r in initial.objects(profile)}
    assert set(resources) == {'NetworkPolicy', 'Certificate', 'Service', 'ConfigMap'}
    service = resources['Service']['spec']
    assert service['type'] == 'ClusterIP'
    assert service['selector'] == {'app': 'tenant-control-controller'}
    assert service['ports'] == [dict(name='https', protocol='TCP', port=19451, targetPort=19451)]
    cert = resources['Certificate']['spec']
    assert cert['dnsNames'] == ['eighti-invocation.service.re8ch.com']
    assert cert['secretName'] == 'eighti-invocation-tls'
    assert cert['issuerRef']['name'] == 're8ch-service-dns01'
    policy = resources['NetworkPolicy']['spec']
    assert policy['podSelector']['matchLabels'] == service['selector']
    assert policy['ingress'] == [{
        'from': [{'podSelector': {'matchLabels': {
            'app.kubernetes.io/name': 'eighti-runtime', 'app.kubernetes.io/part-of': '8i'}}}],
        'ports': [{'protocol': 'TCP', 'port': 19451}]}]
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5506'


def test_certificate_placement_is_create_only_and_does_not_override_webhook():
    profile = 'initial-certificate-placement'
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5511'
    resources = {r['kind']: r for r in initial.objects(profile)}
    assert set(resources) == {'HelmChartConfig', 'ConfigMap'}
    config = resources['HelmChartConfig']
    assert config['metadata'] == {'namespace': 'kube-system', 'name': 'cert-manager'}
    assert set(config['spec']) == {'failurePolicy', 'valuesContent'}
    assert config['spec']['failurePolicy'] == 'abort'
    selector = {'kubernetes.io/hostname': 'r640'}
    assert initial.yaml.safe_load(config['spec']['valuesContent']) == {
        'nodeSelector': selector, 'cainjector': {'nodeSelector': selector}}


def test_invocation_certificate_preserves_owner_and_rejects_new_identity():
    profile = initial.CERT_ZONE
    original = next(d for d in initial.objects('initial-eighti-invocation-tls') if d['kind'] == 'Certificate')
    replacement = next(d for d in initial.objects(profile) if d['kind'] == 'Certificate')
    original['spec']['dnsNames'] = ['eighti-invocation.re8ch.com']
    assert original == replacement
    auth = initial.contract(profile)['spec']['authorization']
    assert auth['forceConflictObjects'] == []
    assert auth['fieldManager'] == initial.contract('initial-eighti-invocation-tls')['spec']['authorization']['fieldManager']
    executor = SimpleNamespace(command=lambda args: SimpleNamespace(stdout=json.dumps(original)))
    with pytest.raises(ValueError, match='changed or already issued'):
        initial.invocation_version(executor)


def test_eighti_plugin_does_not_replace_shared_endpoint():
    profile = 'initial-eighti-plugin-route'
    resources = {r['kind']: r for r in initial.objects(profile)}
    assert set(resources) == {'HTTPRoute', 'ConfigMap'}
    route = resources['HTTPRoute']
    assert route['metadata']['name'] == 'eighti-plugin-mcp'
    assert route['spec']['hostnames'] == ['tools.service.re8ch.com']
    assert route['spec']['rules'] == [{
        'matches': [{'path': {'type': 'Exact', 'value': path}} for path in (
            '/8iops/mcp', '/.well-known/oauth-protected-resource/8iops/mcp')],
        'backendRefs': [{'name': 'eighti-runtime', 'port': 8080}]}]
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5509'


def test_sponsored_job_private_projection_and_expiry(monkeypatch):
    module = initial.receipts
    ref = 'audit://ssh-broker/ssh_' + 'a' * 32 + '/1800000000'
    monkeypatch.setattr(module.time, 'time', lambda: 1800000001)
    assert module.window(ref) == 1800000900
    template = initial.objects(module.PROFILE)
    secret = next(d for d in template if d['kind'] == 'Secret')
    job = next(d for d in template if d['kind'] == 'Job')
    assert secret['immutable'] and 'data' not in secret
    assert module.PROFILE in initial.CREATE_ONLY_PROFILES
    assert initial.contract(module.PROFILE)['spec']['lifecycle']['stages'][1]['kinds'] == ['Job']
    pod = job['spec']['template']['spec']
    assert pod['serviceAccountName'] == 'birfucate-metering'
    assert pod['automountServiceAccountToken'] is False
    assert not any('persistentVolumeClaim' in v for v in pod['volumes'])
    source = pod['containers'][0]['command'][-1]
    compile(source, '<signed-job>', 'exec')
    assert all(digest in source for digest in module.APPROVED.values())
    assert 'api.re8ch.com' in source and 'usage-settle' not in source
    rows = [{'service': name} for name in module.APPROVED]
    with pytest.raises(ValueError):
        module.verified(rows)
    monkeypatch.setattr(module, 'snapshot', lambda: rows)
    executor = SimpleNamespace(receipt_window=ref, command=lambda args, stdin, timeout: SimpleNamespace(stdout=stdin))
    assert module.create(executor, [], secret) == secret
    assert 'data' not in secret
    monkeypatch.setattr(module.time, 'time', lambda: 1800000900)
    with pytest.raises(ValueError):
        module.create(executor, [], secret)


def test_centurion_initial_acceptance_only(monkeypatch):
    profile = initial.CENTURION
    assert profile in initial.CREATE_ONLY_PROFILES
    docs = initial.objects(profile)
    assert len(docs) == 31
    assert all(o["metadata"]["namespace"] == "re8ch-centurion" for o in docs)
    servers = [o for o in docs if o["kind"] == "StatefulSet"]
    assert len(servers) == 10
    for obj in servers:
        pod = obj["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        assert pod["nodeSelector"] == {"kubernetes.io/hostname": "r640"}
        assert pod["serviceAccountName"] == obj["metadata"]["name"]
        app, = pod["containers"]
        assert app["command"] == ["python3", "/app/native.py", "acceptance"]
        assert all("secret" not in v for v in pod["volumes"])
        claim, = obj["spec"]["volumeClaimTemplates"]
        assert claim["spec"]["accessModes"] == ["ReadWriteOncePod"]
    changed = [o for o in docs if o["kind"] != "ConfigMap"]
    servers[0]["spec"]["replicas"] = 2
    monkeypatch.setattr(initial.yaml, "safe_load_all", lambda _: changed)
    with pytest.raises(ValueError, match="Centurion acceptance"):
        initial.objects(profile)


def test_centurion_repair_is_image_only():
    profile = initial.CENTURION_IMAGE
    docs = initial.objects(profile)
    targets = [d for d in docs if d['kind'] == 'StatefulSet']
    assert len(docs) == 11 and len(targets) == 10
    assert len({d['metadata']['uid'] for d in targets}) == 10
    assert set(initial.contract(profile)['spec']['authorization']['forceConflictObjects']) == {
        initial.object_identity(d) for d in targets}
    for d in targets:
        pod = d['spec']['template']['spec']
        image = pod['containers'][0]['image']
        assert image.startswith('ghcr.io/8iops/agent-town-runtime@sha256:')
        assert d['spec'] == {'template': {'spec': {
            'containers': [{'name': 'codex', 'image': image}],
            'initContainers': [{'name': 'acceptance', 'image': image}]}}}


def test_centurion_repair_rejects_replacement(monkeypatch):
    from types import SimpleNamespace
    executor = initial.Executor()
    executor.initial_profile = initial.CENTURION_IMAGE
    monkeypatch.setattr(executor, 'command', lambda *a, **kw: SimpleNamespace(
        stdout='{"metadata":{"uid":"replacement","generation":1}}'))
    with pytest.raises(ValueError, match='drift or replacement'):
        executor.apply(initial.objects(initial.CENTURION_IMAGE), 'test', True)


def test_centurion_proxy_only(monkeypatch):
    from types import SimpleNamespace
    profile = initial.CENTURION_PROXY
    targets = [d for d in initial.objects(profile) if d['kind'] == 'StatefulSet']
    assert len(targets) == 10
    assert [d['metadata'] for d in targets] == [
        d['metadata'] for d in initial.objects(initial.CENTURION_IMAGE) if d['kind'] == 'StatefulSet']
    proxy = 'http://mihomos-node-cn-local.egress-fabric.svc.cluster.local:17891'
    for d in targets:
        assert d['spec'] == {'template': {'spec': {'containers': [{'name': 'codex', 'env': [
            {'name': key, 'value': proxy} for key in ('HTTPS_PROXY', 'https_proxy')]}]}}}
    executor = initial.Executor()
    executor.initial_profile = profile
    for generation in (1, 3):
        monkeypatch.setattr(executor, 'command', lambda *a, **kw: SimpleNamespace(
            stdout=initial.json.dumps({'metadata': {**targets[0]['metadata'], 'generation': generation}})))
        with pytest.raises(ValueError, match='drift or replacement'):
            executor.apply(targets, 'test', True)
    live = {d['metadata']['name']: d for d in initial.objects(profile)}
    for d in live.values():
        d['metadata'].setdefault('uid', 'state')
        if d['kind'] == 'StatefulSet':
            d['spec']['template']['spec']['containers'][0]['env'].insert(0, {'name': 'NO_PROXY', 'value': 'localhost'})
    monkeypatch.setattr(executor, 'command', lambda args: SimpleNamespace(stdout=initial.json.dumps(live[args[3]])))
    assert len(initial.readback(executor, profile)) == 11
    live[targets[0]['metadata']['name']]['spec']['template']['spec']['containers'][0]['env'].pop()
    with pytest.raises(ValueError, match='readback differs'):
        initial.readback(executor, profile)


def test_centurion_rpc_refresh_only_uses_prior_workloads(monkeypatch):
    from types import SimpleNamespace
    profile = initial.CENTURION_RPC
    baseline = initial.centurion_baseline()
    targets = [d for d in initial.objects(profile) if d['kind'] == 'StatefulSet']
    assert len(targets) == len(baseline) == 10
    assert set(initial.contract(profile)['spec']['authorization']['forceConflictObjects']) == {
        initial.object_identity(d) for d in targets}
    image, = {d['spec']['template']['spec']['containers'][0]['image'] for d in targets}
    assert image.startswith('ghcr.io/8iops/agent-town-runtime@sha256:')
    for target in targets:
        original = baseline[target['metadata']['name']]
        assert target['metadata'] == original['metadata']
        assert target['spec'] == {'template': {'spec': {
            'containers': [{'name': 'codex', 'image': image}],
            'initContainers': [{'name': 'acceptance', 'image': image}]}}}
        assert image != original['spec']['template']['spec']['containers'][0]['image']
    executor = initial.Executor()
    executor.initial_profile = profile
    live = baseline[targets[0]['metadata']['name']]
    monkeypatch.setattr(executor, 'command', lambda *a, **kw: SimpleNamespace(stdout=initial.json.dumps(live)))
    for generation in (2, 4):
        live['metadata']['generation'] = generation
        with pytest.raises(ValueError, match='drift or replacement'):
            executor.apply(targets, 'test', True)
    live['metadata']['generation'] = 3
    live['spec']['template']['spec']['initContainers'][0]['image'] = 'other'
    with pytest.raises(ValueError, match='image drift'):
        executor.apply(targets, 'test', True)


def test_penrose_seed_only_authorizes_tracked_source():
    profile = initial.PENROSE_SOURCE
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == []
    role = next(item for item in initial.objects(profile) if item['kind'] == 'Role')
    assert role['rules'] == [{'apiGroups': [''], 'resources': ['configmaps'],
                              'resourceNames': ['penrose-controller-source-g84b7f4526'],
                              'verbs': ['get', 'patch']}]


def test_centurion_owner_access_has_no_storage_or_delete_permissions():
    docs = initial.objects('initial-centurion-owner-access')
    assert {d['metadata']['namespace'] for d in docs} == {'re8ch-centurion'}
    role, = [d for d in docs if d['kind']=='Role']
    sts, state, logins = role['rules']
    assert sts['resources']==['statefulsets'] and sts['verbs']==['get','patch']
    assert len(sts['resourceNames'])==10
    assert state['resourceNames']==['ssa-state-agent-runtime-exact-centurion']
    assert logins['verbs']==['patch'] and logins['resources']==['secrets']
    assert logins['resourceNames']==[name+'-login' for name in sts['resourceNames']]
    assert all('data' not in d and 'stringData' not in d for d in docs if d['kind']=='Secret')
    assert not initial.contract('initial-centurion-owner-access')['spec']['authorization']['forceConflictObjects']


@pytest.mark.parametrize('profile', sorted(initial.SIREN_CUTOVER))
def test_siren_cutover_preserves_read_access_without_unrelated_grants(profile):
    docs = initial.objects(profile)
    roles = [d for d in docs if d['kind'] == 'Role']
    assert roles
    force = initial.contract(profile)['spec']['authorization']['forceConflictObjects']
    if profile == initial.SIREN_CONTROLLER:
        assert profile in initial.CREATE_ONLY_PROFILES and not force
        assert roles[0]['rules'][0]['resourceNames'] == ['siren-controller-source']
        assert roles[0]['rules'][0]['verbs'] == ['get', 'patch']
    else:
        assert set(force) == {initial.object_identity(d) for d in roles}
        assert all(d['metadata']['uid'] and all(r['verbs'] == ['get'] for r in d['rules']) for d in roles)


def test_placement_promotion_only_changes_audit_policy_and_never_grants_access():
    profile = initial.SIREN_PLACEMENT
    objects = initial.objects(profile)
    assert {d['kind'] for d in objects} == {'ClusterPolicy', 'ConfigMap'}
    policy, = [d for d in objects if d['kind'] == 'ClusterPolicy']
    assert policy['spec']['validationFailureAction'] == 'Audit'
    assert policy['metadata']['uid'] == '4727a7fd-c13e-4e7c-b5b0-272441ce588d'
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == [initial.SIREN_POLICY_ID]


def test_catalog_restore_only_existing_exact_binding():
    profile = initial.RESTORE_GROUP
    docs = initial.objects(profile)
    assert {doc['kind'] for doc in docs} == {'RoleBinding', 'ConfigMap'}
    binding, = (doc for doc in docs if doc['kind']=='RoleBinding')
    assert initial.object_identity(binding) == initial.RETIRE_ID
    assert binding['subjects'] == [{'kind':'Group', 'apiGroup':'rbac.authorization.k8s.io',
                                    'name':'re8ch:release-executor:commerce-billing'}]
    assert initial.EXISTING_TARGETS[profile][0] == initial.RETIRE_ID
    assert initial.EXACT_APPROVALS[profile] == initial.CATALOG_APPROVAL


def test_eclipse_release_is_exact_and_create_only():
    profile = 'initial-eclipse-access'
    assert profile in initial.CREATE_ONLY_PROFILES
    docs = initial.objects(profile)
    assert {o['metadata']['namespace'] for o in docs} == {'re8ch-default'}
    role, = (o for o in docs if o['kind'] == 'Role')
    binding, = (o for o in docs if o['kind'] == 'RoleBinding')
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert [s['name'] for s in binding['subjects']] == ['re8ch:release-executor:delivery-products']
    assert {r['resources'][0] for r in role['rules']} == {
        'configmaps', 'services', 'deployments', 'httproutes', 'ciliumnetworkpolicies'}
    for rule in role['rules']:
        assert rule['verbs'] == ['get', 'patch']
        assert rule['resourceNames'] == (['ssa-state-main-delivery-products-re8ch-eclipse']
                                         if rule['resources'] == ['configmaps'] else ['eclipse-smoke'])


@pytest.mark.parametrize("profile", [initial.RESTORE_GROUP, initial.RETIRE_GROUP])
def test_catalog_group_executor_rechecks_exact_subjects(profile, monkeypatch):
    executor = initial.Executor()
    executor.initial_profile = profile
    executor.catalog_delivery = {"operation": "verified"}
    def verify(client, after):
        assert client is executor and after == (profile == initial.RESTORE_GROUP)
        return {"uid": "current", "resourceVersion": "42"}, executor.catalog_delivery
    monkeypatch.setattr(initial, "catalog_retirement", verify)
    monkeypatch.setattr(initial.SharedExecutor, "apply", lambda self, items, *args: items)
    binding, = (d for d in initial.objects(profile) if d["kind"] == "RoleBinding")
    guarded, = executor.apply([binding], "fixed", True, {initial.RETIRE_ID}, False)
    assert guarded["metadata"]["resourceVersion"] == "42"
    binding["subjects"] = [{"kind": "Group", "name": "other"}]
    with pytest.raises(ValueError, match="unexpected Catalog"):
        executor.apply([binding], "fixed", True, {initial.RETIRE_ID}, False)

@pytest.mark.parametrize("profile", sorted(initial.CREATE_ONLY_PROFILES))
def test_atomic_seed_never_requests_force(profile):
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == []


def test_eclipse_named_ssa_creation_is_not_collection_create():
    docs = initial.objects('initial-eclipse-create')
    role, = (d for d in docs if d['kind'] == 'Role')
    original, = (d for d in initial.objects('initial-eclipse-access') if d['kind'] == 'Role')
    # PATCH performs a second create check with the URL name for absent objects.
    assert role['rules'] == [dict(r, verbs=['create']) for r in original['rules']
                             if r['resourceNames'] == ['eclipse-smoke']]
    assert len(role['rules']) == 4
    binding, = (d for d in docs if d['kind'] == 'RoleBinding')
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert [s['name'] for s in binding['subjects']] == ['re8ch:release-executor:delivery-products']


@pytest.mark.parametrize("profile", sorted(initial.CATALOG_PROFILES))
def test_catalog_delivery_occurrence(profile, tmp_path, monkeypatch):
    import shutil
    import catalog_release as catalog

    for name in ('customer-catalog/resources.yaml', 'customer-catalog-release.json',
                 'platform-root-seed/catalog-image-guard.yaml'):
        dest = tmp_path / name
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(catalog.ROOT / name, dest)
    monkeypatch.setattr(catalog, 'ROOT', tmp_path)
    original = {'metadata': {'annotations': {}}}
    accepted = {'acceptedDigest': catalog.LEGACY[profile]}
    first = catalog.lock()
    assert catalog.advance(profile, original, accepted, first)
    with pytest.raises(ValueError, match='legacy'):
        catalog.advance(profile, original, {'acceptedDigest': 'unrelated'}, first)
    original['metadata']['annotations'][catalog.GENERATION] = catalog.marker(first)
    assert not catalog.advance(profile, original, accepted, first)
    catalog.promote(first['issue'] + 1, first['rollback'])
    second = catalog.lock()
    assert catalog.advance(profile, original, accepted, second)
    original['metadata']['annotations'][catalog.GENERATION] = catalog.marker(second)
    with pytest.raises(ValueError, match='superseded'):
        catalog.advance(profile, original, accepted, first)
    with pytest.raises(ValueError, match='conflicting'):
        catalog.advance(profile, original, accepted, dict(first, issue=second['issue']))
    catalog.promote(second['issue'] + 1, first['target'])
    rollback = catalog.lock()
    assert first['target'] == rollback['target']
    assert catalog.marker(first) != catalog.marker(rollback)
    assert catalog.advance(profile, original, accepted, rollback)


@pytest.mark.parametrize('profile', ['initial-workload-executor-access', 'initial-eighti-openapi-access'])
def test_access_revision_requires_reviewed_parent_and_complete_identity_set(profile):
    old = initial.ACCESS_PREDECESSORS[profile]
    refs = [dict(apiVersion='v1', kind='ConfigMap', name='state', namespace='tenant', uid='uid')]
    inventory = ['core/ConfigMap/tenant/state']
    accepted = dict(acceptedDigest=old, appliedDigest=old, inventory=inventory, objectRefs=refs)
    assert initial.access_revision(profile, accepted, 'next', inventory) == {inventory[0]: 'uid'}
    assert initial.access_revision(profile, accepted, old, inventory) is None
    assert initial.access_revision('initial-workload-images-access', accepted, 'next', inventory) is None
    for changed in [dict(acceptedDigest='unknown'), dict(appliedDigest='unknown'), dict(inventory=[]),
                    dict(objectRefs=refs*2), dict(objectRefs=[]), dict(objectRefs=[dict(refs[0], uid='')])]:
        with pytest.raises(ValueError):
            initial.access_revision(profile, {**accepted, **changed}, 'next', inventory)
    with pytest.raises(ValueError, match='replaced'):
        initial.verify_access_uids(SimpleNamespace(command=lambda _: SimpleNamespace(
            stdout='{"metadata":{"uid":"different"}}')), profile, {})


def test_personal_network_uses_tenancy_api_and_preserves_grant_order():
    profile = 'initial-personal-network'
    tenant = next(doc for doc in initial.objects(profile) if doc['kind'] == 'Tenant')
    grants = tenant['spec']['grants']
    assert len(grants) == 5
    assert grants[2] == dict(name='personal-standard-network', consumableRef='network.tenant.v1',
                             roleRef='operator', lifecycle='Active')
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == [initial.object_identity(tenant)]
    def get(argv):
        if argv[2] == 'ConfigMap':
            doc = next(doc for doc in initial.objects(profile) if doc['kind'] == 'ConfigMap')
            doc['metadata']['uid'] = 'state'
            return SimpleNamespace(stdout=json.dumps(doc))
        assert argv[2] == 'tenants.tenancy.re8ch.com'
        return SimpleNamespace(stdout=json.dumps(tenant))
    initial.readback(SimpleNamespace(command=get), profile)


def test_executor_diagnostics_only_read_namespace_resources():
    import yaml
    seed = ROOT / 'operations/releases/platform-root-seed/workload-executor-access.yaml'
    docs = list(yaml.safe_load_all(seed.read_text()))
    role = next(d for d in docs if d['metadata']['name'] == 'catalog-workload-executor')
    reads = {(g, r): sorted(rule['verbs']) for rule in role['rules']
             for g in rule['apiGroups'] for r in rule['resources']
             if r not in {'services', 'deployments', 'httproutes'}}
    assert reads == {
        ('apps', 'replicasets'): ['list'], ('', 'pods'): ['get', 'list'],
        ('', 'events'): ['list'], ('', 'pods/log'): ['get'],
        ('metrics.k8s.io', 'pods'): ['get'],
    }
    assert not any(d['kind'] == 'ClusterRoleBinding' and d['roleRef']['name'] == role['metadata']['name']
                   for d in docs)


def test_personal_database_appends_one_scoped_grant():
    old, new = [next(d for d in initial.objects(profile) if d['kind'] == 'Tenant')
                for profile in ('initial-personal-network', 'initial-personal-database')]
    assert new['spec']['grants'][:-1] == old['spec']['grants']
    assert new['spec']['grants'][-1] == dict(name='personal-standard-database',
        consumableRef='database.postgresql.shared.v1', roleRef='operator', lifecycle='Active')
    assert new['metadata'] == old['metadata']


def test_siren_guard_is_unbound_and_rejects_scope_drift(monkeypatch):
    profile = 'initial-siren-payment-guard'
    resources = {d['kind']: d for d in initial.objects(profile) if d['kind'] != 'ConfigMap'}
    assert set(resources) == {'Role', 'ValidatingAdmissionPolicy', 'ValidatingAdmissionPolicyBinding'}
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5751'
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == []
    role = resources['Role']
    assert role['metadata']['namespace'] == 'payments'
    assert role['rules'] == [{'apiGroups': [''], 'resources': ['secrets'],
                              'resourceNames': ['siren-stripe-live', 'siren-paypal-live'], 'verbs': ['patch']}]
    policy = resources['ValidatingAdmissionPolicy']['spec']
    assert policy['failurePolicy'] == 'Fail'
    keys = policy['validations'][-1]['expression']
    assert "size(object.data) == 2" in keys
    assert "['PAYPAL_CLIENT_ID', 'PAYPAL_CLIENT_SECRET']" in keys
    assert policy['matchConditions'][0]['expression'] == (
        "request.userInfo.username == 'system:serviceaccount:siren-payment-executor:siren-payment-credential-writer'")
    assert resources['ValidatingAdmissionPolicyBinding']['spec'] == {
        'policyName': 'siren-payment-credential-writer', 'validationActions': ['Deny']}
    for path, value in [(('Role', 'rules', 0, 'verbs'), ['get', 'patch']),
                        (('ValidatingAdmissionPolicy', 'spec', 'validations'), []),
                        (('ValidatingAdmissionPolicyBinding', 'spec', 'validationActions'), ['Warn'])]:
        changed = copy.deepcopy(resources)
        cursor = changed
        for part in path[:-1]:
            cursor = cursor[part]
        cursor[path[-1]] = value
        monkeypatch.setattr(initial.yaml, 'safe_load_all', lambda _: list(changed.values()))
        with pytest.raises(ValueError, match='approved scope'):
            initial.objects(profile)


def test_siren_guard_refuses_preexisting_binding():
    data = {'items': []}
    executor = SimpleNamespace(command=lambda cmd: SimpleNamespace(stdout=json.dumps(data)))
    initial.require_unbound_siren_role(executor)
    data['items'].append({'roleRef': {'kind': 'Role', 'name': 'siren-payment-credential-writer'}})
    with pytest.raises(ValueError, match='unbound Role'):
        initial.require_unbound_siren_role(executor)
    data.update(items=[], metadata={'continue': 'more'})
    with pytest.raises(ValueError, match='incomplete'):
        initial.require_unbound_siren_role(executor)


def test_siren_guard_readback_rejects_mutated_selector():
    profile = 'initial-siren-payment-guard'
    docs = {d['kind']: d for d in initial.objects(profile)}
    for kind, obj in docs.items():
        obj['metadata']['uid'] = kind
    policy = docs['ValidatingAdmissionPolicy']['spec']['matchConstraints']
    policy.update(matchPolicy='Equivalent', namespaceSelector={}, objectSelector={})
    docs['rolebindings.rbac.authorization.k8s.io'] = {'items': []}
    executor = SimpleNamespace(command=lambda cmd: SimpleNamespace(stdout=json.dumps(docs[cmd[2]])))
    initial.readback(executor, profile)
    policy['objectSelector'] = {'matchLabels': {'ignore': 'true'}}
    with pytest.raises(ValueError, match='scope drift'):
        initial.readback(executor, profile)


def test_siren_preflight_never_adopts_or_binds_the_shared_group(tmp_path, monkeypatch):
    profile = 'initial-siren-preflight-access'
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5722'
    with pytest.raises(ValueError, match='owner approval'):
        initial.prepare(profile, 'sha256:' + 'a' * 64, 'a' * 40, '1',
                        'issue://re8ch/service-backend/5709', 'audit://test', tmp_path, None)
    executor = initial.Executor()
    executor.initial_profile = profile
    executor.create_only_expected = {initial.object_identity(d): d for d in initial.objects(profile)}
    manager = initial.contract(profile)['spec']['authorization']['fieldManager']
    binding = next(d for d in initial.objects(profile) if d['kind'] == 'RoleBinding')
    shared = copy.deepcopy(binding)
    shared['subjects'][0]['name'] = 're8ch:release-executor:identity-access'

    def occupied(argv, *args, **kwargs):
        assert argv[:2] == ['kubectl', 'create']
        raise RuntimeError('AlreadyExists')

    monkeypatch.setattr(executor, 'command', occupied)
    with pytest.raises(ValueError, match='create-only'):
        executor.apply([shared], manager, False)
    with pytest.raises(RuntimeError, match='AlreadyExists'):
        executor.apply([binding], manager, False)


def test_nuclio_observer_requires_exact_issue_and_immutable_readers(tmp_path, monkeypatch):
    profile = initial.NUCLIO_OBSERVER
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5746'
    with pytest.raises(ValueError, match='owner approval'):
        initial.prepare(profile, 'sha256:' + 'a' * 64, 'a' * 40, '1',
                        'issue://re8ch/service-backend/5725', 'audit://test', tmp_path, None)
    docs = initial.objects(profile)
    assert len(docs) == 7
    assert all(item['metadata']['namespace'] == 'nuclio' for item in docs)
    for item in docs:
        if item['kind'] == 'Role':
            for rule in item['rules']:
                assert set(rule['verbs']) <= {'get', 'list', 'watch'}
                assert set(rule['resources']) <= {
                    'pods', 'nucliofunctions', 'nuclioprojects', 'nucliofunctionevents', 'nuclioapigateways'
                }
    path = Path('operations/releases/platform-root-seed/nuclio-observer.yaml')
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text((ROOT / path).read_text().replace('nucliofunctions', 'secrets'))
    monkeypatch.setattr(initial, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='Nuclio observer inventory differs'):
        initial.objects(profile)


@pytest.mark.parametrize('kind,subject,extra', [
    ('rolebindings', {'kind': 'ServiceAccount', 'name': 'nuclio-controller-observer'}, {}),
    ('clusterrolebindings', {'kind': 'User', 'name': 'system:serviceaccount:nuclio:nuclio-dashboard-observer'}, {}),
    ('rolebindings', {'kind': 'ServiceAccount', 'namespace': 'nuclio', 'name': 'nuclio-dashboard-observer'},
     {'metadata': {'namespace': 'other'}}),
    ('rolebindings', {'kind': 'User', 'name': 'other'}, {'roleRef': {'kind': 'Role', 'name': 'nuclio-pod-observer'}}),
])
def test_nuclio_observer_rejects_dormant_bindings(kind, subject, extra):
    target = {'metadata': {'namespace': 'nuclio'} if kind == 'rolebindings' else {},
              'roleRef': {'kind': 'ClusterRole', 'name': 'other'}, 'subjects': [subject], **extra}
    result = {'items': []}

    def command(args):
        data = result if args[2].split('.')[0] == kind else {'items': []}
        return SimpleNamespace(stdout=json.dumps(data))

    executor = SimpleNamespace(command=command)
    initial.require_unused_nuclio_observers(executor)
    result['metadata'] = {'continue': 'truncated'}
    with pytest.raises(ValueError, match='incomplete Nuclio'):
        initial.require_unused_nuclio_observers(executor)
    result.clear()
    result['items'] = [target]
    with pytest.raises(ValueError, match='Nuclio observer'):
        initial.require_unused_nuclio_observers(executor)


def test_workload_input_auth_uses_exact_identity_and_tls(tmp_path, monkeypatch):
    profile = initial.INPUT_AUTH
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5757'
    policy, state = initial.objects(profile)
    assert policy['kind'] == 'CiliumNetworkPolicy'
    assert state['kind'] == 'ConfigMap'
    assert policy['metadata']['namespace'] == 'tenant-infrastructure'
    assert policy['spec']['endpointSelector']['matchLabels'] == {
        'k8s:app': 'workload-executor',
        'k8s:io.cilium.k8s.policy.serviceaccount': 'workload-executor',
    }
    resolver, auth = policy['spec']['egress']
    assert resolver['toEndpoints'] == [{'matchLabels': {
        'k8s:io.kubernetes.pod.namespace': 'kube-system',
        'k8s:app.kubernetes.io/name': 'advanced-fabric-doh',
    }}]
    assert auth == {
        'toFQDNs': [{'matchName': 'auth.re8ch.com'}],
        'toPorts': [{'ports': [{'port': '443', 'protocol': 'TCP'}],
                     'serverNames': ['auth.re8ch.com']}],
    }
    path = Path('operations/releases/platform-root-seed/input-auth-egress.yaml')
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text((ROOT / path).read_text().replace('auth.re8ch.com', 'other.re8ch.com'))
    monkeypatch.setattr(initial, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='Workload decision egress'):
        initial.objects(profile)


def test_input_grant_seed_is_empty_and_named_only():
    profile = 'initial-input-grant-access'
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5757'
    docs = initial.objects(profile)
    assert len(docs) == 5
    assert all(d['metadata']['namespace'] == 'auth' for d in docs)
    assert all('data' not in d and 'binaryData' not in d for d in docs if d['kind'] == 'ConfigMap')
    role = next(d for d in docs if d['kind'] == 'Role')
    assert role['rules'] == [{'apiGroups': [''], 'resources': ['configmaps'],
                              'resourceNames': ['ssa-state-identity-access-workload-inputs', 'workload-input-grants'],
                              'verbs': ['get', 'patch']}]
    binding = next(d for d in docs if d['kind'] == 'RoleBinding')
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert binding['subjects'] == [{'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Group',
                                   'name': 're8ch:release-executor:identity-access'}]
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == []


def test_input_grant_role_rejects_dormant_or_extra_bindings():
    role = 'identity-access-workload-inputs'
    result = {'items': []}
    executor = SimpleNamespace(command=lambda args: SimpleNamespace(stdout=json.dumps(result)))
    initial.check_input_bindings(executor, installed=False)
    result['items'].append({'roleRef': {'kind': 'Role', 'name': role}, 'metadata': {'name': role}})
    initial.check_input_bindings(executor, installed=True)
    with pytest.raises(ValueError, match='unexpected binding'):
        initial.check_input_bindings(executor, installed=False)
    result['items'].append({'roleRef': {'kind': 'Role', 'name': role}, 'metadata': {'name': 'another'}})
    with pytest.raises(ValueError, match='unexpected binding'):
        initial.check_input_bindings(executor, installed=True)
    result['metadata'] = {'continue': 'page'}
    with pytest.raises(ValueError, match='incomplete'):
        initial.check_input_bindings(executor, installed=False)


def test_payment_targets_only_empty_and_unbound(monkeypatch):
    profile = initial.PAYMENT_TARGETS
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5791'
    docs = [item for item in initial.objects(profile) if item['kind'] != 'ConfigMap']
    assert docs == [{'apiVersion':'v1', 'kind':'Secret', 'type':'Opaque',
                     'metadata':{'namespace':'payments', 'name':name}}
                    for name in ['siren-paypal-live','siren-stripe-live']]
    assert not initial.contract(profile)['spec']['authorization']['forceConflictObjects']
    docs[0]['data'] = {'unexpected': 'eA=='}
    monkeypatch.setattr(initial.yaml, 'safe_load_all', lambda _: reversed(docs))
    with pytest.raises(ValueError, match='only two empty'):
        initial.objects(profile)


@pytest.mark.parametrize('subject', [
    {'kind':'ServiceAccount','namespace':'siren-payment-executor','name':'siren-payment-credential-writer'},
    {'kind':'Group','name':'system:serviceaccounts:siren-payment-executor'},
    {'kind':'User','name':'system:serviceaccount:siren-payment-executor:siren-payment-credential-writer'},
])
def test_writer_blocks_preexisting_bindings(subject):
    def check(args):
        items = [{'metadata':{},'subjects':[subject]}] if '--all-namespaces' in args else []
        return SimpleNamespace(stdout=json.dumps({'items':items}))
    with pytest.raises(ValueError, match='remain unbound'):
        initial.check_writer_boundary(SimpleNamespace(command=check),initial.WRITER_SPACE)


def test_writer_only_identity_and_space():
    for profile in (initial.WRITER_SPACE,initial.WRITER_ACCOUNT):
        assert profile in initial.CREATE_ONLY_PROFILES
        assert not initial.contract(profile)['spec']['authorization']['forceConflictObjects']
        assert initial.EXACT_APPROVALS[profile].endswith('/5803')
    account, = [o for o in initial.objects(initial.WRITER_ACCOUNT) if o['kind']!='ConfigMap']
    assert account == {'apiVersion':'v1', 'kind':'ServiceAccount',
                       'metadata':{'namespace':'siren-payment-executor','name':'siren-payment-credential-writer'},
                       'automountServiceAccountToken':False}
    space, = [o for o in initial.objects(initial.WRITER_SPACE) if o['kind']!='ConfigMap']
    assert space['metadata']['labels']['pod-security.kubernetes.io/enforce']=='restricted'


def test_source_broker_scope_is_custody_only(monkeypatch):
    for profile in (initial.SOURCE_SPACE, initial.SOURCE_CUSTODY, initial.SOURCE_ACCESS):
        assert profile in initial.CREATE_ONLY_PROFILES
        assert not initial.contract(profile)['spec']['authorization']['forceConflictObjects']
        assert initial.EXACT_APPROVALS[profile].endswith('/5843')
    docs = {initial.object_identity(d): d for profile in (initial.SOURCE_CUSTODY, initial.SOURCE_ACCESS)
            for d in initial.objects(profile)}
    rbac = 'rbac.authorization.k8s.io/'
    custody = rbac + 'Role/runtime-source-custody/'
    assert docs[custody + 'runtime-source-broker']['rules'][0]['verbs'] == ['create', 'get', 'list', 'patch']
    assert docs[custody + 'harbor-supply-chain']['rules'] == [
        {'apiGroups': [''], 'resources': ['secrets'], 'verbs': ['get']}]
    # Secret access never reaches the namespaces that hold App keys or other credentials.
    assert {d['metadata'].get('namespace') for d in docs.values() for r in d.get('rules', [])
            if 'secrets' in r['resources']} == {'runtime-source-custody'}
    release = docs[rbac + 'Role/tenant-infrastructure/agent-runtime-exact-runtime-source-broker']
    assert all(r.get('resourceNames') for r in release['rules'])
    review = docs[rbac + 'ClusterRole/_/runtime-source-broker-token-review']
    assert review['rules'] == [{'apiGroups': ['authentication.k8s.io'], 'resources': ['tokenreviews'],
                                'verbs': ['create']}]
    changed = [d for d in initial.objects(initial.SOURCE_CUSTODY) if d['kind'] != 'ConfigMap']
    changed[-1]['metadata']['labels'] = {'unexpected': 'label'}
    monkeypatch.setattr(initial.yaml, 'safe_load_all', lambda _: changed)
    with pytest.raises(ValueError, match='reviewed scope'):
        initial.objects(initial.SOURCE_CUSTODY)


def test_source_entry_scope_is_the_brokers_own_entry():
    profile = initial.SOURCE_ENTRY
    assert profile in initial.CREATE_ONLY_PROFILES
    assert not initial.contract(profile)['spec']['authorization']['forceConflictObjects']
    assert initial.EXACT_APPROVALS[profile].endswith('/5851')
    role = next(d for d in initial.objects(profile) if d['kind'] == 'Role')
    assert {r for rule in role['rules'] for r in rule['resources']} == {
        'httproutes', 'ingresses', 'ciliumnetworkpolicies'}
    for rule in role['rules']:
        assert rule['resourceNames'] == ['runtime-source-broker']
        assert rule['verbs'] == ['get', 'create', 'patch', 'update']


def test_public_exposure_routes_are_bounded_before_they_are_granted():
    profile = initial.EXPOSURE_ACCESS
    assert profile in initial.CREATE_ONLY_PROFILES
    assert not initial.contract(profile)['spec']['authorization']['forceConflictObjects']
    assert initial.EXACT_APPROVALS[profile].endswith('/5859')
    docs = initial.objects(profile)
    kinds = [d['kind'] for d in docs]
    # Objects are created in this order, so the boundary exists before the grant.
    assert kinds.index('ValidatingAdmissionPolicyBinding') < kinds.index('ClusterRoleBinding')
    by_kind = {d['kind']: d for d in docs}
    policy = by_kind['ValidatingAdmissionPolicy']['spec']
    assert policy['failurePolicy'] == 'Fail'
    assert by_kind['ValidatingAdmissionPolicyBinding']['spec']['validationActions'] == ['Deny']
    subject = by_kind['ClusterRoleBinding']['subjects'][0]
    user = 'system:serviceaccount:' + subject['namespace'] + ':' + subject['name']
    assert user in policy['matchConditions'][0]['expression']
    writes = {(r, v) for rule in by_kind['ClusterRole']['rules'] for r in rule['resources']
              for v in rule['verbs'] if v not in {'get', 'list'}}
    assert writes == {('httproutes', v) for v in ('create', 'update', 'delete')}
    assert set(policy['matchConstraints']['resourceRules'][0]['operations']) == {'CREATE', 'UPDATE', 'DELETE'}
    for rule in by_kind['Role']['rules']:
        assert rule['resourceNames'] in (['public-exposure'], ['ssa-state-agent-runtime-exact-public-exposure'])


def test_source_custody_access_requires_established_custody_namespace(monkeypatch):
    checked = []
    def missing(executor, profile):
        checked.append(profile)
        raise ValueError('custody namespace missing')
    monkeypatch.setattr(initial, 'readback', missing)
    executor = object.__new__(initial.Executor)
    executor.initial_profile = initial.SOURCE_CUSTODY
    items = initial.objects(initial.SOURCE_CUSTODY)
    executor.create_only_expected = {initial.object_identity(d): d for d in items}
    with pytest.raises(ValueError, match='namespace missing'):
        executor.create_exact_seed(items, 're8ch-release/platform-root-' + initial.SOURCE_CUSTODY, True, None, False)
    assert checked == [initial.SOURCE_SPACE]


def test_siren_provider_identity(tmp_path, monkeypatch):
    profile = initial.SIREN_PROVIDER
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/5806'
    inventory = initial.objects(profile)
    assert len(inventory) == 2
    assert next(obj for obj in inventory if obj['kind'] == 'ServiceAccount') == {
        'apiVersion': 'v1', 'kind': 'ServiceAccount', 'automountServiceAccountToken': False,
        'metadata': {'name': 'ops-lens-siren-provider', 'namespace': 'observability-system'}}
    assert next(obj for obj in inventory if obj['kind'] == 'ConfigMap')['metadata']['name'] == (
        'ssa-state-platform-root-initial-siren-provider')
    path = Path('operations/releases/platform-root-seed/siren-provider.yaml')
    (tmp_path / path).parent.mkdir(parents=True)
    monkeypatch.setattr(initial, 'ROOT', tmp_path)
    for mutation in ('automountServiceAccountToken: true', 'secrets: [{name: injected}]'):
        (tmp_path / path).write_text((ROOT / path).read_text().replace('automountServiceAccountToken: false', mutation))
        with pytest.raises(ValueError, match='exact Siren provider'):
            initial.objects(profile)


@pytest.mark.parametrize('scope', ['rolebindings', 'clusterrolebindings'])
def test_provider_rejects_prebound_subjects(scope):
    data = {'items': []}
    executor = SimpleNamespace(command=lambda args: SimpleNamespace(
        stdout=json.dumps(data if args[2].split('.')[0] == scope else {'items': []})))
    initial.require_unbound_provider(executor)
    data['metadata'] = {'continue': 'more'}
    with pytest.raises(ValueError, match='incomplete'):
        initial.require_unbound_provider(executor)
    data.clear()
    for subject in [
        {'kind': 'ServiceAccount', 'name': 'ops-lens-siren-provider', 'namespace': 'observability-system'},
        {'kind': 'User', 'name': 'system:serviceaccount:observability-system:ops-lens-siren-provider'},
        {'kind': 'Group', 'name': 'system:serviceaccounts:observability-system'},
    ]:
        data['items'] = [{'metadata': {}, 'subjects': [subject]}]
        with pytest.raises(ValueError, match='must remain unbound'):
            initial.require_unbound_provider(executor)


def test_merchant_limit_only_updates_pinned_tenant():
    docs = initial.objects('initial-merchant-exposure-limit')
    state, tenant = docs
    assert state['kind'] == 'ConfigMap'
    assert state['metadata']['name'] == 'ssa-state-platform-root-initial-merchant-exposure-limit'
    assert tenant['kind'] == 'Tenant'
    assert tenant['metadata']['name'] == 're8ch'
    assert tenant['metadata']['uid'] == 'a7432962-fd99-4168-ae1a-1269e86a5a10'
    assert tenant['spec'] == {'exposurePolicy': {'maxPublicEndpoints': 7}}


def test_merchant_quota_only_transfers_the_reviewed_penrose_rules():
    profile = initial.MERCHANT_QUOTA
    state, desired = initial.objects(profile)
    assert state['kind'] == 'ConfigMap'
    assert 'df2bc6e467bd63259b1863f4456584da35149879' in state['data']['penrose-source']
    assert initial.object_identity(desired) == initial.MERCHANT_QUOTA_ID
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == [initial.MERCHANT_QUOTA_ID]
    assert set(desired['spec']) == {'rules'}
    assert desired['metadata']['uid'] == '8a6fcbd6-4826-41f4-b3e4-9ac0bfe643db'
    live = copy.deepcopy(desired)
    live['spec'].update(admission=True, emitWarning=False, background=True, generateExisting=True,
                        validationFailureAction='Audit')
    hard = live['spec']['rules'][0]['generate']['data']['spec']['hard']
    for key, target in [('requests.cpu', '18'), ('requests.memory', '40Gi'), ('limits.cpu', '62'),
                        ('limits.memory', '96Gi'), ('persistentvolumeclaims', '20')]:
        clause = "(request.object.metadata.name == 're8ch-merchant' && '" + target + "') || "
        assert hard[key].count(clause) == 1
        hard[key] = hard[key].replace(clause, '')
    owner = {'manager': 'siren-penrose', 'operation': 'Update', 'fieldsV1': {'f:spec': {'f:rules': {}}}}
    live['metadata'].update(uid=desired['metadata']['uid'], resourceVersion='17', managedFields=[owner])
    executor = SimpleNamespace(command=lambda args: SimpleNamespace(stdout=json.dumps(live)))
    assert initial.merchant_quota_version(executor, desired) == '17'
    for data, key, value in [(owner, 'manager', 'unrelated'), (live['metadata'], 'uid', 'replaced'),
                             (live['spec'], 'background', False), (hard, 'pods', '100'),
                             (desired['spec'], 'rules', [])]:
        old = data[key]
        data[key] = value
        with pytest.raises(ValueError):
            initial.merchant_quota_version(executor, desired)
        data[key] = old


def test_mailcheck_publisher_is_retired(monkeypatch):
    profile = 'initial-eighti-mailcheck-v1-access'
    docs = {d['kind']: d for d in initial.objects(profile)}
    assert docs['Role']['rules'] == []
    assert docs['RoleBinding']['subjects'] == []
    assert initial.contract(profile)['spec']['authorization']['forceConflictObjects'] == []
    docs['RoleBinding']['subjects'].append(dict(kind='Group', name='unexpected'))
    monkeypatch.setattr(initial.yaml, 'safe_load_all', lambda _: [docs['Role'], docs['RoleBinding']])
    with pytest.raises(ValueError, match='approved scope'):
        initial.objects(profile)


@pytest.mark.parametrize("profile", initial.tenant_limit.PROFILES)
def test_tenant_limit_guarded_transition(profile, monkeypatch):
    cap = initial.tenant_limit
    before, after = cap.LIMITS[profile]
    is_schema = profile in (cap.SCHEMA, cap.REVERT)
    item = cap.desired(profile)
    tenant = cap.desired(cap.UNDO)
    schema = cap.desired(cap.REVERT)
    tenant["metadata"]["resourceVersion"] = schema["metadata"]["resourceVersion"] = "81"
    monkeypatch.setattr(cap, "BASE", cap.fingerprint(tenant["spec"]))
    monkeypatch.setattr(cap, "SCHEMA_BASE", cap.fingerprint(schema["spec"]))
    if profile == cap.UNDO:
        tenant["spec"] = cap.desired(cap.RAISE)["spec"]
    if profile != cap.SCHEMA:
        schema["spec"] = cap.desired(cap.SCHEMA)["spec"]
    live = schema if is_schema else tenant
    rows = [{"spec": {"tenantRef": "re8ch", "namespaceName": f"re8ch-{i}",
                      "operation": "EnsurePresent"}} for i in range(20)]
    rows.append(rows[0])
    predecessor = cap.RAISE if profile == cap.UNDO else cap.SCHEMA
    receipt = {"releaseId": "platform-root-" + predecessor, "clusterRef": "re8ch",
               "acceptedDigest": "accepted", "appliedDigest": "accepted"}
    patches = []

    def command(args):
        if args[2] == "configmap":
            binding = {cap.EXISTING[predecessor][0]: cap.desired(predecessor)["metadata"]["uid"]}
            result = {"data": {"initial-existing-objects.json": json.dumps(binding),
                               "accepted-state.json": json.dumps(receipt)}}
        elif args[2] == "tenantnamespaces.tenancy.re8ch.com":
            result = {"items": rows}
        elif args[1] == "get":
            result = tenant if args[2] == "tenants.tenancy.re8ch.com" else schema
        else:
            assert args[1] == "patch" and args[3] == item["metadata"]["name"] and "--type=json" in args
            path = cap.MAXIMUM if is_schema else cap.PATH
            operations = json.loads(args[args.index("-p") + 1])
            assert operations[:4] == [
                {"op": "test", "path": "/metadata/uid", "value": item["metadata"]["uid"]},
                {"op": "test", "path": "/metadata/resourceVersion", "value": "81"},
                {"op": "test", "path": path, "value": before},
                {"op": "replace", "path": path, "value": after}]
            if profile == cap.SCHEMA:
                assert operations[4:] == [{"op": "add", "path": cap.VALIDATIONS, "value": cap.RULE}]
            elif profile == cap.REVERT:
                assert operations[4:] == [{"op": "test", "path": cap.VALIDATIONS, "value": cap.RULE},
                                           {"op": "remove", "path": cap.VALIDATIONS}]
            else:
                assert len(operations) == 4
            patches.append("--dry-run=server" in args)
            result = copy.deepcopy(item)
            result["metadata"]["resourceVersion"] = "82"
        return SimpleNamespace(stdout=json.dumps(result))

    window = "audit://re8ch/service-backend/6113/" + profile
    executor = SimpleNamespace(command=command, limit_uid=item["metadata"]["uid"], limit_window=window)
    with pytest.raises(ValueError):
        cap.source(executor, profile, "unrelated")
    executor.limit_source = cap.source(executor, profile, window)
    manager = initial.contract(profile)["spec"]["authorization"]["fieldManager"]
    for dry_run in (True, False):
        cap.patch(executor, profile, item, manager, set(), dry_run)
    for field, value in [("resourceVersion", "82"), ("uid", "other"), ("deletionTimestamp", "now")]:
        with monkeypatch.context() as patch:
            patch.setitem(live["metadata"], field, value)
            with pytest.raises(ValueError):
                cap.patch(executor, profile, item, manager, set(), False)
    with pytest.raises(ValueError):
        cap.patch(executor, profile, item, manager, {cap.TARGET}, False)
    with pytest.raises(ValueError):
        cap.verify({**live, "spec": {**live["spec"], "extra": "changed"}}, profile, before)
    if profile != cap.SCHEMA:
        receipt["blocked"] = True
        with pytest.raises(ValueError):
            cap.source(executor, profile, window)
        receipt["blocked"] = False
    if profile != cap.SCHEMA:
        root = schema["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
        with monkeypatch.context() as patch:
            patch.delitem(root, "x-kubernetes-validations")
            with pytest.raises(ValueError, match="other tenant limits"):
                cap.source(executor, profile, window)
    if profile in (cap.UNDO, cap.REVERT):
        removed = rows.pop(1)
        assert cap.source(executor, profile, window) == executor.limit_source
        rows.append(removed)
    rows.append({"spec": dict(rows[0]["spec"], namespaceName="re8ch-merchant-owner")})
    with pytest.raises(ValueError):
        cap.patch(executor, profile, item, manager, set(), False)
    assert patches == [True, False]


def test_tenant_schema_keeps_other_tenants_bounded():
    import yaml
    chart = ROOT / 'clusters/re8ch/charts/birfucate-metering/crds/tenancy.re8ch.com.yaml'
    definition = next(yaml.safe_load_all(chart.read_text()))
    schema = definition["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
    assert schema["x-kubernetes-validations"] == initial.tenant_limit.RULE
    assert schema["x-kubernetes-validations"][0]["rule"] == (
        "self.metadata.name == 're8ch' || self.spec.namespacePolicy.maxNamespaces <= 100")
    policy = schema["properties"]["spec"]["properties"]["namespacePolicy"]
    assert policy["properties"]["maxNamespaces"] == {"type": "integer", "minimum": 1, "maximum": 200}


def test_merchant_direct_public_web_policy():
    import ipaddress

    profile = "initial-merchant-web"
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == "issue://re8ch/service-backend/6121"
    policy, state = initial.objects(profile)
    assert initial.object_identity(policy) == "cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-direct-web"
    assert state["metadata"]["namespace"] == "re8ch-merchant"
    spec = policy["spec"]
    assert set(spec) == {"endpointSelector", "egress", "egressDeny"}
    assert spec["endpointSelector"] == {
        "matchLabels": {"k8s:app": "merchant-workspace", "k8s:account": "a",
                        "k8s:io.cilium.k8s.policy.serviceaccount": "default"},
        "matchExpressions": [{"key": "k8s:platform", "operator": "In",
                              "values": "admitad amazon channable cj ebay eprolo hypersku jd litcommerce sourcinbox taobao wed2c wiio".split()}]}
    dns, public = spec["egress"]
    assert dns == {"toEndpoints": [{"matchLabels": {
        "k8s:io.kubernetes.pod.namespace": "kube-system",
        "k8s:app.kubernetes.io/name": "advanced-fabric-doh"}}],
        "toPorts": [{"ports": [{"port": "53", "protocol": protocol} for protocol in ("UDP", "TCP")],
                     "rules": {"dns": [{"matchPattern": "*"}]}}]}
    ports = [{"ports": [{"port": str(port), "protocol": "TCP"} for port in (80, 443)]}]
    assert public == {"toEntities": ["world"], "toPorts": ports}
    cluster, private = spec["egressDeny"]
    assert cluster == {"toEntities": ["cluster", "host", "remote-node", "kube-apiserver", "ingress"],
                       "toPorts": ports}
    assert private["toPorts"] == ports
    denied = [ipaddress.ip_network(cidr) for cidr in private["toCIDR"]]
    for address in ("127.0.0.1", "169.254.169.254", "100.100.100.200", "10.43.0.10", "10.250.0.147",
                    "172.31.255.255", "192.168.0.1", "198.18.1.1", "::1", "fc00::1", "64:ff9b::a00:1"):
        assert any(ipaddress.ip_address(address) in net for net in denied)
    for address in ("1.1.1.1", "8.8.8.8", "223.5.5.5"):
        assert not any(ipaddress.ip_address(address) in net for net in denied)


def test_direct_relay_is_a_single_port_pair_for_only_direct_workspaces():
    profile = "initial-direct-relay"
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == "issue://re8ch/service-backend/6125"
    outbound, inbound, state = initial.objects(profile)
    assert [obj["metadata"]["name"] for obj in (outbound, inbound, state)] == [
        "merchant-direct-relay", "merchant-relay-direct", "ssa-state-platform-root-initial-direct-relay"]
    assert all(obj["metadata"]["namespace"] == "re8ch-merchant" for obj in (outbound, inbound, state))
    web = initial.objects("initial-merchant-web")[0]["spec"]
    clients = web["endpointSelector"]
    relay = {"matchLabels": {"k8s:app": "merchant-relay",
                             "k8s:io.cilium.k8s.policy.serviceaccount": "default"}}
    ports = [{"ports": [{"port": "18082", "protocol": "TCP"}]}]
    assert outbound["spec"] == {"endpointSelector": clients,
                                "egress": [{"toEndpoints": [relay], "toPorts": ports}]}
    assert inbound["spec"] == {"endpointSelector": relay,
                               "ingress": [{"fromEndpoints": [clients], "toPorts": ports}]}
    for deny in web["egressDeny"]:
        assert {p["port"] for group in deny["toPorts"] for p in group["ports"]} == {"80", "443"}


def test_meta_wed2c_only_allows_exact_resolver_name_and_tls():
    profile = 'initial-meta-wed2c'
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/6128'
    policy, state = initial.objects(profile)
    assert initial.object_identity(policy) == 'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-meta-a-wed2c'
    assert state['metadata']['namespace'] == 're8ch-merchant'
    web = initial.objects('initial-merchant-web')[0]['spec']
    dns = copy.deepcopy(web['egress'][0])
    host = 'business.wed2c.com'
    dns['toPorts'][0]['rules']['dns'] = [{'matchName': host}]
    ports = [{'port': '443', 'protocol': 'TCP'}]
    assert policy['spec'] == {
        'endpointSelector': {'matchLabels': {'k8s:app': 'merchant-workspace', 'k8s:platform': 'meta',
                             'k8s:account': 'a', 'k8s:io.cilium.k8s.policy.serviceaccount': 'default'}},
        'egress': [dns, {'toFQDNs': [{'matchName': host}],
                         'toPorts': [{'ports': ports, 'serverNames': [host]}]}],
        'egressDeny': [{**deny, 'toPorts': [{'ports': ports}]} for deny in web['egressDeny']]}


def test_farseer_bootstrap_is_limited_to_the_catalog_and_delivery_state():
    profile = 'initial-farseer-access'
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/6168'
    docs = initial.objects(profile)
    assert len(docs) == 5
    assert {doc['metadata']['namespace'] for doc in docs} == {'re8ch-farseer'}
    role, = (obj for obj in docs if obj['kind'] == 'Role')
    binding, = (obj for obj in docs if obj['kind'] == 'RoleBinding')
    account, = (obj for obj in docs if obj['kind'] == 'ServiceAccount')
    assert account['metadata']['name'] == 'farseer-runtime'
    assert account['automountServiceAccountToken'] is False
    name = 'main-delivery-products-re8ch-farseer-api'
    assert role['metadata']['name'] == binding['roleRef']['name'] == name
    assert binding['subjects'] == [dict(kind='Group', apiGroup='rbac.authorization.k8s.io',
                                        name='re8ch:release-executor:delivery-products')]
    assert role['rules'] == [
        dict(apiGroups=[''], resources=['configmaps'], resourceNames=['ssa-state-' + name],
             verbs=['get', 'patch']),
        *[dict(apiGroups=[group], resources=[resource], resourceNames=['farseer-api'],
               verbs=['get', 'patch', 'create'])
          for group, resource in [('apps', 'deployments'), ('', 'services'),
                                  ('gateway.networking.k8s.io', 'httproutes'),
                                  ('cilium.io', 'ciliumnetworkpolicies')]]]
    states = [obj for obj in docs if obj['kind'] == 'ConfigMap']
    assert {cm['metadata']['name'] for cm in states} == {
        'ssa-state-' + name, 'ssa-state-platform-root-' + profile}
    assert all('data' not in cm for cm in states)


def test_compocv_processor_promotion_cannot_create_or_change_other_deployments():
    profile = 'initial-compocv-processor-access'
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == 'issue://re8ch/service-backend/6183'
    docs = initial.objects(profile)
    assert len(docs) == 4
    assert {doc['metadata']['namespace'] for doc in docs} == {'compocv'}
    role, = (obj for obj in docs if obj['kind'] == 'Role')
    binding, = (obj for obj in docs if obj['kind'] == 'RoleBinding')
    name = 'main-delivery-products-compocv-processor'
    assert role['metadata']['name'] == binding['roleRef']['name'] == name
    assert binding['subjects'] == [dict(kind='Group', apiGroup='rbac.authorization.k8s.io',
                                        name='re8ch:release-executor:delivery-products')]
    assert role['rules'] == [
        dict(apiGroups=[''], resources=['configmaps'], resourceNames=['ssa-state-' + name],
             verbs=['get', 'patch']),
        dict(apiGroups=['apps'], resources=['deployments'], resourceNames=['nuclio-compocv-api'],
             verbs=['get', 'patch'])]
    states = [obj for obj in docs if obj['kind'] == 'ConfigMap']
    assert {cm['metadata']['name'] for cm in states} == {
        'ssa-state-' + name, 'ssa-state-platform-root-' + profile}
    assert all('data' not in cm for cm in states)


def test_registry_promotion_seed_is_private_and_create_only():
    profile = initial.REGISTRY_PROMOTION
    assert profile in initial.CREATE_ONLY_PROFILES
    assert initial.EXACT_APPROVALS[profile] == "issue://re8ch/service-backend/6191"
    docs = initial.objects(profile)
    assert {doc["metadata"]["namespace"] for doc in docs} == {"tenant-infrastructure"}
    assert sorted(doc["kind"] for doc in docs) == [
        "ConfigMap", "Deployment", "NetworkPolicy", "PersistentVolumeClaim", "Service"]
    assert next(doc for doc in docs if doc["kind"] == "Service")["spec"]["type"] == "ClusterIP"
    state, = [doc for doc in docs if doc["kind"] == "ConfigMap"]
    assert "data" not in state and state["metadata"]["name"] == "ssa-state-platform-root-" + profile
    spec = initial.contract(profile)["spec"]
    assert spec["authorization"]["forceConflictObjects"] == []
    assert spec["source"]["path"] == "operations/registry-promotion-broker/staging/service.yaml"
    assert spec["lifecycle"]["stages"][0]["kinds"] == ["NetworkPolicy"]


def test_registry_promotion_metadata_and_no_grant_at_bootstrap(monkeypatch):
    import runtime_projection_metadata as projections

    name = "registry-promotion-binding"
    assert name not in projections.NAMES
    with pytest.raises(ValueError, match="unknown fixed Secret"):
        projections.request(name, desired={"kind": "Secret"})
    with pytest.raises(ValueError, match="unknown fixed Secret"):
        projections.request(name, dry_run=True)
    labels = {"credentials.re8ch.com/" + key: value for key, value in dict(
        provider="harbor", tenant="compocv", project="compocv", type="robot", plan="build-push",
        repository="processor-compocv-api").items()}
    binding = {"labels": labels, "uid": "p", "resourceVersion": "3"}

    def metadata(target):
        assert target == name
        return binding

    monkeypatch.setattr(projections, "request", metadata)
    policy = dict(repository="re8ch/service-backend", workflow=".github/workflows/compocv-processor-promotion.yml",
                  workflowSha="a"*40, environment="production")
    grant = ""

    def command(args):
        assert args[:5] == ["kubectl", "get", "configmap", "-n", "tenant-infrastructure"]
        if args[5] == "registry-promotion-approval":
            assert args[-2:] == ["-o", "name"]
            return SimpleNamespace(stdout=grant)
        assert args[5] == "registry-promotion-policy"
        return SimpleNamespace(stdout=json.dumps({
            "metadata": {"name": args[5], "namespace": args[4], "uid": "policy", "resourceVersion": "7"},
            "data": {"policy.json": json.dumps(policy)}}))

    executor = SimpleNamespace(command=command)
    assert initial.promotion_dependencies(executor, "a"*40) == dict(
        providerUid="p", providerVersion="3", policyUid="policy", policyVersion="7")
    with pytest.raises(ValueError, match="exact reviewed workflow"):
        initial.promotion_dependencies(executor, "b"*40)
    grant = "configmap/registry-promotion-approval"
    with pytest.raises(ValueError, match="approval must be absent"):
        initial.promotion_dependencies(executor, "a"*40)
    grant = ""
    for key in list(labels):
        with monkeypatch.context() as ctx:
            ctx.setitem(labels, key, "other")
            with pytest.raises(ValueError, match="dedicated CompoCV"):
                initial.promotion_dependencies(executor, "a"*40)
