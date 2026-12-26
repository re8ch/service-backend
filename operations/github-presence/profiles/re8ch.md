<div align="center">

# RE8CH

**One cluster. Many products. Each with a home of its own.**

[re8ch.com](https://re8ch.com) · [Cluster source](https://github.com/re8ch/service-backend) · [contact@re8ch.com](mailto:contact@re8ch.com)

</div>

RE8CH is built and run by Reachieve LLC. Every product lives in its own GitHub
organization with its own source, releases and roadmap. They all run on one
self-operated Kubernetes cluster, and this organization holds what they share:
the cluster's desired state, its delivery path and shared services.

### The platform

| Layer | Home | What it does |
| --- | --- | --- |
| Desired state and delivery | [re8ch/service-backend](https://github.com/re8ch/service-backend) | Cluster composition, release contracts, bounded server-side apply |
| Network | [Pillars Cloud](https://github.com/pillars-infra) | Installation, public edge, network fabric, multi-cluster federation |
| Storage and registry | [Strata Silica](https://github.com/strata-silica) | Block, file and object storage; signed OCI artifacts |
| Observability | [Siren](https://github.com/siren-observer) | Correlation, notification and inspectable evidence |
| Agents | [8i](https://github.com/8iops) | Identity, work orders and receipts for AI agents |
| Identity and business | [biziops](https://github.com/biziops) | Sign-in, brand, payments and the corporate site |
| Task orchestration | [Bifurcate](https://github.com/bifurcate-systems) | Tenant-aware task orchestration |

### The products

| Product | Home | |
| --- | --- | --- |
| **Any Site on Earth** | [anysiteonearth](https://github.com/anysiteonearth) | [anysiteonearth.re8ch.com](https://anysiteonearth.re8ch.com) |
| **Anycam** | [anycam-app](https://github.com/anycam-app) | [anycam.re8ch.com](https://anycam.re8ch.com) |
| **Phonaid** | [phonaid](https://github.com/phonaid) | [phonaid.com](https://phonaid.com) |
| **Ledger** | [lizhang-ledger](https://github.com/lizhang-ledger) | [ledger.re8ch.com](https://ledger.re8ch.com) |
| **CompoCV** | [compocv](https://github.com/compocv) | [compocv.re8ch.com](https://compocv.re8ch.com) |
| **Aesthete** | [aesthete-robotics](https://github.com/aesthete-robotics) | [aesthete.re8ch.com](https://aesthete.re8ch.com) |
| **GarageBand MCP** | [garageband-mcp](https://github.com/garageband-mcp) | |
| **Farseer** | [farseer-video](https://github.com/farseer-video) | |

### How a change ships

```text
Issue → signed pull request → checks → artifact pinned by digest
      → GitOps CLI → bounded server-side apply → readback
```

Git holds intent and evidence. Kubernetes holds runtime state. Nothing reaches
the cluster without a reviewed commit and an immutable artifact.

<!-- repositories -->
