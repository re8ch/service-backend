#!/usr/bin/env sh
set -eu

# Print only the short-lived access token. The rotating refresh token remains a
# protected GitHub environment secret and is never written to an artifact or log.
: "${OPENOAUTH_REFRESH_TOKEN:?OPENOAUTH_REFRESH_TOKEN is required}"
: "${OPENOAUTH_CLIENT_ID:?OPENOAUTH_CLIENT_ID is required}"
: "${OPENOAUTH_RESOURCE:?OPENOAUTH_RESOURCE is required}"
: "${OPENOAUTH_TOKEN_ENDPOINT:=https://db-rw.re8ch.com/auth/v1/oauth/token}"

response=$(curl --fail-with-body --silent --show-error --max-time 30 \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-urlencode grant_type=refresh_token \
  --data-urlencode "refresh_token=$OPENOAUTH_REFRESH_TOKEN" \
  --data-urlencode "client_id=$OPENOAUTH_CLIENT_ID" \
  --data-urlencode "resource=$OPENOAUTH_RESOURCE" \
  "$OPENOAUTH_TOKEN_ENDPOINT")

TOKEN_RESPONSE="$response" python3 - <<'PY'
import json
import os

value = json.loads(os.environ["TOKEN_RESPONSE"])
token = value.get("access_token")
if not isinstance(token, str) or token.count(".") != 2:
    raise SystemExit("OpenOAuth refresh response did not contain a JWT access_token")
print(token)
PY
