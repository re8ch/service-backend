# Ordinary Agent Session Custody

The dedicated image builds the sessioncustody entry point of the Go module.
It has one listener on port 19448 and no Catalog DB, tenant admin listener,
shared MCP registry or managed Agent network worker.

- Publish only the authenticated POST /mcp tool to the admin Catalog. Keep one
  owner for platform_agent_session_bootstrap. Retain separate managed operations.
- Keep the public UserHub URL in openapi.yaml. Point only the exact internal
  POST /internal/agent-session-custody callback to this service after acceptance.
  Preserve service-token validation, TLS termination and administrator auth.
- Check GET /livez and GET /readyz. Readiness checks inventory access only.
  Verify Cube ownership and the complete login with an approved test identity.
- Supply TENANT_CONTROL_URL, TENANT_CLAIM_SERVICE_TOKEN and PLATFORM_SESSION_URL
  or SUPABASE_USER_URL through the approved provider. Preserve the reviewed
  AGENT_SESSION_CUSTODY_TARGETS exclusions. Never replace a live inventory
  with an empty one to enable discovery.
- Grant the dedicated workload identity only the required service instance
  reads, session record access and named broker and Cube credentials.
  Serialize expiry ownership during cutover. Keep managed callbacks separate.
