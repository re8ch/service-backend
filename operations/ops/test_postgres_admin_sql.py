import base64
import importlib.util
import pathlib
import unittest
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "clusters/re8ch/components/ops/ops-mcp-server-app.py"
SPEC = importlib.util.spec_from_file_location("ops_mcp_server_app", MODULE_PATH)
OPS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OPS)


class PostgresAdminSQLTests(unittest.TestCase):
    def test_postgres_md5_password_authentication_is_rejected(self):
        with self.assertRaisesRegex(OPS.PgProtocolError, "require SCRAM-SHA-256"):
            OPS.pg_authenticate(mock.Mock(), "postgres", "not-a-real-password", b"\x00\x00\x00\x05salt")

    def test_billing_write_sets_migrator_role(self):
        args = {"database": "re8ch_billing", "sql": "select 1", "readOnly": False,
                "approvalId": "re8ch/cloud-functions#141", "inventoryHash": "a" * 64,
                "idempotencyKey": "billing-write-141"}
        planned = OPS.postgres_admin_sql(args)
        args.update({"apply": True, "planHash": planned["planHash"]})
        secret = base64.b64encode(b"not-a-real-password").decode("ascii")
        fake_socket = mock.Mock()
        with mock.patch.object(OPS, "kube_request", return_value={"data": {"POSTGRES_PASSWORD": secret}}), \
             mock.patch.object(OPS, "pg_connect", return_value=fake_socket), \
             mock.patch.object(OPS, "pg_execute_simple", return_value={"command": "COMMIT"}) as execute:
            result = OPS.postgres_admin_sql(args)
        self.assertEqual(result["status"], "executed")
        self.assertTrue(any(call.args[1] == "SET ROLE re8ch_billing_migrator" for call in execute.call_args_list))

    def test_ledger_write_sets_migrator_role_and_keeps_credential_server_side(self):
        args = {"database": "ledger", "sql": "grant usage on schema api to ledger_pgrst", "readOnly": False,
                "approvalId": "re8ch/service-backend#3867", "inventoryHash": "a" * 64,
                "idempotencyKey": "ledger-postgrest-recovery-3867"}
        planned = OPS.postgres_admin_sql(args)
        self.assertEqual(planned["credentialRef"], "credential://platform/admin/system-postgresql")
        self.assertNotIn("password", str(planned).lower())
        args.update({"apply": True, "planHash": planned["planHash"]})
        secret = base64.b64encode(b"not-a-real-password").decode("ascii")
        fake_socket = mock.Mock()
        with mock.patch.object(OPS, "kube_request", return_value={"data": {"POSTGRES_PASSWORD": secret}}), \
             mock.patch.object(OPS, "pg_connect", return_value=fake_socket), \
             mock.patch.object(OPS, "pg_execute_simple", return_value={"command": "COMMIT"}) as execute:
            result = OPS.postgres_admin_sql(args)
        self.assertEqual(result["status"], "executed")
        self.assertTrue(any(call.args[1] == "SET ROLE ledger_migrator" for call in execute.call_args_list))
        self.assertNotIn("not-a-real-password", str(result))

    def test_billing_ownership_repair_is_fixed_and_uses_supabase_admin(self):
        args = {"approvalId": "re8ch/service-backend#123"}
        planned = OPS.repair_re8ch_billing_ownership(args)
        args.update({"apply": True, "planHash": planned["planHash"]})
        secret = base64.b64encode(b"not-a-real-password").decode("ascii")
        fake_socket = mock.Mock()
        with mock.patch.object(OPS, "kube_request", return_value={"data": {"POSTGRES_PASSWORD": secret}}), \
             mock.patch.object(OPS, "pg_connect", return_value=fake_socket) as connect, \
             mock.patch.object(OPS, "pg_execute_simple", return_value={"command": "COMMIT"}) as execute:
            result = OPS.repair_re8ch_billing_ownership(args)
        self.assertEqual(result["status"], "executed")
        self.assertEqual(connect.call_args.args[3], "supabase_admin")
        repair_sql = next(call.args[1] for call in execute.call_args_list if "CREATE ROLE re8ch_billing_owner" in call.args[1])
        self.assertNotIn("'S'", repair_sql)
        self.assertNotIn("ALTER SEQUENCE", repair_sql)
        self.assertIn("AND NOT c.relispartition", repair_sql)
        self.assertNotIn("IN ('postgres','supabase_admin')", repair_sql)
        self.assertEqual(repair_sql.count("= current_user"), 3)
        self.assertIn("TO re8ch_billing_owner, re8ch_billing_migrator", repair_sql)
        self.assertLess(repair_sql.index("GRANT USAGE, CREATE ON SCHEMA"), repair_sql.index("ALTER DATABASE re8ch_billing OWNER"))

    def test_apply_returns_structured_postgres_rejection(self):
        args = {
            "database": "re8ch_billing",
            "sql": "grant commerce_anon to re8ch_commerce_pgrst",
            "readOnly": False,
            "approvalId": "re8ch/cloud-functions#123",
            "inventoryHash": "a" * 64,
            "idempotencyKey": "billing-write-123",
        }
        planned = OPS.postgres_admin_sql(args)
        args.update({"apply": True, "planHash": planned["planHash"]})

        calls = 0

        def execute(_sock, _sql, max_rows=100):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"command": "SET"}
            raise OPS.PgProtocolError(
                "permission denied to grant role commerce_anon",
                sqlstate="42501",
                severity="ERROR",
            )

        secret = base64.b64encode(b"not-a-real-password").decode("ascii")
        fake_socket = mock.Mock()
        with mock.patch.object(
            OPS,
            "kube_request",
            return_value={"data": {"POSTGRES_PASSWORD": secret}},
        ), mock.patch.object(OPS, "pg_connect", return_value=fake_socket), mock.patch.object(
            OPS, "pg_execute_simple", side_effect=execute
        ):
            result = OPS.postgres_admin_sql(args)

        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["error"]["sqlState"], "42501")
        self.assertIn("commerce_anon", result["error"]["message"])

    def test_protocol_error_extracts_sqlstate(self):
        payload = b"SERROR\x00VERROR\x00C42501\x00Mpermission denied\x00\x00"
        error = OPS.pg_protocol_error(payload)
        self.assertEqual(error.sqlstate, "42501")
        self.assertEqual(error.severity, "ERROR")
        self.assertEqual(str(error), "permission denied")

    def test_parameterized_protocol_keeps_secret_out_of_query_and_result(self):
        sent = []
        responses = iter([
            (b"1", b""),
            (b"2", b""),
            (b"C", b"SELECT 1\x00"),
            (b"Z", b"I"),
        ])
        secret = "wire-only-secret"
        with mock.patch.object(OPS, "pg_send_message", side_effect=lambda _sock, kind, payload=b"": sent.append((kind, payload))), \
             mock.patch.object(OPS, "pg_read_message", side_effect=lambda _sock: next(responses)):
            result = OPS.pg_execute_parameterized(
                mock.Mock(), "SELECT pg_temp.re8ch_rotate_ledger_pgrst_password($1::text)", [secret])
        parse = next(payload for kind, payload in sent if kind == b"P")
        bind = next(payload for kind, payload in sent if kind == b"B")
        self.assertNotIn(secret.encode(), parse)
        self.assertIn(b"$1", parse)
        self.assertIn(secret.encode(), bind)
        self.assertNotIn(secret, str(result))
        self.assertFalse(any(kind == b"Q" for kind, _payload in sent))

    def test_ledger_postgrest_rotation_is_fixed_brokered_and_secret_free(self):
        args = {
            "approvalId": "re8ch/service-backend#3901",
            "inventoryHash": "a" * 64,
            "idempotencyKey": "ledger-postgrest-recovery-3901",
        }
        with mock.patch.object(OPS, "_supabase_admin_password", return_value="admin-password"), \
             mock.patch.object(OPS, "ledger_postgrest_recovery_preflight", return_value={"status": "passed"}):
            planned = OPS.rotate_ledger_postgrest_credential(args)
        self.assertEqual(planned["status"], "planned")
        self.assertFalse(planned["credentialMaterialReturned"])
        self.assertNotIn("password", str(planned).lower())
        args.update({"apply": True, "planHash": planned["planHash"]})

        calls = []

        def kube(method, path, body=None, content_type="application/json"):
            calls.append((method, path, body, content_type))
            if method == "GET" and path.startswith("/api/v1/namespaces/credential-broker/secrets/"):
                raise OPS.KubeError(404, "not found")
            return {}

        fake_socket = mock.Mock()
        parameterized_calls = []
        with mock.patch.object(OPS, "_supabase_admin_password", return_value="admin-password"), \
             mock.patch.object(OPS, "ledger_postgrest_recovery_preflight", return_value={"status": "passed"}), \
             mock.patch.object(OPS, "verify_ledger_postgrest_login", return_value={"status": "verified"}), \
             mock.patch.object(OPS, "kube_request", side_effect=kube), \
             mock.patch.object(OPS.secrets, "token_urlsafe", return_value="new-ledger-password"), \
             mock.patch.object(OPS, "pg_connect", return_value=fake_socket), \
             mock.patch.object(OPS, "_validate_ledger_postgrest_invariants", return_value={"status": "passed"}), \
             mock.patch.object(OPS, "pg_execute_parameterized", side_effect=lambda sock, sql, parameters: parameterized_calls.append((sql, parameters)) or {"command": "SELECT"}), \
             mock.patch.object(OPS, "pg_execute_simple", return_value={"command": "ALTER ROLE"}) as execute:
            completed = OPS.rotate_ledger_postgrest_credential(args)

        self.assertEqual(completed["status"], "database-updated")
        self.assertTrue(completed["projectionRequired"])
        self.assertFalse(completed["credentialMaterialReturned"])
        self.assertNotIn("new-ledger-password", str(completed))
        statements = [call.args[1] for call in execute.call_args_list]
        notify_index = statements.index("NOTIFY pgrst, 'reload schema'")
        self.assertLess(statements.index("BEGIN"), notify_index)
        self.assertLess(statements.index("SET LOCAL log_statement = 'none'"), notify_index)
        self.assertLess(statements.index("SET LOCAL log_min_error_statement = 'panic'"), notify_index)
        self.assertLess(statements.index("SET LOCAL log_parameter_max_length_on_error = 0"), notify_index)
        self.assertLess(statements.index(OPS.LEDGER_POSTGREST_INVARIANT_SQL), notify_index)
        self.assertFalse(any("SET LOCAL ROLE" in statement for statement in statements))
        self.assertFalse(any(statement.startswith("ALTER ROLE") for statement in statements))
        self.assertEqual(parameterized_calls, [
            ("SELECT pg_temp.re8ch_rotate_ledger_pgrst_password($1::text)", ["new-ledger-password"])
        ])
        self.assertLess(statements.index("NOTIFY pgrst, 'reload schema'"), statements.index("COMMIT"))
        for statement in statements:
            self.assertNotIn("new-ledger-password", statement)
        created = next(call[2] for call in calls if call[0] == "POST")
        self.assertEqual(created["metadata"]["labels"]["credentials.re8ch.com/state"], "pending")
        self.assertNotIn("stringData", created)
        self.assertTrue(any(call[0] == "PATCH" and call[2]["metadata"]["labels"]["credentials.re8ch.com/state"] == "database-updated" for call in calls))

    def test_ledger_postgrest_rotation_replays_database_updated_broker_reference(self):
        args = {
            "approvalId": "re8ch/service-backend#3901",
            "inventoryHash": "a" * 64,
            "idempotencyKey": "ledger-postgrest-recovery-3901",
        }
        with mock.patch.object(OPS, "_supabase_admin_password", return_value="admin-password"), \
             mock.patch.object(OPS, "ledger_postgrest_recovery_preflight", return_value={"status": "passed"}):
            planned = OPS.rotate_ledger_postgrest_credential(args)
        args.update({"apply": True, "planHash": planned["planHash"]})
        ready = {
            "metadata": {"labels": {
                "credentials.re8ch.com/provider": "postgresql",
                "credentials.re8ch.com/database": "ledger",
                "credentials.re8ch.com/role": "ledger_pgrst",
                "credentials.re8ch.com/projection": "domain-ex-postgrest-ledger-api",
                "credentials.re8ch.com/state": "database-updated",
            }, "annotations": {
                "credentials.re8ch.com/approval-id": "re8ch/service-backend#3901",
                "credentials.re8ch.com/idempotency-key": "ledger-postgrest-recovery-3901",
                "credentials.re8ch.com/plan-hash": planned["planHash"],
                "credentials.re8ch.com/inventory-hash": "a" * 64,
            }},
            "data": {"password": base64.b64encode(b"brokered-password").decode("ascii")},
        }
        with mock.patch.object(OPS, "_supabase_admin_password", return_value="admin-password"), \
             mock.patch.object(OPS, "ledger_postgrest_recovery_preflight", return_value={"status": "passed"}), \
             mock.patch.object(OPS, "verify_ledger_postgrest_login", return_value={"status": "verified"}) as verify, \
             mock.patch.object(OPS, "kube_request", return_value=ready), \
             mock.patch.object(OPS, "pg_connect") as connect:
            replay = OPS.rotate_ledger_postgrest_credential(args)
        self.assertTrue(replay["idempotentReplay"])
        verify.assert_called_once_with("brokered-password")
        connect.assert_not_called()

    def test_ledger_postgrest_rotation_rejects_target_overrides(self):
        with self.assertRaisesRegex(ValueError, "overrides are forbidden"):
            OPS.rotate_ledger_postgrest_credential({
                "approvalId": "re8ch/service-backend#3901",
                "inventoryHash": "a" * 64,
                "idempotencyKey": "ledger-postgrest-recovery-3901",
                "host": "example.invalid",
            })

    def test_ledger_preflight_never_reads_password_hashes_and_checks_shared_cluster_boundaries(self):
        self.assertNotIn("pg_authid", OPS.LEDGER_POSTGREST_INVARIANT_SQL.lower())
        self.assertNotIn("rolpassword", OPS.LEDGER_POSTGREST_INVARIANT_SQL.lower())
        self.assertIn("pg_is_in_recovery", OPS.LEDGER_POSTGREST_INVARIANT_SQL)
        self.assertIn("other_database_sessions", OPS.LEDGER_POSTGREST_INVARIANT_SQL)
        self.assertIn("api.list_my_ledgers()", OPS.LEDGER_POSTGREST_INVARIANT_SQL)

    def test_ledger_failed_transaction_keeps_same_pending_credential_for_forward_recovery(self):
        args = {"approvalId": "re8ch/service-backend#3901", "inventoryHash": "a" * 64,
                "idempotencyKey": "ledger-postgrest-recovery-3901"}
        with mock.patch.object(OPS, "_supabase_admin_password", return_value="admin-password"), \
             mock.patch.object(OPS, "ledger_postgrest_recovery_preflight", return_value={"status": "passed"}):
            planned = OPS.rotate_ledger_postgrest_credential(args)
        args.update({"apply": True, "planHash": planned["planHash"]})
        calls = []
        def kube(method, path, body=None, content_type="application/json"):
            calls.append((method, path, body))
            if method == "GET":
                raise OPS.KubeError(404, "not found")
            return {}
        with mock.patch.object(OPS, "_supabase_admin_password", return_value="admin-password"), \
             mock.patch.object(OPS, "ledger_postgrest_recovery_preflight", return_value={"status": "passed"}), \
             mock.patch.object(OPS, "verify_ledger_postgrest_login", return_value={"status": "verified"}), \
             mock.patch.object(OPS, "kube_request", side_effect=kube), \
             mock.patch.object(OPS.secrets, "token_urlsafe", return_value="same-pending-password"), \
             mock.patch.object(OPS, "pg_connect", return_value=mock.Mock()), \
             mock.patch.object(OPS, "pg_execute_simple", side_effect=OPS.PgProtocolError("blocked", sqlstate="42501")):
            with self.assertRaises(OPS.PgProtocolError):
                OPS.rotate_ledger_postgrest_credential(args)
        self.assertTrue(any(call[0] == "POST" for call in calls))
        self.assertFalse(any(call[0] in {"PATCH", "DELETE"} for call in calls))


if __name__ == "__main__":
    unittest.main()
