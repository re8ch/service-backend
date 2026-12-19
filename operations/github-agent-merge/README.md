# Agent merge broker

Agent threads (Claude, Codex) open pull requests with the owner's identity, and
GitHub never lets an author approve their own PR. Every `pillars-infra` ruleset
already requires zero human approvals, so the real gap was that nothing merged
a green PR. This workflow closes it with the existing Enterprise Delivery App.

Every five minutes, from `main` only, it mints a one-hour
`re8ch-enterprise-delivery` installation token for each allowlisted
organization (every re8ch enterprise organization).

The Delivery App deliberately has no administration permission. A separate
Governance App installation token is narrowed to `administration:read` for the
ruleset/classic review-policy checks. The policy client only permits GET on
those two policy endpoints. It cannot publish checks, approve or merge; those
writes retain the Delivery identity. Missing/unreadable policy fails closed.
Selected PRs that are skipped include their reason in the run log.
For a PR authored by Delivery (such as managed-rule distribution), the broker
omits the self-review GitHub forbids. It can still merge only after the same
zero-human-review policy, verified commits and exact-head checks pass.
An individual PR API failure does not starve later PRs. The run still fails and
reports its partial merge count, so partial progress is never reported as a
fully successful organization sweep.

For each open PR, the broker:

- selects it when the head branch starts with `claude/` or `codex/` and the PR
  was opened after the rollout cutoff, or when it carries the `automerge` label;
  `hold` or `do-not-merge` always skips it;
- requires a same-repository, non-draft PR to the default branch, authored by
  `Woomou`, with only verified commits and no outstanding change request;
- skips the PR when the default branch requires any human approval (ruleset
  or classic protection), or when that requirement cannot be read, so the App
  approval never stands in for a required human review;
- waits until every GitHub Actions check suite on the exact head SHA completed
  and every check run and commit status passed (success, neutral or skipped);
- publishes an `agent-merge-broker` check, posts an App approval pinned to that
  SHA, then squash-merges with `sha` pinned. A branch that is behind a strict
  base is updated first and merged on a later cycle.

GitHub evaluates the rulesets atomically at merge time, so the broker cannot
bypass required checks, signatures or conversation resolution. Merges made by
an App token still trigger `push` workflows on the default branch (unlike
`GITHUB_TOKEN`). The workflow never checks out or runs PR content.

The Delivery App is installed on all repositories of every enterprise
organization (`operations/github-enterprise-apps`). A new organization is
enrolled by adding it to `ALLOWED_ORGS` and the workflow matrix.

Controls (repository variables): `AGENT_MERGE_BROKER_ENABLED=false` stops the
job; `AGENT_MERGE_BROKER_DRY_RUN=true` logs decisions without writing.

## Agent guidance

The broker checks the complete pull request file list before approving a merge.
Remove obsolete automatic instructions. Only a regular root `AGENTS.md`
containing the fixed project links accepted by `project_links` may be added or
edited. The broker reads the tree and blob at the candidate commit without
executing its contents. Unchanged files are outside this check. Direct writes,
manual merges and repositories outside the broker require separate native
GitHub protections.

The two 8i plugin packages may update their listed client aliases only to an
identical copy of the root navigation blob. Adding new aliases is blocked.
