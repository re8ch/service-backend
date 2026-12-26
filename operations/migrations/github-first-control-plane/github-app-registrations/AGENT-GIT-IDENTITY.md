# Enterprise GitHub App and Agent commit identity

Git has four independent identity planes. The commit `author` and `committer`
are arbitrary signed metadata; the push actor is the credential that updates a
ref; the pull-request actor is the API credential that creates the PR; and a
GitHub App bot account is a fixed identity derived from one App registration.
An OAuth or Stalwart email address does not create, link, or license a GitHub
user.

The default Agent Town chain therefore uses one Enterprise-owned Delivery App
installation for repository push/API and preserves each Agent identity in the
commit plus a signed DSSE envelope:

```text
Agent Directory -> Ready Stalwart mailbox readback -> task worktree git config
  -> commit + workload-signed identity envelope
  -> Delivery App installation token push/PR
  -> Re8ch Agent Commit Identity Check
```

This adds no machine user and consumes no Enterprise user seat. GitHub may show
the shared `re8ch-enterprise-delivery[bot]` actor for the push or PR while the
commit displays an unlinked Agent name and Stalwart address. That separation is
intentional. A GitHub “Verified” badge is not claimed unless GitHub can verify
the signature against a supported account/key binding; the required identity
proof is the workload-signed envelope and Check.

One App per Agent is reserved for the case where a unique GitHub bot slug and
avatar is a hard UI requirement. It still consumes no user seat, but multiplies
registration, key custody, installation, permissions, branding, rotation and
audit work. GitHub App slugs cannot be changed dynamically for each commit.

Mailbox addresses are deliberately not guessed or committed here. The runtime
must resolve the exact Ready provider instance, verify mailbox ownership, and
inject the address into worktree-local `user.name`/`user.email`. Only an email
digest belongs in the public identity envelope; credentials remain in the
approved broker.

The current UI/API audit is captured in
`re8ch-enterprise-app-branding.yaml`. Webhooks remain disabled until a public
route, broker-held HMAC secret and real delivery all pass. Governance currently
reads back 64 permissions and must not be used as the Agent push identity; the
narrower Delivery App already has a `re8ch` organization installation with
contents and pull-request write access.
