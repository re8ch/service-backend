# Invocation image pull projection

This contract restores only the native invocation credential rotator's access
to its approved `image/re8ch-ai-operations` image. It does not grant tenant
robots access to another project or inject credentials into arbitrary namespaces.

The bounded executor applies `resources.yaml` for get/patch of only the exact
managed Billing output by the existing credential-owner ServiceAccount.
Separately render `project.py --seed-broker` and `project.py --seed-target`.
The first is metadata-only; the second emits only the fixed typed output and
public empty auth configuration. Neither contains usable credentials. Create
these exact objects only when absent, using server dry run and create-only
semantics; stop on AlreadyExists instead of replacing an existing object.
Never reapply an empty target over a producer-owned credential.

No portable Secret document or Secret data is committed. The public empty
`auths` configuration exists only at the bounded executor to satisfy Kubernetes
dockerconfig key validation without granting Secret creation to the producer.

Execute `project.py` only inside the existing tenant-provider-reconciler owner
runtime. Its native Harbor SDK obtains the already-authorized administrator
credential internally. First call with a unique `--idempotency-key`; review the
exact project, finite30-day pull-only permission, source/output identities and
returned plan hash. Apply with the same key and `--plan-hash` plus `--apply`.
Source and target resourceVersions provide CAS. A reserved but incomplete
native creation is recovery-required; do not automatically create another robot.
If canonical material was persisted but projection failed, replay the same
operation to finish the exact output. A failed canonical persistence disables
the newly created robot. Existing valid canonical credentials are reused.

Only the canonical opaque reference and metadata leave the owner. Passwords
and dockerconfig bodies pass directly between the native provider and the two
approved Secret objects; never export them, include them in args/env/logs, or
copy a legacy Secret. Native readback checks exact robot ownership, image
project, repository list/pull only, finite expiry and live authentication, then
compares the projection internally. Read back only managed labels, type and
resourceVersion outside the producer.

Bind `supabase-billing/tenant-invocation-credential-rotator` to the projected
`tenant-invocation-harbor-pull` via imagePullSecrets and recreate only its
pending bootstrap Job with IfNotPresent. Do not modify kubelet verification,
image-pull records, controller image, mail service or existing Agent VMs. After
the native Job completes, restart only tenant-control-controller to consume
its generated invocation-authority environment and signing volume, then test
Agent-owned mail through normal downscoped invocation issuance.

The native credential rotator additionally needs `apiserver-egress.yaml` under
Billing's existing default deny. The namespaced Cilium selector matches only
its exact ServiceAccount. Its sole destination is the native kube-apiserver
entity on TCP443/6443 for service and backend transport; no literal network,
other ServiceAccount, namespace-wide rule or general Internet permission is
introduced. Apply only this reviewed policy, then retry the native producer.
