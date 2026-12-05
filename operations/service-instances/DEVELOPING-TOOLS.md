# Build tools on service instances first

Start new platform tools with the authenticated Re8ch service interface. Discover
what the active organization can use before adding deployment code.

## First operation

1. Resolve the active organization with `tenant_organization_context_list` and
   discover its current schema with `tenant_self_service_capabilities`.
2. Discover the live service catalog and list the organization's service instances.
   Use an existing instance when it provides the required capability.
3. Call `service_instance_capabilities` with the returned exact instance reference
   and required binding reference. Invoke only an operation and arguments returned
   by that discovery through `service_instance_invoke`.
4. Reuse the service's identity, organization checks, idempotency and readback.
   Do not introduce a database password, provider URL or caller-selected tenant.

A catalog entry, a successful plan and a deployed invocation provider are different
states. If capability discovery reports no provider, record that exact adapter gap
in the owning Issue and implement the adapter against the existing service API.
Do not replace a missing adapter with a SQL Job.

## OAuth example

Registering an application, changing its lifecycle and managing its authorization
records are service operations. The PG Identity service owns these records.
The existing direct endpoint `POST /oauth-applications/v1/register` on
`https://open.service.re8ch.com` invokes the identity database RPC; it does not
start a Pod. Requests use the authenticated human session and active organization.

The `integration.oauth.application.v1` invocation provider supports
`application.describe` and `application.lifecycle.set` for a Ready `public-pkce`
instance. Use the `bindingRef` returned for that exact instance. Its provider-owned
`status.access.clientRef` selects the existing application; callers cannot supply
another application ID. Lifecycle writes require the instance-bound preview hash
and idempotency key, then verify the native identity readback.

New application registration continues through the existing registration API;
this instance adapter never creates another application. Support for public HTTPS
clients does not imply native loopback callbacks, confidential secret issuance or
token hook installation. Preserve exact redirect validation and PKCE. Extend the
business contract explicitly when those capabilities are needed.

Never insert a client directly into `auth.oauth_clients` as an alternative to the
registration API: doing so can omit organization ownership, idempotency and
lifecycle metadata in the identity authority.

## When deployment belongs here

A database schema, RLS policy or stored-function upgrade is a versioned migration.
Keep its execution and completion evidence separate from daily application data
operations. A completed migration must not become a recurring prerequisite of
ordinary service invocation.

Build and release a worker only when the new tool actually needs new executable
compute. Invoke existing platform services for operations they already provide.
Use the [GitOps CLI](../gitops-cli/README.md) for that deployment, preserving the
repository's bounded Cloud SSA authority.

## Review a new tool

The PR should identify the service class, exact discovered operation and owning
adapter. Verify organization isolation, unsupported-operation rejection,
idempotent retries and durable readback. If a migration or worker is necessary,
explain the capability gap it supplies separately from routine service calls.

Implementation entry: `platform/apps/tenant-mcp/service_instance_invocation.go`.
OAuth business operations: `open_oauth_registration.go` and
`open_oauth_lifecycle.go` in the same directory.
