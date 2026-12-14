<div align="center">

# Pillars Cloud · 创生云

**为你自己拥有的集群打造的开源网络基础设施。**

[cluster.re8ch.com](https://cluster.re8ch.com) · [安装](https://pillars-infra.github.io/network-gitops/zh.html) · [English](https://github.com/pillars-infra)

[![RE8CH 原生回执](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-native.json)](https://github.com/pillars-infra/network-gitops/blob/main/README.zh.md#客户部署)
[![契约验证](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

</div>

自带集群身份、配置和制品存储。每个产品都有自己的 API、CLI、Chart 和发布版本；
Network GitOps 负责把它们作为一个整体安装和协调。RE8CH 使用的发布版本和所有人一样。

| 产品 | CLI | 负责范围 | 网站 |
| --- | --- | --- | --- |
| [**Network GitOps**](https://github.com/pillars-infra/network-gitops) | 安装程序 | 安装、依赖顺序、协调和服务端应用 | [安装中心](https://pillars-infra.github.io/network-gitops/zh.html) |
| [**PublicEdge**](https://github.com/pillars-infra/public-edge-manager) | `edgectl` | 公开服务意图、权威 DNS 和出口 | [pbedge.org](https://pbedge.org/zh-CN/) |
| [**Advanced Fabric**](https://github.com/pillars-infra/advanced-fabrics-core) | `fabricctl` | Fabric 观测、配置和策略 | [advfab.org](https://advfab.org/zh-CN/) |
| [**AmongClusters**](https://github.com/pillars-infra/among-clusters) | `among` | 集群注册和私有联邦 | [amocls.org](https://amocls.org/zh-CN/) |

### 客户

| 客户 | 使用的产品 | 最近一次成功的原生应用 | 用量 |
| --- | --- | --- | --- |
| **RE8CH** | Network GitOps、PublicEdge、Advanced Fabric、AmongClusters | [![RE8CH 原生回执](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-native.json)](https://github.com/pillars-infra/network-gitops/blob/main/README.zh.md#客户部署) | [![RE8CH 用量](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-usage.json)](https://github.com/pillars-infra/network-gitops/blob/main/customers/USAGE.md) |
| **Atlantic** | Network GitOps、AmongClusters、PublicEdge（权威 DNS、原生 API、UDP 中转） | [![Atlantic 原生回执](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-native.json)](https://github.com/pillars-infra/network-gitops/blob/main/README.zh.md#客户部署) | [![Atlantic 用量](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-usage.json)](https://github.com/pillars-infra/network-gitops/blob/main/customers/USAGE.md) |

<details>
<summary>迁移历史</summary>

| 客户 | 旧交付方式 |
| --- | --- |
| **RE8CH** | [![RE8CH 旧交付](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-delivery.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml) |
| **Atlantic** | [![Atlantic 旧交付](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-delivery.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml) |

</details>

“原生”一列记录最近一次成功的应用，不代表之后的尝试结果或当前工作负载健康，重新读取旧记录也不会刷新它。
公开的只有[自愿启用并经过白名单过滤的用量摘要](https://github.com/pillars-infra/network-gitops/blob/main/customers/USAGE.md)。
[客户回执](https://pillars-infra.github.io/network-gitops/zh.html)和[验证状态](https://pillars-infra.github.io/network-gitops/#status)单独发布。

全部仓库见 [github.com/pillars-infra](https://github.com/orgs/pillars-infra/repositories)。
