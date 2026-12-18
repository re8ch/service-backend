#!/usr/bin/env python3
"""Reconcile execution for existing Agent Federation leases."""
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
AGENTS: tuple[dict[str, Any], ...] = (
    {"ref":"centurion-aurora","activity":"coordination"},
    {"ref":"centurion-eclipse","activity":"security"},
    {"ref":"centurion-magnetar","activity":"review"},
    {"ref":"centurion-nebula","activity":"implementation"},
    {"ref":"centurion-pulsar","activity":"research"},
    {"ref":"centurion-quasar","activity":"planning"},
    {"ref":"centurion-redshift","activity":"release"},
    {"ref":"centurion-solaris","activity":"operations"},
    {"ref":"centurion-supernova","activity":"testing"},
    {"ref":"centurion-zenith","activity":"reporting"},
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

def has_active_lease(agent_ref: str, task: dict[str, Any]) -> bool:
    if task.get("claimedBy")!=agent_ref or task.get("state") not in ("claimed","in_progress"): return False
    expires=task.get("claimExpiresAt")
    if not expires: return False
    try: return datetime.fromisoformat(str(expires))>datetime.now(UTC)
    except (TypeError, ValueError): return False

def choose_executor(agent: dict[str, Any], task: dict[str, Any]) -> str:
    overrides=(("executor:arc","arc-copilot"),("executor:arc-copilot","arc-copilot"),("executor:cube","cube-sandbox"),("executor:cube-sandbox","cube-sandbox"),("executor:opensandbox","open-sandbox"),("executor:open-sandbox","open-sandbox"))
    for label,executor in overrides:
        if label in labels(task): return executor
    return "open-sandbox" if agent["activity"] in ("research","planning","reporting") else "arc-copilot"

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
    # Assignment and liveness belong to the originating agent and its executor.
    for agent in AGENTS:
        ref = agent["ref"]
        try:
            bulletin = rpc("agent_bulletin_for_agent", {
                "p_agent_ref": ref, "p_channel_ref": CHANNEL_REF,
            }) or []
        except Exception:
            LOG.exception("bulletin read failed for %s", ref)
            continue
        for task in bulletin:
            if not has_active_lease(ref, task):
                continue
            try:
                reconcile_owned(agent, task)
            except Exception:
                LOG.exception("task reconciliation failed for %s", ref)


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"),format="%(asctime)s %(levelname)s %(name)s %(message)s")
    while True:
        started=time.monotonic()
        try: run_cycle()
        except Exception: LOG.exception("supervisor cycle failed")
        time.sleep(max(1,POLL_SECONDS-(time.monotonic()-started)))

if __name__=="__main__": main()
