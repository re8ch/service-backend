#!/usr/bin/env python3
"""Bounded executor for approved, immutable release bundles.

The executor does not render source and accepts no arbitrary kubectl arguments.
It verifies the typed request and archive, performs conflict-detecting SSA
dry-runs, applies with one stable field manager, evaluates bounded health,
persists accepted state, and prunes only explicitly authorized stale objects.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as dt
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

import yaml

from main_domain_profile import profiles, replay_provenance
from unified_bundle import canonical, digest, object_identity, validate_schema
from writer_fence import optional_hold, retain_on_failed_result
from existing_objects import bind_existing, ExistingObjectError, resource_version_conflict
from job_evidence import EvidenceStore, evidence_id
from network_ownership import guard_kubectl, NetworkProductOwned

PROTECTED_KINDS = {"Namespace", "CustomResourceDefinition", "PersistentVolume", "PersistentVolumeClaim", "StorageClass",
                   "CephCluster", "CephFilesystem", "CephBlockPool", "CephFilesystemSubVolumeGroup"}
READY_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job"}
# Reads and dry-runs only. The public API edge is bounded, and parallel discovery bursts have failed there.
PREFLIGHT_WORKERS = 3
Runner = Callable[..., subprocess.CompletedProcess[str]]
CONTRACT_MIGRATIONS = Path(__file__).with_name("accepted-contract-migrations.json")


def accepted_contract_migration(contract_digest: str, manifest: dict, operation: dict, state: dict | None) -> bool:
    """Replay only a reviewed binding transition for an already accepted artifact."""
    if operation["action"] != "reconcile" or not state:
        return False
    policy = json.loads(CONTRACT_MIGRATIONS.read_text())
    approved = policy.get(operation["releaseId"])
    if not approved:
        return False
    bundle = operation["bundle"]
    return (
        approved == {"fromContractDigest": manifest["contractDigest"],
                     "toContractDigest": contract_digest,
                     "bundleReference": bundle["reference"], "bundleDigest": bundle["digest"]}
        and state.get("releaseId") == operation["releaseId"]
        and state.get("bundleReference") == bundle["reference"]
        and state.get("appliedDigest") == state.get("acceptedDigest", state.get("healthyDigest")) == bundle["digest"]
        and state.get("payloadDigest") == bundle["payloadDigest"]
        and not state.get("blocked") and not state.get("suspended")
    )


REJECTION_CATEGORIES = {"forbidden", "conflict", "invalid", "not-found", "timeout", "rejected"}


GENERATED_SUFFIX = re.compile(r"^(?P<base>[a-z0-9][a-z0-9.-]*)-[a-z0-9]{10}$")


def superseded_generated_configmap(identity: str, allowed: set[str]) -> bool:
    """Allow pruning an older kustomize hash-suffixed ConfigMap.

    A configMapGenerator rename changes only the 10-character content hash, so
    the stale name can never appear in an allowlist compiled from the new
    inventory. Only a core ConfigMap in the same namespace whose base name has a
    currently deletion-authorized hash-suffixed sibling qualifies.
    """
    parts = identity.split("/")
    if len(parts) != 4 or parts[0] != "core" or parts[1] != "ConfigMap":
        return False
    stale = GENERATED_SUFFIX.match(parts[3])
    if not stale:
        return False
    for candidate in allowed:
        other = candidate.split("/")
        if len(other) != 4 or other[:3] != parts[:3] or other[3] == parts[3]:
            continue
        current = GENERATED_SUFFIX.match(other[3])
        if current and current.group("base") == stale.group("base"):
            return True
    return False


def abort_site(error: BaseException) -> dict:
    """Locate an abort by code position only: never message text, argv or streams."""
    frames = []
    trace = error.__traceback__
    while trace is not None:
        code = trace.tb_frame.f_code
        if Path(code.co_filename).name == Path(__file__).name:
            frames.append(f"{code.co_name}:{trace.tb_lineno}")
        trace = trace.tb_next
    category = getattr(error, "category", None)
    return {"type": type(error).__name__, "category": category if category in REJECTION_CATEGORIES else None,
            "frames": frames[-6:]}


def rejection_category(message: str) -> str:
    """Map untrusted command diagnostics to one stable, non-sensitive class."""
    value = message.lower()
    if "forbidden" in value or "permission denied" in value or "unauthorized" in value:
        return "forbidden"
    if "conflict" in value or "object has been modified" in value or "field manager" in value:
        return "conflict"
    if "not found" in value or "notfound" in value or "does not exist" in value:
        return "not-found"
    if "timed out" in value or "timeout" in value or "deadline exceeded" in value:
        return "timeout"
    if "invalid" in value or "validation" in value or "error validating" in value:
        return "invalid"
    return "rejected"


class Rejected(RuntimeError):
    def __init__(self, message: str = "rejected", *, category: str | None = None,
                 object_identity: str | None = None):
        super().__init__(message)
        selected = category or rejection_category(message)
        self.category = selected if selected in REJECTION_CATEGORIES else "rejected"
        self.object_identity = object_identity

    def for_object(self, identity: str) -> "Rejected":
        return Rejected(str(self), category=self.category, object_identity=identity)


def safe_rejection_reason(prefix: str, error: BaseException) -> str:
    if isinstance(error, subprocess.TimeoutExpired):
        category, identity = "timeout", None
    elif isinstance(error, Rejected):
        category, identity = error.category, error.object_identity
    else:
        category, identity = "rejected", None
    suffix = f"; object={identity}" if identity else ""
    return f"{prefix} ({category}{suffix})"


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def parse_time(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(canonical(value))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_archive(path: Path) -> tuple[dict, list[dict]]:
    if path.stat().st_size > 12 * 1024 * 1024:
        raise Rejected("bundle archive exceeds 12 MiB")
    try:
        with tarfile.open(path, "r:gz") as archive:
            names = archive.getnames()
            if names != ["manifest.json", "objects.json"]:
                raise Rejected(f"unexpected archive members: {names}")
            for member in archive.getmembers():
                if not member.isfile() or member.name.startswith(("/", "../")) or ".." in Path(member.name).parts:
                    raise Rejected(f"unsafe archive member: {member.name}")
            manifest_bytes = archive.extractfile("manifest.json").read()
            objects_bytes = archive.extractfile("objects.json").read()
    except (tarfile.TarError, json.JSONDecodeError) as error:
        raise Rejected("invalid bundle archive") from error
    manifest = json.loads(manifest_bytes)
    objects = json.loads(objects_bytes)
    validate_schema(manifest, "release-bundle-manifest.schema.json")
    if canonical(manifest) != manifest_bytes or canonical(objects) != objects_bytes:
        raise Rejected("bundle members are not canonical JSON")
    if digest(objects_bytes) != manifest["renderedDigest"]:
        raise Rejected("rendered digest mismatch")
    inventory = sorted(object_identity(item) for item in objects)
    if inventory != manifest["inventory"] or digest(canonical(inventory)) != manifest["inventoryDigest"]:
        raise Rejected("bundle inventory mismatch")
    return manifest, objects


def object_ref(item: dict) -> dict:
    metadata = item["metadata"]
    result = {"apiVersion": item["apiVersion"], "kind": item["kind"], "name": metadata["name"]}
    if metadata.get("namespace"):
        result["namespace"] = metadata["namespace"]
    if metadata.get("uid"):
        result["uid"] = metadata["uid"]
    return result


class Store:
    def __init__(self, root: Path, release_id: str):
        self.root = root
        self.release_id = release_id
        self.state_path = root / "state" / f"{release_id}.json"

    @contextlib.contextmanager
    def lock(self):
        path = self.root / "locks" / f"{self.release_id}.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def state(self) -> dict | None:
        return json.loads(self.state_path.read_text()) if self.state_path.exists() else None

    def result(self, operation_id: str) -> dict | None:
        path = self.root / "results" / self.release_id / f"{operation_id}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def save_result(self, result: dict) -> None:
        atomic_json(self.root / "results" / self.release_id / f"{result['operationId']}.json", result)

    def cache_bundle(self, bundle_path: Path, bundle_digest: str) -> None:
        target = self.root / "bundles" / (bundle_digest.removeprefix("sha256:") + ".tar.gz")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            data = bundle_path.read_bytes()
            descriptor, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)

    def cached_bundle(self, bundle_digest: str) -> Path:
        return self.root / "bundles" / (bundle_digest.removeprefix("sha256:") + ".tar.gz")

    def accept(self, state: dict) -> None:
        validate_schema(state, "release-accepted-state.schema.json")
        atomic_json(self.state_path, state)


class Executor:
    def __init__(self, runner: Runner = subprocess.run, now: Callable[[], dt.datetime] = utc_now,
                 sleeper: Callable[[float], None] = time.sleep, dependency_gate: Callable | None = None):
        self.runner = runner
        self.now = now
        self.sleeper = sleeper
        self.dependency_gate = dependency_gate
        self.apply_only = False
        self._kube_token: str | None = None
        self._kube_token_refresh_at = 0.0
        self.cluster_target = None
        self.cluster_release_id = None
        self._self_binding_verified = False
        self._job_evidence = None
        self._job_evidence_keys = {}

    def bind_cluster_target(self, contract):
        validate_schema(contract, "release-contract.schema.json")
        target = contract["spec"]["target"]
        self.cluster_release_id = contract["metadata"]["name"]
        self._self_binding_verified = False
        if target["cluster"] != "re8ch":
            if not target.get("clusterBindingDigest"):
                raise Rejected("remote execution requires the reviewed cluster binding digest")
            self.cluster_target = target
        else:
            self.cluster_target = target if target.get("clusterBindingDigest") else None

    def actions_kube_token(self) -> str | None:
        request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
        request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        audience = os.environ.get("EXECUTOR_AUDIENCE")
        if not request_url and not request_token and not audience:
            return None
        if not request_url or not request_token or not audience:
            raise Rejected("incomplete Actions OIDC refresh configuration")
        now = time.monotonic()
        if self._kube_token and now < self._kube_token_refresh_at:
            return self._kube_token
        endpoint = urllib.parse.urlparse(request_url)
        target = urllib.parse.urlparse(audience)
        if endpoint.scheme != "https" or not endpoint.hostname or not endpoint.hostname.endswith(".actions.githubusercontent.com"):
            raise Rejected("unexpected Actions OIDC endpoint")
        replay_audiences = {item.get("execution", {}).get("replay", {}).get("audience") for item in profiles().values()}
        if (target.scheme != "https" or target.hostname != "kube-api.re8ch.com"
                or not (target.path.startswith("/release-executor-") or audience in replay_audiences)):
            raise Rejected("unexpected executor audience")
        separator = "&" if "?" in request_url else "?"
        url = request_url + separator + urllib.parse.urlencode({"audience": audience})
        request = urllib.request.Request(url, headers={"Authorization": "bearer " + request_token})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                token = json.load(response).get("value")
        except (OSError, ValueError) as error:
            raise Rejected("Actions OIDC token refresh failed") from error
        if not token:
            raise Rejected("Actions OIDC endpoint returned no token")
        self._kube_token = token
        self._kube_token_refresh_at = now + 180
        return token

    def _network_owner_read(self, args, body):
        return self.command(["kubectl", *args], body, timeout=60).stdout

    def command(self, argv: list[str], stdin: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        if argv and argv[0] == "kubectl":
            try:
                guard_kubectl(argv[1:], stdin, self._network_owner_read)
            except NetworkProductOwned as error:
                raise Rejected(str(error), category="forbidden") from None
        effective = list(argv)
        if effective and effective[0] == "kubectl" and self.cluster_target:
            from cluster_transport import transport
            if self.cluster_target["cluster"] == "re8ch" and not self._self_binding_verified:
                from cluster_transport import verify_self
                try:
                    verify_self(self.cluster_target["clusterBindingDigest"], self.actions_kube_token)
                except ValueError:
                    raise Rejected("self cluster binding verification failed") from None
                self._self_binding_verified = True
            with transport(self.cluster_target["cluster"], self.cluster_target["clusterBindingDigest"], self.actions_kube_token,
                           release_id=self.cluster_release_id) as kubeconfig:
                try:
                    result = self.runner(["kubectl", "--kubeconfig", kubeconfig, *effective[1:]], input=stdin, text=True,
                                         capture_output=True, timeout=timeout, check=False)
                except subprocess.TimeoutExpired as error:
                    raise subprocess.TimeoutExpired(["kubectl"], error.timeout) from None
            if result.returncode:
                raise Rejected((result.stderr or result.stdout or "managed cluster command failed")[-2048:])
            return result
        if effective and effective[0] == "kubectl":
            token = self.actions_kube_token()
            if token:
                effective.insert(1, "--token=" + token)
        try:
            result = self.runner(effective, input=stdin, text=True, capture_output=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as error:
            # OIDC tokens may occur in argv; preserve type without exception payload.
            raise subprocess.TimeoutExpired([effective[0]] if effective else [], error.timeout) from None
        if result.returncode:
            message = (result.stderr or result.stdout or "command failed")[-2048:]
            raise Rejected(message)
        return result

    def validate(self, contract: dict, operation: dict, bundle_path: Path, store: Store) -> tuple[dict, list[dict], str]:
        validate_schema(contract, "release-contract.schema.json")
        validate_schema(operation, "release-operation.schema.json")
        now = self.now()
        if parse_time(operation["issuedAt"]) > now + dt.timedelta(minutes=2) or parse_time(operation["expiresAt"]) <= now:
            raise Rejected("operation is stale or not yet valid")
        request_digest = digest(canonical(operation))
        prior_result = store.result(operation["operationId"])
        if prior_result:
            if prior_result["requestDigest"] != request_digest:
                raise Rejected("operation ID was reused with different content")
            return {}, [], request_digest
        state = store.state()
        if state and state.get("blocked") and operation["action"] != "reset":
            raise Rejected(f"release is blocked: {state.get('blockedReason', 'manual recovery required')}")
        if state and state.get("suspended") and operation["action"] not in {"suspend", "resume", "reset"}:
            raise Rejected("release is suspended; resume before reconciliation")
        if operation["action"] == "reset" and operation.get("forceConflictObjects"):
            raise Rejected("reset cannot request force conflicts")
        expected_sequence = 1 if state is None else state["sequence"] + 1
        if operation["sequence"] != expected_sequence:
            raise Rejected(f"out-of-order operation: expected sequence {expected_sequence}")
        if operation["releaseId"] != contract["metadata"]["name"]:
            raise Rejected("release ID mismatch")
        target = contract["spec"]["target"]
        if state and state.get("clusterRef", "re8ch") != target["cluster"]:
            raise Rejected("accepted state belongs to another cluster target")
        if operation["target"] != f"{target['cluster']}/{target['namespace']}":
            raise Rejected("target mismatch")
        contract_digest = digest(canonical(contract))
        if operation["contractDigest"] != contract_digest:
            raise Rejected("contract digest mismatch")
        provenance = contract["spec"]["provenance"]
        github = operation["github"]
        if os.environ.get("EXECUTOR_AUDIENCE") and os.environ["EXECUTOR_AUDIENCE"] != github["audience"]:
            raise Rejected("operation audience differs from the actual OIDC execution audience")
        github_fields = ("repository", "workflow", "ref", "environment", "audience")
        publisher = all(github[key] == provenance[key] for key in github_fields)
        replay = replay_provenance(contract)
        replay_only = not publisher and replay is not None and all(github[key] == replay[key] for key in github_fields)
        if not publisher and not replay_only:
            mismatch = next(key for key in github_fields if github[key] != provenance[key])
            raise Rejected(f"GitHub {mismatch} is not authorized")
        if replay_only:
            if operation["action"] != "reconcile" or operation.get("forceConflictObjects"):
                raise Rejected("replay identity permits only unforced reconcile")
            if not state or state.get("releaseId") != operation["releaseId"] or state.get("acceptedDigest", state.get("healthyDigest")) != state.get("appliedDigest"):
                raise Rejected("replay identity requires healthy accepted state")
            expected = f"oci://ghcr.io/re8ch/service-backend-release/{operation['releaseId']}"
            if (state["bundleReference"] != expected or operation["bundle"]["reference"] != expected
                    or operation["bundle"]["digest"] != state["appliedDigest"]
                    or operation["bundle"]["payloadDigest"] != state["payloadDigest"]
                    or operation["inventoryDigest"] != state["inventoryDigest"]
                    or state["inventoryDigest"] != contract["spec"]["inventory"]["digest"]):
                raise Rejected("replay identity cannot change the accepted artifact or inventory")
        for key in ("signer", "issuer"):
            if operation["bundle"][key] != provenance[key]:
                raise Rejected(f"bundle {key} is not authorized")
        data = bundle_path.read_bytes()
        payload_digest = digest(data)
        if operation["bundle"]["payloadDigest"] != payload_digest:
            raise Rejected("bundle payload digest mismatch")
        manifest, objects = load_archive(bundle_path)
        if manifest["releaseId"] != operation["releaseId"]:
            raise Rejected("bundle is bound to another release")
        if replay_only and manifest["contractDigest"] != contract_digest:
            raise Rejected("replay identity cannot migrate the accepted contract; publish first")
        if (operation["action"] != "rollback" and manifest["contractDigest"] != contract_digest
                and not accepted_contract_migration(contract_digest, manifest, operation, state)):
            raise Rejected("bundle is bound to another contract")
        if manifest["inventoryDigest"] != operation["inventoryDigest"]:
            raise Rejected("operation inventory differs from bundle")
        if state and operation.get("previousApprovedDigest") != state["appliedDigest"]:
            raise Rejected("previous approved digest mismatch")
        return manifest, objects, request_digest

    def verify_signature(self, operation: dict) -> None:
        bundle = operation["bundle"]
        reference = bundle["reference"].removeprefix("oci://") + "@" + bundle["digest"]
        self.command(["cosign", "verify", "--certificate-identity", bundle["signer"],
                      "--certificate-oidc-issuer", bundle["issuer"], reference], timeout=120)

    @staticmethod
    def with_audit(objects: list[dict], operation: dict, *, artifact_digest: str | None = None) -> list[dict]:
        # Per-attempt IDs belong in durable state/results, not replayed object metadata.
        annotated = json.loads(json.dumps(objects))
        for item in annotated:
            annotations = item.setdefault("metadata", {}).setdefault("annotations", {})
            annotations["delivery.re8ch.com/release-id"] = operation["releaseId"]
            annotations.pop("delivery.re8ch.com/operation-id", None)
            annotations["delivery.re8ch.com/artifact-digest"] = artifact_digest or operation["bundle"]["digest"]
        return annotated

    def preflight(self, objects: list[dict], check: Callable[[dict], object]) -> list:
        """Run a read or dry-run per object; raise the first failure in object order.

        The first object runs alone so the token, cluster binding and discovery
        cache exist before parallel calls. Job evidence uses one SQLite connection.
        """
        if len(objects) < 3 or self._job_evidence:
            return [check(item) for item in objects]
        results = [check(objects[0])]
        with concurrent.futures.ThreadPoolExecutor(max_workers=PREFLIGHT_WORKERS) as pool:
            futures = [pool.submit(check, item) for item in objects[1:]]
            try:
                results.extend(future.result() for future in futures)
            except BaseException:
                pool.shutdown(wait=True, cancel_futures=True)
                raise
        return results

    def with_existing_versions(self, objects: list[dict]) -> list[dict]:
        return self.preflight(objects, self.with_existing_version)

    def with_existing_version(self, item: dict) -> dict:
        identity = object_identity(item)
        try:
            return bind_existing([item], self.command)[0]
        except Rejected as error:
            raise error.for_object(identity) from None
        except ExistingObjectError as error:
            raise Rejected(str(error), category="not-found",
                           object_identity=identity) from None

    def apply(self, objects: list[dict], field_manager: str, dry_run: bool,
              force_objects: set[str] | None = None, require_existing: bool = False) -> None:
        def submit(item):
            self.apply_object(item, field_manager, dry_run, force_objects, require_existing)
        if dry_run:
            self.preflight(objects, submit)
        else:
            for item in objects:
                submit(item)

    def apply_object(self, item: dict, field_manager: str, dry_run: bool,
                     force_objects: set[str] | None, require_existing: bool) -> None:
        argv = ["kubectl", "apply", "--server-side", f"--field-manager={field_manager}"]
        if object_identity(item) in (force_objects or set()):
            argv.append("--force-conflicts")
        if dry_run:
            argv.append("--dry-run=server")
        argv += ["-f", "-", "-o", "json"]
        for attempt in range(3 if require_existing else 1):
            current = self.with_existing_version(item) if require_existing else item
            try:
                response = self.command(argv, json.dumps(current), timeout=120)
                if not dry_run:
                    try:
                        observed = json.loads(response.stdout)
                        meta = observed["metadata"]
                        if (observed["apiVersion"] != item["apiVersion"] or observed["kind"] != item["kind"]
                            or meta.get("name") != item["metadata"]["name"]
                            or meta.get("namespace") != item["metadata"].get("namespace")
                            or not isinstance(meta.get("uid"), str) or not meta["uid"]
                            or (item["metadata"].get("uid") and item["metadata"]["uid"] != meta["uid"])):
                            raise ValueError()
                        item["metadata"]["uid"] = meta["uid"]
                    except (ValueError, KeyError, TypeError):
                        raise Rejected("SSA returned no matching server object identity") from None
                self.record_job_ssa(item, dry_run, "accepted")
                break
            except subprocess.TimeoutExpired:
                self.record_job_ssa(item, dry_run, "unknown", "timeout")
                raise
            except Rejected as error:
                if not require_existing or attempt == 2 or not resource_version_conflict(str(error)):
                    self.record_job_ssa(item, dry_run, "rejected", error.category)
                    raise error.for_object(object_identity(item)) from None

    def record_job_ssa(self, item, dry_run, state, category=None):
        key = self._job_evidence_keys.get(object_identity(item))
        if self._job_evidence and key:
            self._job_evidence.ssa(key, "admission" if dry_run else "apply", state, category)

    @staticmethod
    def pointer(value: object, pointer: str) -> object:
        current = value
        for token in pointer.removeprefix("/").split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if isinstance(current, list):
                current = current[int(token)]
            elif isinstance(current, dict):
                current = current[token]
            else:
                raise KeyError(pointer)
        return current

    def healthy(self, item: dict, checks: list[dict] | None = None) -> tuple[bool, str]:
        ref = object_ref(item)
        matching = [check for check in (checks or []) if all(
            check.get(key) == ref.get(key) for key in ("apiVersion", "kind", "namespace", "name")
        )]
        if ref["kind"] == "CustomResourceDefinition" and not matching:
            argv = ["kubectl", "get", "customresourcedefinition", ref["name"], "-o", "json"]
            live = json.loads(self.command(argv).stdout)
            established = next((value for value in live.get("status", {}).get("conditions", []) if value.get("type") == "Established"), {})
            return established.get("status") == "True", "CRD is not Established"
        if ref["kind"] in {"CephCluster", "CephBlockPool", "CephFilesystem"} and not matching:
            argv = ["kubectl", "get", ref["kind"], ref["name"], "--namespace", ref["namespace"], "-o", "json"]
            live = json.loads(self.command(argv).stdout)
            phase = live.get("status", {}).get("phase")
            return phase == "Ready", f"Ceph phase is {phase or 'absent'}"
        if ref["kind"] not in READY_KINDS and not matching:
            return True, "no readiness rule"
        argv = ["kubectl", "get", ref["kind"], ref["name"]]
        if ref.get("namespace"):
            argv += ["--namespace", ref["namespace"]]
        argv += ["-o", "json"]
        live = json.loads(self.command(argv).stdout)
        key = self._job_evidence_keys.get(object_identity(item))
        if ref["kind"] == "Job" and self._job_evidence and key and live.get("metadata", {}).get("uid"):
            self._job_evidence.observe(key, self._job_evidence_cluster, live["metadata"]["uid"], live)
        for check in matching:
            try:
                observed = self.pointer(live, check["jsonPointer"])
            except (KeyError, IndexError, ValueError):
                return False, f'{check["jsonPointer"]} is absent'
            if observed != check["equals"]:
                return False, f'{check["jsonPointer"]} differs from contract'
        if ref["kind"] not in READY_KINDS:
            return True, "contract health checks satisfied"
        status = live.get("status", {})
        generation = live.get("metadata", {}).get("generation", 0)
        if ref["kind"] != "Job" and status.get("observedGeneration", 0) < generation:
            return False, "generation not observed"
        spec = live.get("spec", {})
        if ref["kind"] in {"Deployment", "StatefulSet"}:
            desired = spec.get("replicas", 1)
            return status.get("availableReplicas", 0) >= desired, "replicas unavailable"
        if ref["kind"] == "DaemonSet":
            return status.get("numberAvailable", 0) >= status.get("desiredNumberScheduled", 0), "daemon pods unavailable"
        if ref["kind"] == "Job":
            return status.get("succeeded", 0) >= spec.get("completions", 1), "job incomplete"
        return True, "healthy"

    def application_health(self, objects, timeout_seconds, checks=None):
        if self.apply_only:
            return True, "SSA complete; runtime health is observed separately"
        return self.wait_healthy(objects, timeout_seconds, checks)

    def wait_healthy(self, objects: list[dict], timeout_seconds: int, checks: list[dict] | None = None) -> tuple[bool, str]:
        deadline = time.monotonic() + timeout_seconds
        while True:
            failures = []
            for item in objects:
                ready, reason = self.healthy(item, checks)
                if not ready:
                    failures.append(f"{object_identity(item)}: {reason}")
            if not failures:
                return True, "declared readiness satisfied"
            if time.monotonic() >= deadline:
                return False, "; ".join(failures)[:512]
            self.sleeper(min(5, max(0, deadline - time.monotonic())))

    def delete_bound(self, ref: dict, field_manager: str | None = None) -> None:
        """One CAS deletion; never refresh preconditions or retry a changed name.

        Accepted state written before UIDs were recorded may prune an object
        only when the live object carries this release's own SSA field
        manager; its live UID and resourceVersion then bind the deletion.
        """
        legacy = not isinstance(ref.get("uid"), str) or not ref["uid"]
        if legacy and not field_manager:
            raise Rejected("legacy accepted object has no UID; explicit reapply/adoption required")
        api, kind, name = ref["apiVersion"], ref["kind"], ref["name"]
        namespace = ref.get("namespace")
        discovery = "/apis/" + api if "/" in api else "/api/" + api
        resources = json.loads(self.command(["kubectl", "get", "--raw=" + discovery]).stdout)["resources"]
        matches = [r for r in resources if r.get("kind") == kind and "/" not in r["name"]
                   and bool(r.get("namespaced")) == bool(namespace)]
        if len(matches) != 1:
            raise Rejected("deletion resource discovery is ambiguous or missing")
        resource = matches[0]["name"]
        parts = [discovery]
        if namespace:
            parts += ["namespaces", urllib.parse.quote(namespace, safe="")]
        parts += [resource, urllib.parse.quote(name, safe="")]
        path = "/".join(parts)
        argv = ["kubectl", "get", kind + ("." + api.split("/", 1)[0] if "/" in api else ""), name,
                "--ignore-not-found", "-o", "json"]
        if legacy:
            argv.append("--show-managed-fields")  # kubectl strips managedFields from -o json by default.
        if namespace:
            argv += ["--namespace", namespace]
        observed = self.command(argv).stdout.strip()
        if not observed:
            return
        live = json.loads(observed)
        metadata = live.get("metadata", {})
        uid, version = metadata.get("uid"), metadata.get("resourceVersion")
        if not uid or not version or metadata.get("name") != name or metadata.get("namespace") != namespace:
            raise Rejected("deletion identity or version is missing")
        if ref.get("uid") and ref["uid"] != uid:
            raise Rejected("deletion target was replaced")
        if legacy and not any(entry.get("manager") == field_manager and entry.get("operation") == "Apply"
                              for entry in metadata.get("managedFields") or []):
            raise Rejected("legacy accepted object has no UID; explicit reapply/adoption required")
        options = {"apiVersion": "v1", "kind": "DeleteOptions", "propagationPolicy": "Background",
                   "preconditions": {"uid": uid, "resourceVersion": version}}
        self.command(["kubectl", "delete", "--raw=" + path, "-f", "-"], json.dumps(options), timeout=120)
        deadline = time.monotonic() + 120
        while True:
            current = self.command(argv).stdout.strip()
            if not current or json.loads(current).get("metadata", {}).get("uid") != uid:
                return  # A replacement is never another deletion target.
            if time.monotonic() >= deadline:
                raise Rejected("deletion accepted but original UID termination is unconfirmed")
            self.sleeper(min(2, max(0, deadline - time.monotonic())))

    def prune(self, previous: dict | None, new_inventory: set[str], contract: dict, field_manager: str) -> None:
        if not previous or not contract["spec"]["lifecycle"]["prune"]:
            return
        allowed = set(contract["spec"]["lifecycle"].get("deletionAllowlist", []))
        stale = set(previous["inventory"]) - new_inventory
        refs = {f"{ref['apiVersion'].split('/', 1)[0] if '/' in ref['apiVersion'] else 'core'}/{ref['kind']}/{ref.get('namespace', '_')}/{ref['name']}": ref for ref in previous["objectRefs"]}
        for identity in sorted(stale):
            ref = refs[identity]
            if (identity not in allowed and not superseded_generated_configmap(identity, allowed)) or ref["kind"] in PROTECTED_KINDS or ref["kind"] in set(contract["spec"]["lifecycle"]["protectedKinds"]):
                raise Rejected(f"stale object is not deletion-authorized: {identity}")
            self.delete_bound(ref, field_manager)

    def retire_existing_objects(self, contract: dict) -> None:
        paths = {
            ("apps/v1", "Deployment"): "apis/apps/v1/namespaces/{namespace}/deployments/{name}",
            ("v1", "Service"): "api/v1/namespaces/{namespace}/services/{name}",
        }
        target_namespace = contract["spec"]["target"]["namespace"]
        protected = PROTECTED_KINDS | set(contract["spec"]["lifecycle"]["protectedKinds"])
        for ref in contract["spec"]["lifecycle"].get("existingObjectRetirements", []):
            if ref["namespace"] != target_namespace or ref["kind"] in protected:
                raise Rejected("existing-object retirement exceeds the release boundary")
            template = paths.get((ref["apiVersion"], ref["kind"]))
            if not template:
                raise Rejected("existing-object retirement kind is not supported")
            path = "/" + template.format(**ref)
            resource = paths[(ref["apiVersion"], ref["kind"])].split("/")[-2]
            get = self.command(["kubectl", "get", resource, ref["name"], "--namespace", ref["namespace"],
                                "--ignore-not-found", "-o", "json"], timeout=60)
            if not get.stdout.strip():
                continue
            live = json.loads(get.stdout)
            metadata = live.get("metadata", {})
            if metadata.get("uid") != ref["uid"] or metadata.get("resourceVersion") != ref["resourceVersion"]:
                raise Rejected(f"existing-object retirement precondition changed: {ref['kind']}/{ref['name']}")
            options = {"apiVersion": "v1", "kind": "DeleteOptions", "propagationPolicy": "Background",
                       "preconditions": {"uid": ref["uid"], "resourceVersion": ref["resourceVersion"]}}
            self.command(["kubectl", "delete", "--raw=" + path, "-f", "-"], json.dumps(options), timeout=120)

    def rollback(self, previous: dict, attempted_manifest: dict, attempted_objects: list[dict],
                 contract: dict, operation: dict, manager: str, store: Store, reason: str) -> tuple[str, str]:
        rollback_digest = previous["appliedDigest"]
        rollback_path = store.cached_bundle(rollback_digest)
        if not rollback_path.exists():
            with tempfile.TemporaryDirectory(prefix="re8ch-rollback-") as temporary:
                self.command([
                    "gitops", "artifact", "pull",
                    previous["bundleReference"] + "@" + rollback_digest,
                    "--output", temporary,
                ], timeout=300)
                fetched = Path(temporary) / "release.bundle"
                if not fetched.is_file() or digest(fetched.read_bytes()) != previous["payloadDigest"]:
                    raise Rejected("rollback bundle payload is unavailable or has the wrong digest")
                store.cache_bundle(fetched, rollback_digest)
        _, rollback_objects = load_archive(rollback_path)
        rollback_objects = self.with_audit(rollback_objects, operation, artifact_digest=rollback_digest)
        if contract["spec"]["authorization"].get("requireExisting", False):
            initial_uids = {object_identity(item): item["metadata"].get("uid") for item in attempted_objects}
            for item in rollback_objects:
                identity = object_identity(item)
                if not initial_uids.get(identity):
                    raise Rejected(f"rollback object was not bound in this adoption attempt: {identity}")
                item["metadata"]["uid"] = initial_uids[identity]
            rollback_objects = self.with_existing_versions(rollback_objects)
        manual = set(contract["spec"]["lifecycle"].get("manualRollbackKinds", []))
        if any(item["kind"] in manual or item["kind"] in PROTECTED_KINDS for item in attempted_objects):
            raise Rejected("manual rollback approval required for protected Ceph/schema objects")
        self.apply(rollback_objects, manager, dry_run=True, require_existing=contract["spec"]["authorization"].get("requireExisting", False))
        self.apply(rollback_objects, manager, dry_run=False, require_existing=contract["spec"]["authorization"].get("requireExisting", False))
        attempted_state = {
            "inventory": attempted_manifest["inventory"],
            "objectRefs": [object_ref(item) for item in attempted_objects],
        }
        self.prune(attempted_state, set(previous["inventory"]), contract, manager)
        lifecycle = contract["spec"]["lifecycle"]
        rollback_healthy, rollback_reason = self.wait_healthy(
            rollback_objects, lifecycle["healthTimeoutSeconds"], lifecycle.get("healthChecks"))
        if not rollback_healthy:
            raise Rejected(rollback_reason)
        return rollback_digest, f"rollback restored previous healthy digest after: {reason}"

    @staticmethod
    def history_entry(state: dict) -> dict:
        return {key: state[key] for key in (
            "bundleReference", "payloadDigest", "appliedDigest", "inventoryDigest")}

    def validate_explicit_rollback(self, previous: dict, operation: dict, target_manifest: dict,
                                   target_objects: list[dict], current_bundle_path: Path | None,
                                   rollback_stages: set[str]) -> None:
        if not operation.get("approvalRef"):
            raise Rejected("explicit rollback requires an approval reference")
        if not previous:
            raise Rejected("explicit rollback requires accepted release state")
        accepted = next((item for item in previous.get("history", [])
                         if item["appliedDigest"] == operation["bundle"]["digest"]), None)
        if not accepted:
            raise Rejected("rollback digest is not present in accepted signed history")
        if (accepted["payloadDigest"] != operation["bundle"]["payloadDigest"] or
                accepted["inventoryDigest"] != target_manifest["inventoryDigest"]):
            raise Rejected("rollback bundle differs from accepted signed history")
        if current_bundle_path is None:
            raise Rejected("explicit rollback requires the currently accepted bundle")
        current_bytes = current_bundle_path.read_bytes()
        if digest(current_bytes) != previous["payloadDigest"]:
            raise Rejected("current accepted bundle payload digest mismatch")
        current_manifest, current_objects = load_archive(current_bundle_path)
        if current_manifest["inventory"] != target_manifest["inventory"]:
            raise Rejected("automatic rollback cannot change inventory")
        target_by_identity = {object_identity(item): item for item in target_objects}
        current_by_identity = {object_identity(item): item for item in current_objects}
        allowed_identities = {
            identity
            for stage in target_manifest.get("stages", [])
            if stage["name"] in rollback_stages
            for identity in stage["inventory"]
        }
        if not allowed_identities:
            raise Rejected("automatic rollback stage selection is empty")
        # The contract check is repeated by the caller before any apply. Protected
        # kinds are never eligible even if a malformed bundle places them in runtime.
        for identity in allowed_identities:
            item = target_by_identity[identity]
            if item["kind"] in PROTECTED_KINDS:
                raise Rejected("automatic rollback stage contains a protected object")
        changed = {
            identity for identity in target_by_identity
            if canonical(target_by_identity[identity]) != canonical(current_by_identity[identity])
        }
        outside = changed - allowed_identities
        if outside:
            raise Rejected(f"automatic rollback changes objects outside approved stages: {sorted(outside)}")

    def reconcile(self, contract: dict, operation: dict, bundle_path: Path, state_root: Path,
                  verify_signature: bool = True, stages: set[str] | None = None, finalize: bool = True,
                  current_bundle_path: Path | None = None, rollback_stages: set[str] | None = None,
                  observe_only: bool = False) -> dict:
        started = self.now()
        self.bind_cluster_target(contract)
        validate_schema(operation, "release-operation.schema.json")
        store = Store(state_root, operation["releaseId"])
        with store.lock(), optional_hold(self.command, observe_only=observe_only):
            result = self._reconcile_locked(contract, operation, bundle_path, store, started, verify_signature, stages,
                                            finalize, current_bundle_path, rollback_stages or set(), observe_only)
            retain_on_failed_result(result)
            return result

    def _reconcile_locked(self, contract: dict, operation: dict, bundle_path: Path, store: Store,
                          started: dt.datetime, verify_signature: bool, selected_stages: set[str] | None,
                          finalize: bool, current_bundle_path: Path | None,
                          rollback_stages: set[str], observe_only: bool) -> dict:
        manifest, objects, request_digest = self.validate(contract, operation, bundle_path, store)
        cached = store.result(operation["operationId"])
        if cached:
            return cached
        if verify_signature:
            self.verify_signature(operation)
        previous = store.state()
        if operation["action"] == "rollback":
            self.validate_explicit_rollback(
                previous, operation, manifest, objects, current_bundle_path, rollback_stages)
            manual = set(contract["spec"]["lifecycle"].get("manualRollbackKinds", []))
            by_identity_for_rollback = {object_identity(item): item for item in objects}
            rollback_identities = {
                identity for stage in manifest.get("stages", []) if stage["name"] in rollback_stages
                for identity in stage["inventory"]
            }
            if any(by_identity_for_rollback[identity]["kind"] in manual for identity in rollback_identities):
                raise Rejected("automatic rollback stage contains a manual-approval object")
        if operation["action"] in {"suspend", "resume", "reset"}:
            if not previous:
                raise Rejected(f'{operation["action"]} requires accepted release state')
            updated = dict(previous)
            updated.update({"lastOperationId": operation["operationId"], "requestDigest": request_digest,
                            "sequence": operation["sequence"], "updatedAt": self.now().isoformat()})
            if operation["action"] == "suspend": updated["suspended"] = True
            elif operation["action"] == "resume": updated["suspended"] = False
            else:
                updated["blocked"] = False
                updated.pop("blockedReason", None)
            store.accept(updated)
            result = {"apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
                      "operationId": operation["operationId"], "releaseId": operation["releaseId"],
                      "requestDigest": request_digest, "approvedDigest": operation["bundle"]["digest"],
                      "observedDigest": previous["appliedDigest"], "inventoryDigest": previous["inventoryDigest"],
                      "startedAt": started.isoformat(), "finishedAt": self.now().isoformat(), "outcome": "healthy",
                      "health": {"status": "healthy", "reason": f'{operation["action"]} state recorded'}}
            validate_schema(result, "release-operation-result.schema.json")
            store.save_result(result)
            return result
        audited = self.with_audit(objects, operation)
        manager = contract["spec"]["authorization"]["fieldManager"]
        requested_force = set(operation.get("forceConflictObjects", []))
        allowed_force = set(contract["spec"]["authorization"].get("forceConflictObjects", []))
        if operation["action"] != "force-reconcile" and requested_force:
            raise Rejected("force conflicts require force-reconcile action")
        if not requested_force.issubset(allowed_force):
            raise Rejected("operation requests unauthorized force-conflict objects")
        if any(item["kind"] in PROTECTED_KINDS and object_identity(item) in requested_force for item in audited):
            raise Rejected("protected objects cannot use force-conflicts")
        by_identity = {object_identity(item): item for item in audited}
        stages = manifest.get("stages", [{"name": "runtime", "inventory": list(by_identity)}])
        if selected_stages is not None:
            unknown = selected_stages - {stage["name"] for stage in stages}
            if unknown:
                raise Rejected(f"unknown bundle stages: {sorted(unknown)}")
            stages = [stage for stage in stages if stage["name"] in selected_stages]
        selected_objects = [by_identity[identity] for stage in stages for identity in stage["inventory"]]
        selected_ids = {object_identity(item) for item in selected_objects}
        if self.dependency_gate is not None and operation["action"] not in {"suspend", "resume", "reset"}:
            # Fresh prerequisite proof belongs inside the existing writer lock,
            # after immutable product verification and before any mutation.
            report = self.dependency_gate(contract, operation, [item for item in objects if object_identity(item) in selected_ids])
            if not isinstance(report, dict):
                raise Rejected("release dependency admission failed")
            scope, target = report.get("scope", {}), contract["spec"]["target"]
            checked = report.get("checkedAt")
            if (report.get("ready") is not True
                    or report.get("productDigest") != operation["bundle"]["digest"]
                    or report.get("attemptId") != operation["operationId"]
                    or not isinstance(scope, dict) or scope.get("cluster") != target["cluster"]
                    or scope.get("namespace") != target["namespace"]
                    or (target.get("clusterBindingDigest") and scope.get("clusterBindingDigest") !=
                        "sha256:" + target["clusterBindingDigest"])
                    or type(checked) not in (int, float) or not 0 <= self.now().timestamp() - checked <= 60):
                raise Rejected("release dependency admission failed")
        self._job_evidence = None
        self._job_evidence_keys = {}
        if any(item["kind"] == "Job" for item in selected_objects):
            self._job_evidence = EvidenceStore(store.root / "job-evidence" / (operation["releaseId"] + ".sqlite"), now=lambda: self.now().isoformat())
            self._job_evidence.begin(operation, selected_objects)
            self._job_evidence_cluster = contract["spec"]["target"]["cluster"]
            self._job_evidence_keys = {
                object_identity(item): evidence_id(operation["operationId"], item["metadata"]["namespace"], item["metadata"]["name"])
                for item in selected_objects if item["kind"] == "Job"}
        if contract["spec"]["authorization"].get("requireExisting", False):
            selected_objects = self.with_existing_versions(selected_objects)
            by_identity.update({object_identity(item): item for item in selected_objects})
        if not selected_objects and not finalize:
            raise Rejected("stage selection contains no objects")
        dry_run_available = True
        dry_run_rejection = None
        try:
            for stage in stages:
                stage_objects = [by_identity[identity] for identity in stage["inventory"]]
                self.apply(stage_objects, manager, dry_run=True, force_objects=requested_force,
                           require_existing=contract["spec"]["authorization"].get("requireExisting", False))
        except (subprocess.TimeoutExpired, Rejected) as error:
            if not observe_only:
                raise
            dry_run_available = False
            dry_run_rejection = error
        if observe_only:
            lifecycle = contract["spec"]["lifecycle"]
            if not dry_run_available:
                healthy, reason = False, safe_rejection_reason("server-side dry-run rejected", dry_run_rejection)
            else:
                try:
                    healthy, reason = self.wait_healthy(selected_objects, 0, lifecycle.get("healthChecks"))
                except (subprocess.TimeoutExpired, Rejected) as error:
                    healthy, reason = False, safe_rejection_reason("readiness observation rejected", error)
            result = {
                "apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
                "operationId": operation["operationId"], "releaseId": operation["releaseId"],
                "requestDigest": request_digest, "approvedDigest": operation["bundle"]["digest"],
                "observedDigest": operation["bundle"]["digest"],
                "inventoryDigest": manifest["inventoryDigest"], "startedAt": started.isoformat(),
                "finishedAt": self.now().isoformat(), "outcome": "healthy" if healthy else "degraded",
                "health": {"status": "healthy" if healthy else "degraded", "reason": reason},
            }
            validate_schema(result, "release-operation-result.schema.json")
            store.save_result(result)
            return result
        attempted_inventory, applied_inventory = [], []
        command_timed_out = False
        try:
            for stage in stages:
                for identity in stage["inventory"]:
                    attempted_inventory.append(identity)
                    self.apply([by_identity[identity]], manager, dry_run=False, force_objects=requested_force,
                               require_existing=contract["spec"]["authorization"].get("requireExisting", False))
                    applied_inventory.append(identity)
            lifecycle = contract["spec"]["lifecycle"]
            healthy, reason = self.application_health(
                selected_objects, lifecycle["healthTimeoutSeconds"], lifecycle.get("healthChecks"))
        except subprocess.TimeoutExpired:
            command_timed_out = True
            healthy, reason = False, "Kubernetes command timed out; write or health outcome unknown"
        except Rejected as error:
            healthy, reason = False, safe_rejection_reason("apply rejected", error)
        outcome = "healthy"
        rollback_digest = None
        if not healthy:
            if not previous:
                complete = not command_timed_out and set(applied_inventory) == set(manifest["inventory"])
                result = {
                    "apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
                    "operationId": operation["operationId"], "releaseId": operation["releaseId"],
                    "requestDigest": request_digest, "approvedDigest": operation["bundle"]["digest"],
                    "observedDigest": operation["bundle"]["digest"] if complete else None,
                    "inventoryDigest": manifest["inventoryDigest"], "startedAt": started.isoformat(),
                    "finishedAt": self.now().isoformat(), "outcome": "failed",
                    "health": {"status": "unknown" if command_timed_out else "unhealthy", "reason": ("no accepted rollback bundle; " + reason)[:512]},
                    "application": {"status": "complete" if complete else "partial-or-unknown",
                                    "attemptedInventory": sorted(set(attempted_inventory)),
                                    "appliedInventory": sorted(set(applied_inventory))},
                }
                validate_schema(result, "release-operation-result.schema.json")
                store.save_result(result)
                return result
            if not finalize:
                raise Rejected(f"partial stage health failed: {reason}")
            try:
                # A rollback is a different artifact, not another attempt of this Job.
                self._job_evidence = None
                self._job_evidence_keys = {}
                rollback_digest, reason = self.rollback(
                    previous, manifest, selected_objects, contract, operation, manager, store, reason)
                outcome, healthy = "rolled-back", True
            except Rejected as error:
                blocked = {**previous, "blocked": True, "blockedReason": f"{reason}; rollback failed: {error}", "updatedAt": self.now().isoformat()}
                store.accept(blocked)
                raise Rejected(blocked["blockedReason"]) from error
        elif finalize:
            self.retire_existing_objects(contract)
            self.prune(previous, set(manifest["inventory"]), contract, manager)
            store.cache_bundle(bundle_path, operation["bundle"]["digest"])
            history = list(previous.get("history", [])) if previous else []
            if previous:
                history.append(self.history_entry(previous))
            history = [item for item in history if item["appliedDigest"] != operation["bundle"]["digest"]]
            history = list({item["appliedDigest"]: item for item in history}.values())[-10:]
            state = {
                "schemaVersion": "delivery.re8ch.com/accepted-state/v1alpha1",
                "clusterRef": contract["spec"]["target"]["cluster"],
                "releaseId": operation["releaseId"], "lastOperationId": operation["operationId"],
                "requestDigest": request_digest, "bundleReference": operation["bundle"]["reference"],
                "payloadDigest": operation["bundle"]["payloadDigest"],
                "appliedDigest": operation["bundle"]["digest"],
                "healthyDigest": operation["bundle"]["digest"], "inventoryDigest": manifest["inventoryDigest"],
                "inventory": manifest["inventory"], "objectRefs": [object_ref(by_identity[object_identity(item)]) for item in objects],
                "history": history, "sequence": operation["sequence"],
                "updatedAt": self.now().isoformat(), "blocked": False,
            }
            if self.cluster_target:
                state["clusterBindingDigest"] = self.cluster_target["clusterBindingDigest"]
            if self.apply_only:
                state["acceptedDigest"] = operation["bundle"]["digest"]
                state.pop("healthyDigest", None)
                if previous and previous.get("healthyDigest"):
                    state["healthyDigest"] = previous["healthyDigest"]
            store.accept(state)
        if not finalize:
            return {"apiVersion": "delivery.re8ch.com/stage-result/v1alpha1", "operationId": operation["operationId"],
                    "releaseId": operation["releaseId"], "stages": [stage["name"] for stage in stages],
                    "outcome": "healthy", "health": {"status": "healthy", "reason": reason}}
        if operation["action"] == "rollback" and outcome == "healthy":
            outcome = "rolled-back"
            rollback_digest = operation["bundle"]["digest"]
        result = {
            "apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
            "operationId": operation["operationId"], "releaseId": operation["releaseId"],
            "requestDigest": request_digest, "approvedDigest": operation["bundle"]["digest"],
            "observedDigest": rollback_digest if outcome == "rolled-back" else operation["bundle"]["digest"],
            "inventoryDigest": manifest["inventoryDigest"], "startedAt": started.isoformat(),
            "finishedAt": self.now().isoformat(), "outcome": outcome,
            "health": {"status": "healthy" if healthy else "unhealthy", "reason": reason},
        }
        if self.apply_only and outcome == "healthy":
            result["outcome"] = "applied"
            result["health"] = {"status": "unknown", "reason": "SSA complete; Observe has not run"}
            result["application"] = {"status": "complete", "attemptedInventory": sorted(set(attempted_inventory)),
                                     "appliedInventory": sorted(set(applied_inventory))}
        if rollback_digest:
            result["rollbackDigest"] = rollback_digest
        validate_schema(result, "release-operation-result.schema.json")
        store.save_result(result)
        return result


def cli_failure_result(operation: dict | None, started: str, error: BaseException | str) -> dict:
    """Preserve this failed invocation even if cluster state cannot be written."""
    finished = dt.datetime.now(dt.timezone.utc).isoformat()
    if isinstance(error, (Rejected, subprocess.TimeoutExpired)):
        reason = safe_rejection_reason("executor aborted; application state unknown", error)
    else:
        error_kind = error if isinstance(error, str) else type(error).__name__
        safe_kind = error_kind if error_kind in {"FileNotFoundError", "ValueError", "PermissionError"} else "ExecutorError"
        reason = "executor aborted; application state unknown (" + safe_kind + ")"
    try:
        validate_schema(operation, "release-operation.schema.json")
    except Exception:
        return {"apiVersion": "delivery.re8ch.com/workflow-failure/v1alpha1",
                "outcome": "failed", "startedAt": started, "finishedAt": finished,
                "health": {"status": "unknown", "reason": reason}}
    result = {"apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
              "operationId": operation["operationId"], "releaseId": operation["releaseId"],
              "requestDigest": digest(canonical(operation)), "approvedDigest": operation["bundle"]["digest"],
              "observedDigest": None, "inventoryDigest": operation["inventoryDigest"],
              "startedAt": started, "finishedAt": finished, "outcome": "failed",
              "health": {"status": "unknown", "reason": reason},
              "application": {"status": "partial-or-unknown", "attemptedInventory": [], "appliedInventory": []}}
    validate_schema(result, "release-operation-result.schema.json")
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--operation", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--stage", action="append", default=[])
    parser.add_argument("--no-stage-apply", action="store_true",
                        help="finalize and persist the signed inventory without applying any bundle stage")
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--current-bundle", type=Path)
    parser.add_argument("--rollback-stage", action="append", default=[])
    parser.add_argument("--observe-only", action="store_true",
                        help="validate, server-side dry-run, and snapshot readiness without applying")
    parser.add_argument("--apply-only", action="store_true", help="Execute SSA; observe runtime health in a separate read-only step")
    parser.add_argument("--permission-preflight", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.no_stage_apply and args.stage:
        parser.error("--no-stage-apply cannot be combined with --stage")
    if args.no_stage_apply and args.partial:
        parser.error("--no-stage-apply cannot be combined with --partial")
    operation = None
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    try:
        contract = yaml.safe_load(args.contract.read_text())
        operation = json.loads(args.operation.read_text())
        selected_stages = set() if args.no_stage_apply else (set(args.stage) if args.stage else None)
        executor = Executor()
        executor.apply_only = args.apply_only
        from runtime_prerequisites import gate
        def preserve_preflight(report):
            atomic_json(args.state_dir / "dependency-preflight.json", report)
            # Keep the result JSON on stdout; all workflow callers retain stderr.
            summary = {key: report[key] for key in
                       ("ready", "checkedObjects", "checkedPermissions", "durationMs", "failures")}
            print("Permission preflight: " + json.dumps(summary, sort_keys=True), file=sys.stderr)
        executor.dependency_gate = gate(executor, preserve_preflight)
        result = executor.reconcile(contract, operation, args.bundle, args.state_dir,
                                      stages=selected_stages, finalize=not args.partial,
                                      current_bundle_path=args.current_bundle,
                                  rollback_stages=set(args.rollback_stage), observe_only=args.observe_only)
    except Exception as error:
        # Never serialize exception argv, captured streams or rejected input values.
        result = cli_failure_result(operation, started, error)
        print("Executor abort site: " + json.dumps(abort_site(error), sort_keys=True), file=sys.stderr)
        print(json.dumps(result, sort_keys=True))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 1 if (result.get("outcome") == "failed" or
                 (args.observe_only and result.get("outcome") != "healthy")) else 0


if __name__ == "__main__":
    raise SystemExit(main())
