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

A future re8ch adoption binding must use live target UID
`2c164582-6b3f-4331-86f7-e6716232d299` and a separately released, explicit `legacy-adoption`
profile. `management` is not a migration fallback. The current reviewed
candidate.1 supports foundation/management/edge only and does not authorize
adoption. Do not deploy a fabricated adoption binding for that release.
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
the signed catalog or enable local-only mode. The current reviewed candidate.1
does not consume that cache and still fetches HTTPS URLs. The cache-enabled
adoption product release must be pinned before claiming offline delivery.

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
This routing support does not activate a binding: candidate.1 does not implement
customer mode. Review and pin the formally published customer-capable product
tuple before claiming runtime support; no future release digest is guessed here.
