from operations.portfolio import coordinate as c


def test_resolution():
    e = dict(repo="implementation", kind="pull")
    link = c.source("re8ch", 45, e)
    items = [dict(number=9, body=link+"0")]
    assert not c.target("re8ch", 1, 45, e, items)
    items.append(dict(number=8, body=link))
    assert c.target("re8ch", 1, 45, e, items) == 8
    assert not c.target("re8ch", 1, 45, dict(e, hub_refs=[2]), items)
    assert not c.target("re8ch", 1, 45, dict(kind="issues", repo="product-prd"), [])


def test_ownership():
    item = dict(state="OPEN", locked=False, authorAssociation="MEMBER", assignees=dict(totalCount=0),
                comments=dict(totalCount=0, nodes=[]), labels=dict(nodes=[]),
                closedByPullRequestsReferences=dict(nodes=[]))
    assert not c.busy(item)
    assert c.busy(dict(item, assignees=dict(totalCount=1)))
    assert c.busy(dict(item, closedByPullRequestsReferences=dict(nodes=[dict(state="OPEN")])))
    assert c.busy(dict(item, comments=dict(totalCount=1, nodes=[dict(body="接手", author=dict(login="claude"))])))
    assert c.busy(dict(item, authorAssociation="NONE"))
    owner = dict(item, authorAssociation="NONE", author=dict(databaseId=61690719))
    assert not c.busy(owner)
    assert c.busy(dict(owner, assignees=dict(totalCount=1)))
    assert c.busy(dict(owner, author=dict(databaseId=1)))


def test_board_scope():
    link = "https://github.com/orgs/re8ch/projects/"
    item = dict(body=link+"13", projectItems=dict(nodes=[]))
    assert c.board("re8ch", item) == 13
    assert not c.board("8iops", item)
    assert not c.board("re8ch", dict(item, body=link+"13 "+link+"2"))

def test_body_claim():
    item = dict(state="OPEN", locked=False, authorAssociation="MEMBER", assignees=dict(totalCount=0),
                comments=dict(totalCount=0, nodes=[]), labels=dict(nodes=[]), body="Claude 已接手",
                closedByPullRequestsReferences=dict(nodes=[]))
    assert c.busy(item)


def test_only_existing_cards_move(monkeypatch):
    sha, writes = "a" * 40, []
    event = dict(repo="app", kind="commit", sha=sha, action="pushed")
    link = c.source("re8ch", 0, event)
    url = "https://github.com/orgs/re8ch/projects/13"
    row = dict(id="card", project=dict(number=13, url=url, closed=False), fieldValueByName=dict(name="Todo"))
    item = dict(id="i", title="Ship it", state="OPEN", locked=False, authorAssociation="MEMBER", assignees=dict(totalCount=0),
                comments=dict(totalCount=0, nodes=[]), labels=dict(nodes=[]), body=link,
                closedByPullRequestsReferences=dict(nodes=[]), projectItems=dict(nodes=[row]))

    def gql(query, **values):
        if query.startswith("mutation"):
            assert "updateProjectV2ItemFieldValue" in query
            writes.append(values["s"])
            row["fieldValueByName"] = dict(name="In Progress")
            return {}
        return dict(organization=dict(projectV2=dict(id="p", closed=False, public=False, field=dict(
            id="f", options=[dict(id="1", name="Todo"), dict(id="2", name="In Progress")]))))

    monkeypatch.setattr(c, "gql", gql)
    monkeypatch.setattr(c, "hub", lambda org, fields: dict(issues=dict(nodes=[dict(number=8, body=link)])))
    monkeypatch.setattr(c, "read", lambda org, n: item)
    c.reconcile("re8ch", 1, 0, event)
    c.reconcile("re8ch", 1, 0, event)
    assert writes == ["2"]
    row["fieldValueByName"] = dict(name="Todo")
    item["projectItems"] = dict(nodes=[])
    item["body"] += " " + url
    c.reconcile("re8ch", 1, 0, event)
    assert writes == ["2"], "a missing card is not created"


def test_untrusted_event_data():
    good = dict(repo="app", kind="pull", action="opened")
    assert c.valid(good)
    for bad in (dict(repo="../x"), dict(repo=".."), dict(kind="discussions"), dict(action="deleted"), dict(action=""),
                dict(hub_refs=["1"]), dict(hub_refs=[0]), dict(kind="commit", sha="0" * 40), dict(kind="commit")):
        assert not c.valid(dict(good, **bad)), bad
    assert not c.valid({})
