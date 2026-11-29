#!/bin/sh
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/gitops-acceptance.XXXXXX")
server_pid=
cleanup() {
  if [ -n "$server_pid" ]; then
    kill "$server_pid" 2>/dev/null || true
    wait "$server_pid" 2>/dev/null || true
  fi
  rm -rf "$tmp"
}
trap cleanup EXIT HUP INT TERM

python3 "$root/fake_cloud.py" --ready-file "$tmp/ready.json" &
server_pid=$!

attempt=0
while [ ! -s "$tmp/ready.json" ]; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 100 ]; then
    echo "fake cloud did not become ready" >&2
    exit 1
  fi
  sleep 0.02
done

GITOPS_CLOUD_URL=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["url"])' "$tmp/ready.json")
export GITOPS_CLOUD_URL
python3 "$root/run.py"
