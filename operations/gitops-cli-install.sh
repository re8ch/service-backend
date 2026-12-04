#!/bin/sh
set -eu

version=${GITOPS_CLI_VERSION:?GITOPS_CLI_VERSION is required}
install_dir=${GITOPS_CLI_INSTALL_DIR:-${RUNNER_TEMP:-/tmp}/re8ch-gitops-cli}
base_url=${GITOPS_CLI_BASE_URL:-https://github.com/8iops/agent-gitops/releases/download}

case "$version" in *[!0-9a-f]*) echo "GITOPS_CLI_VERSION must be a full commit SHA" >&2; exit 2;; esac
test "${#version}" -eq 40 || { echo "GITOPS_CLI_VERSION must be a full commit SHA" >&2; exit 2; }

case "$(uname -s)" in
  Linux) ;;
  *) echo "gitops CLI distribution supports Linux runners only" >&2; exit 2 ;;
esac
case "$(uname -m)" in
  x86_64|amd64) arch=amd64; expected=${GITOPS_CLI_SHA256_AMD64:?GITOPS_CLI_SHA256_AMD64 is required} ;;
  aarch64|arm64) arch=arm64; expected=${GITOPS_CLI_SHA256_ARM64:?GITOPS_CLI_SHA256_ARM64 is required} ;;
  *) echo "unsupported runner architecture: $(uname -m)" >&2; exit 2 ;;
esac
case "$expected" in *[!0-9a-f]*) echo "invalid GitOps CLI SHA-256" >&2; exit 2;; esac
test "${#expected}" -eq 64 || { echo "invalid GitOps CLI SHA-256" >&2; exit 2; }

cache_key="gitops-cli-v1-Linux-$arch-$version-$expected"
cache_dir="${GITOPS_CLI_CACHE_ROOT:-${RUNNER_TEMP:-/tmp}/re8ch-gitops-cli-cache}/$cache_key"
if test "${1:-}" = --cache-metadata; then
  printf 'key=%s\npath=%s\nversion=%s\nsha256=%s\n' "$cache_key" "$cache_dir" "$version" "$expected"
  exit 0
fi
# A restored cache is untrusted bytes. Never execute it or fall back after corruption.
if test -e "$cache_dir/gitops" || test -L "$cache_dir/gitops"; then
  test ! -L "$cache_dir/gitops" && test -f "$cache_dir/gitops" || { echo "invalid cached CLI" >&2; exit 1; }
  printf '%s  %s\n' "$expected" "$cache_dir/gitops" | sha256sum --check --status
else
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT HUP INT TERM
  asset="gitops-linux-$arch"
  url="$base_url/gitops-cli-$version/$asset"
  timeout 250 curl --fail --location --silent --show-error --connect-timeout 10 --max-time 120 \
    --retry 2 --retry-max-time 120 --output "$tmp/$asset" "$url"
  printf '%s  %s\n' "$expected" "$tmp/$asset" | sha256sum --check --status
  install -d "$cache_dir"
  install -m 0644 "$tmp/$asset" "$cache_dir/gitops"
fi
install -d "$install_dir"
install -m 0755 "$cache_dir/gitops" "$install_dir/gitops"
printf '%s\n' "$install_dir"
