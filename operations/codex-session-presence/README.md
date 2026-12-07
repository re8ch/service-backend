# 8i session presence consumer

The hook and the host MCP Agent Directory are ordinary 8i API consumers.
Configure `EIGHTI_API_URL` to the independent 8i HTTPS origin and provide the
caller's existing `RE8CH_ACCESS_TOKEN` to the hook. The host forwards its already
verified caller bearer; it does not send an organization header or mint an 8i
principal. 8i verifies the token and resolves current active organization itself.
Redirects are refused. No URL means no publish, with no Identity RPC fallback.

Deploy the additive 8i `002_presence.sql` migration, then a runtime artifact with
`POST /v1/presence/upsert` and `/end`, before enabling this consumer artifact.
Upsert names the same opaque local session on every heartbeat. 8i namespaces and
hashes that name with its verified subject and organization, renews a server-clock
10 minute expiry and retains `statusStartedAt` until the state changes. End only
removes that caller's matching session. The directory is `GET /v1/agents` and reads
this same state. Hook body excludes prompts, tool arguments and raw trace data.

Cutover does not import old user/tenant identities or session credentials. Old
ephemeral presence expires; active sessions recreate their own coarse presence
on the next hook event or MCP tool call. Existing registered non-ephemeral Agents,
private runtime detail, channels, task claims and child dispatch need a separate
migration and product API; this change does not claim to provide them. Stop the
old publishers before retiring their historical migration Jobs/RBAC. Retain old
rows read-only during the compatibility window; never replay bootstrap SQL.

This source change does not set live deployment configuration, revoke old SQL
EXECUTE grants or prove a deployed authenticated user flow. Those are required
cutover acceptance checks, separate from the local TLS and native MCP fixtures.
