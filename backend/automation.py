"""
Automation engine: the things that happen with nobody clicking.

A background loop runs tick() every few seconds. Each tick:
  1. reads new emails dropped in the inbox/ folder (new complaints or customer replies),
  2. runs the AI prompt chain on every complaint that arrived from a customer channel,
  3. sends reminders to customers who haven't answered, then closes silent cases,
  4. escalates complaints whose reply deadline has passed,
  5. writes the daily report once a day.

Other rules fire on workflow events (see the hooks after_ai / send_approved /
on_resolved). Every action is written to automation_runs and to the complaint's
own activity log, so there is visible proof of each automatic step.

Each rule can be switched off from the Automation tab.
"""

from __future__ import annotations

import email
import json
import os
import re
import secrets
import shutil
import smtplib
import threading
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr

import httpx

from . import db
from . import prompts as P

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INBOX = os.getenv("INBOX_DIR", os.path.join(ROOT, "inbox"))
REPORTS = os.getenv("REPORTS_DIR", os.path.join(ROOT, "reports"))
INTERVAL = 5  # seconds between ticks
ASYNC = True  # alerts go out on a side thread so they never slow a request; tests turn this off

RULES = [
    {"id": "auto_process", "name": "Process new complaints",
     "when": "A complaint arrives from the customer portal, the email inbox or the webhook",
     "then": "Run the three AI prompts on it straight away"},
    {"id": "receipt", "name": "Send a receipt",
     "when": "The AI finishes a complaint that came from a customer",
     "then": "Email the customer their reference number and reply deadline"},
    {"id": "p1_alert", "name": "Alert on critical",
     "when": "The AI marks a complaint P1 Critical",
     "then": "Alert the team on Slack or Discord and assign a supervisor"},
    {"id": "send_reply", "name": "Send approved replies",
     "when": "An agent approves a reply",
     "then": "Email it to the customer and create the team's tasks"},
    {"id": "reminder", "name": "Chase silent customers",
     "when": "A customer hasn't answered our questions for {reminder_minutes} minutes",
     "then": "Send a reminder, then close the case after a second wait"},
    {"id": "customer_reply", "name": "Re-read customer replies",
     "when": "A customer answers by email (subject has the CMP number)",
     "then": "Add the answer to the complaint and run the AI again"},
    {"id": "sla", "name": "Escalate missed deadlines",
     "when": "A reply deadline passes",
     "then": "Escalate to a supervisor and alert the team"},
    {"id": "survey", "name": "Ask for feedback",
     "when": "An agent resolves a complaint",
     "then": "Email a one-question satisfaction survey"},
    {"id": "digest", "name": "Daily report",
     "when": "Every day at {digest_time}",
     "then": "Write the day's report to reports/ and post a summary"},
]
RULE_IDS = {r["id"] for r in RULES}
DEFAULTS = {"reminder_minutes": 3, "digest_time": "18:00", "webhook_url": ""}
STATE = {"started": None, "last_tick": None, "ticks": 0, "busy": False, "last_error": ""}
_tick_lock = threading.Lock()

# A tiny stand-in for a CRM: known customers and their tier.
CRM = {
    "ananya.sharma@example.com": "Regular", "rohan.verma@example.com": "Premium",
    "vikram.iyer@example.com": "VIP", "meera.nair@example.com": "New", "sanjay.k@example.com": "Regular",
    "priya.d@example.com": "Regular", "arjun.mehta@example.com": "VIP", "kavita.rao@example.com": "Premium",
}


# ------------------------------------------------------------------ settings
def enabled(rule: str) -> bool:
    return bool(db.get_setting(f"rule:{rule}", True))


def setting(key):
    return db.get_setting(key, DEFAULTS[key])


def log_run(rule: str, cid: str | None, result: str, detail: str = ""):
    db.execute("INSERT INTO automation_runs (ts, rule, complaint_id, result, detail) VALUES (?,?,?,?,?)",
               (db.now(), rule, cid, result, detail))
    if cid:
        db.log(cid, "automation", f"auto_{rule}", result + (f" ({detail})" if detail else ""))


def _now():
    return datetime.now(timezone.utc)


def _first(name: str) -> str:
    return (name or "there").split()[0]


# ------------------------------------------------------------------ channels: alerts and email
def post_webhook(text: str) -> str:
    """Slack and Discord incoming webhooks both accept this body ('text' for Slack, 'content' for Discord)."""
    url = setting("webhook_url")
    if not url:
        return "no webhook set: alert kept in the log"
    try:
        r = httpx.post(url, json={"text": text, "content": text}, timeout=6)
        return "posted to webhook" if r.status_code < 300 else f"webhook answered {r.status_code}"
    except Exception as e:  # noqa: BLE001
        return f"webhook failed ({e.__class__.__name__})"


def alert(rule: str, cid: str | None, text: str):
    def run():
        log_run(rule, cid, text, post_webhook(text))
    if ASYNC:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()


def smtp_ready() -> bool:
    return all(os.getenv(k) for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))


def send_email(cid: str, to: str, subject: str, body: str, kind: str) -> str:
    """Emails for real when SMTP is set up (e.g. Gmail app password); always keeps a copy in the outbox."""
    delivery = "outbox"
    if smtp_ready() and "@" in (to or ""):
        try:
            msg = EmailMessage()
            msg["From"] = os.getenv("SMTP_FROM") or os.getenv("SMTP_USER")
            msg["To"], msg["Subject"] = to, subject
            msg.set_content(body)
            port = int(os.getenv("SMTP_PORT", "587"))
            cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
            with cls(os.getenv("SMTP_HOST"), port, timeout=20) as s:
                if port != 465:
                    s.starttls()
                s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD"))
                s.send_message(msg)
            delivery = "email"
        except Exception as e:  # noqa: BLE001
            delivery = f"outbox (email failed: {e.__class__.__name__})"
    db.execute(
        "INSERT INTO outbox (complaint_id, ts, channel, recipient, subject, body, kind, delivery) VALUES (?,?,?,?,?,?,?,?)",
        (cid, db.now(), "email", to or "(no email)", subject, body, kind, delivery),
    )
    return "emailed" if delivery == "email" else delivery


# ------------------------------------------------------------------ intake
def lookup_tier(email_addr: str) -> str:
    email_addr = (email_addr or "").lower()
    rows = db.query("SELECT customer_category FROM complaints WHERE lower(customer_email)=? ORDER BY created_at DESC LIMIT 1",
                    (email_addr,))
    if rows:
        return rows[0]["customer_category"]
    return CRM.get(email_addr, "New")


def intake(data: dict, source: str) -> dict:
    """One door for every automatic channel: portal, webhook, email inbox."""
    from .workflow import create_complaint

    email_addr = (data.get("customer_email") or "").strip()
    clean = {
        "customer_name": (data.get("customer_name") or "").strip() or (email_addr.split("@")[0].replace(".", " ").title() if email_addr else "Customer"),
        "customer_email": email_addr,
        "customer_category": data.get("customer_category") or lookup_tier(email_addr),
        "issue_type_input": data.get("issue_type_input") or "Not sure",
        "incident_date": data.get("incident_date") or _now().astimezone().date().isoformat(),
        "urgency_input": data.get("urgency_input") or "Medium",
        "channel": {"portal": "Customer portal", "webhook": "Webhook", "email": "Email inbox"}.get(source, source),
        "order_id": (data.get("order_id") or "").strip(),
        "text": (data.get("text") or "").strip(),
        "portal_token": secrets.token_urlsafe(12),
    }
    if len(clean["text"]) < 5:
        raise ValueError("Complaint text is too short")
    if clean["customer_category"] not in ("New", "Regular", "Premium", "VIP"):
        clean["customer_category"] = "Regular"
    c = create_complaint(clean, source=source)
    tier_note = "" if data.get("customer_category") else f", tier {clean['customer_category']} looked up from customer records"
    log_run("intake", c["id"], f"New complaint from the {clean['channel'].lower()}{tier_note}")
    return c


def customer_reply(cid: str, text: str, via: str = "email") -> dict:
    """The customer answered our questions: add it to the complaint and send it back through the AI."""
    from .guardrails import mask_cards

    c = db.get(cid)
    if not c:
        raise KeyError(cid)
    stamp = _now().astimezone().strftime("%d %b %Y, %H:%M")
    new_text = f"{c['text']}\n\n[Customer follow-up, {stamp}]\n{mask_cards(text.strip())}"
    db.log(cid, "customer", "customer_reply", f"Customer replied by {via}")
    if enabled("customer_reply"):
        db.update(cid, text=new_text, status="NEW", source="customer_reply", waiting_since=None, reminders_sent=0)
        db.execute("UPDATE drafts SET status='SUPERSEDED' WHERE complaint_id=? AND status='PENDING'", (cid,))
        log_run("customer_reply", cid, "Customer replied, so the complaint goes back to the AI with the new details")
    else:
        db.update(cid, text=new_text)
        log_run("customer_reply", cid, "Customer replied. Rule is off, so the reply waits for an agent")
    return db.get(cid)


# ------------------------------------------------------------------ inbox folder (email channel)
def _parse_email_file(path: str):
    with open(path, "rb") as f:
        raw = f.read()
    if path.endswith(".json"):
        return json.loads(raw.decode("utf-8")), None
    msg = email.message_from_bytes(raw, policy=policy.default)
    if not msg["From"] and not msg["Subject"]:  # plain text file: the whole file is the complaint
        return {"text": raw.decode("utf-8", "replace")}, None
    name, addr = parseaddr(msg["From"] or "")
    subject = msg["Subject"] or ""
    part = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
    body = (part.get_content() if part else "").strip()
    # drop quoted earlier mail ("> ..." lines and everything after "On ... wrote:")
    body = re.split(r"\n\s*On .{5,120}wrote:\s*\n", body)[0]
    body = "\n".join(line for line in body.splitlines() if not line.startswith(">")).strip()
    ref = re.search(r"CMP-\d{4,}", subject)
    order = re.search(r"\bORD-\d{4,}\b", subject + " " + body)
    data = {
        "customer_name": name, "customer_email": addr, "text": body,
        "order_id": order.group(0) if order else "",
        "urgency_input": "High" if re.search(r"urgent|asap|immediately", subject + body, re.I) else "Medium",
    }
    return data, (ref.group(0) if ref else None)


def scan_inbox() -> list[str]:
    os.makedirs(INBOX, exist_ok=True)
    done = []
    for fn in sorted(os.listdir(INBOX)):
        path = os.path.join(INBOX, fn)
        if not os.path.isfile(path) or fn.startswith(".") or not fn.lower().endswith((".eml", ".txt", ".json")):
            continue
        try:
            data, ref = _parse_email_file(path)
            if ref and db.get(ref):
                customer_reply(ref, data["text"], via="email")
                done.append(ref)
            else:
                done.append(intake(data, "email")["id"])
            dest = os.path.join(INBOX, "processed")
        except Exception as e:  # noqa: BLE001
            log_run("intake", None, f"Could not read inbox file {fn}", str(e)[:200])
            dest = os.path.join(INBOX, "failed")
        os.makedirs(dest, exist_ok=True)
        shutil.move(path, os.path.join(dest, f"{_now().strftime('%Y%m%d-%H%M%S')}-{fn}"))
    return done


# ------------------------------------------------------------------ rules run every tick
def process_new(engine) -> list[str]:
    """Customer-channel complaints, plus any agent complaint left unprocessed for over a minute."""
    from .workflow import run_pipeline_sync

    cutoff = (_now() - timedelta(seconds=60)).isoformat(timespec="seconds")
    rows = db.query("SELECT id, source FROM complaints WHERE status='NEW' AND (COALESCE(source,'agent') != 'agent' "
                    "OR created_at < ?) ORDER BY created_at", (cutoff,))
    done = []
    for r in rows:
        if not enabled("auto_process"):
            break
        log_run("auto_process", r["id"], "Started the AI prompt chain automatically", f"engine: {engine.label}")
        ev = run_pipeline_sync(r["id"], engine)
        if ev and ev.get("type") == "done":
            c = ev["complaint"]
            log_run("auto_process", r["id"], f"AI finished: {c['category'].replace('_', ' ')}, {c['priority'].replace('_', ' ')}. Draft waits for an agent")
        else:
            log_run("auto_process", r["id"], "AI step failed, so the complaint went to an agent")
        done.append(r["id"])
    return done


def chase_reminders() -> list[str]:
    wait = timedelta(minutes=float(setting("reminder_minutes")))
    acted = []
    for c in db.query("SELECT id, customer_name, customer_email, waiting_since, reminders_sent FROM complaints "
                      "WHERE status='NEEDS_INFO' AND waiting_since IS NOT NULL"):
        if not enabled("reminder") or _now() - datetime.fromisoformat(c["waiting_since"]) < wait:
            continue
        if not c["reminders_sent"]:
            body = (f"Hi {_first(c['customer_name'])},\n\nJust checking in on your complaint {c['id']}. We still need a few "
                    f"details from you before we can fix this. Please reply to our last email and keep the reference "
                    f"{c['id']} in the subject.\n\nIf we don't hear back, we'll close the case for now. You can reopen it "
                    f"any time by replying.\n\nWarm regards,\nTeam {P.COMPANY}")
            how = send_email(c["id"], c["customer_email"], f"Reminder: we need a few details ({c['id']})", body, "reminder")
            db.update(c["id"], reminders_sent=1, waiting_since=db.now())
            log_run("reminder", c["id"], "Customer had not answered, so a reminder was sent", how)
        else:
            db.update(c["id"], status="RESOLVED", waiting_since=None)
            log_run("reminder", c["id"], "No answer after the reminder, so the case was closed. A reply from the customer reopens it")
        acted.append(c["id"])
    return acted


def check_sla() -> list[str]:
    """Flags every open complaint past its reply deadline; escalates it if the rule is on."""
    breached = []
    for r in db.query("SELECT id, customer_name, priority, sla_due FROM complaints WHERE sla_due IS NOT NULL "
                      "AND COALESCE(sla_breached,0)=0 AND status NOT IN ('RESOLVED')"):
        if datetime.fromisoformat(r["sla_due"]) >= _now():
            continue
        db.update(r["id"], sla_breached=1)
        if enabled("sla"):
            db.update(r["id"], assignee="Supervisor")
            alert("sla", r["id"], f"Deadline missed: {r['id']} ({r['customer_name']}, {(r['priority'] or '').replace('_', ' ')}). "
                                  f"Escalated to a supervisor.")
        else:
            db.log(r["id"], "automation", "sla_breach", "Reply deadline missed")
        breached.append(r["id"])
    return breached


def write_digest(force: bool = False) -> str | None:
    local = _now().astimezone()
    today = local.date().isoformat()
    if not force:
        hh, mm = map(int, str(setting("digest_time")).split(":"))
        if not enabled("digest") or db.get_setting("last_digest") == today or (local.hour, local.minute) < (hh, mm):
            return None
    rows = [db.row_to_complaint(r) for r in db.query("SELECT * FROM complaints")]
    since = (local - timedelta(days=1)).astimezone(timezone.utc).isoformat(timespec="seconds")
    new = [r for r in rows if r["created_at"] >= since]
    count = lambda key, val: sum(1 for r in rows if r.get(key) == val)
    open_p1 = [r for r in rows if r.get("priority") == "P1_critical" and r["status"] != "RESOLVED"]
    sent = db.query("SELECT kind, COUNT(*) AS n FROM outbox WHERE ts >= ? GROUP BY kind", (since,))
    runs = db.query("SELECT rule, COUNT(*) AS n FROM automation_runs WHERE ts >= ? GROUP BY rule", (since,))
    lines = [
        f"# Daily complaint report, {local.strftime('%d %B %Y')}", "",
        f"Generated automatically at {local.strftime('%H:%M')} by ResolveAI.", "",
        "## Today in numbers", "",
        f"- New complaints in the last 24 hours: **{len(new)}**",
        f"- Open now: **{sum(1 for r in rows if r['status'] != 'RESOLVED')}**, resolved overall: **{count('status', 'RESOLVED')}**",
        f"- Waiting for agent approval: **{count('status', 'AWAITING_APPROVAL')}**, waiting on customers: **{count('status', 'NEEDS_INFO')}**",
        f"- Missed deadlines: **{sum(1 for r in rows if r.get('sla_breached'))}**", "",
        "## By category", "",
        *[f"- {k.replace('_', ' ').capitalize()}: {count('category', k)}" for k in
          ("delayed_delivery", "product_issue", "payment_problem", "service_quality", "unclear")],
        "", "## By priority", "",
        *[f"- {k.replace('_', ' ')}: {count('priority', k)}" for k in ("P1_critical", "P2_high", "P3_medium", "P4_low")],
        "", "## Critical complaints still open", "",
        *([f"- {r['id']}, {r['customer_name']}: {(r.get('classification') or {}).get('summary', '')[:110]} ({r['status'].replace('_', ' ').lower()})"
           for r in open_p1] or ["- None"]),
        "", "## Emails sent in the last 24 hours", "",
        *([f"- {s['kind'].capitalize()}: {s['n']}" for s in sent] or ["- None"]),
        "", "## Automatic actions in the last 24 hours", "",
        *([f"- {s['rule'].replace('_', ' ')}: {s['n']}" for s in runs] or ["- None"]),
    ]
    os.makedirs(REPORTS, exist_ok=True)
    path = os.path.join(REPORTS, f"digest-{today}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    db.set_setting("last_digest", today)
    rel = os.path.relpath(path, ROOT)
    alert("digest", None, f"Daily report: {len(new)} new complaints, {len(open_p1)} critical still open, "
                          f"{count('status', 'AWAITING_APPROVAL')} waiting for approval. Full report: {rel}")
    return rel


def tick(engine) -> dict:
    """One pass of every scheduled rule. Safe to call from a timer: overlapping calls are skipped."""
    if not _tick_lock.acquire(blocking=False):
        return {"skipped": True}
    STATE["busy"] = True
    out = {}
    try:
        for name, fn in (("inbox", scan_inbox), ("processed", lambda: process_new(engine)),
                         ("reminders", chase_reminders), ("sla", check_sla), ("digest", write_digest)):
            try:
                out[name] = fn()
            except Exception as e:  # noqa: BLE001 - one broken rule must not stop the others
                STATE["last_error"] = f"{name}: {e}"
                log_run(name, None, f"Automation step '{name}' failed", str(e)[:200])
    finally:
        STATE.update(busy=False, last_tick=db.now(), ticks=STATE["ticks"] + 1)
        _tick_lock.release()
    return out


# ------------------------------------------------------------------ hooks called by the workflow
def after_ai(cid: str):
    c = db.get(cid)
    if not c or not c.get("prioritisation"):
        return
    pr = c["prioritisation"]
    if enabled("receipt") and (c.get("source") or "agent") != "agent" and c.get("customer_email") \
            and not db.query("SELECT 1 FROM outbox WHERE complaint_id=? AND kind='receipt'", (cid,)):
        issue = {"delayed_delivery": "a delayed delivery", "product_issue": "a problem with a product",
                 "payment_problem": "a payment problem", "service_quality": "our service"}.get(c["category"], "your recent experience")
        body = (f"Hi {_first(c['customer_name'])},\n\nThanks for telling us about {issue}. Your complaint reference is "
                f"{cid}.\n\nA member of our team will reply within {pr['sla_hours']} hours. To add anything, reply to this "
                f"email and keep {cid} in the subject.\n\nThis is an automatic receipt. The reply itself is written and "
                f"checked by a person.\n\nWarm regards,\nTeam {P.COMPANY}")
        how = send_email(cid, c["customer_email"], f"We've received your complaint ({cid})", body, "receipt")
        log_run("receipt", cid, f"Receipt sent with reference and {pr['sla_hours']} h reply deadline", how)
    if enabled("p1_alert") and c["priority"] == "P1_critical" \
            and not db.query("SELECT 1 FROM automation_runs WHERE complaint_id=? AND rule='p1_alert'", (cid,)):
        db.update(cid, assignee="Supervisor")
        flags = ", ".join(f.replace("PII_IN_TEXT", "card number in text").replace("_", " ").lower() for f in pr["risk_flags"]) or "none"
        alert("p1_alert", cid, f"P1 Critical: {cid}, {c['customer_name']} ({c['customer_category']}). "
                               f"{(c.get('classification') or {}).get('sub_issue', '')}. Reply due in {pr['sla_hours']} h. "
                               f"Flags: {flags}. Assigned to a supervisor.")


def send_approved(c: dict, subject: str, body: str):
    cid = c["id"]
    if enabled("send_reply"):
        how = send_email(cid, c["customer_email"], subject, body, "reply")
        n = len((c.get("response") or {}).get("action_items", []))
        log_run("send_reply", cid, f"Approved reply sent to the customer and {n} task(s) created", how)
    else:
        db.execute("INSERT INTO outbox (complaint_id, ts, channel, recipient, subject, body, kind, delivery) VALUES (?,?,?,?,?,?,?,?)",
                   (cid, db.now(), "email", c["customer_email"] or c["customer_name"], subject, body, "reply", "manual"))
        log_run("send_reply", cid, "Rule is off: approved reply saved for the agent to send by hand")


def on_resolved(cid: str):
    c = db.get(cid)
    if not enabled("survey") or not c or not c.get("customer_email"):
        return
    body = (f"Hi {_first(c['customer_name'])},\n\nWe've marked your complaint {cid} as resolved. How did we do?\n\n"
            f"Reply with a number from 1 (poor) to 5 (excellent). If the problem isn't fixed, just reply and we'll "
            f"reopen it.\n\nWarm regards,\nTeam {P.COMPANY}")
    how = send_email(cid, c["customer_email"], f"How did we do? ({cid})", body, "survey")
    log_run("survey", cid, "Satisfaction survey sent", how)


# ------------------------------------------------------------------ demo helpers (clearly labelled in the UI)
SAMPLE_EMAILS = [
    ("Arjun Mehta <arjun.mehta@example.com>", "URGENT: fridge delivered with a big dent",
     "Hello,\n\nMy refrigerator (order ORD-493310) arrived today with a big dent on the door and the delivery person "
     "left before I could check it. I paid Rs 62,000 for this. I want a replacement immediately, not a repair.\n\nArjun"),
    ("Kavita Rao <kavita.rao@example.com>", "Refund still not received",
     "Hi team,\n\nI returned my headphones (ORD-485502) two weeks ago and the pickup was confirmed, but the refund "
     "has still not reached my account. Can you please check?\n\nThanks,\nKavita"),
    ("Neha Gupta <neha.gupta@example.com>", "Wrong item",
     "I ordered a blue school bag for my daughter (ORD-492018) but received a black laptop sleeve. School "
     "starts on Monday. Please help.\n\nNeha"),
]


def simulate_email(kind: str = "new") -> str:
    os.makedirs(INBOX, exist_ok=True)
    if kind == "reply":
        rows = db.query("SELECT id, customer_name, customer_email FROM complaints WHERE status='NEEDS_INFO' ORDER BY updated_at DESC LIMIT 1")
        if not rows:
            raise ValueError("No complaint is waiting on a customer. Approve a reply that asks questions first.")
        r = rows[0]
        frm = f"{r['customer_name']} <{r['customer_email'] or 'customer@example.com'}>"
        subject = f"Re: We want to help - a few quick details please ({r['id']})"
        body = ("It's my wifi router from order ORD-488321. It keeps disconnecting every few minutes since Monday, "
                "even after a reset. I called twice and nobody called back.\n\nOn Tue, Team wrote:\n> Which order is this about?")
    else:
        n = db.get_setting("sim_count", 0)
        frm, subject, body = SAMPLE_EMAILS[n % len(SAMPLE_EMAILS)]
        db.set_setting("sim_count", n + 1)
    fn = f"{_now().strftime('%H%M%S')}-{secrets.token_hex(2)}.eml"
    with open(os.path.join(INBOX, fn), "w", encoding="utf-8") as f:
        f.write(f"From: {frm}\nTo: support@swiftserve.example\nSubject: {subject}\n"
                f"Content-Type: text/plain; charset=utf-8\n\n{body}\n")
    return fn


def fast_forward(hours: float) -> int:
    """Demo only: pretend time has passed, so deadline and reminder rules can be shown live."""
    delta = timedelta(hours=hours)
    n = 0
    for r in db.query("SELECT id, sla_due, waiting_since FROM complaints WHERE status != 'RESOLVED'"):
        fields = {}
        if r["sla_due"]:
            fields["sla_due"] = (datetime.fromisoformat(r["sla_due"]) - delta).isoformat(timespec="seconds")
        if r["waiting_since"]:
            fields["waiting_since"] = (datetime.fromisoformat(r["waiting_since"]) - delta).isoformat(timespec="seconds")
        if fields:
            db.update(r["id"], **fields)
            n += 1
    log_run("demo", None, f"Demo: clock moved forward {hours:g} hours for {n} open complaint(s)")
    return n


# ------------------------------------------------------------------ status for the dashboard
def status() -> dict:
    counts = {r["rule"]: r for r in db.query(
        "SELECT rule, COUNT(*) AS n, MAX(ts) AS last FROM automation_runs GROUP BY rule")}
    today = _now().astimezone().replace(hour=0, minute=0, second=0).astimezone(timezone.utc).isoformat(timespec="seconds")
    values = {k: setting(k) for k in DEFAULTS}
    url = values.pop("webhook_url")
    return {
        "running": STATE["started"] is not None,
        "interval": INTERVAL,
        "last_tick": STATE["last_tick"],
        "ticks": STATE["ticks"],
        "busy": STATE["busy"],
        "actions_today": db.query("SELECT COUNT(*) AS n FROM automation_runs WHERE ts >= ?", (today,))[0]["n"],
        "rules": [{**r, "when": r["when"].format(**values), "enabled": enabled(r["id"]),
                   "count": counts.get(r["id"], {}).get("n", 0), "last": counts.get(r["id"], {}).get("last")} for r in RULES],
        "settings": {**values, "webhook_set": bool(url),
                     "webhook_hint": (re.sub(r"(https?://[^/]+/).*(.{4})$", r"\1…\2", url) if url else "")},
        "smtp_ready": smtp_ready(),
        "inbox": os.path.relpath(INBOX, ROOT),
        "inbox_waiting": len([f for f in os.listdir(INBOX) if f.lower().endswith((".eml", ".txt", ".json"))]) if os.path.isdir(INBOX) else 0,
        "runs": db.query("SELECT * FROM automation_runs ORDER BY id DESC LIMIT 60"),
    }


def portal_status(cid: str, token: str) -> dict:
    c = db.get(cid)
    if not c or not token or c.get("portal_token") != token:
        raise KeyError(cid)
    st = c["status"]
    stage = ("received" if st in ("NEW", "AI_PROCESSING") else "with_team" if st == "AWAITING_APPROVAL"
             else "waiting_on_you" if st == "NEEDS_INFO" else "replied" if st == "IN_PROGRESS" else "closed")
    mails = db.query("SELECT kind, subject, body, ts FROM outbox WHERE complaint_id=? ORDER BY id", (cid,))
    return {"id": cid, "stage": stage, "name": _first(c["customer_name"]),
            "deadline_hours": (c.get("prioritisation") or {}).get("sla_hours"),
            "messages": mails}
