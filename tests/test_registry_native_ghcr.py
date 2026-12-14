import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest
import yaml


BASE = Path(__file__).resolve().parents[1] / "clusters/re8ch/components/registry-authority"
SPEC = importlib.util.spec_from_file_location("ghcr_native", BASE / "ghcr-native.py")
native = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(native)

REGISTRY = '''mirrors:
  docker.io:
    endpoint: ["https://registry.re8ch.com"]
  ghcr.io:
    endpoint: ["https://registry.re8ch.com"]
    rewrite: {"^(.*)$": "proxy-ghcr/$1"}
  quay.io:
    endpoint: ["https://registry.re8ch.com"]
configs:
  ghcr.io:
    auth: {auth: "opaque-ghcr-fixture-not-a-token"}
  registry.re8ch.com:
    auth: {password: REDACTED}
'''
HOSTS = '''server = "https://ghcr.io/v2"
capabilities = ["pull", "resolve", "push"]
ca = "/private/existing-ca.pem"
[header]
  X-Existing = ["opaque-ghcr-header-fixture"]
[host."https://registry.re8ch.com/v2"]
  capabilities = ["pull", "resolve"]
[host."https://registry.re8ch.com/v2".rewrite]
  "^(.*)$" = "proxy-ghcr/$1"
[host."https://registry.re8ch.com/v2".header]
  Authorization = ["opaque-harbor-header-fixture"]
'''


def sandbox(tmp_path, registry=REGISTRY, hosts=HOSTS):
    config = tmp_path / native.CONFIG.lstrip("/")
    config.parent.mkdir(parents=True)
    config.write_text('version = 3\n[plugins."io.containerd.cri.v1.images".registry]\n'
                      + 'config_path = "' + native.HOSTS_DIR + '"\n')
    durable = tmp_path / native.REGISTRIES.lstrip("/")
    durable.parent.mkdir(parents=True)
    durable.write_text(registry)
    effective = tmp_path / native.HOSTS_DIR.lstrip("/") / "ghcr.io/hosts.toml"
    effective.parent.mkdir(parents=True)
    effective.write_text(hosts)
    return durable, effective


@pytest.mark.parametrize("key", ["ghcr.io", "'ghcr.io'", '"ghcr.io"'])
def test_removes_only_ghcr_mirror_without_serializing_auth(key):
    raw = REGISTRY.replace("  ghcr.io:\n", "  " + key + ":\n", 1)
    result = native.without_ghcr_mirror(raw)
    expected = raw[:raw.index("  " + key + ":\n")] + raw[raw.index("  quay.io:\n"):]
    assert result == expected
    assert result[result.index("configs:\n"):] == REGISTRY[REGISTRY.index("configs:\n"):]
    assert native.without_ghcr_mirror(result) == result


def test_only_mirror_becomes_empty_map_and_configs_remain_opaque():
    raw = 'mirrors:\n  ghcr.io: {endpoint: ["https://registry.re8ch.com"]}\nconfigs:\n  untouched: true\n'
    assert native.without_ghcr_mirror(raw) == "mirrors: {}\nconfigs:\n  untouched: true\n"


def test_mapping_level_comment_does_not_leave_rewrite_on_another_registry():
    raw = REGISTRY.replace('    rewrite:', '  # still inside the GHCR mapping\n    rewrite:')
    result = native.without_ghcr_mirror(raw)
    assert result == REGISTRY[:REGISTRY.index("  ghcr.io:\n")] + REGISTRY[REGISTRY.index("  quay.io:\n"):]


def test_native_hosts_never_moves_harbor_auth_to_canonical():
    result = native.canonical_hosts(HOSTS)
    assert result == HOSTS[:HOSTS.index('[host."https://registry.re8ch.com/v2"]')]
    assert "opaque-ghcr-header-fixture" in result
    assert "opaque-harbor-header-fixture" not in result
    assert "proxy-ghcr" not in result
    assert native.canonical_hosts(result) == result
    assert "host" not in tomllib.loads(result)
    assert tomllib.loads(result)["server"] == "https://ghcr.io/v2"


def test_empty_host_parent_and_explicit_canonical_headers_are_preserved():
    prefix = 'server="https://ghcr.io"\n[host]\n'
    canonical = '[host."https://ghcr.io"]\ncapabilities=["pull","resolve"]\n[host."https://ghcr.io".header]\nAuthorization=["opaque-ghcr-fixture"]\n'
    removed = '[host."https://registry.re8ch.com/v2"]\ncapabilities=["pull"]\n'
    result = native.canonical_hosts(prefix + canonical + removed)
    assert result == prefix + canonical
    assert set(tomllib.loads(result)["host"]) == {"https://ghcr.io"}


@pytest.mark.parametrize("hosts", [
    HOSTS.replace("registry.re8ch.com", "unreviewed.example"),
    HOSTS.replace('server = "https://ghcr.io/v2"', 'server = "https://other.example"'),
    'server = "https://ghcr.io"\n[host."https://ghcr.io".rewrite]\n".*"="changed"\n',
    'server="https://ghcr.io"\n[host]\n"https://unreviewed.example"={capabilities=["pull"]}\n',
    'server="https://ghcr.io"\nhost={"https://unreviewed.example"={capabilities=["pull"]}}\n',
    'server="https://ghcr.io"\nhost."https://unreviewed.example".capabilities=["pull"]\n',
    '"server"="https://unreviewed.example"\n',
    '"server"={url="https://unreviewed.example"}\n',
])
def test_unknown_authority_fails_before_either_file_changes(tmp_path, hosts):
    durable, effective = sandbox(tmp_path, hosts=hosts)
    before = durable.read_bytes(), effective.read_bytes()
    with pytest.raises(ValueError):
        native.activate(tmp_path)
    assert (durable.read_bytes(), effective.read_bytes()) == before
    assert not list(tmp_path.rglob("*.pre-re8ch-ghcr-native"))


@pytest.mark.parametrize("raw", [
    'mirrors: {ghcr.io: {endpoint: ["https://registry.re8ch.com"]}}\nconfigs: {}\n',
    'mirrors:\n    ghcr.io: {}\nconfigs: {}\n',
    '"mirrors":\n  ghcr.io: {}\nconfigs: {}\n',
    'mirrors:\n  ghcr.io: &shared {}\n  docker.io: *shared\nconfigs: {}\n',
    'mirrors:\n  "*": {endpoint: ["https://registry.re8ch.com"]}\nconfigs: {}\n',
    'mirrors:\n  <<: *inherited\nconfigs: {}\n',
    '<<: *inherited\nconfigs: {}\n',
    'mirrors:\n  "\\u002a": {endpoint: ["https://registry.re8ch.com"]}\nconfigs: {}\n',
])
def test_unknown_yaml_layout_is_not_silently_treated_as_no_mirror(raw):
    with pytest.raises(ValueError):
        native.without_ghcr_mirror(raw)


def test_check_stale_guard_atomic_private_backups_and_idempotence(tmp_path):
    durable, effective = sandbox(tmp_path)
    before = durable.read_bytes(), effective.read_bytes()
    checked = native.activate(tmp_path, check=True)
    assert checked["durableChanged"] and checked["effectiveChanged"]
    assert (durable.read_bytes(), effective.read_bytes()) == before
    assert not list(tmp_path.rglob("*.pre-re8ch-ghcr-native"))
    with pytest.raises(ValueError):
        native.activate(tmp_path, expected="stale")
    native.activate(tmp_path, expected=checked["fingerprint"])
    assert durable.read_text() == native.without_ghcr_mirror(REGISTRY)
    assert effective.read_text() == native.canonical_hosts(HOSTS)
    for path, previous in zip((durable, effective), before):
        backup = path.with_name(path.name + ".pre-re8ch-ghcr-native")
        assert backup.read_bytes() == previous
        assert backup.stat().st_mode & 0o777 == 0o600
        assert path.stat().st_mode & 0o777 == 0o600
    mtimes = durable.stat().st_mtime_ns, effective.stat().st_mtime_ns
    again = native.activate(tmp_path)
    assert not again["durableChanged"] and not again["effectiveChanged"]
    assert (durable.stat().st_mtime_ns, effective.stat().st_mtime_ns) == mtimes


def test_wrong_active_hosts_dir_or_symlink_leaves_state_untouched(tmp_path):
    durable, effective = sandbox(tmp_path)
    config = tmp_path / native.CONFIG.lstrip("/")
    config.write_text('config_path="/unreviewed/path"\n')
    with pytest.raises(ValueError):
        native.activate(tmp_path)
    assert durable.read_text() == REGISTRY and effective.read_text() == HOSTS
    config.write_text('config_path="' + native.HOSTS_DIR + '"\n')
    durable.rename(durable.with_suffix(".real"))
    durable.symlink_to(durable.with_suffix(".real"))
    with pytest.raises(ValueError):
        native.activate(tmp_path)


def test_node_bound_check_cannot_be_used_on_another_node(tmp_path, monkeypatch):
    durable, effective = sandbox(tmp_path)
    monkeypatch.setenv("NODE_NAME", "r640")
    checked = native.activate(tmp_path, check=True)
    monkeypatch.setenv("NODE_NAME", "another-node")
    with pytest.raises(ValueError):
        native.activate(tmp_path, expected=checked["fingerprint"])
    assert durable.read_text() == REGISTRY and effective.read_text() == HOSTS


def test_unsafe_second_backup_fails_before_first_target_write(tmp_path):
    durable, effective = sandbox(tmp_path)
    effective.with_name(effective.name + ".pre-re8ch-ghcr-native").mkdir()
    with pytest.raises(ValueError):
        native.activate(tmp_path)
    assert durable.read_text() == REGISTRY and effective.read_text() == HOSTS


@pytest.mark.parametrize("which", ["hosts-parent", "config-parent"])
def test_parent_symlink_cannot_escape_into_another_owner(tmp_path, which):
    root = tmp_path / "owned"
    root.mkdir()
    durable, effective = sandbox(root)
    parent = effective.parent if which == "hosts-parent" else (root / native.CONFIG.lstrip("/")).parent
    other = tmp_path / "other-owner"
    parent.rename(other)
    parent.symlink_to(other, target_is_directory=True)
    expected_registry = durable.read_bytes()
    expected_other = {p.name: p.read_bytes() for p in other.iterdir() if p.is_file()}
    with pytest.raises(ValueError):
        native.activate(root)
    assert durable.read_bytes() == expected_registry
    assert {p.name: p.read_bytes() for p in other.iterdir() if p.is_file()} == expected_other
    assert not list(tmp_path.rglob("*.pre-re8ch-ghcr-native"))


def test_partial_backup_write_is_never_installed_or_trusted_on_retry(tmp_path, monkeypatch):
    durable, effective = sandbox(tmp_path)
    original = durable.read_bytes(), effective.read_bytes()
    normal = native.write_bytes

    def broken(stream, data):
        stream.write(data[:len(data) // 2])
        stream.flush()
        raise OSError("injected backup failure")

    monkeypatch.setattr(native, "write_bytes", broken)
    with pytest.raises(OSError):
        native.activate(tmp_path)
    assert not list(tmp_path.rglob("*.pre-re8ch-ghcr-native"))
    assert (durable.read_bytes(), effective.read_bytes()) == original
    monkeypatch.setattr(native, "write_bytes", normal)
    native.activate(tmp_path)
    for path, before in zip((durable, effective), original):
        assert path.with_name(path.name + ".pre-re8ch-ghcr-native").read_bytes() == before


def test_preexisting_truncated_backup_blocks_all_target_changes(tmp_path):
    durable, effective = sandbox(tmp_path)
    backup = effective.with_name(effective.name + ".pre-re8ch-ghcr-native")
    backup.write_text("truncated")
    backup.chmod(0o600)
    with pytest.raises(ValueError):
        native.activate(tmp_path)
    assert durable.read_text() == REGISTRY and effective.read_text() == HOSTS


def test_missing_durable_auth_source_is_not_bootstrapped_to_empty(tmp_path):
    durable, effective = sandbox(tmp_path)
    durable.unlink()
    with pytest.raises(ValueError):
        native.activate(tmp_path)
    assert not durable.exists() and effective.read_text() == HOSTS


def test_special_target_file_is_not_read_or_overwritten(tmp_path):
    import os
    durable, effective = sandbox(tmp_path)
    effective.unlink()
    os.mkfifo(effective)
    with pytest.raises(ValueError):
        native.activate(tmp_path)
    assert durable.read_text() == REGISTRY


def test_cli_never_prints_auth_and_configmap_projection_is_exact(tmp_path):
    sandbox(tmp_path)
    result = subprocess.run([sys.executable, str(BASE / "ghcr-native.py"), "--root", str(tmp_path), "--check"],
                            input=b"", capture_output=True, check=True)
    assert "opaque-" not in (result.stdout + result.stderr).decode()
    assert json.loads(result.stdout)["restarted"] is False
    objects = list(yaml.safe_load_all((BASE / "node-installer.yaml").read_text()))
    config = next(o for o in objects if o["kind"] == "ConfigMap")
    assert config["data"]["ghcr-native.py"] == (BASE / "ghcr-native.py").read_text()
    assert "ghcr.io" not in yaml.safe_load(config["data"]["registries-prefix.yaml"])["mirrors"]
    assert config["data"]["ghcr-activation-nodes.txt"].split() == ["r640"]
    script = config["data"]["install.sh"]
    assert "systemctl" not in script and "hosts_work" not in script and "proxy_dropin" not in script
    daemon = next(o for o in objects if o["kind"] == "DaemonSet")
    assert next(e["value"] for e in daemon["spec"]["template"]["spec"]["containers"][0]["env"]
                if e["name"] == "RESTART_K3S") == "false"


def test_unselected_node_startup_cannot_activate_shared_config(tmp_path):
    import os
    config = next(o for o in yaml.safe_load_all((BASE / "node-installer.yaml").read_text())
                  if o["kind"] == "ConfigMap")
    mount = tmp_path / "config"
    mount.mkdir()
    for name, value in config["data"].items():
        (mount / name).write_text(value)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    marker = tmp_path / "called"
    stub = fake_bin / "chroot"
    stub.write_text('#!/bin/sh\nprintf called > "$MARKER"\n')
    stub.chmod(0o755)
    install = mount / "install.sh"
    install.write_text(install.read_text().replace("/config/", str(mount) + "/"))
    env = {**os.environ, "PATH": str(fake_bin) + ":" + os.environ["PATH"],
           "NODE_NAME": "another-node", "MARKER": str(marker)}
    result = subprocess.run(["/bin/sh", str(install)], capture_output=True, text=True, env=env, check=True)
    assert json.loads(result.stdout)["state"] == "not-selected" and not marker.exists()
    subprocess.run(["/bin/sh", str(install), "--check"], env=env, check=True)
    assert marker.exists()
    marker.unlink()
    denied = subprocess.run(["/bin/sh", str(install), "--expected-state", "ignored"],
                            env=env, capture_output=True)
    assert denied.returncode != 0 and not marker.exists()


def test_selected_startup_waits_for_reviewed_activation(tmp_path):
    import os

    durable, hosts = sandbox(tmp_path)
    before = durable.read_bytes(), hosts.read_bytes()
    mount = tmp_path / "config"
    mount.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    marker = state / "installed"
    marker.touch()
    config = next(o for o in yaml.safe_load_all((BASE / "node-installer.yaml").read_text())
                  if o["kind"] == "ConfigMap")
    for name, value in config["data"].items():
        (mount / name).write_text(value)
    script = mount / "install.sh"
    script.write_text(script.read_text().replace("/config/", str(mount) + "/")
                      .replace("/state/", str(state) + "/"))
    for name, body in (("chroot", 'shift 4; exec "$PYTHON" "$HELPER" --root "$ROOT" "$@"'),
                       ("sleep", 'exit 77')):
        stub = tmp_path / name
        stub.write_text("#!/bin/sh\n" + body + "\n")
        stub.chmod(0o755)
    env = dict(os.environ, NODE_NAME="r640", ROOT=str(tmp_path), PYTHON=sys.executable,
               HELPER=str(mount / "ghcr-native.py"), PATH=str(tmp_path) + ":" + os.environ["PATH"])

    def run(*args):
        return subprocess.run(["/bin/sh", str(script), *args], env=env, timeout=5,
                              capture_output=True, text=True)

    assert run().returncode == 77 and not marker.exists()
    assert before == (durable.read_bytes(), hosts.read_bytes())
    fingerprint = json.loads(run("--check").stdout)["fingerprint"]
    assert run("--expected-state", "stale").returncode != 0
    assert not marker.exists() and before == (durable.read_bytes(), hosts.read_bytes())
    assert run("--expected-state", fingerprint).returncode == 0 and marker.exists()
    assert run().returncode == 0
    hosts.unlink()
    result = run()
    assert result.returncode == 77 and not marker.exists()
    assert json.loads(result.stderr)["reason"] == "missing-registry-or-hosts"
    assert "opaque-" not in result.stderr
    assert run("--verify").returncode != 0 and not marker.exists()
    hosts.parent.rename(tmp_path / "previous-hosts")
    durable.write_text("mirrors: {}\n")
    assert run("--verify").returncode == 0 and marker.exists()
    assert not hosts.parent.exists()


def test_implicit_endpoint_is_read_only(tmp_path):
    durable, hosts = sandbox(tmp_path, registry="mirrors: {}\n")
    hosts.unlink()
    hosts.parent.rmdir()
    before = durable.read_bytes()
    result = native.activate(tmp_path, check=True)
    assert result["state"] == "implicit-endpoint" and "fingerprint" not in result
    assert not result["durableChanged"] and not result["effectiveChanged"]
    with pytest.raises(ValueError):
        native.activate(tmp_path, expected="invalid")
    assert durable.read_bytes() == before and not hosts.parent.exists()


@pytest.mark.parametrize("case", ["default", "root", "mirror", "config", "link"])
def test_implicit_endpoint_rejects_ambiguous_state(tmp_path, case):
    durable, hosts = sandbox(tmp_path, registry="mirrors: {}\n")
    hosts.unlink()
    hosts.parent.rmdir()
    base = hosts.parent.parent
    if case == "default":
        (base / "_default").mkdir()
    elif case == "root":
        base.rmdir()
    elif case == "mirror":
        durable.write_text(REGISTRY)
    elif case == "config":
        durable.write_text("configs:\n  ghcr.io: {}\n")
    else:
        (base / "_default").symlink_to(base / "gone")
    with pytest.raises(ValueError):
        native.activate(tmp_path, check=True)


def test_implicit_endpoint_with_installer_mirror_prefix(tmp_path):
    config = next(o for o in yaml.safe_load_all((BASE / "node-installer.yaml").read_text())
                  if o["kind"] == "ConfigMap")
    prefix = config["data"]["registries-prefix.yaml"]
    durable, hosts = sandbox(tmp_path, registry=prefix)
    hosts.unlink()
    hosts.parent.rmdir()
    assert native.activate(tmp_path, check=True)["state"] == "implicit-endpoint"
    assert durable.read_text() == prefix
    for line in ('  "*": {}', '  ghcr.io: {}', '  <<: *other', '  example.org: &alias {}'):
        durable.write_text(prefix + "\n" + line + "\n")
        with pytest.raises(ValueError):
            native.activate(tmp_path, check=True)
