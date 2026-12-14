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


def test_customer_binding_uses_recipe_scope_without_namespace(monkeypatch):
    from network_product_capability import validate_binding
    monkeypatch.setenv('NETWORK_PRODUCT_NATIVE_ONLY', 'true')
    binding = {'clusterRef': 're8ch', 'targetUID': '2c164582-6b3f-4331-86f7-e6716232d299', 'profile': 'customer',
               'releaseDir': '/opt/pillars-network', 'installationDir': '/opt/pillars-network',
               'configFile': '/etc/re8ch-network-product/customer-network.json', 'stateDir': '/var/lib/pillars-network/customer-network'}
    assert validate_binding(binding, 'customer-network') == binding
    with pytest.raises(ValueError):
        validate_binding({**binding, 'namespace': 'invented-scope'}, 'customer-network')


@pytest.mark.parametrize('target_matches', [True, False])
def test_customer_capability_binds_target_and_delegates_without_reading_legacy_policy(tmp_path, monkeypatch, target_matches):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    import network_product_capability as capability
    monkeypatch.delenv('NETWORK_PRODUCT_NATIVE_ONLY', raising=False)
    config = tmp_path / 'config.json'
    target = '2c164582-6b3f-4331-86f7-e6716232d299'
    config.write_text(json.dumps({'profile': 'customer', 'customer': {'targetUID': target if target_matches else 'different-target',
                                                                    'recipeFile': '/customer/own-recipe.json'}}))
    binding = {'clusterRef': 're8ch', 'targetUID': target, 'profile': 'customer',
               'releaseDir': str(tmp_path), 'installationDir': str(tmp_path),
               'configFile': str(config), 'stateDir': str(tmp_path / 'state')}
    bindings = tmp_path / 'bindings.json'; bindings.write_text(json.dumps({'installations': {'customer-network': binding}}))
    monkeypatch.setenv('NETWORK_PRODUCT_BINDINGS_FILE', str(bindings))
    calls = []
    def native(command, **kwargs):
        calls.append(command)
        receipt = {'targetUID': target, 'digest': 'a' * 64} if command[2] == 'plan' else {'profile': 'customer', 'delivery': 'applied'}
        Path(command[command.index('--receipt') + 1]).write_text(json.dumps(receipt))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(capability.subprocess, 'run', native)
    args = {'installationRef': 'customer-network', 'phase': 'reconcile', 'approve': True, 'expectedDigest': 'a' * 64}
    if not target_matches:
        with pytest.raises(OperationError) as error:
            call(service(), args)
        assert error.value.code == 'NETWORK_PRODUCT_BINDING_INVALID'
        assert calls == []
    else:
        result = call(service(), args)
        assert result['productReceipt']['profile'] == 'customer'
        assert [c[2] for c in calls] == ['plan', 'reconcile']
        assert all('--namespace' not in c and all('pillars-adoption' not in arg and 'ssa_executor' not in arg for arg in c) for c in calls)


@pytest.mark.parametrize('phase,extra', [('start', {}), ('status', {}), ('status', {'jobRef': 'not-a-uuid'}), ('plan', {'requestID': 'aa967024-33e2-4b85-a580-c797a5796085'})])
def test_async_arguments_are_exact_before_reading_binding(phase, extra):
    with pytest.raises(OperationError) as error:
        call(service(), {'installationRef': 'customer', 'phase': phase, 'approve': True, 'expectedDigest': 'a' * 64, **extra})
    assert error.value.code == 'INVALID_ARGUMENT'


@pytest.mark.parametrize('phase', ['start', 'status'])
def test_async_delegates_once_without_plan_or_python_queue(tmp_path, monkeypatch, phase):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    import network_product_capability as capability
    target = 'c2f04df1-3564-431c-84da-ea87bcdbd8bb'
    ref = 'aa967024-33e2-4b85-a580-c797a5796085'
    config = tmp_path / 'customer.json'
    config.write_text(json.dumps({'profile': 'customer', 'customer': {'targetUID': target}}))
    binding = {'clusterRef': 're8ch', 'targetUID': target, 'profile': 'customer',
               'releaseDir': str(tmp_path), 'installationDir': str(tmp_path), 'configFile': str(config), 'stateDir': str(tmp_path / 'state')}
    bindings = tmp_path / 'bindings.json'; bindings.write_text(json.dumps({'installations': {'customer': binding}}))
    monkeypatch.setenv('NETWORK_PRODUCT_BINDINGS_FILE', str(bindings)); monkeypatch.delenv('NETWORK_PRODUCT_NATIVE_ONLY', raising=False)
    commands = []
    def native(command, **kwargs):
        commands.append(command)
        assert kwargs['timeout'] == 30
        Path(command[command.index('--receipt') + 1]).write_text(json.dumps({'jobRef': ref, 'status': 'submitted'}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(capability.subprocess, 'run', native)
    args = {'installationRef': 'customer', 'phase': phase}
    args.update({'requestID': ref, 'approve': True, 'expectedDigest': 'a' * 64} if phase == 'start' else {'jobRef': ref})
    assert call(service(), args)['productReceipt']['jobRef'] == ref
    assert len(commands) == 1 and commands[0][2] == phase
    assert ('--kubeconfig' in commands[0]) is (phase == 'start')
    assert ('--config' in commands[0]) is (phase == 'start')
    if phase == 'status':
        assert '--approve' not in commands[0] and '--expect-digest' not in commands[0]
    else:
        assert commands[0][commands[0].index('--request-id') + 1] == ref


def test_async_timeout_is_unknown_and_never_automatically_reenters(tmp_path, monkeypatch):
    import json
    import subprocess
    import network_product_capability as capability
    target = 'c2f04df1-3564-431c-84da-ea87bcdbd8bb'
    config = tmp_path / 'customer.json'; config.write_text(json.dumps({'profile': 'customer', 'customer': {'targetUID': target}}))
    binding = {'clusterRef': 're8ch', 'targetUID': target, 'profile': 'customer', 'releaseDir': str(tmp_path),
               'installationDir': str(tmp_path), 'configFile': str(config), 'stateDir': str(tmp_path / 'state')}
    bindings = tmp_path / 'bindings.json'; bindings.write_text(json.dumps({'installations': {'customer': binding}}))
    monkeypatch.setenv('NETWORK_PRODUCT_BINDINGS_FILE', str(bindings)); monkeypatch.delenv('NETWORK_PRODUCT_NATIVE_ONLY', raising=False)
    calls = []
    def timeout(command, **kwargs):
        calls.append(command); raise subprocess.TimeoutExpired(command, 30)
    monkeypatch.setattr(capability.subprocess, 'run', timeout)
    with pytest.raises(OperationError) as error:
        call(service(), {'installationRef': 'customer', 'phase': 'start', 'requestID': 'aa967024-33e2-4b85-a580-c797a5796085',
                         'approve': True, 'expectedDigest': 'a' * 64})
    assert error.value.code == 'NETWORK_PRODUCT_OUTCOME_UNKNOWN' and error.value.retryable is True
    assert len(calls) == 1


def test_mounted_revision_selects_only_matching_customer_artifacts(tmp_path):
    import hashlib
    import json
    from network_product_capability import revision_config
    sha = lambda raw: 'sha256:' + hashlib.sha256(raw).hexdigest()
    revision = sha(b'new')[7:]
    root = tmp_path / 'revisions' / 'lab' / revision
    root.mkdir(parents=True)
    binding = {'configFile': str(tmp_path / 'lab.json')}
    active = {'profile': 'customer', 'customer': {'targetUID': 'one', 'recipeSha256': sha(b'old')}}
    customer = dict(active['customer'], recipeSha256=sha(b'new'), catalogSha256=sha(b'catalog'))
    for field, name, data in [('recipeFile', 'recipe.json', b'new'), ('catalogFile', 'catalog.json', b'catalog'),
                              ('baselineRecipeFile', 'baseline-recipe.json', b'old')]:
        (root / name).write_bytes(data)
        customer[field] = str(root / name)
    config = root / 'config.json'
    config.write_text(json.dumps(dict(active, customer=customer)))
    assert revision_config(binding, 'lab', active, revision) == str(config)
    for change in [{'targetUID': 'two'}, {'recipeFile': '/tmp/other'}, {'catalogSha256': sha(b'bad')}]:
        config.write_text(json.dumps(dict(active, customer=customer | change)))
        with pytest.raises(ValueError):
            revision_config(binding, 'lab', active, revision)
    config.write_text(json.dumps(dict(active, customer=customer)))
    (root / 'baseline-recipe.json').write_bytes(b'stale')
    with pytest.raises(ValueError):
        revision_config(binding, 'lab', active, revision)


def test_revision_dispatch_passes_selected_path_to_native_plan(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    import network_product_capability as capability
    target = 'aa967024-33e2-4b85-a580-c797a57960ea'
    config = tmp_path / 'lab.json'
    config.write_text(json.dumps({'profile': 'customer', 'customer': {'targetUID': target}}))
    binding = dict(clusterRef='re8ch', targetUID=target, profile='customer', releaseDir=str(tmp_path),
                   installationDir=str(tmp_path), stateDir=str(tmp_path), configFile=str(config))
    bindings = tmp_path / 'bindings.json'
    bindings.write_text(json.dumps({'installations': {'lab': binding}}))
    monkeypatch.setenv('NETWORK_PRODUCT_BINDINGS_FILE', str(bindings))
    monkeypatch.delenv('NETWORK_PRODUCT_NATIVE_ONLY', raising=False)
    monkeypatch.setattr(capability, 'revision_config', lambda *args: '/mounted/reviewed/config.json')
    def native(command, **kwargs):
        assert Path(command[1]).is_file()
        assert command[command.index('--config') + 1] == '/mounted/reviewed/config.json'
        Path(command[command.index('--receipt') + 1]).write_text(json.dumps(
            {'targetUID': target, 'profile': 'customer', 'digest': 'b' * 64}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(capability.subprocess, 'run', native)
    result = call(service(), dict(installationRef='lab', phase='plan', recipeRevision='a' * 64))
    assert result['productReceipt']['digest'] == 'b' * 64
