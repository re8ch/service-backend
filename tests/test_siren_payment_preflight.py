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
            "payments/siren-paypal-live": ["PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET"],
        }
        inputs = {k: ["SIREN_" + name for name in keys] for k, keys in expected.items()}
        for supplied in ([], sum(inputs.values(), [])):
            status, output, calls = self.run_profile([
                self.reply(True), self.reply(True), self.reply(supplied + ["UNRELATED"]), FileNotFoundError("PRIVATE"),
            ])
            self.assertEqual(status, 1)
            data = json.loads(output)
            self.assertEqual(data["state"], "incomplete")
            self.assertEqual(data["reason"], "cluster_unknown" if supplied else "source_names_missing")
            self.assertEqual(data["missing"], {k: [] for k in inputs} if supplied else inputs)
            self.assertNotIn("UNRELATED", output)
            self.assertNotIn("PRIVATE", output)
            base = "repos/biziops/identity-gitops/environments/release-executor-identity-access"
            self.assertEqual(len(calls), 4)
            for invocation, suffix in zip(calls, ["", "/deployment-branch-policies", "/secrets?per_page=100"]):
                self.assertEqual(invocation.args[0][:-1], [
                    "gh", "api", "--hostname", "github.com", "--method", "GET", base + suffix, "--jq",
                ])
                self.assertTrue(invocation.kwargs["capture_output"])

    @staticmethod
    def receipt(stage, **overrides):
        release = "platform-root-initial-siren-payment-" + stage
        inventory = [f"core/ConfigMap/payments/ssa-state-{release}"]
        if stage == "targets":
            inventory.extend(["core/Secret/payments/siren-paypal-live", "core/Secret/payments/siren-stripe-live"])
        else:
            inventory.extend([
                "admissionregistration.k8s.io/ValidatingAdmissionPolicy/_/siren-payment-credential-writer",
                "admissionregistration.k8s.io/ValidatingAdmissionPolicyBinding/_/siren-payment-credential-writer",
                "rbac.authorization.k8s.io/Role/payments/siren-payment-credential-writer",
            ])
        digest = "sha256:" + "a" * 64
        state = {"schemaVersion": "delivery.re8ch.com/accepted-state/v1alpha1",
                 "releaseId": release, "clusterRef": "re8ch", "blocked": False,
                 "inventory": inventory, "acceptedDigest": digest, "appliedDigest": digest,
                 "lastOperationId": "operation", **overrides}
        result = {"releaseId": release, "observedDigest": digest, "operationId": "operation",
                  "outcome": "applied", "application": {"status": "complete"}}
        return "PRIVATE\x1e" + json.dumps(state, indent=2) + "\x1e" + json.dumps(result)

    def evidence(self):
        names = ["SIREN_" + key for keys in profile.TARGETS.values() for key in keys]
        refs = "\n".join(f"SOFTWARE_{key} {name.split('/')[1]} {key}"
                         for name, keys in profile.TARGETS.items() for key in keys)
        service = json.loads(profile.CLUSTERS.read_text())["clusters"]["re8ch"]["apiServiceRef"]["uid"]
        cluster = [service, self.receipt("guard"), self.receipt("targets"), "PRIVATE", refs]
        return [self.reply(True), self.reply(True), self.reply(names)] + [
            subprocess.CompletedProcess([], 0, stdout=raw) for raw in cluster]

    def test_metadata_never_approves_delivery_or_runtime(self):
        status, output, calls = self.run_profile(self.evidence())
        self.assertEqual(status, 1)
        self.assertNotIn("PRIVATE", output)
        data = json.loads(output)
        self.assertEqual(data["state"], "metadata_observed")
        self.assertEqual(data["reason"], "signed_delivery_unverified")
        self.assertEqual(data["stages"], {
            "source_names": "listed", "cluster": "matched", "guard_receipt": "recorded",
            "target_receipt": "recorded", "writer_identity": "present",
            "consumer_references": "referenced", "signed_delivery": "unverified",
            "consumer_use": "unverified",
        })
        commands = [call.args[0] for call in calls[3:]]
        self.assertEqual([cmd[2:6] for cmd in commands], [
            ["service", "kubernetes", "-n", "default"],
            ["configmap", "ssa-state-platform-root-initial-siren-payment-guard", "-n", "payments"],
            ["configmap", "ssa-state-platform-root-initial-siren-payment-targets", "-n", "payments"],
            ["serviceaccount", "siren-payment-credential-writer", "-n", "siren-payment-executor"],
            ["deployment", "nuclio-payment-registry-api", "-n", "payments"],
        ])
        for cmd in commands:
            self.assertEqual(cmd[:2], ["kubectl", "get"])
            self.assertTrue(cmd[-1].startswith("jsonpath="))
        self.assertNotIn("{.value}", commands[-1][-1])

    def test_wrong_cluster_stops_further_reads(self):
        replies = self.evidence()
        replies[3].stdout = "PRIVATE"
        _, output, calls = self.run_profile(replies)
        self.assertEqual(len(calls), 4)
        self.assertEqual(json.loads(output)["reason"], "cluster_mismatch")
        self.assertNotIn("PRIVATE", output)

    def test_stage_failure_isolated_and_redacted(self):
        for index, raw, reason in (
            (4, "PRIVATE", "guard_receipt_unknown"),
            (5, "", "target_receipt_absent"),
            (5, "PRIVATE\x1e\x1e", "target_receipt_incomplete"),
            (5, self.receipt("targets", blocked=True), "target_receipt_mismatch"),
            (5, self.receipt("targets", inventory=["PRIVATE"]), "target_receipt_mismatch"),
            (5, self.receipt("targets", lastOperationId="PRIVATE"), "target_receipt_mismatch"),
            (5, self.receipt("targets", acceptedDigest="PRIVATE"), "target_receipt_mismatch"),
            (6, "", "writer_identity_absent"),
            (7, "SOFTWARE_PAYPAL_CLIENT_ID unrelated PRIVATE", "consumer_references_mismatch"),
        ):
            replies = self.evidence()
            replies[index].stdout = raw
            status, output, calls = self.run_profile(replies)
            self.assertEqual(status, 1)
            self.assertEqual(len(calls), 8)
            self.assertEqual(json.loads(output)["reason"], reason)
            self.assertNotIn("PRIVATE", output)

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
        self.assertEqual(set(proposal), {"state", "bindingVersion", "trigger", "executor", "permission"})
        self.assertEqual(proposal["bindingVersion"], 2)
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
