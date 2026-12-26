## Owner approval model (all agents)

- The owner supervises after the fact and approves only in words. Never ask
  the owner to click Approve, Review deployments, Merge or Save, or to edit
  local settings files. A one-line verbal OK in the conversation is enough.
- Agent pull requests: once every check is green, the enterprise
  agent-merge-broker approves and merges with the Delivery App. Trigger it
  after CI turns green:
  `gh api -X POST repos/re8ch/service-backend/actions/workflows/agent-merge-broker.yml/dispatches -f ref=main`.
- Deployment Environments carry no human reviewer
  (`re8ch/service-backend` `operations/github-environment-gates/policy.json`);
  release workflows gate on their own validation, compile-sign and CI jobs.
- Nodes: use the Re8ch SSH Broker. Clusters: use the Re8ch Kubernetes tools and
  each cluster's own GitOps reconcile. Use the owner's computer or browser only
  when these cannot reach the target, and name the capability to add.
- A gate that still needs a person: automate it with an enterprise GitHub App
  and pin the mechanism in GitOps. If only the owner can do it (passkey,
  platform guardrail), state the gap and its permanent fix once.
- Ask first, in one line, only for irreversible or destructive steps: deleting
  production data or resources, force-pushing a default branch, revoking
  credentials, deleting customer-facing DNS.
- Safety comes from CI and pre-release verification: attach test or
  validation evidence to every change.

## Pull request context (all agents)

- Start every change from an Issue in the repository that changes. Give it a
  native Issue Type and `Parent Issue: owner/repository#N` or
  `Parent Issue: none`.
- Put the Issue in the repository's approved organization Project and set
  Status, Lifecycle, Work Type, Context Status, Start Date and a Target or
  Completed Date. The Project is declared in `governance/context.json`,
  `.github/context.json`, the pull request template or AGENTS.md.
- Name the branch with the Issue number. Open the pull request with
  `Closes #N` first and fill every heading of the repository's template.
- Reference other repositories and organizations as `owner/repository#N` or a
  full URL. Link upstream, downstream and runtime evidence in both directions.
- Work claimed from a Discussion task pool keeps its task ID in the Issue and
  pull request and links back to the source Discussion.
- If the session cannot write organization Projects, still create the Issue
  and closing reference, say in the pull request which Project step is
  missing, and report it. Never open a pull request without a closing Issue.

## RE8CH AI tool publication

- Public domain/path routing reaches independently owned services. PG Identity
  authenticates callers; the existing PostgreSQL Catalog owns service/tool
  registration, immutable revisions, audiences, bindings and discovery.
- Resolve missing tools through their owning service and Catalog publication.
  Do not add, publish or restore shared tenant-api/tenant-mcp, or start the same
  huge binary under a new name, to fix discovery or onboard another tool.
- Existing native/static adapters are migration debt. Preserve tool names,
  authorization and availability while moving their navigation/publication into
  the same database model. Protected management tools require a protected
  registration path; ordinary tenant submission must not publish or override
  them. Names such as platform_*, identity or OAuth do not justify permanent
  shared-process exceptions. Do not create a second active Catalog authority.
- A registered row or opaque binding format is not proof of callable authority.
  Verify the exact endpoint, active revision/audience, Ready binding and real
  caller delegation before invoking. Missing resolvers fail closed.
- Cutover includes route, metadata/callback, writer and accepted-state handoff.
  Prove real-consumer calls, denial and reconnection; keep independent-service
  failure isolated. A Ready Pod, HTTP 200 or passing CI does not complete it.

## Content design standards

- Wiki pages, Discussions and product websites follow the design standards in
  `re8ch/service-backend` `operations/github-presence/design/docs/` (copied to
  every organization's `.github` repository under `docs/design/`). Inside each
  design language, show as much as it can express: Wiki pages use GitHub-native
  Mermaid, tables, alerts, maths and `<details>`; Discussions use the category
  forms; websites ship English and Simplified Chinese, light and dark themes,
  and complete machine-readable metadata.

## Claims of a fix (trial, remove after 2027-01-08)

- When you tell someone that a production service is fixed or recovered, also
  leave one record, so that Siren can watch the service for a day and note
  whether the statement held. Do it once, right after you say it. It changes
  nothing else, and nobody is notified.
- Use `tenant_kubernetes_apply` with `apply: true` and namespace
  `re8ch-siren-trial`:

  ```json
  {"apiVersion": "v1", "kind": "ConfigMap",
   "metadata": {"name": "claim-<short-unique-name>", "labels": {"siren-claim": "1"}},
   "data": {"service": "tools", "by": "<your agent name>", "says": "<one sentence>",
            "acted": "<ISO time of your change, if you made one>"}}
  ```

- Services measured now: `tools`, `siren`, `oncall`, `ledger`, `auth`,
  `among-clusters-hub`, `among-clusters-credential-broker`,
  `re8ch-catalog-runtime`, `re8ch-cloud-platform`, `tenant-api`,
  `tenant-control-controller`. For any other service, write its own name; the
  record then counts as "could not be checked".
- Never put secrets, personal data or raw logs in it. If you have no cluster
  tools, or the call fails, skip it and carry on.
