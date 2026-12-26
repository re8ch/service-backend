# Billing Supabase

This directory defines a complete Supabase runtime dedicated to the existing
`re8ch_billing` database. It never targets `re8ch_identity` and does not reuse
Identity JWT, database, Storage, Realtime, dashboard, or service-role secrets.

The Identity delivery domain owns this runtime's platform lifecycle because
Billing is administered with User Hub organizations and identity policy. GitHub
Actions and the bounded cloud SSA executor apply that domain's reviewed bundle.
Billing keeps its separate database, schema, service accounts, JWT signer,
Secrets and public contracts. The Agent domain owns Catalog/Bifurcate and must
not include Billing objects.

The manifests are declared in the Identity domain, but rollout remains gated
on the database and Secret preflight below. Missing preflight material is a
hard stop; it must not be replaced with GitHub registry credentials or shared
Identity service-role keys.

## Authority and public contracts

- `billing-supabase.re8ch.com`: Auth, REST, Realtime, and Storage only.
- `billing-studio.re8ch.com`: Studio through Kong dashboard Basic Auth.
- `db-rw.re8ch.com/auth*` and the existing Identity RPC paths remain bound to
  `re8ch_identity`; `db-rw.re8ch.com/commerce*` is the stable path contract for
  the PostgREST instance bound to `re8ch_billing`.
- `db-ro.re8ch.com/commerce*` is the read-only equivalent. The current Payments
  PostgREST deployments continue serving both paths until parallel acceptance
  passes, then only their backendRefs change.
- Identity federation uses the existing Identity issuer. Billing GoTrue has
  signup disabled and uses its own signer and session store.

## Identity boundary

There is no cross-database foreign key, FDW, dblink, user mirror, or profile
cache between `re8ch_identity` and `re8ch_billing`. Commerce tables store the
canonical Identity `sub` UUID directly (`payer_subject`, owner subject, and
equivalent domain columns). `billing.current_identity_subject()` validates and
returns that UUID from the signed request claims for RLS/RPC use. When Commerce
needs mutable user, organization, or disablement data it calls the Identity API;
it does not join across PostgreSQL databases.

The Commerce/Payment API remains the token-exchange boundary. Browser clients
authenticate with Identity and receive short-lived, audience-limited business
JWTs; they never receive a Billing service-role key. This keeps the two database
roles and DSNs independent without inventing a second consumer identity model.

Self-registered tool publication and unpriced usage intake use the separate
[`bifurcate` authority contract](TOOL-PUBLICATION-AUTHORITY.md). Those runtime
writes are organization-owned Billing state and never require a GitOps edit.

Organization-owned cluster associations use the reviewed
[`org-cluster-bindings.sql`](org-cluster-bindings.sql) runtime authority contract.
Its API and adoption boundaries are documented in
[`ORG-CLUSTER-BINDINGS.md`](ORG-CLUSTER-BINDINGS.md). Binding rows are runtime
writes in Billing/Bifurcate and are not emitted as one GitOps object per cluster.

## Required preflight

Use the authenticated platform administrator catalog. Do not connect with
local Pigsty credentials or print Secret values.

1. Record PostgreSQL version, primary/replica state, pgBackRest/PITR health,
   `wal_level`, available extensions, migration 057, and the presence/counts
   of `payment`, `commerce`, `billing`, and `omni_ledger` objects.
2. Confirm there are no conflicting `auth`, `storage`, or `_realtime` objects.
3. Plan and apply `roles.sql` against `postgres`, then `bootstrap.sql` against
   `re8ch_billing`, in separate reviewed calls. Keep the RW role Serializable
   and the RO role transaction-read-only.
4. Register a confidential OIDC client in Identity with the exact callback
   `https://billing-supabase.re8ch.com/auth/v1/callback`.
5. Provision the independent `supabase-billing-harbor-pull` registry credential
   and `supabase-billing/supabase-billing-secrets` through the approved secret
   manager. The runtime Secret contains:

   `ANON_KEY`, `SERVICE_ROLE_KEY`, `JWT_SECRET`, `DASHBOARD_USERNAME`,
   `DASHBOARD_PASSWORD`, `BILLING_META_DB_PASSWORD`,
   `BILLING_META_DB_PASSWORD_URLENCODED`, `PG_META_CRYPTO_KEY`,
   `GOTRUE_DB_DATABASE_URL`, `PGRST_DB_URI_RW`, `PGRST_DB_URI_RO`,
   `STORAGE_DATABASE_URL`, `REALTIME_DB_PASSWORD`, `REALTIME_DB_ENC_KEY`,
   `SECRET_KEY_BASE`, `IDENTITY_OIDC_CLIENT_ID`, and
   `IDENTITY_OIDC_CLIENT_SECRET`.

Every database URI must name `re8ch_billing`. Storage uses its own 20 GiB
`rbd-r640` PVC and may be expanded but never shrunk.

## Ownership repair and migration authority

Legacy Billing objects created by `postgres` or `supabase_admin` must be
normalized once before later Catalog migrations. Use the administrator-only
`repair_re8ch_billing_ownership` tool with its plan/apply hash workflow and a
reviewed PR reference. The operation is fixed to `re8ch_billing` and the
`billing`, `payment_api`, `commerce`, and `commerce_api` schemas; it does not
accept arbitrary SQL or credentials.

The repair creates the NOLOGIN roles `re8ch_billing_owner` and
`re8ch_billing_migrator`, transfers only legacy business objects owned by
`postgres` or `supabase_admin` to the owner, and grants the migrator through
the existing server-side platform identity. Subsequent `postgres_admin_sql`
writes to `re8ch_billing` execute after `SET ROLE re8ch_billing_migrator`.
Read-only inspection remains under `supabase_admin`. Do not use
`REASSIGN OWNED BY postgres`, because it can capture extension or unrelated
objects in the same database.

`runtime-authority-migrations.yaml` packages the reviewed Tool Publication and
Org Cluster Binding SQL into versioned, retry-bounded Jobs. A schema change
requires a new Job/ConfigMap version; ordinary publication, installation,
binding, usage, and organization-cluster registration remain runtime database
writes and never create a per-registration GitOps object.

The Jobs run in `supabase-pg-re8ch` and reuse the existing managed
`supabase-pg-re8ch-secrets` keys `POSTGRES_USER_READ_WRITE` and
`POSTGRES_PASSWORD`. That is the same server-side `supabase_admin` path used by
the reviewed administrator workflow; the SQL immediately sets the bounded
NOLOGIN role `re8ch_billing_migrator`. No second password, copied Secret, or
hand-built database URI is introduced. Rotation remains owned by the existing
Supabase credential workflow.

`tenant-runtime-state.sql` is deliberately not wired to a Kubernetes Job or
ConfigMap. Its adjacent SHA-256 file is the reviewed schema artifact record;
plan, apply, and readback run through the administrator-only Supabase MCP/pg-meta
path authorized by pg-identity and OpenOAuth. Follow-on schema changes are
separate immutable artifacts. Apply
`tenant-runtime-collaboration-workload-v1.sql` with migration name
`tenant_runtime_collaboration_workload_v1_74e9db6c` before publishing a tenant-mcp
revision that reads `workload_subject`; then read back the column and unique
partial index without selecting connection rows.
Apply `tenant-runtime-collaboration-provider-credential-v1.sql` before publishing a runtime that reads `provider_credential_ref`. This additive column stores only the provider broker reference; credentials remain broker-owned.
Apply `tenant-runtime-doubao-auth-v1.sql` with migration name
`tenant_runtime_doubao_auth_v1_53364ef9` through the same reviewed migration
preview/apply workflow before enabling Doubao authentication. The tenant
runtime role receives DML on the three token-protocol tables but never schema
DDL.

Pigsty remains responsible for database cluster topology, not
application-schema execution. Git records the SQL, digest, and audit reference
but is not the SQL execution control plane.

The initial migration is named `tenant_runtime_state_v1_2b93741b`. Dedicated
migration execution and its `tenant_runtime.admin_database_operations` ledger
both use the governed `re8ch_billing` backend, independently of the MCP Catalog
connection. An absent target ledger is rejected; empty-database initialization requires a
separately reviewed native workflow. If the ledger exists without the operation record,
recovery verifies the complete base columns, constraints, indexes, RLS policies
and grants before recording the prior outcome; it does not reapply the SQL.
Partial or mismatched state fails closed. Read back the target ledger and schema
before proceeding with follow-on migrations. This path never enables SQLite or
executes SQL locally.

PostgREST continues to expose only `payment_api,commerce_api`. Org Cluster
Binding is available through its three `commerce_api` RPCs. The raw
`bifurcate` schema is intentionally not exposed: Catalog/Bifurcate services use
the narrowly granted `billing_commerce_runtime` projection and
`accept_usage_event` function through their server-side database connection.
6. Start GoTrue, Storage, and Realtime privately so they initialize their
   managed schemas. Then plan and apply `post-start.sql` to install the
   canonical Identity-subject claim helper, private Storage owner policies, and
   private per-user Realtime policy. Stop rollout if the managed schema shape
   differs.

## Activation and rollout

After preflight, verify R640 allocatable resources and current requests, then
submit the already-declared Billing resources through the protected Identity
Cloud SSA path. Acceptance must bind the signed repository revision, immutable
bundle, SSA receipt and runtime health from the same cluster.

Run internal component health and auth federation first. Then expose the two
DNS names and run REST RW/RO denial tests, cross-user Storage denial, private
Realtime topic denial, and Studio administrator access. Run payment contract
tests and ledger invariants without real funds. Only after parallel acceptance
may the existing `/commerce` routes switch backendRefs to the new RW/RO
services. The `/auth` routes must remain unchanged and bound to Identity. Remove
the old Deployments in a later cleanup commit.

Rollback restores the prior HTTPRoute backendRefs. Never roll back database
schemas by deleting payment or ledger data.
