# GitHub presence

What every enterprise organization shows on GitHub: its profile README, public
profile fields, community files, and the description, homepage and topics of
its main repositories.

- `presence.yaml`: organization fields and curated repository fields.
  A repository's `pages` block (`cname`, `build_type`, `https_enforced`) sets its
  GitHub Pages custom domain and source; HTTPS is enforced on the first run after
  GitHub has issued the certificate (reported as `pages:https-pending` until then).
- `profiles/<org>.md`: the organization's `profile/README.md`. `<!-- repositories -->`
  becomes a table of the organization's public repositories. Organizations
  without a file keep their hand-maintained profile.
- `profiles/<lang>/<org>.md`: a complete translation rendered to `profile/README.<lang>.md`
  (for example `profiles/zh/pillars-infra.md`). Keep it in step with the English page.
- `community/`: added to `<org>/.github` only when the file is missing.
- `design/`: the Wiki, Discussions and website design standards. `design/docs/` becomes
  `docs/design/` and `design/DISCUSSION_TEMPLATE/` becomes `.github/DISCUSSION_TEMPLATE/`
  in every `<org>/.github`, overwritten on each `content` run (GitHub uses those forms as the
  organization default). `design/check_site.py URL...` checks a website against the
  machine-checkable rules.

`.github/workflows/github-presence.yml` (dispatch by Woomou, from `main`):

| Mode | Identity | Effect |
| --- | --- | --- |
| `plan` | Governance App | Read only: profile, community, settings and README gaps |
| `content` | Delivery App | One PR per organization in `<org>/.github`, merged by agent-merge-broker; content mode squash-merges it itself when `.github` has no workflows (no CI could ever report) |
| `settings` | Governance App | Creates a missing public `.github`, writes declared fields, reads them back |

Run `plan` first; its summary is the list of changes `settings` will make.
Reports name public repositories only and count private ones.
Tests: `python -m pytest -q tests/test_github_presence.py`.

For public email only, run plan first, then settings with the organizations input set to `email:pillars-infra,email:siren-observer` (one selector per intended organization). This scope skips repository creation, other profile fields and Pages.
