from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]


def resources():
    return list(yaml.safe_load_all((ROOT / "platform/cloud-platform/runtime.yaml").read_text()))


def test_cloud_platform_uses_the_owned_core_service_plane():
    deployment = next(item for item in resources() if item["kind"] == "Deployment")
    affinity = deployment["spec"]["template"]["spec"]["affinity"]
    expressions = affinity["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"][0]["matchExpressions"]

    assert expressions == [{
        "key": "scheduling.re8ch.com/service-plane",
        "operator": "In",
        "values": ["core"],
    }, {
        "key": "scheduling.re8ch.com/pool-service-core-local",
        "operator": "In",
        "values": ["true"],
    }]
    anti_affinity = affinity["podAntiAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"]
    assert anti_affinity == [{
        "weight": 100,
        "podAffinityTerm": {
            "labelSelector": {"matchLabels": {"app": "re8ch-cloud-platform"}},
            "topologyKey": "kubernetes.io/hostname",
        },
    }]


def test_cloud_platform_keeps_one_replica_during_voluntary_disruption():
    pdb = next(item for item in resources() if item["kind"] == "PodDisruptionBudget")

    assert pdb["spec"]["minAvailable"] == 1
    assert pdb["spec"]["selector"]["matchLabels"] == {"app": "re8ch-cloud-platform"}


def test_rollout_preserves_ready_replicas_while_new_image_pulls():
    deployment = next(item for item in resources() if item["kind"] == "Deployment")
    assert deployment["spec"]["replicas"] == 2
    assert deployment["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"] == 0


def test_http_acceptance_has_bounded_private_temporary_storage_with_readonly_root():
    from pathlib import Path
    import yaml
    root = Path(__file__).parents[1]
    deployment = next(doc for doc in yaml.safe_load_all((root / 'platform/cloud-platform/runtime.yaml').read_text()) if doc and doc['kind'] == 'Deployment')
    pod = deployment['spec']['template']['spec']
    container = pod['containers'][0]
    assert container['securityContext']['readOnlyRootFilesystem'] is True
    assert container['resources']['limits']['memory'] == '512Mi'
    volume = next(item for item in pod['volumes'] if item['name'] == 'http-acceptance-tmp')
    assert volume['emptyDir'] == {'medium': 'Memory', 'sizeLimit': '16Mi'}
    assert {'name': 'http-acceptance-tmp', 'mountPath': '/tmp'} in container['volumeMounts']


def test_ssh_credentials_are_isolated_in_the_independent_broker():
    deployments = {item["metadata"]["name"]: item for item in resources() if item["kind"] == "Deployment"}
    cloud = deployments["re8ch-cloud-platform"]["spec"]["template"]["spec"]
    assert "/etc/re8ch-ai-operations" not in {m["mountPath"] for m in cloud["containers"][0]["volumeMounts"]}
    broker_deployment = deployments["re8ch-ssh-broker"]
    assert broker_deployment["spec"]["replicas"] == 1
    # The host port allows one broker per node, so the old Pod must stop first.
    assert broker_deployment["spec"]["strategy"]["rollingUpdate"] == {"maxUnavailable": 1, "maxSurge": 0}
    broker = broker_deployment["spec"]["template"]["spec"]
    assert broker["automountServiceAccountToken"] is False
    assert broker["hostNetwork"] is True
    assert broker["dnsPolicy"] == "ClusterFirstWithHostNet"
    expressions = broker["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"][0]["matchExpressions"]
    assert {"key": "scheduling.re8ch.com/service-plane", "operator": "In", "values": ["core"]} in expressions
    assert {"key": "scheduling.re8ch.com/pool-service-core-local", "operator": "In", "values": ["true"]} in expressions
    assert not any(item["key"] == "kubernetes.io/hostname" for item in expressions)
    env = {item["name"]: item for item in broker["containers"][0]["env"]}
    assert env["SSH_ROUTE_OVERRIDES"]["value"] == '{"amdwsl-zt":"172.31.92.2"}'
    mounts = {m["mountPath"]: m for m in broker["containers"][0]["volumeMounts"]}
    volumes = {v["name"]: v for v in broker["volumes"]}
    mount = mounts["/etc/re8ch-ai-operations"]
    assert mount["readOnly"] is True
    assert volumes[mount["name"]]["projected"]["sources"][0]["secret"] == {
        "name": "ai-operations-ssh-config",
        "items": [{"key": "ssh-config", "path": "ssh-config"}],
    }
    hosts = mounts["/var/lib/re8ch-ai-operations"]
    assert not hosts.get("readOnly", False)
    assert "emptyDir" in volumes[hosts["name"]]
    assert volumes["infrastructure-contracts"]["secret"]["secretName"] == "infrastructure-contracts"


def test_stalwart_management_uses_optional_dedicated_readonly_mounts():
    deployment = next(item for item in resources() if item["kind"] == "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = {entry["name"]: entry for entry in container["env"]}
    assert env["STALWART_ADMIN_ORIGIN"]["value"] == "https://stalwart-admin.service.re8ch.com"
    mounts = {m["mountPath"]: m for m in container["volumeMounts"]}
    volumes = {v["name"]: v for v in pod["volumes"]}
    token_path = env["STALWART_ADMIN_TOKEN_FILE"]["value"]
    assert token_path == "/etc/stalwart-admin/credential/token"
    for path in ["/etc/stalwart-admin/credential", env["STALWART_APPROVED_PLANS_DIR"]["value"]]:
        mount = mounts[path]
        assert mount["readOnly"] is True
        assert "subPath" not in mount  # rotations project without replacing pod
    secret = volumes["stalwart-admin-credential"]["secret"]
    assert secret == {"secretName": "stalwart-self-service-admin", "optional": True,
                      "defaultMode": 288, "items": [{"key": "token", "path": "token"}]}
    assert volumes["stalwart-approved-plans"]["configMap"] == {
        "name": "stalwart-admin-approved-plans", "optional": True, "defaultMode": 288}


def test_stalwart_bootstrap_mounts_are_separate_optional_and_readonly():
    docs = list(yaml.safe_load_all((ROOT / 'platform/cloud-platform/runtime.yaml').read_text()))
    pod = next(d for d in docs if d['kind'] == 'Deployment')['spec']['template']['spec']
    container = pod['containers'][0]
    env = {v['name']: v for v in container['env']}
    assert env['STALWART_BOOTSTRAP_CONFIG']['value'] == '/etc/stalwart-bootstrap/config/config.json'
    mounts = {v['name']: v for v in container['volumeMounts']}
    volumes = {v['name']: v for v in pod['volumes']}
    for name in ['stalwart-bootstrap-config', 'stalwart-bootstrap-credential']:
        assert mounts[name]['readOnly'] is True
        value = volumes[name].get('secret', volumes[name].get('configMap'))
        assert value['optional'] is True and value['defaultMode'] == 288
    assert volumes['stalwart-bootstrap-credential']['secret']['secretName'] == 'stalwart-bootstrap-authority'
    assert volumes['stalwart-bootstrap-credential']['secret']['secretName'] != volumes['stalwart-admin-credential']['secret']['secretName']


def test_network_product_binding_keeps_shared_native_state_and_existing_identity():
    deployment = next(item for item in resources() if item['kind'] == 'Deployment')
    pod = deployment['spec']['template']['spec']
    runtime = pod['containers'][0]
    env = {item['name']: item for item in runtime['env']}
    assert env['NETWORK_PRODUCT_NATIVE_ONLY']['value'] == 'true'
    assert env['NETWORK_PRODUCT_BINDINGS_FILE']['value'] == '/etc/re8ch-network-product/bindings.json'
    volumes = {item['name']: item for item in pod['volumes']}
    mounts = {item['name']: item for item in runtime['volumeMounts']}
    assert volumes['network-product-state'] == {'name': 'network-product-state', 'persistentVolumeClaim': {'claimName': 'network-product-state'}}
    assert mounts['network-product-config']['readOnly'] is True
    sources = volumes['network-product-config']['projected']['sources']
    assert sources == [{'configMap': {'name': 'network-product-bindings'}}, {'secret': {'name': 'network-product-customer-re8ch'}}]
    bootstrap = list(yaml.safe_load_all((ROOT / 'platform/cloud-platform/network-product-bootstrap.yaml').read_text()))
    claim = next(item for item in bootstrap if item['kind'] == 'PersistentVolumeClaim')
    assert claim['spec']['accessModes'] == ['ReadWriteMany']
    assert claim['spec']['storageClassName'] == 'cephfs-r640'
    contract = yaml.safe_load((ROOT / 'contracts/releases/main-domain/main-tenant-runtime-ai-operations.yaml').read_text())
    assert contract['spec']['authorization']['requireExisting'] is True
    assert not {'network-product-bindings', 'network-product-state'} & set(contract['spec']['authorization']['objectNames'])


def test_cloud_platform_uses_siren_without_sentry_ingestion():
    for path in (
        "platform/cloud-platform/runtime.yaml",
        "clusters/re8ch/domains/tenant-runtime/resources.yaml",
        "operations/releases/main-domain-ssa/main-tenant-runtime-ai-operations/resources.yaml",
    ):
        deployment, = (d for d in yaml.safe_load_all((ROOT / path).read_text())
                       if d and d["kind"] == "Deployment" and d["metadata"]["name"] == "re8ch-cloud-platform")
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        env = {item["name"] for item in container["env"]}
        assert "SENTRY_DSN" not in env
        assert {"SENTRY_RELEASE", "SENTRY_ENVIRONMENT"} <= env
