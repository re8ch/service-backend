import hashlib
import importlib.util
import io
import json
from email.message import Message
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location("alignment_mcp", Path(__file__).parents[1] / "clusters/re8ch/components/ai-operations/alignment_mcp.py")
mcp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp)


def test_agent_boundary(monkeypatch):
    monkeypatch.setenv("GITHUB_COLLABORATION_APP_ID", "5684186")
    monkeypatch.setenv("GITHUB_COLLABORATION_PRIVATE_KEY", "fixture")
    for i, (org, (install, repo, _)) in enumerate(mcp.SCOPES.items()):
        key = str(i)*64
        monkeypatch.setitem(mcp.SCOPES, org, (install, repo, hashlib.sha256(key.encode()).hexdigest()))
        calls = []
        def github(*args):
            calls.append(args)
            return {"token": "fixture"}
        for name, permission in [("create_discussion", "discussions"), ("add_project_issue", "organization_projects"), ("update_issue", "issues")]:
            mcp.token(org, name, github, lambda *a: "signed")
            assert calls[-1][0] == f"/app/installations/{install}/access_tokens"
            assert calls[-1][3]["repository_ids"] == [repo]
            assert calls[-1][3]["permissions"][permission] == "write"
        data = json.dumps(dict(jsonrpc="2.0", id=1, method="tools/call", params={"name": "list_issues"})).encode()
        headers = Message()
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(data))
        headers["Authorization"] = "Bearer " + str(1-i)*64
        statuses = []
        handler = SimpleNamespace(path=f"/alignment/{org}/mcp", command="POST", headers=headers,
                                  rfile=io.BytesIO(data), wfile=io.BytesIO(), send_response=statuses.append,
                                  send_header=lambda *a: None, end_headers=lambda: None)
        mcp.serve(handler, github, None)
        assert statuses == [401] and len(calls) == 3


def test_shared_thread(monkeypatch):
    import pytest
    rows = {o: [] for o in mcp.SCOPES}
    rows[mcp.HOST].append({"body": "private", "author": "user"})
    def fake(org, name, args, *unused):
        assert args["number"] == mcp.ROOM[org]
        if name == "read_discussion":
            return {"comments": rows[org]}
        item = {"author": "re8ch-enterprise-collaboration", "body": args["body"], "url": "ok"}
        rows[org].append(item)
        return item
    monkeypatch.setattr(mcp, "execute", fake)
    jobs = []
    def send(org, stage):
        return mcp.room_call(org, "comment_discussion", {"body": f"[joint:abcd123456:{stage}] summary"},
                             None, None, jobs.append)
    with pytest.raises(ValueError):
        send(mcp.GUEST, "reply")
    with pytest.raises(ValueError):
        send(mcp.GUEST, "invite")
    for org, stage in zip(mcp.TURN, mcp.STAGES):
        send(org, stage)
    assert send(mcp.HOST, "invite")["reused"]
    assert [j["product"] for j in jobs] == list(mcp.TURN[1:])
    result = mcp.room_call(mcp.GUEST, "read_discussion", {}, None, None, jobs.append)
    assert len(result["joint_thread"]) == 4 and "private" not in str(result)
