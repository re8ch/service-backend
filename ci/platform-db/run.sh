#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
case "$1" in
  re8ch) schema=commerce_api ;;
  *) exit 2 ;;
esac
work=$(mktemp -d /tmp/platform.XXXXXXXX)
export PGHOST="$work" PGDATABASE=postgres PGUSER=postgres PGPORT=5432
unset PGOPTIONS PGSERVICE PGSERVICEFILE
cleanup() {
  if [[ -n ${pid:-} ]]; then kill "$pid" || true; wait "$pid" || true; fi
  pg_ctl -D "$work/db" -m immediate stop >/dev/null || true
  rm -rf "$work"
}
trap cleanup EXIT
source_file="../../$(jq -er --arg k "$1" '.[$k]' migrations.json)"
test -f "$source_file" && test ! -L "$source_file" || exit 1
sha256sum "$source_file"
initdb -U postgres -D "$work/db" -E UTF8 --locale=C --auth-local=trust --auth-host=reject >/dev/null
pg_ctl -D "$work/db" -l "$work/log" -o "-k $work -c listen_addresses=''" -w start
sql() { psql -Xq -v ON_ERROR_STOP=1 "$@"; }
sql -f common.sql -f "$1.sql"
sql -c "create function $schema.baseline() returns int language sql as 'select 1'"
export PGRST_DB_URI="postgresql://gateway@/postgres?host=$work" PGRST_DB_SCHEMAS="$schema"
export PGRST_SERVER_HOST=127.0.0.1 PGRST_SERVER_PORT=39001
PGRST_JWT_SECRET=$(openssl rand -hex 32)
export PGRST_JWT_SECRET
postgrest &
pid=$!
python3 -I probe.py "$1" before
sql -f "$source_file"
if [[ -f $1.seed ]]; then sql -f "$1.seed"; fi
python3 -I probe.py "$1" after
kill -0 "$pid"
