<div align="center">

# Pillars Cloud

**Open-source network infrastructure for clusters you own.**

[cluster.re8ch.com](https://cluster.re8ch.com) · [Install](https://pillars-infra.github.io/network-gitops/#start) · [简体中文](https://github.com/pillars-infra/.github/blob/main/profile/README.zh.md)

[![RE8CH native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-native.json)](https://github.com/pillars-infra/network-gitops#customer-deployments)
[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

</div>

Bring your own cluster identity, configuration and artifact storage. Each
product ships its own API, CLI, chart and releases; Network GitOps installs and
reconciles them as one. RE8CH runs the same releases as everyone else.

| Product | CLI | What it owns | Website |
| --- | --- | --- | --- |
| [**Network GitOps**](https://github.com/pillars-infra/network-gitops) | installer | Installation, dependency order, reconcile and server-side apply | [Install center](https://pillars-infra.github.io/network-gitops/) |
| [**PublicEdge**](https://github.com/pillars-infra/public-edge-manager) | `edgectl` | Public service intent, authoritative DNS and egress | [pbedge.org](https://pbedge.org/) |
| [**Advanced Fabric**](https://github.com/pillars-infra/advanced-fabrics-core) | `fabricctl` | Fabric observation, configuration and policy | [advfab.org](https://advfab.org/) |
| [**AmongClusters**](https://github.com/pillars-infra/among-clusters) | `among` | Cluster enrollment and private federation | [amocls.org](https://amocls.org/) |

### Customers

| Customer | Products | Last successful native apply | Usage |
| --- | --- | --- | --- |
| **RE8CH** | Network GitOps, PublicEdge, Advanced Fabric, AmongClusters | [![RE8CH native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-native.json)](https://github.com/pillars-infra/network-gitops#customer-deployments) | [![RE8CH usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-usage.json)](https://github.com/pillars-infra/network-gitops/blob/main/customers/USAGE.md) |
| **Atlantic** | Network GitOps, AmongClusters, PublicEdge (authoritative DNS, native API, UDP transit) | [![Atlantic native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-native.json)](https://github.com/pillars-infra/network-gitops#customer-deployments) | [![Atlantic usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-usage.json)](https://github.com/pillars-infra/network-gitops/blob/main/customers/USAGE.md) |

<details>
<summary>Migration history</summary>

| Customer | Legacy delivery |
| --- | --- |
| **RE8CH** | [![RE8CH legacy delivery](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-delivery.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml) |
| **Atlantic** | [![Atlantic legacy delivery](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-delivery.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml) |

</details>

The native column records the last successful apply. It does not show later
attempts or current workload health, and re-reading an old record cannot
refresh it. Only the [opt-in, allowlisted usage summary](https://github.com/pillars-infra/network-gitops/blob/main/customers/USAGE.md) is public.
[Customer receipts](https://pillars-infra.github.io/network-gitops/#customers)
and [validation status](https://pillars-infra.github.io/network-gitops/#status)
are published separately.

<!-- repositories -->
