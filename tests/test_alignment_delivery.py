"""Execute the real workflow Python against an isolated transport and clock."""
from pathlib import Path
import io
import json
import http.client
import time
import pytest
import yaml

SCRIPT = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/product-alignment.yml").read_text())["jobs"]["route"]["steps"][0]["run"]


def simulate(monkeypatch, replies, keys, **overrides):
    for key, value in dict(PRODUCT="pillars-infra", TOKEN="fixture", RECEIPT="a"*64,
                           NUMBER="69", REPO_ID="1", EVENT="issues").items():
        monkeypatch.setenv(key, value)
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    clock = [0]
    monkeypatch.setattr(time, "sleep", lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    class Connection:
        def __init__(self, host, timeout):
            assert host == "api.chatgpt.com"
        def request(self, method, path, body, headers):
            self.post = method == "POST"
            if self.post:
                keys.append(headers["Idempotency-Key"])
        def getresponse(self):
            item = replies.pop(0)
            if item == "timeout":
                raise TimeoutError
            data = {"agent_trigger_run_id": "apirun_test"} if self.post else {
                "id": "apirun_test", "status": item,
                "api_trigger_id": scope["env"]["CHANNEL"],
                "agent_id": "other" if item == "mismatch" else scope["env"]["AGENT"],
                "error": {"code": "run_failed"}}
            response = io.BytesIO(json.dumps(data).encode())
            response.status = item if isinstance(item, int) else (202 if self.post else 200)
            response.getheader = lambda *args: ""
            return response
        def close(self):
            pass
    scope = {}
    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    exec(compile(SCRIPT, "route-step", "exec"), scope)
    assert not replies
    return scope["request"]["input"]


def test_retry_keys(monkeypatch):
    keys = []
    simulate(monkeypatch, ["timeout", 429, "accepted", 503, "failed", "accepted", "completed"], keys)
    assert keys == ["a"*64]*3 + ["a"*64 + "-retry-1"]


@pytest.mark.parametrize("states,posts", [
    ([403], 1), (["accepted", "mismatch"], 1), (["accepted"] + ["timeout"]*4, 1),
    (["accepted", "failed"]*3, 3), (["accepted"] + ["in_progress"]*46, 1)])
def test_fail_closed(monkeypatch, states, posts):
    keys = []
    with pytest.raises(SystemExit):
        simulate(monkeypatch, states, keys)
    assert len(keys) == posts


@pytest.mark.parametrize("product,repo,number", [
    ("pillars-infra", "1391174976", "69"), ("strata-silica", "1391174812", "29")])
def test_receipt_scope(monkeypatch, product, repo, number):
    args = dict(PRODUCT=product, REPO_ID=repo, NUMBER=number, EVENT="issue_comment")
    for change in ({}, {"NUMBER": "1"}, {"REPO_ID": "2"}, {"EVENT": "issues"},
                   {"PRODUCT": "pillars-infra" if number == "29" else "strata-silica"}):
        text = simulate(monkeypatch, ["accepted", "completed"], [], **{**args, **change})
        if change:
            assert "只读" in text and "comment_issue" not in text
        else:
            assert "comment_issue" in text and f"#{number}" in text and product in text
