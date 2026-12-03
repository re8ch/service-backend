# Job evidence integration status

The executor creates a private per-release SQLite outbox after signature and
bundle validation, before SSA admission. It records categorized admission/apply
results without serializing command errors. Existing readiness reads also
project Job state. It adds no cluster reads, log permissions or network waits.

`EvidenceStore.observe` and `event` are adapters for authenticated runtime watch
input. They enforce cluster, namespace, Job UID and Pod controller-owner UID.
Pod attempts use an observation ordinal plus Pod UID and container restartCount;
the ordinal is not a Kubernetes retry index. Deletion tombstones preserve prior
terminal evidence. Logs accept fixed structured diagnostic codes only; arbitrary
stdout, termination messages, event messages, environment values, SQL and network
fields are suppressed. This deliberately does not provide arbitrary text logs.

`deliver` is an asynchronous worker primitive, not invoked from SSA. A sender
must acknowledge the exact snapshot digest as searchable. Delivery failure is
retryable and never copies exception bodies. No production sender is wired yet.
Per-attempt log ingestion has separate pending/acknowledged/failed state.

The existing `state-patch`/`hydrate` path checkpoints evidence in the private
release-state ConfigMap with its resourceVersion precondition. Checkpoints are
bounded to 256 KiB and 64 entries; noisy attempts are truncated explicitly and
omitted envelopes counted. The older `persist` workflow path is not integrated.
Expiry is 14 days. Reads reject expired evidence; `prune` deletes local expired
rows and records deletion audit entries. Checkpoint generation excludes expired
entries; physical ConfigMap removal requires the next state persistence run.
There is no scheduled retention sweeper in this change.

Authenticated hosts must derive subject, operator permission and namespace owner
bindings from trusted authorization. Unknown ownership is operator-only. Tenant
reads omit workflow, cluster and release identity; successful and denied reads
are audited locally. These primitives are not yet a published Monitoring tool.
Never upload the database or checkpoints to public Actions artifacts or Issues.

Before rollout, integrate the existing observability owner with Job/Pod watch
input, retained storage, exact-digest searchable receipts, authenticated Monitoring
reads and audit export. Verify short-lived Jobs against deletion/TTL, read-after-
write, image failures and admission denial through that actual path. No live
capture guarantee or browser acceptance is claimed by the local adapter tests.

Measure incremental local overhead by timing `begin` plus two `ssa` calls over
at least 100 fresh operation IDs with `time.perf_counter_ns`, reporting median
and p95 against the same loop without evidence writes. Measure checkpoint time
separately. Production measurements must additionally compare apply latency and
asynchronous time-to-searchable using the same operation ID; do not rerun a
mutating Job to obtain evidence.

## GitHub query worker

`github-diagnostics.yml` uses GitHub's native `issue_comment` hook and checks out
only main. It re-reads the triggering comment, authorizes repository writers or
explicitly configured requester App IDs, and validates exact target/Job UID.
The existing Maintenance App publishes fixed public status plus a private
Project reference. Detailed projected Job/Pod/Event evidence goes only to
private Project 2 after a privacy readback. Snapshot request IDs are immutable;
use a new UUID for another observation. A shared request ID never overwrites
terminal evidence after cleanup.

The protected `cluster-observation` environment needs `DIAGNOSTICS_BINDINGS`
containing projectOwner/projectNumber, optional requesterAppIds, and reviewed
cluster/namespace/context target entries. Its value is not logged. The current
OIDC setup accepts only the existing reviewed re8ch observer endpoint and
identity. The access manifest is a deployment proposal; it is not active simply
because it exists in this PR. Do not use a delivery executor credential.

The admission helper remains side-effect-free. It can validate durable request
receipts at the existing admission service; no GitHub or telemetry request is
made during admission. Production webhook registration and RBAC changes require
reviewed Cloud SSA delivery. Native GitHub hooks already provide workflow
queueing and attribution without a new polling service.

The `diagnostics-e2e` dispatch scope in the existing NodeContract observer is an
isolated runtime experiment: a GitHub-hosted K3s cluster, real terminating Job,
real Robot token, private Project publication and real Issue response. It does
not alter production Kubernetes or prove the default-branch Issue hook active.
