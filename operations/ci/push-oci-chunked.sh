#!/usr/bin/env bash
# Copy one built image from an OCI layout to Harbor in 1 MiB requests.
# Large single-request uploads from GitHub-hosted runners stall.
set -euo pipefail
layout=${1:?OCI layout directory}
digest=${2:?image digest}
target=${3:?target tag reference}
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "Invalid image digest" >&2; exit 2; }
: "${DOCKER_CONFIG:?isolated registry credentials are required}"

work=$(mktemp -d "${RUNNER_TEMP:-/tmp}/chunked-push.XXXXXX")
trap 'rm -rf "$work"' EXIT
client=${REGCTL:-$work/regctl}
if [[ -z "${REGCTL:-}" ]]; then
  curl -fsSL --retry 3 --max-time 60 -o "$client" \
    https://github.com/regclient/regclient/releases/download/v0.12.0/regctl-linux-amd64
  echo "5d29de7d03b04b50e03d7504bf57430d0d0cb434ffa126989b09960f1b0180e4  $client" | sha256sum -c - >/dev/null
  chmod 700 "$client"
fi

export HOME="$work" GODEBUG=http2client=0
"$client" registry set "${target%%/*}" --blob-max 1048576 --blob-chunk 1048576 --req-concurrent 6 ${CHUNKED_PUSH_TLS:+--tls "$CHUNKED_PUSH_TLS"}
# Layers that finished stay in Harbor, so a retry only sends the rest.
for budget in 90m 35m; do
  if timeout --signal=TERM --kill-after=30s "$budget" "$client" image copy "ocidir://$layout@$digest" "$target"; then
    published=$("$client" image digest "$target")
    [[ "$published" == "$digest" ]] || { echo "Published digest differs from the build" >&2; exit 1; }
    exit 0
  fi
  sleep 5
done
echo "Chunked upload failed for $target" >&2
exit 1
