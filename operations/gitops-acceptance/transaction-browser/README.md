# Local Chrome transaction route regression

This disposable fixture runs the actual CloudPlatform HTTP Handler,
TransactionAPI and persistent journal. Authentication, signature/preflight and
GitHub dispatch use explicit local test adapters. It never contacts production,
GitHub or Kubernetes and does not prove a real Environment approval or rollout.

Start from the repository root:

```sh
uv run --no-project --with pyyaml --with jsonschema --with pytest --with cryptography \
  python operations/gitops-acceptance/transaction-browser/server.py /tmp/transaction-browser.json
```

In a second terminal, with `playwright-core` installed through npm in a temporary
directory, run the installed local Google Chrome (headed, isolated profile):

```sh
PLAYWRIGHT_CORE_PATH=/absolute/path/to/node_modules/playwright-core \
  node operations/gitops-acceptance/transaction-browser/check.cjs \
  /tmp/transaction-browser.json /tmp/transaction-browser-evidence.json
```

Run a fresh fixture for each browser pass. The check captures actual request
parameters, HTTP responses and JavaScript errors, tests combined authorization,
empty requests, unchanged state after rejection, duplicate resume, approval
queueing and denial of unknown-result retries. Expected 401/403/404/409 network
responses are assertions, not unexpected console failures. Stop the fixture
with Ctrl-C after the pass. Chrome closes its isolated profile automatically.
