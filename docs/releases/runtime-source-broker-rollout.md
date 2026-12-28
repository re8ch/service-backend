# Runtime source broker rollout

This establishes the independent source-authorization service of #4694. It does
not publish, restart or reconfigure the shared tenant-api. Merging the profiles
or the exact release changes nothing live; every numbered step below needs the
owner's approval first.

## What the service does and does not solve

The broker issues a short-lived `contents:read` grant for one repository and one
revision, used by the build worker. Its repository list becomes a value in an
agent-gitops release, so a new repository no longer waits for tenant-api.

The signed image still accepts only a `re8ch` admin and that fixed list. Tenants
choosing their own repositories need a later broker release that proves the
tenant controls the repository. An installed GitHub App alone is not that proof:
it would let one tenant build another tenant's private repository.

## Order

1. `initial-source-custody-space`: creates only the restricted
   `runtime-source-custody` namespace.
2. `initial-source-custody-access`: the broker may create, get, list and patch
   Secrets in that namespace; the build worker may only get them. The profile
   reads back step 1 before each write.
3. `initial-source-broker-access`: lets the Agent release identity manage the
   four objects named `runtime-source-broker`, and lets the broker call
   TokenReview.
4. Publish `agent-runtime-exact-runtime-source-broker` in agent-gitops. Accept it
   only when `/readyz` succeeds, which proves the PostgreSQL ledger works.
5. The owner supplies the `github-source-app` Secret (`app-id`, `private-key`) in
   `tenant-infrastructure` if it is absent, for an App with `contents:read` only,
   installed on the listed repositories. Restart the broker so it reads it. Agents
   never read or copy the values.
6. Open the entry, before the worker depends on it. Extend the exact release Role
   with the broker's own HTTPRoute, DNS Ingress and gateway CiliumNetworkPolicy,
   then publish `/mcp` and its OAuth metadata path on
   `source-broker.tools.re8ch.com`. Never route `/internal/`. As a `re8ch` admin,
   preview, issue and revoke one grant for each listed repository, and confirm an
   unlisted one is refused. The worker cannot read these grants yet.
7. Hand over the worker (siren-observer/observability-gitops#435). First prove no
   build, cleanup or active grant is in flight. Then release
   `SOURCE_CREDENTIAL_NAMESPACE` and `SOURCE_CREDENTIAL_REVOKE_URL` together. The
   URL is
   `http://runtime-source-broker.tenant-infrastructure.svc.cluster.local:19451/internal/source-credentials/revoke`.
   Prove one private-source build ends with its grant revoked.
8. Publish the Catalog entry, so users find the new tool instead of the old one.
   Do this once tenants can use it: today every caller except a `re8ch` admin is
   refused.

Steps 1 to 3 use the native owner flow in `fixed-native-initial-establishment.md`:
publish with `execute=false`, then plan, review and apply. The Role change in step 6
uses the same flow. Steps 6 to 8 need their own reviewed changes, which are not part
of the first delivery.

## Status

Steps 1 to 7 were completed on 2026-12-25. Step 8 is open.

- The entry is `https://source-broker.tools.re8ch.com/mcp`. New names under
  `service.re8ch.com` do not resolve, because that zone is delegated.
- A `re8ch` admin issued and revoked one grant for each listed repository. An
  unlisted repository was refused.
- The worker handover ran in siren-observer/observability-gitops run 51777827328,
  with no build, cleanup or active grant in flight. The old worker stopped at
  11:29:30 UTC and the new one started at 11:30:15 UTC.
- Build `op_a405b21fd9c244fab20e04d15143c720` used a grant for the private
  repository `re8ch/mobile-device-remote-operations`. It ended `Ready`, and the
  worker's cleanup revoked the grant on its first attempt.

Revocation is proven by the broker's own receipts. Nobody replayed a revoked token
against GitHub, because agents never read the values.

## Impact of the handover

- Before step 7 the worker keeps using `credential-broker` and the existing cleanup
  address, so builds behave as they do today.
- Step 7 restarts the shared worker (`Recreate`). Every tenant's builds pause until
  it is ready, and a build in flight fails and must be retried.
- The old `runtime_source_credential` tool stays in the frozen tenant-api and can
  still write to `credential-broker`. After step 7 the worker cannot read such a
  grant, so its build is refused. The new broker does not revoke it either: revoke
  it with the old tool.
- Harbor push credentials stay in `credential-broker` and do not change.

## Rollback

| After step | Rollback | Effect on current builds |
| --- | --- | --- |
| 1 to 3 | Leave the unused objects in place, or remove them in a reviewed change | None |
| 4 to 5 | Scale the broker to zero in its exact release | None, nothing calls it |
| 6 | Revoke the test grants, then withdraw the route | None, the worker does not use it |
| 7 | Stop new grants and revoke the active ones, then restore both worker values together | The worker restarts again; a build in flight must be retried |
| 8 | Withdraw the Catalog entry, then roll back step 7 | Private-source builds return to the old tool and its shorter repository list |

Never delete the custody namespace while it holds an active or quarantined grant:
the Secret can be the only copy of a token that still has to be revoked. Token
expiry is not proof of revocation.
