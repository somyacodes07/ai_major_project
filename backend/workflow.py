"""
The complaint workflow: intake -> AI prompt chain -> guardrails -> human gate
-> outbox -> resolution. Every step writes an audit event.

Status machine
    NEW ─► AI_PROCESSING ─► AWAITING_APPROVAL ─┬─► IN_PROGRESS ─► RESOLVED
                                 ▲             ├─► NEEDS_INFO ──► RESOLVED
                                 └─ regenerate ┘   (clarification sent)
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from . import db
from . import prompts as P
from .engines import CARD_RE
from .guardrails import mask_cards, validate

STAGES = [
    ("classify", "Classification", P.CLASSIFY_PROMPT, P.CLASSIFY_SCHEMA),
    ("prioritise", "Prioritisation", P.PRIORITISE_PROMPT, P.PRIORITISE_SCHEMA),
    ("respond", "Response drafting", P.RESPOND_PROMPT, P.RESPOND_SCHEMA),
]

ALLOWED = {
    "approve": {"AWAITING_APPROVAL"},
    "regenerate": {"AWAITING_APPROVAL"},
    "resolve": {"IN_PROGRESS", "NEEDS_INFO"},
    "reopen": {"RESOLVED"},
}


class TransitionError(Exception):
    pass


def create_complaint(data: dict, source: str = "agent") -> dict:
    """source: 'agent' (logged in the dashboard) or portal / webhook / email (picked up by automation)."""
    # PII minimisation: card/account numbers are masked BEFORE storage, so they
    # never reach the LLM, the logs, or the dashboard.
    data = dict(data)
    n_pii = len(CARD_RE.findall(data["text"]))
    data["text"] = mask_cards(data["text"])
    ts = db.now()
    for _ in range(5):  # the automation thread may create one at the same moment: retry on a clash
        cid = db.next_id()
        try:
            db.execute(
                """INSERT INTO complaints (id, created_at, updated_at, customer_name, customer_email, customer_category,
                   issue_type_input, incident_date, urgency_input, channel, order_id, text, status, source, portal_token)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cid, ts, ts, data["customer_name"], data.get("customer_email", ""), data["customer_category"],
                 data["issue_type_input"], data["incident_date"], data["urgency_input"], data.get("channel", "Web form"),
                 data.get("order_id", ""), data["text"], "NEW", source, data.get("portal_token")),
            )
            break
        except sqlite3.IntegrityError:
            continue
    db.log(cid, "system", "created", f"Complaint received via {data.get('channel', 'Web form')}")
    if n_pii:
        db.log(cid, "system", "pii_redacted", f"{n_pii} card/account number(s) masked before AI processing")
    return db.get(cid)


def build_prompt(stage: str, template: str, complaint: dict, ctx: dict, feedback: str | None = None) -> str:
    text = template.format(
        complaint_block=P.complaint_block(complaint),
        classification_json=json.dumps(ctx.get("classification"), indent=2, ensure_ascii=False),
        priority_json=json.dumps(ctx.get("priority"), indent=2, ensure_ascii=False),
        company=P.COMPANY,
    )
    if feedback and stage == "respond":
        text += f"\n\n<reviewer_feedback>\nThe human reviewer rejected the previous draft. Fix this:\n{feedback}\n</reviewer_feedback>"
    return text


def run_pipeline(cid: str, engine, feedback: str | None = None):
    """Generator that runs the prompt chain and yields progress events (for SSE)."""
    c = db.get(cid)
    ctx = {"complaint": c}
    meta_all = {}
    stages = STAGES
    if feedback:  # regenerate only re-runs stage 3, re-using stage 1 and 2 outputs
        ctx["classification"], ctx["priority"] = c["classification"], c["prioritisation"]
        meta_all = c.get("stage_meta") or {}
        stages = [s for s in STAGES if s[0] == "respond"]

    db.update(cid, status="AI_PROCESSING", engine=engine.label)
    db.log(cid, "ai", "status", "AI started reading the complaint" if not feedback else "AI is redrafting the reply with the agent's feedback")
    yield {"type": "status", "status": "AI_PROCESSING", "engine": engine.label}

    for key, label, template, schema in stages:
        prompt = build_prompt(key, template, c, ctx, feedback)
        yield {"type": "stage_start", "stage": key, "label": label, "prompt": prompt}
        try:
            out, meta = engine.run_stage(key, prompt, schema, ctx)
        except Exception as e:
            db.update(cid, status="AWAITING_APPROVAL")
            db.log(cid, "ai", "error", f"{label} failed ({e}). Sent to an agent to handle by hand")
            yield {"type": "error", "stage": key, "message": str(e)}
            return
        ctx[{"classify": "classification", "prioritise": "priority", "respond": "response"}[key]] = out
        meta_all[key] = meta
        db.log(cid, "ai", f"stage_{key}", f"{label} complete ({meta['latency_ms']} ms)", out)
        yield {"type": "stage_done", "stage": key, "label": label, "output": out, "meta": meta}

    yield {"type": "stage_start", "stage": "validate", "label": "Guardrails", "prompt": "(deterministic code checks - no LLM)"}
    report = validate(c, ctx["classification"], ctx["priority"], ctx["response"])
    db.log(cid, "system", "validation", f"Guardrails: {report['summary']['pass']} pass · {report['summary']['warn']} warn · {report['summary']['fail']} fail", report)
    yield {"type": "stage_done", "stage": "validate", "label": "Guardrails", "output": report, "meta": {"engine": "rules", "latency_ms": 1}}

    pr = ctx["priority"]
    created = datetime.fromisoformat(c["created_at"])
    sla_due = (created + timedelta(hours=pr["sla_hours"])).isoformat(timespec="seconds")
    rs = ctx["response"]
    version = (db.query("SELECT MAX(version) AS v FROM drafts WHERE complaint_id=?", (cid,))[0]["v"] or 0) + 1
    db.execute("UPDATE drafts SET status='SUPERSEDED' WHERE complaint_id=? AND status='PENDING'", (cid,))
    db.execute(
        "INSERT INTO drafts (complaint_id, version, created_at, author, subject, body, status) VALUES (?,?,?,?,?,?,?)",
        (cid, version, db.now(), "ai", rs["subject"], rs["response_draft"], "PENDING"),
    )
    db.update(
        cid,
        status="AWAITING_APPROVAL",
        category=ctx["classification"]["category"],
        priority=pr["priority"],
        priority_score=pr["priority_score"],
        sla_due=sla_due,
        classification_json=ctx["classification"],
        priority_json=pr,
        response_json=rs,
        validation_json=report,
        stage_meta_json=meta_all,
        assignee={"P1_critical": "Senior agent", "P2_high": "Senior agent"}.get(pr["priority"], "Agent pool"),
    )
    db.log(cid, "system", "status", f"Draft {version} saved. Waiting for an agent to approve")
    if not feedback:
        from . import automation  # rules that react to a fresh AI result (receipt, P1 alert)
        automation.after_ai(cid)
    yield {"type": "done", "complaint": db.get(cid)}


def run_pipeline_sync(cid, engine, feedback=None):
    last = None
    for ev in run_pipeline(cid, engine, feedback):
        last = ev
    return last


def decide(cid: str, action: str, reviewer: str = "Agent", body: str | None = None, note: str = "") -> dict:
    c = db.get(cid)
    if not c:
        raise KeyError(cid)
    if action not in ALLOWED:
        raise TransitionError(f"Unknown action '{action}'")
    if c["status"] not in ALLOWED[action]:
        raise TransitionError(f"Cannot '{action}' a complaint in status {c['status']}")

    if action == "approve":
        d = db.query("SELECT * FROM drafts WHERE complaint_id=? AND status='PENDING' ORDER BY version DESC LIMIT 1", (cid,))[0]
        final_body = d["body"]
        if body and body.strip() != d["body"].strip():
            db.execute("UPDATE drafts SET status='SUPERSEDED' WHERE id=?", (d["id"],))
            db.execute(
                "INSERT INTO drafts (complaint_id, version, created_at, author, subject, body, status) VALUES (?,?,?,?,?,?,?)",
                (cid, d["version"] + 1, db.now(), reviewer, d["subject"], body, "APPROVED"),
            )
            final_body = body
            db.log(cid, reviewer, "edited", f"{reviewer} edited the AI draft (now version {d['version'] + 1})")
        else:
            db.execute("UPDATE drafts SET status='APPROVED' WHERE id=?", (d["id"],))
        from . import automation
        new_status = "NEEDS_INFO" if (c["response"] or {}).get("requires_clarification") else "IN_PROGRESS"
        db.update(cid, status=new_status, waiting_since=db.now() if new_status == "NEEDS_INFO" else None, reminders_sent=0)
        automation.send_approved(c, d["subject"], final_body)
        db.log(cid, reviewer, "approved", f"Approved by {reviewer}. Reply sent" + (", waiting on customer" if new_status == "NEEDS_INFO" else ", now in progress")
               + (f" | note: {note}" if note else ""))
        for a in (c["response"] or {}).get("action_items", []):
            db.log(cid, "system", "task", f"Task for {a['owner'].replace('_', ' ')}: {a['task']} (due in {a['due_in_hours']} h)")

    elif action == "resolve":
        db.update(cid, status="RESOLVED")
        db.log(cid, reviewer, "resolved", f"Resolved by {reviewer}" + (f" | {note}" if note else ""))
        from . import automation
        automation.on_resolved(cid)

    elif action == "reopen":
        db.update(cid, status="IN_PROGRESS")
        db.log(cid, reviewer, "reopened", f"Reopened by {reviewer}")

    elif action == "regenerate":
        db.log(cid, reviewer, "rejected", f"Draft rejected by {reviewer}: {note or 'no reason given'}")

    return db.get(cid)


def check_sla() -> list[str]:
    """Kept for older callers: the deadline rule now lives in automation.py."""
    from . import automation
    return automation.check_sla()
