#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
dir=$(mktemp -d /tmp/openapi-catalog.XXXXXX)
initdb -D "$dir/data" -U postgres -A trust --no-locale -E UTF8 >/dev/null
pg_ctl -D "$dir/data" -l "$dir/pg.log" -o "-k $dir -c listen_addresses=''" start >/dev/null
trap 'pg_ctl -D "$dir/data" -m fast stop >/dev/null; rm -rf "$dir"' EXIT
export PGHOST="$dir" PGUSER=postgres PGDATABASE=catalog_test
createdb catalog_test
psql -X -q -v ON_ERROR_STOP=1 <<'SQL'
create role re8ch_billing_owner;
create role re8ch_billing_migrator;
create role billing_commerce_runtime login;
grant re8ch_billing_owner to re8ch_billing_migrator;
grant create on database catalog_test to re8ch_billing_migrator;
create extension pgcrypto;
SQL
for f in tool-publication-authority dynamic-mcp-catalog-authority openapi-catalog; do psql -X -q -v ON_ERROR_STOP=1 -f "../../../operations/supabase-billing/$f.sql"; done
psql -X -q -v ON_ERROR_STOP=1 -f testdata/openapi_catalog.sql
export OPENAPI_CATALOG_TEST_DSN="host=$dir user=postgres dbname=catalog_test sslmode=disable"
go test -race -run TestOpenAPICatalog -count=1 .
