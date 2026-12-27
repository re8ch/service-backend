import unittest

import register
import supplier


class SupplierTests(unittest.TestCase):
    def setUp(self):
        origin = "https://merchant-a.service.re8ch.com"
        paths, tools = {}, []
        for action in register.ACTIONS:
            name = "merchant_a_" + action
            op = {"operationId": name, "x-re8ch-scopes": ["merchant.a." + action]}
            method = "get" if action == "observe" else "post"
            schema = {"type": "object", "additionalProperties": False}
            if method == "post":
                schema["properties"] = {}
                op["requestBody"] = {"content": {"application/json": {"schema": schema}}}
            paths["/v1/" + action] = {method: op}
            tools.append({"name": "oas_" + name, "inputSchema": schema})
        self.doc = {
            "provider": {
                "toolRef": "tool://re8ch/merchant-a",
                "providerAudience": origin,
                "openapi": {"servers": [{"url": origin}], "paths": paths},
                "allowedScopes": sorted(register.plan("a")["scopes"]),
            },
            "tools": tools,
        }

    def test_separate_accounts(self):
        supplier.check("a", self.doc)
        with self.assertRaises(ValueError):
            supplier.check("b", self.doc)

    def test_wrong_scope(self):
        self.doc["provider"]["openapi"]["paths"]["/v1/open"]["post"]["x-re8ch-scopes"] = ["merchant.b.open"]
        with self.assertRaises(ValueError):
            supplier.check("a", self.doc)

    def test_extra_argument(self):
        self.doc["tools"][1]["inputSchema"]["properties"]["url"] = {"type": "string"}
        with self.assertRaises(ValueError):
            supplier.check("a", self.doc)
