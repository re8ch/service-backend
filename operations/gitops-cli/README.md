# Native GitOps CLI

`gitops` is the supported transport client for immutable Cloud SSA artifacts.
It replaces the Flux CLI in delivery workflows. New automation should use
`gitops artifact` commands and ReleaseContracts, not Flux CLI commands or Flux
custom resources.

## How repository configuration is used

The repository does not replace Kustomize configuration with imperative CLI
flags. Existing `kustomization.yaml` files and referenced YAML remain the
reviewed source. The delivery workflow:

1. checks out the exact reviewed source revision when rendering is required;
2. renders the selected `kustomization.yaml` deterministically;
3. combines the render with its `ReleaseContract` and provenance metadata;
4. uses `gitops artifact push` to publish one immutable OCI artifact;
5. verifies its signature and uses `gitops artifact pull` by digest; and
6. gives the verified bundle to the bounded Cloud SSA executor for apply,
   health observation, readback, and receipt recording.

A repository Kustomization is therefore used through the GitOps delivery path,
while `gitops` itself owns artifact transport only. It neither runs Kustomize
nor writes Kubernetes. This makes the same reviewed configuration usable across
clusters without a developer kubeconfig or a long-running Flux controller.

Kubernetes `kustomization.yaml` files must not be confused with Flux
`Kustomization` CRs. The latter are retired runtime objects. Files under
`clusters/re8ch/domain-sources/` that still declare Flux APIs are migration
residue and are not a supported execution entry point.

## Install in CI

Repository workflows use the shared action after checkout when they also need
contracts, schemas, keys, or desired state:

```yaml
- uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
- uses: ./.github/actions/setup-gitops-cli
- run: gitops --help
```

CLI-only jobs do not need a repository checkout. Download the commit-addressed
release for the runner architecture and verify the published SHA-256 before
installing it. The canonical pinned version and checksums live in
`.github/actions/setup-gitops-cli/action.yml`.

## Artifact commands

```sh
gitops artifact push oci://registry.example/repository:tag \
  --path ./bundle --source https://github.com/example/repository \
  --revision main@sha1:<commit> --reproducible --output json

gitops artifact pull \
  oci://registry.example/repository@sha256:<digest> --output ./bundle
```

Push requires structured JSON evidence. Pull rejects tags and accepts only an
immutable SHA-256 manifest digest. Registry credentials come from the standard
Docker credential configuration populated by the workflow login step.

Push owns publication and pull owns immutable retrieval. Rendering, signing,
signature verification, authorization, Kubernetes writes, and health evidence
remain separate bounded steps in the Cloud SSA pipeline.

Delivery workflows install the commit-addressed Linux release built and
attested by `8iops/agent-gitops` through `operations/gitops-cli-install.sh`.
The setup action pins architecture-specific SHA-256 values and does not install
Go or compile this client at runtime. Repository checkout remains required for
the reviewed release engine, contracts, schemas, keys, and desired state.

## Migration rule

- Replace `flux push artifact` and `flux pull artifact` with `gitops artifact
  push` and `gitops artifact pull`.
- Keep `kustomization.yaml`, manifests, and ReleaseContracts declarative.
- Do not add Flux controllers, Flux CRs, or Flux CLI compatibility layers.
- Treat a successful artifact command as transport evidence only; runtime
  success requires Cloud SSA acceptance plus Kubernetes readback or a cluster
  receipt.
