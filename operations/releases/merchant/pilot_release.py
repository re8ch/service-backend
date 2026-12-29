"""Pinned one-way transitions for the Agent 001 network and its rollback."""
from copy import deepcopy
import json

from . import pilot_network as network

INGRESS, ONLINE, OFFLINE, RETIRE = ("initial-pilot-" + phase for phase in ("ingress", "online", "offline", "retire"))
SEED = "initial-catalog-desktop-access"
PROFILES = {p: ("pilot_release.py", network.MERCHANT if p in (INGRESS, RETIRE) else network.DESKTOP)
            for p in (INGRESS, ONLINE, OFFLINE, RETIRE)}
ISOLATION = "cilium.io/CiliumNetworkPolicy/re8ch-desktop/catalog-desktop-isolation"
RECEIVER = "cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-relay-chrome-agent001"
EXISTING = {p: (RECEIVER if p == RETIRE else ISOLATION, "pilot_policy_uid") for p in (ONLINE, OFFLINE, RETIRE)}
POLICY_UID = "cf3ab8f3-1904-4522-ad62-d11de1ecc88c"
VM_UID = "979a89cd-8ff2-459e-bef1-2df54563a818"
IMAGE = "ghcr.io/8iops/merchant-relay@sha256:591ac37d5b6f068be9612313602820bdc8eb2ff533fbae3effbcfe24a76b27fd"


def policy(profile):
    receive, online = network.render(network._offline(), enable=True)
    if profile == ONLINE:
        return online
    if profile in (SEED, OFFLINE):
        return network.rollback(online)
    if profile not in (INGRESS, RETIRE):
        raise ValueError("unknown pilot phase")
    spec = receive["spec"]
    grant, = spec["ingress"]
    labels = grant["fromEndpoints"][0]["matchLabels"]
    # Existing same-tenant NetworkPolicy allows all tenant peers. Deny each
    # mismatch explicitly, scoped to the dedicated listener only.
    denied = []
    for key, value in labels.items():
        terms = [{"key": key, "operator": "NotIn", "values": [value]}]
        if key != network.NS:
            terms.append({"key": network.NS, "operator": "Exists"})
        denied.append({"fromEndpoints": [{"matchExpressions": terms}], "toPorts": deepcopy(grant["toPorts"])})
    spec["ingressDeny"] = denied
    if profile == RETIRE:
        del spec["ingress"]
        spec["ingressDeny"] = [{"fromEntities": ["all"], "toPorts": grant["toPorts"]}]
    return receive


def exact(obj, expected, *, valid=True):
    meta = obj["metadata"]
    if (obj.get("apiVersion") != expected["apiVersion"] or obj.get("kind") != expected["kind"]
            or any(meta.get(k) != v for k, v in expected["metadata"].items() if k in {"name", "namespace"})
            or meta.get("deletionTimestamp") or not meta.get("uid")
            or any(obj.get(k) != expected.get(k) for k in ("spec", "specs"))):
        raise ValueError("pilot policy differs from the exact reviewed rule")
    if valid and [c.get("status") for c in obj.get("status", {}).get("conditions", []) if c.get("type") == "Valid"] != ["True"]:
        raise ValueError("pilot policy is not valid")


def get(executor, ns, kind, name, *, fields=False):
    args = ["kubectl", "get", kind, name, "-n", ns, "-o", "json"]
    return json.loads(executor.command(args + (["--show-managed-fields"] if fields else [])).stdout)


def accepted(executor, phase, *, valid=True):
    expected = policy(phase)
    ns, name = (expected["metadata"][k] for k in ("namespace", "name"))
    obj = get(executor, ns, "ciliumnetworkpolicy", name, fields=True)
    exact(obj, expected, valid=valid)
    meta = obj["metadata"]
    release = "platform-root-" + phase
    state = json.loads(get(executor, ns, "configmap", "ssa-state-" + release)["data"]["accepted-state.json"])
    refs = [r.get("uid") for r in state["objectRefs"] if r.get("kind") == "CiliumNetworkPolicy"
            and r.get("name") == name and r.get("namespace") == ns and r.get("apiVersion") == "cilium.io/v2"]
    digest = state["acceptedDigest"]
    owner = "re8ch-release/platform-root-" + (SEED if ns == network.DESKTOP else INGRESS)
    fields = [f for f in meta["managedFields"] if not f.get("subresource")]
    if (not fields or any(f["manager"] != owner for f in fields)
            or refs != [meta["uid"]] or (ns == network.DESKTOP and meta["uid"] != POLICY_UID)
            or not digest or state["appliedDigest"] != digest or state["releaseId"] != release
            or state["clusterRef"] != "re8ch" or state.get("blocked") or state.get("suspended")
            or meta["annotations"]["delivery.re8ch.com/release-id"] != release
            or meta["annotations"]["delivery.re8ch.com/artifact-digest"] != digest):
        raise ValueError("pilot policy ownership or receipt drift")
    return {k: meta[k] for k in ("uid", "resourceVersion")}


def halted(executor):
    vm = get(executor, network.DESKTOP, "virtualmachine", network.VM)
    guest = vm["spec"]["template"]["spec"]
    devices = guest["domain"]["devices"]
    if (vm["metadata"]["uid"] != VM_UID or vm["metadata"].get("deletionTimestamp")
            or vm["spec"]["runStrategy"] != "Halted" or vm["status"].get("printableStatus") != "Stopped"
            or devices.get("autoattachPodInterface") is not False or devices.get("interfaces") or guest.get("networks")
            or executor.command(["kubectl", "get", "virtualmachineinstances", "-n", network.DESKTOP, "-o", "name"]).stdout.strip()):
        raise ValueError("halt and detach the fixed pilot before changing network policy")


def relay(executor):
    ns = network.MERCHANT
    service = get(executor, ns, "service", "merchant-relay")
    deployment = get(executor, ns, "deployment", "merchant-relay")
    container, = deployment["spec"]["template"]["spec"]["containers"]
    ports = [p for p in service["spec"]["ports"] if p["port"] == 18086 or p["targetPort"] == 18086]
    if (service["metadata"]["uid"] != "14d4049a-bb83-4840-9bda-c82fb7d06b62"
            or deployment["metadata"]["uid"] != "2e765e99-b598-4f30-8224-6bfa3223f669"
            or service["spec"]["type"] != "ClusterIP" or service["spec"]["selector"] != {"app": "merchant-relay"}
            or ports != [{"name": "chrome-a", "port": 18086, "targetPort": 18086, "protocol": "TCP"}]
            or deployment["status"]["observedGeneration"] != deployment["metadata"]["generation"]
            or deployment["status"].get("readyReplicas") != 1 or deployment["status"].get("updatedReplicas") != 1
            or container.get("image") != IMAGE or container.get("env") != [{"name": "MERCHANT_CHROME_PILOT", "value": "agent001"}]):
        raise ValueError("pilot relay port, identity or image mismatch")
    pods = json.loads(executor.command(["kubectl", "get", "pods", "-n", ns, "-l", "app=merchant-relay", "-o", "json"]).stdout)
    pod, = pods["items"]
    status, = pod["status"]["containerStatuses"]
    if not status["ready"] or pod["spec"]["containers"][0]["image"] != IMAGE or pod["metadata"].get("deletionTimestamp"):
        raise ValueError("pilot relay is not exclusively ready")
    slices = json.loads(executor.command(["kubectl", "get", "endpointslices", "-n", ns, "-l",
                                          "kubernetes.io/service-name=merchant-relay", "-o", "json"]).stdout)
    endpoint_slice, = slices["items"]
    endpoint, = endpoint_slice["endpoints"]
    owner, = endpoint_slice["metadata"]["ownerReferences"]
    if (owner["uid"] != service["metadata"]["uid"] or endpoint["targetRef"]["uid"] != pod["metadata"]["uid"]
            or endpoint.get("conditions", {}).get("ready") is not True
            or endpoint["addresses"] != [pod["status"]["podIP"]]
            or {"name": "chrome-a", "port": 18086, "protocol": "TCP"} not in endpoint_slice["ports"]):
        raise ValueError("pilot Service does not resolve to the verified relay")


def preflight(executor, profile, window):
    if window != "audit://re8ch/service-backend/6101/" + profile + "-window":
        raise ValueError("pilot network window mismatch")
    if profile == INGRESS:
        return accepted(executor, SEED)
    halted(executor)
    if profile == ONLINE:
        relay(executor)
        accepted(executor, INGRESS)
        policies = json.loads(executor.command(["kubectl", "get", "cnp", "-n", network.DESKTOP, "-o", "json"]).stdout)
        if [p["metadata"]["uid"] for p in policies["items"]] != [POLICY_UID]:
            raise ValueError("additional pilot policies detected")
        netpol = json.loads(executor.command(["kubectl", "get", "networkpolicies", "-n", network.DESKTOP, "-o", "json"]).stdout)
        if any(n["spec"].get("egress") for n in netpol["items"]):
            raise ValueError("additional desktop egress grants detected")
        return accepted(executor, SEED)
    if profile == OFFLINE:
        return accepted(executor, ONLINE, valid=False)
    if profile == RETIRE:
        accepted(executor, OFFLINE)
        return accepted(executor, INGRESS, valid=False)
    raise ValueError("unknown pilot phase")


def manager(profile):
    return "re8ch-release/platform-root-" + (INGRESS if profile == RETIRE else SEED)


def guard_patch(executor, profile, item, field_manager, force_objects):
    expected = policy(profile)
    if (field_manager != manager(profile) or set(force_objects or ()) != {EXISTING[profile][0]}
            or any(item.get(k) != expected.get(k) for k in ("spec", "specs"))):
        raise ValueError("pilot network migration scope mismatch")
    current = preflight(executor, profile, executor.pilot_window)
    if current != executor.pilot_source or current["uid"] != executor.pilot_policy_uid:
        raise ValueError("pilot network source changed after preview")
    item["metadata"].update(current)
    # Explicitly clear the previous representation. Prove the API server
    # removed it before allowing the shared executor to commit the patch.
    if profile == ONLINE:
        item["spec"] = None
    elif profile == OFFLINE:
        item["specs"] = None
    elif profile == RETIRE:
        item["spec"]["ingress"] = None
    preview = executor.command(["kubectl", "apply", "--server-side", "--field-manager=" + field_manager,
                                "--force-conflicts", "--dry-run=server", "-f", "-", "-o", "json"], json.dumps(item))
    observed = json.loads(preview.stdout)
    exact(observed, expected, valid=False)
    if observed["metadata"]["uid"] != current["uid"]:
        raise ValueError("pilot policy changed during server preview")
