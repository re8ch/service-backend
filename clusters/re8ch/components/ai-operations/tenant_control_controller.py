#!/usr/bin/env python3
"""Tenant identity resolver and CRD status controller.

Kubernetes CRDs are authoritative. A selected tenant is verified against active
bindings; the OIDC subject is never returned. Runtime callers send its SHA-256
hash over a cluster-internal authenticated channel.
"""

import calendar
import copy
import hashlib
import hmac
import importlib.util
import json
import os
import ssl
import socket
import sys
import threading
import time
import uuid
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re8ch_observability as observation

try:
    from tenant_claim_contracts import ContractError, normalize_stored_claim, plan, validate_update
    from tenant_claims import binding_status, render_resources, resource_name
except ModuleNotFoundError:  # repository-local unit tests; the image uses /app modules
    component_dir = Path(__file__).resolve().parent
    sys.path.insert(0, str(component_dir))
    from tenant_claims import binding_status, render_resources, resource_name
    contract_path = Path(__file__).resolve().parents[4] / "operations/tenant-broker/contracts.py"
    contract_spec = importlib.util.spec_from_file_location("tenant_claim_contracts", contract_path)
    contract_module = importlib.util.module_from_spec(contract_spec)
    contract_spec.loader.exec_module(contract_module)
    ContractError, normalize_stored_claim, plan, validate_update = contract_module.ContractError, contract_module.normalize_stored_claim, contract_module.plan, contract_module.validate_update

GROUP = "tenancy.re8ch.com"
VERSION = "v1alpha1"
PORT = int(os.getenv("LISTEN_PORT", "19447"))
NAMESPACE = os.getenv("POD_NAMESPACE", "tenant-infrastructure")
IDENTITY = os.getenv("POD_NAME", socket.gethostname())
LEASE_NAME = "tenant-control-controller"
IMAGE_POLICY_URL = os.getenv("IMAGE_POLICY_URL", "").rstrip("/")
IMAGE_POLICY_TOKEN = os.getenv("IMAGE_POLICY_TOKEN", os.getenv("HARBOR_SUPPLY_CHAIN_TOKEN", ""))
CLAIM_SERVICE_TOKEN = os.getenv("TENANT_CLAIM_SERVICE_TOKEN", "")
IDENTITY_REST_URL = os.getenv("IDENTITY_REST_URL", "http://supabase-identity-rest.supabase-identity.svc:3000").rstrip("/")
ALLOWED_CALLERS = {"admin", "tenant"}
CLAIM_MUTATION_LOCK = threading.Lock()
INVOCATION_ISSUER = None
LOG = logging.getLogger("tenant-control-controller")
RESERVED_NAMESPACES = {"default", "kube-system", "kube-public", "kube-node-lease", "flux-system", "tenant-infrastructure", "toolhive-system"}
TENANT_NAME_RE = re.compile(r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$")
PERSONAL_RUNTIME_CLASS = "personal-standard"
DEFAULT_MAX_PUBLIC_ENDPOINTS = 5
MAX_PUBLIC_ENDPOINTS_CEILING = 50
PERSONAL_OWNER_RE = re.compile(r"^personal-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
PERSONAL_NAMESPACE_DECLARED = set()
TENANT_SNAPSHOT_MAX_AGE_SECONDS = 30.0
TENANT_SNAPSHOT_REFRESH_SECONDS = 5.0
TENANT_SNAPSHOT_LOCK = threading.Lock()
TENANT_SNAPSHOT = {}
TENANT_SNAPSHOT_REFRESHED_AT = 0.0


class TenantAuthorityUnavailable(RuntimeError):
    pass


class Kubernetes:
    def __init__(self):
        host = os.environ["KUBERNETES_SERVICE_HOST"]
        port = os.getenv("KUBERNETES_SERVICE_PORT_HTTPS", "443")
        self.base = f"https://{host}:{port}"
        self.token = open("/var/run/secrets/kubernetes.io/serviceaccount/token").read().strip()
        self.ssl = ssl.create_default_context(cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")

    @observation.observed_phase("tenant.kubernetes", service="tenant-control")
    def request(self, method, path, body=None, content_type="application/json"):
        payload = json.dumps(body).encode() if body is not None else None
        accept = "application/jwk-set+json" if path == "/openid/v1/jwks" else "application/json"
        last_error = None
        for attempt in range(3):
            req = urllib.request.Request(
                self.base + path, data=payload, method=method,
                headers={"Authorization": f"Bearer {self.token}", "Accept": accept, "Content-Type": content_type},
            )
            req.headers.update(observation.headers())
            try:
                with urllib.request.urlopen(req, context=self.ssl, timeout=10) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                if method != "GET" or exc.code != 429 or attempt == 2:
                    raise
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    delay = float(retry_after) if retry_after is not None else 0.5 * (2 ** attempt)
                except ValueError:
                    delay = 0.5 * (2 ** attempt)
                time.sleep(min(5.0, max(0.0, delay)))
            except (TimeoutError, urllib.error.URLError, ConnectionError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.25 * (2 ** attempt))
        raise RuntimeError("Kubernetes API remained unavailable after retries") from last_error

    def list(self, plural, namespace=None, api=f"apis/{GROUP}/{VERSION}"):
        prefix = f"/{api}"
        path = f"{prefix}/namespaces/{namespace}/{plural}" if namespace else f"{prefix}/{plural}"
        return self.request("GET", path).get("items", [])

    def get(self, plural, name, namespace=None, api=f"apis/{GROUP}/{VERSION}"):
        prefix = f"/{api}"
        path = f"{prefix}/namespaces/{namespace}/{plural}/{name}" if namespace else f"{prefix}/{plural}/{name}"
        return self.request("GET", path)

    def create(self, plural, body, namespace=None, api=f"apis/{GROUP}/{VERSION}"):
        prefix = f"/{api}"
        path = f"{prefix}/namespaces/{namespace}/{plural}" if namespace else f"{prefix}/{plural}"
        return self.request("POST", path, body)

    def patch(self, plural, name, body, namespace=None, api=f"apis/{GROUP}/{VERSION}"):
        prefix = f"/{api}"
        path = f"{prefix}/namespaces/{namespace}/{plural}/{name}" if namespace else f"{prefix}/{plural}/{name}"
        return self.request("PATCH", path, body, "application/merge-patch+json")

    def delete(self, plural, name, namespace=None, api=f"apis/{GROUP}/{VERSION}"):
        prefix = f"/{api}"
        path = f"{prefix}/namespaces/{namespace}/{plural}/{name}" if namespace else f"{prefix}/{plural}/{name}"
        try:
            return self.request("DELETE", path, {"apiVersion": "v1", "kind": "DeleteOptions", "propagationPolicy": "Background"})
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            return {}

    def apply(self, value):
        mapping = {
            ("v1", "Namespace"): ("api/v1", "namespaces"),
            ("v1", "ConfigMap"): ("api/v1", "configmaps"),
            ("v1", "Secret"): ("api/v1", "secrets"),
            ("v1", "ServiceAccount"): ("api/v1", "serviceaccounts"),
            ("v1", "ResourceQuota"): ("api/v1", "resourcequotas"),
            ("v1", "LimitRange"): ("api/v1", "limitranges"),
            ("v1", "PersistentVolumeClaim"): ("api/v1", "persistentvolumeclaims"),
            ("v1", "Service"): ("api/v1", "services"),
            ("rbac.authorization.k8s.io/v1", "Role"): ("apis/rbac.authorization.k8s.io/v1", "roles"),
            ("rbac.authorization.k8s.io/v1", "RoleBinding"): ("apis/rbac.authorization.k8s.io/v1", "rolebindings"),
            ("apps/v1", "Deployment"): ("apis/apps/v1", "deployments"),
            ("batch/v1", "Job"): ("apis/batch/v1", "jobs"),
            ("networking.k8s.io/v1", "NetworkPolicy"): ("apis/networking.k8s.io/v1", "networkpolicies"),
            ("cilium.io/v2", "CiliumNetworkPolicy"): ("apis/cilium.io/v2", "ciliumnetworkpolicies"),
            ("gateway.networking.k8s.io/v1", "HTTPRoute"): ("apis/gateway.networking.k8s.io/v1", "httproutes"),
            ("peering.re8ch.com/v1alpha1", "PeerPolicy"): ("apis/peering.re8ch.com/v1alpha1", "peerpolicies"),
        }
        api, plural = mapping[(value["apiVersion"], value["kind"])]
        meta = value["metadata"]
        scope = f"/namespaces/{meta['namespace']}" if meta.get("namespace") else ""
        path = f"/{api}{scope}/{plural}/{meta['name']}?fieldManager=tenant-control-controller&force=true"
        return self.request("PATCH", path, value, "application/apply-patch+yaml")

    def patch_status(self, plural, name, status, namespace=None):
        base = f"/apis/{GROUP}/{VERSION}"
        path = f"{base}/namespaces/{namespace}/{plural}/{name}/status" if namespace else f"{base}/{plural}/{name}/status"
        return self.request("PATCH", path, {"status": status}, "application/merge-patch+json")

    def claim_lease(self):
        path = f"/apis/coordination.k8s.io/v1/namespaces/{NAMESPACE}/leases/{LEASE_NAME}"
        # LeaseSpec uses Kubernetes MicroTime, which requires fractional seconds.
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        try:
            lease = self.request("GET", path)
            holder = lease.get("spec", {}).get("holderIdentity")
            renew = lease.get("spec", {}).get("renewTime", "1970-01-01T00:00:00Z")
            renewed = calendar.timegm(time.strptime(renew[:19] + "Z", "%Y-%m-%dT%H:%M:%SZ"))
            if holder not in (None, IDENTITY) and time.time() - renewed < 20:
                return False
            body = {
                "apiVersion": "coordination.k8s.io/v1",
                "kind": "Lease",
                "metadata": {
                    "name": LEASE_NAME,
                    "namespace": NAMESPACE,
                    "resourceVersion": lease["metadata"]["resourceVersion"],
                },
                "spec": {
                    "holderIdentity": IDENTITY,
                    "leaseDurationSeconds": 20,
                    "acquireTime": lease.get("spec", {}).get("acquireTime", now),
                    "renewTime": now,
                },
            }
            self.request("PUT", path, body)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                LOG.warning("leader lease request failed with HTTP %s", exc.code)
                return False
            self.request("POST", f"/apis/coordination.k8s.io/v1/namespaces/{NAMESPACE}/leases", {"apiVersion": "coordination.k8s.io/v1", "kind": "Lease", "metadata": {"name": LEASE_NAME, "namespace": NAMESPACE}, "spec": {"holderIdentity": IDENTITY, "leaseDurationSeconds": 20, "acquireTime": now, "renewTime": now}})
        return True


KUBE = None


def kube():
    if KUBE is None:
        raise RuntimeError("Kubernetes client is not initialized")
    return KUBE


def publish_tenant_snapshot(items, refreshed_at=None):
    snapshot = {item["metadata"]["name"]: copy.deepcopy(item) for item in items}
    active = {name: item for name, item in snapshot.items() if item.get("spec", {}).get("lifecycle") == "Active"}
    with TENANT_SNAPSHOT_LOCK:
        global TENANT_SNAPSHOT, TENANT_SNAPSHOT_REFRESHED_AT
        TENANT_SNAPSHOT = snapshot
        TENANT_SNAPSHOT_REFRESHED_AT = time.monotonic() if refreshed_at is None else refreshed_at
    return active


def fresh_tenant_snapshot(now=None):
    current = time.monotonic() if now is None else now
    with TENANT_SNAPSHOT_LOCK:
        if not TENANT_SNAPSHOT_REFRESHED_AT or current - TENANT_SNAPSHOT_REFRESHED_AT > TENANT_SNAPSHOT_MAX_AGE_SECONDS:
            raise TenantAuthorityUnavailable("active Tenant snapshot is unavailable")
        return copy.deepcopy(TENANT_SNAPSHOT)


def tenant_snapshot_loop():
    while True:
        try:
            publish_tenant_snapshot(kube().list("tenants"))
        except Exception as exc:
            LOG.warning("active Tenant snapshot refresh failed: %s", exc)
        time.sleep(TENANT_SNAPSHOT_REFRESH_SECONDS)


def invocation_issuer():
    """Load signer dependencies only in the tenant-control runtime image."""
    global INVOCATION_ISSUER
    if INVOCATION_ISSUER is None:
        from invocation_token_issuer import from_environment
        INVOCATION_ISSUER = from_environment()
    return INVOCATION_ISSUER


def condition(kind, ok, reason, message=""):
    return {"type": kind, "status": "True" if ok else "False", "reason": reason,
            "message": message[:1024], "lastTransitionTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


ROLE_ORDER = {"viewer": 1, "operator": 2, "admin": 3}


@observation.observed_phase("tenant.resolve")
def resolve(issuer, subject_hash, groups=None, caller="tenant", requested_tenant=None, default_tenant=None):
    subject_matches = []
    group_matches = []
    groups = {str(group) for group in (groups or []) if isinstance(group, str)}
    for binding in kube().list("tenantidentitybindings"):
        spec = binding.get("spec", {})
        if spec.get("revoked") or spec.get("issuer", "").rstrip("/") != issuer.rstrip("/"):
            continue
        subject_match = bool(subject_hash and spec.get("subjectHash") and hmac.compare_digest(spec["subjectHash"], subject_hash))
        group_match = bool(spec.get("group") and spec["group"] in groups)
        tenant_ref = spec.get("tenantRef")
        # Admin and ordinary tenant publications are separate trust domains.
        # A subject may belong to both, but each publication resolves only the
        # bindings appropriate for its own audience.
        if caller == "admin" and tenant_ref != "admin":
            continue
        if caller == "tenant" and tenant_ref == "admin":
            continue
        match = (spec.get("tenantRef"), spec.get("role", "viewer"))
        if subject_match:
            subject_matches.append(match)
        elif group_match:
            group_matches.append(match)
    # A requested tenant is only a selector. It cannot grant access by itself.
    # Combine subject and group grants within the selected tenant.
    matches = subject_matches + group_matches
    tenants_matched = sorted(set(tenant for tenant, _ in matches if tenant))
    selected = requested_tenant or default_tenant
    if selected:
        if selected not in tenants_matched:
            raise PermissionError("identity is not bound to the selected tenant")
    elif len(tenants_matched) == 1:
        selected = tenants_matched[0]
    else:
        raise PermissionError("select an active tenant")
    tenants = {item["metadata"]["name"]: item for item in kube().list("tenants")}
    tenant = tenants.get(selected)
    if not tenant or tenant.get("spec", {}).get("lifecycle") != "Active":
        raise PermissionError("tenant is not active")
    role = max((role for tenant_ref, role in matches if tenant_ref == selected), key=lambda value: ROLE_ORDER.get(value, 0))
    if role not in ROLE_ORDER:
        raise PermissionError("identity binding has an invalid role")
    policy = tenant.get("spec", {}).get("namespacePolicy", {})
    default_namespace = policy.get("defaultNamespace") or tenant.get("spec", {}).get("runtimeNamespaceRef") or selected
    return {
        "tenantRef": selected,
        "role": role,
        "defaultNamespace": default_namespace,
        "runtimeNamespaceRef": default_namespace,
    }


@observation.observed_phase("tenant.resolve")
def resolve_supabase_membership(access_token, requested_tenant):
    """Resolve a GoTrue user from the authenticated identity database, not browser claims."""
    if not isinstance(access_token, str) or not access_token or len(access_token) > 16384:
        raise PermissionError("Supabase access token is required")
    if not isinstance(requested_tenant, str) or (requested_tenant and not TENANT_NAME_RE.fullmatch(requested_tenant)) or requested_tenant == PERSONAL_RUNTIME_CLASS:
        raise PermissionError("invalid organization selection")
    request = urllib.request.Request(
        IDENTITY_REST_URL + "/rpc/my_tenant_runtime_contexts",
        data=b"{}", method="POST",
        headers={"Authorization": "Bearer " + access_token, "Content-Type": "application/json", "Accept": "application/json"},
    )
    request.headers.update(observation.headers())
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            memberships = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403}:
            raise PermissionError("Supabase membership is not authorized") from None
        raise RuntimeError("Supabase membership lookup failed") from None
    except (urllib.error.URLError, ValueError) as exc:
        raise RuntimeError("Supabase membership lookup failed") from exc
    if not isinstance(memberships, list):
        raise RuntimeError("Supabase membership response is invalid")
    active = [row for row in memberships if isinstance(row, dict) and row.get("is_active") is True
              and isinstance(row.get("tenant_ref"), str) and row.get("tenant_role") in ROLE_ORDER]
    if len(active) != 1:
        raise PermissionError("active organization selection is unavailable")
    active_tenant = active[0]["tenant_ref"]
    # The legacy header is only a consistency assertion. It never selects or
    # grants an organization independently of the identity database.
    if requested_tenant and requested_tenant != active_tenant:
        raise PermissionError("requested organization is not active for this account")
    requested_tenant = active_tenant
    selected_rows = [row for row in memberships if isinstance(row, dict) and row.get("tenant_ref") == requested_tenant]
    if len(selected_rows) != 1 or selected_rows[0].get("tenant_role") not in ROLE_ORDER:
        raise PermissionError("identity is not an active member of the selected tenant")
    selected = selected_rows[0]
    tenants = fresh_tenant_snapshot()
    runtime_ref = requested_tenant
    if selected.get("tenant_kind") == "personal":
        if not requested_tenant.startswith("personal-"):
            raise PermissionError("personal organization reference is invalid")
        # Existing Personal runtime Tenants keep their own resources. Newly
        # registered Personal organizations share a class without inheriting
        # one another's resource ownership.
        dedicated = tenants.get(requested_tenant)
        if dedicated and dedicated.get("spec", {}).get("lifecycle") != "Active":
            raise PermissionError("the dedicated Personal tenant is not active")
        if not dedicated:
            runtime_ref = PERSONAL_RUNTIME_CLASS
    if runtime_ref == PERSONAL_RUNTIME_CLASS:
        try:
            ensure_personal_namespace(requested_tenant)
        except Exception as exc:
            # Namespace provisioning must not turn a verified login into 403.
            LOG.warning("Personal namespace declaration pending for %s: %s", requested_tenant, exc)
    tenant = tenant_definition_from(tenants, requested_tenant)
    policy = tenant.get("spec", {}).get("namespacePolicy", {})
    namespace = policy.get("defaultNamespace") or tenant.get("spec", {}).get("runtimeNamespaceRef") or runtime_ref
    spec = tenant.get("spec", {})
    return {"tenantRef": requested_tenant, "runtimeTenantRef": runtime_ref,
            "role": selected["tenant_role"], "defaultNamespace": namespace, "runtimeNamespaceRef": namespace,
            "hostingMode": spec.get("hostingMode", "platform-managed"),
            "byocAllowed": bool(spec.get("byocAllowed", False)),
            "nativeAccess": bool(spec.get("nativeAccess", True))}


def utcnow():
    return datetime.now(timezone.utc)


def iso(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tenant_definition_from(tenants, tenant_ref):
    tenant = tenants.get(tenant_ref)
    if tenant:
        if tenant.get("spec", {}).get("lifecycle") != "Active":
            raise PermissionError("active tenant definition is unavailable")
        return tenant
    if PERSONAL_OWNER_RE.fullmatch(tenant_ref):
        runtime = tenants.get(PERSONAL_RUNTIME_CLASS)
        if runtime and runtime.get("spec", {}).get("lifecycle") == "Active":
            virtual = copy.deepcopy(runtime)
            virtual["metadata"]["name"] = tenant_ref
            policy = virtual["spec"]["namespacePolicy"]
            policy["defaultNamespace"] = tenant_ref + "-default"
            policy["allowedPrefixes"] = [tenant_ref + "-"]
            policy["bootstrapNamespaces"] = [tenant_ref + "-default"]
            virtual["spec"]["harborProjectRef"] = tenant_ref
            return virtual
    raise PermissionError("active tenant definition is unavailable")


def tenant_definition(tenant_ref):
    tenants = {item["metadata"]["name"]: item for item in kube().list("tenants")}
    return tenant_definition_from(tenants, tenant_ref)


def tenant_grant_projection(tenant_ref):
    """Expose only non-sensitive grant metadata for the authenticated tenant."""
    grants = tenant_definition(tenant_ref).get("spec", {}).get("grants", [])
    return [{"name": grant.get("name"), "consumableRef": grant.get("consumableRef"),
             "roleRef": grant.get("roleRef"), "lifecycle": grant.get("lifecycle", "Active")}
            for grant in grants if isinstance(grant, dict) and grant.get("consumableRef")]


def tenant_public_endpoint_limit(tenant_ref):
    """Return the reviewed per-tenant public endpoint quota, or the default."""
    policy = tenant_definition(tenant_ref).get("spec", {}).get("exposurePolicy") or {}
    value = policy.get("maxPublicEndpoints", DEFAULT_MAX_PUBLIC_ENDPOINTS)
    if type(value) is not int or not 1 <= value <= MAX_PUBLIC_ENDPOINTS_CEILING:
        raise PermissionError("tenant exposurePolicy.maxPublicEndpoints is invalid")
    return value


def tenant_system_access_projection(tenant_ref):
    """Expose credential-free Meta-tenant system access declarations."""
    if tenant_ref != "admin":
        return []
    entries = tenant_definition(tenant_ref).get("spec", {}).get("systemAccess", [])
    return [{"id": entry.get("id"), "role": entry.get("role"),
             "resourceRefs": entry.get("resourceRefs", []), "operations": entry.get("operations", [])}
            for entry in entries if isinstance(entry, dict) and entry.get("id")]


def require_ledger_request_role(headers, tenant, service_class):
    if tenant != "re8ch" or service_class != "application.ledger.v1":
        return
    # Only the authenticated tenant service may assert a resolved caller role.
    # Reject missing/ambiguous grants and older clients without role evidence.
    grants = [g for g in tenant_grant_projection(tenant) if g["consumableRef"] == service_class]
    if (headers.get("X-Tenant-Resolved-Role") != "admin" or len(grants) != 1
            or grants[0]["roleRef"] != "admin" or grants[0]["lifecycle"] != "Active"):
        raise PermissionError("active Ledger admin grant and tenant administrator required")


def require_tenant_grant(tenant_ref, consumable_ref):
    if not any(grant["consumableRef"] == consumable_ref and grant["lifecycle"] == "Active"
               for grant in tenant_grant_projection(tenant_ref)):
        raise PermissionError("active tenant grant is required for " + str(consumable_ref))


def ensure_personal_namespace(owner_ref):
    if not PERSONAL_OWNER_RE.fullmatch(owner_ref):
        raise PermissionError("invalid Personal organization reference")
    if owner_ref in PERSONAL_NAMESPACE_DECLARED:
        return
    namespace = owner_ref + "-default"
    name = tenant_namespace_name(owner_ref, namespace)
    desired = {"apiVersion": f"{GROUP}/{VERSION}", "kind": "TenantNamespace",
               "metadata": {"name": name, "labels": {"tenancy.re8ch.com/tenant": owner_ref}},
               "spec": {"tenantRef": owner_ref, "namespaceName": namespace, "operation": "EnsurePresent"}}
    try:
        kube().create("tenantnamespaces", desired)
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise
        existing = kube().get("tenantnamespaces", name)
        if existing.get("spec", {}) != desired["spec"]:
            raise PermissionError("Personal namespace declaration belongs to another owner") from None
    PERSONAL_NAMESPACE_DECLARED.add(owner_ref)


def runtime_namespace(tenant_ref):
    spec = tenant_definition(tenant_ref).get("spec", {})
    value = spec.get("namespacePolicy", {}).get("defaultNamespace") or spec.get("runtimeNamespaceRef")
    if value:
        return value
    raise PermissionError("active tenant runtime namespace is unavailable")


def namespace_policy(tenant_ref):
    spec = tenant_definition(tenant_ref).get("spec", {})
    policy = spec.get("namespacePolicy") or {}
    return {
        "defaultNamespace": policy.get("defaultNamespace") or spec.get("runtimeNamespaceRef"),
        "allowedPrefixes": policy.get("allowedPrefixes") or [tenant_ref + "-"],
        "maxNamespaces": int(policy.get("maxNamespaces", 20)),
        "allowCreate": bool(policy.get("allowCreate", False)),
        "allowDelete": bool(policy.get("allowDelete", False)),
    }


def validate_tenant_namespace(tenant_ref, namespace, operation):
    policy = namespace_policy(tenant_ref)
    if namespace in RESERVED_NAMESPACES or not any(namespace.startswith(prefix) for prefix in policy["allowedPrefixes"]):
        raise PermissionError("namespace is outside the authenticated tenant prefix")
    if operation == "EnsurePresent" and not policy["allowCreate"]:
        raise PermissionError("tenant namespace creation is disabled")
    if operation == "EnsureAbsent" and not policy["allowDelete"]:
        raise PermissionError("tenant namespace deletion is disabled")
    return policy


def tenant_namespace_name(tenant_ref, namespace):
    return f"{tenant_ref}-{hashlib.sha256(namespace.encode()).hexdigest()[:16]}"


def namespace_expired(spec, current_time=None):
    expires_at = spec.get("expiresAt")
    if not expires_at or spec.get("operation") != "EnsurePresent":
        return False
    deadline = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    if deadline.tzinfo is None:
        raise ValueError("namespace expiry must include a timezone")
    return deadline <= (current_time or utcnow())


def tenant_groups(tenant_ref):
    groups = []
    for binding in kube().list("tenantidentitybindings"):
        spec = binding.get("spec", {})
        if spec.get("tenantRef") == tenant_ref and not spec.get("revoked") and spec.get("group") and spec.get("role") in {"operator", "admin"}:
            groups.append(spec["group"])
    return sorted(set(groups))


def tenant_namespace_resources(tenant, namespace):
    tenant_ref = tenant["metadata"]["name"]
    tenant_uid = tenant["metadata"]["uid"]
    if len(tenant_ref) > 63:
        raise ValueError("tenant reference exceeds the Kubernetes label value limit")
    labels = {
        "tenancy.re8ch.com/tenant": tenant_ref,
        "tenancy.re8ch.com/managed": "true",
        "tenancy.re8ch.com/managed-by": "tenant-control-controller",
    }
    annotation = {"tenancy.re8ch.com/tenant-uid": tenant_uid}
    owner_rules = [
        {"apiGroups": [""], "resources": ["pods", "pods/log", "pods/exec", "services", "endpoints", "persistentvolumeclaims", "configmaps", "secrets", "serviceaccounts", "events"], "verbs": ["get", "list", "watch", "create", "update", "patch", "delete"]},
        {"apiGroups": ["apps"], "resources": ["deployments", "deployments/scale", "statefulsets", "statefulsets/scale", "daemonsets", "replicasets"], "verbs": ["get", "list", "watch", "create", "update", "patch", "delete"]},
        {"apiGroups": ["batch"], "resources": ["jobs", "cronjobs"], "verbs": ["get", "list", "watch", "create", "update", "patch", "delete"]},
        {"apiGroups": ["autoscaling"], "resources": ["horizontalpodautoscalers"], "verbs": ["get", "list", "watch", "create", "update", "patch", "delete"]},
        {"apiGroups": ["policy"], "resources": ["poddisruptionbudgets"], "verbs": ["get", "list", "watch", "create", "update", "patch", "delete"]},
        {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["roles", "rolebindings"], "verbs": ["get", "list", "watch", "create", "update", "patch", "delete"]},
    ]
    subjects = [{"kind": "ServiceAccount", "name": "tenant-api", "namespace": "tenant-infrastructure"}]
    subjects += [{"apiGroup": "rbac.authorization.k8s.io", "kind": "Group", "name": group} for group in tenant_groups(tenant_ref)]

    def delegation(name, service_account):
        api = "rbac.authorization.k8s.io/v1"
        return {"apiVersion": api, "kind": "RoleBinding",
                "metadata": {"name": name, "namespace": namespace, "labels": labels},
                "subjects": [{"kind": "ServiceAccount", "name": service_account, "namespace": "tenant-infrastructure"}],
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": name}}

    return [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace, "labels": {**labels, "saas.re8ch.com/tenant": tenant_ref}, "annotations": annotation}},
        {"apiVersion": "v1", "kind": "ResourceQuota", "metadata": {"name": "tenant-boundary", "namespace": namespace, "labels": labels}, "spec": {"hard": {"pods": "100", "requests.cpu": "20", "requests.memory": "64Gi", "requests.storage": "1Ti"}}},
        {"apiVersion": "v1", "kind": "LimitRange", "metadata": {"name": "tenant-defaults", "namespace": namespace, "labels": labels}, "spec": {"limits": [{"type": "Container", "defaultRequest": {"cpu": "25m", "memory": "64Mi"}, "default": {"cpu": "2", "memory": "4Gi"}}]}},
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "tenant-native-operator", "namespace": namespace, "labels": labels}, "automountServiceAccountToken": False},
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": {"name": "tenant-native-owner", "namespace": namespace, "labels": labels}, "rules": owner_rules},
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": {"name": "tenant-native-owner", "namespace": namespace, "labels": labels}, "subjects": subjects, "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "tenant-native-owner"}},
        delegation("catalog-workload-executor", "workload-executor"),
        delegation("catalog-registry-pull", "tenant-provider-reconciler"),
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": {"name": "tenant-resource-provisioner", "namespace": namespace, "labels": labels}, "subjects": [{"kind": "ServiceAccount", "name": "tenant-control-controller", "namespace": "tenant-infrastructure"}], "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "tenant-resource-provisioner"}},
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": {"name": "tenant-publicedge-route-manager", "namespace": namespace, "labels": labels}, "rules": [{"apiGroups": ["gateway.networking.k8s.io"], "resources": ["httproutes"], "verbs": ["get", "list", "watch", "create", "update", "patch", "delete"]}]},
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": {"name": "tenant-publicedge-route-manager", "namespace": namespace, "labels": labels}, "subjects": [{"kind": "ServiceAccount", "name": "tenant-api", "namespace": "tenant-infrastructure"}], "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "tenant-publicedge-route-manager"}},
        {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": "tenant-default-deny-cross-tenant", "namespace": namespace, "labels": labels}, "spec": {"podSelector": {}, "policyTypes": ["Ingress"], "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"tenancy.re8ch.com/tenant": tenant_ref}}}]}]}},
        {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": "tenant-metrics-scrape", "namespace": namespace, "labels": labels}, "spec": {"podSelector": {"matchLabels": {"observability.re8ch.com/scrape": "true"}}, "policyTypes": ["Ingress"], "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "observability-system"}}, "podSelector": {"matchLabels": {"app.kubernetes.io/name": "vmagent", "app.kubernetes.io/instance": "re8ch"}}}], "ports": [{"protocol": "TCP", "port": "metrics"}]}]}},
    ]


def exposure_hostname(tenant_ref, name):
    label = tenant_ref + "-" + name
    if len(label) > 63:
        label = label[:54].rstrip("-") + "-" + hashlib.sha256(label.encode()).hexdigest()[:8]
    return label + ".apps.re8ch.com"


def tenant_exposure_policy(route, tenant_ref, namespace):
    metadata = route.get("metadata") or {}
    labels = metadata.get("labels") or {}
    if labels.get("tenancy.re8ch.com/managed-by") != "tenant-exposure-controller" or labels.get("tenancy.re8ch.com/tenant") != tenant_ref:
        return None
    name = metadata.get("name", "")
    spec = route.get("spec") or {}
    parents = spec.get("parentRefs")
    parent = dict(parents[0]) if isinstance(parents, list) and len(parents) == 1 and isinstance(parents[0], dict) else {}
    # Gateway API admission supplies these defaults. Normalize only omitted
    # fields; explicit wrong identities, extra parents and port overrides fail.
    parent.setdefault("group", "gateway.networking.k8s.io")
    parent.setdefault("kind", "Gateway")
    if (not isinstance(name, str) or not TENANT_NAME_RE.fullmatch(name) or len(name) > 63
            or metadata.get("namespace") != namespace
            or parent != {"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "re8ch-gateway-canary", "namespace": "kube-system", "sectionName": "apps-wildcard-https"}
            or spec.get("hostnames") != [exposure_hostname(tenant_ref, name)]):
        raise PermissionError("managed Exposure route authority is invalid")
    rules = spec.get("rules") or []
    if len(rules) != 1 or len(rules[0].get("backendRefs") or []) != 1:
        raise PermissionError("managed Exposure must have one same-namespace Service backend")
    backend = rules[0]["backendRefs"][0]
    service_name, service_port = backend.get("name"), backend.get("port")
    if (not isinstance(service_name, str) or not TENANT_NAME_RE.fullmatch(service_name)
            or backend.get("namespace") not in (None, namespace)
            or backend.get("group") not in (None, "") or backend.get("kind") not in (None, "Service")
            or type(service_port) is not int or not 1 <= service_port <= 65535):
        raise PermissionError("managed Exposure backend is invalid")
    try:
        service = kube().get("services", service_name, namespace, "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        raise PermissionError("managed Exposure Service is absent") from exc
    service_spec = service.get("spec") or {}
    selector = service_spec.get("selector") or {}
    if service_spec.get("type", "ClusterIP") != "ClusterIP" or not isinstance(selector, dict) or not selector:
        raise PermissionError("managed Exposure requires a selector-backed ClusterIP Service")
    ports = [item for item in service_spec.get("ports") or [] if item.get("port") == service_port and item.get("protocol", "TCP") == "TCP"]
    if len(ports) != 1:
        raise PermissionError("managed Exposure requires one TCP Service port")
    target_port = ports[0].get("targetPort", service_port)
    if (type(target_port) is int and 1 <= target_port <= 65535):
        target_port = str(target_port)
    elif not isinstance(target_port, str) or not re.fullmatch(r"[a-z]([-a-z0-9]*[a-z0-9])?", target_port) or len(target_port) > 15:
        raise PermissionError("managed Exposure target port is invalid")
    return {"apiVersion": "cilium.io/v2", "kind": "CiliumNetworkPolicy",
            "metadata": {"name": "tenant-exposure-" + name, "namespace": namespace,
                         "labels": {"tenancy.re8ch.com/tenant": tenant_ref, "tenancy.re8ch.com/managed-by": "tenant-exposure-controller"}},
            "spec": {"endpointSelector": {"matchLabels": selector}, "ingress": [{"fromEntities": ["ingress"], "toPorts": [{"ports": [{"port": target_port, "protocol": "TCP"}]}]}]}}


def reconcile_exposure_policies(tenant_ref, namespace, granted):
    expected = set()
    routes = kube().list("httproutes", namespace, "apis/gateway.networking.k8s.io/v1") if granted else []
    for route in routes:
        try:
            policy = tenant_exposure_policy(route, tenant_ref, namespace)
        except PermissionError as exc:
            LOG.warning("Exposure policy rejected in %s: %s", namespace, exc)
            continue
        if policy is not None:
            name = policy["metadata"]["name"]
            try:
                existing = kube().get("ciliumnetworkpolicies", name, namespace, "apis/cilium.io/v2")
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
            else:
                labels = (existing.get("metadata") or {}).get("labels") or {}
                if (labels.get("tenancy.re8ch.com/tenant") != tenant_ref
                        or labels.get("tenancy.re8ch.com/managed-by") != "tenant-exposure-controller"):
                    LOG.error("Refusing to replace unmanaged Exposure policy %s/%s", namespace, name)
                    continue
            kube().apply(policy)
            expected.add(name)
    for policy in kube().list("ciliumnetworkpolicies", namespace, "apis/cilium.io/v2"):
        metadata = policy.get("metadata") or {}
        labels = metadata.get("labels") or {}
        name = metadata.get("name", "")
        if (labels.get("tenancy.re8ch.com/tenant") == tenant_ref
                and labels.get("tenancy.re8ch.com/managed-by") == "tenant-exposure-controller"
                and name.startswith("tenant-exposure-") and name not in expected):
            kube().delete("ciliumnetworkpolicies", name, namespace, "apis/cilium.io/v2")


@observation.observed_phase("tenant.reconcile", service="tenant-control")
def reconcile_tenant_namespace(resource, tenants):
    meta, spec = resource["metadata"], resource["spec"]
    tenant_ref, namespace = spec["tenantRef"], spec["namespaceName"]
    tenant = tenants.get(tenant_ref)
    if not tenant and PERSONAL_OWNER_RE.fullmatch(tenant_ref):
        tenant = tenant_definition(tenant_ref)
    if not tenant or tenant.get("spec", {}).get("lifecycle") != "Active":
        raise PermissionError("tenant is not active")
    validate_tenant_namespace(tenant_ref, namespace, spec["operation"])
    operation_id = "op_" + hashlib.sha256(meta["uid"].encode()).hexdigest()[:24]
    if namespace_expired(spec):
        if namespace == namespace_policy(tenant_ref)["defaultNamespace"]:
            raise PermissionError("the tenant default namespace cannot expire")
        kube().patch("tenantnamespaces", meta["name"], {"spec": {"operation": "EnsureAbsent"}})
        return
    if spec["operation"] == "EnsureAbsent":
        kube().delete("namespaces", namespace, api="api/v1")
        try:
            live = kube().get("namespaces", namespace, api="api/v1")
            phase, uid = "Terminating", live.get("metadata", {}).get("uid")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            phase, uid = "Ready", None
        status = {"observedGeneration": meta.get("generation", 1), "operationId": operation_id, "phase": phase, "namespaceUID": uid, "reason": "NamespaceAbsent" if not uid else "NamespaceTerminating", "conditions": [condition("Ready", not uid, "NamespaceAbsent" if not uid else "NamespaceTerminating")]}
    else:
        current = None
        try:
            current = kube().get("namespaces", namespace, api="api/v1")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        if current:
            annotations = current.get("metadata", {}).get("annotations", {})
            labels = current.get("metadata", {}).get("labels", {})
            if annotations.get("tenancy.re8ch.com/tenant-uid") not in {None, tenant["metadata"]["uid"]} or labels.get("tenancy.re8ch.com/tenant") not in {None, tenant_ref}:
                raise PermissionError("existing namespace is owned by another tenant")
        for value in tenant_namespace_resources(tenant, namespace):
            kube().apply(value)
        live = kube().get("namespaces", namespace, api="api/v1")
        status = {"observedGeneration": meta.get("generation", 1), "operationId": operation_id, "phase": "Ready", "namespaceUID": live["metadata"]["uid"], "reason": "NamespaceReady", "conditions": [condition("Ready", True, "NamespaceReady")]}
    kube().patch_status("tenantnamespaces", meta["name"], status)
    if spec["operation"] == "EnsurePresent":
        try:
            granted = any(grant.get("consumableRef") == "network.tenant.v1" and grant.get("lifecycle", "Active") == "Active"
                          for grant in tenant.get("spec", {}).get("grants", []) if isinstance(grant, dict))
            reconcile_exposure_policies(tenant_ref, namespace, granted=granted)
        except Exception:
            LOG.exception("Exposure backend policy reconciliation failed for %s", namespace)


def image_pull_secret(tenant_ref):
    value = tenant_definition(tenant_ref).get("spec", {}).get("imagePullSecretRef")
    if not value:
        raise PermissionError("tenant Harbor pull reference is unavailable")
    return value


def harbor_project(tenant_ref):
    return tenant_definition(tenant_ref).get("spec", {}).get("harborProjectRef") or tenant_ref


PROVIDER_SERVICE_CLASSES = {"database.postgresql.shared.v1", "registry.harbor.v1", "observability.grafana.v1", "application.ledger.v1", "application.agent-rendering.v1", "integration.github.enterprise-governance.v1", "infrastructure.ssh-broker.v1", "ai.model-gateway.v1", "collaboration.stalwart.v1", "sandbox.runtime.v1"}
MULTI_INSTANCE_PROVIDER_CLASSES = {"ai.model-gateway.v1", "collaboration.stalwart.v1", "database.postgresql.shared.v1", "sandbox.runtime.v1"}
# Ledger predates the tenant-scoped Harbor naming contract. Keep this migration
# allowance explicit and finite rather than accepting caller-selected projects.
HARBOR_LEGACY_PROJECT_ALIASES = {("re8ch", "ledger")}
ADOPTED_POSTGRESQL_INSTANCES = {
    ("re8ch", "pg-re8ch"),
    ("admin", "pg-identity"),
    ("admin", "pg-billing"),
}


def allows_multiple_instances(tenant, service_class):
    # Personal tenants keep one PostgreSQL instance; the provider enforces the same limit.
    if service_class == "database.postgresql.shared.v1" and PERSONAL_OWNER_RE.fullmatch(tenant):
        return False
    return service_class in MULTI_INSTANCE_PROVIDER_CLASSES


def postgresql_access(tenant, name):
    if (tenant, name) in ADOPTED_POSTGRESQL_INSTANCES:
        return "pigsty-postgresql-adoption", "DatabaseAdministrationCapability"
    return "pigsty-postgresql", "DatabaseRoleSchema"


def provider_service_spec(tenant_ref, name, request):
    if not TENANT_NAME_RE.fullmatch(name) or len(name) > 63:
        raise PermissionError("service instance name is invalid")
    service_class = request.get("serviceClass")
    if service_class not in PROVIDER_SERVICE_CLASSES:
        raise PermissionError("provider service class is not published")
    if request.get("desiredState", "Ready") != "Ready":
        raise PermissionError("new provider service instances must request Ready")
    parameters = request.get("parameters") or {}
    if not isinstance(parameters, dict):
        raise PermissionError("service parameters must be an object")
    if service_class == "application.ledger.v1":
        if request.get("planRef") != "managed-access" or parameters:
            raise PermissionError("Ledger publishes only the parameterless managed-access plan")
        return {}
    if service_class == "application.agent-rendering.v1":
        if tenant_ref != "re8ch" or request.get("planRef") != "managed-access" or parameters:
            raise PermissionError("Agent Rendering publishes only the parameterless Re8ch managed-access plan")
        return {}
    if service_class == "database.postgresql.shared.v1":
        if request.get("planRef") != "standard":
            raise PermissionError("PostgreSQL publishes only the standard plan")
        if (tenant_ref, name) in ADOPTED_POSTGRESQL_INSTANCES:
            if parameters:
                raise PermissionError("PostgreSQL authority adoption is parameterless")
            return {}
        allowed = {"storageGiB", "connectionClass", "backupClass", "retentionClass", "extensions"}
        if set(parameters) - allowed:
            raise PermissionError("PostgreSQL parameters are not published")
        storage = parameters.get("storageGiB")
        if type(storage) is not int or not 1 <= storage <= 1024:
            raise PermissionError("storageGiB must be between 1 and 1024")
        connection = parameters.get("connectionClass", "standard")
        backup = parameters.get("backupClass", "pigsty-pitr")
        retention = parameters.get("retentionClass", "standard")
        extensions = parameters.get("extensions", [])
        if connection not in {"small", "standard", "large"}:
            raise PermissionError("PostgreSQL connectionClass is not published")
        if backup != "pigsty-pitr" or retention not in {"standard", "extended"}:
            raise PermissionError("PostgreSQL backup or retention class is not published")
        allowed_extensions = {"citext", "pg_trgm", "pgcrypto", "uuid-ossp", "vector"}
        if not isinstance(extensions, list) or len(extensions) > 16 or any(value not in allowed_extensions for value in extensions):
            raise PermissionError("one or more PostgreSQL extensions are not published")
        return {"storageGiB": storage, "connectionClass": connection, "backupClass": backup,
                "retentionClass": retention, "extensions": sorted(set(extensions))}
    if service_class == "ai.model-gateway.v1":
        if request.get("planRef") not in {"standard", "budgeted"}:
            raise PermissionError("Model gateway plan is not published")
        if set(parameters) - {"models", "tokenBudget", "concurrency", "expiresAt"}:
            raise PermissionError("Model gateway parameters are not published")
        models = parameters.get("models")
        # The provider checks published inventory and team grants before issuing a key.
        if (not isinstance(models, list) or not 1 <= len(models) <= 100
                or any(not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", model)
                       or model in {"all-team-models", "all-proxy-models"} for model in models)):
            raise PermissionError("Model gateway models must be a bounded exact allowlist")
        budget = parameters.get("tokenBudget")
        concurrency = parameters.get("concurrency", 2)
        if type(budget) is not int or not 1_000 <= budget <= 100_000_000:
            raise PermissionError("tokenBudget must be between 1000 and 100000000")
        if type(concurrency) is not int or not 1 <= concurrency <= 32:
            raise PermissionError("concurrency must be between 1 and 32")
        expires_at = parameters.get("expiresAt")
        if not isinstance(expires_at, str):
            raise PermissionError("expiresAt is required")
        try:
            expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            raise PermissionError("expiresAt must be an RFC3339 timestamp") from None
        now = utcnow()
        if expiry.tzinfo is None or not now < expiry <= now + timedelta(days=90):
            raise PermissionError("expiresAt must be within the next 90 days")
        return {"models": sorted(set(models)), "tokenBudget": budget,
                "concurrency": concurrency, "expiresAt": expiry.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
    if service_class == "collaboration.stalwart.v1":
        if request.get("planRef") != "member":
            raise PermissionError("Stalwart publishes only the member plan")
        if set(parameters) - {"identityUserRef", "storageGiB", "retentionClass"}:
            raise PermissionError("Stalwart parameters are not published")
        try:
            identity_user = str(uuid.UUID(str(parameters["identityUserRef"])))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise PermissionError("identityUserRef must identify an active organization user") from None
        storage = parameters.get("storageGiB", 5)
        if type(storage) is not int or not 1 <= storage <= 20:
            raise PermissionError("storageGiB must be between 1 and 20")
        retention = parameters.get("retentionClass", "standard")
        if retention not in {"standard", "extended"}:
            raise PermissionError("retentionClass is not published")
        return {"identityUserRef": identity_user, "storageGiB": storage, "retentionClass": retention}
    if service_class == "sandbox.runtime.v1":
        if request.get("planRef") not in {"ephemeral", "artifact-retained"}:
            raise PermissionError("Sandbox runtime plan is not published")
        allowed = {"imageDigest", "cpu", "memory", "storageGiB", "ttlSeconds", "networkClass", "retentionClass"}
        if set(parameters) - allowed:
            raise PermissionError("Sandbox runtime parameters are not published")
        image = parameters.get("imageDigest")
        if not isinstance(image, str) or not re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", image):
            raise PermissionError("imageDigest must be an immutable sha256 image reference")
        cpu, memory, storage, ttl = parameters.get("cpu"), parameters.get("memory"), parameters.get("storageGiB"), parameters.get("ttlSeconds")
        if type(cpu) is not int or not 1 <= cpu <= 8 or type(memory) is not int or not 512 <= memory <= 32768:
            raise PermissionError("sandbox cpu or memory is outside published limits")
        if type(storage) is not int or not 1 <= storage <= 100 or type(ttl) is not int or not 300 <= ttl <= 86400:
            raise PermissionError("sandbox storage or ttl is outside published limits")
        retained_agent = tenant_ref == "re8ch" and request["planRef"] == "artifact-retained"
        network = parameters.get("networkClass", "internet" if retained_agent else "restricted")
        networks = {"none", "restricted", "internet"} if retained_agent else {"none", "restricted"}
        retention = parameters.get("retentionClass", "delete")
        if network not in networks or retention not in {"delete", "checkpoint"}:
            raise PermissionError("sandbox network or retention class is not published")
        if request.get("planRef") == "ephemeral" and retention != "delete":
            raise PermissionError("ephemeral sandboxes require delete retention")
        return {"imageDigest": image, "cpu": cpu, "memory": memory, "storageGiB": storage,
                "ttlSeconds": ttl, "networkClass": network, "retentionClass": retention}
    if service_class == "integration.github.enterprise-governance.v1":
        if tenant_ref != "admin" or name != "github-enterprise-governance":
            raise PermissionError("GitHub Enterprise Governance is an Admin-only singleton")
        if request.get("planRef") != "managed-governance" or parameters:
            raise PermissionError("GitHub Enterprise Governance publishes only the parameterless managed-governance plan")
        return {}
    if service_class == "infrastructure.ssh-broker.v1":
        if tenant_ref != "admin" or name != "ssh-broker":
            raise PermissionError("SSH broker is an Admin-only singleton")
        if request.get("planRef") != "admin-managed" or parameters:
            raise PermissionError("SSH broker publishes only the parameterless admin-managed plan")
        return {}
    if service_class == "registry.harbor.v1":
        if request.get("planRef") not in {"pull", "build-push", "project-admin"}:
            raise PermissionError("Harbor plan is not published")
        if set(parameters) - {"project", "quotaGiB", "robotDurationDays", "identityUserRef"}:
            raise PermissionError("Harbor parameters are not published")
        identity_user = None
        if "identityUserRef" in parameters:
            try:
                identity_user = str(uuid.UUID(str(parameters["identityUserRef"])))
            except (ValueError, TypeError, AttributeError):
                raise PermissionError("identityUserRef must identify a Supabase user") from None
        if request.get("planRef") == "project-admin" and identity_user is None:
            raise PermissionError("project-admin requires an active human identityUserRef")
        primary_project = harbor_project(tenant_ref)
        project = parameters.get("project", primary_project)
        if project != primary_project and (tenant_ref, project) not in HARBOR_LEGACY_PROJECT_ALIASES:
            raise PermissionError("Harbor project is outside the authenticated tenant")
        quota = parameters.get("quotaGiB")
        duration = parameters.get("robotDurationDays", 90)
        maximum = 1024
        if type(quota) is not int or not 1 <= quota <= maximum or type(duration) is not int or not 1 <= duration <= 365:
            raise PermissionError("Harbor quota or robot duration is outside the published limits")
        result = {"project": project, "quotaGiB": quota, "robotDurationDays": duration}
        if identity_user is not None:
            result["identityUserRef"] = identity_user
        return result
    if request.get("planRef") not in {"viewer", "editor"}:
        raise PermissionError("Grafana plan is not published")
    if set(parameters) - {"datasourceRefs", "folderRefs", "humanLogin", "identityUserRef"}:
        raise PermissionError("Grafana parameters are not published")
    try:
        identity_user = str(uuid.UUID(str(parameters["identityUserRef"])))
    except (KeyError, ValueError, AttributeError):
        raise PermissionError("identityUserRef must identify a Supabase user") from None
    login = parameters.get("humanLogin")
    if not isinstance(login, str) or not re.fullmatch(rf"{re.escape(tenant_ref)}-[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", login) or len(login) > 63:
        raise PermissionError("Grafana human login must be tenant-prefixed")
    for key in ("datasourceRefs", "folderRefs"):
        values = parameters.get(key, [])
        if not isinstance(values, list) or len(values) > 32 or any(not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", value) for value in values):
            raise PermissionError("Grafana references must be bounded identifiers")
    if (not os.getenv("GRAFANA_TENANT_BINDINGS_JSON")
            and (set(parameters.get("datasourceRefs", [])) != {"app", "kube"} or parameters.get("folderRefs"))):
        raise PermissionError("Grafana currently publishes app and kube metrics for the tenant runtime namespace")
    return {"datasourceRefs": sorted(set(parameters.get("datasourceRefs", []))), "folderRefs": sorted(set(parameters.get("folderRefs", []))), "humanLogin": login, "identityUserRef": identity_user}

def among_clusters_spec(tenant_ref, name, spec):
    """Validate the one tenant-safe AmongClusters product we publish today.

    This deliberately does not expose a generic peer, port, or service policy.
    Expanding the product requires a separately reviewed adapter contract.
    """
    if tenant_ref != "artchais":
        raise PermissionError("AmongClusters tenant service is not published for this tenant")
    if not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", name):
        raise PermissionError("service instance name is invalid")
    if spec.get("serviceClass") != "network.among-clusters.v1":
        raise PermissionError("service class is not an AmongClusters tenant service")
    if spec.get("planRef") not in {"private", "metered-egress"}:
        raise PermissionError("AmongClusters plan is not published")
    parameters = spec.get("parameters") or {}
    if set(parameters) - {"sourceClusterRef", "destinationClusterRefs", "namespaceRef", "serviceRefs", "bandwidthClass"}:
        raise PermissionError("AmongClusters parameters are not published")
    if parameters.get("sourceClusterRef") != "artc" or parameters.get("destinationClusterRefs") != ["re8ch"]:
        raise PermissionError("only the approved artc to RE8CH path is available")
    if parameters.get("serviceRefs") != ["network.egress.mihomo"]:
        raise PermissionError("only the RE8CH Mihomos egress service is available")
    if parameters.get("namespaceRef") not in {None, "artchais", "artchais-default"}:
        raise PermissionError("service namespace is outside the Artchais boundary")
    if parameters.get("bandwidthClass") not in {None, "standard"}:
        raise PermissionError("bandwidth class is not published")
    peers = {item.get("metadata", {}).get("name"): item for item in kube().list("peers", "artchais", "apis/peering.re8ch.com/v1alpha1")}
    links = {item.get("metadata", {}).get("name"): item for item in kube().list("authenticatedlinks", "artchais", "apis/peering.re8ch.com/v1alpha1")}
    peer = peers.get("re8ch-artc")
    link = links.get("re8ch-artc")
    if not peer or peer.get("spec", {}).get("remoteIdentityRef") != "artc" or peer.get("spec", {}).get("suspended"):
        raise PermissionError("Artchais BYOC peer is not approved and active")
    if not link or link.get("spec", {}).get("peerRef") != "re8ch-artc":
        raise PermissionError("Artchais BYOC authenticated link is unavailable")
    return parameters


def among_clusters_policy(instance):
    meta, spec = instance["metadata"], instance["spec"]
    return {
        "apiVersion": "peering.re8ch.com/v1alpha1", "kind": "PeerPolicy",
        "metadata": {"name": "tenant-mihomos-" + meta["name"], "namespace": "artchais",
                     "labels": {"app.kubernetes.io/part-of": "among-clusters", "peering.re8ch.com/tenant": spec["tenantRef"], "tenancy.re8ch.com/service-instance": meta["uid"]}},
        "spec": {"peerSelector": {"matchNames": ["re8ch-artc"]}, "serviceClasses": ["network.egress.mihomo"],
                 "protocols": ["tcp"], "ports": [17891], "directions": ["import"], "maxAdvertisements": 1},
    }


@observation.observed_phase("tenant.reconcile", service="tenant-control")
def reconcile_among_clusters_instance(instance):
    meta, spec = instance["metadata"], instance["spec"]
    namespace = meta["namespace"]
    if spec.get("serviceClass") != "network.among-clusters.v1":
        return
    request = {"serviceClass": spec["serviceClass"], "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
    policy_name = "tenant-mihomos-" + meta["name"]
    if spec.get("lifecycle") in {"Suspended", "Deleting"}:
        kube().delete("peerpolicies", policy_name, "artchais", "apis/peering.re8ch.com/v1alpha1")
        phase = "Suspended" if spec.get("lifecycle") == "Suspended" else "Deleted"
        kube().patch_status("tenantserviceinstances", meta["name"], {"observedGeneration": meta.get("generation", 1), "phase": phase, "operationId": "op_" + hashlib.sha256(meta["uid"].encode()).hexdigest()[:24], "conditions": [condition("Ready", False, phase)]}, namespace)
        return
    among_clusters_spec(spec["tenantRef"], meta["name"], request)
    kube().apply(among_clusters_policy(instance))
    kube().patch_status("tenantserviceinstances", meta["name"], {"observedGeneration": meta.get("generation", 1), "phase": "Ready", "operationId": "op_" + hashlib.sha256(meta["uid"].encode()).hexdigest()[:24], "bindingRef": "policy://artchais/" + policy_name, "conditions": [condition("Ready", True, "MihomosEgressImportReady")]}, namespace)


def cpu_milli(value):
    value = str(value)
    return int(value[:-1]) if value.endswith("m") else int(value) * 1000


def binary_gib(value):
    value = str(value)
    factors = {"Ki": 1 / (1024 * 1024), "Mi": 1 / 1024, "Gi": 1, "Ti": 1024}
    for suffix, factor in factors.items():
        if value.endswith(suffix):
            return int(value[:-len(suffix)]) * factor
    raise PermissionError("memory and ephemeral storage quota require binary units")


def enforce_quota(tenant_ref, normalized, exclude_name=None):
    """Bound managed claims before creating or updating resources."""
    limits = {}
    claims = [item for item in kube().list("tenantresourceclaims", runtime_namespace(tenant_ref)) if item.get("spec", {}).get("tenantRef") == tenant_ref and item.get("spec", {}).get("desiredState", "Active") == "Active" and item.get("metadata", {}).get("name") != exclude_name]
    capability_claims = [item for item in claims if item.get("spec", {}).get("capability") == normalized["spec"]["capability"]]
    if len(capability_claims) + 1 > int(limits.get("maxActiveClaims", 20)):
        raise PermissionError("Managed claim maxActiveClaims quota exceeded")
    params = normalized["spec"]["parameters"]
    if normalized["spec"]["capability"] == "compute.workload.v1":
        units = params.get("replicas", params.get("parallelism", 1))
        if units > int(limits.get("maxPodsPerClaim", 20)):
            raise PermissionError("Managed claim maxPodsPerClaim quota exceeded")
        if params.get("exposure", {}).get("enabled"):
            public_count = sum(1 for item in claims if item.get("spec", {}).get("parameters", {}).get("exposure", {}).get("enabled"))
            if public_count + 1 > tenant_public_endpoint_limit(tenant_ref):
                raise PermissionError("Managed claim maxPublicEndpoints quota exceeded")
        total_cpu, total_memory, total_ephemeral = units * cpu_milli(params["resources"]["cpu"]), units * binary_gib(params["resources"]["memory"]), units * binary_gib(params["resources"]["ephemeralStorage"])
        for item in claims:
            if item.get("spec", {}).get("capability") != "compute.workload.v1":
                continue
            current = item["spec"]["parameters"]
            current_units = current.get("replicas", current.get("parallelism", 1))
            total_cpu += current_units * cpu_milli(current["resources"]["cpu"])
            total_memory += current_units * binary_gib(current["resources"]["memory"])
            total_ephemeral += current_units * binary_gib(current["resources"]["ephemeralStorage"])
        if total_cpu > int(limits.get("maxCpuMilli", 4000)):
            raise PermissionError("Managed claim maxCpuMilli quota exceeded")
        if total_memory > int(limits.get("maxMemoryGiB", 16)):
            raise PermissionError("Managed claim maxMemoryGiB quota exceeded")
        if total_ephemeral > int(limits.get("maxEphemeralStorageGiB", 40)):
            raise PermissionError("Managed claim maxEphemeralStorageGiB quota exceeded")
    else:
        used = sum(int(item.get("spec", {}).get("parameters", {}).get("sizeGiB", 0)) for item in claims if item.get("spec", {}).get("capability") == "storage.volume.v1")
        if used + params["sizeGiB"] > int(limits.get("maxStorageGiB", 100)):
            raise PermissionError("Managed claim maxStorageGiB quota exceeded")


def first_consumer_allowed(volume, namespace):
    # A WaitForFirstConsumer PVC needs a schedulable pod before it can bind.
    meta, status = volume["metadata"], volume.get("status", {})
    name = resource_name(meta["name"])
    if (status.get("phase") != "Provisioning" or not meta.get("uid")
            or not meta.get("generation") or status.get("observedGeneration") != meta["generation"]
            or status.get("runtimeNamespaceRef") != namespace
            or status.get("volumeRef") != {"name": name, "namespace": namespace}
            or status.get("volumeAllocation", {}).get("state") != "Pending"):
        return False
    try:
        pvc = kube().get("persistentvolumeclaims", name, namespace, "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise
    actual = pvc["metadata"]
    desired = render_resources(volume, namespace)[0]
    return (actual.get("namespace") == namespace and actual.get("name") == name
            and not actual.get("deletionTimestamp") and not pvc["spec"].get("volumeName")
            and pvc.get("status", {}).get("phase") == "Pending"
            and pvc["spec"].get("storageClassName") == desired["spec"]["storageClassName"]
            and desired["metadata"]["labels"].items() <= actual.get("labels", {}).items())


def validate_volume_mounts(normalized, namespace):
    if normalized["spec"]["capability"] != "compute.workload.v1":
        return
    tenant = normalized["spec"]["tenantRef"]
    for mount in normalized["spec"]["parameters"].get("volumeMounts", []):
        try:
            volume = kube().get("tenantresourceclaims", mount["claimName"], namespace)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise PermissionError(f"volume claim {mount['claimName']} is unavailable") from None
            raise
        meta, spec, status = volume["metadata"], volume["spec"], volume.get("status", {})
        if (spec.get("tenantRef") != tenant or spec.get("capability") != "storage.volume.v1"
                or meta.get("namespace") != namespace or meta.get("name") != mount["claimName"]
                or meta.get("deletionTimestamp") or spec.get("desiredState", "Active") != "Active"
                or not status.get("expiresAt")
                or datetime.fromisoformat(status["expiresAt"].replace("Z", "+00:00")) <= utcnow()
                or (status.get("phase") != "Ready" and not first_consumer_allowed(volume, namespace))):
            raise PermissionError(f"volume claim {mount['claimName']} is unavailable for mounting")


def operation_annotations(current, action, body):
    key = body.get("idempotencyKey")
    if not isinstance(key, str) or not 8 <= len(key) <= 128:
        raise ContractError("idempotencyKey must contain 8 to 128 characters")
    payload = {name: value for name, value in body.items() if name != "idempotencyKey"}
    digest = "sha256:" + hashlib.sha256(json.dumps([action, payload], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    annotations = current.get("metadata", {}).get("annotations", {})
    if annotations.get("tenancy.re8ch.com/last-operation-key") == key:
        if not hmac.compare_digest(annotations.get("tenancy.re8ch.com/last-operation-hash", ""), digest):
            raise PermissionError("idempotency key cannot be reused for a different operation")
        return None
    return {**annotations, "tenancy.re8ch.com/last-operation-key": key, "tenancy.re8ch.com/last-operation-hash": digest}


def registry_verification_ref(tenant, namespace):
    refs = []
    for item in kube().list("tenantserviceinstances", namespace):
        meta, spec, status = item["metadata"], item["spec"], item.get("status") or {}
        access = status.get("access") or {}
        reference = access.get("robotCredentialRef")
        if (spec.get("tenantRef") == tenant and spec.get("serviceClass") == "registry.harbor.v1"
                and spec.get("lifecycle") == "Requested" and not meta.get("deletionTimestamp")
                and status.get("phase") == "Ready" and meta.get("generation") is not None
                and status.get("observedGeneration") == meta["generation"]
                and access.get("project") == tenant and access.get("credentialVerified") is True
                and isinstance(reference, str) and reference.startswith(f"credential://harbor/{tenant}/")):
            refs.append(reference)
    if len(refs) != 1:
        raise PermissionError("one verified tenant registry robot is required")
    return refs[0]


def verify_image_policy(tenant, image, namespace):
    if not IMAGE_POLICY_URL or not IMAGE_POLICY_TOKEN:
        raise PermissionError("image policy verifier is unavailable")
    payload = {"tenant": tenant, "imageDigest": image, "credentialRef": registry_verification_ref(tenant, namespace)}
    request = urllib.request.Request(IMAGE_POLICY_URL + "/v1/images/verify", data=json.dumps(payload).encode(), method="POST", headers={"Authorization": f"Bearer {IMAGE_POLICY_TOKEN}", "Content-Type": "application/json", "Accept": "application/json"})
    request.headers.update(observation.headers())
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
    except (OSError, ValueError) as exc:
        raise PermissionError("image policy verification failed") from exc
    if not isinstance(result, dict) or result.get("verifiedImageDigest") != image:
        raise PermissionError("image verifier returned a different digest")
    policy = {key: result.get(key) is True for key in ("signatureVerified", "scanPassed", "sbomPresent", "provenancePresent")}
    if not all(policy.values()):
        raise PermissionError("image signature, scan, SBOM and provenance are required")
    return {"verifiedImageDigest": image, "digestVerified": True, **policy}


def claim_ready(claim, namespace):
    params = claim["spec"]["parameters"]
    name = resource_name(claim["metadata"]["name"])
    try:
        if claim["spec"]["capability"] == "storage.volume.v1":
            return kube().get("persistentvolumeclaims", name, namespace, "api/v1").get("status", {}).get("phase") == "Bound"
        if params["kind"] == "Deployment":
            value = kube().get("deployments", name, namespace, "apis/apps/v1")
            return value.get("status", {}).get("availableReplicas", 0) >= params["replicas"]
        value = kube().get("jobs", name, namespace, "apis/batch/v1")
        return value.get("status", {}).get("succeeded", 0) >= params["completions"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def release_claim(claim, namespace):
    if claim["spec"]["capability"] == "compute.workload.v1":
        name = resource_name(claim["metadata"]["name"])
        params = claim["spec"]["parameters"]
        if params["kind"] == "Deployment":
            kube().delete("deployments", name, namespace, "apis/apps/v1")
        else:
            kube().delete("jobs", name, namespace, "apis/batch/v1")
        kube().delete("networkpolicies", name, namespace, "apis/networking.k8s.io/v1")
        if params.get("exposure", {}).get("enabled"):
            kube().delete("services", name, namespace, "api/v1")
            kube().delete("httproutes", name, namespace, "apis/gateway.networking.k8s.io/v1")


def volume_observation(claim, namespace, released=False):
    """Report Kubernetes allocation without equating claim release to data deletion."""
    name = resource_name(claim["metadata"]["name"])
    try:
        pvc = kube().get("persistentvolumeclaims", name, namespace, "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        # A Retain PV can survive its PVC. Absence of the PVC is not proof of
        # backend reclamation, so never report its capacity as freed here.
        return {"state": "Unknown" if released else "Pending", "capacity": None,
                "persistentVolume": claim.get("status", {}).get("volumeAllocation", {}).get("persistentVolume")}
    phase = pvc.get("status", {}).get("phase")
    bound = phase == "Bound" and bool(pvc.get("spec", {}).get("volumeName"))
    if bound:
        pv_name = pvc["spec"]["volumeName"]
        pv = kube().get("persistentvolumes", pv_name, api="api/v1")
        claim_ref = pv.get("spec", {}).get("claimRef", {})
        pvc_uid = pvc.get("metadata", {}).get("uid")
        if not pvc_uid or (claim_ref.get("namespace"), claim_ref.get("name"), claim_ref.get("uid")) != (namespace, name, pvc_uid):
            raise PermissionError("bound volume claimRef does not match the tenant PVC")
        required = {"birfucate.re8ch.com/metered": "true", "tenant": claim["spec"]["tenantRef"],
                    "resource_ref": claim["metadata"]["uid"],
                    "tenancy.re8ch.com/claim-uid": claim["metadata"]["uid"]}
        labels = pv.get("metadata", {}).get("labels", {})
        if any(key in labels and labels[key] != value for key, value in required.items()):
            raise PermissionError("bound volume already has conflicting tenant attribution")
        missing = {key: value for key, value in required.items() if labels.get(key) != value}
        if missing:
            kube().patch("persistentvolumes", pv_name,
                         {"metadata": {"resourceVersion": pv["metadata"]["resourceVersion"], "labels": missing}},
                         api="api/v1")
    return {"state": "Retained" if released and bound else "Bound" if bound else "Pending",
            "capacity": pvc.get("status", {}).get("capacity", {}).get("storage") if bound else None,
            "persistentVolume": pvc.get("spec", {}).get("volumeName") if bound else None}


@observation.observed_phase("tenant.reconcile", service="tenant-control")
def reconcile_claim(claim):
    meta, spec = claim["metadata"], claim["spec"]
    namespace = meta["namespace"]
    existing = claim.get("status", {})
    normalized = normalize_stored_claim(claim, authenticated_tenant=spec["tenantRef"], harbor_project=harbor_project(spec["tenantRef"]))
    if normalized["spec"]["parameters"] != spec["parameters"]:
        raise ContractError("claim must contain the controller-normalized parameters")
    expires_at = existing.get("expiresAt")
    if not expires_at:
        created = datetime.fromisoformat(meta["creationTimestamp"].replace("Z", "+00:00"))
        expires_at = iso(created + timedelta(seconds=spec["ttlSeconds"]))
    expired = datetime.fromisoformat(expires_at.replace("Z", "+00:00")) <= utcnow()
    if spec.get("desiredState", "Active") == "Released" or expired:
        release_claim(claim, namespace)
        status = {**existing, "observedGeneration": meta.get("generation", 1), "phase": "Released", "expiresAt": expires_at, **binding_status(claim, namespace), "conditions": [condition("Ready", False, "ClaimReleased")]}
        status["endpoint"] = None
        if spec["capability"] == "storage.volume.v1":
            status["volumeAllocation"] = volume_observation(claim, namespace, released=True)
        kube().patch_status("tenantresourceclaims", meta["name"], status, namespace)
        return
    enforce_quota(spec["tenantRef"], normalized, meta["name"])
    validate_volume_mounts(normalized, namespace)
    image_policy = existing.get("imagePolicy", {})
    if spec["capability"] == "compute.workload.v1" and image_policy.get("verifiedImageDigest") != spec["parameters"]["imageDigest"]:
        image_policy = verify_image_policy(spec["tenantRef"], spec["parameters"]["imageDigest"], namespace)
    pull_secret = image_pull_secret(spec["tenantRef"]) if spec["capability"] == "compute.workload.v1" else "tenant-harbor-pull"
    for resource in render_resources(claim, namespace, pull_secret):
        kube().apply(resource)
    if spec["capability"] == "compute.workload.v1" and not spec["parameters"].get("exposure", {}).get("enabled"):
        name = resource_name(meta["name"])
        kube().delete("services", name, namespace, "api/v1")
        kube().delete("httproutes", name, namespace, "apis/gateway.networking.k8s.io/v1")
    ready = claim_ready(claim, namespace)
    expiring = datetime.fromisoformat(expires_at.replace("Z", "+00:00")) - utcnow() <= timedelta(seconds=min(300, max(60, spec["ttlSeconds"] // 10)))
    phase = "Expiring" if ready and expiring else "Ready" if ready else "Provisioning"
    status = {**existing, "observedGeneration": meta.get("generation", 1), "phase": phase, "expiresAt": expires_at, "runtimeNamespaceRef": namespace, "imagePolicy": image_policy, **binding_status(claim, namespace), "conditions": [condition("Ready", ready, "ClaimExpiring" if ready and expiring else "ChildrenReady" if ready else "ChildrenProvisioning")]}
    if spec["capability"] == "storage.volume.v1":
        status["volumeAllocation"] = volume_observation(claim, namespace)
    if spec["capability"] == "compute.workload.v1" and not spec["parameters"].get("exposure", {}).get("enabled"):
        status["endpoint"] = None
    kube().patch_status("tenantresourceclaims", meta["name"], status, namespace)


def reconcile_loop():
    while True:
        try:
            if not kube().claim_lease():
                time.sleep(5)
                continue
            for plural in ("tenantidentitybindings",):
                for item in kube().list(plural):
                    meta = item["metadata"]
                    status = {"observedGeneration": meta.get("generation", 1), "operationId": "op_" + hashlib.sha256(meta["uid"].encode()).hexdigest()[:24],
                              "conditions": [condition("Ready", True, "DeclarationAccepted")]}
                    if item.get("status", {}).get("observedGeneration") != status["observedGeneration"]:
                        kube().patch_status(plural, meta["name"], status)
            tenants = {item["metadata"]["name"]: item for item in kube().list("tenants") if item.get("spec", {}).get("lifecycle") == "Active"}
            for item in kube().list("tenantnamespaces"):
                try:
                    reconcile_tenant_namespace(item, tenants)
                except Exception as exc:
                    status = {"observedGeneration": item["metadata"].get("generation", 1), "operationId": "op_" + hashlib.sha256(item["metadata"]["uid"].encode()).hexdigest()[:24], "phase": "Failed", "reason": str(exc)[:1024], "conditions": [condition("Ready", False, "ReconcileFailed", str(exc))]}
                    kube().patch_status("tenantnamespaces", item["metadata"]["name"], status)
            namespace_items = kube().list("tenantnamespaces")
            for tenant_ref, tenant in tenants.items():
                managed = sorted(item["spec"]["namespaceName"] for item in namespace_items if item.get("spec", {}).get("tenantRef") == tenant_ref and item.get("spec", {}).get("operation") == "EnsurePresent")
                meta = tenant["metadata"]
                policy = namespace_policy(tenant_ref)
                namespaces_ready = not policy["allowCreate"] or policy["defaultNamespace"] in managed
                status = {"observedGeneration": meta.get("generation", 1), "operationId": "op_" + hashlib.sha256(meta["uid"].encode()).hexdigest()[:24], "managedNamespaces": managed, "conditions": [condition("Ready", namespaces_ready, "NamespacesReady" if namespaces_ready else "DefaultNamespacePending")]}
                if tenant.get("status", {}).get("observedGeneration") != status["observedGeneration"] or tenant.get("status", {}).get("managedNamespaces") != managed:
                    kube().patch_status("tenants", tenant_ref, status)
                claim_namespaces = set(managed)
                legacy = tenant.get("spec", {}).get("runtimeNamespaceRef")
                if legacy:
                    claim_namespaces.add(legacy)
                for namespace in claim_namespaces:
                    for claim in kube().list("tenantresourceclaims", namespace):
                        try:
                            reconcile_claim(claim)
                        except Exception as exc:
                            status = {**claim.get("status", {}), "observedGeneration": claim["metadata"].get("generation", 1), "phase": "Failed", "conditions": [condition("Ready", False, "ReconcileFailed", str(exc))]}
                            kube().patch_status("tenantresourceclaims", claim["metadata"]["name"], status, namespace)
                    for instance in kube().list("tenantserviceinstances", namespace):
                        try:
                            reconcile_among_clusters_instance(instance)
                        except Exception as exc:
                            status = {**instance.get("status", {}), "observedGeneration": instance["metadata"].get("generation", 1), "phase": "Failed", "conditions": [condition("Ready", False, "ReconcileFailed", str(exc))]}
                            kube().patch_status("tenantserviceinstances", instance["metadata"]["name"], status, namespace)
            # Personal owners share one runtime policy, but each has its own
            # namespace and resource reconciliation scope.
            for item in namespace_items:
                spec = item.get("spec", {})
                owner = spec.get("tenantRef", "")
                if owner in tenants or not PERSONAL_OWNER_RE.fullmatch(owner) or spec.get("operation") != "EnsurePresent":
                    continue
                namespace = spec.get("namespaceName")
                if not isinstance(namespace, str) or item.get("status", {}).get("phase") != "Ready":
                    continue
                for claim in kube().list("tenantresourceclaims", namespace):
                    try:
                        if claim.get("spec", {}).get("tenantRef") != owner:
                            raise PermissionError("claim owner does not match its namespace")
                        reconcile_claim(claim)
                    except Exception as exc:
                        status = {**claim.get("status", {}), "observedGeneration": claim["metadata"].get("generation", 1), "phase": "Failed", "conditions": [condition("Ready", False, "ReconcileFailed", str(exc))]}
                        kube().patch_status("tenantresourceclaims", claim["metadata"]["name"], status, namespace)
                for instance in kube().list("tenantserviceinstances", namespace):
                    try:
                        if instance.get("spec", {}).get("tenantRef") != owner:
                            raise PermissionError("service owner does not match its namespace")
                        reconcile_among_clusters_instance(instance)
                    except Exception as exc:
                        status = {**instance.get("status", {}), "observedGeneration": instance["metadata"].get("generation", 1), "phase": "Failed", "conditions": [condition("Ready", False, "ReconcileFailed", str(exc))]}
                        kube().patch_status("tenantserviceinstances", instance["metadata"]["name"], status, namespace)
        except Exception as exc:
            LOG.exception("reconcile iteration failed: %s", exc)
        time.sleep(10)


def organization_dependencies(tenant_ref, authorization):
    """Conservative archive preflight against runtime authority, never cached Git."""
    if not TENANT_NAME_RE.fullmatch(tenant_ref) or len(tenant_ref) > 80:
        raise ValueError("invalid organization reference")
    if not authorization.startswith("Bearer ") or len(authorization) > 16400:
        raise PermissionError("admin login session required")
    request = urllib.request.Request(
        IDENTITY_REST_URL + "/rpc/platform_session_entitlement", data=b"{}", method="POST",
        headers={"Authorization": authorization, "Content-Type": "application/json"})
    request.headers.update(observation.headers())
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            grant = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403}:
            raise PermissionError("admin login session required") from None
        raise RuntimeError("identity authority unavailable") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise RuntimeError("identity authority unavailable") from None
    if not isinstance(grant, dict) or grant.get("platformAdmin") is not True or not grant.get("sessionId") or not grant.get("subject"):
        raise PermissionError("admin login session required")
    counts = {}
    # Retained declarations also block deletion: a Released claim can still own
    # retained data. The managed namespace/Tenant must be removed by its normal
    # lifecycle workflow before identity deletion. Do not add cluster-wide claim
    # permissions: claims are scoped to these controller-owned namespaces.
    for plural in ("tenants", "tenantnamespaces", "tenantidentitybindings", "tenantserviceinstances"):
        count = sum(1 for item in kube().list(plural)
                    if (item.get("metadata", {}).get("name") == tenant_ref if plural == "tenants"
                        else item.get("spec", {}).get("tenantRef") == tenant_ref))
        if count:
            counts[plural] = count
    for plural in ("namespaces", "persistentvolumes"):
        count = sum(1 for item in kube().list(plural, api="api/v1")
                    if tenant_ref in (item.get("metadata", {}).get("labels", {}).get("tenancy.re8ch.com/tenant"),
                                      item.get("metadata", {}).get("labels", {}).get("tenant"))
                    or (plural == "namespaces" and item.get("metadata", {}).get("name") == tenant_ref))
        if count:
            counts[plural] = count
    return {"tenantRef": tenant_ref, "canArchive": tenant_ref != "admin" and not counts, "dependencies": counts}


@observation.observed_phase("tenant.auth")
def service_token_matches(actual, expected):
    matched = hmac.compare_digest(actual, expected)
    if not matched:
        observation.failure(error_category="authorization")
    return matched


@observation.observed_phase("tenant.auth")
def post_caller(handler, path):
    caller = handler.headers.get("X-Tenant-Caller", "")
    if caller not in ALLOWED_CALLERS:
        handler.send_json(401, {"error": "unauthorized"}); return None
    if path != "/v1/resolve" and caller != "tenant":
        handler.send_json(404, {"error": "not_found"}); return None
    if path != "/v1/resolve" and (not CLAIM_SERVICE_TOKEN or not service_token_matches(handler.headers.get("X-Tenant-Service-Token", ""), CLAIM_SERVICE_TOKEN)):
        handler.send_json(401, {"error": "unauthorized"}); return None
    return caller


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, value):
        observation.status(status)
        body = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if operation_id := observation.headers().get("X-Re8ch-Operation-Id"):
            self.send_header("X-Re8ch-Operation-Id", operation_id)
        self.end_headers()
        self.wfile.write(body)

    @observation.observed_http("tenant-control")
    def do_GET(self):
        if self.path == "/metrics":
            payload, content_type, status = observation.metrics(self.headers.get("Accept", ""))
            observation.status(status)
            self.send_response(status); self.send_header("Content-Type", content_type); self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload)
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/.well-known/invocation-jwks.json":
            try:
                self.send_json(200, invocation_issuer().key_ring.jwks())
            except Exception:
                self.send_json(503, {"error": "signing_keys_unavailable"})
            return
        if path == "/livez": self.send_json(200, {"status": "ok"}); return
        if path == "/readyz":
            try:
                kube().list("tenants")
                kube().get("leases", LEASE_NAME, NAMESPACE, "apis/coordination.k8s.io/v1")
                self.send_json(200, {"status": "ready"})
            except Exception: self.send_json(503, {"status": "not-ready"})
            return
        if path.startswith("/v1/organization-dependencies/"):
            try:
                result = organization_dependencies(path.removeprefix("/v1/organization-dependencies/"), self.headers.get("Authorization", ""))
                self.send_json(200, result)
            except PermissionError:
                self.send_json(403, {"error": "admin login session required"})
            except ValueError:
                self.send_json(400, {"error": "invalid dependency request"})
            except Exception:
                self.send_json(503, {"error": "dependency authority unavailable"})
            return
        service_token = self.headers.get("X-Tenant-Service-Token", "")
        caller = self.headers.get("X-Tenant-Caller", "")
        if path == "/v1/tenants":
            if caller != "admin" or self.headers.get("X-Tenant-Ref", "") != "admin" or not CLAIM_SERVICE_TOKEN or not service_token_matches(service_token, CLAIM_SERVICE_TOKEN):
                self.send_json(403, {"error": "protected admin tenant is required"}); return
            try:
                items = []
                for item in kube().list("tenants"):
                    meta, spec, status = item.get("metadata", {}), item.get("spec", {}), item.get("status", {})
                    ready = next((c for c in status.get("conditions", []) if c.get("type") == "Ready"), None)
                    items.append({
                        "tenantRef": meta.get("name"), "displayName": spec.get("displayName"),
                        "visibility": spec.get("visibility", "Private"), "state": spec.get("lifecycle"),
                        "defaultNamespace": (spec.get("namespacePolicy") or {}).get("defaultNamespace") or spec.get("runtimeNamespaceRef"),
                        "managedNamespaces": status.get("managedNamespaces", []),
                        "runtimeNamespaceRef": spec.get("runtimeNamespaceRef"),
                        "ready": bool(ready and ready.get("status") == "True"),
                        "observedGeneration": status.get("observedGeneration"),
                    })
                self.send_json(200, {"items": items}); return
            except Exception as exc:
                LOG.exception("tenant inventory read failed: %s", exc)
                self.send_json(503, {"error": "tenant inventory is unavailable"}); return
        if caller == "tenant" and path == "/v1/namespaces" and CLAIM_SERVICE_TOKEN and service_token_matches(service_token, CLAIM_SERVICE_TOKEN):
            tenant = self.headers.get("X-Tenant-Ref", "")
            items = [item for item in kube().list("tenantnamespaces") if item.get("spec", {}).get("tenantRef") == tenant]
            self.send_json(200, {"items": items}); return
        if caller == "tenant" and path == "/v1/capabilities" and CLAIM_SERVICE_TOKEN and service_token_matches(service_token, CLAIM_SERVICE_TOKEN):
            tenant = self.headers.get("X-Tenant-Ref", "")
            try:
                response = {"tenantRef": tenant, "grants": tenant_grant_projection(tenant),
                            "limits": {"maxPublicEndpoints": tenant_public_endpoint_limit(tenant)}}
                if tenant == "admin":
                    response["systemAccess"] = tenant_system_access_projection(tenant)
                self.send_json(200, response); return
            except PermissionError as exc:
                self.send_json(403, {"error": str(exc)}); return
        if caller == "tenant" and path.startswith("/v1/services") and CLAIM_SERVICE_TOKEN and service_token_matches(service_token, CLAIM_SERVICE_TOKEN):
            try:
                tenant = self.headers["X-Tenant-Ref"]
                namespace = runtime_namespace(tenant)
                suffix = path.removeprefix("/v1/services").strip("/")
                if suffix == "catalog":
                    among_clusters_spec(tenant, "catalog", {"serviceClass": "network.among-clusters.v1", "planRef": "private", "parameters": {"sourceClusterRef": "artc", "destinationClusterRefs": ["re8ch"], "serviceRefs": ["network.egress.mihomo"]}})
                    self.send_json(200, {"serviceClass": "network.among-clusters.v1", "plans": ["private", "metered-egress"], "serviceRefs": ["network.egress.mihomo"]}); return
                values = [item for item in kube().list("tenantserviceinstances", namespace) if item.get("spec", {}).get("tenantRef") == tenant and item.get("spec", {}).get("serviceClass") in PROVIDER_SERVICE_CLASSES | {"network.among-clusters.v1"}]
                if suffix:
                    value = next((item for item in values if item.get("metadata", {}).get("name") == suffix), None)
                    if not value:
                        self.send_json(404, {"error": "service instance not found"}); return
                    self.send_json(200, value); return
                self.send_json(200, {"items": values}); return
            except PermissionError as exc:
                self.send_json(403, {"error": str(exc)}); return
            except Exception as exc:
                self.send_json(400, {"error": str(exc)}); return
        if not path.startswith("/v1/claims") or caller != "tenant" or not CLAIM_SERVICE_TOKEN or not service_token_matches(service_token, CLAIM_SERVICE_TOKEN):
            self.send_json(404, {"error": "not_found"}); return
        try:
            tenant = self.headers["X-Tenant-Ref"]
            namespace = runtime_namespace(tenant)
            suffix = path.removeprefix("/v1/claims").strip("/")
            try:
                kube().get("namespaces", namespace, api="api/v1")
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
                self.send_json(404 if suffix else 200, {"error": "claim_not_found"} if suffix else {"items": []})
                return
            if suffix:
                value = kube().get("tenantresourceclaims", suffix, namespace)
                if value.get("spec", {}).get("tenantRef") != tenant:
                    raise PermissionError("claim is outside the authenticated tenant")
                self.send_json(200, value)
            else:
                values = [item for item in kube().list("tenantresourceclaims", namespace) if item.get("spec", {}).get("tenantRef") == tenant]
                self.send_json(200, {"items": values})
        except KeyError:
            self.send_json(400, {"error": "tenant context is required"})
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except urllib.error.HTTPError as exc:
            self.send_json(exc.code, {"error": "claim_not_found" if exc.code == 404 else "cluster_api_error"})
        except Exception as exc:
            self.send_json(400, {"error": str(exc)})
        return

    @observation.observed_http("tenant-control")
    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        caller = post_caller(self, path)
        if caller is None:
            return
        mutation_locked = (path.startswith("/v1/claims") and path != "/v1/claims/plan") or (path.startswith("/v1/services") and path != "/v1/services/plan")
        if mutation_locked:
            CLAIM_MUTATION_LOCK.acquire()
        try:
            size = min(int(self.headers.get("Content-Length", "0")), 131072)
            body = json.loads(self.rfile.read(size))
            if path == "/v1/resolve":
                issuer = str(body["issuer"])
                subject_hash = str(body.get("subjectHash") or "")
                groups = body.get("groups") or []
                if subject_hash and not subject_hash.startswith("sha256:"): raise ValueError()
                if not isinstance(groups, list) or len(groups) > 128 or any(not isinstance(group, str) or len(group) > 256 for group in groups): raise ValueError()
                if not subject_hash and not groups: raise ValueError()
                requested_tenant = str(body.get("tenantRef") or "")
                default_tenant = str(body.get("defaultTenant") or "")
                if any(value and not TENANT_NAME_RE.fullmatch(value) for value in (requested_tenant, default_tenant)): raise ValueError()
                self.send_json(200, resolve(issuer, subject_hash, groups, caller=caller, requested_tenant=requested_tenant, default_tenant=default_tenant))
                return
            if path == "/v1/resolve-supabase":
                self.send_json(200, resolve_supabase_membership(body.get("accessToken"), body.get("tenantRef")))
                return
            if path == "/v1/invocation-tokens":
                try:
                    issued = invocation_issuer().issue(body)
                    LOG.info("invocation token issued jti=%s binding=%s active_org=%s owner_org=%s",
                             issued["claims"]["jti"], issued["claims"]["binding_ref"],
                             issued["claims"]["active_org_ref"], issued["claims"]["owner_org_ref"])
                    issued.pop("claims", None)
                    self.send_json(200, issued)
                except PermissionError:
                    self.send_json(403, {"error": "invocation_not_authorized"})
                except ValueError:
                    self.send_json(400, {"error": "invalid_invocation_request"})
                except Exception:
                    LOG.exception("invocation authority unavailable")
                    self.send_json(503, {"error": "invocation_authority_unavailable"})
                return
            tenant = self.headers["X-Tenant-Ref"]
            namespace = runtime_namespace(tenant)
            if path == "/v1/namespaces":
                namespace = str(body["namespaceName"])
                policy = validate_tenant_namespace(tenant, namespace, "EnsurePresent")
                ttl = body.get("ttlSeconds")
                if ttl is not None and (type(ttl) is not int or not 300 <= ttl <= 604800):
                    raise ValueError("ttlSeconds must be an integer from 300 to 604800")
                if ttl is not None and namespace == policy["defaultNamespace"]:
                    raise PermissionError("the tenant default namespace cannot expire")
                active = [item for item in kube().list("tenantnamespaces") if item.get("spec", {}).get("tenantRef") == tenant and item.get("spec", {}).get("operation") == "EnsurePresent"]
                if namespace not in {item["spec"]["namespaceName"] for item in active} and len(active) >= policy["maxNamespaces"]:
                    raise PermissionError("tenant namespace quota exceeded")
                name = tenant_namespace_name(tenant, namespace)
                desired = {"apiVersion": f"{GROUP}/{VERSION}", "kind": "TenantNamespace", "metadata": {"name": name, "labels": {"tenancy.re8ch.com/tenant": tenant}}, "spec": {"tenantRef": tenant, "namespaceName": namespace, "operation": "EnsurePresent"}}
                if ttl is not None:
                    desired["spec"]["expiresAt"] = iso(utcnow() + timedelta(seconds=ttl))
                try:
                    value = kube().create("tenantnamespaces", desired)
                except urllib.error.HTTPError as exc:
                    if exc.code != 409:
                        raise
                    current = kube().get("tenantnamespaces", name)
                    if current.get("spec", {}).get("operation") != "EnsurePresent" or namespace_expired(current.get("spec", {})):
                        self.send_json(409, {"error": "namespace is deleting or expired"})
                        return
                    update = {"operation": "EnsurePresent"}
                    if ttl is not None:
                        update["expiresAt"] = desired["spec"]["expiresAt"]
                    value = kube().patch("tenantnamespaces", name, {"spec": update})
                self.send_json(202, value)
                return
            if path in {"/v1/services/plan", "/v1/services"}:
                request = body.get("spec") or {}
                name = str(body.get("name") or "")
                service_class = request.get("serviceClass")
                require_ledger_request_role(self.headers, tenant, service_class)
                require_tenant_grant(tenant, service_class)
                if service_class in PROVIDER_SERVICE_CLASSES:
                    parameters = provider_service_spec(tenant, name, request)
                    adapter, access_unit = {
                        "registry.harbor.v1": ("harbor-project-rbac", "ProjectMembershipRobot"),
                        "observability.grafana.v1": ("grafana-access", "OrganizationFolderDatasourceGrant"),
                        "database.postgresql.shared.v1": postgresql_access(tenant, name),
                        "ai.model-gateway.v1": ("litellm-team-policy", "VirtualKeyTeamModelPolicy"),
                        "collaboration.stalwart.v1": ("stalwart-account", "OrganizationUserMailbox"),
                        "sandbox.runtime.v1": ("cubesandbox-runtime", "SandboxRuntimePool"),
                        "application.ledger.v1": ("existing-ledger-access", "ExistingServiceEndpointGrant"),
                        "application.agent-rendering.v1": ("existing-agent-rendering-access", "ExistingServiceEndpointGrant"),
                        "integration.github.enterprise-governance.v1": ("github-enterprise-governance-workflow", "GitHubEnterpriseGovernanceCapability"),
                        "infrastructure.ssh-broker.v1": ("re8ch-ssh-broker", "AuditedSSHBrokerCapability"),
                    }[service_class]
                    intent = {"adapter": adapter, "accessUnit": access_unit, "resourceRef": f"service://{tenant}/{name}", "tenantRef": tenant, "credentialMaterialReturned": False}
                else:
                    parameters = among_clusters_spec(tenant, name, request)
                    intent = {"adapter": "among-clusters-access", "accessUnit": "AuthenticatedClusterLink", "bindings": ["link:authenticated", "grant:service-import"], "resourceRef": f"service://{tenant}/{name}", "tenantRef": tenant, "credentialMaterialReturned": False}
                if path.endswith("/plan"):
                    self.send_json(200, {"decision": "preview", "tenantRef": tenant, "resourceRef": intent["resourceRef"], "requestHash": "sha256:" + hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":")).encode()).hexdigest(), "intent": intent, "credentialMaterialReturned": False})
                    return
                key = str(body.get("idempotencyKey") or "")
                if not 8 <= len(key) <= 128:
                    raise PermissionError("idempotencyKey must contain 8 to 128 characters")
                namespace = runtime_namespace(tenant)
                adopted_postgresql = service_class == "database.postgresql.shared.v1" and (tenant, name) in ADOPTED_POSTGRESQL_INSTANCES
                if service_class in PROVIDER_SERVICE_CLASSES and not allows_multiple_instances(tenant, service_class) and not adopted_postgresql:
                    existing = [item for item in kube().list("tenantserviceinstances", namespace) if item.get("spec", {}).get("tenantRef") == tenant and item.get("spec", {}).get("serviceClass") == service_class and item.get("metadata", {}).get("name") != name and item.get("status", {}).get("phase") != "Deleted"]
                    if service_class == "registry.harbor.v1":
                        project = parameters["project"]
                        existing = [item for item in existing
                                    if item.get("spec", {}).get("parameters", {}).get("project", harbor_project(tenant)) == project]
                    if existing:
                        if service_class == "registry.harbor.v1":
                            raise PermissionError("one active Harbor Registry instance per tenant and project is allowed")
                        raise PermissionError("one active provider service instance per tenant and class is allowed")
                desired_state = request.get("desiredState", "Ready")
                lifecycle = {"Ready": "Requested", "Suspended": "Suspended", "Deleted": "Deleting"}.get(desired_state)
                if not lifecycle:
                    raise PermissionError("invalid desired state")
                desired = {"apiVersion": f"{GROUP}/{VERSION}", "kind": "TenantServiceInstance", "metadata": {"name": name, "namespace": namespace, "labels": {"tenancy.re8ch.com/tenant": tenant}, "annotations": {"tenancy.re8ch.com/idempotency-key": key}}, "spec": {"tenantRef": tenant, "serviceClass": service_class, "plan": request["planRef"], "lifecycle": lifecycle, "parameters": parameters}}
                try:
                    value = kube().create("tenantserviceinstances", desired, namespace)
                except urllib.error.HTTPError as exc:
                    if exc.code != 409:
                        raise
                    value = kube().get("tenantserviceinstances", name, namespace)
                    if value.get("spec", {}).get("tenantRef") != tenant or value.get("metadata", {}).get("annotations", {}).get("tenancy.re8ch.com/idempotency-key") != key:
                        raise PermissionError("service name is already bound to another idempotency key")
                    if value.get("spec", {}).get("serviceClass") != service_class or value.get("spec", {}).get("parameters") != parameters or value.get("spec", {}).get("plan") != request["planRef"]:
                        raise PermissionError("idempotency key cannot be reused for a different service")
                if service_class in PROVIDER_SERVICE_CLASSES and not value.get("status", {}).get("phase"):
                    kube().patch_status("tenantserviceinstances", name, {"observedGeneration": 0, "phase": "Pending", "conditions": [condition("Ready", False, "AwaitingProviderReconcile")]}, namespace)
                self.send_json(202, {"operationId": "op_" + hashlib.sha256((tenant + name + key).encode()).hexdigest()[:24], "tenantRef": tenant, "resourceRef": intent["resourceRef"], "state": "Provisioning", "intent": intent, "credentialMaterialReturned": False})
                return
            if path.startswith("/v1/services/") and path.endswith("/lifecycle"):
                name = path.removeprefix("/v1/services/").removesuffix("/lifecycle")
                key = str(body.get("idempotencyKey") or "")
                desired_state = str(body.get("desiredState") or "")
                if not 8 <= len(key) <= 128:
                    raise PermissionError("idempotencyKey must contain 8 to 128 characters")
                lifecycle = {"Ready": "Requested", "Suspended": "Suspended", "Deleted": "Deleting"}.get(desired_state)
                if not lifecycle:
                    raise PermissionError("invalid desired state")
                namespace = runtime_namespace(tenant)
                current = kube().get("tenantserviceinstances", name, namespace)
                if current.get("spec", {}).get("tenantRef") != tenant or current.get("spec", {}).get("serviceClass") not in PROVIDER_SERVICE_CLASSES | {"network.among-clusters.v1"}:
                    raise PermissionError("service instance is outside the authenticated tenant")
                request = {"serviceClass": current["spec"]["serviceClass"], "planRef": current["spec"]["plan"], "parameters": current["spec"].get("parameters") or {}}
                require_ledger_request_role(self.headers, tenant, request["serviceClass"])
                if lifecycle == "Requested":
                    require_tenant_grant(tenant, request["serviceClass"])
                if request["serviceClass"] in PROVIDER_SERVICE_CLASSES:
                    if lifecycle == "Requested":
                        provider_service_spec(tenant, name, request)
                else:
                    among_clusters_spec(tenant, name, request)
                value = kube().patch("tenantserviceinstances", name, {"metadata": {"annotations": {"tenancy.re8ch.com/last-operation-key": key}}, "spec": {"lifecycle": lifecycle}}, namespace)
                self.send_json(202, {"operationId": "op_" + hashlib.sha256((tenant + name + key).encode()).hexdigest()[:24], "tenantRef": tenant, "resourceRef": f"service://{tenant}/{name}", "state": "Provisioning" if lifecycle == "Requested" else lifecycle, "credentialMaterialReturned": False})
                return
            if path == "/v1/claims/plan":
                result = plan(body["claim"], authenticated_tenant=tenant, harbor_project=harbor_project(tenant))
                require_tenant_grant(tenant, result["normalizedClaim"]["spec"]["capability"])
                enforce_quota(tenant, result["normalizedClaim"], result["normalizedClaim"]["metadata"]["name"])
                validate_volume_mounts(result["normalizedClaim"], namespace)
                self.send_json(200, result)
                return
            if path == "/v1/claims":
                result = plan(body["claim"], authenticated_tenant=tenant, harbor_project=harbor_project(tenant))
                require_tenant_grant(tenant, result["normalizedClaim"]["spec"]["capability"])
                if not hmac.compare_digest(str(body.get("claimHash", "")), result["claimHash"]):
                    raise PermissionError("claimHash does not match the normalized claim")
                normalized = result["normalizedClaim"]
                enforce_quota(tenant, normalized, normalized["metadata"]["name"])
                validate_volume_mounts(normalized, namespace)
                image_policy = {}
                if normalized["spec"]["capability"] == "compute.workload.v1":
                    image_policy = verify_image_policy(tenant, normalized["spec"]["parameters"]["imageDigest"], namespace)
                normalized["metadata"]["namespace"] = namespace
                normalized["metadata"]["labels"] = {"tenancy.re8ch.com/tenant": tenant, "birfucate.re8ch.com/metered": "true"}
                normalized["spec"]["desiredState"] = "Active"
                created_now = True
                try:
                    created = kube().create("tenantresourceclaims", normalized, namespace)
                except urllib.error.HTTPError as exc:
                    if exc.code != 409:
                        raise
                    created = kube().get("tenantresourceclaims", normalized["metadata"]["name"], namespace)
                    if created.get("spec", {}).get("idempotencyKey") != normalized["spec"]["idempotencyKey"]:
                        raise PermissionError("claim name is already bound to another idempotency key")
                    comparable = {key: value for key, value in created.get("spec", {}).items() if key != "desiredState"}
                    planned = {key: value for key, value in normalized["spec"].items() if key != "desiredState"}
                    if comparable != planned:
                        raise PermissionError("idempotency key cannot be reused for a different claim")
                    created_now = False
                if not created_now:
                    self.send_json(200, created)
                    return
                status = {"phase": "Pending", "claimHash": result["claimHash"], "expiresAt": iso(utcnow() + timedelta(seconds=normalized["spec"]["ttlSeconds"])), "runtimeNamespaceRef": namespace, "imagePolicy": image_policy, "conditions": [condition("Ready", False, "Accepted")]}
                kube().patch_status("tenantresourceclaims", normalized["metadata"]["name"], status, namespace)
                self.send_json(201, {**created, "status": status})
                return
            suffix = path.removeprefix("/v1/claims/").split("/")
            if len(suffix) != 2 or suffix[1] not in {"update", "renew", "cancel"}:
                self.send_json(404, {"error": "not_found"}); return
            name, action = suffix
            current = kube().get("tenantresourceclaims", name, namespace)
            if current.get("spec", {}).get("tenantRef") != tenant:
                raise PermissionError("claim is outside the authenticated tenant")
            annotations = operation_annotations(current, action, body)
            if annotations is None:
                self.send_json(200, current)
                return
            if action == "cancel":
                value = kube().patch("tenantresourceclaims", name, {"metadata": {"annotations": annotations}, "spec": {"desiredState": "Released"}}, namespace)
            elif action == "renew":
                require_tenant_grant(tenant, current["spec"]["capability"])
                ttl = int(body.get("ttlSeconds", current["spec"]["ttlSeconds"]))
                if not 300 <= ttl <= 2_592_000:
                    raise ContractError("ttlSeconds is outside the renewable range")
                value = kube().patch("tenantresourceclaims", name, {"metadata": {"annotations": annotations}, "spec": {"ttlSeconds": ttl}}, namespace)
                kube().patch_status("tenantresourceclaims", name, {**current.get("status", {}), "expiresAt": iso(utcnow() + timedelta(seconds=ttl)), "phase": "Updating"}, namespace)
            else:
                project = harbor_project(tenant)
                proposed = validate_update(current, body["claim"], authenticated_tenant=tenant, harbor_project=project)
                require_tenant_grant(tenant, proposed["spec"]["capability"])
                result = plan(body["claim"], authenticated_tenant=tenant, harbor_project=project)
                if not hmac.compare_digest(str(body.get("claimHash", "")), result["claimHash"]):
                    raise PermissionError("claimHash does not match the normalized claim")
                enforce_quota(tenant, proposed, name)
                validate_volume_mounts(proposed, namespace)
                image_policy = current.get("status", {}).get("imagePolicy", {})
                if proposed["spec"]["capability"] == "compute.workload.v1" and proposed["spec"]["parameters"]["imageDigest"] != current["spec"]["parameters"]["imageDigest"]:
                    image_policy = verify_image_policy(tenant, proposed["spec"]["parameters"]["imageDigest"], namespace)
                value = kube().patch("tenantresourceclaims", name, {"metadata": {"annotations": annotations}, "spec": proposed["spec"]}, namespace)
                kube().patch_status("tenantresourceclaims", name, {**current.get("status", {}), "phase": "Updating", "claimHash": result["claimHash"], "imagePolicy": image_policy}, namespace)
            self.send_json(200, value)
        except TenantAuthorityUnavailable: self.send_json(503, {"error": "tenant_authority_unavailable"})
        except PermissionError as exc: self.send_json(403, {"error": str(exc)})
        except ContractError as exc: self.send_json(422, {"error": str(exc)})
        except urllib.error.HTTPError as exc: self.send_json(exc.code, {"error": "cluster_api_error"})
        except Exception as exc: self.send_json(400, {"error": str(exc) or "invalid_request"})
        finally:
            if mutation_locked:
                CLAIM_MUTATION_LOCK.release()

    @observation.observed_http("tenant-control")
    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path
        service_token = self.headers.get("X-Tenant-Service-Token", "")
        if not path.startswith("/v1/namespaces/") or self.headers.get("X-Tenant-Caller") != "tenant" or not CLAIM_SERVICE_TOKEN or not service_token_matches(service_token, CLAIM_SERVICE_TOKEN):
            self.send_json(404, {"error": "not_found"}); return
        try:
            tenant = self.headers["X-Tenant-Ref"]
            namespace = urllib.parse.unquote(path.removeprefix("/v1/namespaces/"))
            policy = validate_tenant_namespace(tenant, namespace, "EnsureAbsent")
            if namespace == policy["defaultNamespace"]:
                raise PermissionError("the tenant default namespace cannot be deleted")
            name = tenant_namespace_name(tenant, namespace)
            current = kube().get("tenantnamespaces", name)
            if current.get("spec", {}).get("tenantRef") != tenant or current.get("spec", {}).get("namespaceName") != namespace:
                raise PermissionError("namespace is outside the authenticated tenant")
            value = kube().patch("tenantnamespaces", name, {"spec": {"operation": "EnsureAbsent"}})
            self.send_json(202, value)
        except KeyError:
            self.send_json(400, {"error": "tenant context is required"})
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except urllib.error.HTTPError as exc:
            self.send_json(exc.code, {"error": "namespace_not_found" if exc.code == 404 else "cluster_api_error"})
        except Exception as exc:
            self.send_json(400, {"error": str(exc)})

    def log_message(self, *_): pass


if __name__ == "__main__":
    observation.initialize("tenant-control")
    KUBE = Kubernetes()
    if os.getenv("EIGHTI_INVOCATION_TLS_DIR"):
        import eighti_invocation
        eighti_invocation.start(invocation_issuer)
    threading.Thread(target=tenant_snapshot_loop, daemon=True).start()
    threading.Thread(target=reconcile_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
