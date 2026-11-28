import json
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
RESOURCE = "https://tools.service.re8ch.com/tenant-native/mcp"
METADATA = "https://tools.service.re8ch.com/.well-known/oauth-protected-resource/tenant-native/mcp"
CLIENT_ID = "2981225a-da08-5aaa-9e84-8fd151696113"


def test_tenant_canary_uses_tenant_native_openoauth_contract():
    script = (ROOT / "operations/mcp-conformance/tenant-canary.sh").read_text()
    collection = json.loads(
        (ROOT / "operations/mcp-conformance/collections/tenant-canary.json").read_text()
    )
    oauth = collection["spec"]["oauth"]

    assert collection["spec"]["endpoint"] == RESOURCE
    assert oauth == {
        "resource": RESOURCE,
        "tokenAudience": CLIENT_ID,
        "protectedResourceMetadata": METADATA,
        "tokenEnv": "TENANT_CANARY_TOKEN",
        "pkce": "S256",
    }
    assert "openoauth-refresh-token.sh" in script
    assert f"OPENOAUTH_CLIENT_ID={CLIENT_ID}" in script
    assert "DEX_" not in script
    assert "https://tools.service.re8ch.com/tenant/mcp" not in script


def test_openoauth_refresh_uses_pg_identity_and_resource_indicator():
    script = (ROOT / "operations/mcp-conformance/openoauth-refresh-token.sh").read_text()
    assert "https://db-rw.re8ch.com/auth/v1/oauth/token" in script
    assert 'grant_type=refresh_token' in script
    assert 'client_id=$OPENOAUTH_CLIENT_ID' in script
    assert 'resource=$OPENOAUTH_RESOURCE' in script
    assert "DEX_" not in script


def test_release_canary_reads_only_openoauth_environment_secret():
    workflow = yaml.safe_load((ROOT / ".github/workflows/tenant-release.yml").read_text())
    step = next(
        step
        for job_step in workflow["jobs"]["canary"]["steps"]
        if (step := job_step).get("run") == "./operations/mcp-conformance/tenant-canary.sh"
    )
    assert step["env"] == {
        "TENANT_CANARY_OPENOAUTH_REFRESH_TOKEN": "${{ secrets.TENANT_CANARY_OPENOAUTH_REFRESH_TOKEN }}"
    }


def test_tenant_release_is_triggered_by_every_canary_runtime_input():
    workflow = yaml.load(
        (ROOT / ".github/workflows/tenant-release.yml").read_text(),
        Loader=yaml.BaseLoader,
    )
    paths = set(workflow["on"]["push"]["paths"])
    assert {
        ".github/workflows/tenant-release.yml",
        "operations/mcp-conformance/collections/tenant-canary.json",
        "operations/mcp-conformance/mcp_collection.py",
        "operations/mcp-conformance/openoauth-refresh-token.sh",
        "operations/mcp-conformance/tenant-canary.sh",
    } <= paths


def test_mcp_conformance_docs_contain_no_legacy_tenant_resource_or_dex():
    paths = [
        ROOT / "operations/mcp-conformance/README.md",
        ROOT / "operations/mcp-conformance/CLIENT-COMPATIBILITY.md",
    ]
    content = "\n".join(path.read_text() for path in paths)
    assert "https://tools.service.re8ch.com/tenant/mcp" not in content
    assert "Dex" not in content
