# Public exposure

An independent MCP service that lets a tenant publish, list and withdraw public
HTTPS addresses for its own Services. It does not change the frozen tenant-api.

| Tool | Who | What |
| --- | --- | --- |
| `public_address_list` | any member | Addresses in all namespaces of the organization, their state, and the quota |
| `public_address_publish` | operator, admin | Preview, then create or update with the exact `planHash` |
| `public_address_withdraw` | operator, admin | Preview, then remove with the exact `planHash`; the Service keeps running |

## Rules

- **Identity.** Every request checks the bearer token and the organization again.
  A user with no active organization, or with more than one, is refused.
- **Ownership.** The namespace must be a Ready TenantNamespace of the caller's
  organization, which must be Active, hold `network.tenant.v1` and allow native
  access. A route without the managed labels is never changed.
- **Hostname.** `<tenant>-<name>.apps.re8ch.com`, as tenant-control derives it.
  Tenant `a` with name `b-c` and tenant `a-b` with name `c` get the same hostname,
  so a hostname that any other route in the cluster lists is refused. The error does
  not say who holds it.
- **Quota.** `PUBLIC_ENDPOINT_LIMITS`, a JSON object such as `{"acme":20}`. A tenant
  that is not listed gets 5, and an entry above 50 stops the service from starting.
  An update needs no quota.
- **State.** `Ready` needs the gateway's `Accepted` and `ResolvedRefs` conditions for
  the current generation of the route. If the gateway stops picking up changes, the
  address shows `Pending`, not `Ready`.

The routes are the only state. There is no database and no Secret. Routes keep the
names, labels and shape that tenant-control expects, so it still opens the backend's
network policy, and addresses made by the old tool are listed and counted here.

## Why it is built this way

- **Quota in the release, not on the Tenant.** The live Tenant CRD has no field for it,
  and adding one means changing the platform root. A quota change is one reviewed
  release change instead. With 1 or 10 tenants that is enough. With around 100 tenants
  asking for changes, move the quota to the Tenant and keep this value as the default.
- **One replica.** The quota check, the hostname check and the write are one step under
  a process lock. The Deployment must use `Recreate` with one replica. During a restart
  nobody can change an address, but existing addresses keep working because the
  gateway serves them. More replicas would need a hostname claim object in Kubernetes.
- **Full route list for each publish.** This costs one list call. It is fine for
  hundreds of routes; use a watch cache before there are thousands.

## Limits

- The old `tenant_exposure_create` stays, with its limit of 5 and no hostname check.
  It can still create a colliding hostname, and it can race with this service.
  Removing it is separate work.
- Custom domains are not supported.

## Access it needs

- `get` on `tenants`, `list` on `tenantnamespaces`, `get` on `services`.
- `get`, `list`, `create`, `update`, `delete` on `httproutes`.

The route permission is cluster-wide because namespaces come and go. Do not grant it
without a ValidatingAdmissionPolicy for the service account that allows only routes
with the managed labels, the tenant of their namespace, one `*.apps.re8ch.com`
hostname and the platform listener, for both the old and the new object.

## Configuration

| Variable | Value |
| --- | --- |
| `PUBLIC_MCP_URL` | Public HTTPS address of `/mcp` |
| `SUPABASE_USER_URL`, `IDENTITY_CONTEXTS_URL` | The identity authority, as in the source broker |
| `PUBLIC_ENDPOINT_LIMITS` | Quotas, optional |

`/livez` checks the process. `/readyz` checks that the routes can be read.

## Rollback

Remove the release. Existing addresses keep working, and the old tool still lists and
deletes them.
