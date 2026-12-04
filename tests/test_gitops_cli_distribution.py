import hashlib
import os
import platform
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github/actions/setup-gitops-cli/action.yml"
INSTALLER = ROOT / "operations/gitops-cli-install.sh"
GUIDE = ROOT / "operations/gitops-cli/README.md"
ROOT_README = ROOT / "README.md"


def test_delivery_action_installs_commit_addressed_cli_without_go_build():
    text = ACTION.read_text()

    assert "actions/setup-go" not in text
    assert "go build" not in text
    assert "operations/gitops-cli-install.sh" in text
    assert "GITOPS_CLI_VERSION: 7b6044bf9a9e62dd814bba9bf23208a287bac5ae" in text
    assert "GITOPS_CLI_SHA256_AMD64: 2ee6272fb6703ab4530a8a7983410b3463b7e7b401b009eb1b98012540dcdaca" in text
    assert "GITOPS_CLI_SHA256_ARM64: d769d67e419bdc293818426a5b240ff6320120c82d5d8c07dfccf4d2e5f857ce" in text


def test_delivery_action_is_valid_composite_yaml():
    action = yaml.safe_load(ACTION.read_text())

    assert action["runs"]["using"] == "composite"
    assert action["runs"]["steps"][0]["shell"] == "sh"


def test_installer_rejects_mutable_versions_and_verifies_checksum():
    text = INSTALLER.read_text()

    assert 'test "${#version}" -eq 40' in text
    assert 'test "${#expected}" -eq 64' in text
    assert "sha256sum --check --status" in text
    assert "curl --fail" in text
    assert "https://github.com/8iops/agent-gitops/releases/download" in text


def test_documentation_routes_kustomize_through_gitops_and_bounded_ssa():
    guide = GUIDE.read_text()
    root_readme = ROOT_README.read_text()

    assert "kustomization.yaml" in guide
    assert "gitops artifact push" in guide
    assert "gitops artifact pull" in guide
    assert "bounded Cloud SSA executor" in guide
    assert "It neither runs Kustomize" in guide
    assert "nor writes Kubernetes" in guide
    assert "must not be confused with Flux" in guide
    assert "`Kustomization` CRs" in guide
    assert "Use the GitOps CLI" in root_readme
    assert "residual Flux wrapper declarations are retirement debt" in root_readme


@pytest.mark.skipif(platform.system() != "Linux", reason="production installer targets Linux runners")
def test_installer_accepts_only_the_pinned_binary(tmp_path):
    version = "a" * 40
    arch = "amd64" if platform.machine() in {"x86_64", "amd64"} else "arm64"
    asset = f"gitops-linux-{arch}"
    release = tmp_path / f"gitops-cli-{version}"
    release.mkdir()
    payload = b"pinned-gitops-client\n"
    (release / asset).write_bytes(payload)
    destination = tmp_path / "install"
    env = {
        **os.environ,
        "GITOPS_CLI_VERSION": version,
        "GITOPS_CLI_INSTALL_DIR": str(destination),
        "GITOPS_CLI_BASE_URL": tmp_path.as_uri(),
        f"GITOPS_CLI_SHA256_{arch.upper()}": hashlib.sha256(payload).hexdigest(),
    }

    subprocess.run([str(INSTALLER)], env=env, check=True)

    assert (destination / "gitops").read_bytes() == payload


@pytest.mark.skipif(platform.system() != "Linux", reason="production installer targets Linux runners")
@pytest.mark.parametrize(
    "base_url,digest",
    [("file:///does-not-exist", "0" * 64), ("file:///tmp", "g" * 64)],
)
def test_installer_fails_closed_for_offline_or_invalid_inputs(tmp_path, base_url, digest):
    arch = "AMD64" if platform.machine() in {"x86_64", "amd64"} else "ARM64"
    env = {
        **os.environ,
        "GITOPS_CLI_VERSION": "b" * 40,
        "GITOPS_CLI_INSTALL_DIR": str(tmp_path / "install"),
        "GITOPS_CLI_BASE_URL": base_url,
        f"GITOPS_CLI_SHA256_{arch}": digest,
    }

    result = subprocess.run([str(INSTALLER)], env=env)

    assert result.returncode != 0
    assert not (tmp_path / "install/gitops").exists()


def installer_env(tmp_path, arch="x86_64", version="a"*40):
    tools=tmp_path/"tools";tools.mkdir(exist_ok=True)
    uname=tools/"uname"
    uname.write_text('#!/bin/sh\ncase "$1" in -s) echo Linux;; -m) echo '+arch+';; esac\n')
    uname.chmod(0o755)
    timer=tools/"timeout"
    timer.write_text('#!/bin/sh\nshift\nexec "$@"\n');timer.chmod(0o755)
    curl=tools/"curl"
    curl.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CURL_ARGS"\nexit 91\n')
    curl.chmod(0o755)
    payload=b"pinned-gitops-client\n"
    env={**os.environ,"PATH":str(tools)+":"+os.environ["PATH"],
         "GITOPS_CLI_VERSION":version,"GITOPS_CLI_SHA256_AMD64":hashlib.sha256(payload).hexdigest(),
         "GITOPS_CLI_SHA256_ARM64":hashlib.sha256(payload).hexdigest(),
         "GITOPS_CLI_CACHE_ROOT":str(tmp_path/"cache"),
         "GITOPS_CLI_INSTALL_DIR":str(tmp_path/"install"),"CURL_ARGS":str(tmp_path/"curl-args")}
    # macOS lacks sha256sum; the test adapter computes the real SHA, never executes payload.
    checksum=tools/"sha256sum"
    checksum.write_text('#!'+__import__('sys').executable+'\nimport sys,hashlib\nfrom pathlib import Path\nexpected,path=sys.stdin.read().strip().split(None,1)\nsys.exit(hashlib.sha256(Path(path).read_bytes()).hexdigest()!=expected)\n')
    checksum.chmod(0o755)
    return env,payload


def metadata(env):
    result=subprocess.run([str(INSTALLER),'--cache-metadata'],env=env,text=True,capture_output=True,check=True)
    return dict(line.split('=',1) for line in result.stdout.splitlines())


def test_verified_cache_hit_uses_no_network_and_rejects_tampering(tmp_path):
    env,payload=installer_env(tmp_path)
    cached=Path(metadata(env)['path'])/'gitops';cached.parent.mkdir(parents=True);cached.write_bytes(payload)
    subprocess.run([str(INSTALLER)],env=env,check=True)
    assert (tmp_path/'install/gitops').read_bytes()==payload
    assert not (tmp_path/'curl-args').exists()
    (tmp_path/'install/gitops').unlink();cached.write_bytes(b'tampered')
    assert subprocess.run([str(INSTALLER)],env=env).returncode!=0
    assert not (tmp_path/'install/gitops').exists() and not (tmp_path/'curl-args').exists()


def test_cache_keys_isolate_architecture_version_and_full_checksum(tmp_path):
    env,_=installer_env(tmp_path);first=metadata(env)
    other,_=installer_env(tmp_path,arch='aarch64');arm=metadata(other)
    other['GITOPS_CLI_VERSION']='b'*40;version=metadata(other)
    other['GITOPS_CLI_SHA256_ARM64']='c'*64;digest=metadata(other)
    assert len({item['key'] for item in [first,arm,version,digest]})==4
    assert first['key'].endswith(env['GITOPS_CLI_SHA256_AMD64'])
    assert all(item['key'] in item['path'] for item in [first,arm,version,digest])


def test_cold_download_has_bounded_connect_total_and_retry_time(tmp_path):
    env,_=installer_env(tmp_path)
    assert subprocess.run([str(INSTALLER)],env=env).returncode!=0
    args=(tmp_path/'curl-args').read_text().splitlines()
    for flag,value in [('--connect-timeout','10'),('--max-time','120'),('--retry','2'),('--retry-max-time','120')]:
        assert args[args.index(flag)+1]==value
    assert not (tmp_path/'install/gitops').exists()
    assert 'timeout 250 curl --fail' in INSTALLER.read_text()


def test_main_only_warmer_uses_read_only_native_cache_without_cli_execution():
    workflow=yaml.safe_load((ROOT/'.github/workflows/gitops-cli-cache.yml').read_text())
    assert workflow['permissions']=={'contents':'read'}
    job=workflow['jobs']['warm']
    assert job['if']=="github.ref == 'refs/heads/main'" and job['runs-on']=='ubuntu-24.04'
    assert {'uses':'./.github/actions/setup-gitops-cli'} in job['steps']
    steps=yaml.safe_load(ACTION.read_text())['runs']['steps']
    assert steps[1]['with']['key']=='${{ steps.metadata.outputs.key }}'
    assert 'restore-keys' not in steps[1]['with']
    # Relative archive path keeps Actions cache version identical on Hosted and R640.
    assert steps[0]['env']['GITOPS_CLI_CACHE_ROOT']==steps[2]['env']['GITOPS_CLI_CACHE_ROOT']=='.gitops-cli-cache'


def test_fixed_cosign_cache_hit_and_tamper_rejection_share_verified_install_path(tmp_path):
    env,payload=installer_env(tmp_path)
    details=dict(line.split('=',1) for line in subprocess.check_output(
        [str(INSTALLER),'--cosign-cache-metadata'],env=env,text=True).splitlines())
    expected='ea5c65f99425d6cfbb5c4b5de5dac035f14d09131c1a0ea7c7fc32eab39364f9'
    assert details['sha256']==expected and details['version']=='v2.6.0'
    assert details['key']!=metadata(env)['key'] and 'Linux-amd64-v2.6.0-'+expected in details['key']
    cached=Path(details['path'])/'cosign';cached.parent.mkdir(parents=True);cached.write_bytes(payload)
    # Small fixture represents the 155MB official binary; assert the exact checksum argument.
    checker=tmp_path/'tools/sha256sum'
    checker.write_text('#!'+__import__('sys').executable+'\nimport sys\nfrom pathlib import Path\nexpected,path=sys.stdin.read().strip().split(None,1)\nassert expected=='+repr(expected)+'\nsys.exit(Path(path).read_bytes()!='+repr(payload)+')\n')
    env['RUNNER_TEMP']=str(tmp_path/'temp')
    subprocess.run([str(INSTALLER),'--cosign'],env=env,check=True)
    assert (tmp_path/'temp/re8ch-cosign/cosign').read_bytes()==payload
    assert not (tmp_path/'temp/re8ch-cosign/gitops').exists() and not (tmp_path/'curl-args').exists()
    (tmp_path/'temp/re8ch-cosign/cosign').unlink();cached.write_bytes(b'tampered')
    assert subprocess.run([str(INSTALLER),'--cosign'],env=env).returncode!=0
    assert not (tmp_path/'temp/re8ch-cosign/cosign').exists() and not (tmp_path/'curl-args').exists()


def test_cosign_cold_download_is_fixed_official_asset_and_arm_is_rejected(tmp_path):
    env,_=installer_env(tmp_path)
    env['GITOPS_CLI_BASE_URL']='https://untrusted.invalid'
    assert subprocess.run([str(INSTALLER),'--cosign'],env=env).returncode!=0
    args=(tmp_path/'curl-args').read_text().splitlines()
    assert args[-1]=='https://github.com/sigstore/cosign/releases/download/v2.6.0/cosign-linux-amd64'
    assert '--connect-timeout' in args and '--max-time' in args and '--retry-max-time' in args
    env,_=installer_env(tmp_path,arch='aarch64')
    assert subprocess.run([str(INSTALLER),'--cosign-cache-metadata'],env=env).returncode!=0


def test_only_unified_protected_compile_execute_use_fixed_cosign_and_existing_warmer():
    workflow=yaml.safe_load((ROOT/'.github/workflows/unified-release.yml').read_text())
    for name in ['compile-sign','execute']:
        job=workflow['jobs'][name]
        assert job['runs-on']==['self-hosted','Linux','X64','r640','untrusted-build']
        assert job['environment']=='release-api-conformance'
        assert {'uses':'./.github/actions/setup-cosign'} in job['steps']
    action=yaml.safe_load((ROOT/'.github/actions/setup-cosign/action.yml').read_text())
    assert 'inputs' not in action
    assert 'restore-keys' not in action['runs']['steps'][1]['with']
    warmer=yaml.safe_load((ROOT/'.github/workflows/gitops-cli-cache.yml').read_text())
    assert warmer['permissions']=={'contents':'read'}
    assert warmer['jobs']['warm']['steps'][-1]=={'uses':'./.github/actions/setup-cosign'}
