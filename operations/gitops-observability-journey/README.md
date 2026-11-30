# Observability GitOps runtime journey

This is the first real runtime consumer of the zero-knowledge GitOps contract.
The reviewed profile binds `observability-grafana-recovery/sandbox` to the
autonomous `observability-metering` authority, the exact `re8ch` cluster and
the Grafana namespace. It does not copy the external domain's release contract
into this repository.

The observer never writes GitHub, Kubernetes, Grafana or a database. The
provided GitOps client must have already created a forward operation and a
rollback operation through the protected Cloud SSA path. The observer waits
for ordered `accepted`, `applied` and `healthy` states, requires a
cluster-originated target/digest-bound receipt, then calls the tenant MCP
`service_instance_list` read operation. Exactly one tenant-owned Ready
`observability.grafana.v1` instance must exist. The same functional probe is
repeated after rollback.

Run on an approved runner with short-lived tenant credentials supplied by the
secret system, never command-line arguments:

```sh
TENANT_ACCESS_TOKEN=... TENANT_REF=... \
  python operations/gitops-observability-journey/journey.py \
    --gitops-bin /approved/gitops \
    --operation op_forward --digest sha256:... \
    --rollback-operation op_rollback \
    --previous-healthy-digest sha256:... \
    --evidence "$RUNNER_TEMP/observability-journey.json"
```

The evidence is deliberately redacted: it contains operation IDs, digests,
cluster/binding identity, timestamps, phases and the tenant-owned resource
reference, but no token, credential, Kubernetes object dump or Grafana data.
An Actions success without both the cluster receipt and tenant probe is a
failed journey.

The current production prerequisites are tracked separately: #3616 supplies
real apply/status/rollback and #3617 supplies outbound receipt transport. A
missing unique Ready tenant Grafana instance is a runtime failure, not a skip;
#3241 tracks the retained tenant-facing Grafana work.
