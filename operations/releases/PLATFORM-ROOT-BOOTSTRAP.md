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
Preview performs a server dry-run and returns a plan hash; apply requires that
exact hash, performs ownership takeover only for the fixed Role, and verifies
the complete rules readback. It does not accept arbitrary manifests or expose a
general force-conflicts switch.
For CA/OIDC rotation, stage the reviewed new trust configuration and pinned CA,
prove the new positive identity and old/wrong identity denials, then retire old
trust. No credential material belongs in evidence or Git.

Identity OAuth v2 uses the merged, revision-pinned identity executor access seed.
Its consumer release remains separate from root trust installation and requires
effective RBAC and migration Job readback.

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

The shared-writer Lease intentionally starts disabled. Initial trust establishment
uses the signed fixed profiles below and the expressly authorized platform owner;
a closed Issue or available SSH transport alone does not prove such an operation
has run. Do not invoke raw kubectl apply, upload arbitrary YAML or manufacture a
root workflow identity to work around this boundary. Record the initial bounded
executor operation and ownership hand-back before dispatching this profile.

## Initial root trust and shared writer installation

Publish the nine `initial-root-trust-*` profiles with the existing root publisher.
Each immutable artifact and successful publisher completion receipt is consumed
by `platform_root_initial.py plan/apply` on the verified native owner host. Use
`--approval-ref issue://re8ch/service-backend/3712` and the same audited temporary
writer-ownership reference; no local YAML, URL, command, namespace or RBAC input
is accepted. Each apply requires its exact current preview plan hash.

Install these namespace cohorts first: `ai-operations`, `api-conformance-runners`,
`auth`, `re8ch-default`, `supabase-identity`, `supabase-pg-re8ch`,
`tenant-infrastructure`, and `toolhive-system`. The `initial-root-trust-cluster`
cohort is last. Its preview and apply verify all eight cohorts' durable accepted
state, current source payload digest and exact object readback before enabling
the admission policy bindings. Within each cohort, state/Lease and access objects
precede policy guards. The complete disjoint inventory is the canonical union of
`platform-root-trust.yaml` and `writer-fence-access.yaml`; no source object is
omitted, including the journal/consumer first-install objects.

The Lease is installed empty and **disabled**. Installation does not activate the
protocol or claim runtime consumer health. After all writers have adopted the
protocol and their effective permissions are proven, perform the independently
reviewed native-owner activation, then return ownership to bounded Cloud SSA.
An initial profile may replay its accepted digest without object/state writes
before ownership return; after the fence is enabled, first-install profiles fail
closed rather than reset it. Runtime root releases use the existing-only channel.
