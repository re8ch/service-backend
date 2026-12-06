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


def test_formal_native_binding_has_only_fixed_image_and_mounted_paths(monkeypatch):
    from network_product_capability import validate_binding
    monkeypatch.setenv('NETWORK_PRODUCT_NATIVE_ONLY', 'true')
    binding = {'clusterRef': 're8ch', 'targetUID': '2c164582-6b3f-4331-86f7-e6716232d299', 'profile': 'production-adoption', 'namespace': 'network-system',
               'releaseDir': '/opt/pillars-network', 'installationDir': '/opt/pillars-network', 'configFile': '/etc/re8ch-network-product/re8ch-adoption.json', 'stateDir': '/var/lib/pillars-network/re8ch-adoption'}
    assert validate_binding(binding, 're8ch-adoption') == binding
    for changed in ({'dockerNetwork': 'kind'}, {'installationDir': '/tmp/native'}, {'stateDir': '/tmp/state'}, {'configFile': '/arbitrary'}, {'credential': 'must-not-be-used'}):
        with pytest.raises(ValueError):
            validate_binding({**binding, **changed}, 're8ch-adoption')


def test_adoption_binding_uses_exact_object_policy_scope_not_namespace(monkeypatch):
    from network_product_capability import validate_binding
    binding = {'clusterRef': 're8ch', 'targetUID': '2c164582-6b3f-4331-86f7-e6716232d299', 'profile': 'legacy-adoption',
               'releaseDir': '/opt/pillars-network', 'installationDir': '/opt/pillars-network', 'configFile': '/etc/re8ch-network-product/re8ch-adoption.json', 'stateDir': '/var/lib/pillars-network/re8ch-adoption'}
    monkeypatch.setenv('NETWORK_PRODUCT_NATIVE_ONLY', 'true')
    assert validate_binding(binding, 're8ch-adoption') == binding
    with pytest.raises(ValueError):
        validate_binding({**binding, 'namespace': 'invented-scope'}, 're8ch-adoption')
