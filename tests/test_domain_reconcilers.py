import json
from pathlib import Path

import yaml

# LibYAML keeps SafeLoader constructors; pure Python remains a supported fallback.
YAML_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


ROOT = Path(__file__).resolve().parents[1]
DOMAINS = ROOT / "clusters/re8ch/domains"
RECONCILERS = ROOT / "clusters/re8ch/flux-system/domain-reconcilers.yaml"
AUTHORITY = ROOT / "operations/releases/runtime-authority.yaml"
DELIVERY_AUTHORITY = ROOT / "operations/delivery/authority.yaml"
FEDERATION_REGISTRATIONS = ROOT / "clusters/re8ch/flux-federation/registrations.yaml"
FEDERATION_CONTROLLERS = ROOT / "clusters/re8ch/flux-federation/controllers.yaml"
MAIN_DOMAINS = {"data-storage", "commerce-billing", "delivery-products", "operations-ui", "tenant-runtime"}


def load_all(path: Path) -> list[dict]:
    return [item for item in yaml.load_all(path.read_text(), Loader=YAML_SAFE_LOADER) if isinstance(item, dict)]


def test_every_domain_has_one_desired_state_reconciler():
    domain_names = sorted(path.name for path in DOMAINS.iterdir() if path.is_dir() and path.name != "main-legacy")
    reconcilers = load_all(RECONCILERS)
    transition = {item["metadata"]["name"].removeprefix("reconcile-main-legacy-"): item
                  for item in reconcilers if item["metadata"]["name"].startswith("reconcile-main-legacy-")}
    legacy = {item["metadata"]["name"].removeprefix("reconcile-"): item for item in reconcilers
              if not item["metadata"]["name"].startswith("reconcile-main-legacy")}
    delivery = yaml.load(DELIVERY_AUTHORITY.read_text(), Loader=YAML_SAFE_LOADER)["spec"]

    transitioned = {
        domain for domain, item in transition.items()
        if item["spec"]["suspend"] is False
    }
    # Storage is an independent supplier product, not another customer Flux domain.
    assert set(legacy) | transitioned | (set(delivery["domains"]) - {"storage"}) == set(domain_names)
    assert MAIN_DOMAINS <= transitioned
    assert MAIN_DOMAINS.isdisjoint(legacy)
    for domain, item in legacy.items():
        spec = item["spec"]
        assert spec["path"] == f"./clusters/re8ch/domains/{domain}"
        assert spec["sourceRef"] == {"kind": "GitRepository", "name": "service-backend"}
        if domain in transition and transition[domain]["spec"]["suspend"] is False:
            assert spec["suspend"] is True and spec["prune"] is False
        else:
            assert spec.get("suspend", False) is False and spec["prune"] is True
        assert spec["wait"] is False
        assert "dependsOn" not in spec
    assert delivery["writer"] == "bounded-cloud-ssa"
    assert delivery["objectOwnership"] == "single-active-writer"
    for domain in delivery["domains"]:
        assert domain not in legacy


def test_domain_bundles_are_local_and_secrets_have_one_owner():
    secret_owners: dict[str, str] = {}
    object_owners: dict[tuple[str, str, str, str], str] = {}
    for domain in sorted(DOMAINS.iterdir()):
        if not domain.is_dir():
            continue
        if domain.name == "main-legacy":
            continue  # generated transition mirror is covered by test_main_domain_ssa.py
        runtime = yaml.load((domain / "kustomization.yaml").read_text(), Loader=YAML_SAFE_LOADER)
        assert runtime["resources"] == ["resources.yaml"]
        assert (domain / "resources.yaml").is_file()
        for item in load_all(domain / "resources.yaml"):
            metadata = item.get("metadata", {})
            identity = (
                item.get("apiVersion", ""), item.get("kind", ""),
                metadata.get("namespace", ""), metadata.get("name", ""),
            )
            assert identity not in object_owners, (
                f"object {identity} belongs to both {object_owners.get(identity)} and {domain.name}"
            )
            object_owners[identity] = domain.name

        source = yaml.load((domain / "source/kustomization.yaml").read_text(), Loader=YAML_SAFE_LOADER)
        for resource in source.get("resources", []):
            if not resource.endswith(".sops.yaml"):
                continue
            assert resource not in secret_owners, (
                f"encrypted secret {resource} belongs to both {secret_owners[resource]} and {domain.name}"
            )
            secret_owners[resource] = domain.name

    assert secret_owners, "domain secret ownership inventory must not be empty"
    assert len(object_owners) > 1000, "domain inventory unexpectedly incomplete"


def test_root_reconcile_stays_non_pruning_during_ownership_handoff():
    sync = load_all(ROOT / "clusters/re8ch/flux-system/gotk-sync.yaml")
    root = next(item for item in sync if item.get("kind") == "Kustomization")
    assert root["metadata"]["name"] == "service-backend"
    assert root["spec"]["prune"] is False


def test_identity_controller_can_bind_shared_mailbox_role():
    identity_role = next(
        item for item in load_all(FEDERATION_CONTROLLERS)
        if item.get("kind") == "ClusterRole"
        and item["metadata"]["name"] == "flux-identity-access-namespaced"
    )
    bind_rule = next(
        rule for rule in identity_role["rules"]
        if rule.get("apiGroups") == ["rbac.authorization.k8s.io"]
        and rule.get("resources") == ["roles"]
        and "bind" in rule.get("verbs", [])
    )
    assert "mailbox-provisioner" in bind_rule["resourceNames"]


def test_network_controller_has_only_referencegrant_authority_in_default():
    documents = load_all(FEDERATION_CONTROLLERS)
    role = next(
        item for item in documents
        if item.get("kind") == "Role"
        and item["metadata"].get("namespace") == "default"
        and item["metadata"]["name"] == "flux-networking-referencegrants"
    )
    assert role["rules"] == [{
        "apiGroups": ["gateway.networking.k8s.io"],
        "resources": ["referencegrants"],
        "verbs": ["get", "list", "watch", "create", "update", "patch", "delete"],
    }]
    binding = next(
        item for item in documents
        if item.get("kind") == "RoleBinding"
        and item["metadata"].get("namespace") == "default"
        and item["metadata"]["name"] == "flux-networking-referencegrants"
    )
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "Role",
        "name": "flux-networking-referencegrants",
    }
    assert {subject["name"] for subject in binding["subjects"]} == {
        "helm-controller", "kustomize-controller",
    }
    cluster_role = next(
        item for item in documents
        if item.get("kind") == "ClusterRole"
        and item["metadata"]["name"] == "flux-networking-namespaced"
    )
    gateway_rule = next(
        rule for rule in cluster_role["rules"]
        if rule.get("apiGroups") == ["gateway.networking.k8s.io"]
    )
    assert "tcproutes" in gateway_rule["resources"]


def test_external_fast_changing_products_target_product_runtime():
    policy = yaml.load(AUTHORITY.read_text(), Loader=YAML_SAFE_LOADER)
    assert policy["selectionPolicy"]["externalAndFastChanging"] == "product-runtime"
    authorities = policy["authorities"]
    assert set(authorities) == {"commerce-billing", "identity", "connectool"}
    for name, authority in authorities.items():
        assert authority["externalUsers"] is True, name
        assert authority["changeCadence"] == "high", name
        assert authority["targetAuthority"] == "product-runtime", name
        assert authority["cutoverGate"] == "authenticated product release publisher", name
        assert authority["productRepositories"], name
        assert authority["productOwned"], name
        assert authority["fluxOwned"], name


def test_flux_handoff_is_fail_closed_until_publisher_exists():
    policy = yaml.load(AUTHORITY.read_text(), Loader=YAML_SAFE_LOADER)
    for name, authority in policy["authorities"].items():
        if authority["currentAuthority"] in {"flux", "split"}:
            assert authority["migrationPhase"] in {"publisher-required", "business-api-live"}, name
            assert authority["cutoverGate"] == "authenticated product release publisher", name
        elif authority["currentAuthority"] == "control-plane-direct":
            assert authority["migrationPhase"] == "flux-detached", name
            assert authority["cutoverGate"] == "authenticated product release publisher", name
        else:
            assert authority["currentAuthority"] == "product-runtime", name
            assert authority["migrationPhase"] == "complete", name


def object_identities(domain: str) -> set[tuple[str, str, str, str]]:
    return {
        (
            item.get("apiVersion", ""),
            item.get("kind", ""),
            item.get("metadata", {}).get("namespace", ""),
            item.get("metadata", {}).get("name", ""),
        )
        for item in load_all(DOMAINS / domain / "resources.yaml")
    }


def test_unowned_runtime_objects_are_absent_from_domain_bundles():
    excluded = {
        "commerce-billing": {
            ("batch/v1", "CronJob", "payments", "commerce-wechat-reconcile"),
            ("v1", "ConfigMap", "payments", "nuclio-payment-registry-api"),
        },
        "identity-access": {
            ("policy/v1", "PodDisruptionBudget", "auth", "re8ch-auth-gateway"),
            ("apps/v1", "Deployment", "auth", "re8ch-user-center"),
        },
        "agent-runtime": {
            ("source.toolkit.fluxcd.io/v1", "OCIRepository", "flux-system", "connectool"),
            ("helm.toolkit.fluxcd.io/v2", "HelmRelease", "flux-system", "connectool"),
        },
    }
    for domain, forbidden in excluded.items():
        assert object_identities(domain).isdisjoint(forbidden), domain


def test_supplier_edges_stay_out_of_customer_replay():
    authority = json.loads((ROOT / "operations/releases/supplier-product-authority.json").read_text())
    assert authority["owner"] == "biziops/identity-gitops"
    assert authority["runtimeActivation"] == "successor-runtime-accepted-independently"
    assert "identity-access" in authority["retiredAuthorityDomains"]
    assert {"main-commerce-billing-payments", "auth-gateway-runtime", "user-hub-runtime"} <= set(
        authority["retiredReleaseIds"]
    )
    transferred = {
        "commerce-billing": {
            ("v1", "Service", "payments", "commerce-api"),
            ("gateway.networking.k8s.io/v1", "HTTPRoute", "payments", "commerce-public-api"),
            ("v1", "Service", "payments", "nuclio-payment-registry-api"),
        },
        "identity-access": {
            ("v1", "Service", "auth", "re8ch-auth-gateway"),
            ("v1", "Service", "auth", "re8ch-user-center"),
            ("gateway.networking.k8s.io/v1", "HTTPRoute", "auth", "re8ch-user-center"),
        },
    }
    for domain, edges in transferred.items():
        assert edges.isdisjoint(object_identities(domain)), domain


def test_flux_keeps_customer_edges_after_supplier_handoff():
    required = {
        "commerce-billing": {
            ("v1", "Service", "payments", "re8ch-catalog"),
            ("gateway.networking.k8s.io/v1", "HTTPRoute", "payments", "re8ch-catalog-db-ro"),
            ("gateway.networking.k8s.io/v1", "HTTPRoute", "payments", "re8ch-catalog-db-rw"),
        },
        "identity-access": {
            ("v1", "Service", "agent-gateway", "agent-gateway"),
            ("gateway.networking.k8s.io/v1", "HTTPRoute", "agent-gateway", "agent-gateway"),
        },
        "agent-runtime": {
            ("v1", "ConfigMap", "toolhive-system", "re8ch-approved-tool-catalog"),
        },
    }
    for domain, expected in required.items():
        assert expected <= object_identities(domain), domain


def test_public_sources_preserve_verification_and_supported_transport():
    expected = {"flux-agent-system": "8iops/agent-gitops", "flux-identity-system": "re8ch/identity-gitops", "flux-network-system": "pillars-infra/network-gitops"}
    sources = {d["metadata"]["namespace"]: d["spec"] for d in load_all(FEDERATION_REGISTRATIONS) if d.get("kind") == "GitRepository"}
    for namespace, repository in expected.items():
        spec = sources[namespace]
        if namespace == "flux-network-system":
            assert spec["url"] == "https://github.com/" + repository
            assert "secretRef" not in spec
        else:
            assert spec["url"] == "ssh://git@ssh.github.com:443/" + repository + ".git"
            assert spec["secretRef"]["name"] in {"agent-github-ssh", "identity-github-ssh"}
        assert spec["verify"] == {"mode": "HEAD", "secretRef": {"name": "git-verification-keys"}}
