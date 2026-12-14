# Verified tenant image promotion fixtures

`gh-verified.json` preserves the native `verificationResult` structure emitted
by successful `gh attestation verify` for the reviewed tenant image. Verified
timestamps are normalized to a fixed fixture date; no actual event time is
published. The redundant
unverified bundle/transport wrapper is omitted; policy never reads it. The
certificate source fields and invocation URI retain their native CLI names and
types, rather than an invented provenance JSON structure.

`run.json` and `jobs.json` project the associated public GitHub attempt response
onto the identity/status fields consumed by policy. Actor, runner, timing and
unrelated step details are omitted. The job count and IDs remain consistent
with the API response. These are parser regression fixtures, not a substitute
for running the cryptographic verifier and reading fresh API metadata in CI.
