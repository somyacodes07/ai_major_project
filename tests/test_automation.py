"""The automation engine: things that must happen with nobody clicking."""

import os

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import automation, db, workflow
from backend.engines import DemoEngine
from backend.samples import SAMPLES

S = {s["key"]: s for s in SAMPLES}
ENGINE = DemoEngine()


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    db.reset_connection(str(tmp_path / "auto.db"))


def runs(rule=None):
    rows = db.query("SELECT * FROM automation_runs ORDER BY id")
    return [r for r in rows if rule is None or r["rule"] == rule]


def outbox(kind):
    return db.query("SELECT * FROM outbox WHERE kind=?", (kind,))


def drop_email(name, text):
    os.makedirs(automation.INBOX, exist_ok=True)
    with open(os.path.join(automation.INBOX, name), "w") as f:
        f.write(text)


def test_email_in_inbox_becomes_processed_complaint_without_clicks():
    drop_email("a.eml", "From: Vikram Iyer <vikram.iyer@example.com>\nSubject: URGENT charged twice\n\n"
               "I was charged twice for ORD-490551, Rs 48,999 each. I will go to consumer court.\n")
    out = automation.tick(ENGINE)
    cid = out["inbox"][0]
    c = db.get(cid)
    assert c["source"] == "email" and c["channel"] == "Email inbox"
    assert c["customer_category"] == "VIP"                      # looked up from customer records
    assert c["order_id"] == "ORD-490551" and c["urgency_input"] == "High"
    assert c["status"] == "AWAITING_APPROVAL"                  # AI chain ran by itself
    assert c["priority"] == "P1_critical" and c["assignee"] == "Supervisor"
    assert runs("p1_alert") and len(outbox("receipt")) == 1     # alert + receipt, automatically
    assert os.listdir(os.path.join(automation.INBOX, "processed"))  # file moved out of the inbox
    assert outbox("reply") == []                               # but the reply still waits for a human


def test_webhook_and_portal_intake_are_processed_by_the_next_tick():
    from backend import app as appmod
    client = TestClient(appmod.app)
    r = client.post("/api/intake?source=portal", json={"customer_name": "Neha", "customer_email": "neha@example.com",
                                                        "text": "My order ORD-492018 is a week late and nobody answers."})
    cid, token = r.json()["id"], r.json()["token"]
    assert client.get(f"/api/portal/{cid}?t={token}").json()["stage"] == "received"
    automation.tick(ENGINE)
    st = client.get(f"/api/portal/{cid}?t={token}").json()
    assert st["stage"] == "with_team" and st["deadline_hours"]
    assert [m["kind"] for m in st["messages"]] == ["receipt"]
    assert client.get(f"/api/portal/{cid}?t=wrong").status_code == 404  # status is private to the customer


def test_agent_complaints_are_not_double_processed():
    c = workflow.create_complaint(S["service"])   # agent form; the browser runs the AI itself
    assert automation.process_new(ENGINE) == []


def test_reminder_then_auto_close_then_reply_reopens():
    c = workflow.create_complaint(S["unclear"], source="portal")
    automation.tick(ENGINE)
    workflow.decide(c["id"], "approve")
    assert db.get(c["id"])["status"] == "NEEDS_INFO"
    automation.fast_forward(1)                     # customer silent past the reminder time
    automation.tick(ENGINE)
    assert len(outbox("reminder")) == 1 and db.get(c["id"])["reminders_sent"] == 1
    automation.fast_forward(1)
    automation.tick(ENGINE)
    assert db.get(c["id"])["status"] == "RESOLVED"  # closed after the second silence
    drop_email("r.eml", f"From: Sanjay <sanjay.k@example.com>\nSubject: Re: details ({c['id']})\n\n"
               "It's my router from ORD-488321, it disconnects every few minutes.\n\nOn Tue, Team wrote:\n> old text\n")
    automation.tick(ENGINE)
    c2 = db.get(c["id"])
    assert "router" in c2["text"] and "old text" not in c2["text"]
    assert c2["status"] == "AWAITING_APPROVAL" and c2["category"] != "unclear"   # AI re-read it with the new details


def test_missed_deadline_escalates_and_alerts():
    c = workflow.create_complaint(S["delivery"], source="webhook")
    automation.tick(ENGINE)
    automation.fast_forward(13)                    # P2 deadline is 12 h
    automation.tick(ENGINE)
    c = db.get(c["id"])
    assert c["sla_breached"] == 1 and c["assignee"] == "Supervisor"
    assert "Deadline missed" in runs("sla")[0]["result"]


def test_alert_goes_to_webhook(monkeypatch):
    sent = []
    monkeypatch.setattr(automation.httpx, "post", lambda url, json, timeout: sent.append((url, json)) or httpx.Response(204))
    db.set_setting("webhook_url", "https://hooks.slack.com/services/T/B/x")
    workflow.create_complaint(S["payment"], source="webhook")
    automation.tick(ENGINE)
    assert sent and "P1 Critical" in sent[0][1]["text"] and sent[0][1]["content"] == sent[0][1]["text"]
    assert runs("p1_alert")[0]["detail"] == "posted to webhook"


def test_approve_sends_reply_and_resolve_sends_survey():
    c = workflow.create_complaint(S["product"], source="portal")
    automation.tick(ENGINE)
    workflow.decide(c["id"], "approve")
    workflow.decide(c["id"], "resolve")
    assert len(outbox("reply")) == 1 and len(outbox("survey")) == 1
    assert runs("send_reply") and runs("survey")


def test_switched_off_rule_does_nothing():
    db.set_setting("rule:auto_process", False)
    c = workflow.create_complaint(S["payment"], source="webhook")
    automation.tick(ENGINE)
    assert db.get(c["id"])["status"] == "NEW"
    db.set_setting("rule:auto_process", True)
    automation.tick(ENGINE)
    assert db.get(c["id"])["status"] == "AWAITING_APPROVAL"


def test_daily_report_written():
    workflow.create_complaint(S["payment"], source="webhook")
    automation.tick(ENGINE)
    path = automation.write_digest(force=True)
    text = open(os.path.join(automation.REPORTS, os.path.basename(path))).read()
    assert "Daily complaint report" in text and "P1 critical: 1" in text
    assert runs("digest")
