# Native account API acceptance

`native_account_api.py` is a temporary operator-run HTTPS client, not a deployed
controller or a connector extension. It creates a fresh synthetic GoTrue account
through the native Admin API, obtains and refreshes a real password-grant session,
and calls public Identity REST and tenant HTTP JSON-RPC APIs with that session.
The approved admin binding is used only for fresh-account setup and deletion.
Passwords, signing material and bearer/refresh tokens stay in process memory.

Run on an approved operator host with Python and the authorized Kubernetes
credential-binding reader. The private socket/receipt directory is owner-only.
Ordinary fixtures expire after 40 minutes; the optional administrative fixture
expires after 10 minutes and revokes only its own Admin membership on cleanup.
SIGTERM also enters cleanup. No account receives Admin membership automatically.

```sh
sudo python3 operations/acceptance/native_account_api.py
# In another operator shell, send a request or a declared expected-denial case:
printf '%s\n' '{"expect":"denied","request":{"action":"get","path":"/v2/users"}}' |
  sudo python3 operations/acceptance/native_account_api.py --send
```

The example must be denied for an ordinary account.
`ready.json` contains only the new fixture subject and coarse authentication
receipts. Create a fresh organization through the authenticated administration
API, add that subject as Identity `member` (runtime `operator`), and provision the
bounded synthetic `tenantFixture` declaration from `native_account_cases.json`.
Use a unique `api-accept-...` reference. Never give the ordinary test subject
platform administrator membership.

Select that organization with `select_native_organization` or the native
organization-selection API. Execute the declared phases using explicit placement:

```sh
sudo python3 operations/acceptance/native_account_api.py --send \
  --phase namespace --tenant api-accept-unique --node reviewed-worker
sudo python3 operations/acceptance/native_account_api.py --send \
  --phase resources --tenant api-accept-unique --node reviewed-worker
```

Wait for the namespace's observed `Ready` state before resource writes. After
resource creation, observe Deployment/StatefulSet/DaemonSet readiness, bound PVC
and valid HPA metrics through the account's API. Run `consumer` only after the
HTTP Deployment is ready: the Job checks same-namespace Service HTTP, retained
storage and the write-only Secret binding. `exposure` creates a temporary managed
HTTPS route; verify its `/ready` response. `denials` covers foreign organization
and namespace access, Secret reads, host networking/path, RBAC escalation,
NodePort bypass and cross-namespace ServiceAccount binding.

Use additional explicit cases to verify ConfigMap update/readback, membership
revocation, storage-grant withdrawal and `nativeAccess=false`. Wait for the
authority's capability projection to converge before asserting a configuration
revocation; the runtime snapshot refresh is bounded and fails closed when stale.
The fixture CronJob is suspended. HPA metrics acceptance does not claim a
load-induced scaling drill, and these cases never perform financial transfers.

Run `teardown` using the ordinary session before removing its membership. Observe
namespace absence and reclaim the disposable fixture volume through approved
operator teardown if its StorageClass retains released data. Remove the exact
fixture declarations and archive the organization through the native API.
Always qualify custom resource groups: `tenants.tenancy.re8ch.com` and
`tenantnamespaces.tenancy.re8ch.com`; FinOps has a different same-named Tenant.
An outstanding declaration correctly blocks organization archival.

Finally send `{"action":"stop"}` and verify `cleanup.json`: logout, refresh
revocation and soft deletion must succeed. Clean any Personal namespace created
by the fresh account's initial runtime resolution. Keep private runtime journals
outside Git; publish only sanitized coverage and outcomes in the owning Issue.

Verification and deployment receipts: [service-backend#4707](https://github.com/re8ch/service-backend/issues/4707).
