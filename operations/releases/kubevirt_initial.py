"""Fixed, sequential KubeVirt first-install inputs and live dependency checks."""
from __future__ import annotations

import json
from pathlib import Path

from unified_bundle import canonical, digest

FOUNDATION = "initial-kubevirt-foundation"
OPERATOR = "initial-kubevirt-operator"
PLACEMENT = "initial-kubevirt-placement"
DEPLOYMENT = "apps/Deployment/kubevirt/virt-operator"
SOURCE = "sha256:4ee7b7b66e4e5cf91dd8f3f1a1e9dd6fafedb952dac9bc02623d9dda89e99303"
DESTINATION = "sha256:1fe2157bb571f548b21c6e1b254b0fd93aeb9d909d7ccee5cdf0adba1ebb4a74"
REQUIRED = "requiredDuringSchedulingIgnoredDuringExecution"
INSTALL = "initial-kubevirt-install"
WINDOW = "audit://re8ch/service-backend/6065/kubevirt-initial-window"
PILOT = "re8ch.com.node-restriction.kubernetes.io/desktop-pilot"
PROFILES = {
    FOUNDATION: ("kubevirt-foundation.json", "tenant-infrastructure"),
    OPERATOR: ("kubevirt-operator.json", "kubevirt"),
    PLACEMENT: ("kubevirt-placement.json", "kubevirt"),
    INSTALL: ("kubevirt-install.json", "kubevirt"),
}
LOCKS = {
    FOUNDATION: "sha256:31b04a9f82d88dd3275cc3cb6bae45b47272436fe931d5cdf735b27b9dc3f051",
    OPERATOR: "sha256:7913b88ac38b32a7f0d7b66df257e898c4459c765f2a680e0c903f8497101d18",
    PLACEMENT: "sha256:ae6017ac1b3f804edc6af65dff0c7594d2e0aae253b033e0216bc3de3cbc5124",
    INSTALL: "sha256:d514451fab49f6fa41876c8f24340d7eef4ccd6745c070c53053078ba88e97ac",
}


def objects(profile):
    path = Path(__file__).with_name("platform-root-seed") / PROFILES[profile][0]
    docs = json.loads(path.read_bytes())
    if digest(canonical(docs)) != LOCKS[profile]:
        raise ValueError("KubeVirt seed differs from reviewed installation")
    return docs


def lifecycle(profile, spec):
    if profile in (FOUNDATION, OPERATOR):
        spec["authorization"]["allowClusterScoped"] = True
    lifecycle = spec["lifecycle"]
    lifecycle["manualRollbackKinds"] = sorted({d["kind"] for d in objects(profile)})
    if profile == FOUNDATION:
        lifecycle["stages"] = [
            {"name": "runtime", "kinds": ["Node"]},
            {"name": "crd-schema", "kinds": ["Namespace", "CustomResourceDefinition", "PriorityClass", "ConfigMap"]},
        ]
    if profile == OPERATOR:
        lifecycle["stages"] = [
            {"name": "cluster-rbac", "kinds": ["ServiceAccount", "Role", "ClusterRole", "ConfigMap"]},
            {"name": "runtime", "kinds": ["RoleBinding", "ClusterRoleBinding"]},
            {"name": "health-acceptance", "kinds": ["Deployment"]},
        ]
    if profile == INSTALL:
        lifecycle.update(healthTimeoutSeconds=900, healthChecks=[{
            "apiVersion": "kubevirt.io/v1", "kind": "KubeVirt", "name": "kubevirt",
            "namespace": "kubevirt", "jsonPointer": "/status/phase", "equals": "Deployed",
        }])


def inventory(executor, resource, *args):
    listing = json.loads(executor.command(["kubectl", "get", resource, *args, "-o", "json"]).stdout)
    if not isinstance(listing.get("items"), list) or listing.get("metadata", {}).get("continue"):
        raise ValueError("incomplete KubeVirt preflight inventory")
    return listing["items"]


def pilot_identity():
    node = objects(FOUNDATION)[-1]
    if node != {"apiVersion": "v1", "kind": "Node",
                "metadata": {"name": "r640", "labels": {PILOT: "enabled"}}}:
        raise ValueError("unexpected pilot node patch")
    return node


def pilot(executor, *, unbound=False):
    target = pilot_identity()["metadata"]["name"]
    nodes = inventory(executor, "nodes", "--show-managed-fields")
    candidates = [n for n in nodes if n["metadata"]["name"] == target]
    tagged = [n for n in nodes if PILOT in n["metadata"].get("labels", {})]
    if len(candidates) != 1 or tagged != ([] if unbound else candidates):
        raise ValueError("exactly one reviewed node and exclusive pilot label required")
    node, = candidates
    meta = node["metadata"]
    labels = meta["labels"]
    if (not meta.get("uid") or not meta.get("resourceVersion") or meta.get("deletionTimestamp")
            or node["spec"].get("unschedulable") or labels.get("kubernetes.io/hostname") != target
            or (not unbound and labels.get(PILOT) != "enabled") or labels.get("kubernetes.io/os") != "linux"
            or labels.get("kubernetes.io/arch") != "amd64"
            or not any(c["type"] == "Ready" and c["status"] == "True" for c in node["status"]["conditions"])):
        raise ValueError("desktop pilot is unavailable")
    owners = [f for f in meta.get("managedFields", []) if f["manager"] == "re8ch-release/platform-root-" + FOUNDATION]
    if unbound:
        if owners:
            raise ValueError("pilot field manager already in use")
    elif (len(owners) != 1 or owners[0]["operation"] != "Apply"
          or "f:" + PILOT not in owners[0]["fieldsV1"]["f:metadata"]["f:labels"]):
        raise ValueError("pilot label ownership differs")
    return meta


def reject_existing_authority(executor):
    # Kubernetes permits bindings that name a role or account before it exists.
    for resource, flags in (("clusterrolebindings", []), ("rolebindings", ["-A"])):
        for binding in inventory(executor, resource + ".rbac.authorization.k8s.io", *flags):
            namespace = binding["metadata"].get("namespace")
            role = binding["roleRef"]
            if role["name"] == "kubevirt-operator" and (role["kind"] == "ClusterRole" or namespace == "kubevirt"):
                raise ValueError("KubeVirt role already referenced")
            for s in binding.get("subjects", []):
                if ((s["kind"] == "ServiceAccount" and (s.get("namespace") or namespace) == "kubevirt")
                        or s["name"].startswith("system:serviceaccount:kubevirt:")
                        or s["name"] == "system:serviceaccounts:kubevirt"):
                    raise ValueError("KubeVirt service account already bound")


def affinity(deployment):
    return deployment["spec"]["template"]["spec"]["affinity"]["nodeAffinity"]


def placement_version(executor, uid, *, installed=False):
    live = json.loads(executor.command(["kubectl", "get", "deployment", "virt-operator",
                                        "-n", "kubevirt", "--show-managed-fields", "-o", "json"]).stdout)
    meta = live["metadata"]
    manager = "re8ch-release/platform-root-" + (PLACEMENT if installed else OPERATOR)
    owners = []
    for field in meta["managedFields"]:
        fields = field["fieldsV1"]
        for part in ("spec", "template", "spec", "affinity", "nodeAffinity"):
            fields = fields.get("f:" + part, {})
        if "f:" + REQUIRED in fields:
            owners.append((field["manager"], field["operation"]))
        if not installed and field["manager"] == "re8ch-release/platform-root-" + PLACEMENT:
            raise ValueError("placement field manager already in use")
    if (meta.get("uid") != uid or not uid or not meta.get("resourceVersion") or meta.get("deletionTimestamp")
            or digest(canonical(live["spec"])) != (DESTINATION if installed else SOURCE)
            or owners != [(manager, "Apply" if installed else "Update")]):
        raise ValueError("KubeVirt placement identity, spec or field ownership differs")
    return {"uid": uid, "resourceVersion": meta["resourceVersion"]}


def dependencies(executor, profile, ownership_ref, state_root, contract, readback):
    if ownership_ref != WINDOW:
        raise ValueError("exact KubeVirt installation window required")
    target = {"nodeUID": pilot(executor, unbound=profile == FOUNDATION)["uid"]}
    for prior in list(PROFILES)[:list(PROFILES).index(profile)]:
        receipt = json.loads((state_root / prior / "receipt.json").read_text())
        if (receipt["outcome"] != "applied" or receipt["profile"] != prior
                or receipt["contractDigest"] != digest(canonical(contract(prior)))
                or receipt["kubevirtDependencies"] != target or receipt["ownershipRef"] != WINDOW):
            raise ValueError("KubeVirt bootstrap dependency drift")
        uids = {i["object"]: i["uid"] for i in receipt["objects"]}
        if prior == OPERATOR:
            placement_version(executor, uids[DEPLOYMENT], installed=profile == INSTALL)
        if prior == PLACEMENT and uids[DEPLOYMENT] != target[OPERATOR][DEPLOYMENT]:
            raise ValueError("operator UID differs from its placement receipt")
        if prior == OPERATOR and profile == INSTALL:
            readback(executor, prior, expected_uids=uids, placement_successor=True)
        else:
            readback(executor, prior, expected_uids=uids)
        target[prior] = uids
    if profile != FOUNDATION:
        crd = next(o for o in objects(FOUNDATION) if o["kind"] == "CustomResourceDefinition")
        if not executor.healthy(crd)[0]:
            raise ValueError("KubeVirt custom resource definition is not established")
        if inventory(executor, "kubevirts.kubevirt.io", "-A"):
            raise ValueError("KubeVirt installation already present")
    if profile == OPERATOR:
        if inventory(executor, "pods", "-n", "kubevirt"):
            raise ValueError("unexpected pod in operator namespace")
        reject_existing_authority(executor)
    if profile == INSTALL:
        deployment = next(obj for obj in objects(OPERATOR) if obj["kind"] == "Deployment")
        if not executor.healthy(deployment)[0]:
            raise ValueError("KubeVirt operator unavailable")
    return target
