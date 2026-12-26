# 8i customer release access

This creates only the named accepted-state ConfigMap and exact Role/RoleBinding for the existing Agent release-executor group. It does not install a runtime, copy credentials, grant database rights, transfer Identity ownership, or change any existing tenant service.

Reviewed source delivery order:

1. Use the existing `main-domain-release` contract `main-tenant-runtime-platform-bootstrap-admission` to update the exact admission policy and binding. Its materialized source is derived from `tenant-platform-bootstrap-access.yaml`.
2. Use `tenant-platform-bootstrap` target `seed-access` to extend the existing named bootstrap Role. The policy's literal rule-array must already match this source.
3. Preview this profile with `target=eighti-runtime-exact-access, execute=false`, then apply the same reviewed source through the existing workflow. The target only installs three objects; no force takeover is authorized for this new profile.
4. Use Agent's signed `agent-runtime-exact-eighti-runtime` ReleaseContract only after a real independent runtime digest, database grants and customer identity configuration are ready. Normal Deployment readiness is not authenticated business acceptance.

Kubernetes RBAC cannot apply `resourceNames` to CREATE. As with the existing release groups, namespace-local CREATE is usable only through the governed signed-bundle executor path and its exact object inventory; subsequent reads, mutations and deletion are named. This profile grants no Secret, Namespace, cluster-scoped, Pod, exec, list/watch, impersonation or role-management permissions to the runtime publisher. The product ServiceAccount is not this release executor and receives no Kubernetes API access.

Withdrawal deletes only the four declared stateless customer objects using Agent's reviewed lifecycle. Database, credential custody and persistent data are retained. The bootstrap role, binding and accepted ledger persist for auditable later reconciliation.
