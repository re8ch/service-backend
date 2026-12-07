# Secretary evidence read client

Secretary is a Siren component. The native `secretary` client reads existing
interaction evidence, declared/observed topology, discrepancies and paged
notification facts. It does not initiate delivery, ACK or recovery actions.
Grafana, VictoriaMetrics and log-provider operations keep their upstream tools;
there is no umbrella Siren CLI.

## Contract and identity

The component API publishes `/v1/read/openapi.json` and the Scalar reference at
`/v1/read/scalar`. That document includes only four existing authenticated GET
operations. It can be imported as an OpenAPI tool surface. The browser reference
uses a pinned Scalar asset with integrity verification, no third-party request
proxy and no persistent credential storage. It needs network access to the
pinned asset host. Writes, Headlamp host-trusted routes and unauthenticated
legacy endpoints are excluded from this read document.

`secretary schema` returns the same exported OpenAPI document offline. The
client resolves operation paths from that document; CI rejects schema drift.
Native operations are `events`, `interaction --id ID`, `topology` and
`discrepancies`; `--help` lists their arguments. Event reads return one page:
pass `--after-seq`, optional `--incident-id`, and `--limit` (1–1,000) to resume.
An empty page preserves the cursor. This is a durable ledger read, not an SSE
connection or background polling service.

Supply `SECRETARY_URL` as the HTTPS component base URL (subpaths supported),
`SECRETARY_QUERY_TOKEN` from the approved secret system, and optionally
`SECRETARY_CA_FILE` for a local PEM root. The instance's existing query token
is an instance-scope credential, not a per-user or multi-tenant token. Deploy
separate authorized scopes or enforce caller scope upstream; the CLI creates
no new grants. IDs accepted by the CLI are 1–256 ASCII letters, digits, `_` or
`-`; existing identifiers needing a broader alphabet remain accessible through
the authenticated API contract.

TLS verification is mandatory, redirects are refused, and token values never
enter argv, the profile, logs or generated documentation. Requests have a
5-second connect and 20-second total timeout and a 4 MiB response cap. Private
JSON evidence is written to stdout; errors expose a stable code on stderr and
exit nonzero. Only event reads have server-side pagination; the existing
interaction/topology/discrepancy reads may exceed the client's cap on a large
instance. This client does not add queries to the ledger or infer delivery
success, human attention, ACK or recovery from missing evidence.

## Build and artifacts

The committed Cargo lock and Rust toolchain define the native build.
`.github/workflows/secretary-read-tools.yml` checks the API, builds native Linux
amd64/arm64 candidates, and exercises the exact binary over trusted HTTPS against
the real FastAPI routes with a synthetic ledger. Packaging reuses that binary
and includes the OpenAPI contract, source revision and checksums. Main artifacts
receive build provenance; PR artifacts are test candidates. Verify a downloaded
archive's provenance against the exact trusted main workflow and source, then
verify its internal SHA256SUMS. These expiring workflow artifacts are not a
stable release channel or proof of production availability. Source builds also
support Darwin; production component publication and bounded rollout remain
separate from this source change.
