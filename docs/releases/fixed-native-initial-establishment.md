# Fixed native first installation

The `initial-journal-install`, `initial-projection-consumer`, and `initial-projection-controller` profiles fill the initial-object gap in #3712. They use the existing signed root artifact publisher and bounded SSA Executor. They do not install the complete platform-root trust seed or grant the root OIDC identity workload/PVC creation. Normal root profiles remain existing-only. The native initializer runs once under the explicitly reviewed owner identity, then returns authority to the existing main/sandbox publishers.

After this change is merged, dispatch `platform-root-bootstrap.yml` on main for each selected initial profile with `execute=false`. The protected workflow signs the exact fixed inventory and publishes its immutable digest. Initial profiles cannot enter the workflow's root execution job. Record the successful publisher run ID and merged source SHA.

Through the existing organization-owned audited SSH broker, select the approved main-cluster target. Stage a clean checkout at that exact merged source SHA using the existing reviewed source transport. The target needs Python with repository dependencies, gitops, cosign and kubectl. No credential, API URL, manifest path, role rules or command can be supplied to the initializer. It uses only the node-owned opaque kubeconfig reference and rejects a different native owner credential or cluster Service UID.

Before planning, the owner must establish and record a maintenance/ownership window covering the exact inventory and all competing writers. The required `audit://` reference records that reviewed window; the script does not claim that a string proves other writers are paused. Its local lock serializes these initial profiles only. Do not activate the cluster-wide shared writer Lease until all overlapping native writers have adopted the reviewed protocol.

Invoke through the broker as an argv array, with the exact values recorded above:

```
python3 operations/releases/platform_root_initial.py plan --profile initial-journal-install --digest sha256:<immutable-publisher-digest> --revision <merged-40-character-sha> --publisher-run <successful-run-id> --approval-ref issue://re8ch/service-backend/4140 --ownership-ref audit://<reviewed-window-reference>
```

Review the returned target identity, exact inventory, contract digest and planHash. Invoke the identical command with `apply` and `--plan-hash <reviewed-hash>`. The initializer pulls only the fixed repository at that immutable digest, verifies the workflow signature/source SHA, validates exact merged-source bytes, performs SSA server dry-run, and invokes the same bounded Executor. It retains a durable in-flight marker on partial/unknown outcomes: do not retry those blindly. An accepted installation replay requires schema-valid exact artifact/target state and fresh object readback and performs no object writes. It may replay an apply-only envelope without a healthyDigest, and always reports runtimeHealthVerified=false and consumerVerified=false. A changed accepted digest requires the steady-state writer.

The receipt proves fixed desired fields and accepted-state persistence, not application health or consumer acceptance. Continue the existing signed main release, then the real journal/API/consumer checks. The sandbox reader cannot read Secrets. PVC deletion is never authorized. Retain the broker operation ID, reviewed planHash and receipt with the ownership-return record.

The controller profile establishes only the exact `api-conformance-code-c7m4gf45g6` ConfigMap, the exact `apiconformanceruns.conformance.re8ch.com` CRD schema, and the existing `agent-runtime-domain-api-conformance-system` Role with its exact reviewed code-name access. Its code and CRD bytes are checked against the existing service-backend main snapshot; the Role is the reviewed owning 8iops/agent-gitops #627 (Issue #626), revision `835e389aa0d6084bea9d5022a3d45076947ad8ab`, domain-access output. The profile does not deploy the controller or become its recurring writer. Follow with the owning repository's existing signed static-release contract to update the existing controller Deployment.
