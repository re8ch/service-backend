# CompoCV promotion projection review

Inactive. No chart references this RBAC review input and the provider has no activation window by default. No grant, robot creation, new instance, Secret seed or rollout is included.

The proposed consumer is the existing Unix socket exchange provider. Harbor robots have project-wide rights. Only a separately approved, dedicated and expiring robot may back this slot. The broker must run a reviewed image with the exact processor repository restriction before exposure. The previously signed bootstrap image does not include this change.

## Owner checks before any activation

1. Require a Ready, currently verified machine instance named `compocv-processor-promotion` in `compocv-default` for the CompoCV Harbor project. This is a prerequisite, not a claim that it exists. Admission permits one active registry instance per tenant and project. If a different instance occupies the project, stop. Do not replace it or reuse its credentials.
2. Require an independently pre-created Opaque slot at `tenant-infrastructure/registry-promotion-binding`. The exact labels use prefix `credentials.re8ch.com/` with provider=harbor, tenant=compocv, project=compocv, type=robot, plan=build-push, repository=processor-compocv-api and instance-uid equal to the reviewed instance UID. Require the sole non-sensitive marker `pending` with string value `1`. The atomic patch rejects any populated or repurposed slot.
3. Review the patch-only Role and RoleBinding separately. Kubernetes RBAC limits the object and verb, not individual fields. Keep the binding absent until an owner-controlled, time-bounded change window is in place. Revoke it after projection or any ambiguous result. The application window alone cannot revoke RBAC.
4. The proposed provider deployment accepts only an owner-reviewed JSON `COMPOCV_PROMOTION_WINDOW` containing instanceUID, sourceUID, sourceVersion, targetUID, targetVersion, issuedAt and expiresAt. Versions are resourceVersion strings and timestamps are integer Unix seconds at most 600 seconds apart. No paths, tenant IDs or credential values are supplied. Pin the existing broker source and target metadata. Reconciliation performs no extra source or target GET. It only projects after the existing robot scope, expiry and login checks. On an uncertain result, stop for independent metadata readback. A new process cannot replay a committed write against the old resourceVersion.
5. Verify the projection using the existing metadata-only native bootstrap guard. Projection does not authorize publication. Provider rotation or suspension requires revoking the old Harbor robot, removing the approval and re-establishing the slot under a new review. The provider process loads projected material at startup, so rotation also needs its controlled restart.

Review this change before signing any updated image or private installation profile. No shared Harbor traffic path is changed.
