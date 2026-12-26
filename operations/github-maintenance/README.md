# GitHub-native maintenance

The `re8ch-gitops-maintenance` GitHub App owns issue, Project, reporting, and
protected merge execution. It does not decide what should merge. For this
single-maintainer organization, a manual workflow dispatch by `Woomou` is the
human authorization; the App is the separately attributable minimal executor.

To authorize one exact revision after reviewing it:

```console
gh workflow run github-bot-merge.yml --ref main \
  -f pull_request=1234 \
  -f head_sha=<exact-40-character-head-sha>
```

The workflow runs only from `main`, rejects other actors, forks, drafts,
unverified commits, untrusted authors, stale head SHAs, and outstanding change
requests. The final merge request includes the authorized SHA. GitHub's active
`main` ruleset remains authoritative for required checks, strict up-to-date
status, resolved conversations, signatures, linear history, and allowed merge
methods. The App is not a ruleset bypass actor.

The `gitops-merge` Environment is restricted to `main`. Its job uses the
repository's Maintenance App ID and private-key secret to request a short-lived
installation token with only `contents:write` and `pull_requests:write`. The
default workflow token remains read-only.

## GitOps reconcile records

Routine evidence and actionable work use different GitHub objects:

| Outcome | Record |
| --- | --- |
| Every reconcile | Append a deduplicated entry to the monthly `GitOps Reconcile Journal` page in that GitOps source repository's Wiki. |
| Failed, degraded or unknown reconcile | In addition to the Wiki entry, create or update one source-specific Tracking Issue in `service-backend`, then add that Issue to `RE8CH GitOps Maintenance`. |
| Recovered reconcile | Append the Wiki entry and close the open source-specific Tracking Issue. |

`gitops-reconcile-recording.json` is the reviewable routing and source inventory.

The Project therefore contains Issue-backed incidents only. It does not contain
routine observations, reconcile receipts, summary draft items or product ideas.
The Issue is the work record; the Project item is only its operational portfolio
view. Agent code fixes continue through pull requests. Product ideas begin as
Draft Issues and become Issues only when formally accepted for development.

The Maintenance App uses two short-lived installation tokens. A source token has
Actions read and Contents write access for that repository's Wiki. The central recording token is restricted to
`re8ch/service-backend` with Contents and Issues write plus organization Projects
write. Wiki Git authentication uses a credential helper so the token is not put
in a remote URL or command argument.

## Runtime health evidence

The existing observation workflow polls the registered source workflows every 15 minutes.
Pillars Network, 8i and biziops are display-only providers. Their current source
repositories and migration aliases are in the routing policy and are excluded
from receipt execution and customer incident updates; their workflow badges remain independently visible.
It reads completed main-branch runs and their release artifacts, including scheduled
runs without a webhook delivery. A successful Action with degraded release results
is Degraded; absent or malformed readback is Unknown. Failed Actions remain Failed,
even if one artifact is healthy. Rollback is not target-release recovery. This uses
the existing Maintenance App and Projects without another controller or event relay.

The Admin API credential kubeconfig is runtime credential material. Its in-cluster
server must use `https://kubernetes.default.svc:443`; provisioners must not pin it
to a node that can leave the control plane. Credentials and CA remain in the
existing Secret; no credential values belong in Git or operation evidence.

## 8iops product navigation

The existing GitOps context intake schedule also checks every 8iops repository,
including product-prd, product-assets, archived repositories and closed Issues.
The navigation job uses two existing identities. Maintenance requests Contents
write, Issues write and organization Projects write for native repository linking
and classification; a live Contents-read-only probe was rejected by GitHub.
The code has no repository-content mutation operation. A separate Governance token
requests Administration write only for restoring the Projects setting.
Both installation scopes must cover all current and future 8iops repositories;
no App permission definition is expanded. The existing fleet intake is unchanged.
The installation preflight requires all-repository coverage so future repositories
cannot be silently excluded. The token is short-lived and bounded to 8iops;
The role-specific tokens are never interchangeable; content and Project linking
use Maintenance, while repository settings writes use Governance.

The reconciler adds a repository default (Product Development for PRD/Assets,
Others elsewhere) only when an Issue has no visible Project, preserves
existing classification, links each same-owner Project to the relevant repository,
and reads back every change.
Post-write reads retry for at most 23 seconds to tolerate GitHub replication lag;
mutations are not repeated, and persistent inconsistency still fails. It never changes visibility, invites collaborators,
unarchives repositories or writes README content. Cross-owner Projects require a
reviewed README link; missing links and inaccessible connections fail the check.
Product identity, rationale, roadmap, ledger and the accumulated asset register
are checked from their owning private repositories.

The schedule is every 15 minutes, not a synchronous webhook guarantee; Actions
schedules may be delayed. Run the existing workflow manually for immediate
readback. GitHub has no organization-wide Projects event trigger for Actions.
Do not claim a 15-minute SLA.

Only counts and verdicts leave this job; private product content and detailed
repository/Issue mappings are not uploaded to public Actions artifacts. A change
to main is not runtime acceptance: dispatch the workflow and verify the
installation preflight, reconciliation and post-write evidence.

Policy: `8iops-product-navigation.json`.
