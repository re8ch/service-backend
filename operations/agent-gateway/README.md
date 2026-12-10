# Agent gateway

One file, `identities.yaml`, says who may make the enterprise Apps act and how
far. Authentication is always a token; emails are display labels only.

- **Gateway** (`.github/workflows/agent-gateway.yml`, `gateway.py`): the caller
  dispatches the workflow with its own GitHub token, so GitHub authenticates it
  as `github.actor`. The gateway resolves that login to a group and applies the
  group's merge policy, minting a Delivery App token scoped to the one target
  repository inside the job.
  - `owner` (`direct`): merges now unless a check already failed; may merge
    branches that require human review. GitHub rulesets still apply.
  - `internal-agent` (`when-green`): merges only when every check on the exact
    head SHA passed; never where human review is required.
  - `external-agent` (`never`, also the default for unlisted callers): refused.
- **Merge broker** (`operations/github-agent-merge`): the scheduled sweep
  resolves the PR author the same way; `never` groups are rejected.

Every gateway run writes a JSON audit record (caller, identity, email, group,
repository, PR, SHA, outcome) to its log and job summary.

Call it (needs the caller's own token with access to dispatch workflows here):

```sh
gh api -X POST repos/re8ch/service-backend/actions/workflows/agent-gateway.yml/dispatches \
  -f ref=main -f inputs[action]=merge -f inputs[repository]=OWNER/REPO \
  -f inputs[pull_request]=N -f inputs[head_sha]=SHA
```

## Gateway service (OIDC callers)

`server.py` serves the same policy over HTTP for callers that have no GitHub
account of their own (agents):

```
POST /v1/merge   Authorization: Bearer <Dex ID token, aud re8ch-agent-gateway>
{"repository": "owner/name", "pull_request": 12, "head_sha": "<40 hex>"}
```

- `oidc.py` verifies RS256 signature (Dex JWKS from discovery), issuer,
  audience, expiry and subject. Nothing else is trusted.
- The verified `(iss, sub)` must be bound to an identity under `oidc:` in
  `identities.yaml`; unbound tokens are refused before any App token exists.
- Per request the service mints a Delivery App installation token limited to
  the one repository and to contents/pull_requests/checks, runs the same
  `gateway.merge` policy, and never returns the token.
- 200 merged, 202 waiting for checks, 401 bad token, 403 not allowed,
  409 refused by policy or GitHub. One JSON audit line per request on stdout.

Environment: `GATEWAY_APP_ID`, `GATEWAY_APP_KEY_FILE`, optional
`GATEWAY_OIDC_ISSUER` (default `https://dex.re8ch.com`),
`GATEWAY_OIDC_AUDIENCE` (default `re8ch-agent-gateway`), `PORT`.
Agents obtain tokens from Dex as their own client (machine authentication /
token exchange), registered with that audience.
