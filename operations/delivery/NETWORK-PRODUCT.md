# Independent network delivery integration

`authority.yaml` separates new product-owned objects from accepted legacy SSA
inventory. An API group, resource kind or namespace does not confer product
ownership: application HTTPRoutes and NetworkPolicies keep their own writer.
An installation annotation, `pillars-installer` managed field, or exact legacy network contract release-id/manager in `network-legacy-ownership.json` is an explicit
product boundary. Generic backend kubectl/SSA and old native Kubernetes mutation
paths read live ownership and refuse such objects, including force-conflicts,
patches which omit ownership, and deletes. These application checks complement
RBAC; they are not Kubernetes admission enforcement against a compromised admin.
UID-checked owner references are resolved up to eight levels, so controller-made
Pods and ReplicaSets inherit the same refusal even without template annotations.
Bulk/List mutations are unsupported and fail closed. Legacy network objects keep
their own network repository's executor, never the backend generic writer.
Legacy objects are not silently adopted, copied or migrated by this integration.

The transparent `/k8s/` caller transport retains its original proof, TokenReview,
exact grant and audit identity. It does not render desired state or choose an SSA
manager; the network product may legitimately use that transport with its own
identity. These guards constrain backend-owned active mutation entrypoints, not
all independently authorized clients or a compromised cluster administrator.

`network_product.py` verifies the fixed reviewed release manifest digest, source
commit, archive/binary equality and public profile catalog. Release-time GitHub
provenance is verified during explicit prepare/CI before reviewing that digest. It delegates
unchanged caller kubeconfig/config to that release's Rust CLI. No backend-rendered
manifests or fallback writer is used. Before changing the reviewed manifest trust
anchor, explicitly run `gh attestation verify SHA256SUMS --repo
pillars-infra/network-gitops` and the same verification for `release.json` in an
authorized prepare/CI environment; this is never a runtime account dependency. Both `plan` and `reconcile` require explicit
caller paths; reconcile additionally requires a reviewed plan digest and approval.
A profile must be chosen after target review: do not apply the management profile
to an existing production network as an automatic migration.

```sh
python operations/delivery/network_product.py plan \
  --release-dir VERIFIED_RELEASE_METADATA --installation-dir VERIFIED_NATIVE_DIR \
  --kubeconfig CALLER_KUBECONFIG --config CALLER_CONFIG \
  --state-dir PRIVATE_STATE --receipt PLAN_RECEIPT
# Review target UID, profile, immutable digest and exact resources in PLAN_RECEIPT.
python operations/delivery/network_product.py reconcile \
  --release-dir VERIFIED_RELEASE_METADATA --installation-dir VERIFIED_NATIVE_DIR \
  --kubeconfig CALLER_KUBECONFIG --config CALLER_CONFIG \
  --state-dir PRIVATE_STATE --receipt RESULT_RECEIPT \
  --approve --expect-digest REVIEWED_PLAN_DIGEST
```

On a non-Linux development host `--docker-network EXPLICIT_LAB_NETWORK` runs the
same verified Linux binary inside the pinned installer image. Credentials are
mounted as caller files and never included in product receipts. The backend does
not discover a default cluster or replace identities. The runtime requires no GitHub login or CLI: the fixed reviewed manifest SHA
anchors every accepted asset. The Linux native runtime uses its own Kubernetes
HTTP client and owns SSA/reconciliation. Rust lease and target UID guards remain
in effect; the platform must not reset state to bypass them.

Acceptance evidence belongs in maintenance archives and the linked issue, not in
this source repository. Production reconciliation and legacy ownership migration
remain separate explicitly reviewed operations.

## Capability and activation

Admin MCP `network.product.delivery` is wired through the normal tools/list and
server dispatch. `installationRef` resolves only through an explicitly deployed
`NETWORK_PRODUCT_BINDINGS_FILE`; no binding means a fail-closed unavailable error.
A binding selects clusterRef, live targetUID, profile, namespace, caller config,
private state and verified release/native paths. The active service supplies its
caller kubeconfig. Reconcile requires `expectedDigest` and `approve:true` and
checks the current plan UID/digest before the native write.

Production CloudPlatform is an immutable image, not a live Python checkout:
`cloud-platform-release.yml` builds the runtime, and reviewed domain image pins
activate a particular revision. This change does not update production image pins
or add a production installation binding. A merge or successful image build
alone does not prove production activation. Existing production networks need
an explicit ownership migration/preflight, not an automatic management install.

## Credential format boundary

The native candidate accepts HTTPS, an embedded CA and either embedded client
certificate/key or bearer token. The adapter resolves only the active kubeconfig
context and locally referenced CA/certificate/key/tokenFile into a per-call 0600
temporary file, preserving the original identity and effective reviewed HTTPS
endpoint (including the platform's configured server override). The projection is
deleted after the subprocess exits; it is never included in receipts or logs.
It does not mint credentials or run credential plugins. HTTP interactive broker
relay configs, exec/auth-provider, impersonation, basic auth, proxy URLs and custom
TLS server-name semantics are explicitly unsupported. Expiring credentials must
be supplied/refreshed through their original approved source on a subsequent call.

The production Secret's file format is not declared in Git: its bootstrap copies
an operator-selected KUBECONFIG_SOURCE. This source change therefore does not
claim that the deployed production credential or remote broker mode is ready.
