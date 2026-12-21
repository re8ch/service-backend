import pytest
from test_controller import controller as c


def test_renewal_uses_version_and_refreshes_idle_holder(monkeypatch):
    clock = [0]
    writes = []
    monkeypatch.setattr(c.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(c, 'renewed_at', None)
    monkeypatch.setattr(c, 'request', lambda path: {
        'metadata': {'resourceVersion': '42'},
        'spec': {'holderIdentity': c.HOLDER, 'renewTime': c.now()}})
    monkeypatch.setattr(c, 'patch', lambda path, body: writes.append(body))
    assert c.is_leader()
    for clock[0] in range(10, 61, 10):
        c.require_leader()
    assert len(writes) == 4
    assert all(body['metadata']['resourceVersion'] == '42' for body in writes)


@pytest.mark.parametrize('owner', ['other', c.HOLDER])
def test_stale_reconciliation_cannot_write(monkeypatch, owner):
    monkeypatch.setattr(c, 'renewed_at', None)
    monkeypatch.setattr(c, 'request', lambda path: {
        'spec': {'holderIdentity': owner, 'renewTime': '2000-01-01T00:00:00Z'}})
    with pytest.raises(RuntimeError, match='lease lost'):
        c.require_leader()
