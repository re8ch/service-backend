"""Export the read contract without connecting to the ledger or reading credentials."""
import json
from secretary.api import app
from secretary.read_contract import read_openapi

print(json.dumps(read_openapi(app), indent=2, sort_keys=True))
