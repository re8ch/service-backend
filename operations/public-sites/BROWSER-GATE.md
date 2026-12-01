# Public site browser gate

`reusable-public-site-browser-gate.yml` runs the same functional browser
contract against an immutable preview or deployed URL. Callers pin the workflow
to a full service-backend commit SHA. The called workflow checks out its own
implementation through `job.workflow_repository` and `job.workflow_sha`, so the
browser policy and its locked Playwright dependency cannot drift from that pin.

The gate runs in a digest-pinned Playwright container on the reviewed untrusted
build pool. It accepts HTTPS URLs under `re8ch.com`, `phonaid.com` or
`pages.dev`; it does not inherit deployment credentials.

## Required scenarios

- 320, 375 and 390 pixel mobile viewports;
- 768 pixel tablet and 1440 pixel desktop viewports;
- `prefers-reduced-motion: reduce`;
- WebGL and WebGL2 context creation disabled;
- analytics endpoints blocked with `Save-Data: on`.

Every scenario fails on a non-HTML document, HTTP error, uncaught exception,
unrelated console error, horizontal overflow or an unreadable body. Intentionally
blocked analytics requests are retained as evidence and do not hide unrelated
console errors. Screenshots and `browser-gate.json` are uploaded even when the
gate fails.

LCP, CLS and long-task TBT are always recorded. Their initial budgets match the
public-site quality profile, but remain advisory by default because one lab run
is not field RUM. A caller may set `enforce_performance_budgets: true` after a
stable preview environment and repeat policy are established.

## Caller

```yaml
jobs:
  browser-gate:
    uses: re8ch/service-backend/.github/workflows/reusable-public-site-browser-gate.yml@<full-sha>
    with:
      target_url: https://ledger.re8ch.com/en/
      artifact_name: ledger-global-browser-${{ github.sha }}
```

Origin and edge availability are separate release signals. A green browser gate
does not infer DNS, TLS or multi-vantage edge health, and a green origin probe
does not infer browser success.
