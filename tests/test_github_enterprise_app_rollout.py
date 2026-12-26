"""Tests for the enterprise App rollout: install/widen only, never delete."""

import importlib.util
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "operations/github-enterprise-apps/rollout.py"
SPEC = importlib.util.spec_from_file_location("github_enterprise_app_rollout", PATH)
rollout = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rollout)


class FakeClient:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, path, *, method="GET", data=None):
        self.calls.append((method, path, data))
        value = self.routes.get((method, path))
        if isinstance(value, Exception):
            raise value
        return value if value is not None else {}

    def pages(self, path, key=None):
        value = self.request(path)
        return value[key] if key else value


BASE = "/enterprises/re8ch/apps/organizations"


class ClassifyTest(unittest.TestCase):
    def test_gate_states(self):
        self.assertEqual(rollout.classify_gate(0, True), "ready")
        self.assertEqual(rollout.classify_gate(0, False), "no-ci-gate")
        self.assertEqual(rollout.classify_gate(1, True), "needs-1-human-approval")
        self.assertEqual(rollout.classify_gate(None, True), "unknown")

    def test_repo_gate_reads_rulesets_and_classic(self):
        api = FakeClient({
            ("GET", "/repos/o/r/rules/branches/main"): [
                {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
                {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci"}]}},
            ],
            ("GET", "/repos/o/r/branches/main"): {"protected": False},
        })
        gate = rollout.repo_gate(api, {"full_name": "o/r", "default_branch": "main"})
        self.assertEqual(gate["gate"], "ready")

    def test_classic_review_requirement_wins(self):
        api = FakeClient({
            ("GET", "/repos/o/r/rules/branches/main"): [],
            ("GET", "/repos/o/r/branches/main"): {"protected": True, "protection": {
                "required_status_checks": {"contexts": ["ci"]}}},
            ("GET", "/repos/o/r/branches/main/protection/required_pull_request_reviews"):
                {"required_approving_review_count": 2},
        })
        self.assertEqual(rollout.repo_gate(api, {"full_name": "o/r", "default_branch": "main"})["gate"],
                         "needs-2-human-approval")


class ApplyTest(unittest.TestCase):
    def test_installs_missing_and_widens_selected_never_deletes(self):
        api = FakeClient({
            ("GET", f"{BASE}/a/installations"): [
                {"id": 7, "app_slug": "re8ch-enterprise-delivery", "client_id": "x", "repository_selection": "selected"},
                {"id": 8, "app_slug": "re8ch-enterprise-security", "client_id": "y", "repository_selection": "all"},
            ],
        })
        actions = rollout.apply(api, ["a"], ["re8ch-enterprise-delivery", "re8ch-enterprise-security",
                                             "re8ch-enterprise-collaboration", "re8ch-enterprise-billing"], False)
        got = {a["app"]: a["action"] for a in actions}
        self.assertEqual(got, {"re8ch-enterprise-delivery": "widened-to-all",
                               "re8ch-enterprise-security": "already-all",
                               "re8ch-enterprise-collaboration": "installed-all",
                               "re8ch-enterprise-billing": "skip"})
        writes = [c for c in api.calls if c[0] != "GET"]
        self.assertEqual(writes, [
            ("PATCH", f"{BASE}/a/installations/7/repositories", {"repository_selection": "all"}),
            ("POST", f"{BASE}/a/installations",
             {"client_id": rollout.KNOWN_CLIENT_IDS["re8ch-enterprise-collaboration"], "repository_selection": "all"}),
        ])
        self.assertFalse(any(c[0] == "DELETE" for c in api.calls))

    def test_plan_writes_nothing(self):
        api = FakeClient({("GET", f"{BASE}/a/installations"): []})
        rollout.apply(api, ["a"], ["re8ch-enterprise-delivery"], True)
        self.assertTrue(all(c[0] == "GET" for c in api.calls))

    def test_failure_is_reported(self):
        api = FakeClient({("GET", f"{BASE}/a/installations"): [],
                          ("POST", f"{BASE}/a/installations"): rollout.HTTPError(403, "nope")})
        actions = rollout.apply(api, ["a"], ["re8ch-enterprise-delivery"], False)
        self.assertEqual(actions[0]["action"], "failed")


if __name__ == "__main__":
    unittest.main()


class ClientRetryTest(unittest.TestCase):
    def test_get_retries_a_dropped_connection(self):
        import http.client
        from unittest import mock

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"ok": true}'

        calls = []

        def urlopen(req, timeout):
            calls.append(req)
            if len(calls) == 1:
                raise http.client.RemoteDisconnected("closed")
            return Response()

        with mock.patch.object(rollout.urllib.request, "urlopen", urlopen), mock.patch.object(rollout.time, "sleep"):
            self.assertEqual(rollout.Client("t").request("/x"), {"ok": True})
        self.assertEqual(len(calls), 2)
