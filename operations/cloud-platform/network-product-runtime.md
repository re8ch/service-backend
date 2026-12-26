# Independent network product runtime dependency

The cloud backend delegates to the independently published native installer. It
must not render or directly write product resources. The image prepares the
reviewed `network_product.py` release tuple at build time, verifies its manifest
trust anchor, release identity, native archive/binary, catalog and every bundled
component, and stores only root-owned read-only files in `/opt/pillars-network`.
No runtime GitHub account, `gh`, Docker daemon, Docker socket or host executable
is required. Product provenance is verified by the governed product release
before its fixed manifest digest is reviewed here.

`NETWORK_PRODUCT_NATIVE_ONLY=true` closes the image runtime to these exact paths:

- `releaseDir` and `installationDir`: `/opt/pillars-network`
- `configFile`: `/etc/re8ch-network-product/<installationRef>.json`
- `stateDir`: `/var/lib/pillars-network/<installationRef>`
- `NETWORK_PRODUCT_BINDINGS_FILE`: a reviewed read-only mounted binding document
  at `/etc/re8ch-network-product/bindings.json`

Each binding records `clusterRef`, the independently verified live `targetUID`,
explicit product `profile`, and those paths. Foundation/management/edge profiles also require
`namespace`. `legacy-adoption` uses exact per-object policy paths and the same
`policy.targetUID`. The steady-state `customer` profile uses the product-owned
recipe scope and matching `customer.targetUID`. Both per-resource profiles reject
a synthetic binding namespace. A binding contains no credentials; configuration
must declare the same explicit profile. Recipe/record/hash validation belongs to
the native product, including all cross-namespace resource and identity checks.
The active CloudPlatform service supplies its existing kubeconfig; supported
local references are projected only to a scoped 0600 temporary file, preserving
identity and effective HTTPS endpoint. No token is minted or copied into state,
ConfigMaps or image layers. A fresh native plan must match the bound target UID;
reconciliation still requires its exact digest and explicit approval.

The reviewed `installer-v0.1.0-candidate.7` tuple publishes explicit customer and
legacy-adoption capabilities. The checksum manifest is the trust anchor;
`release.json` binds source, images and all three native programs. Prepare checks
installer, task and adoption archives and extracted bytes for the selected
architecture and stores each executable read-only. This does not create or
activate a production binding. `management` is never a migration fallback.
`legacy-adoption` selects the separately published and hash-verified
`pillars-adoption` binary with native `plan`/`reconcile` commands and the same
explicit approved digest; missing assets fail closed before credential
projection. It never calls the ordinary installer `install` command.

The existing backend has two replicas and prefers distinct nodes. Native state
must therefore use a verified shared persistent filesystem with working
cross-process atomic directory claims (including both replicas), not per-pod emptyDir or separate
checkpoints. The product uses exclusive `.writer-claim` directory creation and
owner-token checks, not advisory flock alone. Verify concurrent exclusion, clean
release and fail-closed crash residue on the actual filesystem; cluster Lease
coordination is an additional product boundary. Preserve mode0700 installation directories and their native
checkpoint/history. A ReadWriteOnce claim cannot be assumed suitable across
those nodes. Review the actual production storage class and volume capability
before adding the volume; do not silently reduce replicas or change identity to
make storage attach. Empty/unconfigured bindings remain fail closed.

The image also prepares `/opt/pillars-network/bundle-cache` with exactly the
catalog digest (without `sha256:`) plus `.bundle.json` as each filename and sets
`PILLARS_BUNDLE_CACHE_DIR` to that read-only directory. The product owns cache
validation and must fail closed on missing or corrupt content; do not rewrite
the signed catalog or enable local-only mode. The reviewed candidate.7 consumes this cache. Both the image environment and
the native subprocess explicitly select the verified read-only cache; runtime
customer recipe artifacts remain separately mounted customer-owned inputs.

Activation requires a new formal cloud image build/attestation/Harbor digest,
reviewed exact runtime pin, explicit mounted binding/config and persistent state,
then a real authenticated product plan against the existing caller identity.
Production apply and approval belong to the reviewed adoption procedure, not to
asset preparation or image deployment. Application data/config preservation,
ownership adoption, rollback and legacy writer retirement must be verified by
the product before that approval.

`customer` dispatches the ordinary `pillars-installer plan` / `install` commands,
never `pillars-adoption` or a backend SSA writer. Its explicit recipe/catalog
files and stable state must be deployed separately through reviewed mounts.
Caller tool arguments cannot provide local file paths, credentials or a target.
The formally published candidate.7 tuple is pinned here; source changes and
asset preparation do not activate a binding or establish production readiness.

## Existing RE8CH customer activation

`platform/cloud-platform/network-product-bootstrap.yaml` seeds only the exact
reviewed binding ConfigMap and the dedicated `cephfs-r640` ReadWriteMany state
claim. Apply these through the existing platform bootstrap authority before the
runtime rollout; they are deliberately outside the update-only main-domain
release inventory. The native product's existing installation record and recipe
remain its authority. This bootstrap does not create or adopt network objects.

An independently prepared `network-product-customer-re8ch` Secret holds the
customer configuration and referenced recipe/catalog files, with paths rooted
at `/etc/re8ch-network-product`. It contains no kubeconfig or replacement
identity. The public binding template is empty; generate the actual customer
identity mapping only inside the private bootstrap environment. Preserve the recipe bytes, target UID, record UID and configured
baseline commitments. Copy the existing completed native state/history to
`/var/lib/pillars-network/pillars-re8ch-network` without changing its contents,
set its owner to the runtime UID 65532, and retain mode 0700. Quiesce the former
local invocation before this state transfer and leave it stopped after the
consumer is activated; the product remains the only resource writer.

Before activation, verify atomic `.writer-claim` exclusion across two pods on
the actual shared claim, clean owner-token release, and rejection of a stale
claim without deleting native production state. Confirm both runtime replicas
mount the same claim. Then invoke the authenticated `network.product.delivery`
plan, approve exactly its digest, reconcile, and read back the native receipt and
installation record. API, native completion, persistent state and cluster
resource evidence are separate acceptance conditions.

## Durable daily operations

Use `phase=start` with the approved plan digest, `approve=true`, and a caller
chosen canonical UUID in `requestID`. The adapter calls the verified Rust
`install-start` command synchronously; the native product persists its request
and starts its own worker. Existing caller credentials cross only the worker's
stdin pipe. The backend does not create a queue, run a reconciliation thread,
store credentials or interpret a lost response as failure.

Poll `phase=status` with the returned `jobRef`. This calls the product's read-only
`job-status` command against the shared state, without loading cluster credentials
or acquiring the active writer claim. Any runtime replica can observe the same
request. Retry a lost submission only with the same UUID and exact binding;
changing its configuration or digest is rejected by the product. A short adapter
timeout returns `NETWORK_PRODUCT_OUTCOME_UNKNOWN`, never an instruction to create
a replacement request. The original synchronous `reconcile` remains compatible
with direct long-lived clients; the production MCP reconciliation disconnected
after about 60 seconds while the native job continued.

`submitted` and persisted `running` checkpoints do not prove a live worker or
successful delivery. Preserve `executionLiveness=not_inferred`, verification and
consumer-traffic fields. An interrupted worker retains its checkpoint and can
leave a fail-closed writer claim; no remote PID inference, claim stealing or
automatic write retry is added. The image uses native `tini` as PID 1 to reap
completed orphan workers. Follow the product's explicit recovery contract for a
terminated worker, and do not roll the runtime while a delivery is active.

## Reviewed customer revisions

The admin delivery operation accepts an optional recipeRevision on plan, start
and reconcile for native customers. Supply the 64 lowercase hex digits of the
canonical staged recipe SHA-256. Status continues to use the job reference alone.

The customer authority mounts a read-only revisions/<installationRef>/<digest>/
directory beside the active config. Place the staged recipe.json, baseline-recipe.json
and catalog.json there. Set only the three artifact paths in the staged config.json
to their absolute paths in that directory. Preserve the active record, settings
and target. The adapter checks file commitments before invoking native planning.
The native writer still verifies the live record and validates the transition.

Submit the plan digest with the same revision. After a committed native receipt,
promote that exact revision through customer artifact custody before the next
scheduled apply or policy transition. Selection alone does not promote a revision.
