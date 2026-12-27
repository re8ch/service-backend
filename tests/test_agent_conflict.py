"""Replay the inline router offline with fake API responses."""
import http.client
import io
import json
import os
from pathlib import Path
import yaml
import time

import pytest


def replay(monkeypatch, statuses, calls, sleeps, retry=""):
    source = (Path(__file__).resolve().parents[1] / ".github/workflows/product-alignment.yml").read_text()
    code = yaml.safe_load(source)["jobs"]["route"]["steps"][0]["run"]
    for k, v in dict(PRODUCT="re8ch", EVENT="pull_request", REPO_ID="1367237854",
                     NUMBER="5978", RECEIPT="a"*64, TOKEN="fake",
                     EVIDENCE=json.dumps(dict(kind="pull", repo="service-backend", action="synchronize"))).items():
        monkeypatch.setenv(k, v)

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, url, body, headers):
            calls.append((method, url, body, headers.get("Idempotency-Key")))

        def getresponse(self):
            payload = dict(agent_trigger_run_id="apirun_test", id="apirun_test",
                           agent_id=os.environ["AGENT"], api_trigger_id=os.environ["CHANNEL"],
                           status="completed")
            result = io.BytesIO(json.dumps(payload).encode())
            result.status = statuses.pop(0)
            result.getheader = lambda *args: retry
            return result

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(time, "sleep", sleeps.append)
    for key in ("CHANNEL", "AGENT"):
        monkeypatch.setenv(key, "")
    exec(code, {})


def test_same_receipt_after_conflict(monkeypatch):
    calls, sleeps = [], []
    replay(monkeypatch, [409, 202, 200], calls, sleeps, "21")
    assert calls[0] == calls[1] and calls[0][-1] == "a"*64
    assert calls[2][0] == "GET" and sleeps == [21, 8]


@pytest.mark.parametrize("codes,expected", [
    ([409]*4, 4), ([403], 1), ([202, 409], 2), ([401], 1)
])
def test_bounded_failure(monkeypatch, codes, expected):
    calls = []
    with pytest.raises(SystemExit) as exc:
        replay(monkeypatch, codes, calls, [])
    assert exc.value.code != 0 and len(calls) == expected
    assert all(c == calls[0] for c in calls if c[0] == "POST")


def test_deadline(monkeypatch):
    calls = []
    with pytest.raises(SystemExit, match="outcome unknown"):
        replay(monkeypatch, [409], calls, [], "600")
    assert len(calls) == 1
