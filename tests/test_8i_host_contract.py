import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("host_8i_contract", ROOT / "operations/product-modules/validate_8i.py")
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


def test_reference_host_accepts_locked_producer_but_cannot_activate():
    result = host.validate()
    assert result["valid"] and not result["activationPermitted"]
    assert result["producerRevision"] != "0" * 40


def test_vendored_code_and_schema_tampering_is_rejected_before_import(tmp_path):
    shutil.copytree(host.CONTRACT_ROOT, tmp_path / "contract")
    p = tmp_path / "contract/validate_8i.py"
    p.write_text("raise AssertionError('must not execute changed producer code')")
    with pytest.raises(ValueError, match="immutable lock"):
        host.load_producer(tmp_path / "contract")


@pytest.mark.parametrize("revision", ["main", "0" * 40, "a" * 40])
def test_binding_must_use_the_exact_immutable_producer_revision(revision):
    value = json.loads((host.CONTRACT_ROOT / "reference-binding.json").read_text())
    value["spec"]["module"]["sourceRevision"] = revision
    with pytest.raises(ValueError, match="revision"):
        host.validate(value)


def test_raw_credentials_and_shared_host_takeover_are_rejected():
    value = json.loads((host.CONTRACT_ROOT / "reference-binding.json").read_text())
    value["spec"]["writeSet"] = [{"kind": "Deployment", "name": "tenant-api",
                                  "namespace": value["spec"]["namespaces"]["runtime"], "owner": "product"}]
    with pytest.raises(ValueError, match="shared host"):
        host.validate(value)
