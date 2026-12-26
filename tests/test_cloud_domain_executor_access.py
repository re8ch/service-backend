from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / 'clusters/re8ch/components/ops/github-actions-cloud-domains-executor-rbac.yaml'
PG_RE8CH_ROOT_SEED = ROOT / 'operations/releases/platform-root-seed/identity-access-pg-re8ch-executor-access.yaml'
IDENTITY_ROOT_SEED = ROOT / 'operations/releases/platform-root-seed/identity-access-supabase-identity-executor-access.yaml'


def test_cloud_domain_adoption_is_named_and_non_destructive():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    states = [d for d in docs if d['kind'] == 'ConfigMap']
    assert len(states) == 82
    for d in docs:
        if d['kind'] == 'ConfigMap':
            assert 'data' not in d
            assert d['metadata']['annotations']['kustomize.toolkit.fluxcd.io/ssa'] == 'IfNotPresent'
        if d['kind'] in {'Role', 'ClusterRole'}:
            for rule in d['rules']:
                assert rule['resourceNames'] and '*' not in rule['resourceNames']
                identity = (d['metadata'].get('namespace'), d['metadata']['name'])
                atlantic_broker_rule = identity == ('byoc-pilot', 'networking-native-byoc-pilot') and rule['resources'] in (
                    ['roles'], ['rolebindings'])
                if atlantic_broker_rule:
                    expected_verbs = {'get', 'patch', 'escalate'} if rule['resources'] == ['roles'] else {'get', 'patch', 'bind'}
                    assert set(rule['verbs']) == expected_verbs
                elif identity == (
                        'toolhive-system', 'agent-runtime-domain-toolhive-system'):
                    assert set(rule['verbs']) <= {'get', 'patch', 'update', 'create', 'delete'}
                else:
                    assert set(rule['verbs']) <= {'get', 'patch', 'update'}
                restricted = set(rule['resources']) & {'secrets', 'roles', 'rolebindings', 'clusterroles', 'clusterrolebindings', 'jobs'}
                if restricted:
                    allowed = d['metadata']['name'] == 'observability-domain-tenant-infrastructure' and rule == {
                        'apiGroups': [''],
                        'resources': ['secrets'],
                        'resourceNames': [
                            'github-enterprise-billing-app',
                            'github-enterprise-collaboration-app',
                            'github-enterprise-delivery-app',
                            'github-enterprise-developer-ai-app',
                            'github-enterprise-identity-app',
                            'github-enterprise-security-app',
                        ],
                        'verbs': ['patch', 'update'],
                    }
                    allowed = allowed or (
                        identity == ('supabase-identity', 'identity-access-domain-supabase-identity')
                        and rule == {
                            'apiGroups': ['batch'],
                            'resources': ['jobs'],
                            'resourceNames': [
                                'supabase-agent-federation-channels-v1',
                                'supabase-agent-federation-dispatch-v1',
                                'supabase-oauth-client-gitops-cli-v1',
                            ],
                            'verbs': ['get', 'patch', 'update'],
                        }
                    )
                    allowed = allowed or atlantic_broker_rule
                    assert allowed
        if d['kind'] == 'RoleBinding':
            assert d['roleRef']['kind'] == 'Role'
            assert all(s['kind'] == 'Group' and s['name'].startswith('re8ch:release-executor:') for s in d['subjects'])


def test_restricted_helm_cluster_access_only_covers_existing_fabric_identities():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    roles = [d for d in docs if d['kind'] == 'ClusterRole']
    assert len(roles) == 1
    assert roles[0]['metadata']['name'] == 'networking-helm-advanced-fabric-kube-system'
    assert roles[0]['rules'] == [
        {'apiGroups': ['networking.k8s.io'], 'resources': ['ingressclasses'], 'resourceNames': ['advanced-fabric'], 'verbs': ['get', 'patch']},
        {'apiGroups': ['networking.advfab.org'], 'resources': ['advancedfabrics'], 'resourceNames': ['advanced-fabric'], 'verbs': ['get', 'patch']},
    ]
    bindings = [d for d in docs if d['kind'] == 'ClusterRoleBinding']
    assert len(bindings) == 1
    assert bindings[0]['roleRef'] == {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'ClusterRole', 'name': roles[0]['metadata']['name']}
    assert bindings[0]['subjects'] == [{'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Group', 'name': 're8ch:release-executor:networking'}]


def test_atlantic_broker_adoption_is_exact_and_group_bound():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    role = next(d for d in docs if d['kind'] == 'Role'
                and d['metadata']['namespace'] == 'byoc-pilot'
                and d['metadata']['name'] == 'networking-native-byoc-pilot')
    rbac_rules = [rule for rule in role['rules']
                  if rule['apiGroups'] == ['rbac.authorization.k8s.io']]
    assert rbac_rules == [
        {'apiGroups': ['rbac.authorization.k8s.io'], 'resources': ['rolebindings'],
         'resourceNames': ['re8ch-cloud-platform-atlantic-broker'],
         'verbs': ['get', 'patch', 'bind']},
        {'apiGroups': ['rbac.authorization.k8s.io'], 'resources': ['roles'],
         'resourceNames': ['re8ch-cloud-platform-atlantic-broker'],
         'verbs': ['get', 'patch', 'escalate']},
    ]
    binding = next(d for d in docs if d['kind'] == 'RoleBinding'
                   and d['metadata']['namespace'] == 'byoc-pilot'
                   and d['metadata']['name'] == 'networking-native-byoc-pilot')
    assert binding['subjects'] == [{
        'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Group',
        'name': 're8ch:release-executor:networking'}]


def test_qianwen_observability_access_is_exact_and_secret_free():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    by_name = {(d['kind'], d['metadata']['name']): d for d in docs}
    state = by_name['ConfigMap', 'ssa-state-observability-domain-qianwen-ops']
    assert state['metadata']['namespace'] == 'qianwen-ops'
    role = by_name['Role', 'observability-domain-qianwen-ops']
    assert role['metadata']['namespace'] == 'qianwen-ops'
    grants = {(group, resource, name, tuple(rule['verbs']))
              for rule in role['rules']
              for group in rule['apiGroups']
              for resource in rule['resources']
              for name in rule['resourceNames']}
    assert grants == {
        ('apps', 'deployments', 'panel-pg-re8ch-primary-vmagent', ('get', 'patch', 'update')),
        ('', 'configmaps', 'panel-pg-re8ch-primary-vmagent-config', ('get', 'patch', 'update')),
        ('', 'configmaps', 'ssa-state-observability-domain-qianwen-ops', ('get', 'patch', 'update')),
        ('', 'endpoints', 'pigsty-pg-re8ch-exporters', ('get', 'patch', 'update')),
        ('', 'services', 'pigsty-pg-re8ch-exporters', ('get', 'patch', 'update')),
    }
    binding = by_name['RoleBinding', 'observability-domain-qianwen-ops']
    assert binding['subjects'] == [{
        'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Group',
        'name': 're8ch:release-executor:observability-metering'}]


def test_tenant_plugin_release_access_matches_reviewed_chart_cohort():
    import json
    docs = list(yaml.safe_load_all(PATH.read_text()))
    role = next(d for d in docs if d['kind'] == 'Role' and
                d['metadata']['name'] == 'observability-chart-birfucate-metering-tenant-infrastructure')
    assert role['metadata']['namespace'] == 'tenant-infrastructure'
    assert role['rules'] == [
        {'apiGroups': ['apps'], 'resources': ['deployments'],
         'resourceNames': ['tenant-api'], 'verbs': ['get', 'patch', 'update']},
        {'apiGroups': [''], 'resources': ['configmaps'],
         'resourceNames': ['ssa-state-observability-chart-birfucate-metering-ten-dff87672e0'],
         'verbs': ['get', 'patch', 'update']},
        {'apiGroups': ['gateway.networking.k8s.io'], 'resources': ['httproutes'],
         'resourceNames': ['tenant-plugin-mcp'], 'verbs': ['get', 'patch', 'update']},
    ]
    ledger = json.loads((ROOT / 'operations/releases/cloud-domain-access-sources.json').read_text())
    source = next(item for item in ledger['sources'] if
                  item['repository'] == 'siren-observer/observability-gitops' and
                  item['path'] == 'operations/releases/chart-access.yaml')
    assert source == {
        'repository': 'siren-observer/observability-gitops',
        'revision': '4a0a1b727f65523878a124a216c6133891828709',
        'path': 'operations/releases/chart-access.yaml',
        'sha256': '93b97e93c9d5ec94537f63d2554c192dba16ed62a176eec43afa4b695448b433',
    }


def test_networking_topology_diagnostic_is_exact_read_only_platform_owned():
    import json
    path=ROOT/'clusters/re8ch/components/ops/github-actions-networking-topology-read.yaml'
    role,binding=list(yaml.safe_load_all(path.read_text()))
    assert role['kind']=='Role' and role['metadata']['namespace']=='ops'
    assert role['rules']==[{'apiGroups':[''],'resources':['configmaps'],'resourceNames':['restricted-topology-context'],'verbs':['get']}]
    assert binding['kind']=='RoleBinding' and binding['metadata']['namespace']=='ops'
    assert binding['roleRef']=={'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':role['metadata']['name']}
    assert binding['subjects']==[{'apiGroup':'rbac.authorization.k8s.io','kind':'Group','name':'re8ch:release-executor:networking'}]
    ledger=json.loads((ROOT/'operations/releases/cloud-domain-access-sources.json').read_text())
    diagnostic=ledger['platformDiagnosticAccess'][0]
    assert diagnostic['owner']=='re8ch/service-backend' and diagnostic['verbs']==['get']
    assert diagnostic['resourceNames']==['restricted-topology-context']


def test_transferred_domain_authority_has_no_old_writer_overlap():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    roles = {d['metadata']['name']: d for d in docs if d['kind'] == 'Role'}
    old_mail = roles['identity-access-domain-mail-system']
    assert all(r['verbs'] == ['get'] for r in old_mail['rules'])
    assert roles['agent-runtime-domain-mail-system']['metadata']['namespace'] == 'mail-system'
    def writes(role):
        return {(g, resource, name) for r in role['rules'] if 'patch' in r['verbs']
                for g in r['apiGroups'] for resource in r['resources'] for name in r['resourceNames']}
    grafana = writes(roles['observability-domain-grafana'])
    assert ('apps', 'deployments', 're8ch-grafana') in grafana
    assert not grafana & writes(roles['observability-domain-observability-system'])
    edge = writes(roles['networking-helm-public-edge-manager-regional-routing'])
    for name in ('public-edge-nameservers', 'public-edge-runtime'):
        assert ('', 'configmaps', name) not in edge
    for name in ('public-edge-manager', 'public-edge-manager-records'):
        assert ('', 'configmaps', name) in edge


def test_new_identity_adoption_targets_are_exact_and_group_bound():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    by_name = {(d['kind'], d['metadata']['name']): d for d in docs}
    pg = by_name['Role', 'identity-access-domain-supabase-pg-re8ch']
    assert pg['metadata']['namespace'] == 'supabase-pg-re8ch'
    assert pg['rules'] == [
        {'apiGroups': ['apps'], 'resources': ['deployments'], 'resourceNames': ['supabase-rest'], 'verbs': ['get', 'patch', 'update']},
        {'apiGroups': [''], 'resources': ['configmaps'], 'resourceNames': ['ssa-state-identity-access-domain-supabase-pg-re8ch'], 'verbs': ['get', 'patch', 'update']},
    ]
    for name in ('identity-access-domain-payments', 'identity-access-domain-supabase-pg-re8ch'):
        binding = by_name['RoleBinding', name]
        assert binding['subjects'] == [{'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Group', 'name': 're8ch:release-executor:identity-access'}]


def test_open_oauth_release_has_exact_configmap_and_route_access():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    role = next(d for d in docs if d['kind'] == 'Role'
                and d['metadata']['name'] == 'identity-access-domain-supabase-identity')
    assert role['metadata']['namespace'] == 'supabase-identity'
    grants = {(group, resource, name, tuple(rule['verbs']))
              for rule in role['rules']
              for group in rule['apiGroups']
              for resource in rule['resources']
              for name in rule['resourceNames']}
    assert ('', 'configmaps', 'supabase-oauth-application-runtime-v3',
            ('get', 'patch', 'update')) in grants
    assert ('gateway.networking.k8s.io', 'httproutes', 'supabase-identity-open-oauth',
            ('get', 'patch', 'update')) in grants
    assert not any(resource in {'secrets', 'roles', 'rolebindings'} and
                   name in {'supabase-oauth-application-runtime-v3', 'supabase-identity-open-oauth'}
                   for _, resource, name, _ in grants)

    import json
    ledger = json.loads((ROOT / 'operations/releases/cloud-domain-access-sources.json').read_text())
    identity = next(item for item in ledger['sources'] if item['repository'] == 're8ch/identity-gitops')
    assert identity == {
        'repository': 're8ch/identity-gitops',
        'revision': '83fe57d3538c2df47e8602a7fb71864f875d8350',
        'path': 'operations/releases/domain-access.yaml',
        'sha256': '362de95e60cf8fba807149aefa9c3b92c923a8a15802e17c935fcf7f4b2e0d37',
    }


def test_pg_re8ch_root_seed_is_one_exact_existing_role():
    seed = [item for item in yaml.safe_load_all(PG_RE8CH_ROOT_SEED.read_text()) if item]
    assert len(seed) == 1
    role = seed[0]
    assert (role['apiVersion'], role['kind']) == ('rbac.authorization.k8s.io/v1', 'Role')
    assert role['metadata'] == {
        'name': 'identity-access-domain-supabase-pg-re8ch',
        'namespace': 'supabase-pg-re8ch',
        'annotations': {
            'delivery.re8ch.com/source-repository': 'biziops/identity-gitops',
            'delivery.re8ch.com/source-revision': '1c2f0353367d7d55a8f8fa23133b2631eac7b1b8',
            'delivery.re8ch.com/source-path': 'operations/releases/domain-access.yaml',
            'delivery.re8ch.com/source-sha256': '2634e76496cd659b427ffdb84d951b3f63073d606ef67a0a0f78ec7e5962a0d1',
        },
    }
    assert role['rules'] == [
        {'apiGroups': ['apps'], 'resources': ['deployments'],
         'resourceNames': ['supabase-kong', 'supabase-rest'],
         'verbs': ['get', 'patch', 'update']},
        {'apiGroups': ['batch'], 'resources': ['jobs'],
         'resourceNames': ['billing-catalog-openapi-v1', 'supabase-billing-dynamic-mcp-catalog-v2'],
         'verbs': ['get', 'patch', 'update']},
        {'apiGroups': ['cilium.io'], 'resources': ['ciliumnetworkpolicies'],
         'resourceNames': ['supabase-billing-schema-migrator'],
         'verbs': ['get', 'patch', 'update']},
        {'apiGroups': [''], 'resources': ['configmaps'], 'resourceNames': [
            'ssa-state-identity-access-domain-supabase-pg-re8ch',
            'billing-catalog-openapi-v1', 'supabase-billing-dynamic-mcp-catalog-v2',
            'supabase-billing-org-cluster-bindings-v1',
            'supabase-billing-tool-publication-authority-v1',
            'supabase-kong-config',
        ], 'verbs': ['get', 'patch', 'update']},
        {'apiGroups': [''], 'resources': ['serviceaccounts'],
         'resourceNames': ['supabase-billing-schema-migrator'],
         'verbs': ['get', 'patch', 'update']},
    ]
    assert {verb for rule in role['rules'] for verb in rule['verbs']} == {'get', 'patch', 'update'}
    assert all(rule['resourceNames'] and '*' not in rule['resourceNames'] for rule in role['rules'])
    assert not {'secrets', 'roles', 'rolebindings'} & {
        resource for rule in role['rules'] for resource in rule['resources']
    }


def test_supabase_identity_root_seed_is_exact_and_source_locked():
    seed = [item for item in yaml.safe_load_all(IDENTITY_ROOT_SEED.read_text()) if item]
    assert len(seed) == 1
    role = seed[0]
    assert (role['kind'], role['metadata']['namespace'], role['metadata']['name']) == (
        'Role', 'supabase-identity', 'identity-access-domain-supabase-identity')
    assert role['metadata']['annotations'] == {
        'delivery.re8ch.com/source-repository': 're8ch/identity-gitops',
        'delivery.re8ch.com/source-revision': '83fe57d3538c2df47e8602a7fb71864f875d8350',
        'delivery.re8ch.com/source-path': 'operations/releases/domain-access.yaml',
        'delivery.re8ch.com/source-sha256': '362de95e60cf8fba807149aefa9c3b92c923a8a15802e17c935fcf7f4b2e0d37',
    }
    grants = {(group, resource, name, tuple(rule['verbs']))
              for rule in role['rules'] if rule.get('resourceNames')
              for group in rule['apiGroups'] for resource in rule['resources']
              for name in rule['resourceNames']}
    assert ('batch', 'jobs', 'supabase-agent-town-presence-v1',
            ('get', 'patch', 'update')) in grants
    assert ('batch', 'jobs', 'supabase-codex-session-presence-v1',
            ('get', 'patch', 'update')) in grants
    assert ('batch', 'jobs', 'supabase-agent-directory-v2',
            ('get', 'patch', 'update')) in grants
    assert ('batch', 'jobs', 'supabase-oauth-application-runtime-v3',
            ('get', 'patch', 'update')) in grants
    assert ('', 'configmaps', 'supabase-agent-town-presence-v1',
            ('get', 'patch', 'update')) in grants
    assert ('', 'configmaps', 'supabase-codex-session-presence-v1',
            ('get', 'patch', 'update')) in grants
    assert ('', 'configmaps', 'supabase-agent-directory-v2',
            ('get', 'patch', 'update')) in grants
    assert {resource for rule in role['rules'] for resource in rule['resources']} <= {
        'deployments', 'jobs', 'configmaps', 'resourcequotas', 'services',
        'httproutes', 'referencegrants', 'ingresses',
    }
    assert all(rule['verbs'] == ['create'] for rule in role['rules'] if not rule.get('resourceNames'))
    job_rules = [rule for rule in role['rules'] if rule['resources'] == ['jobs']]
    assert any(rule.get('resourceNames') == ['supabase-agent-directory-v2',
                                             'supabase-agent-federation-channels-v1',
                                             'supabase-agent-federation-dispatch-v1',
                                             'supabase-agent-town-presence-v1',
                                             'supabase-codex-session-presence-v1',
                                             'supabase-oauth-application-runtime-v3',
                                             'supabase-oauth-client-gitops-cli-v1']
               and rule['verbs'] == ['get', 'patch', 'update'] for rule in job_rules)
    assert any('resourceNames' not in rule and rule['verbs'] == ['create'] for rule in job_rules)
    assert all('delete' not in rule['verbs'] for rule in role['rules'])


def test_supabase_identity_runtime_role_has_only_reviewed_named_migration_jobs():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    role = next(d for d in docs if d['kind'] == 'Role'
                and d['metadata']['name'] == 'identity-access-domain-supabase-identity')
    grants = {(group, resource, name, tuple(rule['verbs']))
              for rule in role['rules'] if rule.get('resourceNames')
              for group in rule['apiGroups'] for resource in rule['resources']
              for name in rule['resourceNames']}
    names = (
        'supabase-agent-federation-channels-v1',
        'supabase-agent-federation-dispatch-v1',
        'supabase-oauth-client-gitops-cli-v1',
    )
    assert {(group, resource, name, verbs) for group, resource, name, verbs in grants
            if resource == 'jobs'} == {
        ('batch', 'jobs', name, ('get', 'patch', 'update')) for name in names
    }
    for name in names:
        assert ('', 'configmaps', name, ('get', 'patch', 'update')) in grants
    assert not {'secrets', 'roles', 'rolebindings'} & {
        resource for rule in role['rules'] for resource in rule['resources']
    }


def test_networking_executor_scopes_kube_api_to_its_own_release():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    role = next(d for d in docs if d['kind'] == 'Role' and d['metadata']['name'] == 'networking-native-kube-api')
    names = {(resource, name) for rule in role['rules'] for resource in rule['resources'] for name in rule['resourceNames']}
    assert names == {('deployments', 'kube-api-observer-proxy'),
                     ('configmaps', 'kube-api-observer-proxy'),
                     ('services', 'kube-api-observer-proxy'),
                     ('backendtlspolicies', 'kube-api-observer-proxy'),
                     ('httproutes', 'kube-api-service'),
                     ('configmaps', 'ssa-state-networking-native-kube-api')}
    assert all(rule['verbs'] == ['get', 'patch'] for rule in role['rules'])
    binding = next(d for d in docs if d['kind'] == 'RoleBinding' and d['metadata']['name'] == 'networking-native-kube-api')
    assert binding['subjects'] == [{'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Group',
                                    'name': 're8ch:release-executor:networking'}]
    assert any(d['kind'] == 'ConfigMap' and d['metadata']['name'] == 'ssa-state-networking-native-kube-api' for d in docs)
    old = next(d for d in docs if d['kind'] == 'Role' and d['metadata']['name'] == 'networking-native-kube-system')
    assert not any(name in {'kube-api-observer-proxy', 'kube-api-public', 'kube-api-service'}
                   for rule in old['rules'] for name in rule['resourceNames'])


def test_networking_kube_system_executor_covers_outer_sni_authority():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    role = next(d for d in docs if d['kind'] == 'Role'
                and d['metadata']['name'] == 'networking-native-kube-system')
    names = {(resource, name) for rule in role['rules']
             for resource in rule['resources'] for name in rule['resourceNames']}
    assert ('daemonsets', 'regional-origin-dnat') in names
    assert ('daemonsets', 'r640-outer-sni-dnat') in names
    assert ('configmaps', 'r640-outer-sni-dnat') in names


def test_litellm_adoption_has_only_five_runtime_objects_plus_state():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    role = next(d for d in docs if d['kind'] == 'Role' and d['metadata']['name'] == 'agent-runtime-domain-llm-gateway')
    names = {(resource, name) for rule in role['rules'] for resource in rule['resources'] for name in rule['resourceNames']}
    assert names == {('deployments', 'litellm'), ('deployments', 'litellm-postgresql'),
                     ('configmaps', 'litellm-config'), ('configmaps', 'ssa-state-agent-runtime-domain-llm-gateway'),
                     ('services', 'litellm'), ('services', 'litellm-postgresql')}


def test_toolhive_executor_matches_locked_collaboration_inventory():
    docs = list(yaml.safe_load_all(PATH.read_text()))
    role = next(d for d in docs if d['kind'] == 'Role'
                and d['metadata']['name'] == 'agent-runtime-domain-toolhive-system')
    names = {(group, resource, name) for rule in role['rules']
             for group in rule['apiGroups'] for resource in rule['resources']
             for name in rule['resourceNames']}
    assert {
        ('', 'serviceaccounts', 'stalwart-agent-tools'),
        ('gateway.networking.k8s.io', 'httproutes', 'tenant-mcp'),
        ('networking.k8s.io', 'networkpolicies', 'stalwart-agent-tools-shadow'),
        ('networking.k8s.io', 'networkpolicies', 'stalwart-agent-tools-shadow-v2'),
        ('toolhive.stacklok.dev', 'mcpgroups', 'collaboration-user-shadow'),
        ('toolhive.stacklok.dev', 'mcpservers', 'stalwart-agent-tools-shadow'),
        ('toolhive.stacklok.dev', 'mcpservers', 'stalwart-agent-tools-shadow-v2'),
    } <= names
    network_policy_rule = next(rule for rule in role['rules']
                               if rule['apiGroups'] == ['networking.k8s.io']
                               and rule['resources'] == ['networkpolicies']
                               and 'stalwart-agent-tools-shadow-v2' in rule['resourceNames'])
    expected_verbs = ['get', 'create', 'patch', 'update', 'delete']
    assert network_policy_rule['verbs'] == expected_verbs
    assert all(rule['verbs'] == expected_verbs for rule in role['rules']
               if rule.get('resourceNames'))
    assert all(rule['verbs'] == ['get', 'list'] for rule in role['rules']
               if not rule.get('resourceNames'))
    assert all('*' not in rule['resources'] and '*' not in rule['verbs']
               and 'secrets' not in rule['resources'] for rule in role['rules'])


def test_gitops_cli_registration_access_adds_only_exact_named_targets():
    name='supabase-oauth-client-gitops-cli-v1'
    docs=list(yaml.safe_load_all(PATH.read_text()))
    adoption=next(d for d in docs if d['kind']=='Role' and d['metadata']=={
        'name':'identity-access-domain-supabase-identity','namespace':'supabase-identity'})
    role=yaml.safe_load(IDENTITY_ROOT_SEED.read_text())
    for selected in [adoption,role]:
        grants=[(tuple(r['apiGroups']),tuple(r['resources']),tuple(r['verbs']))
                for r in selected['rules'] if name in r.get('resourceNames',[])]
        assert set(grants)=={(('batch',),('jobs',),('get','patch','update')),
                             (('',),('configmaps',),('get','patch','update'))}
        assert not any(r['resources'] in [['secrets'],['pods/log'],['serviceaccounts/token']]
                       for r in selected['rules'])
    assert next(r['resourceNames'] for r in adoption['rules'] if r['resources']==['jobs'])==[
        'supabase-agent-federation-channels-v1','supabase-agent-federation-dispatch-v1',name]
    # Existing owner creation authority is unchanged; no new resource type or verb.
    existing_create={(tuple(r['apiGroups']),tuple(r['resources']),tuple(r['verbs']))
                     for r in role['rules'] if not r.get('resourceNames')}
    assert existing_create=={(g,(resource,),('create',)) for g,resource in [
        (('apps',),'deployments'),(('batch',),'jobs'),(('',),'configmaps'),(('',),'resourcequotas'),
        (('',),'services'),(('gateway.networking.k8s.io',),'httproutes'),
        (('gateway.networking.k8s.io',),'referencegrants'),(('networking.k8s.io',),'ingresses')]}


def test_gitops_cli_root_delivery_is_existing_namespace_role_only(tmp_path):
    import sys
    sys.path.insert(0,str(ROOT/'operations/releases'))
    import platform_root_bootstrap as bootstrap
    from unified_bundle import validate_schema
    profile='identity-supabase-access'
    selected=bootstrap.source(profile)
    assert len(selected)==1 and selected[0]['kind']=='Role'
    assert selected[0]['metadata']['namespace']=='supabase-identity'
    metadata=bootstrap.compile_profile(profile,tmp_path)
    contract=bootstrap.validate_bundle(profile,tmp_path/'release.bundle',tmp_path/'bundle-metadata.json')
    validate_schema(contract,'release-contract.schema.json')
    auth=contract['spec']['authorization']
    assert auth['requireExisting'] and not auth['allowClusterScoped']
    assert auth['resources']==['rbac.authorization.k8s.io/Role']
    assert auth['objectNames']==['identity-access-domain-supabase-identity']
    assert auth['forceConflictObjects']==['rbac.authorization.k8s.io/Role/supabase-identity/identity-access-domain-supabase-identity']
    assert metadata['payloadDigest'].startswith('sha256:')


def test_advfab_executor_covers_only_the_public_api_and_external_dns():
    import yaml
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / 'clusters/re8ch/components/ops/github-actions-cloud-domains-executor-rbac.yaml'
    role = next(d for d in yaml.safe_load_all(path.read_text()) if d and d['kind'] == 'Role' and d['metadata']['name'] == 'networking-native-advfab-system')
    assert all(r['verbs'] == ['get', 'patch'] for r in role['rules'])
    assert sorted((r['apiGroups'][0], r['resources'][0], tuple(r['resourceNames'])) for r in role['rules']) == sorted([
        ('apps', 'deployments', ('advfab-public-api', 'external-dns-advfab')),
        ('', 'configmaps', ('advfab-public-api',)),
        ('', 'serviceaccounts', ('advfab-public-api', 'external-dns-advfab')),
        ('', 'services', ('advfab-public-api',)),
        ('gateway.networking.k8s.io', 'httproutes', ('advfab-public-api',)),
        ('', 'configmaps', ('ssa-state-networking-native-advfab-system',)),
    ])


def test_observability_dns_executor_is_limited_to_named_ingresses():
    role = next(d for d in yaml.safe_load_all(PATH.read_text())
                if d['kind'] == 'Role' and d['metadata']['name'] == 'networking-native-observability-system')
    assert role['metadata']['namespace'] == 'observability-system'
    assert [r for r in role['rules'] if 'ingresses' in r['resources']] == [{
        'apiGroups': ['networking.k8s.io'],
        'resources': ['ingresses'],
        'resourceNames': ['grafana-dns-authority', 'ops-lens-public-dns'],
        'verbs': ['get', 'patch'],
    }]


def test_siren_routes_are_named_and_limited_to_observability():
    role = next(d for d in yaml.safe_load_all(PATH.read_text())
                if d['kind'] == 'Role' and d['metadata']['name'] == 'observability-domain-observability-system')
    assert role['metadata']['namespace'] == 'observability-system'
    assert [r for r in role['rules'] if 'httproutes' in r['resources']] == [{
        'apiGroups': ['gateway.networking.k8s.io'],
        'resources': ['httproutes'],
        'resourceNames': ['ops-lens-public', 'siren-public'],
        'verbs': ['get', 'patch', 'update'],
    }]
