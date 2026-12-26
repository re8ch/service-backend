# Agent rendering environment

Issue [#3933](https://github.com/re8ch/service-backend/issues/3933) restores the
AMD ROCm ComfyUI runtime as reviewed GitOps state. Studio Toolkit remains the
deterministic Blender/FFmpeg and editable-project service; this component adds
bounded generative image jobs for agents.

The ComfyUI process and gateway share one Pod. This is intentional: the AMD WSL
node currently cannot reliably traverse its own Pod overlay through a ClusterIP,
while localhost is part of the same application failure domain. The gateway is
the supported Agent API. The raw ComfyUI service is cluster-internal and must not
be exposed through PublicEdge.

The GPU container retains the existing ROCm WSL compatibility boundary:
`amd.com/gpu`, `/opt/rocm`, `libdxcore.so`, the model workspace hostPath and an
unconfined privileged context. The gateway is non-root-compatible in behavior,
read-only, capability-free and has no Kubernetes credential. Replacing this GPU
boundary requires a tested ROCm WSL device runtime; declaring it removed before
that test would make the workload appear hardened but unusable.

## Agent API

- `GET /healthz`: gateway process health only.
- `GET /readyz`: verifies the local ComfyUI runtime.
- `GET /v1/capabilities`: versioned operations, limits, device and workflow facts.
- `POST /v1/jobs`: bounded text-to-image job submission.
- `GET /v1/jobs/{id}`: native ComfyUI history.
- `GET /v1/artifacts?...`: bounded output retrieval.

`three-render-two-v1` defines the Blender beauty, line-art, depth, normal and
object-ID pass contract. Its current status is `control-input-contract`: do not
claim ControlNet execution until the pinned control models and a real composed
job have passed acceptance.

## Cutover and acceptance

The release is a reviewed takeover of five historical kubectl-managed objects.
Use the `main-operations-ui-comfy-agent` ReleaseContract with
`reviewed_takeover=true`; do not mutate the objects directly.

After Cloud SSA read-back:

1. Confirm the `comfyui-amd` Pod exposes one GPU and both containers are Ready.
2. Read `/v1/capabilities` from a real Agent consumer path.
3. Submit a 512x512, low-step, fixed-seed job and download its output.
4. Record image dimensions, digest, job ID and device facts in the Issue.
5. Re-run Studio Toolkit Blender/FFmpeg acceptance.
6. Only after an observation window, disable the duplicate host-level gateway
   and ComfyUI services; keep their workspace until rollback is no longer needed.
