# Reference host binding for 8i

The product producer is `8iops/agent-gitops`; this repository is the reference
host consumer. `producer-lock.json` binds the exact source revision and SHA-256
of its contract, schema and validation kernel. Update these together through a
reviewed PR. Imports are local and hash-checked before execution.

This is a contract-only interface. The reference binding is synthetic and
disabled. It neither installs a CRD/controller nor changes
`operations/delivery/authority.yaml`, current release profiles or live writers.

## Host responsibilities

- Supply cluster identity and reviewed namespace bindings, not just an API hostname.
- Resolve OIDC, credential references, persistent storage, cluster DNS, routing
  and execution trust. Other domain GitOps repositories remain providers behind
  these capabilities; the product must not own their implementations.
- Bootstrap namespaces, shared CRDs, RBAC and data allocations under exact host
  authorization; product runtime cannot acquire cluster-admin through a module.
- Lock the product artifact, configuration and target-specific render separately.
  A configuration change produces new rendered provenance, not reuse of an old
  signed manifest digest under a new target.
- Key accepted state by module, immutable cluster identity and installation ID.
- Register APIs, routes and grants only after product readiness and a real user task.
- Revoke integrations before uninstall and retain data/shared bootstrap by default.

## Shared control-plane boundary

The host keeps tenant/admin APIs, tenant control/provider controllers, database
provider authority, identity and credential custody, networking, storage and
observability. Product integration uses versioned APIs or capability bindings.

Before transferring existing shared objects, review individual spec fields,
container ownership and data lifecycles. Split a product gateway from shared
host pods where independent versioning is required. Multiple field managers
cannot be resolved by copying a whole Deployment or trusting one release label.

The product owns module application intent and MCP custom-resource intent.
ToolHive owns generated child workloads. The host must reject direct replay of
those children and runtime writes to host/bootstrap/retained-data resources.

## Execution contract and qualification

The host adapter must implement verified Kubernetes SSA and exact write-set
authorization. The current bounded cloud SSA executor remains the reference
host's only delivery writer. A compatible independent host may implement the
same reviewed contract without depending on a particular cluster URL.

```console
python operations/product-modules/validate_8i.py
python operations/product-modules/validate_8i.py --verify-upstream
```

The first command checks the offline digest-locked pair. The second verifies all
three public producer files against the immutable source revision as well.

A future activated binding needs a portable renderer, resolved capability
compatibility, reviewed field handoff, exact delivery authorization and actual
fresh-install/upgrade/uninstall/user-task evidence on an independent compatible
cluster. This phase does not make or qualify that deployment.
