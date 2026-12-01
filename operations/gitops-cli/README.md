# Native GitOps CLI

`gitops` is the repository-owned transport client for immutable Cloud SSA
artifacts. It replaces the Flux CLI in delivery workflows while retaining the
existing Flux-compatible OCI artifact format during migration.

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

This command owns artifact transport only. Rendering, signing, signature
verification, authorization and Kubernetes writes remain separate bounded
steps in the Cloud SSA pipeline.

Delivery workflows install the commit-addressed Linux release built and
attested by `8iops/agent-gitops` through `operations/gitops-cli-install.sh`.
The setup action pins architecture-specific SHA-256 values and does not install
Go or compile this client at runtime. Repository checkout remains required for
the reviewed release engine, contracts, schemas, keys, and desired state.
