"""Offline review of KubeVirt bootstrap inputs. This grants no delivery authority."""

import argparse
import json
import re
from pathlib import Path

import yaml

import kubevirt_initial as initial

from unified_bundle import YAML_SAFE_LOADER, assert_pinned_images, canonical, digest, object_identity

LOCK = json.loads(Path(__file__).with_name("kubevirt.lock.json").read_text())
# An operator may place workloads here only after independent platform review.
SELECTOR = {"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64",
            "re8ch.com.node-restriction.kubernetes.io/desktop-pilot": "enabled"}


def read_assets(directory):
    documents = []
    for name in ("kubevirt-operator.yaml", "kubevirt-cr.yaml"):
        raw = (directory / name).read_bytes()
        if digest(raw) != LOCK["assets"][name]:
            raise ValueError(f"unreviewed KubeVirt asset: {name}")
        documents.extend(obj for obj in yaml.load_all(raw, Loader=YAML_SAFE_LOADER) if obj)
    if [object_identity(obj) for obj in documents] != LOCK["inventory"]:
        raise ValueError("KubeVirt inventory differs from reviewed order")
    return documents


def constrain(deployment, installation):
    images = LOCK["images"]
    for image in images.values():
        if not re.fullmatch(r"quay\.io/kubevirt/[a-z-]+@sha256:[0-9a-f]{64}", image):
            raise ValueError("unexpected KubeVirt image")
    pod = deployment["spec"]["template"]["spec"]
    pod["nodeSelector"] = SELECTOR.copy()
    deployment["spec"]["replicas"] = 1
    operator, = pod["containers"]
    operator["image"] = images["VIRT_OPERATOR_IMAGE"]
    operator["env"] = [e for e in operator["env"] if e["name"] not in images]
    operator["env"].extend({"name": key, "value": value} for key, value in sorted(images.items()))
    spec = installation["spec"]
    spec["uninstallStrategy"] = "BlockUninstallIfWorkloadsExist"
    for group in ("infra", "workloads", "synchronizationPlacement"):
        spec[group] = {"nodePlacement": {"nodeSelector": SELECTOR.copy()}}
    spec["infra"]["replicas"] = 1
    spec["configuration"]["developerConfiguration"].update(
        useEmulation=False, nodeSelectors=SELECTOR.copy()
    )


def review(directory):
    docs = read_assets(directory)
    constrain(docs[-2], docs[-1])
    # Omit the unbound role that aggregates KubeVirt management into admin.
    if docs[3]["metadata"]["name"] != "kubevirt.io:operator":
        raise ValueError("unexpected KubeVirt aggregation role")
    del docs[3]
    docs[2]["preemptionPolicy"] = "Never"
    docs.insert(3, initial.pilot_identity())
    # The API omits the empty upstream defaults on readback.
    spec = docs[-1]["spec"]
    for field in ("certificateRotateStrategy", "workloadUpdateStrategy", "customizeComponents"):
        if spec.pop(field) != {}:
            raise ValueError("KubeVirt defaults changed")
    if spec["configuration"]["developerConfiguration"].pop("featureGates") != []:
        raise ValueError("unexpected feature gates")
    assert_pinned_images(docs)
    if docs != [d for profile in (initial.FOUNDATION, initial.OPERATOR, initial.INSTALL) for d in initial.objects(profile)]:
        raise ValueError("KubeVirt delivery differs from upstream and reviewed overlay")
    # Placement restricts scheduling only. Never infer RBAC isolation from it.
    cluster_roles = {object_identity(doc): doc["rules"] for doc in docs
                     if doc["kind"] == "ClusterRole"}
    return {"version": LOCK["version"], "inventory": list(map(object_identity, docs)),
            "candidateDigest": digest(canonical(docs)), "clusterRoleRules": cluster_roles}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory containing the two locked release assets")
    print(json.dumps(review(parser.parse_args().directory), indent=2))
