# Suppliers, consumers and customer-data migration

[registry.json](registry.json) is the reviewed customer relationship declaration;
[schema.json](schema.json) bounds its public contents. It grants no runtime access,
installs nothing and makes no health claim. Existing accepted artifacts, writers
and credential custody remain authoritative until an explicit handoff.

| Supplier | Product source now | Intended repository migration |
| --- | --- | --- |
| 8i | `8iops/agent-gitops` | Already independent |
| biziops | `biziops/identity-gitops` | Transferred; historical signer remains `re8ch/identity-gitops` |

RE8CH consumes 8i and biziops. Atlantic consumes 8i only. The existing 8i customer
selection files describe product components, not proof of an installed native
instance. Atlantic's independent reconciler remains pending. A migration target
is never substituted for a current repository in delivery or signature checks.

## Data ownership

| Content | Authoritative custody |
| --- | --- |
| Product code, schemas, generic defaults, synthetic fixtures | Supplier product repository |
| Public logical selection or sanitized aggregate | Explicitly reviewed public declaration |
| Instance configuration and customer identity mappings | Customer-controlled private configuration or authenticated runtime |
| Business records, user content and operational databases | Customer runtime/data systems, never GitOps source |
| Credentials and private keys | Approved customer secret custody; only opaque references in reviewed configuration |

RE8CH should retain a small map of approved supplier revisions, logical targets,
capabilities and acceptance evidence. It should not become the supplier product
source or a warehouse of customer records. Customer data moving out of RE8CH
also does not mean moving it into a public supplier repository. The public
[evidence privacy contract](../public-evidence-privacy/README.md) still applies.

Legacy 8i customer profiles currently remain in the provider repository. Extraction
is planned, not asserted complete. Before moving each profile, identify its
owner, public disclosure consent, private destination, secret references and
retention requirements. Product tests use synthetic fixtures rather than copies
of real customer profiles or data. Do not delete historical evidence to disguise
an incomplete extraction.

## Consumption and acceptance

Each installation binds its customer, exact cluster/namespace identity, accepted
product artifact, bounded credential, inventory, writer and revocation/retention
policy in protected custody. Customer-issued invitation and effective RBAC are
required; a registry entry, provider badge or active grant does not supply them.
8i's existing customer-native invitation and legacy SSA are separate writer modes,
with an explicit handoff per installation. No fallback between credentials or
cluster targets is allowed. biziops owns its service installation and bounded delivery. Its `clusters/re8ch`
root consumes RE8CH metal/cluster resources; it is not a RE8CH-controlled IdP
profile or a logical biziops tenant inside PG Identity. The customer binding
references only the supplier API contract, never its deployment root. This
declaration grants no customer control over the IdP and invents no native installer.

Provider build/reconcile failures belong to that supplier. RE8CH consumer failures
remain customer incidents linked to the dependency. Provider receipts cannot
dispatch service-backend reconciliation or open/close its incidents. Cluster
consumer acceptance requires exact target and identity, fresh deployment
readback and a real consumer probe; missing evidence remains Unknown.

## Migration sequence

1. Inventory customer-specific data/configuration and choose its protected owner.
2. Prepare supplier interfaces, immutable artifacts and each consumer's private binding.
3. Review repository/App/Environment/package access and new execution identities.
4. Perform one explicit ownership handoff; preserve old artifact digests and
   signer provenance, then verify effective access and consumer behavior.
5. Retire the previous writer and remove obsolete customer-specific source.

Repository transfer, issuer changes, data movement and deployment are separate
execution steps. No new controller, polling loop or repository split is required
by this declaration. Follow [the reconcile boundary](../reconciliation/README.md).

## biziops runtime handoff accepted

The supplier runtime completion is recorded in
[biziops/identity-gitops#198](https://github.com/biziops/identity-gitops/issues/198).
The product model is Identity and Billing, connected by the independently
reconciled Bifurcate integration/usage component. RE8CH is one customer record
with three deployment columns. Each scoped accepted-state and runtime receipt
remains independent; no customer or peer conclusion supplies product success.

Identity, Billing, native payments and usage runtime custody belong to
`biziops/identity-gitops`. Service-backend does not publish their product images,
replay their old release roots, initialize supplier schema or manage their
signers. The source roots here retain customer integration/extensions only;
frozen historical accepted artifacts are blocked from publication, not rewritten.
ToolHive is an agent integration. Catalog identity acceptance does not call its
canary or report agent readiness. Customer K8s authorization is separate evidence.

Hyperswitch, Superposition and dedicated Redis workloads/services and obsolete
Jobs were retired by the supplier. Persistent data/PVCs were retained. The backend
reactivation templates, vendor seed/schema, module source and remaining payment
publisher were removed. Keep approved encrypted secret custody and historical
receipts; do not reconstruct the stack from an old snapshot or restore its writer.
The local source inventory is not authorization to touch retained persistent data.

Native Payment Registry and Commerce readiness returned 200. The retained
credential-rotation verification and native WeChat reconciliation succeeded.
Metering uses retained storage with encrypted recovery and conflicting event-ID
replay rejection. Pricing and automatic charging are disabled. These statements
are dated evidence, not a live health promise or a completed commercial settlement.
