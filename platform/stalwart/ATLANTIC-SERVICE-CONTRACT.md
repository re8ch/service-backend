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

The application root `clusters/re8ch-atlantic/mail-system/` is part of the
Atlantic kustomization. Only `.github/workflows/atlantic-reconcile.yml` writes
these resources with field manager `atlantic-reconcile`. Changes on main and
the daily drift run share one cluster-specific OIDC identity. Dispatch
`mail_preflight=true` for an inventory check and server dry-run without writes.

The application includes the Stalwart and identity StatefulSets, Webmail,
their ConfigMaps and Services, and the recurring TLS and identity reload task.
Network suppliers own transport. Agent integrations consume the published
service. Historical supplier field names may remain visible in managedFields.
Keep the old mail-only RoleBindings unbound, including the legacy migration
stage. Never replay an old trust Job or bootstrap the former supplier writers.

To recover access, bootstrap `clusters/re8ch-atlantic/mail-bootstrap-rbac.yaml`
through the Atlantic administrator, independently of application reconciliation.
Verify the OIDC group and named get/patch access before resuming. Keep storage
retained. Resolve any SSA conflict against verified live ownership and roll
back through a reviewed application revision. Preserve legacy volumes until
their consumers and retention requirements are accounted for.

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
