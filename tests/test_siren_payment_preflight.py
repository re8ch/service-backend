import importlib.util
import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "operations/releases/tenant-platform-bootstrap/siren-payment-credentials"
spec = importlib.util.spec_from_file_location("siren_preflight", PROFILE / "preflight.py")
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)


class SirenPreflight(unittest.TestCase):
    def run_profile(self, responses, *args):
        output = io.StringIO()
        with patch.object(profile.sys, "argv", ["preflight.py", *args]), redirect_stdout(output):
            with patch.object(profile.subprocess, "run", side_effect=responses) as run:
                status = profile.main()
        return status, output.getvalue(), run.call_args_list

    @staticmethod
    def reply(data):
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(data))

    def test_exact_scope_metadata_only_and_no_false_success(self):
        expected = {
            "payments/siren-stripe-live": ["STRIPE_RESTRICTED_KEY", "STRIPE_SIGNING_SECRET",
                                          "USAGE_STRIPE_SIGNING_SECRET"],
            "payments/siren-paypal-live": ["PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET",
                                           "PAYPAL_APP_ID", "PAYPAL_MERCHANT",
                                           "PAYPAL_WEBHOOK_ID", "USAGE_PAYPAL_WEBHOOK_ID"],
        }
        inputs = {k: ["SIREN_" + name for name in keys] for k, keys in expected.items()}
        for supplied in ([], sum(inputs.values(), [])):
            status, output, calls = self.run_profile([
                self.reply(True), self.reply(True), self.reply(supplied + ["UNRELATED"]),
            ])
            self.assertEqual(status, 1)
            self.assertEqual(json.loads(output), {
                "state": "blocked", "reason": "approved-secret-injection-required",
                "missing": {k: [] for k in inputs} if supplied else inputs,
            })
            base = "repos/biziops/identity-gitops/environments/release-executor-identity-access"
            self.assertEqual(len(calls), 3)
            for invocation, suffix in zip(calls, ["", "/deployment-branch-policies", "/secrets?per_page=100"]):
                self.assertEqual(invocation.args[0][:-1], [
                    "gh", "api", "--hostname", "github.com", "--method", "GET", base + suffix, "--jq",
                ])
                self.assertTrue(invocation.kwargs["capture_output"])

    def test_reject_unprotected_or_incomplete_metadata_and_suppress_diagnostics(self):
        for replies, error in (
            ([False], "main_only_environment_required"),
            ([True, False], "main_only_environment_required"),
            ([True, True, None], "incomplete_metadata"),
            ([True, True, {"unexpected": "PRIVATE"}], "incomplete_metadata"),
        ):
            status, output, calls = self.run_profile(list(map(self.reply, replies)))
            self.assertEqual(status, 1)
            self.assertEqual(len(calls), len(replies))
            self.assertEqual(json.loads(output)["error"], error)
            self.assertNotIn("PRIVATE", output)
        _, output, _ = self.run_profile([subprocess.CalledProcessError(1, "PRIVATE", stderr="PRIVATE")])
        self.assertEqual(json.loads(output)["error"], "metadata_unavailable")
        self.assertNotIn("PRIVATE", output)

    def test_inert_permission_proposal_matches_only_supplier_and_two_targets(self):
        proposal = json.loads((PROFILE / "permission-proposal.json").read_text())
        self.assertEqual(set(proposal), {"state", "trigger", "executor", "permission"})
        self.assertEqual(proposal["state"], "review-only")
        self.assertEqual(proposal["permission"], {
            "namespace": "payments", "apiGroups": [""], "resources": ["secrets"],
            "resourceNames": [name.split("/")[1] for name in profile.TARGETS],
            "verbs": ["patch"],
        })
        self.assertEqual(proposal["executor"], {
            "authority": profile.WRITER, "proposedIsolatedIdentity": "siren-payment-credential-writer",
            "directCallerGrant": False, "fieldManager": "bounded-cloud-ssa-siren-payment-credentials",
            "force": False, "requireExisting": True, "response": "status-only",
        })
        self.assertEqual(proposal["trigger"], {
            "iss": "https://token.actions.githubusercontent.com",
            "aud": "https://kube-api.re8ch.com/" + profile.ENVIRONMENT,
            "repository": profile.REPOSITORY, "repository_id": "1423312101",
            "repository_owner_id": "334604683", "ref": "refs/heads/main",
            "workflow_ref": profile.REPOSITORY + "/.github/workflows/static-release.yml@refs/heads/main",
            "environment": profile.ENVIRONMENT, "event_name": "workflow_dispatch",
        })

    def test_no_alternative_authority_or_apply(self):
        with patch.object(profile, "WRITER", "other"):
            _, output, calls = self.run_profile([])
            self.assertEqual(json.loads(output)["error"], "authority_mismatch")
            self.assertEqual(calls, [])
        self.assertEqual(self.run_profile([], "--apply"), (2, "", []))


if __name__ == "__main__":
    unittest.main()
