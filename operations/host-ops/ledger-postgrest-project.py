#!/usr/bin/env python3
"""Fixed, stdin-only Ledger PostgREST credential projection helper."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote


CONFIG_PATH = Path("/etc/postgrest/ledger-api.conf")
SERVICE = "postgrest-ledger-api.service"
DATABASE_HOST = "10.250.0.128"
DATABASE_PORT = "5432"
DATABASE_NAME = "ledger"
DATABASE_ROLE = "ledger_pgrst"
HEALTH_URL = "http://10.181.22.186:3014/"
PASSWORD = re.compile(r"^[A-Za-z0-9_-]{64}$")
DB_URI_LINE = re.compile(r'^db-uri\s*=\s*"[^"]+"\s*$', re.MULTILINE)


class ProjectionError(RuntimeError):
    def __init__(self, stage: str):
        super().__init__(stage)
        self.stage = stage


def read_password(stream) -> str:
    value = stream.read(4096)
    if not value.endswith("\n") or value.count("\n") != 1:
        raise ProjectionError("input")
    password = value[:-1]
    if not PASSWORD.fullmatch(password):
        raise ProjectionError("input")
    return password


def render_config(existing: str, password: str) -> str:
    required = {
        'db-schemas = "api"',
        'db-anon-role = "web_anon"',
        'server-host = "10.181.22.186"',
        "server-port = 3014",
    }
    if not required.issubset(set(existing.splitlines())):
        raise ProjectionError("config-contract")
    if len(DB_URI_LINE.findall(existing)) != 1:
        raise ProjectionError("config-contract")
    uri = (
        f'postgres://{DATABASE_ROLE}:{quote(password, safe="")}@'
        f'{DATABASE_HOST}:{DATABASE_PORT}/{DATABASE_NAME}'
    )
    return DB_URI_LINE.sub(f'db-uri = "{uri}"', existing)


def atomic_install(path: Path, content: str) -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ProjectionError("config-contract") from exc
    if not stat.S_ISREG(info.st_mode) or path.is_symlink():
        raise ProjectionError("config-contract")
    descriptor = None
    temporary = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        temporary = Path(name)
        os.fchmod(descriptor, stat.S_IMODE(info.st_mode))
        os.fchown(descriptor, info.st_uid, info.st_gid)
        payload = content.encode("utf-8")
        with os.fdopen(descriptor, "wb", closefd=True) as stream:
            descriptor = None
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except ProjectionError:
        raise
    except OSError as exc:
        raise ProjectionError("config-install") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def run_fixed(argv: list[str], *, stage: str, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        argv,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
        env=env,
    )
    if completed.returncode:
        raise ProjectionError(stage)
    return completed.stdout


def verify_fresh_login(password: str) -> None:
    environment = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "PGPASSWORD": password,
        "PGCONNECT_TIMEOUT": "10",
    }
    output = run_fixed([
        "/usr/bin/psql",
        "--no-psqlrc",
        "--tuples-only",
        "--no-align",
        "--host", DATABASE_HOST,
        "--port", DATABASE_PORT,
        "--username", DATABASE_ROLE,
        "--dbname", DATABASE_NAME,
        "--command", "SELECT current_user || '|' || current_database()",
    ], stage="fresh-login", env=environment)
    if output.strip() != f"{DATABASE_ROLE}|{DATABASE_NAME}":
        raise ProjectionError("fresh-login")


def verify_http() -> int:
    request = urllib.request.Request(
        HEALTH_URL,
        headers={"Accept": "application/json", "User-Agent": "RE8CH-Ledger-Recovery/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read(1_048_577)
            status_code = response.status
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ProjectionError("http") from exc
    if len(body) > 1_048_576 or status_code != 200 or b"PGRST002" in body:
        raise ProjectionError("http")
    return status_code


def project(password: str, *, config_path: Path = CONFIG_PATH) -> dict[str, object]:
    verify_fresh_login(password)
    try:
        existing = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProjectionError("config-contract") from exc
    atomic_install(config_path, render_config(existing, password))
    run_fixed(["/usr/bin/systemctl", "restart", SERVICE], stage="restart")
    run_fixed(["/usr/bin/systemctl", "is-active", "--quiet", SERVICE], stage="service")
    status_code = verify_http()
    return {
        "status": "verified",
        "configPath": str(CONFIG_PATH),
        "service": SERVICE,
        "freshLoginVerified": True,
        "httpStatus": status_code,
        "pgrst002": False,
    }


def main() -> int:
    try:
        result = project(read_password(sys.stdin))
    except ProjectionError as exc:
        print(json.dumps({"status": "incomplete", "stage": exc.stage}, separators=(",", ":")))
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
