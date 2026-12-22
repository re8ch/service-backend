import json
from pathlib import Path

import yaml

# LibYAML keeps SafeLoader constructors; pure Python remains a supported fallback.
YAML_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


ROOT = Path(__file__).resolve().parents[1]
DOMAINS = ROOT / "clusters/re8ch/domains"
AUTHORITY = ROOT / "operations/releases/runtime-authority.yaml"
DELIVERY_AUTHORITY = ROOT / "operations/delivery/authority.yaml"
FEDERATION_REGISTRATIONS = ROOT / "clusters/re8ch/flux-federation/registrations.yaml"
FEDERATION_CONTROLLERS = ROOT / "clusters/re8ch/flux-federation/controllers.yaml"
MAIN_DOMAINS = {"data-storage", "commerce-billing", "delivery-products", "operations-ui", "tenant-runtime"}


def load_all(path: Path) -> list[dict]:
    return [item for item in yaml.load_all(path.read_text(), Loader=YAML_SAFE_LOADER) if isinstance(item, dict)]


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
        "agent-runtime": {
            ("v1", "ConfigMap", "toolhive-system", "re8ch-approved-tool-catalog"),
        },
    }
    for domain, expected in required.items():
        assert expected <= object_identities(domain), domain

def test_postcheck_refines_lean():
    import itertools
    import shutil
    import subprocess
    import pytest
    from operations.delivery.postcheck import verdict

    if not shutil.which("lean"):
        pytest.skip("Lean toolchain not installed")
    result = subprocess.run(["lean", "+leanprover/lean4:v4.28.0", "--run",
                             str(ROOT / "operations/delivery/Postcheck.lean")],
                            check=True, capture_output=True, text=True)
    assert result.stdout.splitlines() == [
        verdict(*bits) for bits in itertools.product([False, True], repeat=4)]

