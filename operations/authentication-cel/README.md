# Authentication CEL regression

This test-only Go module compiles every GitHub issuer claim-validation rule
and both username/groups expressions from the actual AuthenticationConfiguration.
All validation rules are evaluated independently and combined with AND, including
the issuer audience allowlist. Unknown or missing claims fail closed.

The dependency is pinned to `github.com/google/cel-go v0.23.2`, matching
[Kubernetes v1.33.1's go.mod](https://github.com/kubernetes/kubernetes/blob/v1.33.1/go.mod).
The fixtures contain fabricated decoded claims, never a token or credential.
They test CEL policy decisions, not JWT signature verification, issuer transport,
live API-server reload or Kubernetes RBAC.

Run `go test -race -count=1 ./...` here. The existing Python control-plane test
invokes this module without skipping when Go is missing. To inspect a separately
read-only AuthenticationConfiguration snapshot, set
`AUTHENTICATION_CONFIG_FIXTURE=/absolute/path/to/config.yaml` before the same
command. Every rule in that snapshot is compiled and evaluated; no rule or
configuration is written to a cluster. A denied exact-route fixture intentionally
fails and prints the individual gate decisions.
