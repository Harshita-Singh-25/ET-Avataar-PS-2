"""
orchestrix/main.py
FastAPI server. WebSocket for live dashboard updates. All workflow endpoints.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv()

from .audit import get_ledger
from .config import get_settings
from .llm import get_usage
from .state import initial_state, make_workflow_id
from .tools import hrms, jira, HRMSClient

log = logging.getLogger(__name__)
cfg = get_settings()

logging.basicConfig(
    level=getattr(logging, cfg.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await get_ledger()
    log.info("OrchestrIX ready — http://%s:%d", cfg.app_host, cfg.app_port)
    log.info("Integration status: %s", cfg.integration_status())
    yield


app = FastAPI(
    title="OrchestrIX",
    description="Autonomous Enterprise Workflow Agent System",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)

# Serve React dashboard build
dashboard_build = Path(__file__).parent.parent / "dashboard" / "dist"
if dashboard_build.exists():
    app.mount("/assets", StaticFiles(directory=str(dashboard_build / "assets")), name="assets")

# ── In-memory state ────────────────────────────────────────────────────────────

_workflows: Dict[str, Dict] = {}
_ws_connections: Dict[str, List[WebSocket]] = {}


# ── WebSocket broadcast ────────────────────────────────────────────────────────

async def broadcast(workflow_id: str, event: Dict):
    dead = []
    for ws in _ws_connections.get(workflow_id, []):
        try:
            await ws.send_json(event)
        except Exception:
            dead.append(ws)
    for ws in dead:
        try:
            _ws_connections[workflow_id].remove(ws)
        except ValueError:
            pass


# ── Workflow runner ────────────────────────────────────────────────────────────

async def _stream_onboarding(workflow_id: str, employee: Dict):
    from .workflows.onboarding import compile_onboarding_graph

    _workflows[workflow_id] = {"status": "running", "type": "onboarding", "started_at": time.time()}

    graph = compile_onboarding_graph()
    state = initial_state("onboarding", employee, triggered_by="api")
    state["workflow_id"] = workflow_id
    config = {"configurable": {"thread_id": workflow_id}}

    try:
        async for event in graph.astream(state, config=config, stream_mode="values"):
            msgs = event.get("messages", [])
            total = event.get("total_steps", 10)
            auto = event.get("steps_auto_completed", 0)
            human = event.get("steps_human_touched", 0)
            errs = event.get("errors_recovered", 0)

            _workflows[workflow_id]["last_state"] = event

            if msgs:
                last = msgs[-1]
                content = last.get("content", "")
                is_error = content.startswith("✗")
                is_escalation = "📩" in content or "⚠" in content
                is_recovery = "↺" in content

                pct = min(100, round(auto / total * 100)) if total else 0

                await broadcast(workflow_id, {
                    "type": "step_update",
                    "workflow_id": workflow_id,
                    "timestamp": time.time(),
                    "agent": last.get("role", "system"),
                    "message": content,
                    "status": (
                        "error" if is_error else
                        "escalation" if is_escalation else
                        "recovery" if is_recovery else
                        "running"
                    ),
                    "progress_pct": pct,
                    "steps_done": auto,
                    "total_steps": total,
                    "errors_fixed": errs,
                    "human_touches": human,
                    "is_complete": event.get("is_complete", False),
                })

            if event.get("is_complete"):
                summary = event.get("summary", "")
                _workflows[workflow_id].update({
                    "status": "complete", "summary": summary,
                    "completed_at": time.time(),
                })
                usage = get_usage()
                await broadcast(workflow_id, {
                    "type": "workflow_complete",
                    "workflow_id": workflow_id,
                    "summary": summary,
                    "duration_s": round(time.time() - _workflows[workflow_id]["started_at"], 1),
                    "metrics": {
                        "auto_steps": event.get("steps_auto_completed", 0),
                        "errors_fixed": event.get("errors_recovered", 0),
                        "human_touches": event.get("steps_human_touched", 0),
                        "cost_usd": usage.get("total_cost_usd", 0),
                    },
                })

    except Exception as exc:
        log.exception("Workflow %s failed", workflow_id)
        _workflows[workflow_id]["status"] = "error"
        await broadcast(workflow_id, {"type": "error", "workflow_id": workflow_id, "error": str(exc)})


# ── Request models ─────────────────────────────────────────────────────────────

class OnboardingRequest(BaseModel):
    employee_id: Optional[str] = None
    email: str = "priya.mehta@acme.com"
    full_name: str = "Priya Mehta"
    department: str = "Engineering"
    level: str = "L4"
    start_date: str = "2026-03-31"
    manager_name: str = "Arjun Kumar"
    buddy_name: str = "Pradeep Nair"


class BatchOnboardingRequest(BaseModel):
    employee_ids: List[str] = []
    mode: str = "parallel"


class MeetingRequest(BaseModel):
    transcript: str = ""
    meeting_title: str = "Product Sync"
    jira_project: str = "PROJ"
    participants: List[Dict] = []


class SLARequest(BaseModel):
    request_id: str = "REQ-2291"


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.get("/")
async def root():
    if dashboard_build.exists():
        return FileResponse(str(dashboard_build / "index.html"))
    return {"service": "OrchestrIX", "version": "2.0.0", "docs": "/docs"}


@app.post("/workflows/onboarding")
async def trigger_onboarding(req: OnboardingRequest, bg: BackgroundTasks):
    import uuid
    emp_id = req.employee_id or f"EMP-{uuid.uuid4().hex[:8].upper()}"
    wf_id = make_workflow_id("onboarding")
    employee = {
        "employee_id": emp_id,
        **req.model_dump(exclude={"employee_id"}),
    }
    bg.add_task(_stream_onboarding, wf_id, employee)
    return {"workflow_id": wf_id, "status": "started", "ws_url": f"/ws/{wf_id}"}


@app.post("/workflows/onboarding/batch")
async def trigger_batch_onboarding(req: BatchOnboardingRequest, bg: BackgroundTasks):
    from .workflows.onboarding import run_onboarding_batch, run_onboarding

    if not req.employee_ids:
        r = await hrms().get_all_employees()
        employee_ids = [e["employee_id"] for e in (r.data or [])]
    else:
        employee_ids = req.employee_ids

    batch_id = make_workflow_id("batch")
    _workflows[batch_id] = {
        "status": "running", "type": "batch_onboarding",
        "employee_ids": employee_ids, "started_at": time.time(),
    }

    async def _run():
        if req.mode == "parallel":
            results = await run_onboarding_batch(employee_ids)
        else:
            results = [await run_onboarding(eid) for eid in employee_ids]
        completed = sum(1 for r in results if r and r.get("is_complete"))
        _workflows[batch_id].update({
            "status": "complete",
            "summary": f"Batch: {completed}/{len(employee_ids)} employees processed.",
            "completed_at": time.time(),
        })

    bg.add_task(_run)
    return {"batch_id": batch_id, "employee_count": len(employee_ids), "mode": req.mode}


@app.post("/workflows/meeting")
async def trigger_meeting(req: MeetingRequest, bg: BackgroundTasks):
    from .workflows.meeting import run_meeting_actions

    if not req.participants:
        req.participants = [
            {"name": "Arjun Kumar", "email": "arjun.kumar@acme.com", "role": "PM"},
            {"name": "Priya Mehta", "email": "priya.mehta@acme.com", "role": "Engineer"},
            {"name": "Rahul Sharma", "email": "rahul.sharma@acme.com", "role": "Designer"},
            {"name": "Tina Joshi", "email": "tina.joshi@acme.com", "role": "QA"},
        ]

    wf_id = make_workflow_id("meeting")
    _workflows[wf_id] = {"status": "running", "type": "meeting", "started_at": time.time()}

    async def _run():
        result = await run_meeting_actions({
            "transcript": req.transcript or _demo_transcript(),
            "meeting_title": req.meeting_title,
            "jira_project": req.jira_project,
            "participants": req.participants,
        })
        _workflows[wf_id].update({
            "status": "complete",
            "summary": result.get("summary", "Meeting actions complete."),
            "completed_at": time.time(),
        })

    bg.add_task(_run)
    return {"workflow_id": wf_id, "status": "started", "ws_url": f"/ws/{wf_id}"}


@app.post("/workflows/sla")
async def trigger_sla(req: SLARequest, bg: BackgroundTasks):
    from .workflows.sla import run_sla_prevention

    wf_id = make_workflow_id("sla")
    _workflows[wf_id] = {"status": "running", "type": "sla", "started_at": time.time()}

    async def _run():
        result = await run_sla_prevention(req.request_id)
        _workflows[wf_id].update({
            "status": "complete",
            "summary": (result or {}).get("summary", "SLA breach prevented."),
            "completed_at": time.time(),
        })

    bg.add_task(_run)
    return {"workflow_id": wf_id, "status": "started"}


@app.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: str):
    if workflow_id not in _workflows:
        raise HTTPException(404, "Workflow not found")
    wf = {k: v for k, v in _workflows[workflow_id].items() if k != "last_state"}
    return wf


@app.get("/workflows/{workflow_id}/audit")
async def get_audit(workflow_id: str):
    ledger = await get_ledger()
    entries = await ledger.get_workflow_log(workflow_id)
    return {"workflow_id": workflow_id, "entries": entries}


@app.get("/audit/verify/{workflow_id}")
async def verify_audit(workflow_id: str):
    ledger = await get_ledger()
    return await ledger.verify_chain(workflow_id)


@app.get("/metrics")
async def metrics():
    usage = get_usage()
    return {
        "model_usage": usage,
        "workflows": {k: {
            "type": v.get("type"), "status": v.get("status"),
            "summary": v.get("summary", ""),
        } for k, v in _workflows.items()},
        "integrations": cfg.integration_status(),
        "active": len([v for v in _workflows.values() if v.get("status") == "running"]),
        "total": len(_workflows),
    }


@app.get("/hrms/employees")
async def list_employees():
    r = await hrms().get_all_employees()
    return {"employees": r.data or []}


# ── Demo controls ──────────────────────────────────────────────────────────────

@app.post("/demo/reset-jira-failure")
async def reset_jira():
    jira().reset_failure_injection()
    return {"status": "Jira 403 injection re-armed"}


@app.post("/demo/trigger-rotation")
async def trigger_rotation():
    HRMSClient.trigger_key_rotation()
    return {"status": "HRMS key rotation triggered — next HRMS call returns 401"}


# ── WebSocket ──────────────────────────────────────────────────────────────────

@app.websocket("/ws/{workflow_id}")
async def workflow_ws(ws: WebSocket, workflow_id: str):
    await ws.accept()
    _ws_connections.setdefault(workflow_id, []).append(ws)

    if workflow_id in _workflows:
        wf = {k: v for k, v in _workflows[workflow_id].items() if k != "last_state"}
        await ws.send_json({"type": "state_sync", **wf})

    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        conns = _ws_connections.get(workflow_id, [])
        try:
            conns.remove(ws)
        except ValueError:
            pass


# ── Demo transcript ────────────────────────────────────────────────────────────

def _demo_transcript() -> str:
    return """
[09:02] Arjun Kumar (PM): Let's go through sprint items. Priya, payments endpoint?
[09:03] Priya Mehta (Eng): It's getting hammered. I'll handle the throttling fix — done by Wednesday.
[09:05] Arjun Kumar: Good. Rahul, design mockups for new nav?
[09:06] Rahul Sharma (Design): V1 is done. I'll send updated screens by Friday.
[09:08] Tina Joshi (QA): Before we ship, I'll run full regression before the RC build.
[09:10] Arjun Kumar: Good. Also — someone should send an update to stakeholders on Q2 roadmap.
[09:11] Priya Mehta: Yeah that's— well, the API work is taking most of my time.
[09:11] Arjun Kumar: Sure, no worries. OK let's keep moving.
"""


if __name__ == "__main__":
    uvicorn.run(
        "orchestrix.main:app",
        host=cfg.app_host,
        port=cfg.app_port,
        reload=True,
        log_level=cfg.log_level.lower(),
    )