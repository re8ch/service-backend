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
