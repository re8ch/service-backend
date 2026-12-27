"""Replay the inline router offline with fake API responses."""
import http.client
import io
import json
import os
from pathlib import Path
import yaml
import time

import pytest


def replay(monkeypatch, statuses, calls, sleeps, retry="", conflict_body=None, output=None):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    if output:
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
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
            status = statuses.pop(0)
            body = conflict_body if status == 409 and conflict_body is not None else json.dumps(payload).encode()
            result = io.BytesIO(body)
            result.status = status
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


def test_credit_exhaustion_stops_without_leaking_details(monkeypatch, capsys, tmp_path):
    calls, sleeps = [], []
    body = b'{"error":{"code":"insufficient_workspace_credits","message":"PRIVATE"}}'
    with pytest.raises(SystemExit, match="insufficient_workspace_credits") as exc:
        replay(monkeypatch, [409], calls, sleeps, conflict_body=body, output=tmp_path / "out")
    assert (tmp_path / "out").read_text() == "credits_blocked=true\n"
    assert len(calls) == 1 and not sleeps
    assert "PRIVATE" not in str(exc.value) + capsys.readouterr().out


@pytest.mark.parametrize("body", [b"", b"[]", b'{"error":"PRIVATE"}',
                                  b'{"error":{"code":"PRIVATE"}}', b"PRIVATE"*3000])
def test_unknown_conflict_does_not_claim_credit_failure(monkeypatch, capsys, body):
    calls = []
    replay(monkeypatch, [409, 202, 200], calls, [], conflict_body=body)
    output = capsys.readouterr().out
    assert "cause unconfirmed" in output and "PRIVATE" not in output
    assert calls[0] == calls[1]


@pytest.mark.parametrize("case", ["existing", "missing", "busy", "decision", "unlinked", "public", "changed", "claimed", "blocked", "triage"])
def test_credit_fallback_only_updates_confirmed_existing_card(monkeypatch, case):
    from operations.portfolio import coordinate as c
    monkeypatch.setenv("BOARD_ONLY", "true")
    url = "https://github.com/orgs/re8ch/projects/13"
    event = dict(kind="pull", repo="example", hub_refs=[4])
    item = dict(body=url + (" " if case == "unlinked" else " " + c.source("re8ch", 2, event)),
                title="decision needed" if case == "decision" else "work", state="OPEN",
                locked=False, authorAssociation="MEMBER", assignees=dict(totalCount=int(case == "busy")),
                comments=dict(totalCount=0, nodes=[]), labels=dict(nodes=[dict(name="status/"+case)] if case in ("claimed","blocked","triage") else []),
                closedByPullRequestsReferences=dict(nodes=[]))
    writes, reads = [], []

    def read(*args):
        reads.append(1)
        card = dict(id="row", project=dict(url=url, number=13, closed=False),
                    fieldValueByName=dict(name="In Progress" if writes else "Todo"))
        return dict(item, locked=case == "changed" and len(reads) > 1,
                    projectItems=dict(nodes=[] if case == "missing" else [card]))

    def gql(query, **args):
        if query.startswith("mutation"):
            assert "updateProjectV2ItemFieldValue" in query
            writes.append(args)
            return {}
        return dict(organization=dict(projectV2=dict(id="p", closed=False, public=case == "public",
                    field=dict(id="f", options=[dict(id="s", name="In Progress")]))))

    monkeypatch.setattr(c, "hub", lambda *args: dict(issues=dict(nodes=[])))
    monkeypatch.setattr(c, "read", read)
    monkeypatch.setattr(c, "gql", gql)
    if case == "changed":
        with pytest.raises(RuntimeError, match="State changed"):
            c.reconcile("re8ch", 1, 2, event)
    else:
        c.reconcile("re8ch", 1, 2, event)
    assert writes == ([dict(p="p", i="row", f="f", s="s")] if case == "existing" else [])
