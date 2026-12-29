# KubeVirt platform-root first installation

The [upstream release](https://github.com/kubevirt/kubevirt/releases/tag/v1.10.0)
is a cluster-wide authority. Its operator can create admission webhooks,
modify cluster RBAC, delete workloads across namespaces and patch nodes.
The protected placement label restricts scheduling. It cannot restrict those
API permissions. Do not use ordinary workload approval as installation consent.

The seed files retain the upstream schema, remove the standalone
`aggregate-to-admin` role, disable preemption for this priority class,
pin operator and operand images, and constrain placement to the pilot.
The operator manages additional resources after activation. Review its
generated inventory, webhook scope and RBAC independently before approving
the shared-cluster installation. Avoid overlap with other release writers.

## Preconditions and order

Require explicit cluster-owner approval and an exclusive window for all four
inventories, their state ConfigMaps and local receipts. Record approval on
the profile's linked Issue. Verify Node authorizer and NodeRestriction, then
confirm the approved KVM host in the authenticated topology. The foundation
profile binds only `re8ch.com.node-restriction.kubernetes.io/desktop-pilot=enabled`
on the existing reviewed node. It rejects any pre-existing pilot label or
manager, pins the live UID during planning and rechecks resourceVersion for
a single non-forcing SSA write. Other members remain create-only. Validate
actual label ownership and identity before proceeding.

Use the signed platform-root publication and audited first-install procedure
in [the delivery guide](README.md) separately for each profile. Recheck the
current plan hash and exact inventory at each step. The expected ownership
reference is defined in [the fixed module](kubevirt_initial.py).

| Profile | Bootstrap contents | Required observation before proceeding |
|---|---|---|
| initial-kubevirt-foundation | Pilot label, privileged namespace, KubeVirt CRD, non-default PriorityClass | Exact namespace owner and CRD Established |
| initial-kubevirt-operator | Dedicated ServiceAccount, Role, ClusterRole, corresponding bindings and pinned Deployment | Exact rule and subject readback, no pre-existing installation |
| initial-kubevirt-placement | Existing operator required node affinity and dedicated state only | Same Deployment UID and protected pilot, exact adjusted spec and available operator |
| initial-kubevirt-install | Single KubeVirt custom resource | Deployed phase, Ready components, handler only on pilot, KVM allocatable, expected admission and RBAC inventory |

Publication and first-install receipts establish artifact and object identity.
The initializer records apply-only evidence. Require independent runtime
observation including a disposable, network-isolated Linux guest before
publishing any Catalog service. This bootstrap grants no tenant account, VM,
CDI, ingress, egress or credential access.

## Operator scheduling correction

Obtain an exclusive amendment on the linked Issue for the existing
`kubevirt/virt-operator` Deployment, its required node affinity and the new
`kubevirt/ssa-state-platform-root-initial-kubevirt-placement` ConfigMap
and local checkpoint. Keep the original operator and foundation receipts.
The signed upstream seed requires a control-plane role. The placement
profile replaces that requirement with the same protected pilot label
already required by the node selector. It does not modify node roles,
images, RBAC, tolerations, preferences or other scheduling settings.

The prior Update manager must be the sole owner of the required affinity.
The placement manager must be unused. Check exact before/after Deployment
spec digests and the operator receipt UID. Only the reviewed affinity patch
may force its conflict, bound to UID and live resourceVersion without retry.
The ConfigMap is atomic create-only. Check rollout, field ownership and
the actual pod on the pilot before using the install profile. Stop for
independent review on any conflict or uncertain result. Reverting placement
requires a separate approved correction and can leave the operator pending.

## Recovery

First installation has no previous accepted revision. No deletion or pruning
is authorized. Stop on conflict, incomplete writes, receipt drift or an unknown
outcome. Preserve in-flight evidence, compare UIDs and actual ownership, and
prepare an independently reviewed reconciliation for exactly the missing or
incorrect objects. Do not replay a partial first apply.

If decommissioning is approved separately, inventory all dependent resources
and preserve user volumes. Establish that no guests remain. Use the supported
operator uninstall lifecycle while its Deployment and permissions are still
available. Verify cluster-scoped webhooks and API services have been removed
before retiring operator access. Namespace and CRD deletion require explicit
data-loss review. Never remove finalizers to force completion.

If the label landed before a later failure, keep its UID and field-manager
evidence. Never retry by dropping the existing-label check. Label removal
requires separately reviewed decommissioning after all consumers have stopped.

### Foundation checkpoint completion

Only the pinned original foundation plan and complete operation can use
`finalize-plan` and `finalize`. Use the original signed artifact, publisher run,
source revision and owner references. Supply the independently reviewed clean
checkout SHA as `--executor-revision`. Check the returned five object identities,
pilot ownership and `accepted-state-only` mutation before passing its exact
`--plan-hash` to `finalize`. The node UID comes from the admitted plan and
the remaining four UIDs from the original apply state. An omitted
`PriorityClass.globalDefault` reads as false. A true value blocks recovery.

The executor may patch only the existing state ConfigMap guarded by UID
and resourceVersion. Durable readback precedes the local applied receipt,
finalization receipt and archival of the original admission. After a lost
confirmation, obtain a fresh recovery plan. Matching persisted state requires
no cluster write. Never rerun the original apply.
