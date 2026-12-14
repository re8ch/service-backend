# Selected release dependency closure

`dependency_closure.py` is a read-only library and local CAS inspection CLI.
It extends the existing immutable bundle/accepted-state boundary; it does not
replace `ssa_executor.py`, its permission preflight, GitHub approval, signatures,
cluster receipts or the fixed-profile root authority.

## Immutable inputs

A reviewed dependency node has exactly `id`, `kind`, `repository`, `workflow`,
`revision` (full Git commit), `valueDigest` (sha256), and `dependencies` (node
sha256 references). Encode it using the module's `canonical` function. Store it
at `<cas>/<node-sha256-without-prefix>.json`. A dependency manifest must contain
no credentials, URLs with tokens, object payloads or Secret references.

The selected root has kind `contract`; its valueDigest is the reviewed
ReleaseContract digest. Its transitive closure must include authority,
renderer, root-seed, runtime-image, permission-schema, migration-schema and
consumer-schema nodes. Use a reviewed digest for an explicit not-applicable
schema when the selected contract has no migrations, rather than omitting the
schema. Value digests name actual reviewed artifacts/schema bytes, not mutable
image tags. The root-seed valueDigest consumes the accepted fixed-profile
summary from #3712; its revision is the reviewed seed source revision.

Only reachable nodes are loaded. The loader must enforce the current tenant's
CAS authorization before access; a digest does not grant access. Give each
authorized session its own Resolver. The hot cache stores verified immutable
nodes only. Changed nodes receive new content addresses; unchanged transitive
nodes are reused. There is no global writer lock or private-chart fetcher.

```sh
python operations/releases/dependency_closure.py \
  --cas /path/to/authorized/cas --selected-contract sha256:<node-digest> \
  --product-digest sha256:<already-verified-product-digest> \
  --scope /path/to/scope.json
```

Scope contains organization, cluster, namespace and clusterBindingDigest
(`sha256:` prefixed). The output is an inspectable lock, separately addressed
by lockDigest. Product bytes and their original signature remain unchanged.
Sign/verify the lock through the existing provenance authority as a separate
artifact bound to the product digest; never rewrite the original signature.
A content hash alone is not an accepted signature.

## Integration boundary

Call `Resolver.resolve` after reviewed contract selection and artifact digest
verification. Match the selected contract valueDigest to the actual contract
before accepting the lock. Call `preflight` before signing/approval and again
immediately before execute, inside the existing writer critical section.
The trusted observe adapter must read the exact cluster/tenant accepted profile
and schema state, then obtain effective-permission and drift proof from the
existing executor. It returns scope, valueDigest, revision, observedAt (Unix
seconds), permitted and driftFree. Missing/stale/wrong-target/expired evidence
fails closed and reports the exact owner repository/workflow. Never cache this
adapter's results, accept a tenant-uploaded observation as proof, or treat a
receipt of unbounded age as current authorization.

Each attempt has its own attemptId and freshness-bounded report. Satisfying a
missing platform prerequisite changes this report, not productDigest or the
original signature. A changed reviewed requirement creates a new dependency
lock and must pass its own acceptance. Attach existing promotion, authority,
root profile, apply and consumer-probe operation/receipt references in the
release transaction (#4140), rather than creating another event store.

This primitive does not install a runtime observer, sign a lock, or wire a
workflow gate automatically. Production adoption depends on the authoritative
profile summary from #3712 and workflow wiring of the trusted accepted-state adapter; current main
must not be described as already enforcing a pre-approval closure gate.

## Validation

`python -m pytest -q tests/test_dependency_closure.py` verifies lazy loading,
transitive deduplication, immutable inputs, stale pins/schema, runtime freshness,
target isolation, replay and concurrent independent tenant sessions.
`python operations/releases/benchmark_dependency_closure.py --iterations 100`
measures cold/hot in-process resolution with fetch counts and concurrent tenant
sessions. It is a synthetic resolver benchmark; it excludes network, registry,
workflow queue, signing and real cluster execution latency.

## Accepted profile consumer and executor hook

`dependency_admission.py` implements the read-only consumer. It verifies the
actual contract digest, signed product OCI digest, independently verified lock
digest, reviewed selected-node digest, and authenticated tenant/target scope
before reading runtime state. `require_admission` raises `DependencyBlocked`
with a redacted owner-routed report before a calling pipeline can sign/approve.

`AcceptedProfileObserver` reads the exact reviewed root-owned ConfigMap using
`executor_summary_reader`. The profile producer must atomically publish
`dependency-summary.json` beside `accepted-state.json` in that ConfigMap. The
new `schemas/dependency-profile-summary.schema.json` specifies schemaVersion,
exact scope, profileDigest, and dependency id/valueDigest/source revision. The
profile digest must equal the actually applied, accepted, unblocked state;
root-seed comparison uses the applied digest rather than a summary entry's
claim. The existing accepted-state schema is also validated. The reader must
have read-only access to this root-owned location; a tenant-writable ConfigMap
or an uploaded JSON file is not an authoritative profile summary.

One immutable snapshot is shared within each attempt, including failed reads;
a subsequent attempt resets it. Effective permission and drift checks are
mandatory live callbacks, not flags trusted from the summary. All observations
are judged at completion against the freshness budget. Pass a clock callable
(e.g. `time.time`) in real execution so API duration cannot extend proof life.
Successful evidence includes the accepted profile operation ID and sanitized
dependency digests/revisions, linking prerequisite acceptance to the current
attempt without exposing payloads or credentials.

`ExecutorAdmission` composes through `Executor(dependency_gate=gate)`. Its
`load_verified_lock` callback returns the separately provenance-verified lock
and digest; its observer factory receives verified product objects and builds
the read-only proof adapter. Reviewed scope and selected-node digest must come
from platform policy, not tenant request fields. The executor invokes this hook
inside its existing writer lock after product signature verification and before
dry-run/apply or accepted-state changes. Negative, misbound or expired reports
cannot reach workload mutation. Existing suspend/resume/reset controls do not
reapply product objects and retain their own state authorization path; a stale
workload prerequisite must not prevent suspension. Its `last_report` is available for the caller's existing
operation evidence artifact. Completed idempotent operations reuse their result
without another mutation. A new operation always performs fresh admission.

The hook is opt-in at the existing Python composition boundary. No production
workflow enables it yet: #3712 still needs to publish the authoritative summary,
reviewed per-contract policy must select the graph, and the existing signing/
approval workflow must load a verified lock and call the same admission before
requesting approval. The CLI executor has no flag that accepts arbitrary
uploaded dependency proofs. These missing deployment integrations remain
explicit blockers to closing #4138.

Use `ProfileObservers` to route dependency IDs to their reviewed owning release
readers. A root-owned profile supplies only root/permission/authority facts it
actually owns. Migration and consumer schemas can come from their own accepted
release state; do not copy those authorities into a root controller. Each
unique owner is read once per attempt. An unmapped dependency fails as missing,
with no fallback to an arbitrary tenant-selected backend.

The current #3712 implementation draft, PR #4153, provides fixed-profile
compilation and accepted-state/readback primitives. It does not yet publish
`dependency-summary.json`, and its main-cluster profile contracts lack explicit
clusterBindingDigest. These are concrete producer integration requirements;
this consumer fails closed rather than inferring a binding or inventing an
accepted summary. The executor admission hook and PR #4153's optional writer
fence compose at separate points in the existing reconcile critical section.
