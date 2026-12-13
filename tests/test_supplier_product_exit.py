import importlib.util
from pathlib import Path
import pytest
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('supplier_product_guard', ROOT / 'operations/releases/supplier_product_guard.py')
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

@pytest.mark.parametrize('path', [
    'contracts/releases/auth-gateway-runtime.yaml',
    'contracts/releases/user-hub-runtime.yaml',
    'contracts/releases/main-domain/main-commerce-billing-payments.yaml',
    'contracts/releases/main-domain/main-data-storage-supabase-pg-re8ch.yaml',
])
def test_supplier_products_cannot_use_generic_backend_publication(path):
    with pytest.raises(ValueError, match='biziops/identity-gitops'):
        guard.validate(ROOT / path)

def test_unrelated_release_remains_available():
    guard.validate(ROOT / 'contracts/releases/api-conformance-runner-projection.yaml')

def test_retired_supplier_workflows_are_not_executable_backend_paths():
    import json
    retired = json.loads((ROOT / 'operations/releases/supplier-product-authority.json').read_text())
    for name in retired['retiredBuildWorkflows']:
        assert not (ROOT / '.github/workflows' / name).exists()

@pytest.mark.parametrize('profile', [
    'auth-gateway-runtime-access', 'identity-supabase-access', 'identity-pg-re8ch-access',
    'initial-identity-cli-access', 'initial-user-hub-access', 'initial-identity-supplier-transfer',
])
def test_backend_cannot_regrant_supplier_bootstrap_authority(profile):
    with pytest.raises(ValueError, match='biziops/identity-gitops'):
        guard.validate_bootstrap(profile)

def test_unrelated_metal_bootstrap_remains_available():
    guard.validate_bootstrap('tenant-platform-access')


@pytest.mark.parametrize('name', ['birfucate-metering', 'birfucate-metering-discovery'])
def test_backend_cannot_republish_metering_under_another_release_id(tmp_path, name):
    import yaml
    path = tmp_path / 'renamed.yaml'
    path.write_text(yaml.safe_dump({'metadata': {'name': 'renamed-legacy-chart'},
        'spec': {'authorization': {'objectNames': [name]}}}))
    with pytest.raises(ValueError, match='biziops/identity-gitops'):
        guard.validate(path)


@pytest.mark.parametrize('namespace', ['rook-ceph', 'harbor', 'cloud-disk'])
def test_backend_cannot_republish_invited_storage_supplier_under_renamed_contract(tmp_path, namespace):
    import yaml
    path = tmp_path / 'renamed-storage.yaml'
    path.write_text(yaml.safe_dump({'metadata': {'name': 'new-backend-name'},
        'spec': {'target': {'namespace': namespace}, 'authorization': {'objectNames': ['fixture']}}}))
    with pytest.raises(ValueError, match='strata-silica/storage-gitops'):
        guard.validate(path)


def test_storage_boundary_preserves_customer_application_publication(tmp_path):
    import yaml
    path = tmp_path / 'customer-app.yaml'
    path.write_text(yaml.safe_dump({'metadata': {'name': 'customer-app'},
        'spec': {'target': {'namespace': 'customer-app'}, 'authorization': {'objectNames': ['fixture']}}}))
    guard.validate(path)


def test_shared_toolhive_namespace_protects_only_storage_service(tmp_path):
    import yaml
    path = tmp_path / 'shared.yaml'
    contract = {'metadata': {'name': 'renamed-storage-mcp'},
        'spec': {'target': {'namespace': 'toolhive-system'}, 'authorization': {'objectNames': ['cloud-disk-mcp']}}}
    path.write_text(yaml.safe_dump(contract))
    with pytest.raises(ValueError, match='strata-silica/storage-gitops'):
        guard.validate(path)
    contract['spec']['authorization']['objectNames'] = ['unrelated-mcp']
    path.write_text(yaml.safe_dump(contract))
    guard.validate(path)


def test_customer_cannot_rename_supplier_namespace_bootstrap(tmp_path):
    import yaml
    path=tmp_path/'renamed-namespace.yaml'
    path.write_text(yaml.safe_dump({'metadata':{'name':'renamed-infrastructure'},'spec':{
        'target':{'namespace':'cluster-bootstrap'},
        'authorization':{'resources':['core/Namespace'],'objectNames':['cloud-disk']}}}))
    with pytest.raises(ValueError,match='strata-silica/storage-gitops'):
        guard.validate(path)


def test_retired_payment_bootstrap_cannot_be_reintroduced():
    name = 'main-commerce-billing-cluster-bootstrap'
    assert not (ROOT / 'contracts/releases/main-domain' / (name + '.yaml')).exists()
    with pytest.raises(ValueError, match='biziops/identity-gitops'):
        guard.validate_value({'metadata': {'name': name}, 'spec': {'authorityDomain': 'commerce-billing'}})
