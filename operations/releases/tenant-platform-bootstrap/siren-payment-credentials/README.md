# Siren payment credential preflight

Run `python3 operations/releases/tenant-platform-bootstrap/siren-payment-credentials/preflight.py`
from the repository root with read access to environment policy and Actions
secret metadata. The only source is the main-only GitHub Environment
`biziops/identity-gitops/release-executor-identity-access`. Each key in
`TARGETS` maps to the environment secret named `SIREN_<key>`. The two targets
are `payments/siren-stripe-live` and `payments/siren-paypal-live`.

Exit 1 means injection remains blocked, including when all names exist.
Exit 2 rejects arguments. The check cannot verify values, ownership, runtime
installation or provider readiness. It reads no credential values.

The bounded cloud SSA executor currently excludes Secret payloads. Under
[#5717](https://github.com/re8ch/service-backend/issues/5717) this profile
only checks metadata. A reviewed platform injection capability is required
before any materialization. Keep supplier references and deployment in
identity-gitops. Never put credential material into release bundles or logs.

## Permission review and bootstrap dependencies

`permission-proposal.json` is inert review data. No Kubernetes manifests,
workflow registration, identity mapping or grant are included. The protected
supplier OIDC claims identify the only eligible trigger. Validate the signed
token, expiry, exact claims and approved immutable release revision at the
trusted executor boundary. Do not accept a caller-selected resource or patch.

Before activation the platform owner must independently review these changes.

1. Isolate the proposed writer inside bounded cloud SSA. The shared
   `re8ch:release-executor:identity-access` group also includes the reconciler
   in `platform-root-seed/authentication-after-biziops.yaml`. Neither it nor
   the triggering job may receive this RBAC grant or a writer token.
2. Bootstrap both empty Opaque Secret objects through approved platform
   authority and verify exclusive ownership. [Kubernetes RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#referring-to-resources)
   cannot restrict top-level create by name. Only the proposed isolated
   executor may patch the two existing names. Reject creates, unrelated keys,
   type or metadata changes and conflicts via admission and executor checks.
   Verify effective denial of get/list/watch/create/update/delete and every
   other target. No manual cluster writes.
3. Implement a dedicated internal apply path with fixed Environment key
   mapping from `TARGETS`. The generic executor reads existing versions and
   requests full JSON output. A [PATCH response](https://kubernetes.io/docs/reference/access-authn-authz/authorization/)
   can disclose the object even without get. Require metadata-only responses,
   discard all bodies and diagnostics, prevent request/response body logging
   including audit, and retain only status receipts. Never pass material
   through manifests in Git, artifacts, process arguments or standard output.
4. Verify those controls with synthetic fixtures and negative authorization
   checks before a separately approved activation. Keep this preflight blocked
   until that capability has independent evidence.

## Isolated executor primitive (#5720)

`bounded_writer.apply_once(bootstrap, receipt_id)` is an unregistered internal
component. It has no CLI, HTTP route, workflow, default adapter or active
identity. The only job input is a receipt UUID. Never run it in a supplier job.
A trusted in-cluster bounded executor must provide the `IsolatedBootstrap`
adapter and protect its process from untrusted code, request tracing, debug
hooks, body capture and core dumps. Mount the reviewed cluster CA at the
standard service account CA path. Do not mount a broad default token.

The missing adapter must first verify the signed supplier token against its
issuer, validate the reviewed and approved immutable revision, verify enforced
admission and exclusive identity, and atomically spend the approval for exactly
one object version. It must return the signed receipt fields checked by
`_approved`, including the verified claims, UID and resource version from
platform bootstrap custody. The receipt binds Environment input versions.
Reject changes to the protected inputs after approval. The adapter must
deliver only those pinned bytes and a scoped writer token in memory. It must
never forward the calling job's credential or accept job-provided grant fields.
No such adapter is installed by this change.

The internal writer sends one [SSA PATCH](https://kubernetes.io/docs/reference/using-api/server-side-apply/)
to the in-cluster API and requests [metadata only](https://kubernetes.io/docs/reference/using-api/api-concepts/#metadata-only-fetches).
Admission must deny creation and changes outside the approved Opaque keys
even if the object disappears during execution. Record only the receipt ID
and status. `accepted` means HTTP 200 for that update, without evidence of
application readiness. On `unknown` reconcile through the platform owner
before a fresh approval. Never replay a spent receipt. An object conflict or
`rejected` requires a new reviewed attempt. No automatic retries or rollback.
