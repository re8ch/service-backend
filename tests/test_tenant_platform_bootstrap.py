import pathlib
import subprocess
import yaml

from operations.releases import tenant_platform_bootstrap

ROOT=pathlib.Path(__file__).parents[1]
def docs(path): return [d for d in yaml.safe_load_all((ROOT/path).read_text()) if d]

EXACT_PROFILES = {
    'pg-re8ch-exact-access': 'agent-runtime-exact-pg-re8ch-mcp',
    'catalog-runtime-exact-access': 'agent-runtime-exact-catalog-runtime-manager',
    'tenant-service-api-exact-access': 'agent-runtime-exact-tenant-service-api-manager',
    'doubao-auth-exact-access': 'agent-runtime-exact-doubao-auth',
    'eighti-runtime-exact-access': 'agent-runtime-exact-eighti-runtime',
}
ALL_PROFILES = ('seed-access', 'tenant-plugin-route', *EXACT_PROFILES, 'pg-re8ch-credential-access', 'pg-re8ch-admin-credential-access')
DOMAIN_ACCESS_PROFILE = 'agent-domain-access'
AGENT_FEDERATION_ACCESS_PROFILE = 'agent-federation-access'
TOOLHIVE_DOMAIN_ACCESS_PROFILE = 'toolhive-domain-access'
ALL_PROFILES = (*ALL_PROFILES, DOMAIN_ACCESS_PROFILE, AGENT_FEDERATION_ACCESS_PROFILE,
                TOOLHIVE_DOMAIN_ACCESS_PROFILE, 'mailbox-adoption-read')

def test_bootstrap_workflow_uses_signed_bounded_ssa_profiles_only():
    text=(ROOT/'.github/workflows/tenant-platform-bootstrap.yml').read_text()
    assert ('options: [eighti-runtime-exact-access, seed-access, tenant-plugin-route, pg-re8ch-exact-access, pg-re8ch-credential-access, pg-re8ch-admin-credential-access, '
            'catalog-runtime-exact-access, tenant-service-api-exact-access, doubao-auth-exact-access, '
                'agent-domain-access, agent-federation-access, toolhive-domain-access, mailbox-adoption-read]') in text
    assert 'platform-bootstrap-tenant-infrastructure' in text
    assert 'unified_bundle.py' in text and 'gitops artifact push' in text and 'cosign sign' in text
    assert 'operations/releases/ssa_executor.py --observe-only' in text
    assert 'operations/releases/ssa_executor.py --apply-only' in text
    assert 'kubectl apply' not in text and '--force-conflicts' not in text
    assert 'materialize_args=()' in text
    assert 'materialize_args=(--action force-reconcile --force-object' in text
    assert ('rbac.authorization.k8s.io/Role/tenant-infrastructure/'
            'agent-runtime-exact-catalog-runtime-manager') in text
    assert ('rbac.authorization.k8s.io/Role/tenant-infrastructure/'
            'github-tenant-platform-bootstrap') in text
    assert ('rbac.authorization.k8s.io/Role/tenant-infrastructure/'
            'agent-runtime-domain-tenant-infrastructure') in text
    assert ('rbac.authorization.k8s.io/Role/toolhive-system/'
            'agent-runtime-domain-toolhive-system') in text
    assert ('seed-access|tenant-plugin-route|pg-re8ch-exact-access|pg-re8ch-credential-access|pg-re8ch-admin-credential-access|'
            'catalog-runtime-exact-access|tenant-service-api-exact-access|doubao-auth-exact-access|'
            'agent-domain-access|agent-federation-access|toolhive-domain-access|mailbox-adoption-read') in text
    assert 'preview_root=' in text and 'apply_root=' in text
    assert 'preview-operation.json' in text and 'apply-operation.json' in text
    assert 'escalate role/pg-re8ch-mcp-upstream-credential' in text
    assert 'bind role/pg-re8ch-mcp-upstream-credential' in text
    assert 'get secrets' in text and '= no' in text
    assert 'list secrets -n supabase-pg-re8ch' in text and 'impersonate users' in text
    for role in EXACT_PROFILES.values():
        assert role in text
    assert 'role/agent-runtime-domain-tenant-infrastructure' in text
    assert 'agent-runtime-exact-tenant-api-manager' not in text

def test_bootstrap_profiles_are_exact_and_credential_safe():
    exact_profiles={name: docs(
        f'operations/releases/tenant-platform-bootstrap/{name}/resources.yaml')
        for name in EXACT_PROFILES}
    credential=docs('operations/releases/tenant-platform-bootstrap/pg-re8ch-credential-access/resources.yaml')
    for name, role_name in EXACT_PROFILES.items():
        exact=exact_profiles[name]
        expected = [
            ('ConfigMap',f'ssa-state-{role_name}'),
            ('Role',role_name),
            ('RoleBinding',role_name)]
        if name == 'doubao-auth-exact-access':
            expected.insert(1, ('Secret', 'tenant-doubao-auth'))
        assert [(d['kind'],d['metadata']['name']) for d in exact] == expected
        role = next(item for item in exact if item['kind'] == 'Role')
        binding = next(item for item in exact if item['kind'] == 'RoleBinding')
        assert binding['roleRef']['name'] == role_name
        assert binding['subjects'] == [{
            'apiGroup':'rbac.authorization.k8s.io', 'kind':'Group',
            'name':'re8ch:release-executor:agent-runtime'}]
        assert any(rule['verbs']==['create'] for rule in role['rules'])
        if name != 'doubao-auth-exact-access':
            assert all('secrets' not in rule['resources'] for rule in role['rules'])
        else:
            secret = next(item for item in exact if item['kind'] == 'Secret')
            assert secret['type'] == 'Opaque'
            assert 'data' not in secret and 'stringData' not in secret
        delete_rules=[rule for rule in role['rules'] if 'delete' in rule['verbs']]
        if name == 'eighti-runtime-exact-access':
            assert delete_rules and all(rule.get('resourceNames') == ['eighti-runtime'] for rule in delete_rules)
        elif name == 'catalog-runtime-exact-access':
            assert delete_rules == [{
                'apiGroups':[''], 'resources':['persistentvolumeclaims'],
                'resourceNames':['re8ch-catalog-runtime-state'], 'verbs':['delete']}]
        else:
            assert delete_rules == []
    assert [(d['kind'],d['metadata']['name']) for d in credential] == [
        ('Role','pg-re8ch-mcp-upstream-credential'),
        ('RoleBinding','pg-re8ch-mcp-upstream-credential')]
    assert credential[0]['rules']==[{'apiGroups':[''], 'resources':['secrets'],
                                      'resourceNames':['supabase-pg-re8ch-secrets'], 'verbs':['get']}]
    assert credential[1]['subjects']==[{'apiGroup':'','kind':'ServiceAccount','name':'pg-re8ch-mcp',
                                         'namespace':'tenant-infrastructure'}]

    route = docs('operations/releases/tenant-platform-bootstrap/tenant-plugin-route/resources.yaml')
    assert [(d['kind'], d['metadata']['name']) for d in route] == [('HTTPRoute', 'tenant-plugin-mcp')]
    assert route[0]['metadata']['namespace'] == 'tenant-infrastructure'
    assert {match['path']['value'] for rule in route[0]['spec']['rules'] for match in rule['matches']} == {
        '/tenant-plugin/mcp',
        '/.well-known/oauth-protected-resource/tenant-plugin/mcp',
    }
    assert all(rule['backendRefs'] == [{'name': 'tenant-api', 'port': 80}]
               for rule in route[0]['spec']['rules'])

    catalog=exact_profiles['catalog-runtime-exact-access'][1]
    assert {'apiGroups':['gateway.networking.k8s.io'], 'resources':['httproutes'],
            'resourceNames':['catalog-runtime-mcp'], 'verbs':['get','patch','update']} in catalog['rules']
    assert {'apiGroups':['networking.k8s.io'], 'resources':['ingresses'],
            'resourceNames':['catalog-runtime-dns-authority'],
            'verbs':['get','patch','update']} in catalog['rules']
    assert {'apiGroups':[''], 'resources':['persistentvolumeclaims'],
            'resourceNames':['re8ch-catalog-runtime-state'],
            'verbs':['delete']} in catalog['rules']
    pg=exact_profiles['pg-re8ch-exact-access'][1]
    assert {'apiGroups':['networking.k8s.io'],
            'resources':['networkpolicies','ingresses'],
            'resourceNames':['pg-re8ch-mcp','pg-re8ch-mcp-dns-authority',
                             'tenant-control-controller-from-pg-re8ch-mcp'],
            'verbs':['get','patch','update']} in pg['rules']
    tenant_service=exact_profiles['tenant-service-api-exact-access'][1]
    assert {'apiGroups':['apps'], 'resources':['deployments'],
            'resourceNames':['tenant-control-controller','tenant-service-api'],
            'verbs':['get','patch','update']} in tenant_service['rules']

    domain=docs(
        'operations/releases/tenant-platform-bootstrap/'
        'agent-domain-access/resources.yaml')
    assert [(d['kind'],d['metadata']['name']) for d in domain] == [
        ('Role','agent-runtime-domain-tenant-infrastructure')]
    assert {'apiGroups':['apps'], 'resources':['deployments'],
            'resourceNames':['admin-api','postgresql-provider'],
            'verbs':['get','patch','update']} in domain[0]['rules']
    assert {'apiGroups':[''], 'resources':['pods','events'],
            'verbs':['get','list']} in domain[0]['rules']
    assert all('secrets' not in rule['resources'] for rule in domain[0]['rules'])
    assert all(not ({'create','delete','bind','escalate','impersonate'} & set(rule['verbs']))
               for rule in domain[0]['rules'])

    toolhive=docs(
        'operations/releases/tenant-platform-bootstrap/'
        'toolhive-domain-access/resources.yaml')
    assert [(d['kind'],d['metadata']['name']) for d in toolhive] == [
        ('Role','agent-runtime-domain-toolhive-system')]
    service_accounts=next(rule for rule in toolhive[0]['rules']
                          if rule['resources']==['serviceaccounts'])
    assert 're8ch-catalog-runtime-backend' in service_accounts['resourceNames']
    expected_verbs = ['get','create','patch','update','delete']
    assert service_accounts['verbs'] == expected_verbs
    probe = {'apiGroups':['gateway.networking.k8s.io'], 'resources':['httproutes'],
             'resourceNames':['catalog-native-probe'], 'verbs':['get','create','patch','update']}
    named = [r for r in toolhive[0]['rules'] if r.get('resourceNames')]
    assert [r for r in named if 'catalog-native-probe' in r['resourceNames']] == [probe]
    assert all(r['verbs'] == expected_verbs for r in named if r != probe)
    assert all(rule['verbs'] == ['get','list'] for rule in toolhive[0]['rules']
               if not rule.get('resourceNames'))
    assert all('secrets' not in rule['resources'] for rule in toolhive[0]['rules'])
    assert all('*' not in rule['resources'] and '*' not in rule['verbs']
               for rule in toolhive[0]['rules'])

def test_profiles_compile_against_their_strict_contracts(tmp_path):
    for name in ALL_PROFILES:
        rendered=subprocess.check_output(['kubectl','kustomize',
            str(ROOT/'operations/releases/tenant-platform-bootstrap'/name)],text=True)
        rendered_path=tmp_path/f'{name}.yaml'; rendered_path.write_text(rendered)
        subprocess.run(['python','operations/releases/unified_bundle.py',
            '--contract',f'contracts/releases/bootstrap/tenant-platform-bootstrap-{name}.yaml',
            '--rendered',str(rendered_path),'--output',str(tmp_path/f'{name}.bundle')],
            cwd=ROOT,check=True,capture_output=True,text=True)

def test_only_reviewed_existing_roles_allow_ownership_takeover():
    contracts = {
        name: yaml.safe_load((ROOT / 'contracts/releases/bootstrap' /
            f'tenant-platform-bootstrap-{name}.yaml').read_text())
        for name in ALL_PROFILES
    }
    allowed = {
        'catalog-runtime-exact-access':
            'rbac.authorization.k8s.io/Role/tenant-infrastructure/'
            'agent-runtime-exact-catalog-runtime-manager',
        'seed-access':
            'rbac.authorization.k8s.io/Role/tenant-infrastructure/'
            'github-tenant-platform-bootstrap',
        'agent-domain-access':
            'rbac.authorization.k8s.io/Role/tenant-infrastructure/'
            'agent-runtime-domain-tenant-infrastructure',
            'agent-federation-access':
                'rbac.authorization.k8s.io/Role/tenant-infrastructure/'
                'observability-chart-birfucate-metering-agent-federation',
        'toolhive-domain-access':
            'rbac.authorization.k8s.io/Role/toolhive-system/'
            'agent-runtime-domain-toolhive-system',
    }
    for name, force_object in allowed.items():
        assert contracts[name]['spec']['authorization'][
            'forceConflictObjects'] == [force_object]
    assert contracts['mailbox-adoption-read']['spec']['authorization'][
        'forceConflictObjects'] == [
            'rbac.authorization.k8s.io/Role/re8ch-default/tenant-api-mailbox-adoption-read']
    allowed['mailbox-adoption-read'] = ''
    for name, contract in contracts.items():
        if name not in allowed:
            assert 'forceConflictObjects' not in contract['spec']['authorization']

def test_bootstrap_seed_is_exact_and_requires_one_platform_install():
    items=docs('operations/releases/tenant-platform-bootstrap-access.yaml')
    policies={d['metadata']['name']:d for d in items if d['kind']=='ValidatingAdmissionPolicy'}
    assert set(policies)=={'github-tenant-platform-bootstrap'}
    expression=policies['github-tenant-platform-bootstrap']['spec']['validations'][0]['expression']
    assert "'ssa-state-agent-runtime-exact-pg-re8ch-mcp'" in expression
    assert "'agent-runtime-exact-pg-re8ch-mcp'" in expression
    assert "'ssa-state-agent-runtime-exact-catalog-runtime-manager'" in expression
    assert "'agent-runtime-exact-catalog-runtime-manager'" in expression
    assert "'ssa-state-agent-runtime-exact-tenant-service-api-manager'" in expression
    assert "'agent-runtime-exact-tenant-service-api-manager'" in expression
    assert "'agent-runtime-domain-tenant-infrastructure'" in expression
    assert "'agent-runtime-domain-toolhive-system'" in expression
    assert "'pg-re8ch-mcp-upstream-credential'" in expression
    resources=policies['github-tenant-platform-bootstrap']['spec']['matchConstraints']['resourceRules'][0]['resources']
    assert 'rolebindings' in resources
    assert 'httproutes' in resources
    validations='\n'.join(item['expression'] for item in
                          policies['github-tenant-platform-bootstrap']['spec']['validations'])
    assert 'stalwart-agent-tools-shadow-v2' in validations
    assert "object.rules ==" in validations
    assert "object.roleRef ==" in validations and "object.subjects ==" in validations
    assert "object.subjects.size() == 1" in validations
    assert "!has(object.subjects[0].apiGroup)" in validations
    assert "object.subjects[0].apiGroup == ''" in validations
    assert "supabase-pg-re8ch-secrets" in validations
    assert "re8ch:release-executor:agent-runtime" in validations
    assert "'catalog-runtime-mcp'" in validations
    assert "'catalog-runtime-dns-authority'" in validations
    assert "'tenant-service-api-gateway'" in validations
    assert "object.metadata.name == 'tenant-plugin-mcp'" in validations
    assert "object.metadata.namespace == 're8ch-default'" in validations
    assert "object.metadata.name == 'tenant-api-mailbox-adoption-read'" in validations
    assert "centurion-zenith-mail" in validations
    assert 'agent-runtime-exact-tenant-api-manager' not in validations
    roles={d['metadata']['name']:d for d in items if d['kind']=='Role'}
    assert 'github-pg-re8ch-credential-bootstrap' in roles
    for name in ('github-tenant-platform-bootstrap','github-pg-re8ch-credential-bootstrap'):
        rules=roles[name]['rules']
        assert any('escalate' in rule['verbs'] and rule.get('resourceNames') for rule in rules)
        bind=[rule for rule in rules if 'bind' in rule['verbs']]
        assert len(bind)==1 and bind[0]['resources']==['roles'] and bind[0].get('resourceNames')
    all_rules=[rule for role in roles.values() for rule in role['rules']]
    assert all('impersonate' not in rule['verbs'] for rule in all_rules)
    bootstrap=roles['github-tenant-platform-bootstrap']['rules']
    secret_rules = [rule for rule in all_rules if 'secrets' in rule['resources']]
    assert secret_rules == [
        {'apiGroups':[''], 'resources':['secrets'],
         'resourceNames':['tenant-doubao-auth'], 'verbs':['get','patch','update']},
        {'apiGroups':[''], 'resources':['secrets'], 'verbs':['create']},
    ]
    assert {'apiGroups':['gateway.networking.k8s.io'], 'resources':['httproutes'],
            'resourceNames':['tenant-plugin-mcp'], 'verbs':['get','patch']} in bootstrap
    assert {'apiGroups':['gateway.networking.k8s.io'], 'resources':['httproutes'],
            'verbs':['create']} in bootstrap
    assert next(rule for rule in bootstrap if rule['resources']==['roles'] and
                rule.get('resourceNames'))['resourceNames'] == [
                    *EXACT_PROFILES.values(), 'agent-runtime-domain-tenant-infrastructure',
                    'observability-chart-birfucate-metering-agent-federation']
    assert next(rule for rule in bootstrap if rule['resources']==['rolebindings'] and
                rule.get('resourceNames'))['resourceNames'] == list(EXACT_PROFILES.values())

def test_authentication_configuration_binds_only_exact_workflow():
    text=(ROOT/'clusters/re8ch/components/ops/dex-dual-issuer-authentication.yaml').read_text()
    assert 'https://kube-api.re8ch.com/release-executor-tenant-runtime' in text
    assert "claims.workflow_ref == 're8ch/service-backend/.github/workflows/tenant-platform-bootstrap.yml@refs/heads/main'" in text
    assert "claims.environment == 'platform-bootstrap-tenant-infrastructure'" in text
    assert "['re8ch:platform-bootstrap:tenant-infrastructure']" in text


def test_doubao_auth_executor_is_bounded_to_one_secret_and_its_state():
    items = docs('operations/releases/tenant-platform-bootstrap/doubao-auth-exact-access/resources.yaml')
    role = next(item for item in items if item['kind'] == 'Role')
    assert role['rules'] == [
        {'apiGroups': [''], 'resources': ['configmaps'],
         'resourceNames': ['ssa-state-agent-runtime-exact-doubao-auth'],
         'verbs': ['get', 'patch', 'update']},
        {'apiGroups': [''], 'resources': ['configmaps'], 'verbs': ['create']},
        {'apiGroups': [''], 'resources': ['secrets'],
         'resourceNames': ['tenant-doubao-auth'],
         'verbs': ['get', 'patch', 'update']},
    ]
    serialized = yaml.safe_dump(role)
    assert 'list' not in serialized and 'delete' not in serialized


def test_legacy_domain_materializer_tracks_current_postgresql_inventory():
    allowed=tenant_platform_bootstrap.ALLOWED
    assert ('apps/v1','Deployment','postgresql-provider') in allowed
    assert ('v1','ServiceAccount','postgresql-provider') in allowed
    assert ('networking.k8s.io/v1','NetworkPolicy','postgresql-provider') in allowed
    assert ('tenancy.re8ch.com/v1alpha1','TenantServiceInstance','mcp-catalog-runtime') in allowed
    assert ('apps/v1','Deployment','tenant-api') not in allowed


def test_pg_migration_admin_credential_grant_is_exact():
    items = docs('operations/releases/tenant-platform-bootstrap/pg-re8ch-admin-credential-access/resources.yaml')
    assert len(items) == 2
    role, binding = items
    assert role['metadata']['namespace'] == 'toolhive-system'
    assert role['rules'] == [{'apiGroups':[''], 'resources':['secrets'], 'resourceNames':['ops-mcp-admin-upstream'], 'verbs':['get']}]
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert binding['subjects'] == [{'apiGroup':'', 'kind':'ServiceAccount', 'name':'pg-re8ch-mcp', 'namespace':'tenant-infrastructure'}]


def test_mailbox_adoption_grant_is_exact_and_read_only():
    items = docs('operations/releases/tenant-platform-bootstrap/mailbox-adoption-read/resources.yaml')
    role, binding = items
    assert [x['kind'] for x in items] == ['Role', 'RoleBinding']
    assert all(x['metadata']['namespace'] == 're8ch-default' for x in items)
    assert role['rules'] == [{'apiGroups': ['tenancy.re8ch.com'],
        'resources': ['tenantserviceinstances'],
        'resourceNames': [
            'centurion-aurora-mail', 'centurion-eclipse-mail', 'centurion-eclipse-r1-mail',
            'centurion-magnetar-mail', 'centurion-nebula-mail',
            'centurion-pulsar-mail', 'centurion-quasar-mail',
            'centurion-redshift-mail', 'centurion-solaris-mail',
            'centurion-supernova-mail', 'centurion-zenith-mail',
            'town-test-courier-mail', 'town-test-host-mail', 'town-test-scout-mail'],
        'verbs': ['get']}]
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert binding['subjects'] == [{'kind': 'ServiceAccount', 'name': 'tenant-api',
        'namespace': 'tenant-infrastructure'}]
    policy = docs('operations/releases/tenant-platform-bootstrap-access.yaml')[0]
    predicate, = [v['expression'] for v in policy['spec']['validations']
                  if 'bootstrap bindings' in v['message']]
    mailbox = predicate.split("object.metadata.name == 'tenant-api-mailbox-adoption-read'")[1].split(
        "object.metadata.namespace in")[0]
    assert "object.subjects.size() == 1 && object.subjects[0].kind == 'ServiceAccount'" in mailbox
    assert "object.subjects[0].name == 'tenant-api' && object.subjects[0].namespace == 'tenant-infrastructure'" in mailbox
    assert "(!has(object.subjects[0].apiGroup) || object.subjects[0].apiGroup == '')" in mailbox
