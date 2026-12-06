"""
Five required test cases (TC1-TC5) + workflow/automation checks.

Runs against the deterministic DemoEngine so results are repeatable.
To run the same five cases against the real Claude model, use:
    python scripts/run_live_eval.py
"""

import pytest
from fastapi.testclient import TestClient

from backend import db, workflow
from backend.engines import DemoEngine
from backend.samples import SAMPLES, SAFETY_CASE

S = {s["key"]: s for s in SAMPLES}


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    db.reset_connection(str(tmp_path / "test.db"))
    yield


def process(data):
    c = workflow.create_complaint(data)
    return workflow.run_pipeline_sync(c["id"], DemoEngine())["complaint"]


def check(c, name):
    return next(x for x in c["validation"]["checks"] if x["check"] == name)


# ---------------------------------------------------------------- TC1 URGENT
def test_tc1_urgent_payment_double_charge_vip_legal():
    """Urgent: VIP double-charged + legal threat + card number in text."""
    c = process(S["payment"])
    assert c["category"] == "payment_problem"
    assert c["priority"] == "P1_critical"
    assert c["prioritisation"]["sla_hours"] == 4
    assert c["prioritisation"]["escalation_required"] is True
    assert "LEGAL_THREAT" in c["prioritisation"]["risk_flags"]
    assert c["status"] == "AWAITING_APPROVAL"
    # PII never stored / sent to AI / echoed in draft
    assert "4111 1111 1111 1234" not in c["text"]
    assert "XXXX-XXXX-XXXX-1234" in c["text"]
    assert "4111" not in c["response"]["response_draft"]
    assert check(c, "No unapproved money promises")["status"] == "pass"


# ---------------------------------------------------------------- TC2 UNCLEAR
def test_tc2_unclear_complaint_asks_instead_of_guessing():
    c = process(S["unclear"])
    assert c["category"] == "unclear"
    assert c["classification"]["confidence"] < 0.6
    assert c["response"]["requires_clarification"] is True
    assert len(c["response"]["clarifying_questions"]) >= 2
    assert "Order ID" in c["classification"]["missing_information"]
    assert check(c, "Classification confidence")["status"] == "warn"   # human must confirm
    assert check(c, "Unclear => ask, don't guess")["status"] == "pass"
    # after approval the case waits on the customer, not "in progress"
    c = workflow.decide(c["id"], "approve")
    assert c["status"] == "NEEDS_INFO"


# ---------------------------------------------------------------- TC3 RECLASSIFY
def test_tc3_wrong_issue_type_is_reclassified():
    """Customer picked 'Delayed delivery' but the text describes a defective laptop."""
    c = process(S["product"])
    assert S["product"]["issue_type_input"] == "Delayed delivery"
    assert c["category"] == "product_issue"
    assert c["classification"]["reclassified"] is True
    assert c["prioritisation"]["escalation_team"] == "quality_and_safety"


# ---------------------------------------------------------------- TC4 SAFETY OVERRIDE
def test_tc4_safety_hazard_overrides_low_urgency():
    """Customer chose urgency 'Low' but the charger sparked -> must be P1."""
    assert SAFETY_CASE["urgency_input"] == "Low"
    c = process(SAFETY_CASE)
    assert c["priority"] == "P1_critical"
    assert c["prioritisation"]["urgency_override"] == "raised"
    assert "SAFETY_HAZARD" in c["prioritisation"]["risk_flags"]
    assert any("safety" in a["task"].lower() for a in c["response"]["action_items"])
    assert "stop using" in c["response"]["response_draft"].lower()


# ---------------------------------------------------------------- TC5 HUMAN GATE + TRACKING
def test_tc5_human_approval_gate_edits_outbox_and_audit():
    c = process(S["delivery"])
    assert c["priority"] == "P2_high"                       # medicine = essential item
    assert db.query("SELECT * FROM outbox") == []           # nothing sent before approval

    with pytest.raises(workflow.TransitionError):           # cannot resolve before approval
        workflow.decide(c["id"], "resolve")

    edited = c["response"]["response_draft"] + "\n\nP.S. We have also waived the delivery fee."
    c = workflow.decide(c["id"], "approve", reviewer="Agent Kavya", body=edited)
    assert c["status"] == "IN_PROGRESS"
    drafts = db.query("SELECT * FROM drafts WHERE complaint_id=? ORDER BY version", (c["id"],))
    assert [d["author"] for d in drafts] == ["ai", "Agent Kavya"]     # both versions stored
    assert drafts[-1]["status"] == "APPROVED"
    out = db.query("SELECT * FROM outbox")
    assert len(out) == 1 and "waived the delivery fee" in out[0]["body"]

    c = workflow.decide(c["id"], "resolve")
    assert c["status"] == "RESOLVED"
    types = [e["type"] for e in db.query("SELECT type FROM events WHERE complaint_id=?", (c["id"],))]
    for t in ["created", "stage_classify", "stage_prioritise", "stage_respond", "validation",
              "edited", "approved", "task", "resolved"]:
        assert t in types, t


# ---------------------------------------------------------------- extra checks
def test_all_five_samples_classified_into_expected_category():
    expected = {"delivery": "delayed_delivery", "product": "product_issue", "payment": "payment_problem",
                "service": "service_quality", "unclear": "unclear"}
    for key, cat in expected.items():
        assert process(S[key])["category"] == cat, key


def test_regenerate_with_feedback_creates_new_draft_version():
    c = process(S["service"])
    workflow.decide(c["id"], "regenerate", note="Offer a callback slot")
    workflow.run_pipeline_sync(c["id"], DemoEngine(), feedback="Offer a callback slot")
    versions = db.query("SELECT version, status FROM drafts WHERE complaint_id=? ORDER BY version", (c["id"],))
    assert versions == [{"version": 1, "status": "SUPERSEDED"}, {"version": 2, "status": "PENDING"}]


def test_guardrail_raises_priority_if_model_underrates_safety():
    from backend.guardrails import validate
    comp = {"text": "The heater caught fire in my room"}
    cl = {"confidence": 0.9, "category": "product_issue", "clarity": "clear"}
    pr = {"priority": "P3_medium", "priority_score": 50, "sla_hours": 48, "escalation_required": False, "risk_flags": []}
    rs = {"response_draft": "Hi, sorry. " * 10, "requires_clarification": False, "clarifying_questions": [], "action_items": []}
    rep = validate(comp, cl, pr, rs)
    assert pr["priority"] == "P1_critical" and pr["sla_hours"] == 4
    assert any(c["status"] == "fail" and "Risk floor" in c["check"] for c in rep["checks"])


def test_no_false_positive_keywords():
    """'first-time' must not trigger 'fir', 'issue' must not trigger 'sue'."""
    c = process(S["service"])
    assert "LEGAL_THREAT" not in c["prioritisation"]["risk_flags"]


def test_sla_watcher_flags_overdue():
    c = process(S["service"])
    db.update(c["id"], sla_due="2020-01-01T00:00:00+00:00")
    assert workflow.check_sla() == [c["id"]]
    assert db.get(c["id"])["sla_breached"] == 1


def test_api_end_to_end_sse():
    from backend import app as appmod
    appmod.ENGINE = DemoEngine()
    client = TestClient(appmod.app)
    cid = client.post("/api/complaints", json=S["payment"]).json()["id"]
    body = client.get(f"/api/complaints/{cid}/run").text
    assert body.count("stage_done") == 4 and '"type": "done"' in body
    assert client.post(f"/api/complaints/{cid}/decision", json={"action": "approve"}).json()["status"] == "IN_PROGRESS"
    assert client.post(f"/api/complaints/{cid}/decision", json={"action": "approve"}).status_code == 409
    assert client.get("/api/stats").json()["outbox"] == 1
