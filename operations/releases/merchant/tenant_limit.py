"""Bounded schema and quota transitions. No SSA adoption of legacy Helm fields."""
from copy import deepcopy
import hashlib
import json

SCHEMA, RAISE, UNDO, REVERT = ("initial-tenant-" + suffix for suffix in ("schema", "cap", "undo", "revert"))
LIMITS = {SCHEMA: (100, 200), RAISE: (20, 200), UNDO: (200, 20), REVERT: (200, 100)}
PROFILES = {name: ("tenant_limit.py", "tenant-infrastructure") for name in LIMITS}
TARGET = "tenancy.re8ch.com/Tenant/_/re8ch"
CRD = "apiextensions.k8s.io/CustomResourceDefinition/_/tenants.tenancy.re8ch.com"
EXISTING = {name: (CRD if name in (SCHEMA, REVERT) else TARGET, "limit_uid") for name in LIMITS}
UID = "a7432962-fd99-4168-ae1a-1269e86a5a10"
CRD_UID = "8f39e538-9f2c-4658-b956-a7be8db0671b"
BASE = "d622caacb211ba9cf07910f1e77aeeb15b30b268a615f477988d3c58ad363da5"
SCHEMA_BASE = "1b3e4f6f10c9fc51a2a7363d733c198aec549bd111f883148874fce879809851"
PATH = "/spec/namespacePolicy/maxNamespaces"
ROOT = "/spec/versions/0/schema/openAPIV3Schema"
MAXIMUM = ROOT + "/properties/spec/properties/namespacePolicy/properties/maxNamespaces/maximum"
VALIDATIONS = ROOT + "/x-kubernetes-validations"
RULE = [{"rule": "self.metadata.name == 're8ch' || self.spec.namespacePolicy.maxNamespaces <= 100",
         "message": "Only re8ch may exceed 100 namespaces"}]


def desired(profile):
    limit = LIMITS[profile][1]
    if profile in (SCHEMA, REVERT):
        root = {"properties": {"spec": {"properties": {"namespacePolicy": {
            "properties": {"maxNamespaces": {"maximum": limit}}}}}}}
        if profile == SCHEMA:
            root["x-kubernetes-validations"] = RULE
        return {"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
                "metadata": {"name": "tenants.tenancy.re8ch.com", "uid": CRD_UID},
                "spec": {"versions": [{"name": "v1alpha1", "schema": {"openAPIV3Schema": root}}]}}
    return {"apiVersion": "tenancy.re8ch.com/v1alpha1", "kind": "Tenant",
            "metadata": {"name": "re8ch", "uid": UID},
            "spec": {"namespacePolicy": {"maxNamespaces": limit}}}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def verify(obj, profile, limit):
    meta, spec = obj["metadata"], deepcopy(obj["spec"])
    expected = desired(profile)
    if (any(obj.get(key) != expected[key] for key in ("apiVersion", "kind"))
            or any(meta.get(key) != val for key, val in expected["metadata"].items())
            or meta.get("deletionTimestamp") or not meta.get("resourceVersion")):
        raise ValueError("quota target identity changed")
    if profile in (SCHEMA, REVERT):
        root = spec["versions"][0]["schema"]["openAPIV3Schema"]
        field = root["properties"]["spec"]["properties"]["namespacePolicy"]["properties"]["maxNamespaces"]
        if limit == 200 and root.pop("x-kubernetes-validations", None) != RULE:
            raise ValueError("other tenant limits are not protected")
        observed, field["maximum"] = field["maximum"], 100
        baseline = SCHEMA_BASE
    else:
        policy = spec["namespacePolicy"]
        observed, policy["maxNamespaces"] = policy["maxNamespaces"], 20
        baseline = BASE
    if observed != limit or fingerprint(spec) != baseline:
        raise ValueError("quota or complete reviewed spec changed")


def accepted(executor, profile):
    release = "platform-root-" + profile
    record = json.loads(executor.command(["kubectl", "get", "configmap", "ssa-state-" + release,
                                          "-n", PROFILES[profile][1], "-o", "json"]).stdout)
    data = record["data"]
    state = json.loads(data["accepted-state.json"])
    if (json.loads(data["initial-existing-objects.json"]) != {EXISTING[profile][0]: desired(profile)["metadata"]["uid"]}
            or state["clusterRef"] != "re8ch" or state["releaseId"] != release
            or not state["acceptedDigest"] or state["acceptedDigest"] != state["appliedDigest"]
            or state.get("blocked") or state.get("suspended")):
        raise ValueError("accepted quota predecessor required")


def source(executor, profile, window):
    if window != "audit://re8ch/service-backend/6113/" + profile:
        raise ValueError("exclusive tenant quota window required")
    if profile != SCHEMA:
        accepted(executor, RAISE if profile == UNDO else SCHEMA)
    records = json.loads(executor.command(["kubectl", "get", "tenantnamespaces.tenancy.re8ch.com",
                                           "-o", "json"]).stdout)
    names = {item["spec"]["namespaceName"] for item in records["items"]
             if item["spec"]["tenantRef"] == "re8ch" and item["spec"]["operation"] == "EnsurePresent"}
    if len(names) > 20:
        raise ValueError("more than twenty distinct allocations")
    tenant = json.loads(executor.command(["kubectl", "get", "tenants.tenancy.re8ch.com",
                                          "re8ch", "-o", "json"]).stdout)
    schema = json.loads(executor.command(["kubectl", "get", "customresourcedefinitions.apiextensions.k8s.io",
                                          "tenants.tenancy.re8ch.com", "-o", "json"]).stdout)
    verify(tenant, RAISE, 200 if profile == UNDO else 20)
    verify(schema, SCHEMA, 100 if profile == SCHEMA else 200)
    current = schema if profile in (SCHEMA, REVERT) else tenant
    return {key: current["metadata"][key] for key in ("uid", "resourceVersion")}


def patch(executor, profile, item, manager, force, dry_run):
    expected = desired(profile)
    if (manager != "re8ch-release/platform-root-" + profile or force
            or any(item.get(k) != expected[k] for k in ("apiVersion", "kind", "spec"))
            or any(item["metadata"].get(k) != v for k, v in expected["metadata"].items())):
        raise ValueError("unexpected quota patch scope")
    current = source(executor, profile, executor.limit_window)
    if current != executor.limit_source or executor.limit_uid != current["uid"]:
        raise ValueError("quota target changed after planning")
    before, after = LIMITS[profile]
    is_schema = profile in (SCHEMA, REVERT)
    path = MAXIMUM if is_schema else PATH
    ops = [{"op": "test", "path": "/metadata/uid", "value": current["uid"]},
           {"op": "test", "path": "/metadata/resourceVersion", "value": current["resourceVersion"]},
           {"op": "test", "path": path, "value": before},
           {"op": "replace", "path": path, "value": after}]
    if profile == SCHEMA:
        ops.append({"op": "add", "path": VALIDATIONS, "value": RULE})
    elif profile == REVERT:
        ops.extend([{"op": "test", "path": VALIDATIONS, "value": RULE},
                    {"op": "remove", "path": VALIDATIONS}])
    kind = "customresourcedefinitions.apiextensions.k8s.io" if is_schema else "tenants.tenancy.re8ch.com"
    args = ["kubectl", "patch", kind, expected["metadata"]["name"], "--type=json",
            "--field-manager=" + manager, "-p", json.dumps(ops), "-o", "json"]
    if dry_run:
        args.append("--dry-run=server")
    verify(json.loads(executor.command(args).stdout), profile, after)
