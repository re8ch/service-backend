from pathlib import Path


def test_retired_shared_delivery_is_not_dispatchable():
    assert not Path("operations/releases/tenant-mcp-image.yaml").exists()
    assert not Path(".github/workflows/tenant-mcp-harbor-promote.yml").exists()
    for path in Path(".github/workflows").glob("*.yml"):
        assert "agent-runtime-exact-tenant-api-manager" not in path.read_text()
