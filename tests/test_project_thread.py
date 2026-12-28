from pathlib import Path
import runpy
import pytest

scope = runpy.run_path(str(Path(__file__).parents[1] / "operations/project-thread/run.py"))
candidate, authorized = scope["candidate"], scope["authorized"]


def test_scope():
    issue = {"user": {"id": 61690719}, "state": "open", "title": "Cloud: test", "body": "Target: pillars-infra/hotchecks"}
    assert authorized(issue, "pillars-infra/hotchecks")
    assert not authorized(issue, "strata-silica/storage-gitops-hotcheck")
    for extra in [{"user": {"id": 1}}, {"locked": True}, {"state": "closed"}, {"pull_request": {}}]:
        assert not authorized(dict(issue, **extra), "pillars-infra/hotchecks")


def test_receipt():
    code = "def test_a(): pass\ndef test_b(): pass\n"
    row = {"user": {"id": scope["BOT"]}, "body": "[proposal:x:0]\n```python\n" + code + "```"}
    assert candidate([row], "[proposal:x:0]") == code
    assert candidate([row], "[proposal:x:1]") is None
    assert candidate([dict(row, user={"id": 1})], "[proposal:x:0]") is None


@pytest.mark.parametrize("passed", [True, False])
def test_isolation(monkeypatch, passed):
    def run(args, **kw):
        assert "--network=none" in args and "--read-only" in args and "--cap-drop=ALL" in args
        assert not any(x.startswith("--env") for x in args)
        kw["stderr"].write(b"Ran 3 tests in 0.001s\nOK\n")
        return type("Result", (), {"returncode": 0 if passed else 1})
    monkeypatch.setattr(scope["subprocess"], "run", run)
    assert scope["verify"]("", "collect", "")[0] is passed


@pytest.mark.parametrize("org,key", [("pillars-infra", "p"), ("strata-silica", "s")])
def test_consult(monkeypatch, org, key):
    rows, calls, reports = [], [], []
    def hub(path, data=None):
        if data:
            rows.append(dict(data, user={"id": scope["BOT"]}))
        return rows
    fn = scope["consult"]
    monkeypatch.setattr(scope["time"], "sleep", lambda _: None)
    monkeypatch.setenv("AGY_KEY", "p")
    monkeypatch.setenv("STRATA_KEY", "s")
    monkeypatch.setitem(fn.__globals__, "antigravity", lambda t, k: calls.append((t, k)) or "review")
    args = (org, "a"*64, "1", hub, lambda stage, msg: reports.append(msg))
    rows.append({"user": {"id": 1}, "body": "[antigravity:aaaaaaaaaaaaaaaa]\ntest"})
    fn(*args)
    assert not calls and not reports
    rows.append(dict(rows[0], user={"id": scope["BOT"]}))
    fn(*args)
    fn(*args)
    assert calls == [("test", key)] and len(rows) == 3 and "review" in reports[-1]
    for bad in ["org/repo", "token=abc", "Strata", "https://internal", "密钥", "测"*801]:
        assert not scope["shareable"](bad)


def test_long_antigravity_answer(monkeypatch):
    from types import SimpleNamespace
    answer = "测试" * 800 + "最后一个断言"
    def run(cmd, **kwargs):
        return SimpleNamespace(stdout="image" if cmd[1] == "build" else answer)
    monkeypatch.setattr(scope["subprocess"], "run", run)
    assert scope["antigravity"]("设计测试", "fake-key") == answer


def test_async_consult(monkeypatch):
    rows, delays, reports = [], [], []
    def hub(path, data=None):
        if data:
            rows.append(dict(data, user={"id": scope["BOT"]}))
        return rows
    def wait(seconds):
        delays.append(seconds)
        if len(delays) == 3:
            hub("", {"body": "[antigravity:aaaaaaaaaaaaaaaa]\ncheck"})
    monkeypatch.setattr(scope["time"], "sleep", wait)
    monkeypatch.delenv("AGY_KEY", raising=False)
    args = ("pillars-infra", "a"*64, "1", hub, lambda stage, msg: reports.append(msg))
    scope["consult"](*args, explicit=True)
    assert delays == [10]*3 and len(reports) == 1
    rows.clear()
    with pytest.raises(RuntimeError, match="Missing explicit"):
        scope["consult"](*args, explicit=True)


@pytest.mark.parametrize("org", ["pillars-infra", "strata-silica"])
def test_private_context(monkeypatch, org):
    import base64
    import json
    _, repo, repo_id, module, *_ = scope["PROJECTS"][org]
    target = org + "/" + repo
    issue = {"title": "Antigravity: 代码", "body": "Target: " + target + "\n" + "原文"*900,
             "html_url": "https://github.com/" + org + "/product-prd/issues/1"}
    def dest(path):
        return {"": dict(id=repo_id, private=True, full_name=target, default_branch="main"),
                "/commits/main": {"sha": "abc"},
                f"/contents/{module}.py?ref=abc": dict(type="file", encoding="base64",
                                                       content=base64.b64encode(b"def f(): pass"))}[path]
    rows = [{"user": {"id": scope["BOT"]}, "body": "[antigravity-private:aaaaaaaaaaaaaaaa]\n" + target}]
    calls = []
    fn = scope["consult"]
    monkeypatch.setenv("PRIVATE_PRODUCTS", org)
    monkeypatch.setenv("AGY_KEY", "free")
    monkeypatch.delenv("AGY_PRIVATE_CREDENTIAL", raising=False)
    monkeypatch.setitem(fn.__globals__, "antigravity", lambda t, k: calls.append((json.loads(t), k)) or "review")
    args = (org, "a"*64, "1", lambda *a: rows, lambda *a: None, True, issue, dest)
    with pytest.raises(RuntimeError, match="dedicated"):
        fn(*args)
    assert not calls
    monkeypatch.setenv("AGY_PRIVATE_CREDENTIAL", "paid")
    fn(*args)
    data, key = calls[0]
    assert key == "paid" and data["body"] == issue["body"] and data["assignment"] == target
    assert data["implementation"]["source"] == "def f(): pass" and data["comments"][0]["body"] == rows[0]["body"]
    for body in ["Target: other/repo", "ghp_" + "a"*30]:
        issue["body"] = body
        with pytest.raises(RuntimeError):
            fn(*args)
    assert len(calls) == 1
