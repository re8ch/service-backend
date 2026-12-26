# Tenant model gateway activation

## Authority and native capability

The authenticated session selects the active organization. A current Ready
`ai.model-gateway.v1` service instance supplies a tenant-bound credential reference
and approved model names. Each name must occur on exactly one current binding.
Overlaps disappear from discovery and chat rejects them before resolving any key.
Other models on the same bindings remain available. Stale generations and other
organizations do not participate.

Discovery intersects each binding's unique names with the native `/v1/models`
response for **that key**, then sorts the combined names. Chat selects only the
binding for the exact requested name. LiteLLM enforces key validity, model
permissions, rate limits and budget on the request. An error never triggers a
retry using another tenant key.

The current gateway declaration uses native virtual keys and database-backed policy. UI Dex SSO and outbound MCP OAuth passthrough do not enable incoming GoTrue JWT inference authentication. LiteLLM documents [native virtual keys](https://docs.litellm.ai/docs/proxy/virtual_keys) and [Enterprise JWT authentication](https://docs.litellm.ai/docs/proxy/token_auth); verify the installed immutable image supports any policy setting before activation.

## Activation

Provision a dedicated virtual key through the approved provider and custody
path. Review the effective model allowlist, tenant grant, credential reference
and expiry. Ensure no previously configured binding claims the same alias.
The tenant control service supplies instance metadata. The broker resolves
key material server-side. Never pass provider credentials in tool arguments.
Use the fixed HTTPS endpoint or the internal cluster service.

## MCP research calls

First call the catalog with the authenticated session. The JSON below is the MCP `tools/call` request body; authentication belongs to the existing connector transport, never in tool arguments:

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"model_gateway_catalog","arguments":{}}}
```

Choose an actual returned model alias, then call chat. Replace `returned-model-alias` with that alias. This example contains only a synthetic interface description:

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"model_gateway_chat","arguments":{"model":"returned-model-alias","messages":[{"role":"user","content":"研究记录 CASE-SYNTH-001 / RUN-SYNTH-001。以下是虚构界面，不是真实用户观察：页面显示当前组织、切换按钮和保存结果。请以首次使用者任务视角列出可能误解、失败恢复问题及待验证用例。输出保留这两个记录ID，明确标为模拟假设，不声称点击过界面。"}],"max_output_tokens":1200}}}
```

The adapter limits requests to 1–16 text messages (at least one user message), 32,768 total message bytes, one non-streaming completion, and at most 2,048 output tokens (default 1,200). Its HTTP call has a 45-second timeout, a 256 KiB response limit and no automatic retry or redirect. LiteLLM's own configured provider retries remain separate; a timeout is not proof that the upstream generated no usage. There is no browser/tool execution in this MCP chat entry point.

The caller must retain case/run IDs alongside the returned result, model and usage, even if generated prose omits or alters the IDs. Store redacted findings in the [Identity UX research Project](https://github.com/orgs/re8ch/projects/3), linked to [research PR #44](https://github.com/re8ch/identity-gitops/pull/44). Do not submit production personal data or credentials as research context.

The original identity research HTTP runner is a separate client path with its own configuration and result records. These MCP tools offer a bounded alternate inference entry point; they do not automatically run that script, migrate its credentials, or attach evidence to its output. A text completion is a synthetic walkthrough, not a browser interaction or a successful usability test. UI operations, when available, need separate recorded tool actions and observations.

## Optional Catalog OpenAPI

Publish [the OpenAPI 3.1 document](model-gateway.openapi.json) under the
`re8ch` organization with audience `https://api.re8ch.com`. Approve and
install only the operations required by the consuming organization. The
projection must contain exactly one active operation per operation ID.

| Method and path | Operation | Scope |
| --- | --- | --- |
| GET /self-service/models | model_gateway_catalog | model:read |
| POST /self-service/models/chat | model_gateway_chat | model:chat |

Send the UserHub bearer session and select membership with `X-RE8CH-Tenant`.
The implementation checks active Catalog installation and requests a
downscoped invocation token before local dispatch. Keeping dispatch local
preserves the verified member role. The same tenant grant, model allowlist,
custody lookup and LiteLLM virtual-key/team quota apply to both transports.
A failed chat may already have consumed quota. Do not retry automatically.

Publishing, installing and routing these endpoints are separate operations.
Removing the installation disables this optional surface. The existing
tenant MCP tools retain their current authorization path.
