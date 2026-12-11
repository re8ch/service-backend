<div align="center">

# Pillars Cloud

**Open-source network infrastructure for clusters you own.**

[cluster.re8ch.com](https://cluster.re8ch.com) · [Install](https://pillars-infra.github.io/network-gitops/#start) · [中文](https://github.com/pillars-infra/.github/blob/main/profile/README.zh.md)

[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

</div>

Bring your own cluster identity, configuration and artifact storage. Each
product ships its own API, CLI, chart and releases; Network GitOps installs and
reconciles them as one. RE8CH runs the same releases as everyone else.

| Product | CLI | What it owns |
| --- | --- | --- |
| [**Network GitOps**](https://github.com/pillars-infra/network-gitops) | installer | Installation, dependency order, reconcile and server-side apply |
| [**PublicEdge**](https://github.com/pillars-infra/public-edge-manager) | `edgectl` | Public service intent, authoritative DNS and egress |
| [**Advanced Fabric**](https://github.com/pillars-infra/advanced-fabrics-core) | `fabricctl` | Fabric observation, configuration and policy |
| [**AmongClusters**](https://github.com/pillars-infra/among-clusters) | `among` | Cluster enrollment and private federation |

Customer receipts, usage and validation status live in
[Network GitOps](https://github.com/pillars-infra/network-gitops#customer-deployments).

<!-- repositories -->
