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
