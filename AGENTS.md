# RE8CH Service Backend Agent MEMORY

This repository is the GitHub-first collaboration and desired-state control
plane for catalogs, locked revisions, GitOps declarations, infrastructure
inventory, PluginDefinitions and Agent context. Kubernetes is runtime authority;
GitHub Actions and the bounded cloud SSA executor own delivery execution.
The bounded cloud SSA executor writes accepted legacy domains. Network product
objects marked `infra.pillars.io/installation` or managed by `pillars-installer`
are reconciled exclusively by network-gitops through the reviewed native product
adapter; backend SSA/native mutation fallback is forbidden. Application-owned
network objects and unmigrated legacy accepted inventory retain their existing
writer. Permissions do not override object ownership.

## Start work

1. Run `python operations/workspace-controller/workspace.py doctor`.
2. Treat `/Volumes/A1/service-backend` as the read-only `github/main` anchor.
3. Read `operations/workspace-controller/GITOPS-WORKTREE-POLICY.md`.
4. Create one task worktree from current `github/main` for one Issue and concern.
5. Load module context with `workspace context --module <id>` or its `MEMORY.md`.
6. Preserve credentials in approved secret systems and non-secret intent in Git.

Macmini handles `/Volumes/A1` host-bound work. R640 worktrees use the catalog
lock SHA. GitHub-hosted Enterprise runners are the preferred CI/build workers.

## Rich-context delivery

```text
Project → parent Issue → Issue → branch/worktree → commits → PR
        → checks → runtime evidence → Project status
```

- Put every Issue in the relevant Project; use `Others` for unresolved ownership.
- Give each Project item type, lifecycle, status, start date and completion or
  target date. Use parent/sub-issue relationships and Milestones for phases.
- Name branches for the Issue outcome and keep one concern per worktree.
- Make signed commits small, coherent and traceable to the Issue.
- Close the Issue from the PR and update Project status from verified outcomes.
- Build an artifact once for each source revision and build configuration, then
  reuse its immutable digest through verification and delivery.
- Run each CI test class once per revision; a changed revision starts a new run.

Use `.github/PROJECT_CONTEXT_TEMPLATE.md` for Project structure and views.

## Code and documentation

- Prefer the smallest implementation that uses existing GitHub and platform
  primitives.
- Keep comments for non-obvious invariants, safety boundaries and external
  contracts. Let names, types and tests explain ordinary control flow.
- Remove obsolete code, duplicate adapters, stale examples and commentary when
  changing their owning path.
- Put Kubernetes output, incident timelines, experiments, migration stories and
  user-facing examples in Issues, Discussions, Wiki or observability systems.
- Keep root documentation as a short map to authoritative contracts and runbooks.
- Record the native-capability gap in the Issue before adding a controller,
  planner, polling loop or credential synchronizer.

## GitHub and runtime authority

GitHub Rulesets, Custom Properties, Environments, Secrets, Variables, Webhooks,
Checks, Issues, Projects and pull requests provide repository governance and
delivery coordination. GitHub Apps are automation identities; `gh` is an
execution client. Apply reviewed declarations, read back effective state and
record the result in the Issue.

The Re8ch plugin is the tenant self-service entry. Resolve the active tenant,
discover its current capability schema and use the exact published operation.
`admin` and `re8ch` are separate organizations with separate membership,
credentials, grants and ownership.

Product source stays in its own repository. This repository stores reviewed
references and platform contracts. Generated module MEMORY supplements the
product repository's root instructions.

Public domain/path routing reaches independently owned services. PG Identity
authenticates callers; PostgreSQL Catalog registers and publishes service
interfaces. A missing tool descriptor, Catalog revision or service binding is
not authorization to publish or restore the legacy shared tenant-api/tenant-mcp.
Resolve the independent service owner and publication gap first. Existing shared
producer paths describe compatibility custody, not the target architecture.
Canonical migration requires real-consumer authentication and explicit
route/writer/accepted-state handoff; preserve active sessions during that work.

## Critical infrastructure context

- `operations/delivery/authority.yaml` defines repository delivery
  authority. GitHub Actions and bounded cloud SSA are the default platform write
  path; product-owned network resources delegate to the pinned native network
  product. The network repository retains accepted legacy networking execution.
- `operations/network/manifests/network/public-mesh/inventory.json` defines the
  R640 public-delivery authority. Resolve its authenticated topology through
  `contracts/network-topology/README.md` for network work.
- Runtime health combines GitHub checks with actual runtime evidence.

## Multi-cluster federation invariant

`operations/network/docs/multicluster-federation-contract.md` is the single
normative contract. Qualify federation as cluster control, public service,
private AmongCluster service or application federation; never infer success in
one plane from another. Cloud SSA writes directly to the named cluster through
its cluster-specific API. PublicEdge is the default cross-cluster service path;
AmongCluster is only a bounded private service path and never a Kubernetes
control proxy. `Grant Active` is authorization intent, never completion
evidence; exact target/RBAC, transport/session and real-consumer functional
probes are all required before declaring recovery.

## Agent presence (all runtimes)

Before editing any shared resource (Issue, pull request, branch, path or
cluster object), follow the
[agent presence protocol](https://github.com/re8ch/service-backend/blob/main/contracts/agent-presence/README.md):
list active `agent-claim` Issues on `re8ch/service-backend`, do not touch
anything another agent holds, claim what you will touch with a TTL, heartbeat
before every push or apply, and release with the outcome when done. This holds
for Claude, ChatGPT/Codex, Cursor, Gemini and in-cluster agents alike. With a
shell and token use
`python3 operations/agent-presence/presence.py` from `re8ch/service-backend`;
with GitHub tools only, use the Issue procedure in the protocol.
