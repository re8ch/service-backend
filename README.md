# RE8CH Service Backend

GitHub-first collaboration and desired state for the RE8CH platform. GitHub
stores reviewed intent and delivery evidence; Kubernetes owns runtime state;
GitHub Actions and the bounded cloud SSA executor apply accepted immutable
artifacts; Headlamp and observability systems expose live state.

The bounded cloud SSA executor is the default platform delivery writer. Product-owned network resources delegate to the pinned independent network product; see [the delivery boundary](operations/delivery/NETWORK-PRODUCT.md).

## The cluster at a glance

One self-operated cluster runs every RE8CH product. Each product and platform
layer has its own GitHub organization; the
[RE8CH organization profile](https://github.com/re8ch) maps them all.
Organization profiles, community files and repository metadata are declared in
[`operations/github-presence/`](operations/github-presence/README.md).

## Reconciliation boundary

This repository reconciles RE8CH-owned declarations for the `re8ch` target.
Provider delivery status is displayed independently and never changes this
repository's reconcile verdict or creates a provider incident here. RE8CH
consumer failures remain RE8CH incidents, with the failing dependency identified.

### Cluster status

Each row uses the provider's customer-specific evidence. `native reconcile
applied` means the Pillars installer ran on that cluster; it does not prove that
workloads or real consumers passed. The usage badge carries the cluster's
reported Pillars version, Kubernetes minor/distribution and node count.

| Cluster | service-backend reconciliation | Pillars Network deployment | Cluster (Pillars / Kubernetes / nodes) |
| --- | --- | --- | --- |
| **RE8CH** (`re8ch`) | [![RE8CH main reconcile](https://github.com/re8ch/service-backend/actions/workflows/main-domain-reconcile.yml/badge.svg?branch=main)](https://github.com/re8ch/service-backend/actions/workflows/main-domain-reconcile.yml?query=branch%3Amain) | [![Pillars RE8CH native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-native.json)](https://pillars-infra.github.io/network-gitops/#customers) | [![RE8CH usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-usage.json)](https://pillars-infra.github.io/network-gitops/#customers) |
| **Atlantic** (`re8ch-atlantic`) | [![Atlantic reconcile](https://github.com/re8ch/service-backend/actions/workflows/atlantic-reconcile.yml/badge.svg?branch=main)](https://github.com/re8ch/service-backend/actions/workflows/atlantic-reconcile.yml?query=branch%3Amain) | [![Pillars Atlantic native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-native.json)](https://pillars-infra.github.io/network-gitops/#customers) | [![Atlantic usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-usage.json)](https://pillars-infra.github.io/network-gitops/#customers) |

Atlantic reconciles independently from `clusters/re8ch-atlantic/` through
`atlantic-reconcile`, triggered only by changes there (plus a daily drift check).
Its network is reconciled by the Pillars installer on the cluster itself.

### Independent suppliers and migration

| Consumer cluster | 8i | biziops Identity | [Siren](https://github.com/siren-observer/observability-gitops) |
| --- | --- | --- | --- |
| RE8CH (`re8ch`) | Declared customer | Declared customer | [![Re8ch installation](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-installation.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) [![Re8ch reconcile](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-reconcile.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) [![Re8ch live-read](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-live-read.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json)<br>[Penrose scheduling](https://github.com/siren-observer/penrose/actions/workflows/scheduling.yml?query=branch%3Amain) · opt-in |
| Atlantic (`re8ch-atlantic`) | Declared customer; independent reconcile pending | No subscription | [![Atlantic installation](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-installation.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) [![Atlantic reconcile](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-reconcile.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) [![Atlantic live-read](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-live-read.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json)<br>Scheduling migration pending |
| Supplier workflow | [![8i agent-runtime-reconcile](https://github.com/8iops/agent-gitops/actions/workflows/agent-runtime-reconcile.yml/badge.svg?branch=main)](https://github.com/8iops/agent-gitops/actions/workflows/agent-runtime-reconcile.yml?query=branch%3Amain) | [![biziops identity-access-reconcile](https://github.com/biziops/identity-gitops/actions/workflows/identity-access-reconcile.yml/badge.svg?branch=main)](https://github.com/biziops/identity-gitops/actions/workflows/identity-access-reconcile.yml?query=branch%3Amain) | [![Siren release](https://github.com/siren-observer/observability-gitops/actions/workflows/static-release.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/static-release.yml?query=branch%3Amain) [![Customer observation](https://github.com/siren-observer/observability-gitops/actions/workflows/siren-customer-observe.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/siren-customer-observe.yml?query=branch%3Amain)<br>[![Legacy reconcile](https://github.com/siren-observer/observability-gitops/actions/workflows/observability-metering-reconcile.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/observability-metering-reconcile.yml?query=branch%3Amain) |

Siren publishes installation, reconcile and live-read evidence per customer.
A release can cover a single resource. The observation badge tracks collection.
[Penrose](https://github.com/siren-observer/penrose) owns scheduling delivery under Siren's independent production identity.
Its workflow requires private repository access.

Supplier workflow rows show each supplier's own `main` result, not cluster consumer health. 8i already owns
its independent repository. Identity now belongs to `biziops/identity-gitops`.
Historical accepted artifacts retain the original RE8CH namespace and signer.
Customer configuration and data will
move to customer-controlled private custody, not public supplier source. See the
[supplier/consumer registry and migration boundary](contracts/supplier-consumers/README.md).

See the [reconciliation and patch ownership contract](contracts/reconciliation/README.md)
for customer/provider responsibilities and independent Atlantic acceptance.

## Use the GitOps CLI

`gitops` is the command-line entry point for repository delivery, locally and
in GitHub Actions. Published Linux binaries are commit-addressed, attested and
installed with a SHA-256 check; no Go toolchain or runtime build is needed.

```text
kustomization.yaml + reviewed source
  → deterministic render
  → gitops artifact push/pull by immutable digest
  → signature and ReleaseContract authorization
  → bounded Cloud SSA apply
  → Kubernetes readback and receipt
```

`gitops` transports the immutable artifact; it never writes Kubernetes directly.

Start with the [GitOps CLI guide](operations/gitops-cli/README.md).

## Collaboration model

Every change follows one connected context chain:

```text
Project → parent Issue → Issue → branch/worktree → signed commits → pull request
        → checks → merge → runtime evidence → Project status
```

- A Project represents a product, service or governance domain.
- Parent Issues represent outcomes or historical phases.
- Issues define one reviewable change and provide the PR's closing context.
- A branch and worktree belong to one Issue and one concern.
- Commits explain the smallest coherent state transition.
- Pull requests link the Issue and reuse each CI class once per revision.
- Project fields record status, type, lifecycle and dates.
- Runtime observations, Kubernetes output and investigation narratives live in
  Issues, Discussions, Wiki or the observability backend.

Use [the Project context template](.github/PROJECT_CONTEXT_TEMPLATE.md) when
creating or reconstructing a Project. Its standard views are `List`, `Status`
and `Timeline`.

## Repository scope

- `catalogs/`: product catalogs and locked source revisions
- `clusters/re8ch/`: cluster desired-state composition
- `platform/`: shared platform applications and capabilities
- `inventory/`: non-secret infrastructure inventory
- `operations/`: release, Cloud SSA delivery, observation and host-bound operations
- `runbooks/`: operational procedures and historical investigations
- `schemas/`: declarative contracts
- `tests/`: policy and contract verification

Product source remains in its independent repository. The authority ledger is
[`operations/delivery/authority.yaml`](operations/delivery/authority.yaml),
and Cloud SSA delivery is described in
[`operations/releases/CLOUD-SSA-DELIVERY.md`](operations/releases/CLOUD-SSA-DELIVERY.md).

## Working here

Run `python operations/workspace-controller/workspace.py doctor`, then create a
task worktree from `github/main`. Follow
[`operations/workspace-controller/GITOPS-WORKTREE-POLICY.md`](operations/workspace-controller/GITOPS-WORKTREE-POLICY.md)
and the root [`AGENTS.md`](AGENTS.md).

Keep desired configuration declarative, code small and comments focused on
non-obvious invariants. Link durable operational context from Issues and Wiki.

Credential configuration in Git contains names, scopes and rotation requirements;
approved secret systems contain values.

## Entry points

- GitOps CLI and Kustomize delivery: [`operations/gitops-cli/README.md`](operations/gitops-cli/README.md)
- External project delivery: [`runbooks/external-project-deployment.md`](runbooks/external-project-deployment.md)
- Service public-path network investigation: [`runbooks/service-public-path-network-investigation.md`](runbooks/service-public-path-network-investigation.md)
- Cloud SSA delivery: [`operations/releases/CLOUD-SSA-DELIVERY.md`](operations/releases/CLOUD-SSA-DELIVERY.md)
- Static public sites: [`operations/public-sites/README.md`](operations/public-sites/README.md)
- Tenant self-service: [`platform/apps/tenant-mcp/README.md`](platform/apps/tenant-mcp/README.md)
- Restricted topology access: [`contracts/network-topology/README.md`](contracts/network-topology/README.md)
- Public evidence privacy: [`contracts/public-evidence-privacy/README.md`](contracts/public-evidence-privacy/README.md)
