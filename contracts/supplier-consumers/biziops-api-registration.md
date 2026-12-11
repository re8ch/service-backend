# biziops API registration and installation contract

Owner: `biziops`; product repository: `biziops/identity-gitops`.
Execution and evidence: [service-backend#4697](https://github.com/re8ch/service-backend/issues/4697).
This is desired registration scope, not an activated Catalog record, native
installer implementation or commercial readiness attestation.

## Product authority

biziops supplies PG Identity, organization authorization, third-party service
registration, Open OAuth, independent Bifurcate CLI access, usage accounting,
corrections/refunds, reconciliation and contribution Credits. Identity authenticates
subjects and resolves active organizations; the existing PostgreSQL Catalog
remains the sole service/tool publication authority. Existing business data and
accepted writers retain custody until an explicit reviewed handoff.

RE8CH provides physical facilities and consumes the product; pillars-infra owns
network service; strata-silica owns storage; 8i owns self-hosted agents. Source
builds and image storage are outside this registration. Registering the supplier
does not transfer any dependent product's source or runtime authority.

## API publication

Publish through the existing Catalog registration, immutable revision, audience
and binding model. Pin each independently owned service endpoint, exact API
schema digest, implementation revision and artifact digest before activation.
Protected identity/installation/ledger administration requires protected
registration; ordinary service submissions cannot publish or override it.
An unavailable registration operation is a publication gap, not authority to
write Catalog tables using another credential or restore shared tenant-api.

Supplier OpenAPI declarations cover PG Identity and organization operations;
installation lifecycle; service registration and revision activation; usage,
correction/refund and reconciliation; capacity and contribution Credits.
OAuth discovery and the CLI must identify their independently owned service.
Reuse published operation IDs and schemas; new contracts must be implemented
and verified in their owning product before discovery advertises them.

Every mutation binds the authenticated organization, caller authority, resource
ownership and stable idempotency key. Identical retries return the original
result; a reused key with a different payload fails with a conflict. Organization
IDs supplied by clients never override authenticated membership or authority.
Use the existing API conformance system with pinned schema, allowed operations,
synthetic canary and cleanup/reversal contract before enabling mutation checks.

## Invitation and manual installation

Both entry paths establish the same installation lifecycle and protected
customer binding. An invitation is customer-issued, expiring, single-use and
bound to the intended customer, exact target, accepted artifact and permissions.
Manual installation verifies the same facts and records explicit customer
acceptance. Neither path inherits access from the supplier's organization.

Bifurcate requires **cluster-admin throughout operation**, including creation of
cluster resources. Disclose this before either path is accepted; do not silently
substitute restricted RBAC and report success. Each installation has its own
runtime identity, protected credential reference, effective authorization check,
audit history and revocation mechanism. Keep credential values outside Git,
public API output and CLI logs. Revocation must stop new privileged operations;
customer retention and data export are separate from resource deletion.

Cluster-admin is an authorization requirement, not ownership of all cluster
objects. Preserve one active delivery writer and exact accepted inventory. The
existing biziops bounded Cloud SSA path remains authoritative until a reviewed
native installer and explicit inventory/writer handoff are accepted. Installation
must not overwrite network-, storage-, agent- or customer-owned objects merely
because its identity has permission. Capacity preflight must verify the requested
compute/storage/network and customer quota; missing resources leave installation
pending or rejected rather than partially claiming readiness.

## Identity and customer data

Supabase Studio is a protected administrative interface. PG Identity and Open
OAuth implement authentication and authorization using versioned database
schemas and the independent identity runtime. Studio availability alone does
not prove OAuth readiness. Database migrations require ordered versions,
compatibility verification and explicit execution receipts; do not replay
one-shot migrations as continuous reconciliation.

Require exact redirect URI validation, authorization code replay denial, PKCE
for public CLI clients, issuer/audience validation, bounded session lifetime,
rotation/revocation and organization-scoped consent. Test login, refresh,
organization switching, denial and reconnection using the real CLI and OAuth
consumer. No credentials may be embedded in command arguments or artifacts.

Customer business records, identity mappings and credentials remain in protected
customer custody. Enforce organization isolation in APIs and database policies;
privileged administrative access is explicit and audited. Require encryption in
transit and at rest, protected key custody, scoped Studio access, tested encrypted
backup/restore, retention/deletion controls and sanitized audit export. Public
fixtures contain synthetic data. Commercial readiness requires negative tests
across two independent customer environments, including database and log access.

## Compute allocation, usage and contribution Credits

Distinguish offered capacity, accepted allocation and measured consumption.
Record supplier, installation, resource class, unit, measurement interval,
quantity, evidence reference and versioned allocation policy. CPU, memory and
accelerator quantities retain their units; do not combine unlike units or
convert unverified advertised capacity directly into spendable Credits.

Only verified, policy-eligible contribution produces Credits. Pin conversion,
precision, rounding, caps and effective policy version before posting. Record
allocation/reservation, consumption, release and supplier contribution separately
so shared capacity and resubmitted intervals cannot earn twice. Corrections of
accepted measurements must reconcile the corresponding Credits.

Usage ingestion uses a stable source event identity scoped to its authenticated
supplier/customer/installation. Concurrent retries post at most once; changed
payloads conflict. Reject unauthorized, invalid-unit, overlapping or unverifiable
measurements according to the published policy; preserve rejected evidence in
protected audit custody. Late events follow an explicit settlement-window policy.

Financial postings are immutable and balanced. Corrections, refunds and disputes
reference the original event/posting and append compensating entries; never
rewrite settled history. Enforce partial-refund limits and reject excess refunds.
Reconcile source measurements, accepted usage, allocation and ledger balances by
supplier/customer/period. Unresolved differences remain visible and prevent a
successful settlement claim. Credits do not imply a cash redemption or pricing
policy that has not been published and accepted.

## Acceptance and operations

Each independent product owns customer-scoped log permissions, queries, alerts,
release evidence and operational responsibility. Prove cross-customer denial and
supplier support access boundaries. Sentry remains a candidate analysis entry;
this contract creates no Sentry project or collection integration.

Activate only with exact target/effective RBAC, one accepted writer, immutable
release and migration receipts, Ready Catalog revision/audience/binding, and
real-consumer success/denial/reconnection evidence. Verify invitation and manual
installation, CLI/Open OAuth, Studio isolation, backup restore, usage replay and
concurrency, corrections/refunds, reconciliation and contribution allocation in
two customer environments. Record sanitized evidence in the owning Issue and
observability systems. Unknown evidence stays Unknown; a registry row, active
grant, passing CI or healthy Pod cannot establish commercial readiness.
