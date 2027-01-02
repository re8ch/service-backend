"""Reconcile trusted GitHub events without executing agent output or repository text."""
import json
import os
import re
import time
import urllib.request

HUBS = {
    "8iops": 1391175236,
    "aesthete-robotics": 1391169172,
    "anycam-app": 1391169567,
    "anysiteonearth": 1391169758,
    "asymmachine": 1391172530,
    "biziops": 1391175390,
    "compocv": 1391170475,
    "farseer-video": 1391170644,
    "garageband-mcp": 1391170796,
    "jjklive": 1391170941,
    "lizhang-ledger": 1391171165,
    "motor-muscle-sim": 1391171306,
    "re8ch": 1391171949,
    "seeisbelieving": 1391170104,
    "siren-observer": 1391175099,
}
BOT = "re8ch-enterprise-collaboration"


def gql(query, **variables):
    data = json.dumps(dict(query=query, variables=variables)).encode()
    req = urllib.request.Request("https://api.github.com/graphql", data, {
        "Authorization": "Bearer " + os.environ["TOKEN"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as response:
        result = json.load(response)
    if result.get("errors"):
        raise RuntimeError([e["message"][:160] for e in result["errors"]])
    return result["data"]


def hub(org, fields):
    obj = gql('query($org:String!){repository(owner:$org,name:"product-prd"){id databaseId isPrivate '
              + fields + '}}', org=org)["repository"]
    if not obj["isPrivate"] or obj["databaseId"] != HUBS[org]:
        raise PermissionError("hub mismatch")
    return obj


def target(org, rid, n, e, issues):
    if e["repo"] == "product-prd" and rid != HUBS[org]:
        return
    if e["kind"] == "issues" and rid == HUBS[org]:
        return n
    refs = set(e.get("hub_refs", []))
    # Look for the source in existing requirements, even without a PRD reference in the event.
    link = source(org, n, e)
    for item in issues:
        if re.search(re.escape(link) + r"(?![a-zA-Z0-9/])", item["body"]):
            refs.add(item["number"])
    if len(refs) == 1:
        return refs.pop()


def source(org, n, e):
    return 'https://github.com/{}/{}/{}/{}'.format(org, e["repo"], e["kind"], e.get("sha") or n)


def read(org, n):
    return hub(org, 'issue(number:%d)' % n + '''{id state locked title body updatedAt authorAssociation author{... on User{databaseId}}
        assignees(first:1){totalCount} closedByPullRequestsReferences(first:5){nodes{state}}
        labels(first:50){nodes{name}} comments(last:50){nodes{body author{login}} totalCount}
        projectItems(first:20){nodes{id project{number url closed}
        fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}}}}}''')["issue"]


def busy(item):
    if (not item or item["state"] != "OPEN" or item["locked"] or item["assignees"]["totalCount"]
            or (item["authorAssociation"] not in ("MEMBER", "OWNER", "COLLABORATOR")
                and (item.get("author") or {}).get("databaseId") != 61690719)
            or any(p["state"] == "OPEN" for p in item["closedByPullRequestsReferences"]["nodes"])
            or item["comments"]["totalCount"] >= 50):
        return True
    labels = {v["name"].lower() for v in item["labels"]["nodes"]}
    if labels & {"claimed", "in progress", "agent:working", "do not automate", "wontfix"}:
        return True
    if re.search(r"(?i)(?:claude|codex|agent).{0,24}(?:认领|接手|负责|处理中|working on|claimed)", item.get("body", "")):
        return True
    return any((c.get("author") or {}).get("login") != BOT and
               re.search(r'claude|codex|agent|领[取用]|认领|接手|处理中|正在|working on|claimed|/pull/', c["body"]
                         + str((c.get("author") or {}).get("login")), re.I)
               for c in item["comments"]["nodes"])


def board(org, item):
    prefix = f"https://github.com/orgs/{org}/projects/"
    opts = {p["project"]["number"] for p in item["projectItems"]["nodes"]
            if p["project"]["url"].startswith(prefix) and not p["project"]["closed"]}
    opts.update(int(x) for x in re.findall(re.escape(prefix) + r'([1-9]\d{0,6})\b', item["body"]))
    return opts.pop() if len(opts) == 1 else None


def valid(e):
    """The event comes from the delivery App, but its names were written by others."""
    sha = e.get("sha", "")
    refs = e.get("hub_refs", [])
    return (e.get("kind") in ("issues", "pull", "commit") and e.get("action") not in ("", None, "deleted", "transferred")
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", e.get("repo") or "") and e["repo"] not in (".", "..")
            and (e["kind"] != "commit" or re.fullmatch("[a-f0-9]{40}", sha) and sha != "0" * 40)
            and isinstance(refs, list) and len(refs) <= 5 and all(type(n) is int and 1 <= n < 10**9 for n in refs))


def reconcile(org, rid, n, e):
    """Move the status of a card that is already on the board. Nothing is created and nobody is called."""
    if not valid(e):
        print("No board event")
        return
    recent = hub(org, 'issues(first:60,states:OPEN,orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number body}}')
    num = target(org, rid, n, e, recent["issues"]["nodes"])
    if not num:
        print("No unique requirement. No writes.")
        return
    item = read(org, num)
    if busy(item):
        print("Defer to existing work or owner")
        return
    direct = rid == HUBS[org] and e["kind"] == "issues" and e["repo"] == "product-prd"
    progress = e["kind"] in ("pull", "commit")
    # Require a direct hub issue or an exact backlink in trusted issue text.
    # Never rely on a reference supplied solely by a webhook payload.
    if not direct and not (progress and re.search(re.escape(source(org, n, e)) + r"(?![a-zA-Z0-9/])", item["body"])):
        print("No confirmed board source")
        return
    names = {v["name"].lower() for v in item["labels"]["nodes"]}
    if (names & {"needs discussion", "decision needed"} or {v for v in names if v.startswith("status/")} - {"status/ready"}
            or re.search("跨项目依赖|决策分歧|需要讨论|decision needed|cross.project dependency", item["title"], re.I)):
        return
    project = board(org, item)
    if not project:
        return
    p = gql('''query($o:String!,$n:Int!){organization(login:$o){projectV2(number:$n){
        id closed public field(name:"Status"){... on ProjectV2SingleSelectField{id options{id name}}}}}}''',
            o=org, n=project)["organization"]["projectV2"]
    if not p or p["closed"] or p["public"] or not p["field"]:
        return

    def card(obj):
        return next((v for v in obj["projectItems"]["nodes"] if v["project"]["url"] ==
                     f"https://github.com/orgs/{org}/projects/{project}"), None)

    row = card(item)
    if not row:
        print("No existing card")
        return
    status = "In Progress" if progress else "Todo"
    option = next((v for v in p["field"]["options"] if v["name"].lower() == status.lower()), None)
    old = (row.get("fieldValueByName") or {}).get("name")
    if not option or (old and not (old.lower() == "todo" and progress)):
        return
    latest = read(org, num)
    if busy(latest) or latest != item:
        raise RuntimeError("State changed, defer to newer event")
    gql('''mutation($p:ID!,$i:ID!,$f:ID!,$s:String!){updateProjectV2ItemFieldValue(input:{
        projectId:$p,itemId:$i,fieldId:$f,value:{singleSelectOptionId:$s}}){projectV2Item{id}}}''',
        p=p["id"], i=row["id"], f=p["field"]["id"], s=option["id"])
    if ((card(read(org, num)) or {}).get("fieldValueByName") or {}).get("name") != option["name"]:
        raise RuntimeError("status not confirmed")
    print("Verified board", project, status)


if __name__ == "__main__":
    env = os.environ
    for attempt in range(3):
        try:
            reconcile(env["PRODUCT"], int(env["REPO_ID"]), int(env["NUMBER"]), json.loads(env.get("EVIDENCE") or "{}"))
            break
        except (TimeoutError, OSError) as exc:
            if attempt == 2 or getattr(exc, "code", 500) < 500:
                raise
            time.sleep(5 * (attempt + 1))
