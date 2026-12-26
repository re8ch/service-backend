import importlib.util
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ledger_postgrest_project",
    ROOT / "operations/host-ops/ledger-postgrest-project.py",
)
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)


CONFIG = """db-uri = "postgres://ledger_pgrst:old@10.181.22.128:5432/ledger"
db-schemas = "api"
db-anon-role = "web_anon"
db-pool = 16
db-channel-enabled = true
jwt-secret = "preserve-me"
server-host = "10.181.22.186"
server-port = 3014
openapi-mode = "follow-privileges"
log-level = "info"
"""


def test_atomic_projection_preserves_contract_mode_and_noncredential_config(tmp_path):
    path = tmp_path / "ledger-api.conf"
    path.write_text(CONFIG)
    path.chmod(0o640)
    rendered = HELPER.render_config(CONFIG, "p" * 64)
    HELPER.atomic_install(path, rendered)
    observed = path.read_text()
    assert 'db-uri = "postgres://ledger_pgrst:' + "p" * 64 + '@10.250.0.128:5432/ledger"' in observed
    assert 'jwt-secret = "preserve-me"' in observed
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert not list(tmp_path.glob(".ledger-api.conf.*"))


@pytest.mark.parametrize("drift", ["schema", "host", "duplicate-uri", "symlink"])
def test_projection_rejects_config_contract_drift(tmp_path, drift):
    path = tmp_path / "ledger-api.conf"
    content = CONFIG
    if drift == "schema":
        content = content.replace('db-schemas = "api"', 'db-schemas = "public"')
    elif drift == "host":
        content = content.replace('server-host = "10.181.22.186"', 'server-host = "0.0.0.0"')
    elif drift == "duplicate-uri":
        content += 'db-uri = "postgres://other"\n'
    path.write_text(content)
    if drift == "symlink":
        target = tmp_path / "target"
        path.rename(target)
        path.symlink_to(target)
    with pytest.raises(HELPER.ProjectionError):
        rendered = HELPER.render_config(path.read_text(), "p" * 64)
        HELPER.atomic_install(path, rendered)


def test_project_orders_fresh_login_install_restart_and_http(monkeypatch, tmp_path):
    path = tmp_path / "ledger-api.conf"
    path.write_text(CONFIG)
    events = []

    def login(password):
        assert password == "p" * 64
        events.append("fresh-login")

    def install(target, content):
        assert target == path and "preserve-me" in content
        events.append("install")

    def command(argv, **kwargs):
        assert argv in (["/usr/bin/systemctl", "restart", HELPER.SERVICE],
                        ["/usr/bin/systemctl", "is-active", "--quiet", HELPER.SERVICE])
        events.append("restart" if argv[1] == "restart" else "active")
        return ""

    monkeypatch.setattr(HELPER, "verify_fresh_login", login)
    monkeypatch.setattr(HELPER, "atomic_install", install)
    monkeypatch.setattr(HELPER, "run_fixed", command)
    monkeypatch.setattr(HELPER, "verify_http", lambda: events.append("http") or 200)
    result = HELPER.project("p" * 64, config_path=path)
    assert events == ["fresh-login", "install", "restart", "active", "http"]
    assert result == {
        "status": "verified",
        "configPath": "/etc/postgrest/ledger-api.conf",
        "service": "postgrest-ledger-api.service",
        "freshLoginVerified": True,
        "httpStatus": 200,
        "pgrst002": False,
    }


def test_fresh_login_uses_password_only_in_child_environment(monkeypatch):
    observed = {}

    def run(argv, **kwargs):
        observed.update(argv=argv, kwargs=kwargs)
        return subprocess.CompletedProcess(argv, 0, "ledger_pgrst|ledger\n", "")

    monkeypatch.setattr(HELPER.subprocess, "run", run)
    password = "p" * 64
    HELPER.verify_fresh_login(password)
    assert password not in " ".join(observed["argv"])
    assert observed["kwargs"]["env"]["PGPASSWORD"] == password
    assert observed["argv"][observed["argv"].index("--host") + 1] == "10.250.0.128"
    assert observed["argv"][observed["argv"].index("--dbname") + 1] == "ledger"


def test_http_rejects_pgrst002(monkeypatch):
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, limit):
            return b'{"code":"PGRST002"}'

    monkeypatch.setattr(HELPER.urllib.request, "urlopen", lambda *args, **kwargs: Response())
    with pytest.raises(HELPER.ProjectionError, match="http"):
        HELPER.verify_http()


def test_main_failure_is_secret_free(monkeypatch, capsys):
    password = "p" * 64
    monkeypatch.setattr(HELPER.sys, "stdin", __import__("io").StringIO(password + "\n"))
    monkeypatch.setattr(
        HELPER, "project", lambda value: (_ for _ in ()).throw(HELPER.ProjectionError("restart")))
    assert HELPER.main() == 1
    output = capsys.readouterr().out
    assert json.loads(output) == {"status": "incomplete", "stage": "restart"}
    assert password not in output
