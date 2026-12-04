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
retryable and never copies exception bodies. The GitHub query adapter uses the existing native VictoriaLogs collector for
searchable container-stream receipts; it does not send or replay workload logs.
Per-attempt log ingestion has separate pending/acknowledged/failed state.

The existing `state-patch`/`hydrate` path checkpoints evidence in the private
release-state ConfigMap with its resourceVersion precondition. Checkpoints are
bounded to 256 KiB and 64 entries; noisy attempts are truncated explicitly and
omitted envelopes counted. The older `persist` workflow path is not integrated.
Expiry is 14 days. Reads reject expired evidence; `prune` deletes local expired
rows and records deletion audit entries. Checkpoint generation excludes expired
entries; physical ConfigMap removal requires the next state persistence run.
The GitHub observer schedules a daily Robot-only private Project sweeper. It
erases expired draft bodies, verifies erasure, then deletes Project membership.
The native VictoriaLogs retention policy independently removes 14-day log and
watch records. Release checkpoints remain bounded and exclude expired entries
on their next canonical state persistence; no second cluster writer is added.

Authenticated hosts must derive subject, operator permission and namespace owner
bindings from trusted authorization. Unknown ownership is operator-only. Tenant
reads omit workflow, cluster and release identity; successful and denied reads
are audited locally. These primitives are not yet a published Monitoring tool.
Never upload the database or checkpoints to public Actions artifacts or Issues.

The observability authority extends its existing OpenTelemetry collector with
namespace-bounded Pod/Job watches and a fail-closed field allowlist. The native
VLAgent retains its existing file-tail/checkpoint/queue path. Watch snapshots
contain UID/owner/container bindings and selected status fields, never specs,
messages or annotations. They remain queryable after workload deletion.

The diagnostic adapter matches namespace, controller Job UID and every observed
container ID against searchable native records. HTTP success or another Pod's
stream never acknowledges ingestion. Queries project only stream/binding fields,
not `_msg`. New records may be pending until collector flush; the worker retries
asynchronously for at most 90 seconds and publishes failed on deadline. Waiting
containers without an ID become not-started failures after the observation window;
query failures are explicit. No network wait is added to release SSA or admission.
A request UUID identifies an immutable snapshot; use another UUID for another read.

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
