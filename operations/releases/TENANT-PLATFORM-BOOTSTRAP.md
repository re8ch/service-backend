# Tenant platform bounded bootstrap

`tenant-platform-bootstrap.yml` publishes and verifies one immutable signed OCI
bundle, then delegates both preview and execution to `ssa_executor.py`. Its
exact profiles include:

- `tenant-plugin-route`: creates only the reviewed
  `HTTPRoute/tenant-infrastructure/tenant-plugin-mcp` before the steady-state
  `requireExisting` domain contracts adopt it;
- `mailbox-adoption-read`: only `get` on the eleven Centurion and three dedicated test mailbox
  TenantServiceInstances in `re8ch-default`, for the `tenant-api` ServiceAccount;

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
- `agent-domain-access`: the existing agent-runtime tenant-infrastructure Role
  only, refreshed from the locked domain-access source when the domain inventory
  grows beyond its previously bootstrapped object bounds.

The two cutover profiles reproduce the reviewed access objects from
`8iops/agent-gitops#450` and `8iops/agent-gitops#442`. They do not include the
tenant-api retirement Role; that separate deletion authority remains outside
this bootstrap concern.

The preview and apply use different operation IDs and state directories so an
observe-only result can never satisfy or suppress the apply operation. The
workflow never reads a Secret and never uses direct `kubectl apply` or Flux as
a cluster writer. The Catalog ownership transfer is contract-authorized for
only `Role/tenant-infrastructure/agent-runtime-exact-catalog-runtime-manager`.
The seed profile separately authorizes ownership reconciliation only for its
pre-existing `Role/tenant-infrastructure/github-tenant-platform-bootstrap`;
the agent domain access profile does the same only for the pre-existing
`Role/tenant-infrastructure/agent-runtime-domain-tenant-infrastructure`.
Their RoleBindings and every other object remain ordinary reconciliation.
Read-back returns object names only.

## One-time authority seed

`operations/releases/tenant-platform-bootstrap-access.yaml` is desired state,
not a self-installing resource. Its cluster-scoped policy and
`tenant-infrastructure` access projections are the signed releases
`main-tenant-runtime-platform-bootstrap-admission` and
`tenant-platform-bootstrap-seed-access`. The first uses the existing
`main-domain-release.yml` tenant-runtime identity and is bounded to the existing
policy and binding. The second uses `tenant-platform-bootstrap.yml` and is
bounded to the existing Role and RoleBinding named
`github-tenant-platform-bootstrap`. Neither identity can update both halves.

That identity deliberately cannot seed its own authority. The exact root
prerequisite is checked in at
`operations/releases/platform-root-seed/tenant-platform-bootstrap-access.yaml`.
It contains only the admission release state, two exact namespaced
Role/RoleBinding pairs and one exact cluster Role/RoleBinding needed for those
four objects. Until the platform root
has reconciled and read back that artifact through bounded Cloud SSA,
`main-domain-release.yml` fails closed at its state and authorization preflight.
Local `kubectl`, Flux and direct platform apply are not substitutes.

The separate root seed
`platform-root-seed/tenant-runtime-gitops-system-namespace-access.yaml` is the
only Namespace-create exception. Kubernetes does not evaluate RBAC
`resourceNames` for collection create requests, so the seed combines a
create-only `namespaces` ClusterRole with a failure-closed admission policy
that admits only `Namespace/gitops-system` from the tenant-runtime executor
group. It grants no update, delete, Secret, workload, impersonation or RBAC
mutation authority. Reconcile and read back all four seed objects through the
platform-root bounded Cloud SSA path before replaying the cluster-bootstrap
digest.

After the root prerequisite is verified, dispatch the admission contract via
`main-domain-release.yml`, then dispatch the `seed-access` target via
`tenant-platform-bootstrap.yml`, once each with `execute=true`. Each signed
digest is built and applied by its own workflow run. Read back all four objects
before running any other `tenant-platform-bootstrap` target. The namespace
bootstrap identity retains no Secret read, workload mutation, impersonation or
cluster-role authority.

After projection read-back and `can-i` evidence, dispatch each target once with
`execute=true`; that single run previews and applies the same signed digest.
`execute=false` is optional diagnostics only. Its artifact is not promotable and
must not be followed by a second build for the same revision and build
configuration. Then publish the selected pg-re8ch, Catalog or tenant-service
exact release through its own bounded Cloud SSA workflow; bootstrap success is
not runtime acceptance.

## Agent Town runtime seed

`platform-root-seed/agent-town-runtime-bootstrap.yaml` is the fixed, reviewed
first-install inventory for the Agent Federation controller and persistent Agent
Town supervisor. It contains the seven runtime objects, the two release state
ConfigMaps, their four exact observability release Role/RoleBinding projections,
and four namespaced controller dispatch Role/RoleBindings. It contains no Secret
payload and grants no cluster-scoped authority.

The controller's standard NetworkPolicy permits GitHub traffic only through the
reviewed host proxy `10.181.22.128:17891`; the remaining egress is exact cluster
API, DNS, and Supabase REST traffic. Standard NetworkPolicy cannot reproduce
Cilium DNS/FQDN L7 enforcement, so the controller additionally fixes the proxy,
GitHub API origin, redirect rejection, and repository allowlist in its runtime
contract. The supervisor has only DNS and Supabase REST egress.

This artifact is not self-installing. A platform owner must reconcile and read
back its exact inventory through the future bounded platform-root dispatcher
before either `requireExisting` observability release is dispatched. Direct
`kubectl`, Flux, and product-publisher self-seeding remain out of contract.

## Fixed AgentTown Codex and Cube maintenance custody

`initial-agent-town-codex-access` seeds the six exact product custody objects copied from
agent-gitops PR767: one persistent claim, unprivileged runtime ServiceAccount,
configuration/state and named publisher Role/RoleBinding. It does not change the
existing supervisor Deployment, expose a network listener or provide credentials.
It also empties the one existing historical supervisor RoleBinding, retaining its
UID and accepted inventory. This exact handoff prevents old workflow replays from
writing the supervisor. The observability source fence must merge before the new
product exact release writes the workload.

`initial-cube-egress-maintenance-access` seeds the five exact objects copied from
agent-gitops PR764: admission policy/binding and the maintenance release state and
Role/RoleBinding. The cluster-scoped exception covers only those two admission
objects. The subsequent product release remains constrained to its fixed
maintenance Job and output Secret; this seed performs no certificate renewal.

Both profiles use immutable signed publication, completed publisher receipts and
the existing audited native-owner bounded Cloud SSA establishment. They accept no
caller-supplied YAML, arbitrary object names or commands.

The Codex initial seed also establishes an empty `agent-town-codex-aurora` Secret
and a separate `agent-town-codex-model-credential` Role/Binding. The dedicated
`re8ch:credential-projector:agent-town-codex-aurora` group can PATCH only that
Secret, without GET/list/create/delete. A separately reviewed exact GitHub
workflow/main/environment authentication mapping is required before projection.
No key value is stored in this seed or any signed OCI artifact.
