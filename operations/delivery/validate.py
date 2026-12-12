#!/usr/bin/env python3
"""Validate the steady-state delivery authority."""

import json
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
AUTHORITY = ROOT / "operations/delivery/authority.yaml"
YAML_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def main() -> None:
    authority = yaml.load(AUTHORITY.read_text(), Loader=YAML_SAFE_LOADER)
    spec = authority["spec"]
    assert authority["kind"] == "DeliveryAuthority"
    assert spec["writer"] == "bounded-cloud-ssa"
    assert spec["runtimeAuthority"] == "kubernetes"
    assert spec["objectOwnership"] == "single-active-writer"
    assert spec["supplierConsumersRef"] == "contracts/supplier-consumers/registry.json"
    suppliers = json.loads((ROOT / spec["supplierConsumersRef"]).read_text())["suppliers"]
    assert set(spec["domains"]) == {
        "agent-runtime",
        "identity-access",
        "networking",
        "observability-metering",
        "storage",
    }
    repositories = set()
    environments = set()
    for name, domain in spec["domains"].items():
        fields = {"repository", "ref", "workflow", "environment"}
        if name == "networking":
            fields.add("productOwnership")
        if name in {"agent-runtime", "identity-access", "storage"}:
            fields.add("supplier")
            assert domain["supplier"] in suppliers, name
            supplier = suppliers[domain["supplier"]]
            assert supplier["domain"] == name, name
            # A planned migration destination never becomes current authority.
            assert domain["repository"] == "https://github.com/" + supplier["repository"], name
        if name == "storage":
            fields.update({"customer","resourceClass","tenantRequired","platformWrites","fallback",
                           "serviceScope","preserveLegacyFieldManagers","reconcileRepository","reconcileWorkflow","customerDomainReplay"})
            assert domain['customer']=='re8ch' and domain['tenantRequired'] is False
            assert domain['platformWrites']=='deny' and domain['fallback']=='forbidden'
            assert domain['customerDomainReplay']=='deny'
            assert domain['reconcileRepository']=='strata-silica/storage-gitops'
            assert domain['reconcileWorkflow']=='.github/workflows/customer-reconcile.yml'
        assert set(domain) == fields, name
        if name == "networking":
            product = domain["productOwnership"]
            assert product["writer"] == "pillars-installer"
            assert product["repository"] == domain["repository"]
            assert product["release"] == "installer-v0.1.0-candidate.1"
            assert product["sourceCommit"] == "503142c1329a46ac783134026a068fc803214219"
            assert product["manifestSHA256"] == "23fd9369e683776dbd65afb4f46e8bdc19adc3e3b8a7056e7243113d17112309"
            assert product["scope"] == {"installationAnnotation": "infra.pillars.io/installation", "fieldManagers": ["pillars-installer"]}
            assert product["platformWrites"] == "deny" and product["fallback"] == "forbidden"
            assert product["legacyAcceptedObjects"] == "bounded-cloud-ssa-until-explicit-migration"
        assert domain["repository"].startswith("https://github.com/")
        assert domain["ref"] == "refs/heads/main"
        assert domain["workflow"] == (".github/workflows/ceph-static-release.yml" if name == "storage" else ".github/workflows/static-release.yml")
        assert domain["repository"] not in repositories
        assert domain["environment"] not in environments
        repositories.add(domain["repository"])
        environments.add(domain["environment"])
    print("validated steady-state delivery authority")


if __name__ == "__main__":
    main()
