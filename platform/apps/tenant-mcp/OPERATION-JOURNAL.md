# Version 1 internal operation journal foundation

The version 1 foundation adds no HTTP route, MCP tool, dispatcher, provider execution or
startup migration. Existing service operations continue to use their current
paths until a separate adapter is reviewed. It does not claim those paths now
have durable receipts.

The separately reviewed [fixed v2 manual Identity read adapter](../../../operations/api-conformance/README.md#fixed-manual-identity-read-intake-disabled-preparation)
uses the same PG journal under a verified human platform Admin scope. Its
production activation remains default closed and requires separate delivery
evidence; the v1 service-only worker does not claim v2 commands.

## Authority and command boundary

`operationJournal` accepts only the authenticated `identityKey` context, never
a tenant or actor supplied as a request argument. Human contexts must contain
the same active organization and tenant. Execution methods additionally require
a trusted service identity for version 1. The caller remains responsible for authorizing the
specific operation immediately before admission and before provider execution;
this library does not create provider grants or restore revoked authorization.

Version 1 admits only parameter-free `sandbox.runtime.v1` suspend, resume and
delete commands. The immutable command contains action, same-tenant service
reference, service class, empty parameters and required resource UID/generation
preconditions. Other classes, create, arbitrary parameters and unversioned
commands are rejected. Adapters must compare those preconditions with the live
resource before executing; this foundation performs no external execution.

The command is stored in the admission transaction. There is no separate
artifact authority or requirement to create a CRD before database admission.
The request hash covers the normalized, versioned command, including action,
resource, class, parameters and preconditions. Nil parameters normalize to an
empty object; UID spelling normalizes to canonical UUID format.

No credentials, provider response bodies, free-form errors or large logs are
accepted by the command, stage or outcome APIs. Outcome/stage codes are bounded
constants. Original actor identity and per-event service subjects provide
attribution; raw bearer tokens are never stored.

## Admission, leasing and recovery

The existing `(tenant_ref,idempotency_key)` unique constraint serializes
concurrent admissions. One transaction inserts the operation, command/outbox
and Accepted event. The same key and command return the original operation ID
and its current receipt; a different command conflicts without a second intent.
Keys have no expiration or automatic garbage collection in this version.

`claim` uses PostgreSQL `FOR UPDATE SKIP LOCKED`, a fresh random lease token and
the database clock. A first claim returns Execute. A reclaimed Running or
ReconciliationRequired operation always returns Reconcile: the external effect
might already have happened. Such a lease cannot record DISPATCHING for the
original command. No automatic resend or retry controller is introduced.

A lease is bound to tenant, service subject, token and attempt. Renewals,
events and outcomes must still hold the unexpired lease at the database write.
An expired or replaced worker cannot publish a terminal result, even before
another worker claims the operation. Local worker clock and returned ExpiresAt
are informational, not authority.

Succeeded requires OBSERVATION_CONFIRMED. Failed is restricted to a definitive
PROVIDER_REJECTED or PRECONDITION_FAILED. An uncertain effect records
ReconciliationRequired/EFFECT_UNKNOWN, releases the lease and remains incomplete
for a later observing claim. Actual adapters must distinguish definitive
rejections from timeouts and supply real readback evidence before success.
The foundation does not itself prove an external effect or exactly-once delivery.

Stage events are append-only; event cursors are tenant-scoped and bounded.
Admission identity and command payload are immutable. Completed commands and
stage history cannot be deleted or truncated. Trigger guards remain effective
if an older bootstrap SQL grants table DELETE/UPDATE again; replaying this
migration also restores the least-privilege grants. A new execution attempt
does not erase an earlier actor or stage.

## Schema compatibility and activation

`operations/supabase-billing/tenant-operation-journal.sql` is a separate,
additive, replayable migration under `re8ch_billing_migrator`. It is deliberately
not wired into GitOps migration Jobs or runtime startup. Review and apply it
through the database migration authority before wiring a real adapter.

Legacy operation rows retain NULL journal fields and their existing JSON
results. Existing `operation_get` continues to read its original explicit
columns. The new library rejects a colliding legacy key with an explicit
reconciliation error: it cannot infer an accepted command, completed history,
actor, timestamps or stages from an old CRD or ID. Updating a legacy row into a
versioned admission is blocked. No CRD import or fabricated backfill occurs.

The existing server-held `billing_commerce_runtime` database role accesses these
internal tables. It is not a per-user SQL security boundary. Every library query
and mutation binds the trusted tenant; the schema is not a PostgREST API schema.
There is no new raw database or migration capability exposed to tenants.

Before a later production activation, reconcile the versioned bootstrap schema
contract and migration delivery owner as well as this SQL. Changing the old
bootstrap source/hash alone is not a reviewed deployment of this migration.

## Verification

Unit tests do not stand in for PostgreSQL concurrency. The opt-in
`OPERATION_JOURNAL_TEST_DSN` must identify a disposable loopback PostgreSQL server.
Each integration case creates/drops its own database, applies the old bootstrap
and this migration twice, and runs journal calls as billing_commerce_runtime.
Tests exercise concurrent admissions/claims, rollback, tenant separation,
legacy compatibility, database-clock expiry, restart recovery, stale-worker
fencing, uncertain outcomes and immutable history. The dedicated
`tenant-operation-journal` CI job supplies an isolated PostgreSQL service and
runs those cases with the Go race detector.
