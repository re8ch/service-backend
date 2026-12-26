import importlib.util
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('native_account_api', ROOT / 'operations/acceptance/native_account_api.py')
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


def test_credentials_are_redacted_even_inside_nested_rpc_text():
    opaque = 'synthetic-opaque-refresh-fixture'
    value = {'http': 200, 'body': {'result': {
        'content': [{'type': 'text', 'text': json.dumps({'unexpected_echo': opaque})}],
        'structuredContent': {'access_token': 'synthetic-access', 'password': 'synthetic-password', 'role': 'operator'},
    }}}
    result = client.safe(value, [opaque])
    encoded = json.dumps(result)
    assert all(v not in encoded for v in [opaque, 'synthetic-access', 'synthetic-password'])
    assert result['http'] == 200
    assert result['body']['result']['structuredContent']['role'] == 'operator'
    assert opaque in json.dumps(value)
