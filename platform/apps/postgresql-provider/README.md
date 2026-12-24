# PostgreSQL provider

Independent MCP and lifecycle provider for `database.postgresql.shared.v1`.
It provisions tenant-owned databases and owner roles inside the existing Pigsty
`pg-re8ch` authority. `pg-identity`, `pg-billing`, and `pg-re8ch` remain
protected Admin authorities and are never created, suspended, or deleted by a
tenant request.

The provider reads its Pigsty administrator credential inside the cluster,
connects with the PostgreSQL protocol, and stores generated tenant credentials
only in `credential-broker`. MCP, service-instance status, bindings, logs, and
usage events contain references and metadata only.

The platform-owned `mcp-catalog-runtime-v1` profile is the sole exception to
tenant database creation: it issues a broker-held login for the existing
`re8ch_billing` database. The profile is fixed in code to `CONNECT`, schema
`USAGE`, `SELECT` on `bifurcate.active_mcp_catalog`, and `EXECUTE` on the claim
and acknowledgement projection functions. It also names every `tenant_runtime`
table and DML operation required by tenant-mcp, the Catalog outbox identity
sequence, and the two immutable tool-projection RLS policies. The provider
revokes prior schema, table, and sequence privileges before restoring this
closed list, so new tables do not become accessible automatically.

Callers cannot supply database, schema, role, table, function, policy, or grant
names. The profile never grants schema ownership, `CREATE`, `BYPASSRLS`, or
update/delete access to `tenant_runtime.tool_registrations`. Incrementing the
reviewed `credentials.re8ch.com/rotation` annotation rotates the broker password
and database login together; suspension revokes login. Credential material
remains only in the `credential-broker` Secret.

Tenant lifecycle remains `service_instance_plan/create/suspend/resume/delete`.
The provider watches the resulting `TenantServiceInstance` resources; callers
do not receive a raw SQL, Pigsty, Secret, or Kubernetes execution surface.

## Workload credentials

`TENANT_DATABASE_PROJECTIONS` lists the reviewed tenant databases whose owner
login is copied from `credential-broker` into one Secret in the consuming
namespace. The provider only fills an existing Secret that carries the
`credentials.re8ch.com/provider`, `tenant` and `type=tenant-database-projection`
labels, and needs a Role in that namespace limited to that Secret name with
`get` and `patch`. Until both exist the database stays `Ready` and its status
shows `projectionReady: false`.
