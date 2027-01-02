import base64
import importlib.util
import inspect
import json
import sys
import types
import urllib.error

import pytest
from pathlib import Path


ROOT = Path(__file__).parents[1]
CONTROL = ROOT / "clusters/re8ch/components/ai-operations/tenant_control_controller.py"
control_spec = importlib.util.spec_from_file_location("tenant_control_controller", CONTROL)
control = importlib.util.module_from_spec(control_spec)
control_spec.loader.exec_module(control)
sys.modules["tenant_control_controller"] = control
MODULE = ROOT / "platform/apps/postgresql-provider/postgresql_provider.py"
provider_spec = importlib.util.spec_from_file_location("postgresql_provider", MODULE)
provider = importlib.util.module_from_spec(provider_spec)
provider_spec.loader.exec_module(provider)


class FakeKube:
    def __init__(self):
        self.secrets = {
            "mcp-catalog-database": {"metadata": {"labels": {}}, "data": {}},
            "re8ch-commerce-db-credentials": {"metadata": {"labels": {}, "annotations": {}}, "data": {}},
        }
        self.status = None

    def get(self, plural, name, namespace=None, api=None):
        if plural == "services":
            return {"spec": {"clusterIP": "10.0.0.10"}}
        if plural == "secrets" and name in self.secrets:
            return self.secrets[name]
        raise urllib.error.HTTPError("https://kube", 404, "not found", {}, None)

    def create(self, plural, value, namespace=None, api=None):
        assert plural == "secrets" and namespace == "credential-broker"
        encoded = {key: base64.b64encode(item.encode()).decode() for key, item in value["stringData"].items()}
        self.secrets[value["metadata"]["name"]] = {"metadata": value["metadata"], "data": encoded}
        return self.secrets[value["metadata"]["name"]]

    def patch(self, plural, name, value, namespace=None, api=None):
        assert plural == "secrets" and namespace in {"credential-broker", "tenant-infrastructure", "re8ch-default"}
        secret = self.secrets[name]
        secret["metadata"]["labels"].update(value["metadata"].get("labels", {}))
        secret["metadata"].setdefault("annotations", {}).update(value["metadata"].get("annotations", {}))
        for key, item in value.get("stringData", {}).items():
            secret["data"][key] = base64.b64encode(item.encode()).decode()
        return secret

    def patch_status(self, plural, name, value, namespace=None):
        self.status = value


class FakePigsty:
    calls = []

    def __init__(self, kube):
        pass

    def ensure(self, database, role, password, extensions):
        self.calls.append(("ensure", database, role, bool(password), tuple(extensions)))

    def ensure_catalog_runtime(self, role, password):
        self.calls.append(("ensure_catalog_runtime", role, bool(password)))

    def ensure_independent_runtime(self, name, password):
        self.calls.append(("ensure_independent_runtime", name, bool(password)))

    def suspend_independent_runtime(self, name):
        self.calls.append(("suspend_independent_runtime", name))

    def verify_database(self, database):
        self.calls.append(("verify_database", database))

    def ensure_service(self, database, role, password):
        self.ensure(database, role, password, [])

    def login(self, role, enabled):
        self.calls.append(("login", role, enabled))

    def drop(self, database, role):
        self.calls.append(("drop", database, role))


def instance(tenant="acme", name="orders", lifecycle="Requested", parameters=None):
    if parameters is None:
        parameters = {"storageGiB": 20}
    return {"metadata": {"name": name, "namespace": tenant, "uid": "uid-123", "generation": 1,
                         "annotations": {"credentials.re8ch.com/rotation": "1"},
                         "labels": {"tenancy.re8ch.com/tenant": tenant}},
            "spec": {"tenantRef": tenant, "serviceClass": provider.SERVICE_CLASS, "plan": "standard",
                     "lifecycle": lifecycle, "parameters": parameters}}


def test_tenant_database_is_deterministic_and_credential_is_opaque():
    kube = FakeKube(); FakePigsty.calls = []
    provider.reconcile(kube, instance(), FakePigsty)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"]["accessRef"].startswith("credential://postgresql/acme/")
    assert kube.status["access"]["databaseRef"].startswith("pigsty://pg-re8ch/t_acme_orders_")
    serialized = json.dumps(kube.status).lower()
    assert "password" not in serialized and "host" not in serialized
    assert FakePigsty.calls[0][0] == "ensure"


def test_suspend_and_delete_use_pigsty_role_and_database_lifecycle():
    kube = FakeKube(); FakePigsty.calls = []
    ready = instance(); provider.reconcile(kube, ready, FakePigsty)
    provider.reconcile(kube, instance(lifecycle="Suspended"), FakePigsty)
    assert kube.status["phase"] == "Suspended" and FakePigsty.calls[-1][0] == "login"
    provider.reconcile(kube, instance(lifecycle="Deleting"), FakePigsty)
    assert kube.status["phase"] == "Deleted" and FakePigsty.calls[-1][0] == "drop"


def test_re8ch_authority_verifies_existing_database_binding_without_provisioning():
    kube = FakeKube(); FakePigsty.calls = []
    provider.reconcile(kube, instance("re8ch", "pg-re8ch", parameters={}), FakePigsty)
    assert kube.status is None
    assert FakePigsty.calls == [("verify_database", "re8ch_commerce")]
    assert kube.secrets["re8ch-commerce-db-credentials"]["metadata"]["annotations"] == {
        "re8ch.com/database-state": "Ready",
    }


def test_admin_authorities_are_left_to_official_supabase_mcp_reconciler():
    for name in ("pg-identity", "pg-billing"):
        kube = FakeKube(); FakePigsty.calls = []
        provider.reconcile(kube, instance("admin", name, parameters={}), FakePigsty)
        assert kube.status is None
        assert FakePigsty.calls == []


def test_catalog_runtime_uses_fixed_existing_database_profile_and_broker_url():
    kube = FakeKube(); FakePigsty.calls = []
    value = instance("platform", "mcp-catalog-runtime", parameters={"profile": provider.CATALOG_RUNTIME_PROFILE})
    provider.reconcile(kube, value, FakePigsty)
    assert kube.status["phase"] == "Ready"
    assert kube.status["access"]["databaseRef"] == "pigsty://pg-re8ch/re8ch_billing"
    assert kube.status["access"]["privilegeProfile"] == provider.CATALOG_RUNTIME_PROFILE
    secret = kube.secrets["postgresql-mcp-catalog-runtime"]
    assert secret["metadata"]["labels"]["credentials.re8ch.com/type"] == "catalog-runtime"
    assert secret["metadata"]["labels"]["credentials.re8ch.com/rotation"] == "1"
    assert base64.b64decode(secret["data"]["MCP_CATALOG_DATABASE_URL"]).decode().startswith(
        "postgresql://mcp_catalog_runtime:")
    assert "MCP_CATALOG_DATABASE_URL" not in json.dumps(kube.status)
    projection = kube.secrets["mcp-catalog-database"]
    assert set(projection["data"]) == {"MCP_CATALOG_DATABASE_URL"}
    assert FakePigsty.calls == [("ensure_catalog_runtime", "mcp_catalog_runtime", True)]


def test_catalog_runtime_rejects_privilege_parameters_and_deletion():
    kube = FakeKube()
    for parameters in ({"profile": provider.CATALOG_RUNTIME_PROFILE, "schema": "public"}, {}):
        try:
            provider.reconcile(kube, instance("platform", "mcp-catalog-runtime", parameters=parameters), FakePigsty)
        except PermissionError:
            pass
        else:
            raise AssertionError("Catalog runtime accepted privilege input")


def test_independent_runtime_profiles_commit_before_projection_and_are_opaque():
    for name, profile in provider.INDEPENDENT_RUNTIME_PROFILES.items():
        kube = FakeKube(); FakePigsty.calls = []
        kube.secrets[name + "-database"] = {"metadata": {"labels": {}}, "data": {}}
        value = instance("platform", name, parameters={"profile": profile["profile"]})
        provider.reconcile(kube, value, FakePigsty)
        assert FakePigsty.calls == [("ensure_independent_runtime", name, True)]
        assert kube.status["phase"] == "Ready"
        assert kube.status["access"]["accessRef"] == "credential://postgresql/platform/" + name
        assert kube.status["access"]["privilegeProfile"] == profile["profile"]
        assert set(kube.secrets[name + "-database"]["data"]) == {profile["key"]}
        assert not {"password", "username", profile["key"]} & set(kube.status["access"])
        first = kube.secrets[name + "-database"]["data"][profile["key"]]
        provider.reconcile(kube, value, FakePigsty)
        assert kube.secrets[name + "-database"]["data"][profile["key"]] == first
        value["metadata"]["annotations"]["credentials.re8ch.com/rotation"] = "2"
        provider.reconcile(kube, value, FakePigsty)
        assert kube.secrets[name + "-database"]["data"][profile["key"]] != first


def test_independent_runtime_database_failure_never_publishes_consumer_url():
    class RejectPigsty(FakePigsty):
        def ensure_independent_runtime(self, name, password):
            raise PermissionError("database denied")
    name = "runtime-source-broker"
    kube = FakeKube()
    kube.secrets[name + "-database"] = {"metadata": {"labels": {}}, "data": {}}
    value = instance("platform", name, parameters={"profile": provider.INDEPENDENT_RUNTIME_PROFILES[name]["profile"]})
    try:
        provider.reconcile(kube, value, RejectPigsty)
    except PermissionError:
        pass
    else:
        raise AssertionError("failed DB grant was accepted")
    assert not kube.secrets[name + "-database"]["data"] and kube.status is None


def test_independent_runtime_rejects_privilege_input_and_suspends_without_minting():
    for name, profile in provider.INDEPENDENT_RUNTIME_PROFILES.items():
        for tenant, parameters, lifecycle in [("acme", {"profile": profile["profile"]}, "Requested"),
                                               ("platform", {"profile": profile["profile"], "schema": "public"}, "Requested"),
                                               ("platform", {"profile": profile["profile"]}, "Deleting")]:
            kube = FakeKube(); FakePigsty.calls = []
            try:
                provider.reconcile(kube, instance(tenant, name, lifecycle, parameters), FakePigsty)
            except PermissionError:
                pass
            else:
                raise AssertionError("unbounded runtime profile accepted")
            assert not FakePigsty.calls
            assert "postgresql-" + name not in kube.secrets
        kube = FakeKube(); FakePigsty.calls = []
        provider.reconcile(kube, instance("platform", name, "Suspended", {"profile": profile["profile"]}), FakePigsty)
        assert FakePigsty.calls == [("suspend_independent_runtime", name)]
        assert "postgresql-" + name not in kube.secrets


def test_catalog_runtime_sql_profile_cannot_mutate_catalog_authority():
    source = inspect.getsource(provider.Pigsty.ensure_catalog_runtime)
    assert "active_mcp_catalog" in source
    assert "claim_mcp_catalog_projection_events" in source
    assert "ack_mcp_catalog_projection_event" in source
    assert "request_mcp_catalog_registration" not in source
    assert "transition_mcp_catalog_registration" not in source
    assert "activate_mcp_catalog_revision" not in source
    assert "NOINHERIT" in source and "CONNECTION LIMIT 20" in source
    assert not {"NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE", "NOREPLICATION"} & set(source.split())
    assert "PASSWORD %s" not in source
    assert "sql.Literal(password)" in source
    assert provider.CATALOG_RUNTIME_ROLE == "mcp_catalog_runtime"
    assert "tool_registrations_runtime_read" in provider.CATALOG_RUNTIME_TENANT_AUTHORIZATION_SQL
    assert "tool_registrations_runtime_insert" in provider.CATALOG_RUNTIME_TENANT_AUTHORIZATION_SQL


def test_pigsty_connection_uses_stable_application_name(monkeypatch):
    calls = []

    class Connection:
        autocommit = False

    connection = Connection()
    monkeypatch.setitem(sys.modules, "psycopg", types.SimpleNamespace(
        connect=lambda **kwargs: calls.append(kwargs) or connection,
    ))
    pigsty = provider.Pigsty.__new__(provider.Pigsty)
    pigsty.host, pigsty.port, pigsty.user, pigsty.password = "db", "5432", "role", "password"
    assert pigsty.connect("re8ch_billing") is connection
    assert connection.autocommit is True
    assert calls == [{
        "host": "db", "port": "5432", "user": "role", "password": "password",
        "dbname": "re8ch_billing", "connect_timeout": 10,
        "application_name": "re8ch-postgresql-provider",
    }]


def test_parameter_and_identity_guards():
    assert provider.validate_parameters({"storageGiB": 20, "extensions": ["pgcrypto"]})["backupClass"] == "pigsty-pitr"
    for value in ({"storageGiB": 0}, {"storageGiB": 20, "extensions": ["file_fdw"]}, {"storageGiB": 20, "password": "x"}):
        try:
            provider.validate_parameters(value)
        except PermissionError:
            pass
        else:
            raise AssertionError("unsafe PostgreSQL parameters accepted")
    database, role = provider.database_identity("admin", "pg-re8ch", "uid")
    assert database.startswith("t_admin_pg_re8ch_") and role.endswith("_owner")


def test_provider_is_not_an_mcp_server_or_catalog_registrant():
    source = MODULE.read_text()
    assert "postgresql_provider_status" not in source
    assert "def register(" not in source
    assert 'self.path in {"/livez", "/readyz"}' in source


def test_query_target_is_bound_to_service_and_current_generation():
    import hashlib
    import pytest
    ref = "acme/demo/orders"
    item = instance(name="db-" + hashlib.sha256(ref.encode()).hexdigest()[:32])
    kube = FakeKube()
    provider.reconcile(kube, item, FakePigsty)
    item["status"] = kube.status
    kube.list = lambda _: [item]
    assert provider.query_target(kube, "acme", ref)[:2] == provider.database_identity(
        "acme", item["metadata"]["name"], item["metadata"]["uid"])
    with pytest.raises(PermissionError):
        provider.query_target(kube, "other", ref)
    with pytest.raises(ValueError):
        provider.query_target(kube, "acme", "acme/demo/other")
    item["metadata"]["generation"] += 1
    with pytest.raises(PermissionError):
        provider.query_target(kube, "acme", ref)


def test_personal_database_quota_and_usage():
    import pytest
    owner = "personal-11111111-1111-1111-1111-111111111111"
    kube = FakeKube()
    first = instance(owner, parameters={"storageGiB": 1})
    first["metadata"]["creationTimestamp"] = "2026-01-01"
    second = instance(owner, "another", parameters={"storageGiB": 1})
    second["metadata"].update(creationTimestamp="2026-01-02", uid="uid-456")
    kube.list = lambda _: [second, first]
    with pytest.raises(PermissionError, match="1 GiB"):
        provider.reconcile(kube, instance(owner), FakePigsty)
    with pytest.raises(PermissionError, match="one active"):
        provider.reconcile(kube, second, FakePigsty)

    class Metered(FakePigsty):
        def personal_usage(self, database, role):
            return 1 << 30

    provider.reconcile(kube, first, Metered)
    access = kube.status["access"]
    assert access["quotaExceeded"] and access["usageBytes"] == access["quotaBytes"] == 1 << 30
    assert access["connectionLimit"] == 4


def test_service_query_statement_scope():
    import pytest
    pytest.importorskip("pglast")
    assert provider.query_kind("create table app(id int)") == "CreateStmt"
    assert provider.query_kind("select count(*) from app") == "SelectStmt"
    for stmt in ("alter role app password 'x'", "select 1; select 2", "do $$begin end$$",
                 "select * from pg_catalog.pg_roles", "select pg_sleep(1)", "drop database app"):
        with pytest.raises((PermissionError, ValueError)):
            provider.query_kind(stmt)


def test_public_metadata_is_scoped_to_simple_reads():
    import pytest
    pytest.importorskip("pglast")
    for sql in (
        "SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='public' ORDER BY table_name,ordinal_position",
        "select table_name from information_schema.tables where table_schema='public'",
        "select data_type from information_schema.columns where table_schema='public' and table_name='demo'",
    ):
        assert provider.query_kind(sql) == "SelectStmt"
    for sql in (
        "select table_name from information_schema.tables",
        "select table_name from information_schema.tables where table_schema='private'",
        "select table_name from information_schema.tables where table_schema='public' or true",
        "select table_name from information_schema.tables as t(table_schema) where table_schema='public'",
        "select table_name from information_schema.views where table_schema='public'",
        "select (select rolname from pg_catalog.pg_roles) from information_schema.tables where table_schema='public'",
        "select table_name from information_schema.tables where table_schema='public' for update",
        "delete from information_schema.tables where table_schema='public'",
    ):
        with pytest.raises(PermissionError):
            provider.query_kind(sql)


def test_public_metadata_on_disposable_postgres(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess
    import pytest
    pytest.importorskip("pglast")
    pytest.importorskip("psycopg")
    if os.geteuid() == 0 or not all(shutil.which(name) for name in ("initdb", "pg_ctl", "createuser")):
        pytest.skip("requires local non-root PostgreSQL tools")
    import tempfile
    with tempfile.TemporaryDirectory(prefix="dbtest-", dir="/tmp") as sock:
        monkeypatch.setenv("PGHOST", sock)
        monkeypatch.setenv("PGPORT", "55172")
        monkeypatch.setenv("PIGSTY_PRIMARY_HOST", sock)
        monkeypatch.setenv("PIGSTY_PRIMARY_PORT", "55172")
        db = str(tmp_path / "db")
        subprocess.run(["initdb", "-D", db, "-U", "postgres", "-A", "trust", "--no-locale", "-E", "UTF8"], check=True)
        subprocess.run(["pg_ctl", "-D", db, "-l", str(tmp_path / "log"), "-o",
                        f"-c listen_addresses='' -k {sock} -p 55172", "-w", "start"], check=True)
        try:
            subprocess.run(["createuser", "-U", "postgres", "-h", sock, "-p", "55172", "-d", "-r", "provision"], check=True)
            pigsty = provider.Pigsty.__new__(provider.Pigsty)
            pigsty.host, pigsty.port, pigsty.user, pigsty.password = sock, "55172", "provision", ""
            pigsty.ensure_service("sample", "app", "test")
            target = ("sample", "app", "test", 2**30)
            provider.run_query(target, "create table demo(id int, label text)")
            with pigsty.connect("sample") as conn:
                conn.execute("create schema hidden")
                conn.execute("create table hidden.other(id int)")
                conn.execute("grant usage on schema hidden to app")
                conn.execute("grant select on hidden.other to app")
            for view, projection, order, expected in [
                ("tables", "table_name", "table_name", [["demo"]]),
                ("columns", "table_name,column_name", "table_name,ordinal_position", [["demo", "id"], ["demo", "label"]]),
            ]:
                sql = f"SELECT {projection} FROM information_schema.{view} WHERE table_schema='public' ORDER BY {order}"
                assert json.loads(provider.run_query(target, sql))["rows"] == expected
                with pytest.raises(PermissionError):
                    provider.run_query(target, sql.replace("'public'", "'hidden'"))
        finally:
            subprocess.run(["pg_ctl", "-D", db, "-m", "fast", "-w", "stop"], check=True)


def test_tenant_database_lifecycle_without_superuser(tmp_path):
    import os
    import shutil
    import subprocess
    import tempfile
    import pytest
    psycopg = pytest.importorskip("psycopg")
    if os.geteuid() == 0 or not all(shutil.which(name) for name in ("initdb", "pg_ctl", "createuser")):
        pytest.skip("requires local non-root PostgreSQL tools")
    with tempfile.TemporaryDirectory(prefix="dbtest-", dir="/tmp") as sock:
        db = str(tmp_path / "db")
        subprocess.run(["initdb", "-D", db, "-U", "postgres", "-A", "trust", "--no-locale", "-E", "UTF8"], check=True)
        subprocess.run(["pg_ctl", "-D", db, "-l", str(tmp_path / "log"), "-o",
                        f"-c listen_addresses='' -k {sock} -p 55173", "-w", "start"], check=True)
        try:
            subprocess.run(["createuser", "-U", "postgres", "-h", sock, "-p", "55173", "-d", "-r", "provision"], check=True)
            pigsty = provider.Pigsty.__new__(provider.Pigsty)
            pigsty.host, pigsty.port, pigsty.user, pigsty.password = sock, "55173", "provision", ""
            pigsty.ensure("books", "books_owner", "first", [])
            pigsty.ensure("books", "books_owner", "second", [])
            with pigsty.connect("postgres") as conn:
                assert conn.execute("SELECT datdba::regrole::text FROM pg_database WHERE datname='books'").fetchone() == ("books_owner",)
                assert conn.execute("SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin "
                                    "FROM pg_roles WHERE rolname='books_owner'").fetchone() == (False,) * 5 + (True,)
            with psycopg.connect(host=sock, port="55173", user="books_owner", dbname="books") as owner:
                owner.execute("CREATE SCHEMA books")
            pigsty.login("books_owner", False)
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(host=sock, port="55173", user="books_owner", dbname="books")
            pigsty.drop("books", "books_owner")
            with pigsty.connect("postgres") as conn:
                assert conn.execute("SELECT count(*) FROM pg_roles WHERE rolname='books_owner'").fetchone() == (0,)
                assert conn.execute("SELECT count(*) FROM pg_database WHERE datname='books'").fetchone() == (0,)
            subprocess.run(["createuser", "-U", "postgres", "-h", sock, "-p", "55173", "-d", "elevated"], check=True)
            with pytest.raises(PermissionError):
                pigsty.ensure("other", "elevated", "test", [])
        finally:
            subprocess.run(["pg_ctl", "-D", db, "-m", "fast", "-w", "stop"], check=True)


def test_tenant_database_sql_needs_no_superuser_attributes():
    source = inspect.getsource(provider.Pigsty.ensure)
    assert not any(word in source for word in ("NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE", "NOREPLICATION"))


class ProjectionKube:
    destination = ("secrets", "compocv-db", "re8ch-compocv")

    def __init__(self, labels=None, denied=False):
        self.target = None if labels is None else {"metadata": {"labels": dict(labels)}}
        self.denied, self.patches, self.status = denied, 0, None
        self.broker = FakeKube()

    def get(self, plural, name, namespace=None, api=None):
        if namespace == "credential-broker":
            return self.broker.get(plural, name, namespace, api)
        assert (plural, name, namespace) == self.destination
        if self.denied or self.target is None:
            raise urllib.error.HTTPError("https://kube", 403 if self.denied else 404, "refused", {}, None)
        return self.target

    def create(self, plural, value, namespace=None, api=None):
        return self.broker.create(plural, value, namespace, api)

    def patch(self, plural, name, value, namespace=None, api=None):
        assert (plural, name, namespace) == self.destination
        self.patches += 1
        self.target["metadata"]["labels"].update(value["metadata"]["labels"])
        self.target["data"] = {key: base64.b64encode(item.encode()).decode() for key, item in value["stringData"].items()}

    def patch_status(self, plural, name, value, namespace=None):
        self.status = value


PROJECTION_LABELS = {"credentials.re8ch.com/provider": "postgresql", "credentials.re8ch.com/tenant": "re8ch",
                     "credentials.re8ch.com/type": "tenant-database-projection"}


def reviewed_database(name="compocv-db"):
    return {"metadata": {"name": name, "namespace": "re8ch-default", "uid": "uid-compocv", "generation": 1,
                         "labels": {"tenancy.re8ch.com/tenant": "re8ch"}},
            "spec": {"tenantRef": "re8ch", "serviceClass": provider.SERVICE_CLASS, "lifecycle": "Requested",
                     "parameters": {"storageGiB": 5}}}


def test_reviewed_database_credential_reaches_its_workload_once():
    kube = ProjectionKube(PROJECTION_LABELS)
    provider.reconcile(kube, reviewed_database(), FakePigsty)
    provider.reconcile(kube, reviewed_database(), FakePigsty)
    data = {key: base64.b64decode(value).decode() for key, value in kube.target["data"].items()}
    assert set(data) == {"username", "password", "host", "port", "database", "uri"}
    uri = provider.urllib.parse.urlsplit(data["uri"])
    assert (uri.username, provider.urllib.parse.unquote(uri.password), uri.hostname, str(uri.port), uri.path) == (
        data["username"], data["password"], data["host"], data["port"], "/" + data["database"])
    assert kube.patches == 1
    assert kube.status["phase"] == "Ready" and kube.status["access"]["projectionReady"] is True
    assert data["password"] not in json.dumps(kube.status)


def test_projection_never_takes_over_a_secret_or_fails_the_database():
    for kube in (ProjectionKube(), ProjectionKube(denied=True), ProjectionKube({}),
                 ProjectionKube(PROJECTION_LABELS | {"credentials.re8ch.com/tenant": "other"})):
        provider.reconcile(kube, reviewed_database(), FakePigsty)
        assert kube.patches == 0
        assert kube.status["phase"] == "Ready" and kube.status["access"]["projectionReady"] is False


def test_unreviewed_database_is_not_projected():
    kube = ProjectionKube(PROJECTION_LABELS)
    provider.reconcile(kube, reviewed_database("other-db"), FakePigsty)
    assert kube.patches == 0 and "projectionReady" not in kube.status["access"]


def test_reconcile_loop_survives_a_failed_pass(monkeypatch):
    class Stop(BaseException):
        pass

    passes = []

    def run_once(_kube):
        passes.append(1)
        if len(passes) == 1:
            raise RuntimeError("Kubernetes API remained unavailable after retries")

    def sleep(_seconds):
        if len(passes) == 2:
            raise Stop

    monkeypatch.setattr(provider, "run_once", run_once)
    monkeypatch.setattr(provider.time, "sleep", sleep)
    monkeypatch.setattr(provider, "LAST_PASS", 0)
    try:
        provider._loop(None)
    except Stop:
        pass
    assert len(passes) == 2
    assert provider.LAST_PASS > 0


def test_liveness_fails_only_when_the_loop_is_stale(monkeypatch):
    class Request:
        def __init__(self, path):
            self.path, self.code = path, None

        def send_response(self, code):
            self.code = code

        def send_error(self, code, _message=None):
            self.code = code

        def end_headers(self):
            pass

    def probe(path):
        request = Request(path)
        provider.Handler.do_GET(request)
        return request.code

    now = provider.time.monotonic()
    monkeypatch.setattr(provider, "LAST_PASS", now)
    assert probe("/livez") == 200
    monkeypatch.setattr(provider, "LAST_PASS", now - provider.LOOP_STALE_SECONDS - 1)
    assert probe("/livez") == 503
    assert probe("/readyz") == 200


@pytest.mark.parametrize("name", ["bzops-issuer", "bzops-issuer-runtime"])
def test_bzops_issuer_projection_is_scoped_and_idempotent(name):
    kube = ProjectionKube(PROJECTION_LABELS)
    kube.destination = ("secrets", name + "-db", "re8ch-bzops")
    instance = reviewed_database(name)
    instance["metadata"]["uid"] = "uid-bzops"
    for _ in range(2):
        provider.reconcile(kube, instance, FakePigsty)
    assert kube.patches == 1
    assert kube.status["access"]["projectionReady"] is True
    assert kube.target["metadata"]["labels"]["credentials.re8ch.com/instance"] == "uid-bzops"
    assert "uri" in kube.target["data"]


def test_farseer_projection_is_tenant_scoped_and_idempotent():
    kube = ProjectionKube(PROJECTION_LABELS)
    kube.destination = ("secrets", "farseer-db", "re8ch-farseer")
    instance = reviewed_database("farseer-db")
    instance["metadata"]["uid"] = "uid-farseer"
    for _ in range(2):
        provider.reconcile(kube, instance, FakePigsty)
    assert kube.patches == 1
    assert kube.status["access"]["projectionReady"] is True
    assert set(kube.target["data"]) == {"username", "password", "host", "port", "database", "uri"}
    assert ("other", "farseer-db") not in provider.TENANT_DATABASE_PROJECTIONS
    wrong_owner = ProjectionKube({**PROJECTION_LABELS, "credentials.re8ch.com/tenant": "other"})
    wrong_owner.destination = kube.destination
    provider.reconcile(wrong_owner, instance, FakePigsty)
    assert wrong_owner.patches == 0 and wrong_owner.status["access"]["projectionReady"] is False
