"""FastAPI server: REST + Server-Sent Events + static dashboard."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import automation, db, workflow
from .engines import get_engine
from . import providers
from .samples import SAMPLES

ENGINE = get_engine()
FRONTEND = os.path.join(os.path.dirname(__file__), "..", "frontend")


def automation_engine():
    return providers.LAST_ENGINE or ENGINE


async def automation_loop():
    """The scheduler: runs every automation rule every few seconds, with nobody clicking anything."""
    automation.STATE["started"] = db.now()
    while True:
        try:
            await asyncio.to_thread(automation.tick, automation_engine())
        except Exception as e:  # noqa: BLE001
            automation.STATE["last_error"] = str(e)
        await asyncio.sleep(automation.INTERVAL)


@asynccontextmanager
async def lifespan(app):
    db.db()
    task = None
    if not os.getenv("VERCEL"):
        task = asyncio.create_task(automation_loop())
    print(f"\n  Engine: {ENGINE.label}\n  Dashboard: http://localhost:8000\n  Customer portal: http://localhost:8000/portal\n"
          f"  Email inbox folder: {automation.INBOX}\n")
    yield
    if task:
        task.cancel()


app = FastAPI(title="ResolveAI - Complaint Resolution Workflow", lifespan=lifespan)


class ComplaintIn(BaseModel):
    customer_name: str = Field(min_length=2)
    customer_email: str = ""
    customer_category: Literal["New", "Regular", "Premium", "VIP"]
    issue_type_input: Literal["Delayed delivery", "Product issue", "Payment problem", "Service quality", "Not sure"]
    incident_date: str
    urgency_input: Literal["Low", "Medium", "High", "Critical"]
    channel: str = "Web form"
    order_id: str = ""
    text: str = Field(min_length=5)


class EngineIn(BaseModel):
    provider: str
    api_key: str = ""
    model: str = ""
    base_url: str = ""


class DecisionIn(BaseModel):
    action: Literal["approve", "regenerate", "resolve", "reopen"]
    reviewer: str = "Support Agent"
    body: str | None = None
    note: str = ""


@app.get("/api/health")
def health():
    return {"ok": True, "engine": ENGINE.label, "engine_type": ENGINE.name, "stateless": bool(os.getenv("VERCEL"))}


@app.get("/api/providers")
def list_providers():
    return {"providers": providers.PROVIDERS, "default": {"engine": ENGINE.label, "type": ENGINE.name}}


@app.post("/api/engine")
def connect_engine(e: EngineIn):
    """Check the user's provider + key with one tiny call, then keep it in memory for this browser.
    The key is never written to disk or to the database."""
    try:
        engine = providers.build_engine(e.provider, e.api_key, e.model, e.base_url)
        engine.ping()
    except Exception as ex:  # noqa: BLE001 - show the provider's own message to the user
        raise HTTPException(400, str(ex)[:400])
    token = providers.create_session(engine)
    return {"token": token, "engine": engine.label, "type": engine.name, "provider": e.provider}


@app.get("/api/samples")
def samples():
    return SAMPLES


@app.get("/api/complaints")
def list_complaints():
    rows = db.query("SELECT * FROM complaints ORDER BY COALESCE(priority_score,0) DESC, created_at DESC")
    return [db.row_to_complaint(r) for r in rows]


@app.post("/api/complaints")
def create(c: ComplaintIn):
    return workflow.create_complaint(c.model_dump())


@app.get("/api/complaints/{cid}")
def detail(cid: str):
    c = db.get(cid)
    if not c:
        raise HTTPException(404, "Not found")
    c["events"] = db.query("SELECT * FROM events WHERE complaint_id=? ORDER BY id", (cid,))
    c["drafts"] = db.query("SELECT * FROM drafts WHERE complaint_id=? ORDER BY version", (cid,))
    c["outbox"] = db.query("SELECT * FROM outbox WHERE complaint_id=? ORDER BY id", (cid,))
    return c


def _sse(gen):
    def stream():
        for ev in gen:
            yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/complaints/run")
def create_and_run(c: ComplaintIn, s: str = ""):
    """Create a complaint and stream the AI pipeline in a single request (safe on serverless hosts)."""
    created = workflow.create_complaint(c.model_dump())
    engine = providers.engine_for(s, ENGINE)

    def gen():
        yield {"type": "created", "complaint": created}
        yield from workflow.run_pipeline(created["id"], engine)

    return _sse(gen())


@app.get("/api/complaints/{cid}/run")
def run(cid: str, s: str = ""):
    if not db.get(cid):
        raise HTTPException(404, "Not found")
    return _sse(workflow.run_pipeline(cid, providers.engine_for(s, ENGINE)))


@app.get("/api/complaints/{cid}/regenerate")
def regenerate(cid: str, note: str, reviewer: str = "Support Agent", s: str = ""):
    try:
        workflow.decide(cid, "regenerate", reviewer=reviewer, note=note)
    except workflow.TransitionError as e:
        raise HTTPException(409, str(e))
    return _sse(workflow.run_pipeline(cid, providers.engine_for(s, ENGINE), feedback=note))


@app.post("/api/complaints/{cid}/decision")
def decision(cid: str, d: DecisionIn):
    try:
        return workflow.decide(cid, d.action, d.reviewer, d.body, d.note)
    except KeyError:
        raise HTTPException(404, "Not found")
    except workflow.TransitionError as e:
        raise HTTPException(409, str(e))


# ---------------------------------------------------------------- automation & customer channels
class IntakeIn(BaseModel):
    customer_name: str = ""
    customer_email: str = ""
    customer_category: str = ""
    issue_type_input: str = ""
    incident_date: str = ""
    urgency_input: str = ""
    order_id: str = ""
    text: str = Field(min_length=5, max_length=5000)


@app.post("/api/intake")
def intake_webhook(c: IntakeIn, source: Literal["portal", "webhook"] = "webhook"):
    """Public door for other systems (Google Forms, Zapier, n8n, a website). Automation picks it up within seconds."""
    try:
        made = automation.intake(c.model_dump(), source)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"id": made["id"], "token": made["portal_token"], "status_url": f"/portal?id={made['id']}&t={made['portal_token']}"}


@app.get("/api/portal/{cid}")
def portal_status(cid: str, t: str = ""):
    try:
        return automation.portal_status(cid, t)
    except KeyError:
        raise HTTPException(404, "Not found")


class ReplyIn(BaseModel):
    text: str = Field(min_length=2, max_length=5000)


@app.post("/api/portal/{cid}/reply")
def portal_reply(cid: str, r: ReplyIn, t: str = ""):
    try:
        automation.portal_status(cid, t)
        automation.customer_reply(cid, r.text, via="the portal")
    except KeyError:
        raise HTTPException(404, "Not found")
    return {"ok": True}


@app.get("/api/automation")
def automation_status():
    return automation.status()


class RuleIn(BaseModel):
    enabled: bool


@app.post("/api/automation/rules/{rule}")
def toggle_rule(rule: str, r: RuleIn):
    if rule not in automation.RULE_IDS:
        raise HTTPException(404, "Unknown rule")
    db.set_setting(f"rule:{rule}", r.enabled)
    automation.log_run(rule, None, f"Rule turned {'on' if r.enabled else 'off'} by an agent")
    return automation.status()


class AutoSettingsIn(BaseModel):
    webhook_url: str | None = None
    reminder_minutes: float | None = Field(default=None, gt=0, le=10080)
    digest_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


@app.post("/api/automation/settings")
def automation_settings(s: AutoSettingsIn):
    if s.webhook_url is not None:
        if s.webhook_url and not s.webhook_url.startswith("https://"):
            raise HTTPException(422, "The webhook address must start with https://")
        db.set_setting("webhook_url", s.webhook_url.strip())
    if s.reminder_minutes is not None:
        db.set_setting("reminder_minutes", s.reminder_minutes)
    if s.digest_time is not None:
        db.set_setting("digest_time", s.digest_time)
    return automation.status()


@app.post("/api/automation/test-alert")
def test_alert():
    res = automation.post_webhook("Test alert from ResolveAI: alerts are working.")
    automation.log_run("p1_alert", None, "Test alert", res)
    return {"result": res}


@app.post("/api/automation/run")
def run_now():
    out = automation.tick(automation_engine())
    return {"result": out, "status": automation.status()}


@app.post("/api/automation/digest")
def digest_now():
    return {"path": automation.write_digest(force=True)}


class SimIn(BaseModel):
    kind: Literal["new", "reply"] = "new"


@app.post("/api/automation/simulate-email")
def simulate_email(s: SimIn):
    try:
        return {"file": automation.simulate_email(s.kind)}
    except ValueError as e:
        raise HTTPException(409, str(e))


class FFIn(BaseModel):
    hours: float = Field(default=5, gt=0, le=240)


@app.post("/api/automation/fast-forward")
def fast_forward(f: FFIn):
    return {"moved": automation.fast_forward(f.hours)}


@app.get("/api/stats")
def stats():
    rows = list_complaints()
    by = lambda k: {v: sum(1 for r in rows if r.get(k) == v) for v in sorted({r.get(k) for r in rows if r.get(k)})}
    done = [r for r in rows if r.get("stage_meta")]
    ai_ms = [sum(m["latency_ms"] for m in r["stage_meta"].values()) for r in done]
    edited = len(db.query("SELECT DISTINCT complaint_id FROM events WHERE type='edited'"))
    approved = len(db.query("SELECT DISTINCT complaint_id FROM events WHERE type='approved'"))
    reclass = sum(1 for r in done if (r.get("classification") or {}).get("reclassified"))
    return {
        "total": len(rows),
        "by_status": by("status"),
        "by_category": by("category"),
        "by_priority": by("priority"),
        "open_p1": sum(1 for r in rows if r.get("priority") == "P1_critical" and r["status"] != "RESOLVED"),
        "sla_breached": sum(1 for r in rows if r.get("sla_breached")),
        "avg_ai_seconds": round(sum(ai_ms) / len(ai_ms) / 1000, 1) if ai_ms else 0,
        "approved": approved,
        "edited_before_approval": edited,
        "reclassified": reclass,
        "outbox": len(db.query("SELECT id FROM outbox")),
    }


@app.get("/api/outbox")
def outbox():
    return db.query("SELECT * FROM outbox ORDER BY id DESC")


@app.get("/api/events")
def events(limit: int = 40):
    return db.query("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/api/export.csv")
def export_csv():
    rows = list_complaints()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "created_at", "customer", "tier", "issue_selected", "ai_category", "priority",
                "status", "sla_due", "sla_breached", "engine"])
    for r in rows:
        w.writerow([r["id"], r["created_at"], r["customer_name"], r["customer_category"], r["issue_type_input"],
                    r["category"], r["priority"], r["status"], r["sla_due"], r["sla_breached"], r["engine"]])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=complaints.csv"})


@app.post("/api/reset")
def reset():
    for t in ("complaints", "events", "drafts", "outbox", "automation_runs"):
        db.execute(f"DELETE FROM {t}")
    return {"ok": True}


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


@app.get("/portal")
def portal_page():
    return FileResponse(os.path.join(FRONTEND, "portal.html"), headers={"Cache-Control": "no-cache"})


@app.get("/")
def index():
    return FileResponse(os.path.join(FRONTEND, "index.html"), headers={"Cache-Control": "no-cache"})
