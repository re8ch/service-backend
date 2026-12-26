# User Hub runtime delivery

`auth.re8ch.com` currently enters the existing Cloudflare/PublicEdge/Cilium
route, whose static backend is `auth/re8ch-user-center`. The legacy COS website
publisher is a separate path. An upload/readback from COS does not prove this
public origin has changed. Continue tracking service-backend #3797 and User Hub
#171/#172; do not create a second incident or relax the public byte comparison.

## One validated payload, one image configuration

The gitlink and `operations/releases/user-hub/payload-lock.json` bind User Hub
`47c0285b36e0d60e2f87bcb75c34bd57346e6b84` to the existing static-site run
47239094796, successful build job 144725735821, artifact 15789849753 and its SHA256 digest.
The overall run failed in public publication; it is not recorded as a successful
production release. The original downloaded
ZIP was independently checked against that digest, then all 36 public files
were compared with the pinned source. This is an already validated static site;
packaging does not rebuild the frontend.

`prepare_user_hub.py` checks the complete raw public tree and the exact upstream
Docker/nginx/publisher configuration. It uses the locked publisher's existing
QR prefix and content-hash index transformation. The only container adaptation
moves its webroot to `/usr/share/nginx/user-hub-release`. Legacy overlays under
`/usr/share/nginx/html` are retained but no longer served; they have **not** been
physically removed. Static, root, health and cache behavior remain on the
reviewed nginx configuration, without a new SPA/authentication API fallback.

The source SHA plus `buildConfigDigest` selects the immutable configuration tag.
An existing tag is reusable only with the exact native workflow signature and
complete static/configuration attestation. Only a registry not-found result
allows a new image build. Authorization, network, or incomplete/unknown prior
publication failures stop without rebuilding or resigning the existing tag.
A newly published image must pass container byte comparison for every public
file, with deliberately stale legacy overlay mounts, before signing.

## Registry prerequisite — currently unresolved

The old image run failed during registry login, before build/push. It had
credentials available in `production`; this was not a missing Environment.
The working tenant image credential is another project scope and cannot be
borrowed. The observed organization registry reference provides no evidence of
public/pull authority for the `auth` project and is not a replacement binding.

Both the fixed image publisher and User Hub compile branch require **only**:

- repository: `re8ch/service-backend`
- existing GitHub Environment: `production`
- Secret names: `USER_HUB_REGISTRY_USERNAME`, `USER_HUB_REGISTRY_PASSWORD`
- registry project/repository: `registry.re8ch.com/auth/user-hub`

The legitimate registry owner must validate the existing auth-project robot
and project-scoped permissions, then configure this pair through its approved
write-only GitHub Environment secret path. Do not transmit credential values
in chat/logs, reuse `TENANT_IMAGE_*`, modify generic `HARBOR_*`, create a new
credential as a shortcut, or infer provider readiness from a tenant grant.
Until this binding is confirmed, do not dispatch the image publisher.

## Bounded initialization and steady-state release

The existing auth-namespace platform-root OIDC bootstrap Role and RoleBinding
were absent. The current auth runtime Role authorizes only the gateway and its
state. `initial-user-hub-access` therefore reuses the fixed native initializer:
only the **existing** `auth/auth-gateway-runtime-release` Role, the first seed
of `ssa-state-user-hub-runtime`, and its own initializer state. The Role guard
accepts only exact baseline/desired rules and binds UID/resourceVersion from
the same read. Its only increment is get/patch/update for Deployment
`re8ch-user-center` and ConfigMap `ssa-state-user-hub-runtime`. No RoleBinding,
Secret, workload, route, or create grant is added. Existing steady-state data
is omitted from source and must survive initialization and replay unchanged.
The old six initial profiles and their signed artifacts are not republished.

The existing `auth-gateway-runtime-release` workflow has two fixed targets;
`gateway` remains the default. This preserves its existing OIDC workflow-ref
allowlist and protected execution Environment/audience/group. User Hub has an
independent exact Deployment and own-state authority contract and OCI reference, with
`requireExisting: true`. The signed workload inventory contains only the Deployment; the exact own-state CM
is written by the existing typed persistence path, not by bundle SSA (so its
resourceVersion is not changed underneath the checkpoint). Compile uses the existing production Environment only
for the dedicated image binding; execution uses `release-executor-auth-gateway`.
The caller cannot provide a contract, namespace, image, signer, repository or
state selector. The User Hub image comes exclusively from its Git-reviewed
runtime declaration and must have the expected native image signature and
47c payload/configuration attestation. The current legacy image is a template,
**not executable as the new payload**: it cannot satisfy that attestation.

After the legitimate owner repairs the binding, root publishes the image once,
reviews its digest, and submits a separate minimal image-digest pin PR. Only
then may the fixed User Hub target publish and execute its signed SSA bundle.
Execution first writes an in-flight marker (source, signed digest, run and
attempt) to that exact CM using UID/resourceVersion CAS. The returned checkpoint
version is the final persistence baseline. Executor failure results are also
persisted before exiting; the valid healthy result clears only its exact
marker after accepted-state binding is checked. Runner termination, unknown
outcome or failed/concurrent CAS retains a blocker for reviewed runtime readback,
not an automatic retry. This is a fixed User Hub checkpoint, not a new generic
transaction system or lock.

An optional `adopt_once` is User-Hub-only, defaults false, and permits takeover
only of that exact Deployment, bound to the signed bundle and Issue #3797 under
the protected Environment. Decide its first-use value from actual managed
fields; it is not a default force policy. Public byte verification runs outside
the shared cluster writer fence and remains fail-closed. A public mismatch
does not erase an already applied/accepted cluster result or authorize blind
mutation retry.

## Local evidence and outstanding acceptance

The prepared payload passed all 36 static file comparisons in an actual local
container using the pinned nginx base, read-only payload/configuration and old
HTML overlay fixtures. No image was built or published by that check.
The existing local Chrome tab exercised the actual prepared app with bounded
local API fixtures: 13 DOM/request/state/QR checks passed and no JavaScript
errors were recorded. Password/OTP transitions, clear, consent, logout and
state restoration were covered. Requests used the db-rw GoTrue origin.
These fixtures do not prove a production login, OAuth callback, real issued
native JWT, deployed image, or successful public delivery. Root must complete
those checks after the signed image pin and serial deployment.
