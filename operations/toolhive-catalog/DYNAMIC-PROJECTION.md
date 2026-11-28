# Dynamic Catalog projection authority

PostgreSQL Catalog owns immutable user MCP revisions, the active head and the
ordered transactional outbox. A registration, change, withdrawal or rollback
commits its revision, head and outbox record atomically. Consumers resume from
the monotonic outbox `sequence`; `event_id` and the operation key make replay
idempotent. A rollback creates a new active revision that refers to the chosen
historical definition. It never moves history backwards.

The catalog gateway consumes `/internal/mcp/catalog/events`, validates the full
revision, swaps its in-memory tool table atomically and retains the last valid
table when validation or an upstream connection fails. It publishes real tool
names and schemas and emits `notifications/tools/list_changed` after the swap.
Invocation is never retried because a failed response may follow a committed
write. Catalog stores only opaque OAuth application or binding references; it
does not store credentials.

ToolHive has one stable `MCPServerEntry` (`re8ch-catalog-runtime-backend`) and one stable
`VirtualMCPServer` (`re8ch-native`). Those objects, static cluster-control tools,
placement, OIDC and network policy remain reviewed Git desired state delivered
by the bounded Cloud SSA executor. Dynamic tenant tools are data-plane Catalog
state: registration, revision changes and withdrawal do not create Kubernetes
objects and do not require a Git commit. A runtime process must never apply a per-tool ToolHive CRD.

A revision may bind an independently operated upstream MCP, including the
official Supabase or a reviewed PostgreSQL MCP surface. Catalog stores its endpoint, protocol,
immutable schema revision, owner organization, audience and opaque OAuth or
service-binding references. It does not copy or reimplement the upstream tool
code, and ToolHive aggregates the validated Catalog projection through the same
stable backend.

Supabase's reviewed hosted upstream is `https://mcp.supabase.com/mcp`; its
source and immutable releases are published at `https://github.com/supabase/mcp`.
Register the observed release, exact schemas and an OpenOAuth client reference,
never a PAT, token, header or secret. The self-hosted Supabase MCP surface is a
different, limited product and has no OAuth 2.1; it must not be exposed as the
public upstream. PostgreSQL itself does not publish an official MCP server, so a
PostgreSQL adapter remains a replaceable reviewed upstream rather than copied
platform code.

These are three separate states:

1. Official or reviewed MCP servers are Catalog tool upstreams.
2. `pg-re8ch`, `pg-identity` and `pg-billing` are adopted core database resource
   records with their existing organization ownership.
3. A generic tenant PostgreSQL provisioner is not Ready merely because a
   read-only or migration-oriented PostgreSQL MCP is reachable.

`bifurcate_api.submit_mcp_server_revision` is the bounded database write path
for server metadata, explicit audiences, immutable revision and exact tool
schemas. The database recomputes canonical JSONB digests, rejects credential-like
keys recursively and seals the revision atomically. Registration, review,
publication and activation remain separate operations. The active view is
filtered by `audience_org_ref`, never just by owner.

Invocation stays fail-closed until the runtime can resolve the stored opaque
binding reference for that exact endpoint. The current reviewed module registry
must not be bypassed by turning a database endpoint into an unauthenticated
runtime backend. Adding the binding resolver is a product capability gap, not a
reason to restore per-upstream GitOps objects or a tenant-api service.

The sole PostgreSQL schema contract is
`operations/supabase-billing/dynamic-mcp-catalog-authority.sql`. The projector
reads `bifurcate.active_mcp_catalog` and claims/acknowledges the ordered
`bifurcate.mcp_catalog_outbox` only through bounded `bifurcate_api` functions.
SQLite tables in tenant-mcp are a legacy compatibility/test implementation and
are not a second production authority. Protected Admin database and cluster
tools never enter this projection; their reviewed static lane remains GitOps.
