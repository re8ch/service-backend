import argparse
import importlib.util
import json
from pathlib import Path

import jsonschema
import pytest


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "operations/public-sites/release_bundle.py"
SCHEMA = json.loads((ROOT / "schemas/static-site-release-manifest.schema.json").read_text())


def load_module():
    spec = importlib.util.spec_from_file_location("public_site_release_bundle", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_bundle = load_module()
SOURCE_SHA = "1" * 40
CATALOG_GIT_SHA = "2" * 40
CATALOG_SHA256 = "a" * 64
CREATED_AT = "2026-12-02T00:00:00Z"


def static_output(path: Path, marker: str = "release") -> Path:
    path.mkdir()
    (path / "index.html").write_text(f"<!doctype html><title>{marker}</title>")
    assets = path / "assets"
    assets.mkdir()
    (assets / "app.js").write_text(f"console.log({marker!r})")
    return path


def create(output: Path, release: Path, source_sha: str = SOURCE_SHA):
    return release_bundle.create_release(argparse.Namespace(
        output_directory=output,
        release_dir=release,
        site_id="example",
        deployment_id="global",
        source_sha=source_sha,
        brand_catalog_git_sha=CATALOG_GIT_SHA,
        brand_catalog_sha256=CATALOG_SHA256,
        build_config="global-production",
        created_at=CREATED_AT,
    ))


def test_bundle_is_deterministic_and_matches_schema(tmp_path):
    first = create(static_output(tmp_path / "first"), tmp_path / "release-one")
    second = create(static_output(tmp_path / "second"), tmp_path / "release-two")
    assert first["artifact_sha256"] == second["artifact_sha256"]
    manifest = json.loads(Path(first["manifest"]).read_text())
    jsonschema.validate(manifest, SCHEMA, format_checker=jsonschema.FormatChecker())
    verified = release_bundle.verify_release(tmp_path / "release-one", first["artifact_sha256"])
    assert verified["source_sha"] == SOURCE_SHA
    assert verified["brand_catalog_git_sha"] == CATALOG_GIT_SHA
    assert verified["brand_catalog_sha256"] == CATALOG_SHA256


def test_tampered_bundle_is_rejected(tmp_path):
    result = create(static_output(tmp_path / "site"), tmp_path / "release")
    with Path(result["bundle"]).open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(ValueError, match="digest does not match"):
        release_bundle.verify_release(tmp_path / "release", result["artifact_sha256"])


def test_prior_digest_can_be_selected_for_rollback_without_rebuild(tmp_path):
    previous = create(static_output(tmp_path / "previous-site", "previous"), tmp_path / "previous-release", "3" * 40)
    current = create(static_output(tmp_path / "current-site", "current"), tmp_path / "current-release", "4" * 40)
    assert previous["artifact_sha256"] != current["artifact_sha256"]
    selected = release_bundle.verify_release(tmp_path / "previous-release", previous["artifact_sha256"])
    assert selected["source_sha"] == "3" * 40
    with pytest.raises(ValueError, match="selected digest"):
        release_bundle.verify_release(tmp_path / "previous-release", current["artifact_sha256"])


def test_symlinks_are_not_packaged(tmp_path):
    output = static_output(tmp_path / "site")
    (output / "linked.js").symlink_to(output / "assets/app.js")
    with pytest.raises(ValueError, match="symlink"):
        create(output, tmp_path / "release")


def test_release_directory_cannot_be_inside_static_output(tmp_path):
    output = static_output(tmp_path / "site")
    with pytest.raises(ValueError, match="outside the static output"):
        create(output, output / "release")


def test_reusable_workflows_build_once_and_select_by_digest():
    build = (ROOT / ".github/workflows/reusable-static-site-build.yml").read_text()
    select = (ROOT / ".github/workflows/reusable-static-site-select.yml").read_text()
    assert "workflow_call:" in build and "workflow_call:" in select
    assert "runs-on: ubuntu-24.04" in build
    assert "runs-on: ubuntu-24.04" in select
    assert "self-hosted" not in build + select
    assert build.count("BUILD_COMMAND") == 2
    assert "actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a" in build
    assert "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093" in select
    assert "repository: ${{ job.workflow_repository }}" in build
    assert "ref: ${{ job.workflow_sha }}" in build
    assert "uses: ./.re8ch-release-contract/.github/actions/static-site-release" in build
    assert "uses: ./.re8ch-release-contract/.github/actions/static-site-release" in select
    assert "environment: ${{ inputs.target_environment }}" in select
    assert "expected-sha256: ${{ inputs.expected_sha256 }}" in select
    assert "GA4_MEASUREMENT_ID: ${{ vars.GA4_MEASUREMENT_ID }}" in build
    assert "CLOUDFLARE_WEB_ANALYTICS_TOKEN: ${{ secrets.CLOUDFLARE_WEB_ANALYTICS_TOKEN }}" in build
    assert "POSTHOG_PROJECT_TOKEN: ${{ secrets.POSTHOG_PROJECT_TOKEN }}" in build
    assert "POSTHOG_HOST: ${{ vars.POSTHOG_HOST }}" in build
    assert "@main" not in build + select
