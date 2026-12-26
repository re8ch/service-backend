"""Compare the staging inventory with a reviewed supplier release contract.

Static admission evidence only. Never applies a release or reads Secret values.
"""
from pathlib import Path
import re
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parent
AUTHORITY = ROOT.parents[1] / "delivery/authority.yaml"


def render():
    return list(yaml.safe_load_all(subprocess.check_output(["kustomize", "build", str(ROOT)])))


def blockers(docs, contract):
    authority = yaml.safe_load(AUTHORITY.read_text())["spec"]
    domain = authority["domains"]["identity-access"]
    repo = domain["repository"].removeprefix("https://github.com/")
    spec = contract["spec"]
    auth = spec["authorization"]
    provenance = spec["provenance"]
    errors = []
    if (authority["writer"] != "bounded-cloud-ssa" or
            contract["kind"] != "ReleaseContract" or
            spec["authorityDomain"] != "identity-access" or
            spec["target"] != {"cluster": "re8ch", "namespace": "payments"} or
            spec["source"]["repository"] != repo or
            provenance["repository"] != repo or
            any(provenance[key] != domain[key] for key in ("workflow", "ref", "environment")) or
            auth.get("allowClusterScoped") is not False):
        errors.append("unexpected supplier, workflow, scope or target")
    names, resources, images = set(), set(), set()
    for doc in docs:
        kind = doc["kind"]
        group = doc["apiVersion"].partition("/")[0] if "/" in doc["apiVersion"] else "core"
        names.add(doc["metadata"]["name"])
        resources.add(f"{group}/{kind}")
        if doc["metadata"]["namespace"] != "payments":
            errors.append("unexpected namespace")
        if kind in ("Deployment", "CronJob"):
            workload = doc["spec"] if kind == "Deployment" else doc["spec"]["jobTemplate"]["spec"]
            pod = workload["template"]["spec"]
            images.update(c["image"] for c in pod.get("initContainers", []) + pod["containers"])
    for label, wanted in (("resources", resources), ("objectNames", names)):
        actual = set(auth[label])
        if wanted - actual:
            errors.append(f"missing {label}: {', '.join(sorted(wanted - actual))}")
        if actual - wanted:
            errors.append(f"broader {label} than the isolated sandbox")
    if len(images) != 1 or not re.fullmatch(r"ghcr\.io/re8ch/nile@sha256:[0-9a-f]{64}", next(iter(images))):
        errors.append("one immutable Nile digest required across all containers")
    return errors


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 preflight.py <supplier-ReleaseContract.yaml>")
    problems = blockers(render(), yaml.safe_load(Path(sys.argv[1]).read_text()))
    if problems:
        raise SystemExit("\n".join(problems))
    print("Static scope matches. Verify signed inventory, exact RBAC and runtime independently.")
