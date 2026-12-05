#!/usr/bin/env python3
"""Streamable HTTP MCP facade for the typed Cloud Platform runtime."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from runtime import CloudPlatform, Identity, Inventory, OperationError, OperationRunner
import re8ch_observability as observation

HOST = os.getenv("LISTEN_HOST", "0.0.0.0")
PORT = int(os.getenv("LISTEN_PORT", "19443"))
SERVICE_TOKEN = os.getenv("SERVICE_API_TOKEN", "")
DEX_USERINFO = os.getenv("DEX_USERINFO_URL", "https://auth.re8ch.com/userinfo")
ADMIN_GROUP = os.getenv("ADMIN_GROUP", "re8ch:k8s-admins")
OAUTH_AUDIENCE = os.getenv("OAUTH_AUDIENCE", "re8ch-cloud-platform-tool")
PUBLIC_MCP_URL = os.getenv("PUBLIC_MCP_URL", "https://operate.tools.re8ch.com/cloud/mcp")
RESOURCE_METADATA_URL = "https://operate.tools.re8ch.com/.well-known/oauth-protected-resource/cloud/mcp"
ROOT = Path(os.getenv("CONFIG_ROOT", "/etc/re8ch-platform"))
WORKSPACE_ROOT = Path(os.getenv("WORKSPACE_ROOT", "/srv/service-backend"))

SCHEMAS: dict[str, dict[str, Any]] = {
    "clusters.list": {},
    "clusters.resolve": {"clusterRef": {"type": "string"}},
    "credentials.stalwart.authority.ensure": {"action": {"type": "string", "enum": ["discover", "seed", "revoke"], "default": "seed"}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "credentials.stalwart.ensure": {"apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "credentials.webmail-session.ensure": {"apply": {"type": "boolean", "default": False}},
    "credentials.litellm-openoauth.project": {"credentialRef": {"type": "string", "pattern": r"^credential://open-oauth/re8ch/[0-9a-f-]{36}$"}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "credentials.harbor-openoauth.project": {"credentialRef": {"type": "string", "pattern": r"^credential://open-oauth/re8ch/[0-9a-f-]{36}$"}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "credentials.grafana-openoauth.project": {"credentialRef": {"type": "string", "pattern": r"^credential://open-oauth/re8ch/[0-9a-f-]{36}$"}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "credentials.ledger-postgrest.project": {"credentialRef": {"type": "string", "pattern": r"^credential://postgres/ledger/ledger_pgrst/[0-9a-f]{20}$"}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "credentials.agent-federation-webhook.project": {"credentialRef": {"type": "string", "enum": ["credential://tenant-secret/re8ch/re8ch-default/agent-federation-webhook-source"]}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "credentials.agent-federation-collaboration-webhook.project": {"credentialRef": {"type": "string", "enum": ["credential://tenant-secret/re8ch/re8ch-default/agent-federation-collaboration-webhook-source"]}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "harbor.openoauth.reconcile": {"apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "harbor.openoauth.identity-migrate": {
        "bindings": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "object", "properties": {
            "userId": {"type": "integer", "minimum": 2},
            "subject": {"type": "string", "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"},
            "credentialRef": {"type": "string", "pattern": "^credential://harbor/[a-z0-9](?:[-a-z0-9]*[a-z0-9])?/[0-9a-f]{32}$"},
        }, "required": ["userId", "subject"], "additionalProperties": False}},
        "apply": {"type": "boolean", "default": False},
        "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
    },
    "plugin.capabilities.list": {},
    "plugin.operations.list": {"groupVersion": {"type": "string"}},
    "plugin.operation.read": {"groupVersion": {"type": "string"}, "operationId": {"type": "string"}, "schemaHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}, "parameters": {"type": "object"}},
    "plugin.operation.http-check": {"groupVersion": {"type": "string"}, "operationId": {"type": "string"}, "schemaHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}, "parameters": {"type": "object"}},
    "plugin.openapi.get": {"groupVersion": {"type": "string", "pattern": r"^(?:api/[a-z0-9]+|apis/[a-z0-9.-]+/[a-z0-9]+)$"}},
    "nodes.list": {},
    "nodes.get": {"name": {"type": "string"}},
    "nodes.reachability": {"name": {"type": "string"}},
    "node.ssh.exec": {"name": {"type": "string"}, "argv": {"type": "array", "items": {"type": "string"}}, "timeout": {"type": "integer", "minimum": 1, "maximum": 3600}},
    "kubectl.exec": {"argv": {"type": "array", "items": {"type": "string"}}, "stdin": {"type": "string"}, "timeout": {"type": "integer", "minimum": 1, "maximum": 3600}},
    "reconcile_control_plane_authentication_config": {"commitSha": {"type": "string", "pattern": "^[0-9a-f]{40}$"}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    "platform-root.access.apply": {"profile": {"type": "string", "enum": ["release-transaction-journal-access"]}, "digest": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"}, "apply": {"type": "boolean", "default": False}, "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
    **{f"kube.{resource}": {"namespace": {"type": "string"}, "name": {"type": "string"}, "labels": {"type": "string"}, "fields": {"type": "string"}} for resource in ("nodes", "namespaces", "pods", "deployments", "services", "endpoints", "secrets")},
    **{f"kube.resource.{verb}": {"resource": {"type": "string"}, "namespace": {"type": "string"}, "name": {"type": "string"}, "manifest": {"type": "object"}, "resourceVersion": {"type": "string"}, **({"dryRun": {"type": "boolean", "default": False}} if verb == "apply" else {})} for verb in ("get", "list", "watch", "apply", "patch", "delete")},
    "kube.events.query": {"namespace": {"type": "string"}, "involvedObject": {"type": "string"}, "reason": {"type": "string"}, "type": {"type": "string"}},
    "kube.events.watch": {"namespace": {"type": "string"}, "involvedObject": {"type": "string"}, "reason": {"type": "string"}, "type": {"type": "string"}},
    "workspace.list": {},
    "workspace.status": {},
    "workspace.scan": {},
    "workspace.doctor": {},
    "workspace.index": {"write": {"type": "boolean"}},
    "workspace.sync": {"write": {"type": "boolean"}},
    "workspace.context": {"module": {"type": "string"}, "query": {"type": "string"}},
    "workspace.memory-audit": {},
}

CLUSTER_TOOLS = {name for name in SCHEMAS if name.startswith("kube.")} | {"kubectl.exec", "nodes.list", "nodes.get", "credentials.litellm-openoauth.project", "credentials.harbor-openoauth.project", "credentials.grafana-openoauth.project", "credentials.agent-federation-webhook.project", "credentials.agent-federation-collaboration-webhook.project", "harbor.openoauth.reconcile", "harbor.openoauth.identity-migrate", "platform-root.access.apply"}
for cluster_tool in CLUSTER_TOOLS:
    SCHEMAS[cluster_tool] = {**SCHEMAS[cluster_tool], "clusterRef": {"type": "string"},
                            "clusterBindingDigest": {"type": "string", "pattern": "^[0-9a-f]{64}$"}}

from mihomos_capabilities import TOOLS as MIHOMOS_TOOLS
MIHOMOS_BY_NAME = {tool["name"]: tool for tool in MIHOMOS_TOOLS}
from anatomy_diff_operation import TOOL as ANATOMY_DIFF_TOOL, DELETE_TOOL as ANATOMY_DIFF_DELETE_TOOL
from cilium_cidr_operation import TOOL as CILIUM_CIDR_TOOL, DELETE_TOOL as CILIUM_CIDR_DELETE_TOOL
from network_native_mutations import BY_NAME as NETWORK_MUTATIONS
from stalwart_admin import TOOLS as STALWART_ADMIN_TOOLS, BY_NAME as STALWART_ADMIN_BY_NAME

GENERATED_PLUGIN_TOOLS = {
    item["name"]: item for item in json.loads(
        Path(__file__).with_name("plugin-operation-tools.json").read_text()
    )["tools"]
}
PRIVILEGED_TOOLS = {*STALWART_ADMIN_BY_NAME, *MIHOMOS_BY_NAME, ANATOMY_DIFF_TOOL["name"], ANATOMY_DIFF_DELETE_TOOL["name"], CILIUM_CIDR_TOOL["name"], CILIUM_CIDR_DELETE_TOOL["name"], *NETWORK_MUTATIONS, "plugin.operation.read", "plugin.operation.http-check", *GENERATED_PLUGIN_TOOLS}

WRITE_TOOLS = {"credentials.stalwart.authority.ensure", "credentials.stalwart.ensure", "credentials.webmail-session.ensure", "credentials.litellm-openoauth.project", "credentials.harbor-openoauth.project", "credentials.grafana-openoauth.project", "credentials.agent-federation-webhook.project", "credentials.agent-federation-collaboration-webhook.project", "credentials.ledger-postgrest.project", "harbor.openoauth.reconcile", "harbor.openoauth.identity-migrate", "platform-root.access.apply", "node.ssh.exec", "kubectl.exec", "reconcile_control_plane_authentication_config", "kube.resource.apply", "kube.resource.patch", "kube.resource.delete", "workspace.index", "workspace.sync"}


PRIVILEGED_TOOLS |= {"clusters.list", "clusters.resolve"}

REQUIRED = {
    "clusters.resolve": ["clusterRef"],
    "plugin.operations.list": ["groupVersion"],
    "plugin.operation.read": ["groupVersion", "operationId", "schemaHash"],
    "plugin.operation.http-check": ["groupVersion", "operationId", "schemaHash"],
    "plugin.openapi.get": ["groupVersion"],
    "nodes.get": ["name"], "nodes.reachability": ["name"], "node.ssh.exec": ["name", "argv"], "kubectl.exec": ["argv"], "reconcile_control_plane_authentication_config": ["commitSha"],
    "credentials.litellm-openoauth.project": ["credentialRef"],
    "credentials.harbor-openoauth.project": ["credentialRef"],
    "credentials.grafana-openoauth.project": ["credentialRef"],
    "credentials.ledger-postgrest.project": ["credentialRef"],
    "credentials.agent-federation-webhook.project": ["credentialRef"],
    "credentials.agent-federation-collaboration-webhook.project": ["credentialRef"],
    "platform-root.access.apply": ["profile", "digest"],
    "harbor.openoauth.identity-migrate": ["bindings"],
    **{f"kube.resource.{verb}": ["resource"] for verb in ("get", "list", "watch", "apply", "patch", "delete")},
}


def schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


def tool_list(identity: Identity) -> list[dict[str, Any]]:
    writable = ADMIN_GROUP in identity.groups
    result = []
    for name, properties in SCHEMAS.items():
        if name in WRITE_TOOLS | PRIVILEGED_TOOLS and not writable:
            continue
        description = ("Validate one bound native GET response with Schemathesis; returns checks only, not response contents. Admin only; no whole-operation acceptance claim."
                       if name == "plugin.operation.http-check" else f"RE8CH typed operation {name}")
        result.append({"name": name, "description": description, "inputSchema": schema(properties, REQUIRED.get(name))})
    if writable:
        result.extend(STALWART_ADMIN_TOOLS)
        result.extend(MIHOMOS_TOOLS)
        result.append(ANATOMY_DIFF_TOOL)
        result.append(ANATOMY_DIFF_DELETE_TOOL)
        result.extend({key: item[key] for key in ("name", "description", "inputSchema", "annotations", "_meta")}
                      for item in GENERATED_PLUGIN_TOOLS.values())
    return result


@observation.observed_phase("cloud.auth")
def authenticate(header: str, *, native_gitops: bool = False) -> Identity | None:
    if not header.startswith("Bearer "):
        return None
    token = header.removeprefix("Bearer ")
    if native_gitops:
        from native_gitops_auth import ISSUER as NATIVE_ISSUER, claimed_issuer, verify as verify_native
        try:
            native = verify_native(token)
            return Identity(native["sub"], tuple(native["groups"]))
        except ValueError:
            if claimed_issuer(token) == NATIVE_ISSUER:
                return None  # Never downgrade a rejected native identity to another realm.
    if SERVICE_TOKEN and token == SERVICE_TOKEN:
        return Identity("service:toolhive", (ADMIN_GROUP,))
    try:
        encoded = token.split(".")[1]
        token_claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        audience = token_claims.get("aud", [])
        audiences = {audience} if isinstance(audience, str) else set(audience)
        if OAUTH_AUDIENCE not in audiences:
            return None
        request = urllib.request.Request(
            DEX_USERINFO,
            headers={
                "Authorization": header,
                "Accept": "application/json",
                "User-Agent": "RE8CH-Cloud-Platform/1.0",
            },
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            claims = json.load(response)
        return Identity(str(claims["sub"]), tuple(claims.get("groups", [])))
    except Exception:
        return None


@observation.observed_phase("cloud.dispatch")
def dispatch(service: CloudPlatform, name: str, args: dict[str, Any], identity: Identity, *, _bound=False) -> Any:
    if name in WRITE_TOOLS | PRIVILEGED_TOOLS and ADMIN_GROUP not in identity.groups:
        raise OperationError("AUTHORIZATION_DENIED", name)
    if name == "clusters.list":
        return service.cluster_bindings().list()
    if name == "clusters.resolve":
        binding = service.cluster_bindings().resolve(args["clusterRef"])
        return {key: value for key, value in binding.items() if key != "brokerURL"}
    if name in CLUSTER_TOOLS and not _bound:
        if ADMIN_GROUP not in identity.groups:
            raise OperationError("AUTHORIZATION_DENIED", "managed cluster access requires platform administration")
        arguments = dict(args)
        ref = arguments.pop("clusterRef", "re8ch")
        expected = arguments.pop("clusterBindingDigest", None)
        if name == "kubectl.exec":
            target_flags = ("--server", "--kubeconfig", "--context", "--cluster", "--user", "--token", "--client-certificate", "--client-key", "--certificate-authority", "--insecure-skip-tls-verify", "--as", "--as-group", "--as-uid")
            if any(arg.split("=", 1)[0] in target_flags for arg in arguments.get("argv", [])):
                raise OperationError("INVALID_ARGUMENT", "kubectl cannot override a reviewed cluster target or identity")
        with service.for_cluster(ref, expected) as (bound, binding):
            result = dispatch(bound, name, arguments, identity, _bound=True)
            if isinstance(result, dict):
                result = {**result, "clusterRef": ref, "clusterBindingDigest": binding["bindingDigest"]}
            return result
    if name in STALWART_ADMIN_BY_NAME:
        from stalwart_admin import call
        return call(name, args, identity.subject)
    if name == "credentials.stalwart.authority.ensure":
        from stalwart_authority import call
        return call(service, args, identity.subject)
    if name == "credentials.stalwart.ensure":
        from stalwart_bootstrap import call
        return call(service, args, identity.subject)
    if name == "credentials.webmail-session.ensure":
        if set(args) - {"apply"} or not isinstance(args.get("apply", False), bool):
            raise OperationError("INVALID_ARGUMENT", "only boolean apply is accepted")
        return service.ensure_webmail_session_secret(apply=args.get("apply", False))
    if name == "credentials.litellm-openoauth.project":
        if set(args) - {"credentialRef", "apply", "planHash"}:
            raise OperationError("INVALID_ARGUMENT", "target overrides are forbidden")
        return service.project_litellm_openoauth_credential(
            args.get("credentialRef", ""), apply=args.get("apply", False), plan_hash=args.get("planHash", ""))
    if name in {"credentials.harbor-openoauth.project", "credentials.grafana-openoauth.project"}:
        if set(args) - {"credentialRef", "apply", "planHash"}:
            raise OperationError("INVALID_ARGUMENT", "target overrides are forbidden")
        target = name.split(".", 1)[1].split("-", 1)[0]
        return service.project_platform_openoauth_credential(
            args.get("credentialRef", ""), target, apply=args.get("apply", False), plan_hash=args.get("planHash", ""))
    if name == "credentials.ledger-postgrest.project":
        if set(args) - {"credentialRef", "apply", "planHash"}:
            raise OperationError("INVALID_ARGUMENT", "target overrides are forbidden")
        return service.project_ledger_postgrest_credential(
            args.get("credentialRef", ""), apply=args.get("apply", False),
            plan_hash=args.get("planHash", ""))
    if name == "credentials.agent-federation-webhook.project":
        if set(args) - {"credentialRef", "apply", "planHash"}:
            raise OperationError("INVALID_ARGUMENT", "target overrides are forbidden")
        return service.project_agent_federation_webhook_credential(
            args.get("credentialRef", ""), apply=args.get("apply", False), plan_hash=args.get("planHash", ""))
    if name == "credentials.agent-federation-collaboration-webhook.project":
        if set(args) - {"credentialRef", "apply", "planHash"}:
            raise OperationError("INVALID_ARGUMENT", "target overrides are forbidden")
        return service.project_agent_federation_collaboration_webhook_credential(
            args.get("credentialRef", ""), apply=args.get("apply", False), plan_hash=args.get("planHash", ""))
    if name == "platform-root.access.apply":
        if set(args) - {"profile", "digest", "apply", "planHash"} or not isinstance(args.get("apply", False), bool):
            raise OperationError("INVALID_ARGUMENT", "only fixed profile, digest, boolean apply and planHash are accepted")
        return service.apply_platform_root_access(
            args.get("profile", ""), args.get("digest", ""), apply=args.get("apply", False),
            plan_hash=args.get("planHash", ""))
    if name == "harbor.openoauth.reconcile":
        if set(args) - {"apply", "planHash"} or not isinstance(args.get("apply", False), bool):
            raise OperationError("INVALID_ARGUMENT", "only boolean apply and planHash are accepted")
        return service.reconcile_harbor_openoauth(
            apply=args.get("apply", False), plan_hash=args.get("planHash", ""))
    if name == "harbor.openoauth.identity-migrate":
        if set(args) - {"bindings", "apply", "planHash"} or not isinstance(args.get("apply", False), bool):
            raise OperationError("INVALID_ARGUMENT", "only bindings, boolean apply and planHash are accepted")
        return service.migrate_harbor_openoauth_identities(
            args.get("bindings", []), apply=args.get("apply", False), plan_hash=args.get("planHash", ""))
    if name == "plugin.operation.http-check":
        from plugin_http_conformance import conformance
        return conformance(service, args.get("groupVersion"), args.get("operationId"), args.get("schemaHash"), args.get("parameters"))
    if name in MIHOMOS_BY_NAME:
        from jsonschema import Draft202012Validator
        import mihomos_capabilities
        if list(Draft202012Validator(MIHOMOS_BY_NAME[name]["inputSchema"]).iter_errors(args)):
            raise OperationError("INVALID_ARGUMENT", "Arguments do not match the Mihomos tool schema")
        if name == "mihomos.workloads.list":
            return mihomos_capabilities.workloads(service)
        if name == "mihomos.controllers.list":
            return mihomos_capabilities.controllers(service)
        return mihomos_capabilities.controller_read(service, args["pod"], args["uid"], MIHOMOS_BY_NAME[name]["_meta"]["re8ch"]["operationId"], args.get("path"))
    if name == ANATOMY_DIFF_TOOL["name"]:
        from anatomy_diff_operation import call
        return call(service, args)
    if name == ANATOMY_DIFF_DELETE_TOOL["name"]:
        from anatomy_diff_operation import delete
        return delete(service, args)
    if name == CILIUM_CIDR_TOOL["name"]:
        from cilium_cidr_operation import create
        return create(service, args)
    if name == CILIUM_CIDR_DELETE_TOOL["name"]:
        from cilium_cidr_operation import delete
        return delete(service, args)
    if name in NETWORK_MUTATIONS:
        from network_native_mutations import call
        return call(service, name, args)
    if name in GENERATED_PLUGIN_TOOLS:
        import plugin_capabilities
        item = GENERATED_PLUGIN_TOOLS[name]
        return plugin_capabilities.read_operation(service, item["groupVersion"], item["operationId"], item["schemaHash"], args)
    if name in {"plugin.capabilities.list", "plugin.openapi.get", "plugin.operations.list", "plugin.operation.read"}:
        import plugin_capabilities
        if name == "plugin.capabilities.list":
            return plugin_capabilities.catalog(service)
        if name == "plugin.operations.list":
            return plugin_capabilities.operations(service, args.get("groupVersion"))
        if name == "plugin.operation.read":
            return plugin_capabilities.read_operation(service, args.get("groupVersion"), args.get("operationId"), args.get("schemaHash"), args.get("parameters"))
        return plugin_capabilities.openapi(service, args.get("groupVersion"))
    if name == "nodes.list":
        return service.nodes_list()
    if name == "nodes.get":
        return service.nodes_get(args["name"])
    if name == "nodes.reachability":
        return service.node_reachability(args["name"])
    if name == "node.ssh.exec":
        return service.node_ssh_exec(args["name"], args["argv"], args.get("timeout", 30))
    if name == "kubectl.exec":
        return service.kubectl_exec(args["argv"], stdin=args.get("stdin"), timeout=args.get("timeout", 30))
    if name == "reconcile_control_plane_authentication_config":
        if set(args) - {"commitSha", "apply", "planHash"} or not isinstance(args.get("apply", False), bool):
            raise OperationError("INVALID_ARGUMENT", "only commitSha, boolean apply and planHash are accepted")
        return service.reconcile_control_plane_authentication_config(args["commitSha"], apply=args.get("apply", False), plan_hash=args.get("planHash", ""))
    if name.startswith("workspace."):
        command = name.removeprefix("workspace.")
        argv = ["python", "/app/workspace.py", "--root", str(WORKSPACE_ROOT), command]
        if command in {"sync", "index"} and args.get("write"):
            argv.append("--write")
        elif command == "context":
            if args.get("module"):
                argv += ["--module", args["module"]]
            if args.get("query"):
                argv += ["--query", args["query"]]
        completed = subprocess.run(argv, text=True, capture_output=True, timeout=3600, check=False)
        if completed.returncode:
            raise OperationError("WORKSPACE_OPERATION_FAILED", completed.stderr[-2048:])
        return json.loads(completed.stdout)
    if name.startswith("kube.resource."):
        return service.kube_resource(name.rsplit(".", 1)[1], args["resource"], namespace=args.get("namespace"), name=args.get("name"), manifest=args.get("manifest"), resource_version=args.get("resourceVersion"), dry_run=args.get("dryRun", False))
    if name.startswith("kube.events."):
        return service.kube_events(namespace=args.get("namespace"), involved_object=args.get("involvedObject"), reason=args.get("reason"), event_type=args.get("type"), watch=name.endswith(".watch"))
    if name.startswith("kube."):
        return service.kube_simple(name.removeprefix("kube."), namespace=args.get("namespace"), name=args.get("name"), labels=args.get("labels"), fields=args.get("fields"))
    raise OperationError("TOOL_NOT_FOUND", name)


class Handler(BaseHTTPRequestHandler):
    server_version = "re8ch-cloud-platform/0.1"

    def managed_cluster_proxy(self):
        from cluster_execution_proxy import proxy_request, caller_identity, PROOF_HEADER
        from plugin_http_transport import MAX_BODY
        from http_stream import copy_response
        try:
            identity = caller_identity(self.headers.get(PROOF_HEADER, ""))
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > MAX_BODY:
                return self.reply(413, {"error": "KUBERNETES_BODY_TOO_LARGE"})
            body = self.rfile.read(length) if length else None
            response, audit = proxy_request(self.server.service, self.command, self.path, self.headers, body,
                                           authenticate=lambda _: identity)
            with response:
                observation.status(response.status)
                self.send_response(response.status)
                for key in ("Content-Type", "Content-Encoding", "Warning", "Audit-Id"):
                    for value in response.headers.get_all(key, []):
                        self.send_header(key, value)
                self.send_header("Connection", "close")
                self.end_headers()
                with observation.phase("http.response"):
                    copy_response(response, self.connection, self.wfile)
            print(json.dumps({"event": "managed-cluster-request", **audit}))
        except OperationError as error:
            observation.failure(error)
            self.reply(403 if error.code in {"AUTHENTICATION_REQUIRED", "AUTHORIZATION_DENIED"} else 409,
                       {"error": error.code, "message": str(error)})
        except (BrokenPipeError, ConnectionResetError) as error:
            observation.failure(error)
        except (OSError, ValueError) as error:
            observation.failure(error)
            self.reply(502, {"error": "CLUSTER_TRANSPORT_UNAVAILABLE"})
        self.close_connection = True

    @observation.observed_http("cloud-platform")
    def do_PUT(self):
        if os.getenv("GITOPS_TRANSACTION_ROLE") == "journal":
            return self.reply(404, {"error": "not_found"})
        return self.managed_cluster_proxy() if self.path.startswith("/k8s/") else self.reply(404, {"error": "not_found"})

    do_PATCH = do_PUT
    do_DELETE = do_PUT

    def transaction_observations(self):
        try:
            import sys
            intent_path = str(WORKSPACE_ROOT / "operations/gitops-intent")
            if intent_path not in sys.path:
                sys.path.insert(0, intent_path)
            from transaction_api import ProtectedResumeDispatcher, reviewed_lock, MAX_BODY
            from transaction_oidc import verify, require_environment
            claims = None
            identity = authenticate(self.headers.get("Authorization", ""), native_gitops=True)
            if identity is None or ADMIN_GROUP not in identity.groups or identity.subject == "service:toolhive":
                try:
                    claims = verify(self.headers.get("Authorization", ""))
                except ValueError:
                    return self.reply(401, {"error": "observation_authentication_required"})
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > MAX_BODY:
                return self.reply(413, {"error": "invalid_transaction_body_size"})
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict) or set(body) != {"inputs"}:
                raise ValueError("unsupported observation request")
            inputs = body["inputs"]
            validator = ProtectedResumeDispatcher(WORKSPACE_ROOT, None, self.server.service.cluster_bindings().resolve)
            _, provenance, _ = validator.validate_inputs(inputs)
            if claims is not None:
                require_environment(claims, provenance["environment"], provenance.get("workflow"))
            from transaction_observer import observe
            report = observe(self.server.service, WORKSPACE_ROOT, inputs, reviewed_lock(WORKSPACE_ROOT, inputs))
            return self.reply(200, report)
        except ValueError:
            return self.reply(400, {"error": "invalid_transaction_observation"})
        except Exception:
            return self.reply(503, {"error": "transaction_observer_unavailable"})

    def transaction_consumers(self):
        try:
            import sys
            intent_path = str(WORKSPACE_ROOT / "operations/gitops-intent")
            if intent_path not in sys.path:
                sys.path.insert(0, intent_path)
            from transaction_api import ProtectedResumeDispatcher, reviewed_lock, MAX_BODY
            from transaction_oidc import verify, require_environment
            claims = None
            identity = authenticate(self.headers.get("Authorization", ""), native_gitops=True)
            if identity is None or ADMIN_GROUP not in identity.groups or identity.subject == "service:toolhive":
                try:
                    claims = verify(self.headers.get("Authorization", ""))
                except ValueError:
                    return self.reply(401, {"error": "observation_authentication_required"})
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > MAX_BODY:
                return self.reply(413, {"error": "invalid_transaction_body_size"})
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict) or set(body) not in ({"inputs", "transactionDigest", "attempt"},
                                                           {"inputs", "transactionDigest", "attempt", "verification"}):
                raise ValueError("unsupported observation request")
            inputs = body["inputs"]
            validator = ProtectedResumeDispatcher(WORKSPACE_ROOT, None, self.server.service.cluster_bindings().resolve)
            _, provenance, _ = validator.validate_inputs(inputs)
            if claims is not None:
                require_environment(claims, provenance["environment"], provenance.get("workflow"))
            from transaction_consumer_runtime import collect
            if "verification" in body:
                report = collect(self.server.service, inputs, body["transactionDigest"], body["attempt"],
                                 verification=body["verification"], repository_root=WORKSPACE_ROOT)
            else:
                report = collect(self.server.service, inputs, body["transactionDigest"], body["attempt"])
            return self.reply(202 if report.get("pending") else 200, report)
        except ValueError:
            return self.reply(400, {"error": "invalid_transaction_consumer"})
        except Exception:
            return self.reply(503, {"error": "transaction_consumer_unavailable"})

    def conformance_read_runtime(self):
        # This fixed route delegates to the PG-owning Go authority, which
        # independently verifies the real active organization and live lease.
        # Neither the old CLI realm nor a service credential is borrowed.
        try:
            if os.getenv("CONFORMANCE_READ_INTAKE_ENABLED") != "true":
                return self.reply(503, {"error": "conformance_read_runtime_disabled"})
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > 4096:
                return self.reply(413, {"error": "invalid_request_size"})
            body = json.loads(self.rfile.read(size))
            from conformance_read_runtime import execute
            with observation.phase("cloud.conformance_read", body.get("operationId", "") if isinstance(body, dict) else ""):
                report = execute(self.server.service, self.headers.get("Authorization", ""), body)
            return self.reply(200, report)
        except Exception:
            return self.reply(503, {"error": "conformance_read_runtime_unconfirmed"})

    def transaction_request(self):
        try:
            import sys
            intent_path = str(WORKSPACE_ROOT / "operations/gitops-intent")
            if intent_path not in sys.path:
                sys.path.insert(0, intent_path)
            from transaction_api import configured_api, configured_intake, MAX_BODY
            body = None
            if self.command == "POST":
                size = int(self.headers.get("Content-Length", "0"))
                if size <= 0 or size > MAX_BODY:
                    return self.reply(413, {"error": "invalid_transaction_body_size"})
                body = json.loads(self.rfile.read(size))
            if self.path.endswith("/dispatch-claim") and os.getenv("GITOPS_TRANSACTION_ROLE") != "journal":
                return self.reply(404, {"error": "not_found"})
            if os.getenv("GITOPS_TRANSACTION_ORIGIN"):
                from transaction_journal_proxy import request
                status, result = request(self.command, self.path, self.headers, body)
                return self.reply(status, result)
            workflow = self.command == "POST" and (self.path == "/v1/gitops/transactions" or self.path.endswith("/checkpoints"))
            if workflow:
                from transaction_oidc import verify
                verifier = getattr(self.server, "transaction_workflow_verifier", verify)
                try:
                    claims = verifier(self.headers.get("Authorization", ""))
                except ValueError:
                    return self.reply(401, {"error": "workflow_authentication_required"})
                intake_factory = getattr(self.server, "transaction_intake_factory", None)
                intake = intake_factory() if intake_factory else configured_intake(self.server.service, WORKSPACE_ROOT, self.headers.get("Authorization", ""))
                if intake is None:
                    return self.reply(503, {"error": "transaction_store_unavailable"})
                status, result = intake.request(self.path, body, claims)
                return self.reply(status, result)
            identity = authenticate(self.headers.get("Authorization", ""), native_gitops=True)
            if identity is None:
                return self.reply(401, {"error": "unauthenticated"})
            # This host has no verified active-organization claim: Admin-only.
            if ADMIN_GROUP not in identity.groups or identity.subject == "service:toolhive":
                return self.reply(403, {"error": "authorization_denied"})
            api_factory = getattr(self.server, "transaction_api_factory", None)
            api = api_factory() if api_factory else configured_api(self.server.service, WORKSPACE_ROOT, self.headers.get("Authorization", ""))
            if api is None:
                return self.reply(503, {"error": "transaction_store_unavailable"})
            status, result = api.request(self.command, self.path, body)
            return self.reply(status, result)
        except (ValueError, json.JSONDecodeError):
            return self.reply(400, {"error": "invalid_transaction_request"})
        except Exception:
            return self.reply(503, {"error": "transaction_backend_unavailable"})

    @observation.observed_http("cloud-platform")
    def do_GET(self) -> None:
        if os.getenv("GITOPS_TRANSACTION_ROLE") == "journal" and self.path not in {"/healthz", "/readyz"} and not self.path.startswith("/v1/gitops/transactions"):
            return self.reply(404, {"error": "not_found"})
        if self.path == "/v1/gitops/transactions" or self.path.startswith("/v1/gitops/transactions/"):
            return self.transaction_request()
        if self.path == "/metrics":
            payload, content_type, status = observation.metrics(self.headers.get("Accept", ""))
            observation.status(status)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path.startswith("/cluster-bindings/"):
            from cluster_execution_proxy import caller_identity, PROOF_HEADER, BINDING_HEADER
            try:
                identity = caller_identity(self.headers.get(PROOF_HEADER, ""))
                ref = self.path.removeprefix("/cluster-bindings/")
                with observation.phase("cloud.binding"):
                    binding = self.server.service.cluster_bindings().resolve(ref)
                if binding["adapter"] != "local" or self.headers.get(BINDING_HEADER) != binding["bindingDigest"]:
                    raise OperationError("CLUSTER_BINDING_CHANGED", "self execution binding differs from reviewed identity")
                print(json.dumps({"event":"managed-cluster-binding", "clusterRef":ref, "bindingDigest":binding["bindingDigest"], "caller":identity["username"]}))
                return self.reply(200, binding)
            except OperationError as error:
                observation.failure(error)
                return self.reply(403, {"error":error.code, "message":str(error)})
        if self.path.startswith("/k8s/"):
            return self.managed_cluster_proxy()
        if self.path in {"/healthz", "/readyz"}:
            self.reply(200, {"status": "ok"})
        elif self.path == "/.well-known/oauth-protected-resource/cloud/mcp":
            self.reply(200, {"resource": PUBLIC_MCP_URL, "authorization_servers": ["https://auth.re8ch.com"], "bearer_methods_supported": ["header"], "scopes_supported": ["openid", "profile", "email", "groups", "offline_access"]})
        else:
            self.reply(404, {"error": "not_found"})

    @observation.observed_http("cloud-platform")
    def do_POST(self) -> None:
        if self.path == "/v1/gitops/conformance-read-runtime" and os.getenv("GITOPS_TRANSACTION_ROLE") != "journal":
            return self.conformance_read_runtime()
        if self.path == "/v1/gitops/transaction-consumers" and os.getenv("GITOPS_TRANSACTION_ROLE") != "journal":
            return self.transaction_consumers()
        if self.path == "/v1/gitops/transaction-observations" and os.getenv("GITOPS_TRANSACTION_ROLE") != "journal":
            return self.transaction_observations()
        if os.getenv("GITOPS_TRANSACTION_ROLE") == "journal" and not self.path.startswith("/v1/gitops/transactions"):
            return self.reply(404, {"error": "not_found"})
        if self.path == "/v1/gitops/transactions" or self.path.startswith("/v1/gitops/transactions/"):
            return self.transaction_request()
        if self.path.startswith("/k8s/"):
            return self.managed_cluster_proxy()
        if self.path != "/mcp":
            return self.reply(404, {"error": "not_found"})
        identity = authenticate(self.headers.get("Authorization", ""))
        if identity is None:
            observation.failure(error_category="authorization", phase_name="cloud.auth")
            challenge = f'Bearer realm="https://auth.re8ch.com", resource_metadata="{RESOURCE_METADATA_URL}", scope="openid profile email groups offline_access"'
            return self.reply(401, {"error": "unauthenticated"}, {"WWW-Authenticate": challenge})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(size))
            method = request.get("method")
            if method == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": True}}, "serverInfo": {"name": "re8ch-cloud-platform", "version": "0.1.0"}}
            elif method == "tools/list":
                result = {"tools": tool_list(identity)}
            elif method == "tools/call":
                value = dispatch(self.server.service, request["params"]["name"], request["params"].get("arguments", {}), identity)
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}
            elif method == "notifications/initialized":
                return self.reply(202, {})
            else:
                raise OperationError("METHOD_NOT_FOUND", str(method))
            self.reply(200, {"jsonrpc": "2.0", "id": request.get("id"), "result": result})
        except OperationError as exc:
            observation.failure(exc)
            self.reply(200, {"jsonrpc": "2.0", "id": request.get("id"), "error": {"code": -32000, "message": str(exc), "data": {"code": exc.code, "retryable": exc.retryable}}})
        except Exception as exc:
            observation.failure(exc)
            self.reply(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": type(exc).__name__}})

    def log_message(self, fmt: str, *args: Any) -> None:
        # The request boundary emits only fixed classifications and opaque IDs.
        pass

    def reply(self, status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        observation.status(status)
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        if operation_id := observation.headers().get("X-Re8ch-Operation-Id"):
            self.send_header("X-Re8ch-Operation-Id", operation_id)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)


def main() -> None:
    observation.initialize("cloud-platform")
    service = None
    if os.getenv("GITOPS_TRANSACTION_ROLE") == "journal":
        # The durable journal has no node inventory, kubeconfig, SSH material or
        # service-account token. Runtime reads stay behind the existing main API.
        import sys
        intent_path = str(WORKSPACE_ROOT / "operations/gitops-intent")
        if intent_path not in sys.path:
            sys.path.insert(0, intent_path)
        from cloud_operations import Store
        from release_transaction import Transactions
        database = os.getenv("GITOPS_TRANSACTION_DATABASE", "")
        if not database or not Path(database).is_absolute() or not Path(database).parent.is_dir():
            raise RuntimeError("durable transaction journal storage is unavailable")
        store = Store(Path(database))
        try:
            Transactions(store)  # Migrate the actual journal schema before readiness.
        finally:
            store.connection.close()
        if not Path(database).is_file():
            raise RuntimeError("durable transaction journal storage is unavailable")
    else:
        confidential_nodes = Path(os.getenv("NODE_INVENTORY_PATH", "/etc/re8ch-platform/infrastructure/compat-nodes.yaml"))
        inventory = Inventory([confidential_nodes, ROOT / "inventory/devices.yaml", ROOT / "inventory/cloud-providers.yaml"])
        service = CloudPlatform(inventory, OperationRunner(), kubeconfig=os.getenv("KUBECONFIG", "/etc/re8ch-platform/kubeconfig"), ssh_config=os.getenv("SSH_CONFIG", "/etc/re8ch-platform/ssh_config"))
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.service = service
    server.serve_forever()


if __name__ == "__main__":
    main()
