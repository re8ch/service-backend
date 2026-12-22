from pathlib import Path

import yaml


def test_shared_go_validation_has_no_publisher():
    workflow = yaml.safe_load(Path(".github/workflows/tenant-go-release.yml").read_text())
    assert set(workflow[True]) == {"pull_request"}
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"tenant-go-validate"}
    job = workflow["jobs"]["tenant-go-validate"]
    assert not {"permissions", "environment"} & job.keys()
    assert any("test-openapi-catalog.sh" in step.get("run", "") for step in job["steps"])
