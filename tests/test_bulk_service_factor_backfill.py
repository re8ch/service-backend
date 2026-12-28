import json
import runpy
from pathlib import Path

import pytest

AUDIT = runpy.run_path(str(Path(__file__).parents[1] / "operations/github-transaction-context/bulk_service_backfill.py"))


def test_record():
    assert AUDIT["validate"](json.loads(AUDIT["RECORD"].read_text())) == 48


@pytest.mark.parametrize("key,value", [("number", 356), ("stateAfter", "CLOSED"), ("nativeClosingReferenceReadback", False), ("primaryFactor", "foreign#10")])
def test_invalid_row(key, value):
    data = json.loads(AUDIT["RECORD"].read_text())
    data["pullRequests"][0][key] = value
    with pytest.raises(ValueError):
        AUDIT["validate"](data)
