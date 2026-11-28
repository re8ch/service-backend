# Tenant platform bounded bootstrap

`tenant-platform-bootstrap.yml` publishes and verifies one immutable signed OCI
bundle, then delegates both preview and execution to `ssa_executor.py`. It has
four exact profiles:

- `pg-re8ch-exact-access`: the exact release state ConfigMap and the exact
  agent-runtime Role/RoleBinding in `tenant-infrastructure`;
- `pg-re8ch-credential-access`: the Role/RoleBinding in `supabase-pg-re8ch`
  that grants only `get` on `Secret/supabase-pg-re8ch-secrets` to
  `ServiceAccount/tenant-infrastructure/pg-re8ch-mcp`;
- `catalog-runtime-exact-access`: the existing Catalog accepted-state ConfigMap
  and exact release Role/RoleBinding, including the reviewed public HTTPRoute
  and DNS-authority Ingress object bounds. Its one-time bootstrap uses a
  `force-reconcile` only for that exact Role because the pre-existing atomic
  RBAC `rules` field is owned by the historical platform SSA manager;
- `tenant-service-api-exact-access`: the accepted-state ConfigMap and exact
  release Role/RoleBinding required to create the independent tenant-service
  runtime before the canonical route changes.

The two cutover profiles reproduce the reviewed access objects from
`8iops/agent-gitops#450` and `8iops/agent-gitops#442`. They do not include the
tenant-api retirement Role; that separate deletion authority remains outside
this bootstrap concern.

The preview and apply use different operation IDs and state directories so an
observe-only result can never satisfy or suppress the apply operation. The
workflow never reads a Secret and never uses direct `kubectl apply` or Flux as
a cluster writer. The Catalog ownership transfer is contract-authorized for
only `Role/tenant-infrastructure/agent-runtime-exact-catalog-runtime-manager`;
all other objects and profiles use ordinary reconciliation. Read-back returns
object names only.

## One-time authority seed

`operations/releases/tenant-platform-bootstrap-access.yaml` is desired state,
not a self-installing resource. A platform administrator must install this
reviewed seed once through the platform-owned bounded SSA authority. The seed
adds the exact namespace Roles/RoleBindings plus the admission policy that
restricts the bootstrap identity to the eleven reviewed objects across the two
namespaces. `escalate` and `bind` are granted only for those exact Role names;
the bootstrap identity has no Secret read, workload mutation, impersonation or
cluster-role authority.

After seed read-back and `can-i` evidence, dispatch each target once with
`execute=true`; that single run previews and applies the same signed digest.
`execute=false` is optional diagnostics only. Its artifact is not promotable and
must not be followed by a second build for the same revision and build
configuration. Then publish the selected pg-re8ch, Catalog or tenant-service
exact release through its own bounded Cloud SSA workflow; bootstrap success is
not runtime acceptance.
