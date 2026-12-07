import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from fastapi.testclient import TestClient
from secretary import api
from secretary.read_contract import READ_PATHS, read_openapi


class Ledger:
    def stream(self, **kwargs):
        self.query = kwargs
        return [{"seq": 12, "event": {"type": "delivery.provider_accepted"}}] if kwargs['after_seq'] < 12 else []

    def interaction(self, key):
        return [{"seq": 3, "adopted": True, "observation": {"interaction_id": key}}]

    def topology(self):
        return {"declared": [], "observed": []}

    def discrepancies(self):
        return []


class ReadContractTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"SECRETARY_QUERY_TOKEN": "synthetic-query-token"})
        self.env.start()
        self.ledger = Ledger()
        self.db = patch.object(api, "db", return_value=self.ledger)
        self.mock_db = self.db.start()
        self.client = TestClient(api.app)
        self.headers = {"X-Secretary-Query-Token": "synthetic-query-token"}

    def tearDown(self):
        self.client.close()
        self.db.stop()
        self.env.stop()

    def test_contract_contains_only_authenticated_read_operations(self):
        spec = read_openapi(api.app)
        self.assertEqual(set(spec['paths']), READ_PATHS)
        scheme = spec['components']['securitySchemes']['SecretaryQueryToken']
        self.assertEqual(scheme, {'type': 'apiKey', 'in': 'header', 'name': 'X-Secretary-Query-Token'})
        ids = set()
        for path in spec['paths'].values():
            self.assertEqual(set(path), {'get'})
            operation = path['get']
            self.assertEqual(operation['security'], [{'SecretaryQueryToken': []}])
            ids.add(operation['operationId'])
        self.assertEqual(ids, {'secretary_get_interaction', 'secretary_get_topology',
                               'secretary_get_discrepancies', 'secretary_list_events'})

    def test_denial_occurs_before_ledger_access(self):
        for path in ['/v1/interactions/demo', '/v1/topology', '/v1/discrepancies', '/v1/event-stream']:
            for headers in [{}, {'X-Secretary-Query-Token': 'wrong'}]:
                self.assertEqual(self.client.get(path, headers=headers).status_code, 401)
        self.mock_db.assert_not_called()

    def test_paging_has_explicit_cursor_and_empty_page_stability(self):
        r = self.client.get('/v1/event-stream?after_seq=9&limit=5&incident_id=demo', headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['next_after_seq'], 12)
        self.assertEqual(self.ledger.query, {'after_seq': 9, 'limit': 5, 'incident_id': 'demo'})
        self.assertEqual(self.client.get('/v1/event-stream?after_seq=12', headers=self.headers).json(),
                         {'items': [], 'next_after_seq': 12})

    def test_bad_bounds_do_not_access_ledger(self):
        for query in ['after_seq=-1', 'after_seq=9223372036854775808', 'limit=0', 'limit=1001']:
            self.assertEqual(self.client.get('/v1/event-stream?' + query, headers=self.headers).status_code, 422)
        self.mock_db.assert_not_called()

    def test_all_reads_use_existing_ledger_without_mutating_facts(self):
        self.assertTrue(self.client.get('/v1/interactions/demo', headers=self.headers).json()['observations'][0]['adopted'])
        self.assertEqual(self.client.get('/v1/topology', headers=self.headers).json(), {'declared': [], 'observed': []})
        self.assertEqual(self.client.get('/v1/discrepancies', headers=self.headers).json(), {'items': []})

    def test_scalar_and_schema_have_no_embedded_auth_or_write_surface(self):
        page = self.client.get('/v1/read/scalar')
        self.assertEqual(page.status_code, 200)
        self.assertIn('persistAuth: false', page.text)
        self.assertIn('@scalar/api-reference@1.87.0/', page.text)
        self.assertNotIn('synthetic-query-token', page.text)
        spec = self.client.get('/v1/read/openapi.json').json()
        self.assertEqual(set(spec['paths']), READ_PATHS)
        self.mock_db.assert_not_called()
        prefixed = TestClient(api.app, root_path='/secretary')
        self.assertEqual(prefixed.get('/v1/read/openapi.json').json()['servers'], [{'url': '/secretary'}])
        prefixed.close()


if __name__ == '__main__':
    unittest.main()
