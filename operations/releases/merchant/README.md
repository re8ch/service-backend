# Merchant workspaces

[Operator guide](https://github.com/re8ch/service-backend/wiki/Merchant-Workspaces) · [MCP reference](https://github.com/8iops/agent-gitops/wiki/Merchant-MCP) · [Rollout discussion](https://github.com/re8ch/service-backend/discussions/6027)

The [Portal](https://re8ch-merchant-portal.apps.re8ch.com/) handles interactive Chromium sessions. An authorized PG Identity client connects to the same origin at `/mcp`. Check `tools/list` on that connection before using the tools. Catalog publication and discovery in a particular client require separate evidence.

- Discover account IDs with `merchant_list`. Use `merchant_batch_status` for an authorized group or `merchant_observe` for one active page. A batch reports one row per workspace, even if the browser has multiple tabs.
- `merchant_home` and `merchant_open` navigate the active tab to a fixed destination. Recheck the resulting page after redirects. [destinations.json](destinations.json) defines the available routes.
- The operator takes control in the Portal for login and challenges. Explicitly return control to the Agent when done. The [controller gate](profile.mjs) starts paused after a restart. A skipped account may also be busy.

## Delivery and acceptance

[desktop.py](desktop.py) binds each persistent workspace to its own profile claim. Budget one Pod and claim per account plus capacity for the Portal and relay. Verify storage health before rolling out the next group.

[relay.py](relay.py) renders the internal Service and relay Deployment. Match the browser account and listener to the [social policy](../platform-root-seed/merchant-relay.yaml), [Metricool A policy](../platform-root-seed/merchant-metricool.yaml) and the [relay implementation](https://github.com/8iops/agent-gitops/tree/main/runtime/merchant-relay). Only configured social and Metricool A slots use this path. Keep direct access to debugging and desktop ports private.

Use reviewed delivery and read back the live workload. Check an allowed destination and a denied destination from the actual consumer, then verify Chromium rendering, operator handoff and an authenticated MCP call. A successful CONNECT response alone cannot establish any of those outcomes.

## Selkies desktop

The optional `selkies` argument to `desktop.render` requires a verified
`ghcr.io/8iops/merchant-selkies` digest. Keep the pinned browser image as
the profile initializer. Budget one extra CPU and 1 GiB of memory per
workspace at the limit. Use Recreate with one writer per account.
The first XFCE session starts with an empty `selkies` directory on the
account volume. Omitting the argument returns to the previous `headed`
profile. Never copy a live browser profile between the two directories.

Use the existing PG Identity portal and controller for operator handoff.
Only loopback RFB and CDP may reach the controller. Keep the native
Selkies listener private. Test the portal and native streaming separately.
Before using a real account, verify sandboxing, protected credential
storage, the per-account network policy and a signed-in Agent call.

## Agent 001 network gate

[pilot_network.py](pilot_network.py) only renders desired Cilium policies for review. Its default retains the offline Catalog seed. No workflow enables the pilot. The policy constrains access to a proxy. Google destination enforcement belongs to the proxy.

Before activation, require all of the following.

- Verify exclusive issuer control of the two launcher labels, the relay selector and Service endpoints. Check effective Cilium policies for additive grants. Reject overlapping permissions or missing label propagation.
- Use `relay.render(image, chrome_pilot=True)` only after verifying the approved relay digest supports `MERCHANT_CHROME_PILOT=agent001`. Verify the listener and ClusterIP port 18086 enforce an exact Google HTTPS CONNECT allowlist. Test denied destinations including private addresses, unrelated sites and the existing platform proxy ports.
- Bind the reviewed policy UID and exact rules in the Catalog executor, including rollback support. Require one pod masquerade NIC and no secondary networks. Prepare guest DHCP, cluster DNS and Chrome proxy settings. Keep the NIC detached during policy delivery.
- Render with explicit `enable=True` from the unmodified seed. Use reviewed bounded SSA to install relay ingress first, then replace the isolation object's `spec` with `specs` under its existing owner. Stop on ownership drift, stale fields or failed policy validation. Verify namespace ingress denial, denial for unmatched launchers, exact relay DNS and port, and denied direct egress before enabling the guest. Repeat with the real guest before sign-in.

To roll back, halt the pilot, detach the NIC and restore the reviewed offline isolation via `rollback`. Verify deny-all in both directions and restore the offline executor contract before retiring the dedicated ingress policy and relay port. Preserve the disk.

### Catalog migration contract

Only the registered service `re8ch/merchant/desktop-a` accepts `network_attach` and `network_detach` on the private desktop operation. Observe the VM UID, halt the VM and wait for `Stopped`. Supply the observed UID with either action. Both operations preserve the disk and leave the VM halted. Attachment requires the immutable binding, bound disk, exact reviewed desktop policy and a valid Cilium condition. Online starts revalidate those inputs. The compiled [policy snapshot](../../../platform/apps/tenant-mcp/desktop_pilot_policy.json) must match the rendered desktop rules. Separate delivery evidence must cover the relay, other effective network policies and actual traffic.

A successful mutation returns `networkMode` set to `google-relay` or `offline`. If a write has an uncertain outcome, keep the VM halted and repeat the same action with the observed UID. Detachment accepts only a recognized template and remains possible if the relay or policy becomes unavailable. Restore offline isolation before restarting the offline VM.

Both stopped migration actions install one virtual USB tablet named `pointer` for absolute pointer input. To upgrade a legacy disconnected pilot without enabling network access, use `network_detach` while stopped. Expect `offline`, no network or interfaces and exactly one tablet. Repeat the operation to confirm idempotence. Start under the offline policy and verify the VMI device and real Safari clicks before proceeding. Unknown input devices block migration.

## Private Codex owner prerequisites

The [offline renderer](codex_owner.py) targets only the proposed
`re8ch/merchant/codex-owner` in the dedicated `re8ch-merchant-owner` namespace.
It emits a closed Pillars policy, an unprivileged service account and a new
single-writer RBD claim. Reuse the [Centurion private home storage pattern](https://github.com/8iops/agent-gitops/blob/main/runtime/agent-town/native/render.py)
with a fresh 5 GiB `rbd-r640` volume for Codex only. Browser account profiles
remain on CephFS. Never reuse a Centurion grant, identity, volume or session.
Never apply the namespace-wide deny to a shared
namespace. No workload, route or credential is delivered by this renderer.

Before delivery, verify the Catalog service owner and Ready namespace through
`check_scope`, deny untrusted pod creation and service-account impersonation,
and confirm CSI support for ReadWriteOncePod plus actual exclusive mounting.
Keep the claim private and verify encryption, retention and recovery. The
[client](https://github.com/8iops/agent-gitops/pull/1875) requires a reviewed
signed image, a private unlocked Secret Service, a dedicated owner home and
owner-only stdio transport. Catalog's HTTP workload contract cannot provide
these bindings. Do not expose the raw App Server or OAuth callback as HTTP.

Only after reviewing the private transport, selectively render
`enable_identity=True` and verify effective policy, including additive tenant
grants. Test exact DNS and HTTPS with SNI for PG Identity, its hosted consent page
at `auth.re8ch.com` and Merchant Portal
and denial of unrelated destinations. Use the native PG Identity login.
Optional external sign-in providers remain out of scope. The R640 PublicEdge exception permits only the Portal SNI on node TCP 443.
Verify denial of other hostnames, ports and traffic without SNI. Stop if
other public endpoints resolve to node addresses. Model inference requires its
own reviewed binding. Before accepting delivery, require a real owner OAuth
round trip, tool discovery, a permitted Stagehand observation and a restart
test. For rollback stop the private workload, restore the closed policy,
revoke the owner connection and retain the private claim.

[Catalog's owner profile](https://github.com/biziops/catalog/pull/177)
requires an additional explicit `enable_console=True` alongside
`enable_identity=True` for interactive login. Review and apply both policy
directions before starting the dedicated workload. Permit TCP 5900 from
the existing merchant Portal service account only. Require encryption in
transit, owner session enforcement and negative tests from other pods before
turning on [the Portal entry](https://github.com/8iops/agent-gitops/pull/1884).
Keep 17747 and App Server private. Disable the Portal entry first on rollback,
restore the closed policy and remove the dedicated Portal egress policy.

## Existing account Chrome upgrades

[Render](chrome_upgrade.py) one live re8ch A Deployment at a time.
Never supply the Meta pilot. Metricool requires explicit `allow_metricool=True`
because it switches from the Selkies session to the standard Chrome desktop.
Its source is `selkies`. The other sixteen sources are `headed`.

Check free space for a complete second profile and verify the corresponding
`<deployment>-chrome-keyring` Secret exists before scheduling. Do not log or
export its contents. Keep the original profile and its backup. Require a
single writer, stopped automation and no other Pod mounting that claim.
Recreate serializes the old and new replicas of this Deployment only.
The initializer copies to a temporary directory on the same claim, then
renames to `chrome-v1`. Later starts reuse that directory. Never use a
pre-existing directory of unknown origin. The Secret mounts only in Chrome.

Verify the Portal, CDP observation, proxy and profile persistence separately.
Existing Chromium cookies may need reauthentication. Roll back with the
previously reviewed source Deployment while preserving the clone and its keyring.
