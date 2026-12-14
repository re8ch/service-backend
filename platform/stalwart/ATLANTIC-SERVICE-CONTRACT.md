# Atlantic mail service

Mail is an Atlantic-owned service. `re8ch-atlantic` is its sole serving,
storage and operational authority. Mail availability, recovery and delivery
must not depend on RE8CH main-cluster workloads, compatibility Endpoints or
AmongCluster control transport. Other clusters and tools are ordinary clients.

## Ownership and delivery

Atlantic owns the mail application, mailbox data, queue, account/domain policy,
Webmail, application TLS and recovery. Network suppliers own their network
products; consuming their ingress or CNI does not transfer mail ownership.
Retained identity integrations are explicit dependencies to inventory and
verify, not permission to broaden this mail recovery into a platform project.

The target application desired-state root is
`clusters/re8ch-atlantic/mail-system/`, delivered by the Atlantic-specific
GitHub Actions identity through reviewed bounded SSA. Do not add it to the
RE8CH main reconcile or reuse a supplier's application writer in parallel.
This root is a handoff target, not a claim that the application is already
declared or delivered there.

Until each handoff is accepted, preserve the existing writer and immutable
accepted artifact:

| Existing custody | Handoff boundary |
| --- | --- |
| `pillars-infra/network-gitops`, `networking-native-atlantic-mail-system` | Mail StatefulSets, Webmail, application ConfigMaps and Services move to Atlantic application custody. Network product objects remain with their supplier. |
| `8iops/agent-gitops`, `contracts/mail-handover.json` | Frozen Atlantic mail stage and token/TLS trust objects move individually; client adapters remain clients. |
| Main-cluster mail declarations and legacy volumes | Inventory consumers and retained data first; retire compatibility serving only after Atlantic consumer acceptance. Never infer absence or authorize deletion from this contract. |

For each object, record source/target identity, cluster, UID, field ownership,
accepted artifact and rollback in the tracking Issue. Review exact RBAC and
server preflight, suspend/release the old writer without pruning data, adopt
with the target writer, read back and verify consumers before enabling ongoing
reconciliation. Never allow two active writers or force ownership without an
exact reviewed transition. Keep storage retained throughout the handoff.

## Acceptance

Verify independently: direct Atlantic API and exact RBAC; application readiness,
storage and populated backends; external SMTP greeting, 587 STARTTLS, 465/993
TLS and expected certificates; Webmail/JMAP authentication and mailbox reads;
external inbound, outbound and reply delivery with accepted/stored/read
evidence. Identify each vantage point and distinguish provider port restrictions
from server failures. A self-send or successful SSA is not external delivery.

Keep runtime output, incident timelines and migration state in
[the Atlantic mail consolidation Issue](https://github.com/re8ch/service-backend/issues/4669).
The older [Re8ch Org service proposal](RE8CH-ORG-SERVICE-CONTRACT.md) is historical
consumer context and supplies no additional objectives for this service.

## Staged application bundle

The child kustomization in `clusters/re8ch-atlantic/mail-system` is deliberately
outside the active root until #4669 handoff acceptance. Source revisions are
recorded in #4924. Do not replay the one-time trust Job or migration marker.
The reviewed bootstrap writer must provision `mail-bootstrap-rbac.yaml`
separately. The Atlantic reconciler cannot grant itself mail access.

Before activation, use the Atlantic delivery identity to read live UIDs and
managers and run a server-side dry-run of the child kustomization. Compare to accepted source
artifacts, including the existing mail storage mounts and trust settings.
After the old writers are fenced without pruning, add `mail-system` to the
Atlantic root in a reviewed activation PR. A conflict or missing object blocks
adoption. Verify mail delivery before releasing the frozen source contracts.
