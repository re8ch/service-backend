# Registry promotion activation

This directory is deliberately outside reconciliation. It creates no grants. Use approved GitHub main and the bounded cloud SSA executor only. Keep one active policy and provider binding per instance. Do not mix products in the same approval. Release acceptance requires digest readback and separate workload evidence.

## Verification

Run `PROMOTION_TEST_NGINX="$(command -v nginx)" python3 -m pytest -q tests/test_registry_promotion_broker.py` with nginx installed. The integration test uses loopback, a temporary Unix socket, a synthetic identity and a synthetic Harbor exchange. Without that variable, it runs the HTTP and socket path only.

## Owner prerequisites

1. Verify the pinned tenant provider image contains both entry points and their Python dependencies. Confirm the namespace's established image pull binding and RBD class. Require an existing read-only Runtime Registry projection named `registry-promotion-binding` in `tenant-infrastructure`, delivered by the provider owner. Only the socket provider mounts it. Do not copy credentials from a tenant or use a shared robot.
2. Supply `registry-promotion-policy/policy.json` as an independently reviewed ConfigMap with the repository, workflow path, exact protected main workflowSha and production environment required by `server.load_policy`. Recreate the pod on policy or provider rotation. Reuse the persistent claim to retain replay protection.
3. Keep `registry-promotion-approval/approval.json` absent until a specific run is approved. Only the approval owner may project this ConfigMap. Follow [the one-run contract](../../../contracts/releases/registry-promotion-session.yaml) with an exact workflow ref, actor ID, run ID, attempt, binding, source digest, target repository, idempotency key and expiry. No repository wildcard, tenant switch or self-issued approval. Projection changes must be visible before exchange.

## Delivery order

1. Review a separate bounded SSA plan for `service.yaml` only. Require the private Service to have ready endpoints, and verify the NetworkPolicy is effective. Confirm policy and provider ownership before routing traffic.
2. The [Harbor proxy](../../../clusters/re8ch/components/harbor/harbor-registry-app.yaml) uses Recreate. Schedule a reviewed release window. Validate the existing HTTPS server includes `conf.d/harbor.https.*.conf` and resolves the Service name. Require nginx configuration validation in that context. Reject creation of a new proxy or takeover of existing fields. Review `proxy.yaml` as a separate additive SSA fragment for the existing proxy plus its new route ConfigMap. The TLS passthrough and remaining registry paths stay unchanged.
3. Verify the public health endpoint returns JSON, normal Harbor pull still works and an unauthenticated plan is refused. The [CompoCV dispatch](../../../.github/workflows/compocv-processor-promotion.yml) accepts `run_id`, `digest` and `publish=false`. It verifies the signed archive, endpoint and target binding without exchanging a token. For other products use the same [client](../../releases/registry_promotion_client.py) from a separately reviewed protected workflow with fixed source and destination. Publication requires a new exact approval and independent digest verification.
4. To roll back, revoke the approval and retire active grants. Remove only the added mount and volume through the original field manager, verify Harbor availability and then retire the route ConfigMap and backend. Never delete the Service before reverting the nginx mount. Preserve the replay database.

## Private installation profile

Publish only the five private objects and their receipt from a reviewed main revision.

```sh
gh workflow run platform-root-bootstrap.yml -R re8ch/service-backend --ref main \
  -f profile=initial-registry-promotion -f execute=false
```

Follow the [fixed native initializer](../../../docs/releases/fixed-native-initial-establishment.md) for the audited owner plan with `issue://re8ch/service-backend/6191`. The profile refuses existing objects, force or adoption. The signed inventory contains only the NetworkPolicy, PVC, internal Service, Deployment and empty delivery-state ConfigMap. It excludes Harbor, access grants, Secrets, RBAC and external routes.

The initial consumer is CompoCV. The provider owner must attest the dedicated binding using the following `credentials.re8ch.com/` metadata labels. The initializer reads only PartialObjectMetadata. It cannot mint, copy, or update this binding.

| Label | Required value |
| --- | --- |
| provider | harbor |
| tenant | compocv |
| project | compocv |
| type | robot |
| plan | build-push |
| repository | processor-compocv-api |

The policy owner binds `re8ch/service-backend`, `.github/workflows/compocv-processor-promotion.yml`, the exact 40-character publisher source revision and `production`. The approval ConfigMap must be absent during initialization. The owner plan binds provider and policy UIDs and resource versions and rechecks them under the executor lock. Future product bindings need independent review. An initial owner plan cannot authorize any transfer.

After the receipt job verifies the signature and attests completion, it checks the publisher revision against signed, protected main. Its seven-day `registry-promotion-policy-<publisher-run>-<receipt-attempt>` artifact is a review input for the policy owner. It contains only the fixed policy ConfigMap. It carries no transfer approval or robot credential. If main advances before activation, publish the same content-addressed profile at the new revision and review the replacement policy. Verify the protected main SHA again before use.
