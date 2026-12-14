# Fixed platform root access bootstrap

The platform-root workflow publishes access-only profiles derived from the reviewed
platform-root-seed inputs. Empty accepted_digest publishes only. Supply the emitted
immutable digest to preview or execute; execution never builds or signs again.
A content tag resolves an existing artifact before publishing; registry errors
fail closed. The protected execution Environment is release-executor-platform-root.

Initial installation requires separate owner review of platform-root-trust.yaml,
the exact API-server AuthenticationConfiguration change, and the pinned API CA.
The trust seed establishes existing objects before granting root access. Root has
no create/delete, workload, Secret, token or impersonation permission. Admission
bounds Role rules and binding subjects/roleRef to the reviewed source. Regenerate
contracts and trust declarations with platform_root_bootstrap.py generate whenever
a source seed changes, then review the complete authority diff.

The cluster Lease starts disabled. Do not enable shared-v1 until every overlapping
writer, including autonomous repositories and platform mutations, participates in
the same protocol or is fenced out. This PR wires the shared executor and the five
service-backend consumers through CLOUD_SSA_WRITER_PROTOCOL; external consumers
and their exact Lease RBAC remain activation prerequisites. GitHub concurrency
alone is not a cross-repository cluster lock. A missing/disabled fence rejects root
execution. Failed or unknown execution retains its holder; recovery must first
stop/fence the old runner, record its outcome and obtain reviewed ownership return.
Never clear a holder on elapsed time alone.

Keep the cluster-wide conflict domain during adoption. Narrowing it requires an
inventory of shared Namespaces, cluster-scoped policy/RBAC, accepted-state objects,
atomic Role.rules ownership and dependency edges. Disjoint tenant names alone do
not establish disjoint field ownership. Compilation, signature verification and
read-only authorization checks need no shared writer lock; root holds the Lease
from state hydration through preview, mutation, readback and state persistence.

Same-digest execution requires validated durable acceptance, operation validation,
signature verification and exact authority readback before skipping object writes.
Drift falls back to bounded reconciliation. Preview and apply use independent
operation IDs/directories. Accepted state is patched with resourceVersion and read
back. Consumer verification remains a separate required deployment acceptance.

Revoke the root RoleBindings/Environment access through reviewed owner operations.

For transaction-journal access recovery, Cloud Platform exposes the fixed
`platform-root.access.apply` operation. It accepts only the
`release-transaction-journal-access` profile and the immutable canonical digest
of that profile's reviewed Role at the verified `service-backend` main head.
Callers must read the current digest from the merged profile ReleaseContract;
the operation rejects a digest copied from an older main revision.
Preview performs a server dry-run and returns a plan hash; apply requires that
exact hash, performs ownership takeover only for the fixed Role, and verifies
the complete rules readback. It does not accept arbitrary manifests or expose a
general force-conflicts switch.
For CA/OIDC rotation, stage the reviewed new trust configuration and pinned CA,
prove the new positive identity and old/wrong identity denials, then retire old
trust. No credential material belongs in evidence or Git.

Identity OAuth v2 remains dependent on PR #4137 merging and regeneration from its
reviewed seed; this change does not silently import an unmerged identity grant.
Runtime seed installation, server admission tests, effective RBAC probes, real
consumer release, transport outage and break-glass acceptance remain pending.

Local verification: run pytest on tests/test_platform_root_bootstrap.py and
 tests/test_ssa_release_executor.py; run actionlint on the new workflow and
 platform_root_bootstrap.py check. Compare publish versus supplied-digest runs by
Actions job/step durations and count compile/sign invocations, SSA calls and registry
requests. Record the exact source/digest and runner class; local fixture timings
are not production performance measurements.

## Release journal first-install projection

`release-transaction-journal-access` is an additional fixed profile sourced from
the exact Role in the merged release journal bootstrap manifest. It does not
create runtime objects or give the root workflow workload/PVC mutation authority.
The generated initial trust seed includes the other five exact journal objects
(Deployment, Service, ServiceAccount, NetworkPolicy and protected PVC) so their
first creation is part of the separately audited initial establishment, not a
publisher self-grant. The same Role keeps exact PVC get/patch/update only and no
PVC delete. Subsequent runtime changes belong to the existing product contract.

The source-only #4153 implementation is not currently published on main and its
shared-writer Lease intentionally starts disabled. Initial trust establishment
still requires the expressly authorized platform-owner procedure described above;
a closed Issue or available SSH transport alone does not prove such an operation
has run. Do not invoke raw kubectl apply, upload arbitrary YAML or manufacture a
root workflow identity to work around this boundary. Record the initial bounded
executor operation and ownership hand-back before dispatching this profile.
