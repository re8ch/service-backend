# Cluster-to-cloud delivery receipts

Cloud SSA writes reviewed desired state directly to a named cluster. It remains
the sole delivery writer. A future receipt agent is an outbound-only observer:
it may list and watch explicitly labelled accepted-state ConfigMaps and deliver
redacted receipts, but it cannot patch workloads, accepted state, release
operations or GitHub. The cloud intake cannot return Kubernetes commands.

## Protocol boundary

The authenticated identity is a projected, short-lived ServiceAccount token
with a receipt-specific audience. The cloud binds its subject, ServiceAccount
UID, cluster reference and cluster-binding digest to one registered cluster.
The body must contain the same cluster reference and binding digest. A mismatch
is rejected before a receipt is recorded. No GitHub App private key or other
long-lived cloud credential belongs in the cluster.

`schemas/cluster-release-receipt.schema.json` is the wire contract. Its input is
limited to the existing redacted `accepted-state.json` and `last-result.json`.
It excludes Secrets, logs, arbitrary object status and raw inventory. The
receipt ID is `sha256:` plus SHA-256 of UTF-8 JSON serialized with sorted keys,
no insignificant whitespace, and one trailing newline, before `receiptId` is
inserted. Send it as both `Idempotency-Key` and the body `receiptId`.

The cloud returns 201 for the first identical body and 200 with disposition
`duplicate` for a replay. Reuse of an ID with a different body is corruption
and returns 409. Authentication or target-binding errors are terminal. Network,
408, 429 and 5xx failures are retried with bounded full-jitter backoff and
`Retry-After`. Out-of-order receipts remain audit evidence but never regress
the cloud's current `(clusterBindingDigest, releaseId, sequence)` projection.

## Watch and recovery

Discovery is an exact label selector:
`delivery.re8ch.com/accepted-state=true`. An agent first lists authorized
namespaces, records the list resourceVersion, and watches with bookmarks. It
reconnects after ordinary watch termination and relists after HTTP 410. Pending
immutable outbox entries are delivered at least once and retained until an
acknowledgement validates against `cluster-receipt-ack.schema.json`. A cloud
outage degrades only receipt freshness; it must never block Kubernetes writes.

This first protocol change deliberately deploys no agent, endpoint, RBAC or
admission behavior and adds no cluster write operation. Existing Cloud SSA
state persistence attaches the discovery label to the ConfigMap it already
writes.

The mutable accepted-state ConfigMap preserves only its current result. A watch
that disconnects while several operations overwrite that object can therefore
recover the terminal result but can lose intermediate transitions. A production
outbox must be an immutable record per operation, created by the bounded SSA
writer as part of result persistence; the observer must not synthesize writes
through an admission webhook. Kubernetes cannot atomically update resources in
different namespaces, so the future design must co-locate the immutable outbox
with accepted state or define and test an explicit repair protocol before it
claims every-operation durability.
