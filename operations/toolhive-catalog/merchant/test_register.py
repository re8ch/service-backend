import base64
import hashlib
import http.client
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import auth
import register


class Catalog:
    def __init__(self):
        self.rows = []
        self.writes = []
        self.tenant = "re8ch"

    def __call__(self, path, body=None):
        if path == "/context":
            return {"userId": "2b554bf1-0544-421b-8f70-70aa0f73221f", "activeTenantRef": self.tenant,
                    "memberships": [{"tenantRef": self.tenant, "role": "admin", "status": "active"}]}
        if path != "/services":
            raise AssertionError(path)
        if body is None:
            return {"items": self.rows}
        self.writes.append(body["serviceRef"])
        self.rows.append({"service_ref": body["serviceRef"], "name": body["name"],
                          "owner_tenant_ref": self.tenant, "endpoint_ref": body["endpointRef"],
                          "service_kind": "software", "description": body["description"],
                          "pricing_mode": "fixed", "lifecycle": "paused", "can_manage": True})
        raise TimeoutError("response lost after commit")


class TestRegistration(unittest.TestCase):
    def test_recovery_and_no_duplicate(self):
        call = Catalog()
        for _ in range(2):
            self.assertTrue(all(x["draftVerified"] for x in register.run(call, "register", "ab")))
        self.assertEqual(call.writes, ["re8ch/merchant/merchant-a", "re8ch/merchant/merchant-b"])

    def test_no_cross_tenant_or_conflicting_writes(self):
        call = Catalog()
        call.tenant = "admin"
        with self.assertRaises(ValueError):
            list(register.run(call, "register", "ab"))
        self.assertFalse(call.writes)
        call.tenant = "re8ch"
        list(register.run(call, "register", "b"))
        call.rows[0]["endpoint_ref"] = "different"
        with self.assertRaises(ValueError):
            list(register.run(call, "register", "ab"))
        self.assertEqual(len(call.writes), 1)

    def test_denied_destinations(self):
        call = register.api(b"example")
        for path, body in [("/services", {"serviceRef": "other/merchant/merchant-a"}),
                           ("/workloads/deploy", {"serviceRef": register.draft("a")["serviceRef"],
                                                  "namespace": "ai-operations"}),
                           ("https://example.invalid/", None), ("/admin", None)]:
            with self.assertRaises(ValueError):
                call(path, body)

    def test_browser_pkce(self):
        seen = {}
        errors = []

        def oauth(path, value, form=False):
            if path == "clients/register":
                self.assertEqual(value["token_endpoint_auth_method"], "none")
                seen["registered"] = value["redirect_uris"]
                return dict(value, client_id="test")
            self.assertTrue(form)
            self.assertEqual(path, "token")
            self.assertEqual(value["code"], "one-time")
            digest = hashlib.sha256(value["code_verifier"].encode()).digest()
            self.assertEqual(base64.urlsafe_b64encode(digest).decode().rstrip("="), seen["challenge"])
            return {"token_type": "bearer", "access_token": "fixture"}

        def browser(argv, **kwargs):
            query = parse_qs(urlsplit(argv[-1]).query)
            self.assertEqual(query["redirect_uri"], seen["registered"])
            self.assertEqual(query["code_challenge_method"], ["S256"])
            seen["challenge"] = query["code_challenge"][0]
            url = urlsplit(query["redirect_uri"][0])
            self.assertEqual(url.hostname, "127.0.0.1")

            def send():
                try:
                    for state, status in (("other", 400), (query["state"][0], 200)):
                        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=2)
                        params = urlencode({"state": state, "code": "one-time"})
                        conn.request("GET", url.path + "?" + params)
                        res = conn.getresponse()
                        self.assertEqual(res.status, status)
                        self.assertNotIn(b"one-time", res.read())
                        conn.close()
                except Exception as exc:
                    errors.append(exc)

            seen["worker"] = threading.Thread(target=send)
            seen["worker"].start()
            return auth.subprocess.CompletedProcess(argv, 0)

        with patch.object(auth, "post", oauth), patch.object(auth.subprocess, "run", browser):
            self.assertEqual(auth.login(), b"fixture")
        seen["worker"].join(5)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
