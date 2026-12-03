# Agent Town GitHub identity bridge

Agent Town uses Apps owned by the `re8ch` Enterprise Account. Enterprise
ownership is the registration and policy boundary; repository writes still use
selected organization/repository installations because GitHub enterprise
installations neither replace repository installation tokens nor deliver
repository webhooks.

## Native Issue activation

1. Install `re8ch-enterprise-collaboration` and
   `re8ch-enterprise-delivery` on the selected repository.
2. Provision `RE8CH_ENTERPRISE_COLLABORATION_APP_ID` as a repository variable
   and `RE8CH_ENTERPRISE_COLLABORATION_APP_PRIVATE_KEY` as a write-only
   repository secret through the approved credential broker. Never copy a
   cluster Secret into GitHub or logs; rotate a separate App key when custody
   boundaries require it.
3. The external planner, or the bounded Agent Town controller, mints a Delivery
   App installation token and calls the Actions workflow-dispatch endpoint for
   `agent-town-issue-materialize.yml`.
4. The workflow mints a repository-scoped Collaboration App token and creates
   the idempotent Issue through the native REST API. The visible author is
   `re8ch-enterprise-collaboration[bot]`; `agent_ref` identifies the Centurion.
5. Read back the Issue author, immutable task marker and workflow run before
   treating materialization as complete.

The organization installation owns the HMAC-SHA256 webhook for `issues`,
`pull_request`, `discussion`, `discussion_comment` and `project_v2_item` events
at `https://agent.re8ch.com/hooks/github`. The enterprise installation webhook
remains disabled because GitHub does not deliver events for that installation
type.

Avatar assets are versioned beside the App registration declarations. Uploading
an avatar is an explicit Enterprise App Settings operation; GitHub does not
publish an avatar-write REST or GraphQL operation.
