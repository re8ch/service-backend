"""Public product backlog consumer; private repositories never enter hosted jobs."""
import base64
import hashlib
import json
import io
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

LOG = logging.getLogger("agent-product-worker")
SCOPE = json.loads(Path(__file__).with_name("agent_product_scope.json").read_text())
REPOSITORIES = frozenset(SCOPE["repositories"])
AGENTS = tuple(SCOPE["agents"])
HOST = "8iops/agent-gitops"
WORKFLOW = "agent-town-task.yml"
PREFIX = "hosted-product://"
LOCK = threading.RLock()
WAKE = threading.Event()
_TOKEN = ("", 0)
_SEEN = {}
_RUNS = ([], 0)
_RUNS_LOCK = threading.Lock()
RUN_PAGE_SIZE = 20
RUN_RECENT_PAGES = 5
RUN_RECOVERY_PAGES = 50
UNIT = re.compile(r"(?m)^#{1,6}\s+(?:\[\s*\]\s*)?(?:\*\*)?(AT-[A-Za-z0-9]+-\d{2}|GB-\d{2})\b([^\n]*)")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def token(c):
    # The existing server-held Delivery App targets only this execution repository.
    global _TOKEN
    if _TOKEN[1] > time.time():
        return _TOKEN[0]
    app_id = c.os.environ["GITHUB_DELIVERY_APP_ID"]
    jwt = c.app_jwt(app_id, c.os.environ["GITHUB_DELIVERY_PRIVATE_KEY"])
    installation = c.github_json(f"/repos/{HOST}/installation", jwt)
    if str(installation.get("app_id")) != app_id:
        raise ValueError("hosted installation differs")
    value = c.github_json(f"/app/installations/{installation['id']}/access_tokens", jwt, "POST", {
        "repositories": ["agent-gitops"],
        "permissions": {"metadata": "read", "contents": "read", "actions": "write"},
    })["token"]
    _TOKEN = (value, time.time() + 3000)
    return value


def run_page(c, delivery, page):
    value = c.github_json(f"/repos/{HOST}/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page={RUN_PAGE_SIZE}&page={page}", delivery)
    rows = value.get("workflow_runs") if isinstance(value, dict) else None
    if (not isinstance(rows, list) or len(rows) > RUN_PAGE_SIZE or any(
            not isinstance(row, dict) or type(row.get("id")) is not int
            or row["id"] <= 0 or not isinstance(row.get("status"), str)
            for row in rows)):
        raise ValueError("invalid complete workflow run page")
    return rows


def runs(c, delivery):
    global _RUNS
    with _RUNS_LOCK:
        if _RUNS[1] <= time.time():
            observed = []
            # Keep the same latest100 coverage, with smaller response bodies.
            # Publish the cache only after every required page parses fully.
            for page in range(1, RUN_RECENT_PAGES + 1):
                rows = run_page(c, delivery, page)
                observed.extend(rows)
                if len(rows) < RUN_PAGE_SIZE:
                    break
            _RUNS = (observed, time.time() + 10)
        return _RUNS[0]


def public_read(c, repository, path):
    if repository not in REPOSITORIES:
        raise PermissionError("product repository is outside reviewed scope")
    read_token = c.installation_token("re8ch/service-backend", "intake")
    metadata = c.github_json(f"/repos/{repository}", read_token)
    if metadata.get("private") is not False or metadata.get("full_name") != repository:
        raise PermissionError("hosted product source must be public")
    return c.github_json(f"/repos/{repository}/{path}", read_token), metadata


def units(issue):
    if "product_units" in issue:
        return issue["product_units"]
    body = str(issue.get("body") or "").replace("\\n", "\n")
    matches = list(UNIT.finditer(body))
    if matches:
        return [(m.group(1), m.group(1) + m.group(2), body[m.start():
                 matches[i + 1].start() if i + 1 < len(matches) else len(body)])
                for i, m in enumerate(matches)]
    creative = re.search(r"GB-\d{2}", str(issue.get("title") or ""))
    unit = creative.group() if creative else "issue-" + str(issue["number"])
    return [(unit, str(issue["title"]), body)]


def discussion_units(c, repository, issue):
    """Use real linked Discussion revisions while retaining the real Issue parent."""
    issue = dict(issue)
    issue["product_updated"] = issue["updated_at"]
    title = str(issue.get("title") or "")
    creative = re.search(r"GB-\d{2}", title)
    if "agenttown" not in title.lower() and creative is None:
        return issue
    pattern = r"https://github\.com/" + re.escape(repository) + r"/discussions/([1-9][0-9]*)\b"
    numbers = list(dict.fromkeys(re.findall(pattern, str(issue.get("body") or ""))))
    owner, name = repository.split("/", 1)
    selected = {}
    read_token = c.installation_token("re8ch/service-backend", "intake")
    query = "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){nameWithOwner isPrivate discussion(number:$number){title body url updatedAt}}}"
    for number in numbers:
        value = c.github_json("/graphql", read_token, "POST", {"query": query,
            "variables": {"owner": owner, "name": name, "number": int(number)}})
        repo = (value.get("data") or {}).get("repository") or {}
        if repo.get("isPrivate") is not False or repo.get("nameWithOwner") != repository:
            raise PermissionError("Discussion source is not the exact public repository")
        discussion = repo.get("discussion") or {}
        if not discussion.get("body"):
            continue
        if creative and creative.group() not in discussion.get("title", ""):
            continue
        values = units({"number": issue["number"], "title": discussion["title"], "body": discussion["body"]})
        for unit, label, context in values:
            if creative and unit != creative.group():
                continue
            selected[unit] = (unit, label, "Source Discussion: " + discussion["url"] + "\n" + context)
        issue["product_updated"] = max(issue["product_updated"], discussion["updatedAt"])
    if selected:
        issue["product_units"] = list(selected.values())
    return issue


def descriptor(value):
    return PREFIX + base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")


def decode(reference):
    if not str(reference).startswith(PREFIX):
        return None
    encoded = reference[len(PREFIX):]
    value = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    if (not {"sha", "unit", "updated"}.issubset(value)
            or set(value) - {"sha", "unit", "updated", "reviewRun", "patch"}
            or not re.fullmatch(r"[0-9a-f]{40}", value["sha"])
            or not isinstance(value["unit"], str) or len(value["unit"]) > 128):
        raise ValueError("invalid product source descriptor")
    return value


def is_hosted(item):
    reference = str(item.get("externalRef") or "")
    return (reference.startswith(PREFIX) or reference.startswith("https://github.com/" + HOST + "/actions/")
            or reference.startswith("github-actions://" + HOST + "/run/"))


def result(c, run_id, delivery):
    artifacts = c.github_json(f"/repos/{HOST}/actions/runs/{int(run_id)}/artifacts", delivery)["artifacts"]
    artifact = next(a for a in artifacts if a["name"] == "agent-report-" + str(run_id) and not a["expired"])
    class StopRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(StopRedirect())
    url = artifact["archive_download_url"]
    if not url.startswith(f"https://api.github.com/repos/{HOST}/actions/artifacts/"):
        raise ValueError("artifact origin differs")
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + delivery})
    location = None
    failed = False
    try:
        response = opener.open(request, timeout=20)
    except urllib.error.HTTPError as exc:
        if exc.code == 302:
            location = exc.headers.get("Location", "")
        else:
            failed = True
    except Exception:
        failed = True
    if failed:
        raise ValueError("artifact download unavailable")
    if location is not None:
        parsed = urllib.parse.urlsplit(location)
        if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith((
                ".blob.core.windows.net", ".githubusercontent.com", ".actions.githubusercontent.com")):
            raise ValueError("artifact redirect denied")
        try:
            response = opener.open(urllib.request.Request(location), timeout=20)
        except Exception:
            failed = True
        if failed:
            raise ValueError("artifact download unavailable")
    try:
        with response:
            raw = response.read(8 * 1024 * 1024 + 1)
    except Exception:
        failed = True
    if failed or len(raw) > 8 * 1024 * 1024:
        raise ValueError("artifact download incomplete")
    archive = zipfile.ZipFile(io.BytesIO(raw))
    def read(name):
        matches = [n for n in archive.namelist() if n.rsplit("/", 1)[-1] == name]
        if len(matches) != 1 or archive.getinfo(matches[0]).file_size > 1024 * 1024:
            raise ValueError("artifact member differs")
        return archive.read(matches[0])
    receipt = json.loads(read("agent-task-receipt.json"))
    patch, report = read("agent-task.patch"), read("agent-report.md").decode()
    if hashlib.sha256(patch).hexdigest() != receipt["patchSHA256"]:
        raise ValueError("artifact patch digest differs")
    return receipt, patch, report


def review_context(run_id, receipt, patch, report, requirements=""):
    context = ("Apply the candidate patch below in your isolated checkout, self-review its real requested "
               "feature, and fix concrete flaws. Return the complete improved patch and handoff, not another "
               "generic assessment. Run necessary self-checks only in the isolated remote checkout, and "
               "record actual browser/tool evidence; never claim checks you could not run. Original run: "
               f"https://github.com/{HOST}/actions/runs/{run_id}\nAuthoritative task unit:\n" + requirements + "\nReport:\n" + report
               + "\nCandidate SHA256: " + receipt["patchSHA256"] + "\n```diff\n" + patch.decode() + "\n```")
    if len(context.encode()) > 30000:
        raise ValueError("candidate needs the large artifact consumer")
    return context


def queue_review(c, item, run, delivery):
    if not item["runRef"].startswith("product-unit-"):
        return
    receipt, patch, report = result(c, run["id"], delivery)
    if (receipt["repository"] != item["sourceRepo"] or receipt["sourceUrl"] != item["sourceUrl"]
            or receipt["agent"] != (item.get("childAgentRef") or item["parentAgentRef"])):
        raise ValueError("artifact task identity differs")
    if not receipt["hasChanges"] or not patch.strip():
        return
    issue, _ = public_read(c, item["sourceRepo"], "issues/" + str(item["sourceNumber"]))
    issue = discussion_units(c, item["sourceRepo"], issue)
    source_unit = None
    for candidate in units(issue):
        original_key = digest(item["sourceRepo"] + "|" + receipt["revision"] + "|" + candidate[0] + "|auto")
        revised_key = digest(original_key + "|" + issue["product_updated"])
        if item["runRef"] in {"product-unit-" + original_key[:32], "product-unit-" + revised_key[:32]}:
            source_unit = candidate
            break
    if source_unit is None:
        raise ValueError("cannot bind review to its authoritative task unit")
    review_context(run["id"], receipt, patch, report, source_unit[2])
    key = digest(item["runRef"] + "|" + receipt["patchSHA256"] + "|self-review-v1")
    reference = "product-review-" + key[:32]
    rows = c.rpc("agent_child_runs_for_agent", {"p_agent_ref": item["parentAgentRef"], "p_task_ref": item["taskRef"]})
    if any(r["runRef"] == reference for r in rows):
        return
    c.rpc("claim_agent_channel_task", {"p_agent_ref": item["parentAgentRef"], "p_task_ref": item["taskRef"],
        "p_event_id": "review-parent-" + key[:32], "p_lease_seconds": 3600})
    c.rpc("register_agent_child_run", {"p_parent_agent_ref": item["parentAgentRef"],
        "p_task_ref": item["taskRef"], "p_run_ref": reference, "p_event_id": "hosted-review-" + key[:32],
        "p_executor_kind": "arc-copilot", "p_child_agent_ref": AGENTS[int(key[:8], 16) % len(AGENTS)],
        "p_external_ref": descriptor({"sha": receipt["revision"], "unit": source_unit[0],
            "updated": issue["product_updated"], "reviewRun": run["id"], "patch": receipt["patchSHA256"]})})


def reconcile_dispatch(c, item):
    """Consume the existing atomic dispatch lease; never repeat a lost POST."""
    delivery = token(c)
    if item["state"] == "running":
        known = re.fullmatch(r"github-actions://8iops/agent-gitops/run/([1-9][0-9]*)", item["externalRef"])
        if known:
            # Once acceptance has a run ID, observe only that exact small item.
            run = c.github_json(f"/repos/{HOST}/actions/runs/{known.group(1)}", delivery)
            if (not isinstance(run, dict) or run.get("id") != int(known.group(1))
                    or run.get("path", "").split("@", 1)[0] != ".github/workflows/" + WORKFLOW
                    or not str(run.get("display_title", "")).endswith(" · " + item["runRef"])
                    or run.get("html_url") != f"https://github.com/{HOST}/actions/runs/{known.group(1)}"
                    or not isinstance(run.get("status"), str)):
                raise ValueError("accepted workflow run identity differs")
        else:
            observed = runs(c, delivery)
            run = next((r for r in observed if str(r.get("display_title", "")).endswith(" · " + item["runRef"])), None)
            page = RUN_RECENT_PAGES + 1
            while run is None and len(observed) == RUN_PAGE_SIZE * RUN_RECENT_PAGES and page <= RUN_RECOVERY_PAGES:
                rows = run_page(c, delivery, page)
                run = next((r for r in rows if str(r.get("display_title", "")).endswith(" · " + item["runRef"])), None)
                if len(rows) < RUN_PAGE_SIZE:
                    break
                page += 1
        if run is None:
            state, external, evidence = "running", item["externalRef"], [item["externalRef"]]
        else:
            external = f"github-actions://{HOST}/run/{run['id']}"
            evidence = [run["html_url"]]
            # This records executor completion, never product/browser acceptance.
            state = ("succeeded" if run.get("conclusion") == "success" else "failed") if run["status"] == "completed" else "running"
            if state == "succeeded":
                # A real non-empty artifact gets one autonomous self-check before
                # its predecessor becomes terminal; there is no human patch gate.
                queue_review(c, item, run, delivery)
        if state == item["state"] == "running" and external == item["externalRef"]:
            # Keep this observation lease until expiry so older active rows do
            # not monopolize every SKIP LOCKED batch ahead of new product work.
            return
        c.rpc("update_agent_child_dispatch", {"p_dispatcher_ref": c.DISPATCHER_REF,
              "p_run_ref": item["runRef"], "p_dispatch_token": item["dispatchToken"],
              "p_state": state, "p_external_ref": external, "p_evidence_refs": evidence})
        return
    plan = decode(item["externalRef"])
    repository = item["sourceRepo"]
    issue, _ = public_read(c, repository, "issues/" + str(item["sourceNumber"]))
    issue = discussion_units(c, repository, issue)
    if issue.get("state") != "open" or issue["product_updated"] != plan["updated"]:
        raise ValueError("product request changed before dispatch")
    selected = next((u for u in units(issue) if u[0] == plan["unit"]), None)
    if "reviewRun" in plan:
        receipt, patch, report = result(c, plan["reviewRun"], delivery)
        if (receipt["repository"] != repository or receipt["revision"] != plan["sha"]
                or receipt["sourceUrl"] != item["sourceUrl"] or receipt["patchSHA256"] != plan["patch"]):
            raise ValueError("review predecessor differs")
        if selected is None:
            raise ValueError("review task unit disappeared")
        selected = (plan["unit"], "Self-review " + issue["title"], review_context(plan["reviewRun"], receipt, patch, report, selected[2]))
    if selected is None:
        raise ValueError("product unit disappeared")
    context = selected[2]
    revision = plan["sha"]
    if "pull_request" in issue:
        pull, _ = public_read(c, repository, "pulls/" + str(item["sourceNumber"]))
        revision = pull["head"]["sha"]
        files, _ = public_read(c, repository, "pulls/" + str(item["sourceNumber"]) + "/files?per_page=100")
        context = ("Review this actual PR head, not main. Base: " + pull["base"]["sha"]
                   + "\nChanged files:\n" + json.dumps(files) + "\n" + context)
    elif "reviewRun" not in plan:
        context = ("Implement this requested product capability, including a useful missing feature. "
                   "Do not stop at generic assessment. Use isolated development tools as needed; "
                   "run necessary isolated remote checks, including actual Chrome interactions for frontend changes. "
                   "Record real command, response and console evidence without claiming unavailable checks.\n" + context)
    context = ("Attribution agentRef=" + (item.get("childAgentRef") or item["parentAgentRef"])
               + " taskRef=" + item["taskRef"] + " runRef=" + item["runRef"] + "\n" + context)
    while len(context.encode()) > 30000:
        context = context[:-100]
    intent = "https://github.com/" + HOST + "/actions/workflows/" + WORKFLOW + "#intent-" + item["runRef"]
    # Commit the irreversible dispatch intent before contacting GitHub. A timeout
    # remains running/inspect-only; the generic catch must never restore queued.
    c.rpc("update_agent_child_dispatch", {"p_dispatcher_ref": c.DISPATCHER_REF,
          "p_run_ref": item["runRef"], "p_dispatch_token": item["dispatchToken"],
          "p_state": "running", "p_external_ref": intent, "p_evidence_refs": [intent]})
    c.github_json(f"/repos/{HOST}/actions/workflows/{WORKFLOW}/dispatches", delivery, "POST", {
        "ref": "main", "inputs": {"run_ref": item["runRef"], "task_ref": item["taskRef"],
        "agent_ref": item.get("childAgentRef") or item["parentAgentRef"],
        "source_url": item["sourceUrl"], "task_title": selected[1][:200],
        "source_repository": repository, "source_revision": revision,
        "task_context": context, "task_mode": "auto", "model": "ruiqi/gpt-6.1-sol"}})


def intake(c, repository, slots, board):
    issues, metadata = public_read(c, repository, "issues?state=open&sort=updated&direction=desc&per_page=100")
    head, _ = public_read(c, repository, "git/ref/heads/" + c.urllib.parse.quote(metadata["default_branch"], safe=""))
    revision = head["object"]["sha"]
    page = 1
    while issues:
        for issue in issues:
            issue = discussion_units(c, repository, issue)
            number = int(issue["number"])
            task = c.task_ref(repository, number)
            row = board.get(task)
            if row and "executor:managed-cube" in row.get("labels", []):
                continue
            if _SEEN.get(task) == issue["product_updated"]:
                continue
            c.rpc("publish_agent_channel_task", {"p_channel_ref": c.CHANNEL_REF,
                "p_event_id": "product-intake-" + digest(task + issue["product_updated"]),
                "p_task_ref": task, "p_source_kind": "github-enterprise", "p_source_repo": repository,
                "p_source_number": number, "p_source_url": issue["html_url"],
                "p_title": issue["title"][:240], "p_summary": str(issue.get("body") or "")[:4000],
                "p_priority": "high" if "agentTown" in issue["title"] else "normal",
                "p_labels": [v["name"] for v in issue.get("labels", [])], "p_source_updated_at": issue["product_updated"]})
            row = board.get(task)
            if row is None:
                bulletin = c.rpc("agent_bulletin_for_agent", {"p_agent_ref": AGENTS[0], "p_channel_ref": c.CHANNEL_REF})
                row = next((v for v in bulletin if v["taskRef"] == task), None)
            if row and "executor:managed-cube" in row.get("labels", []):
                continue
            if row is None or row["state"] in {"completed", "cancelled", "blocked"}:
                _SEEN[task] = issue["product_updated"]
                continue
            parent = row.get("claimedBy") or AGENTS[int(digest(task)[:8], 16) % len(AGENTS)]
            c.rpc("claim_agent_channel_task", {"p_agent_ref": parent, "p_task_ref": task,
                "p_event_id": "product-parent-" + digest(task + str(int(time.time()) // 600)), "p_lease_seconds": 3600})
            existing = c.rpc("agent_child_runs_for_agent", {"p_agent_ref": parent, "p_task_ref": task})
            for unit, _, _ in units(issue):
                key = digest(repository + "|" + revision + "|" + unit + "|auto")
                if issue["product_updated"] > issue["updated_at"]:
                    key = digest(key + "|" + issue["product_updated"])
                run_ref = "product-unit-" + key[:32]
                if any(v["runRef"] == run_ref for v in existing):
                    continue
                if slots <= 0:
                    return 0
                actor = AGENTS[int(key[:8], 16) % len(AGENTS)]
                c.rpc("register_agent_child_run", {"p_parent_agent_ref": parent,
                    "p_task_ref": task, "p_run_ref": run_ref, "p_event_id": "hosted-register-" + key[:32],
                    "p_executor_kind": "arc-copilot", "p_child_agent_ref": actor,
                    "p_external_ref": descriptor({"sha": revision, "unit": unit, "updated": issue["product_updated"]})})
                slots -= 1
            _SEEN[task] = issue["product_updated"]
        if len(issues) < 100:
            break
        page += 1
        issues, _ = public_read(c, repository, f"issues?state=open&sort=updated&direction=desc&per_page=100&page={page}")
    return slots


def loop(c):
    """Default-on reconciliation supplements authenticated webhook deliveries."""
    while True:
        try:
            observed = runs(c, token(c))
            active = sum(r["status"] != "completed" for r in {r["id"]: r for r in observed}.values())
            slots = max(0, len(AGENTS) - active)
            board = {}
            for agent in AGENTS:
                for row in c.rpc("agent_bulletin_for_agent", {"p_agent_ref": agent, "p_channel_ref": c.CHANNEL_REF}) or []:
                    board[row["taskRef"]] = row
            for row in board.values():
                if "executor:managed-cube" in row.get("labels", []):
                    continue
                if row.get("claimedBy") in AGENTS and row["state"] in {"claimed", "in_progress"}:
                    children = c.rpc("agent_child_runs_for_agent", {"p_agent_ref": row["claimedBy"], "p_task_ref": row["taskRef"]})
                    if any(v["state"] in {"queued", "running"} and v["runRef"].startswith(("product-unit-", "product-review-")) for v in children):
                        c.rpc("claim_agent_channel_task", {"p_agent_ref": row["claimedBy"], "p_task_ref": row["taskRef"],
                            "p_event_id": "product-renew-" + digest(row["taskRef"] + str(int(time.time()) // 600)), "p_lease_seconds": 3600})
            # Product application pools precede infrastructure-adjacent products.
            application_pools = {"anysiteonearth/anysiteonearth", "garageband-mcp/garageband-mcp",
                "baozou-ppt-studio/director-engines", "motor-muscle-sim/motor-muscle-sim",
                "helio-logistics/space-mining-stage"}
            repositories = sorted(REPOSITORIES, key=lambda r: (r not in application_pools,
                not r.startswith("pillars-infra/"), r))
            for repository in repositories:
                if slots <= 0:
                    break
                try:
                    slots = intake(c, repository, slots, board)
                except Exception:
                    LOG.exception("product intake unavailable for %s", repository)
        except Exception:
            LOG.exception("product backlog reconciliation unavailable")
        WAKE.wait(120)
        WAKE.clear()
