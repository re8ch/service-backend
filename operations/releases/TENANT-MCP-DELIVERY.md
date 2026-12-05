# Tenant MCP delivery

Tenant MCP is published through the reviewed tenant runtime and Agent domain
contracts. GitHub Actions and the bounded cloud SSA executor are the only
platform delivery writer. Provider and ToolHive runtimes perform only their
explicit product operations.

Current completion requires:

1. an immutable signed tenant MCP image and reviewed bundle;
2. the exact protected Environment, OIDC identity and bounded executor RBAC;
3. Cloud SSA accepted/applied state and read-back from the named cluster;
4. Ready runtime workloads and real MCP initialization/tool-call probes;
5. provider bindings resolved for the active organization.

A pushed image, active grant, populated tool catalog or successful apply is not
sufficient on its own. Missing coverage is repaired through the current Cloud
SSA contract.

## Verified registry promotion

The Harbor promotion consumes the reviewed `tenant-mcp-image.yaml` source lock.
It runs `gh attestation verify` with the exact repository, signer workflow,
certificate identity, OIDC issuer and main source ref. Only successful native
`verificationResult` certificate fields supply the binary source revision and
run invocation; arbitrary provenance predicate fields and the promotion commit
cannot supply them.

The associated GitHub run/attempt must identify the certified source and the
expected workflow/repository. Its actual release job and build step must have
succeeded, and its attestation step must have succeeded. A fresh manual build is
valid. Reuse or skipped-build finalization alone is not original source proof;
it fails closed unless a separately verified original fresh build proves the
same subject. Multiple proved source revisions are ambiguous and rejected.
The finalizer may still be completing its trailing promotion steps when the
copy is dispatched; its preceding build/attestation evidence is what is checked.

Only the selected linux/amd64 binary child is pulled, tagged and pushed through
Docker Engine; no build or full index/attestation copy occurs. The receipt checks
its pulled platform/config and the ordered source/target config and layer
digests. It records original index digest, selected child, target digest,
certified source revision/build invocation and separate promotion revision/run.
A changed manifest encoding is acceptable only when that exact content proof
still holds. Docker Engine must support platform-specific push; there is no
fallback to a full index copy.

Promotion is copy-only: omitted `copy_only` defaults to true; explicit false
fails before the protected Environment or any registry write. Automatic Go
finalization selects the proven cloud publisher and copy-only mode. No authority
PR or cluster dispatch follows the copy.

The current tenant-api delivery owner is `8iops/agent-gitops`, contract
`contracts/agent-runtime-exact-tenant-api-manager.yaml`. Independent Catalog and
PG facade writers require their own reviewed exact-authority updates; updating
the producer lock deploys none of them. Runtime delivery receives the verified
binary source, digest and build receipt through a separate reviewed change.
A copied image or receipt does not establish rollout or consumer acceptance.
