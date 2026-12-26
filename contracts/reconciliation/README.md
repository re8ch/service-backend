# RE8CH reconciliation and patch ownership

## Customer acceptance

`main-domain-reconcile.yml` observes only accepted contracts owned by
`re8ch/service-backend` under `contracts/releases/main-domain`, targeting `re8ch`.
The authority ledger and `static-domain-authority.yaml` identify independent
execution owners. A reference to an external authority does not transfer its
implementation or delivery ownership into this repository.

Acceptance uses the same target, accepted artifact, bounded identity, managed
object readback and RE8CH consumer evidence. Delivery, runtime health and Actions
execution are separate signals. Missing evidence remains Unknown. An external
provider workflow failing is not itself a failed RE8CH reconciliation. A real
RE8CH consumer failure is still a customer incident, attributed to its observed
dependency rather than hidden by a healthy provider badge.

Independent 8i and biziops supplier relationships are declared in
[the supplier/consumer registry](../supplier-consumers/README.md). RE8CH consumes
both; Atlantic consumes 8i only. Their provider workflows are display-only in
customer reconciliation, just like the network provider.

`pillars-infra/network-gitops` owns network delivery. Its status is display-only
in this repository's README/Pages. Its release receipts must not dispatch a
customer reconcile or open/close a service-backend reconcile incident. Shared
cross-domain cloud observations remain informational, with neutral Checks;
they do not redefine the customer acceptance boundary.

## Patch classification

| Change | Authoritative home | Acceptance |
| --- | --- | --- |
| Reusable protocol, origin validation, idempotency, authorization or input validation | Provider product/control repository | Tenant-independent tests and bounded runtime readback |
| Memory, replicas, allowed serving nodes, endpoint/profile bindings | RE8CH customer intent or protected customer profile | Exact customer target and real consumer probes |
| Customer integration and dependency handling | service-backend customer integration | RE8CH API/usage contract |

Customer configuration is not a new provider default. Recovery values must not
be baked into generic algorithms as RE8CH names, addresses or special branches.
Reusable logic stays upstream; this repository stores reviewed references and
customer intent, not a copied provider implementation. Product defaults require
product-wide evidence. Node failure is a resource-operations concern; isolating
it from critical serving paths is a platform responsibility. Recovery is gated by
critical customer use, not every best-effort worker becoming Ready.

## Atlantic: shared repository, independent execution

Repository separation follows product ownership, not cluster count. Keep RE8CH
inventory, customer bindings and consumers of Atlantic in this customer repository.
Provider-owned Atlantic implementation remains with its provider. Current
main-domain contracts all target `re8ch`; references such as Headlamp's Atlantic
connection are main-cluster consumer configuration, not Atlantic delivery code.
There is no separate Atlantic deployment root here to extract in this change.

Any future RE8CH-owned Atlantic release requires a separate contract root and
workflow/profile, cluster API and CA, OIDC audience, protected Environment, RBAC,
artifact/accepted state, receipt and runtime acceptance. It cannot enter the main
replay matrix, inherit main success, or use main credentials as fallback.
Each result is identified by repository, cluster and release. Shared renderer
and validator code is acceptable; shared target defaults or combined success
criteria are not. Cross-cluster consumption is tested separately from delivery.

Existing access references are not evidence of compliant transport or healthy
consumption. In particular, the legacy Headlamp Atlantic kubeconfig still uses
an AmongCluster endpoint. The federation contract forbids using AmongCluster as
a Kubernetes control proxy; migrate that binding with the exact cluster API,
CA, credentials, RBAC and real-consumer probes as a separate access change.

No historical contract, provider access reference or live resource is deleted
merely to improve a badge. Moving an owned product later requires an explicit
authority handoff, rather than two active writers.
