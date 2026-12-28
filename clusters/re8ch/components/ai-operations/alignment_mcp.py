"""Private, stateless streamable HTTP MCP for the two product coordinators."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.error

LOG = logging.getLogger("alignment-mcp")
# Only SHA-256 verifiers of dedicated random agent credentials, never GitHub tokens.
SCOPES = {
    "pillars-infra": (191405802, 1391174976, "cfff11eb19e0612bc0adc0585c1c6ef7d6f78d22d1e4a369bef31dad5e37318b"),
    "strata-silica": (191405792, 1391174812, "f27d41d485bf4d9eefb3273578de10fcdf8b0739cc1889cdec732237462d2666"),
}
LOCKS = {name: threading.Lock() for name in SCOPES}
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
FIELDS = {
    "number": {"type": "integer", "minimum": 1, "maximum": 2147483647},
    "project": {"type": "integer", "minimum": 1, "maximum": 2147483647},
    "title": {"type": "string", "minLength": 1, "maxLength": 180},
    "body": {"type": "string", "minLength": 1, "maxLength": 12000},
    "status": {"type": "string", "minLength": 1, "maxLength": 100},
}
ACTIONS = {
    "list_issues": ("List recent product-prd issues.", ""),
    "read_issue": ("Read an issue and recent comments.", "number"),
    "create_issue": ("Create an issue, reusing an exact recent title.", "title body"),
    "update_issue": ("Replace the body of the specified issue.", "number body"),
    "comment_issue": ("Add a comment to an issue.", "number body"),
    "list_discussions": ("List recent product-prd discussions.", ""),
    "read_discussion": ("Read a discussion and recent comments.", "number"),
    "create_discussion": ("Start a General discussion, reusing an exact recent title.", "title body"),
    "comment_discussion": ("Add a top-level discussion comment.", "number body"),
    "list_projects": ("List open organization Projects and their numbers.", ""),
    "read_project": ("Read Project status options and product-prd issue cards.", "project"),
    "add_project_issue": ("Add this product-prd issue to the specified organization Project.", "project number"),
    "set_project_status": ("Set an existing product-prd card to a listed Status option.", "project number status"),
}


def tools(product):
    result = []
    for name, (description, args) in ACTIONS.items():
        names = args.split()
        read = name.startswith(("read_", "list_"))
        result.append({"name": name, "description": product + "/product-prd. " + description,
                       "inputSchema": {"type": "object", "properties": {k: FIELDS[k] for k in names},
                                       "required": names, "additionalProperties": False},
                       "annotations": {"readOnlyHint": read, "destructiveHint": name in
                                       ("update_issue", "set_project_status"), "openWorldHint": True}})
    return result


def validate(name, args):
    if not isinstance(name, str) or name not in ACTIONS or not isinstance(args, dict):
        raise ValueError("Unknown operation")
    if set(args) != set(ACTIONS[name][1].split()):
        raise ValueError("Wrong argument set")
    for k, v in args.items():
        field = FIELDS[k]
        if field["type"] == "integer":
            if type(v) is not int or not 1 <= v <= field["maximum"]:
                raise ValueError("Invalid number")
        elif not isinstance(v, str) or not v.strip() or len(v) > field["maxLength"]:
            raise ValueError("Invalid text")
        elif re.search(r'(?i)(?:github_pat_|gh[pousr]_|-----BEGIN .*PRIVATE KEY|\b[a-f0-9]{64}\b)', v):
            raise ValueError("Possible credential in text")


def token(product, name, github, sign):
    install, repo, _ = SCOPES[product]
    app = os.environ.get("GITHUB_COLLABORATION_APP_ID")
    if app != "5684186":
        raise PermissionError
    access = "read" if name.startswith(("list_", "read_")) else "write"
    permissions = {"metadata": "read"}
    if name == "read_issue":
        permissions.update(issues="read", organization_projects="read")
    elif "discussion" in name:
        permissions["discussions"] = access
    elif "project" in name:
        permissions.update(organization_projects=access, issues="read")
    else:
        permissions["issues"] = access
    jwt = sign(app, os.environ["GITHUB_COLLABORATION_PRIVATE_KEY"])
    return github(f"/app/installations/{install}/access_tokens", jwt, "POST",
                  {"repository_ids": [repo], "permissions": permissions})["token"]


def execute(product, name, args, github, sign):
    validate(name, args)
    bearer = token(product, name, github, sign)

    def gql(query, **variables):
        data = github("/graphql", bearer, "POST", {"query": query, "variables": variables})
        if data.get("errors"):
            kinds = [str(e.get("type", "unknown"))[:48] for e in data["errors"]]
            LOG.warning("GitHub GraphQL rejected %s %s %s", product, name, kinds)
            raise RuntimeError("GitHub GraphQL rejected operation")
        return data["data"]

    def repo(fields, number=None):
        decl = "$owner:String!" + (",$n:Int!" if number else "")
        params = {"owner": product}
        if number:
            params["n"] = number
        node = gql('query(' + decl + '){repository(owner:$owner,name:"product-prd"){id databaseId ' +
                   fields + '}}', **params)["repository"]
        if not node or node["databaseId"] != SCOPES[product][1]:
            raise PermissionError
        return node

    n, title, body = args.get("number"), args.get("title"), args.get("body")
    if "project" in name:
        if name == "list_projects":
            return gql('query($owner:String!){organization(login:$owner){projectsV2(first:50,query:"is:open"){nodes{number title url closed}}}}',
                       owner=product)["organization"]["projectsV2"]["nodes"]
        project = gql('''query($owner:String!,$n:Int!){organization(login:$owner){projectV2(number:$n){
            id title url closed number field(name:"Status"){... on ProjectV2SingleSelectField{id options{id name}}}
            items(first:80){nodes{id fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}}
            content{... on Issue{number repository{databaseId}}}}} }}}''',
                      owner=product, n=args["project"])["organization"]["projectV2"]
        if not project or project["closed"]:
            raise ValueError("Project missing or closed")
        cards = [{"number": item["content"]["number"], "status": (item.get("fieldValueByName") or {}).get("name")}
                 for item in project["items"]["nodes"] if item and
                 ((item.get("content") or {}).get("repository") or {}).get("databaseId") == SCOPES[product][1]]
        field = project.get("field") or {}
        if name == "read_project":
            return {"title": project["title"], "url": project["url"], "number": project["number"],
                    "statuses": [o["name"] for o in field.get("options", [])], "cards_first_80": cards}
        issue = repo("issue(number:$n){id projectItems(first:50){nodes{id project{id}} pageInfo{hasNextPage}}}", n)["issue"]
        items = issue["projectItems"]
        pid = project["id"]
        item = next((i["id"] for i in items["nodes"] if i and (i.get("project") or {}).get("id") == pid), None)
        if name == "add_project_issue":
            if not item:
                if items["pageInfo"]["hasNextPage"]:
                    raise ValueError("Incomplete membership list")
                item = gql('''mutation($p:ID!,$i:ID!){addProjectV2ItemById(input:{projectId:$p,contentId:$i}){item{id}}}''',
                           p=pid, i=issue["id"])["addProjectV2ItemById"]["item"]["id"]
            return {"url": project["url"], "issue": n, "item": item}
        option = next((o for o in field.get("options", []) if o["name"] == args["status"]), None)
        if not item or not option:
            raise ValueError("No matching card or Status")
        return gql('''mutation($p:ID!,$i:ID!,$f:ID!,$s:String!){updateProjectV2ItemFieldValue(input:{
            projectId:$p,itemId:$i,fieldId:$f,value:{singleSelectOptionId:$s}}){projectV2Item{id}}}''',
                   p=pid, i=item, f=field["id"], s=option["id"])
    kind = "discussion" if "discussion" in name else "issue"
    many = kind + "s"
    if n is None:
        categories = " discussionCategories(first:50){nodes{id name}}" if kind == "discussion" else ""
        data = repo(many + "(first:50,orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number title url}}" + categories)
        rows = data[many]["nodes"]
        if not title:
            return rows
        for row in rows:
            if row["title"] == title:
                return dict(row, reused=True)
        if kind == "issue":
            return gql('''mutation($r:ID!,$t:String!,$b:String!){createIssue(input:{
                repositoryId:$r,title:$t,body:$b}){issue{number url}}}''', r=data["id"], t=title, b=body)["createIssue"]["issue"]
        category = next((c for c in data["discussionCategories"]["nodes"] if c["name"] == "General"), None)
        if not category:
            raise ValueError("General category missing")
        return gql('''mutation($r:ID!,$c:ID!,$t:String!,$b:String!){createDiscussion(input:{
            repositoryId:$r,categoryId:$c,title:$t,body:$b}){discussion{number url}}}''',
                   r=data["id"], c=category["id"], t=title, b=body)["createDiscussion"]["discussion"]
    detail = ""
    if name == "read_issue":
        detail = """ state stateReason updatedAt labels(first:20){nodes{name}}
            projectItems(first:50){nodes{project{number title url}
            fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}}}
            pageInfo{hasNextPage}} """
    obj = repo(kind + "(number:$n){id number title url body " + detail +
               "comments(last:20){nodes{url body author{login}}}}", n)[kind]
    if not obj:
        raise ValueError("Item not found")
    if name.startswith("read_"):
        obj["body_truncated"] = len(obj["body"]) > 12000
        obj["body"] = obj["body"][:12000]
        obj["comments"] = [{"url": c["url"], "body": c["body"][:1200], "author": (c.get("author") or {}).get("login")} for c in obj["comments"]["nodes"]]
        return obj
    if name == "update_issue":
        return gql('''mutation($i:ID!,$b:String!){updateIssue(input:{id:$i,body:$b}){issue{number url}}}''',
                   i=obj["id"], b=body)["updateIssue"]["issue"]
    for comment in obj["comments"]["nodes"]:
        if comment["body"] == body:
            return {"url": comment["url"], "reused": True}
    if kind == "discussion":
        return gql('''mutation($i:ID!,$b:String!){addDiscussionComment(input:{
          discussionId:$i,body:$b}){comment{url}}}''', i=obj["id"], b=body)["addDiscussionComment"]["comment"]
    return gql('''mutation($i:ID!,$b:String!){addComment(input:{subjectId:$i,body:$b}){
        commentEdge{node{url}}}}''', i=obj["id"], b=body)["addComment"]["commentEdge"]["node"]


# Two private hubs, one explicit exchange. Only marked summaries cross.
HOST = "pillars-infra"
GUEST = "strata-silica"
ROOM = {HOST: 73, GUEST: 32}
STAGES = ("invite", "reply", "agree", "ack")
TURN = (HOST, GUEST, HOST, GUEST)
TAG = re.compile(r"^\[joint:([a-f0-9]{10}):(invite|reply|agree|ack)\]\s+")
ROOM_LOCK = threading.Lock()


def shared_rows(rows):
    return [c for c in rows if c.get("author") == "re8ch-enterprise-collaboration" or
            c.get("author") == "re8ch-enterprise-collaboration[bot]"]


def room_call(product, name, args, github, sign, dispatch):
    def local(org, op, **kw):
        return execute(org, op, {"number": ROOM[org], **kw}, github, sign)

    if name == "read_discussion":
        result = local(product, name)
        if product == GUEST:
            # Only the public-to-both envelope, never the host title, body or ordinary comments.
            result["joint_thread"] = [c for c in shared_rows(local(HOST, name)["comments"])
                                      if TAG.match(c["body"])]
        return result
    body = args["body"].strip()
    match = TAG.match(body)
    if not match:
        if body.startswith("[joint:"):
            raise ValueError("Invalid handoff")
        return local(product, name, body=body)
    ticket, stage = match.groups()
    pos = STAGES.index(stage)
    if (TURN[pos] != product or len(body) > 850 or
            re.search(r"(?i)https?://|@|<!--|\n\[joint:|(?:password|token|secret)\s*[:=]", body)):
        raise ValueError("Invalid shared summary")
    rows = shared_rows(local(HOST, "read_discussion")["comments"])
    turns = {m.group(2): c for c in rows if (m := TAG.match(c["body"])) and m.group(1) == ticket}
    if pos and STAGES[pos-1] not in turns:
        raise ValueError("Missing prior turn")
    if stage in turns:
        result = {"url": turns[stage]["url"], "reused": True}
        body = turns[stage]["body"]
    else:
        result = local(HOST, name, body=body)
    if product == GUEST:
        local(GUEST, name, body=body)
    if pos < 3 and STAGES[pos+1] not in turns:
        target = TURN[pos+1]
        dispatch({"product": target, "event": "joint_turn", "number": str(ROOM[target]),
                  "repo_id": str(SCOPES[target][1]),
                  "receipt": hashlib.sha256(f"joint:{ticket}:{stage}".encode()).hexdigest(),
                  "evidence": json.dumps({"ticket": ticket, "stage": STAGES[pos+1]})})
    return result


def serve(handler, github, sign, dispatch=None):
    def send(status, payload=None):
        data = b"" if payload is None else json.dumps(payload).encode()
        handler.send_response(status)
        if status == 401:
            handler.send_header("WWW-Authenticate", "Bearer")
        if status == 405:
            handler.send_header("Allow", "POST")
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    product = next((p for p in SCOPES if handler.path == "/alignment/" + p + "/mcp"), None)
    if not product:
        return send(404)
    if handler.headers.get("Origin") not in (None, "https://chatgpt.com", "https://api.re8ch.com"):
        return send(403)
    if handler.command != "POST":
        return send(405)
    if handler.headers.get_content_type() != "application/json":
        return send(415)
    try:
        size = int(handler.headers.get("Content-Length", 0))
        if not 0 < size <= 65536:
            return send(413)
        req = json.loads(handler.rfile.read(size))
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
            return send(400)
    except (ValueError, UnicodeError):
        return send(400)
    method, params = req.get("method"), req.get("params", {})
    response = {"jsonrpc": "2.0", "id": req.get("id")}
    # Public protocol discovery only. No project data or calls without credentials.
    if method == "initialize":
        v = params.get("protocolVersion") if isinstance(params, dict) else None
        result = {"protocolVersion": v if v in VERSIONS else "2025-06-18",
                  "capabilities": {"tools": {}}, "serverInfo": {"name": product + "-alignment", "version": "1.0.0"}}
    elif method == "notifications/initialized":
        return send(202)
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tools(product)}
    elif method == "tools/call":
        auth = handler.headers.get("Authorization", "")
        if not re.fullmatch("Bearer [0-9a-f]{64}", auth) or not hmac.compare_digest(
                hashlib.sha256(auth[7:].encode()).hexdigest(), SCOPES[product][2]):
            return send(401)
        if not isinstance(params, dict) or "id" not in req:
            return send(400)
        name, args = params.get("name"), params.get("arguments", {})
        try:
            validate(name, args)
            with LOCKS[product]:
                if name in ("comment_discussion", "read_discussion") and args.get("number") == ROOM[product]:
                    with ROOM_LOCK:
                        value = room_call(product, name, args, github, sign, dispatch)
                else:
                    value = execute(product, name, args, github, sign)
            LOG.info("alignment %s %s completed", product, name)
            result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
        except Exception as exc:
            code = exc.code if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            LOG.warning("alignment %s %s failed %s", product, name if isinstance(name, str) and name in ACTIONS else "unknown", code)
            result = {"isError": True, "content": [{"type": "text", "text": f"GitHub operation failed ({code}). Check authorization and read back before retrying."}]}
    else:
        return send(200, dict(response, error={"code": -32601, "message": "Method not found"}))
    return send(200, dict(response, result=result))
