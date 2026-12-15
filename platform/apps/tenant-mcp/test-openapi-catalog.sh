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
grant billing_commerce_runtime to re8ch_billing_migrator with admin option;
create schema commerce_api authorization re8ch_billing_migrator;
grant usage on schema commerce_api to billing_commerce_runtime;
SQL
psql -Xq -v ON_ERROR_STOP=1 -f ../../../operations/supabase-billing/tool-publication-authority.sql
(
  cd "${IDENTITY_GITOPS:?set to a biziops/identity-gitops checkout}/operations/migrations/catalog-openapi-v1"
  psql -Xq -v ON_ERROR_STOP=1 -f ../catalog-audience-v3/migration.sql \
    -f ../catalog-notifications-v1/migration.sql -f ../catalog-public-v1/migration.sql \
    -f migration.sql -c BEGIN -f publish.sql -c COMMIT
)
export OPENAPI_CATALOG_TEST_DSN="host=$dir user=postgres dbname=catalog_test sslmode=disable"
go test -race -run TestOpenAPICatalog -count=1 .
