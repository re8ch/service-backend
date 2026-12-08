#!/usr/bin/env python3
"""Persistent ten-agent scheduler backed exclusively by Agent Federation RPCs."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

LOG = logging.getLogger("agent-town-supervisor")
IDENTITY_REST_URL = os.getenv("IDENTITY_REST_URL", "http://supabase-identity-rest.supabase-identity.svc:3000").rstrip("/")
SERVICE_KEY = os.getenv("IDENTITY_SERVICE_KEY", "")
CHANNEL_REF = os.getenv("AGENT_FEDERATION_CHANNEL_REF", "re8ch-github-enterprise")
POLL_SECONDS = max(15, int(os.getenv("AGENT_TOWN_POLL_SECONDS", "45")))
MAX_ACTIVE = min(10, max(1, int(os.getenv("AGENT_TOWN_MAX_ACTIVE", "10"))))
CLAIM_SECONDS = min(3600, max(300, int(os.getenv("AGENT_TOWN_CLAIM_SECONDS", "900"))))
AGENTS: tuple[dict[str, Any], ...] = (
    {"ref":"centurion-aurora","activity":"coordination","terms":("coordinate","triage","incident","maintain")},
    {"ref":"centurion-eclipse","activity":"security","terms":("security","secret","cve","vulnerability","rbac","oauth")},
    {"ref":"centurion-magnetar","activity":"review","terms":("review","audit","design","pr")},
    {"ref":"centurion-nebula","activity":"implementation","terms":("implement","build","fix","feature","code")},
    {"ref":"centurion-pulsar","activity":"research","terms":("research","investigate","evaluate","explore")},
    {"ref":"centurion-quasar","activity":"planning","terms":("plan","proposal","roadmap","architecture")},
    {"ref":"centurion-redshift","activity":"release","terms":("release","deploy","rollout","gitops")},
    {"ref":"centurion-solaris","activity":"operations","terms":("cluster","kubernetes","operations","maintenance","drift")},
    {"ref":"centurion-supernova","activity":"testing","terms":("test","verify","regression","quality")},
    {"ref":"centurion-zenith","activity":"reporting","terms":("report","document","summary","status")},
)
TERMINAL_RUN_STATES = frozenset(("succeeded", "failed", "cancelled", "expired"))

def rpc(name: str, payload: dict[str, Any]) -> Any:
    if not SERVICE_KEY: raise RuntimeError("identity service credential is unavailable")
    request = urllib.request.Request(f"{IDENTITY_REST_URL}/rpc/{name}", data=json.dumps(payload,separators=(",",":")).encode(), method="POST", headers={"Authorization":f"Bearer {SERVICE_KEY}","Content-Type":"application/json","Accept":"application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=20) as response: raw=response.read()
    except urllib.error.HTTPError as exc:
        LOG.warning("identity RPC %s returned HTTP %s",name,exc.code); raise
    return json.loads(raw) if raw else None

def stable_id(prefix: str, *parts: object) -> str:
    return f"{prefix}-{hashlib.sha256(chr(31).join(str(x) for x in parts).encode()).hexdigest()[:32]}"

def labels(task: dict[str, Any]) -> set[str]:
    return {str(x).lower() for x in (task.get("labels") or []) if isinstance(x,str)}

def task_score(agent: dict[str, Any], task: dict[str, Any]) -> tuple[int,str]:
    haystack=" ".join((str(task.get("title") or ""),str(task.get("summary") or "")," ".join(labels(task)))).lower()
    explicit=20 if f"agent:{agent['ref'].removeprefix('centurion-')}" in labels(task) else 0
    priority={"urgent":8,"high":5,"normal":2,"low":0}.get(str(task.get("priority")),0)
    return explicit+sum(term in haystack for term in agent["terms"])*4+priority,str(task.get("taskRef") or "")

def is_claimable(task: dict[str, Any]) -> bool:
    if "executor:managed-cube" in labels(task): return False
    if task.get("state")=="open": return True
    expires=task.get("claimExpiresAt")
    if not expires: return False
    try: return datetime.fromisoformat(str(expires))<=datetime.now(UTC)
    except ValueError: return False

def has_active_lease(agent_ref: str, task: dict[str, Any]) -> bool:
    if task.get("claimedBy")!=agent_ref or task.get("state") not in ("claimed","in_progress"): return False
    expires=task.get("claimExpiresAt")
    if not expires: return False
    try: return datetime.fromisoformat(str(expires))>datetime.now(UTC)
    except ValueError: return False

def choose_task(agent: dict[str, Any], bulletin: list[dict[str, Any]]) -> dict[str, Any]|None:
    available=[task for task in bulletin if is_claimable(task)]
    return max(available,key=lambda task:task_score(agent,task)) if available else None

def choose_executor(agent: dict[str, Any], task: dict[str, Any]) -> str:
    overrides=(("executor:arc","arc-copilot"),("executor:arc-copilot","arc-copilot"),("executor:cube","cube-sandbox"),("executor:cube-sandbox","cube-sandbox"),("executor:opensandbox","open-sandbox"),("executor:open-sandbox","open-sandbox"))
    for label,executor in overrides:
        if label in labels(task): return executor
    return "open-sandbox" if agent["activity"] in ("research","planning","reporting") else "arc-copilot"

def heartbeat(agent: dict[str, Any], task: dict[str, Any]|None=None) -> None:
    # One immutable event per minute avoids both replay conflicts and event amplification.
    observed=datetime.now(UTC).replace(second=0,microsecond=0).isoformat().replace("+00:00","Z")
    rpc("record_agent_heartbeat",{"p_agent_ref":agent["ref"],"p_event_id":stable_id("heartbeat",agent["ref"],observed,task.get("taskRef") if task else "idle"),"p_reported_state":"working" if task else "idle","p_activity_category":agent["activity"] if task else "none","p_sandbox_state":"running" if task else "unknown","p_observed_at":observed,"p_public_status_url":task.get("sourceUrl") if task else None,"p_public_work_url":task.get("sourceUrl") if task else None})

def reconcile_owned(agent: dict[str, Any], task: dict[str, Any]) -> None:
    if "executor:managed-cube" in labels(task): return
    agent_ref,task_ref=agent["ref"],str(task["taskRef"])
    runs=rpc("agent_child_runs_for_agent",{"p_agent_ref":agent_ref,"p_task_ref":task_ref}) or []
    latest,revision=(runs[0] if runs else None),int(task["claimRevision"])
    if (latest and latest.get("state") in TERMINAL_RUN_STATES
            and not str(latest.get("runRef", "")).startswith(("product-unit-", "product-review-"))):
        evidence=latest.get("evidenceRefs") or ([latest["externalRef"]] if latest.get("externalRef") else [])
        rpc("transition_agent_channel_task",{"p_agent_ref":agent_ref,"p_task_ref":task_ref,"p_event_id":stable_id("finish",task_ref,revision,latest["runRef"],latest["state"]),"p_action":"complete" if latest["state"]=="succeeded" else "block","p_expected_revision":revision,"p_evidence_refs":evidence}); return
    if latest:
        expires=task.get("claimExpiresAt")
        if expires and (datetime.fromisoformat(str(expires))-datetime.now(UTC)).total_seconds()<300:
            rpc("transition_agent_channel_task",{"p_agent_ref":agent_ref,"p_task_ref":task_ref,"p_event_id":stable_id("renew",task_ref,revision),"p_action":"renew","p_expected_revision":revision,"p_evidence_refs":[]})
        return
    if task.get("state")=="blocked": return
    if task.get("state")=="claimed":
        started=rpc("transition_agent_channel_task",{"p_agent_ref":agent_ref,"p_task_ref":task_ref,"p_event_id":stable_id("start",task_ref,revision),"p_action":"start","p_expected_revision":revision,"p_evidence_refs":[]}); revision=int(started["claimRevision"])
    executor=choose_executor(agent,task); run_ref=stable_id(executor,agent_ref,task_ref,revision)
    rpc("register_agent_child_run",{"p_parent_agent_ref":agent_ref,"p_task_ref":task_ref,"p_run_ref":run_ref,"p_event_id":stable_id("register",run_ref),"p_executor_kind":executor,"p_child_agent_ref":None,"p_external_ref":None})

def run_cycle() -> None:
    bulletins,owned={},{}
    for agent in AGENTS:
        try:
            bulletin=rpc("agent_bulletin_for_agent",{"p_agent_ref":agent["ref"],"p_channel_ref":CHANNEL_REF}) or []
        except Exception:
            LOG.exception("bulletin read failed for %s",agent["ref"]); bulletin=[]
        bulletins[agent["ref"]]=bulletin
        mine=[task for task in bulletin if has_active_lease(agent["ref"],task)]
        if mine: owned[agent["ref"]]=mine[0]
    for agent in AGENTS:
        current=owned.get(agent["ref"])
        # Native leases still consume capacity; their executor owns presence and renewal.
        if current and "executor:managed-cube" in labels(current): continue
        try: heartbeat(agent,current)
        except Exception: LOG.exception("heartbeat failed for %s",agent["ref"])
        if current:
            try: reconcile_owned(agent,current)
            except Exception: LOG.exception("task reconciliation failed for %s",agent["ref"])
    capacity=max(0,MAX_ACTIVE-len(owned)); reserved={task["taskRef"] for task in owned.values()}; assigned=set(owned)
    candidates=[]
    for agent in AGENTS:
        if agent["ref"] in assigned: continue
        for task in bulletins[agent["ref"]]:
            if is_claimable(task) and task["taskRef"] not in reserved:
                candidates.append((task_score(agent,task),agent,task))
    candidates.sort(key=lambda value:(-value[0][0],value[1]["ref"],value[0][1]))
    for _,agent,task in candidates:
        if capacity<=0: break
        if agent["ref"] in assigned or task["taskRef"] in reserved: continue
        try:
            claimed=rpc("claim_agent_channel_task",{"p_agent_ref":agent["ref"],"p_task_ref":task["taskRef"],"p_event_id":stable_id("claim",agent["ref"],task["taskRef"],task.get("claimRevision",0)),"p_lease_seconds":CLAIM_SECONDS}); task.update(claimed); reconcile_owned(agent,task); reserved.add(task["taskRef"]); assigned.add(agent["ref"]); capacity-=1
        except urllib.error.HTTPError as exc:
            if exc.code not in (409,423): LOG.exception("agent %s failed to claim %s",agent["ref"],task["taskRef"])
        except Exception:
            LOG.exception("agent %s failed to schedule %s",agent["ref"],task["taskRef"])

def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"),format="%(asctime)s %(levelname)s %(name)s %(message)s")
    while True:
        started=time.monotonic()
        try: run_cycle()
        except Exception: LOG.exception("supervisor cycle failed")
        time.sleep(max(1,POLL_SECONDS-(time.monotonic()-started)))

if __name__=="__main__": main()
