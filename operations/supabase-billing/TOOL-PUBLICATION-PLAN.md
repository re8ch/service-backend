# Verified organization tool publication

`tool_publication` is the native tenant MCP entry for bounded Stalwart metadata
publication. `POST /v1/tools/publications` uses the existing tenant workload
channel and reverifies the original normal user session through GoTrue `/user`
and same-bearer `my_tenant_runtime_contexts`. Only the one active organization's
`operator` or `admin` may publish. Platform `admin` and service identities are
refused; caller owner/subject fields are invalid.

Source identity `tool://8iops/stalwart-agent-tools` is not its publication owner.
Owner is the verified active organization. The reviewed audience contract is
`re8ch-tenant-tool`; `publisher` and arbitrary audiences are invalid. A published
revision does not prove an installed or Ready runtime.

## Plan and apply

Input: `action` (`plan` or `apply`), `definition`, `expectedVersion`, and for apply
`planHash` plus `idempotencyKey`. Definition has only `toolRef`,
`providerAudience`, `allowedScopes`, locked `sourceRevision` (`git:<40hex>`) and
`artifactDigest` (`sha256:<64hex>`). Scopes are a nonempty unique subset of the
reviewed Stalwart user protocol baseline. Read-only preview hashes canonical
metadata, verified actor/owner and expected revision number. Apply uses an
organization transaction lock, version CAS and durable actor/hash-bound
idempotency. Replay returns its original receipt without replacing newer
revisions. Existing revision immutability remains enforced.

`tool-publication-plan-v1.sql` reuses publication/revision tables and adds only
a metadata idempotency ledger. No credential or session is a definition,
response or database column. The original user bearer travels only inside the
existing protected service request, never argv, environment, Git, receipts or
logs. The existing Billing runtime role may execute the RPC; PUBLIC cannot.

## Installation and Ready boundary

Apply returns `state=published`, `installationState=uninstalled` and creates no
audience, installation or binding row. The existing lifecycle remains:

1. The publisher approves an explicit organization audience. Admin audiences
   retain different-subject approval and cannot self-approve.
2. The consuming verified organization installs one immutable revision using
   expected-state CAS. There is no wildcard or inherited organization audience.
3. The provider/runtime owner verifies the exact signed artifact, instance and
   binding, runtime readiness, authenticated transport, real scoped provider
   call, owner/audience and current organization authorization.
4. Only that bounded install/provider authority may CAS a binding to Ready.
   Missing, expired or revoked proof fails closed. Revoke immediately removes
   invocation authority through the existing `ready_tool_bindings` chain.

A native install/probe-acceptance mutation API remains a separate capability
gap. This release does not substitute caller `ready=true`, a static Git row,
retired shadow or manual SQL for it. The collaboration resolver returns no
decision until the unique published/installed/Ready chain actually exists.
The established tenant collaboration runtime remains separate from this
metadata publication interface.

Git owns versioned migrations, typed APIs and delivery references. Individual
publication/revision/audience/install/binding records remain database business
state under `TOOL-PUBLICATION-AUTHORITY.md`. Rollback disables the new tool/RPC;
it never drops history or mutates published revisions.
