# Agent merge broker

Agent threads (Claude, Codex) open pull requests with the owner's identity, and
GitHub never lets an author approve their own PR. Every `pillars-infra` ruleset
already requires zero human approvals, so the real gap was that nothing merged
a green PR. This workflow closes it with the existing Enterprise Delivery App.

Every five minutes, from `main` only, it mints a one-hour
`re8ch-enterprise-delivery` installation token for each allowlisted
organization (currently `pillars-infra`) and, for each open PR:

- selects it when the head branch starts with `claude/` or `codex/` and the PR
  was opened after the rollout cutoff, or when it carries the `automerge` label;
  `hold` or `do-not-merge` always skips it;
- requires a same-repository, non-draft PR to the default branch, authored by
  `Woomou`, with only verified commits and no outstanding change request;
- waits until every GitHub Actions check suite on the exact head SHA completed
  and every check run and commit status passed (success, neutral or skipped);
- publishes an `agent-merge-broker` check, posts an App approval pinned to that
  SHA, then squash-merges with `sha` pinned. A branch that is behind a strict
  base is updated first and merged on a later cycle.

GitHub evaluates the rulesets atomically at merge time, so the broker cannot
bypass required checks, signatures or conversation resolution. Merges made by
an App token still trigger `push` workflows on the default branch (unlike
`GITHUB_TOKEN`). The workflow never checks out or runs PR content.

The App only sees repositories in its installation. Add a repository to the
`re8ch-enterprise-delivery` installation on the organization to enrol it.

Controls (repository variables): `AGENT_MERGE_BROKER_ENABLED=false` stops the
job; `AGENT_MERGE_BROKER_DRY_RUN=true` logs decisions without writing.
