# Public evidence privacy

Public repositories expose policy, code, schemas and verifiable claims. They do
not expose the private witness used to produce those claims.

The public envelope contains only a claim category, a rotating opaque subject,
the public source revision, day-level timing, coarse result bands and a
randomized commitment. A GitHub OIDC identity signs the envelope as a DSSE or
in-toto attestation.

The private witness contains identity mappings, topology, raw telemetry, exact
event timing, logs and the random commitment nonces. Store it in an approved
restricted evidence system. A private Project draft may hold bounded metadata
and an opaque locator; it is not a telemetry store.

## Privacy boundary

- Generate subject handles with `HMAC-SHA256(epoch_key, scope || real_id)` and
  rotate the key at least every 31 days. Never publish the key or input mapping.
- Commit to canonical witness records with at least 32 random nonce bytes before
  building the Merkle tree. A plain hash of an email, IP, tenant or node name is
  reversible by dictionary search and is forbidden.
- Suppress cohorts smaller than five. Publish ranges, never exact counts.
- Use day-level or coarser time buckets and delay operational health publication
  by at least 24 hours. Longer delay is appropriate for exploitable incidents.
- Keep tenant, resource, namespace, host, port, trace, operation, event and
  receipt identifiers out of public Issues, Discussions, Wiki, Pages, Actions
  summaries and artifacts.
- Treat already published data as disclosed. Deletion does not restore secrecy;
  rotate credentials or rebind identifiers when confidentiality still matters.

`policy.yaml` is the shared contract. `public-evidence.schema.json` defines the
only public payload. Validate candidate payloads with:

```sh
python operations/public-evidence/validate.py evidence.yaml
```

## Live anonymized views

The owner decided on 2026-12-21 that anonymous visitors to the Siren site see
real-time telemetry, not a delayed projection. `spec.liveAnonymized` is that one
exception and it is narrow:

- Only the origins it lists, and only the provider's own cluster. Customer
  tenant telemetry is never served this way.
- Every node, namespace, workload, pod, job and exporter name becomes
  `h:` + hex of `HMAC-SHA256(epoch_key, scope || real_id)`, at least 64 bits. The
  key lives in a cluster Secret and rotates at least every 31 days, so a handle
  is stable across views within an epoch and unlinkable across epochs.
- Label keys come from a fixed list. IPs, emails and UUIDs are rejected
  anywhere in the payload. Logs, traces, request content and raw label sets are
  never served.
- Validate a payload with `validate.py --live view.json`.

Trade-off accepted with this class: outage timing and the shape of incidents
become public as they happen, and the number of entities of each kind is
visible. Signed-in viewers see real names through the authenticated path.

Runtime control and incident response always use the private witness, never a
delayed, bucketed or privacy-noised public projection.
