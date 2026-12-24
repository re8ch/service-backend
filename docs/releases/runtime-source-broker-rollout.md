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
6. Hand over the worker. First prove no legacy build, grant or cleanup is in
   flight, and fence new source grants in `credential-broker`. Then set the
   worker's `SOURCE_CREDENTIAL_NAMESPACE` and `SOURCE_CREDENTIAL_REVOKE_URL`
   together. The URL is
   `http://runtime-source-broker.tenant-infrastructure.svc.cluster.local:19451/internal/source-credentials/revoke`.
7. Publish the route and the Catalog entry, with its caller added to the broker's
   NetworkPolicy. Then prove one real preview, issue, build and revoke.

Steps 1 to 3 use the native owner flow in `fixed-native-initial-establishment.md`:
publish with `execute=false`, then plan, review and apply. Steps 6 and 7 need their
own reviewed changes, which are not part of the first delivery.

Until step 6 the worker keeps using `credential-broker` and the existing cleanup
address, so builds behave as they do today. Until step 7 no user can reach the
broker.

## Rollback

| After step | Rollback | Effect on current builds |
| --- | --- | --- |
| 1 to 3 | Leave the unused objects in place, or remove them in a reviewed change | None |
| 4 to 5 | Scale the broker to zero in its exact release | None, nothing calls it |
| 6 | Drain broker grants first, then restore both worker values together | A build in flight during the switch fails and must be retried |
| 7 | Withdraw the Catalog entry and route, then roll back step 6 | New source builds stop until the entry returns |

Never delete the custody namespace while it holds an active or quarantined grant:
the Secret can be the only copy of a token that still has to be revoked. Token
expiry is not proof of revocation.
