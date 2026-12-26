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

## Agents without a GitHub account

There is no HTTP gateway service. Agents act through their own GitHub Apps
(8iops/agent-gitops `product/github_apps/catalog.json`, authenticated by PG
Identity workload tokens); those App bots are listed under `app_families` in
`identities.yaml`.
