# Live tenant provider acceptance

The reusable tenant CI has two modes. `python live.py --mode contract`
discovers the published MCP tools, validates every input JSON Schema, checks
the required provider lifecycle tools, exercises safe reads, and generates
invalid inputs from required fields on read-only methods. This follows
Schemathesis's schema-driven boundary-testing approach for an MCP surface,
which is not an OpenAPI HTTP API. `python live.py --mode full` runs the
existing real Harbor/Grafana create, native login, CLI, suspend, resume,
delete, and replacement lifecycle test.

The [tenant provider live contracts workflow](../../.github/workflows/tenant-provider-contracts.yml)
checks public routes daily, runs contract mode daily, and runs full mode weekly on the trusted Macmini runner;
both modes can also be dispatched manually. The wrapper reads the dedicated
test identity and Supabase keys from their existing Kubernetes Secrets over
the authorized R640 SSH path. It keeps the credentials in process memory and
does not print or pass them as command-line arguments. CI requires that runner
to have `ssh r640` and a working Docker daemon. A failed live test must remain
visible as a failed workflow; investigate any `CREATED` resource reference
before another full run.

Contract mode exercises both public MCP entries: native tenant MCP for schema
generation and invalid-input checks, then ToolHive for publication and a real
tenant capability call. Full mode uses the native MCP endpoint for lifecycle
calls. If a full run times out after creating a resource, resume it with
`python live.py --mode full --resume-suffix <suffix> --resume-provider harbor`
(or `grafana`). The phase wait allows 10 minutes because provider reconciliation
can exceed three minutes. `--skip-preflight` is available only on a resumed
run whose public preflight passed earlier; use it to finish and revoke an
already-created instance while DNS diagnostics proceed.

Run `python operations/tenant-provider-acceptance/run.py --preflight` without
credentials. It checks Harbor's reviewed `oidc_auth` mode and `RE8CH User Hub`
provider name, plus the registry challenge,
Grafana's database health, identity PostgREST, and the tenant MCP auth
challenge. It also queries every authoritative `service.re8ch.com` nameserver
and probes each returned Grafana and tenant MCP address with the correct TLS
hostname. This catches an unhealthy address hidden by a healthy local resolver.
The preflight runner needs `dig` and `curl`. A failed check is a deployment blocker.

The full run creates real Harbor and Grafana tenant service instances, redeems
one-time human credentials, calls each provider's native API, pushes and pulls
a tiny image with the Harbor user's Docker CLI credentials, logs in to Grafana
with a browser session cookie, suspends and
verifies access revocation, resumes and verifies recovery, then soft-deletes and
checks native access is revoked again.
It then creates a replacement instance with the same provider login, verifies
that the replacement credentials work, and deletes it. This catches old
terminal instances that continue revoking new access.
At each lifecycle phase it also reads `my_tenant_service_configs` as the
actual Supabase user and checks that the tenant configuration is visible without
private identity fields.
The Harbor CLI step leaves a uniquely tagged small artifact in the test
project so its remote result remains inspectable. The runner needs a working
Docker daemon; its temporary Docker credential configuration is deleted after
the run. Use a dedicated test project with an artifact retention policy.
It fails rather than skipping a missing input. Use a test tenant with an active
Supabase organization member and a pre-existing Grafana tenant Org/datasource.

Required environment variables: `TENANT_ACCESS_TOKEN`,
`IDENTITY_SERVICE_KEY`, `IDENTITY_USER_TOKEN` (the same user's GoTrue access
token), `IDENTITY_USER_REF`, `TENANT_REF`, `HARBOR_PROJECT`,
`GRAFANA_DATASOURCE_UID`, `GRAFANA_ORG_ID`, and `ALLOW_LIVE_MUTATION=1`.
Supply secrets through the approved secret manager; do not put them in a shell
command, Git, CI logs, or issue comments. The script prints no credential
material. Run it with `python operations/tenant-provider-acceptance/run.py`.

## Final PG Catalog to ToolHive cutover gate

`cutover.py` is the final, read-only acceptance gate for the canonical
`/tenant-native/mcp` migration. It requires all three public resource servers
(ToolHive aggregate, PostgreSQL Catalog runtime, and the pg-re8ch migration
facade) to publish exact RFC9728 metadata, use PG Identity/OpenOAuth, reject
anonymous MCP initialization, and accept authenticated MCP sessions. It then
requires the PG facade's exact five-tool surface, reads the expected migration
and Catalog tables through Supabase, requires every database credential binding
reported by `tenant_kubernetes_get` to have `databaseState=Ready`, verifies that ToolHive contains the Catalog tool set without any
`tenant-api-backend_` compatibility names, and requires the three legacy MCP
paths to return 404 or 410. The evidence JSON contains only URLs, status codes,
tool counts and hashes, migration name, and readiness states; bearer tokens and
SQL results are never written.

Set `TENANT_ACCESS_TOKEN` to a PG Identity token whose active organization is
`re8ch`, and `PG_RE8CH_ADMIN_ACCESS_TOKEN` to a PG Identity token whose active
organization is `admin` and whose membership is platform-admin. Run:

```text
python operations/tenant-provider-acceptance/cutover.py \
  --evidence-file cutover-evidence.json
```

To prove hot reload, start the same read-only observer with a unique tool name
that is absent from the initial Catalog snapshot, then activate that tool using
the separately reviewed database registration workflow. The observer fails if
the tool was present before the run or does not appear in both Catalog and the
ToolHive aggregate before the timeout:

```text
python operations/tenant-provider-acceptance/cutover.py \
  --hot-reload-tool acceptance.dynamic.<unique-name> \
  --hot-reload-timeout 600 --evidence-file cutover-evidence.json
```

The observer itself never applies a migration, changes Catalog data, or writes
to Kubernetes. Keep the registration approval and the redacted evidence JSON
on the release Issue. Do not run the final gate before the Cloud SSA releases
have completed; a pre-cutover legacy endpoint is an intentional hard failure.
The `tenant provider live contracts` workflow exposes the same gate as its
manual `cutover` mode behind the protected `production` environment. Store the
short-lived tokens only in that environment as
`TENANT_CUTOVER_RE8CH_ACCESS_TOKEN` and
`TENANT_CUTOVER_ADMIN_ACCESS_TOKEN`; rotate or remove them after attaching the
workflow artifact to the release Issue. Scheduled contract runs never enter
the protected environment or consume these secrets.

If the run fails after creating an instance, leave its resource reference in
the output for investigation. Do not report the integration as available until
both providers complete the full run and the identity config RPC and live
schema migration are present.
