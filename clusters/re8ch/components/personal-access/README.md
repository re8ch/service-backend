# Personal public access edge

`access re8ch com` exposes the existing Mihomos Cluster to devices that are not
members of ZeroTier/NetBird. RouterOS remains a public L4 entry point only:

- TCP/443 is forwarded to the Cilium Gateway VIP `10.251.0.4`; TLS SNI selects
  Auto, US California, Malaysia Kuala Lumpur, or the GoTrue subscription portal.
- UDP/443 is forwarded to `10.251.0.11`; Hysteria2 uses one multi-endpoint
  service because UDP cannot be shared using TLS SNI.
- The regional Mihomo listeners hand traffic to the node-local smart-egress
  SOCKS service at `identity-egress.egress-fabric.svc.cluster.local:17893`.
- Subscription URLs and proxy credentials are unique per device. Revocation or
  rotation updates the runtime Secret and rolls both regional Deployments.

Publication and runtime data are deliberately independent. A catalog entry has
a public protocol, hostname, port, SNI and display name, plus a separate runtime
Service, listener, region, health and qualification result. The Store never
publishes an internal Service address, and the controller never derives a
listener from client-facing values.

## Membership and control plane

The subscription Store signs users in through Supabase GoTrue OAuth. Browser
authorization starts at `https://auth.re8ch.com/auth/v1/oauth/authorize` and
continues through the User Hub on the same host. The token issuer remains
`https://db-rw.re8ch.com/auth/v1`, while the Store exchanges codes and validates
users through the main-cluster `supabase-identity-auth` Service. This keeps an
authenticated SubAccess session independent of PublicEdge candidate selection
and the Atlantic cluster. The exact registered callback is
`https://sub.access.re8ch.com/oauth/callback`. The Store validates its OAuth
bearer token against GoTrue `/user` on every private request. The
private, otherwise empty `re8ch/access-edge-members` GitHub repository is
the membership authority. Accepted collaborators with `read`, `triage` or
`write` may use Access Edge; `maintain` and `admin` may also open `/admin`.
Pending invitations are not members. `Woomou` is canonicalized to `hliu74` so
the existing devices and administrator role retain one account. The Store
matches GoTrue's linked GitHub provider ID with the collaborator ID in the
membership cache. Emails and display names cannot claim a member account.
Device records and subscription tokens keep their existing `hliu74` subject.

The GitHub App must be installed only on that repository and granted only
Repository metadata read access. Install its generated values without printing
or committing them:

```sh
GITHUB_APP_ID=... \
GITHUB_INSTALLATION_ID=... \
GITHUB_PRIVATE_KEY_FILE=/secure/path/app.pem \
  clusters/re8ch/components/personal-access/install-github-app-secret.sh
```

`access-controller` refreshes collaborators every 60 seconds using ETags. It
uses the last successful snapshot during an outage, revokes removed members'
devices and runtime users, and fails closed everywhere after the snapshot is 24
hours old. Runtime membership, device and usage ConfigMaps use Kubernetes
`resourceVersion` CAS.

The Store exposes these authenticated interfaces:

- `/s/{token}`: compatible base64 node subscription.
- `/s/{token}/v2box.txt`: V2Box-compatible base64 node subscription, exposed
  through a `v2box://install-sub` one-click import URL in the device portal.
- `/s/{token}/mihomo.yaml`: complete Mihomo configuration.
- `/s/{token}/shadowrocket.conf`: complete Shadowrocket configuration with
  device-scoped AnyTLS/Hysteria2 nodes, policy groups, routing rules and DNS.
- `/r/{token}/current/{ruleset}`: authorized, ETag-enabled current rule file.
- `/api/me`, `/api/status`, `/api/admin/users`: account, health and admin state.

Device telemetry reads the loopback-only Mihomo controller and aggregates
`inboundUser` upload/download bytes, connection count and last-seen time. It
stores device IDs only—never queried or visited domains. The 300 GB allowance
is a monthly soft reminder and does not enforce billing or throttling.

For Shadowrocket on macOS, import the generated `shadowrocket.conf` from
**Config → + → Download from URL**, then select **Use Config**. Update it from
the Config page. Do not add the `.conf` URL as a Home-page node subscription:
that path expects a node list and reports `Cannot fetch subscribe servers` for
a complete Shadowrocket configuration. The URL-scheme one-click action remains
an iPhone/iPad convenience.

## Rules and DNS

The daily rule synchronizer obtains Mihomo MRS artifacts from MetaCubeX and
Shadowrocket-native lists from blackmatrix7. Each atomic version records its
source URL, SHA-256 and size metric. Empty data and changes larger than 25%
against the previous version are rejected; seven valid versions are retained.

Mihomo uses fake-IP DNS. CN/private and domestic Apple/Microsoft answers use
AliDNS and DNSPod, while overseas DoH travels through the proxy. Direct and
proxy-server resolvers stay domestic to avoid recursive node lookup. The rules
run private direct, domestic direct, overseas service groups, CN domain/IP
direct and finally `MATCH,PROXY`; IP providers use `no-resolve`.

Critical mainland cloud consoles use explicit high-priority direct rules and
domestic DNS policy in addition to the synchronized community lists. This
currently covers Tencent Cloud/Qcloud, Alibaba Cloud and Huawei Cloud domains,
so an incomplete upstream list cannot silently send those consoles through an
overseas proxy.

Access DNS is internal only at `10.251.0.12`: two MosDNS replicas provide split
resolution and a recoverable AdGuard Home instance supplies conservative
filtering plus a 24-hour query UI. TCP/UDP 53 is admitted only from the RouterOS
LAN and approved cluster network. The AdGuard UI is protected by Dex at
`dns.access.re8ch.com`; no public DNS listener is created. Advanced Fabric DNS and
NodeLocal DNS are unchanged.

## Bootstrap

For a fresh data-plane install, generate runtime secrets after the GitHub pull
request is merged and before submitting the accepted Cloud SSA operation:

```sh
clusters/re8ch/components/personal-access/bootstrap-runtime-secrets.sh
```

The script generates values in a temporary directory with mode `0700`, does
not print them, and never writes them into Git. The historical Dex client
registration script is retained only for rollback and the separate DNS admin
login; do not run it for the subscription Store cutover.

After Access DNS is healthy, RouterOS may use `10.251.0.12` as its primary DNS
and domestic resolvers as fallback. RouterOS administration is allowed only by
SSH to `192.168.88.1`; do not enable or use a public management address.

## Qualification and publication

The production names publish RouterOS `223.159.210.222` with TTL 60. Keep a
regional node in the subscription only after it sustains at least 100 Mbps in a
four-stream qualification test. The Kuala Lumpur listener remains an
unpublished candidate because it did not meet that gate.

The release checks are:

1. The published AnyTLS SNI presents a valid certificate and its regional node
   sustains at least 100 Mbps.
2. UDP/443 completes a Hysteria2 transfer through `10.251.0.11`.
3. `sub.access.re8ch.com` completes GoTrue OAuth login through the
   `auth.re8ch.com` User Hub and creates, imports, rotates and
   revokes a one-click Shadowrocket configuration through
   `shadowrocket://config/add?url=...`, containing both nodes and routing rules;
   creates a V2Box subscription through `v2box://install-sub?url=...&name=...`;
   and keeps the legacy node-only subscription compatible.
4. Existing HTTPS listeners sharing TCP/443 remain healthy.
5. Membership removal is reflected within five minutes, stale authorization
   fails closed at 24 hours, and cross-account device operations return 404.
6. Domestic lookups return domestic CDN answers, overseas lookups use proxy
   DoH, and TCP/UDP 53 remains unreachable from the public Internet.

The old public edge remains the rollback target until a full observation window
completes.

## Rollback

Point RouterOS back to its previous domestic DNS, disable only the two RouterOS
DNAT rules tagged `re8ch-personal-access`. Restore the previous Store app and
client registration through a reviewed GitOps change if login is affected.
For rule rollback, atomically repoint the
`/rules/current` symlink to one of the retained versions. The shared RouterOS
TCP/443 listener and other Gateway hostnames must not be removed.
