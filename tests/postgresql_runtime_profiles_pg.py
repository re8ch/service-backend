"""Run both fixed profiles against a new disposable loopback PostgreSQL cluster.

Requires pg_config/initdb/pg_ctl and the provider's psycopg dependency. Never
accepts a production DSN or reads a credential projection.
"""

import importlib.util, sys, subprocess, tempfile, pathlib, socket, json
import psycopg

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "clusters/re8ch/components/ai-operations"))
sys.path.insert(0, str(root / "operations/cloud-platform"))
spec = importlib.util.spec_from_file_location(
    "profile_provider",
    root / "platform/apps/postgresql-provider/postgresql_provider.py",
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
bin = pathlib.Path(
    subprocess.check_output(["pg_config", "--bindir"], text=True).strip()
)
with tempfile.TemporaryDirectory(prefix="runtime-profile-pg-") as directory:
    d = pathlib.Path(directory) / "data"
    subprocess.run(
        [
            str(bin / "initdb"),
            "-D",
            str(d),
            "-A",
            "trust",
            "-U",
            "postgres",
            "--no-locale",
            "-E",
            "UTF8",
        ],
        check=True,
        capture_output=True,
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    subprocess.run(
        [
            str(bin / "pg_ctl"),
            "-D",
            str(d),
            "-l",
            str(pathlib.Path(directory) / "server.log"),
            "-o",
            f"-F -h 127.0.0.1 -p {port} -k ''",
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
    )
    try:

        def connect(database, user="postgres"):
            c = psycopg.connect(
                host="127.0.0.1", port=port, dbname=database, user=user, autocommit=True
            )
            return c

        with connect("postgres") as c:
            c.execute("CREATE DATABASE re8ch_billing")
        with connect("re8ch_billing") as c:
            c.execute(
                "CREATE SCHEMA bifurcate; CREATE SCHEMA bifurcate_api; CREATE SCHEMA tenant_runtime; CREATE TABLE tenant_runtime.operations(id integer PRIMARY KEY, outcome text); CREATE TABLE tenant_runtime.unrelated(id integer); CREATE VIEW bifurcate.active_mcp_catalog AS SELECT 1 AS fixture; CREATE FUNCTION bifurcate_api.claim_mcp_catalog_projection_events(integer) RETURNS integer LANGUAGE SQL AS 'SELECT 1'; REVOKE ALL ON SCHEMA bifurcate,bifurcate_api,tenant_runtime FROM PUBLIC; REVOKE ALL ON ALL FUNCTIONS IN SCHEMA bifurcate_api FROM PUBLIC"
            )
        provider = object.__new__(m.Pigsty)
        provider.connect = connect
        with connect("re8ch_billing") as c:
            targets = [
                "bifurcate.active_mcp_catalog",
                "tenant_runtime.operations",
                "tenant_runtime.unrelated",
            ]
            ids = [
                c.execute("SELECT %s::regclass::oid", (target,)).fetchone()[0]
                for target in targets
            ]
            fn = c.execute(
                "SELECT 'bifurcate_api.claim_mcp_catalog_projection_events(integer)'::regprocedure::oid"
            ).fetchone()[0]
        for name, profile in m.INDEPENDENT_RUNTIME_PROFILES.items():
            provider.ensure_independent_runtime(name, "disposable-fixture-password")
            role = profile["role"]
            with connect("re8ch_billing", role) as c:
                expected = name == "catalog-read-adapter"
                row = c.execute(
                    "SELECT has_table_privilege(current_user,%s,'SELECT'),has_table_privilege(current_user,%s,'SELECT'),has_table_privilege(current_user,%s,'INSERT'),has_table_privilege(current_user,%s,'UPDATE'),has_table_privilege(current_user,%s,'DELETE'),has_table_privilege(current_user,%s,'SELECT'),has_function_privilege(current_user,%s,'EXECUTE')",
                    (ids[0], ids[1], ids[1], ids[1], ids[1], ids[2], fn),
                ).fetchone()
                assert row == (
                    expected,
                    not expected,
                    not expected,
                    not expected,
                    False,
                    False,
                    False,
                ), (name, row)
                if expected:
                    assert c.execute(
                        "SELECT * FROM bifurcate.active_mcp_catalog"
                    ).fetchone() == (1,)
                else:
                    c.execute(
                        "INSERT INTO tenant_runtime.operations VALUES(1,'pending')"
                    )
                    c.execute(
                        "UPDATE tenant_runtime.operations SET outcome='complete' WHERE id=1"
                    )
                flags = c.execute(
                    "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolinherit FROM pg_roles WHERE rolname=current_user"
                ).fetchone()
                assert flags == (False,) * 6
            with connect("re8ch_billing") as c:
                c.execute(
                    psycopg.sql.SQL(
                        "GRANT SELECT ON tenant_runtime.unrelated TO {}"
                    ).format(psycopg.sql.Identifier(role))
                )
            provider.ensure_independent_runtime(name, "disposable-fixture-password")
            with connect("re8ch_billing", role) as c:
                assert c.execute(
                    "SELECT has_table_privilege(current_user,%s,'SELECT')", (ids[2],)
                ).fetchone() == (False,)
        with connect("re8ch_billing") as c:
            c.execute("COMMENT ON ROLE runtime_source_broker IS 'not-provider-owned'")
        try:
            provider.ensure_independent_runtime(
                "runtime-source-broker", "another-fixture-password"
            )
        except PermissionError:
            pass
        else:
            raise AssertionError("foreign role was taken over")
        try:
            provider.suspend_independent_runtime("runtime-source-broker")
        except PermissionError:
            pass
        else:
            raise AssertionError("foreign role was suspended")
        with connect("re8ch_billing") as c:
            assert c.execute(
                "SELECT rolcanlogin FROM pg_roles WHERE rolname='runtime_source_broker'"
            ).fetchone() == (True,)
        print(
            json.dumps(
                {
                    "outcome": "passed",
                    "database": "disposable local PostgreSQL",
                    "profiles": 2,
                    "checks": [
                        "real view read",
                        "source ledger insert/update",
                        "unrelated table denial",
                        "delete denial",
                        "outbox function denial",
                        "no privileged role flags or inheritance",
                        "drift privilege removal",
                        "foreign role refusal",
                    ],
                }
            )
        )
    finally:
        subprocess.run(
            [str(bin / "pg_ctl"), "-D", str(d), "-m", "immediate", "-w", "stop"],
            check=True,
            capture_output=True,
        )
