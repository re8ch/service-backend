from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
AUTHORITY = (
    ROOT
    / "clusters/re8ch/components/public-exposure/ledger-decisions-dns-authority.yaml"
)


def test_ledger_decisions_custom_domain_follows_the_healthy_service_origin():
    ingress = yaml.safe_load(AUTHORITY.read_text())

    assert ingress["kind"] == "Ingress"
    assert ingress["metadata"]["labels"] == {
        "networking.re8ch.com/dns-authority": "public-edge"
    }
    annotations = ingress["metadata"]["annotations"]
    assert annotations["external-dns.alpha.kubernetes.io/hostname"] == (
        "ledger-decisions.re8ch.com"
    )
    assert annotations["external-dns.alpha.kubernetes.io/target"] == (
        "ledger-decisions.service.re8ch.com"
    )
    assert annotations["external-dns.alpha.kubernetes.io/cloudflare-proxied"] == "false"
    assert ingress["spec"]["ingressClassName"] == "external-dns-only"

    resources = yaml.safe_load(
        (
            ROOT / "clusters/re8ch/domains/networking/source/kustomization.yaml"
        ).read_text()
    )["resources"]
    assert (
        "../../../components/public-exposure/ledger-decisions-dns-authority.yaml"
        in resources
    )
