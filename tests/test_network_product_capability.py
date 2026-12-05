import pytest
from runtime import CloudPlatform, Inventory, OperationRunner, Identity, OperationError
import server
from network_product_capability import call


def service():
    return CloudPlatform(Inventory([]), OperationRunner(), kubeconfig='caller-file', ssh_config='/dev/null')


def test_capability_discovery_and_dispatch_are_admin_only():
    assert any(x['name'] == 'network.product.delivery' for x in server.tool_list(Identity('admin', (server.ADMIN_GROUP,))))
    assert not any(x['name'] == 'network.product.delivery' for x in server.tool_list(Identity('reader', ())))
    with pytest.raises(OperationError) as error:
        server.dispatch(service(), 'network.product.delivery', {'installationRef': 'lab', 'phase': 'plan'}, Identity('reader', ()))
    assert error.value.code == 'AUTHORIZATION_DENIED'


def test_no_binding_never_selects_platform_target(monkeypatch):
    monkeypatch.delenv('NETWORK_PRODUCT_BINDINGS_FILE', raising=False)
    with pytest.raises(OperationError) as error:
        call(service(), {'installationRef': 'lab', 'phase': 'plan'})
    assert error.value.code == 'NETWORK_PRODUCT_UNCONFIGURED'


@pytest.mark.parametrize('extra', [{}, {'approve': True}, {'expectedDigest': 'a' * 64}])
def test_reconcile_needs_digest_and_explicit_approval(extra):
    with pytest.raises(OperationError) as error:
        call(service(), {'installationRef': 'lab', 'phase': 'reconcile', **extra})
    assert error.value.code == 'APPROVAL_REQUIRED'


def test_caller_cannot_supply_local_paths_or_credentials():
    with pytest.raises(OperationError) as error:
        call(service(), {'installationRef': 'lab', 'phase': 'plan', 'kubeconfig': '/arbitrary'})
    assert error.value.code == 'INVALID_ARGUMENT'
