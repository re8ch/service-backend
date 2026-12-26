# Enterprise App rollout

`.github/workflows/github-enterprise-app-rollout.yml` (manual dispatch by
`Woomou`, from `main` only) authenticates as the Enterprise Governance App on
its enterprise installation and uses the enterprise organization-installation
API to manage the other Re8ch enterprise Apps across every installable
organization.

- `inventory`: lists every App installation per organization, and for each
  repository the Governance or Delivery App can see, classifies the default
  branch merge gate: `ready` (0 required human approvals and a required status
  check), `no-ci-gate`, `needs-N-human-approval`, or `unknown`.
- `plan`: shows what `apply` would change, without writing.
- `apply`: installs each requested App with `repository_selection: all`, or
  widens a `selected` installation to `all`. It never deletes an installation
  and never narrows selection. Identity and Billing are enterprise-only and
  are skipped.

The JSON report is uploaded as the `enterprise-app-rollout` artifact and the
tables are written to the job summary. Tests: `python -m pytest -q
tests/test_github_enterprise_app_rollout.py`.
