import pathlib
import subprocess
import yaml

ROOT=pathlib.Path(__file__).parents[1]
def docs(path): return [d for d in yaml.safe_load_all((ROOT/path).read_text()) if d]

def test_bootstrap_workflow_uses_signed_bounded_ssa_profiles_only():
    text=(ROOT/'.github/workflows/tenant-platform-bootstrap.yml').read_text()
    assert 'options: [pg-re8ch-exact-access, pg-re8ch-credential-access]' in text
    assert 'platform-bootstrap-tenant-infrastructure' in text
    assert 'unified_bundle.py' in text and 'flux push artifact' in text and 'cosign sign' in text
    assert 'operations/releases/ssa_executor.py --observe-only' in text
    assert 'operations/releases/ssa_executor.py --apply-only' in text
    assert 'kubectl apply' not in text and '--force-conflicts' not in text
    assert 'pg-re8ch-exact-access|pg-re8ch-credential-access' in text
    assert 'preview_root=' in text and 'apply_root=' in text
    assert 'preview-operation.json' in text and 'apply-operation.json' in text
    assert 'escalate role/pg-re8ch-mcp-upstream-credential' in text
    assert 'bind role/pg-re8ch-mcp-upstream-credential' in text
    assert 'get secret/supabase-pg-re8ch-secrets' in text and '= no' in text
    assert 'list secrets -n supabase-pg-re8ch' in text and 'impersonate users' in text

def test_bootstrap_profiles_are_exact_and_credential_safe():
    exact=docs('operations/releases/tenant-platform-bootstrap/pg-re8ch-exact-access/resources.yaml')
    credential=docs('operations/releases/tenant-platform-bootstrap/pg-re8ch-credential-access/resources.yaml')
    assert [(d['kind'],d['metadata']['name']) for d in exact] == [
        ('ConfigMap','ssa-state-agent-runtime-exact-pg-re8ch-mcp'),
        ('Role','agent-runtime-exact-pg-re8ch-mcp'),
        ('RoleBinding','agent-runtime-exact-pg-re8ch-mcp')]
    assert [(d['kind'],d['metadata']['name']) for d in credential] == [
        ('Role','pg-re8ch-mcp-upstream-credential'),
        ('RoleBinding','pg-re8ch-mcp-upstream-credential')]
    assert credential[0]['rules']==[{'apiGroups':[''], 'resources':['secrets'],
                                      'resourceNames':['supabase-pg-re8ch-secrets'], 'verbs':['get']}]
    assert credential[1]['subjects']==[{'apiGroup':'','kind':'ServiceAccount','name':'pg-re8ch-mcp',
                                         'namespace':'tenant-infrastructure'}]
    assert any(rule['verbs']==['create'] for rule in exact[1]['rules'])
    assert all('secrets' not in rule['resources'] for rule in exact[1]['rules'])

def test_profiles_compile_against_their_strict_contracts(tmp_path):
    for name in ('pg-re8ch-exact-access','pg-re8ch-credential-access'):
        rendered=subprocess.check_output(['kubectl','kustomize',
            str(ROOT/'operations/releases/tenant-platform-bootstrap'/name)],text=True)
        rendered_path=tmp_path/f'{name}.yaml'; rendered_path.write_text(rendered)
        subprocess.run(['python','operations/releases/unified_bundle.py',
            '--contract',f'contracts/releases/bootstrap/tenant-platform-bootstrap-{name}.yaml',
            '--rendered',str(rendered_path),'--output',str(tmp_path/f'{name}.bundle')],
            cwd=ROOT,check=True,capture_output=True,text=True)

def test_bootstrap_seed_is_exact_and_requires_one_platform_install():
    items=docs('operations/releases/tenant-platform-bootstrap-access.yaml')
    policies={d['metadata']['name']:d for d in items if d['kind']=='ValidatingAdmissionPolicy'}
    assert set(policies)=={'github-tenant-platform-bootstrap'}
    expression=policies['github-tenant-platform-bootstrap']['spec']['validations'][0]['expression']
    assert "'ssa-state-agent-runtime-exact-pg-re8ch-mcp'" in expression
    assert "'agent-runtime-exact-pg-re8ch-mcp'" in expression
    assert "'pg-re8ch-mcp-upstream-credential'" in expression
    resources=policies['github-tenant-platform-bootstrap']['spec']['matchConstraints']['resourceRules'][0]['resources']
    assert 'rolebindings' in resources
    validations='\n'.join(item['expression'] for item in
                          policies['github-tenant-platform-bootstrap']['spec']['validations'])
    assert "object.rules ==" in validations
    assert "object.roleRef ==" in validations and "object.subjects ==" in validations
    assert "object.subjects.size() == 1" in validations
    assert "!has(object.subjects[0].apiGroup)" in validations
    assert "object.subjects[0].apiGroup == ''" in validations
    assert "supabase-pg-re8ch-secrets" in validations
    assert "re8ch:release-executor:agent-runtime" in validations
    roles={d['metadata']['name']:d for d in items if d['kind']=='Role'}
    assert 'github-pg-re8ch-credential-bootstrap' in roles
    for name in ('github-tenant-platform-bootstrap','github-pg-re8ch-credential-bootstrap'):
        rules=roles[name]['rules']
        assert any('escalate' in rule['verbs'] and rule.get('resourceNames') for rule in rules)
        bind=[rule for rule in rules if 'bind' in rule['verbs']]
        assert len(bind)==1 and bind[0]['resources']==['roles'] and bind[0].get('resourceNames')
    all_rules=[rule for role in roles.values() for rule in role['rules']]
    assert all('impersonate' not in rule['verbs'] for rule in all_rules)
    assert all('secrets' not in rule['resources'] for rule in all_rules)

def test_authentication_configuration_binds_only_exact_workflow():
    text=(ROOT/'clusters/re8ch/components/ops/dex-dual-issuer-authentication.yaml').read_text()
    assert 'https://kube-api.re8ch.com/release-executor-tenant-runtime' in text
    assert "claims.workflow_ref == 're8ch/service-backend/.github/workflows/tenant-platform-bootstrap.yml@refs/heads/main'" in text
    assert "claims.environment == 'platform-bootstrap-tenant-infrastructure'" in text
    assert "['re8ch:platform-bootstrap:tenant-infrastructure']" in text
