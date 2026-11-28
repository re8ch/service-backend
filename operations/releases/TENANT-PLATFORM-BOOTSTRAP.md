# Tenant platform bounded bootstrap

`tenant-platform-bootstrap.yml` publishes and verifies one immutable signed OCI
bundle, then delegates both preview and execution to `ssa_executor.py`. It has
two exact pg-re8ch profiles:

- `pg-re8ch-exact-access`: the exact release state ConfigMap and the exact
  agent-runtime Role/RoleBinding in `tenant-infrastructure`;
- `pg-re8ch-credential-access`: the Role/RoleBinding in `supabase-pg-re8ch`
  that grants only `get` on `Secret/supabase-pg-re8ch-secrets` to
  `ServiceAccount/tenant-infrastructure/pg-re8ch-mcp`.

The preview and apply use different operation IDs and state directories so an
observe-only result can never satisfy or suppress the apply operation. The
workflow never reads a Secret and never uses direct `kubectl apply` or Flux as
a cluster writer. Read-back returns object names only.

## One-time authority seed

`operations/releases/tenant-platform-bootstrap-access.yaml` is desired state,
not a self-installing resource. A platform administrator must install this
reviewed seed once through the platform-owned bounded SSA authority. The seed
adds the exact namespace Roles/RoleBindings plus the admission policy that
restricts the bootstrap identity to the five reviewed objects across the two
namespaces. `escalate` and `bind` are granted only for those exact Role names;
the bootstrap identity has no Secret read, workload mutation, impersonation or
cluster-role authority.

After seed read-back and `can-i` evidence, dispatch each target once with
`execute=true`; that single run previews and applies the same signed digest.
`execute=false` is optional diagnostics only. Its artifact is not promotable and
must not be followed by a second build for the same revision and build
configuration. Then publish the ordinary tenant domain and exact pg-re8ch
release through their own bounded Cloud SSA workflows.
