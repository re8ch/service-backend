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
