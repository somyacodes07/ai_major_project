"""Bring-your-own-AI: Gemini / Groq / OpenRouter / Ollama engine, tested against a fake server."""

import json

import httpx
import pytest

from backend import db, workflow
from backend import prompts as P
from backend.providers import (OpenAICompatEngine, SchemaError, build_engine, create_session, engine_for,
                               parse_and_validate)
from backend.samples import SAMPLES


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    db.reset_connection(str(tmp_path / "t.db"))


def test_repairs_small_slips_from_open_models():
    raw = """```json
    {"priority": "P1 Critical", "priority_score": "92", "sla_hours": 4.0, "escalation_required": "yes",
     "escalation_team": "Finance", "urgency_override": "None", "rationale": "money"}
    ```"""
    out = parse_and_validate(raw, P.PRIORITISE_SCHEMA)
    assert out["priority"] == "P1_critical"
    assert out["priority_score"] == 92 and out["escalation_required"] is True
    assert out["escalation_team"] == "finance" and out["risk_flags"] == []


def test_rejects_unusable_json():
    with pytest.raises(SchemaError):
        parse_and_validate('{"priority": "urgent-ish"}', P.PRIORITISE_SCHEMA)


def test_key_required_for_cloud_providers():
    with pytest.raises(ValueError):
        build_engine("groq", api_key="")
    assert build_engine("ollama").base_url.endswith("11434/v1")  # local needs no key


def fake_server(seen):
    """Answers like an OpenAI-compatible API, with a bad first reply to exercise the retry."""
    replies = {
        "STAGE 1": {"category": "Payment Problem", "secondary_category": "none", "sub_issue": "Duplicate debit",
                    "reclassified": False, "reclassification_reason": "", "sentiment": "angry", "clarity": "clear",
                    "confidence": 95, "key_facts": ["Rs 48,999 twice"], "missing_information": [], "summary": "Double charge"},
        "STAGE 2": {"priority": "P1_critical", "priority_score": 95, "sla_hours": 4, "escalation_required": True,
                    "escalation_team": "finance", "risk_flags": ["LEGAL_THREAT"], "urgency_override": "none",
                    "rationale": "legal threat"},
        "STAGE 3": {"subject": "Your refund", "response_draft": "Hi Vikram, we are checking the duplicate debit " * 4,
                    "tone": "urgent_and_apologetic", "requires_clarification": False, "clarifying_questions": [],
                    "action_items": [{"owner": "finance", "task": "Reconcile", "due_in_hours": 2}],
                    "compensation_suggestion": "none", "internal_note": "verify"},
    }

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        seen.append((request.headers.get("authorization"), body["model"]))
        prompt = body["messages"][1]["content"] if len(body["messages"]) > 1 else ""
        if len(body["messages"]) == 2 and "STAGE 2" in prompt:
            content = "Sure! Here is the priority."  # no JSON -> engine must retry
        else:
            key = next(k for k in replies if k in body["messages"][1]["content"])
            content = json.dumps(replies[key])
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                          "usage": {"prompt_tokens": 100, "completion_tokens": 50}})
    return httpx.MockTransport(handler)


def test_full_pipeline_with_byo_key_engine():
    seen = []
    eng = OpenAICompatEngine("groq", api_key="gsk_test", model="llama-3.3-70b-versatile")
    eng.http = httpx.Client(transport=fake_server(seen))
    c = workflow.create_complaint(SAMPLES[2])
    c = workflow.run_pipeline_sync(c["id"], eng)["complaint"]
    assert c["category"] == "payment_problem" and c["classification"]["confidence"] == 0.95
    assert c["priority"] == "P1_critical" and c["status"] == "AWAITING_APPROVAL"
    assert seen[0] == ("Bearer gsk_test", "llama-3.3-70b-versatile")
    assert len(seen) == 4  # 3 stages + 1 retry for the bad stage-2 reply
    assert "gsk_test" not in json.dumps(db.query("SELECT * FROM events"))  # key never logged


def test_sessions_keep_engines_apart():
    a, b = build_engine("demo"), build_engine("ollama")
    ta, tb = create_session(a), create_session(b)
    default = object()
    assert engine_for(ta, default) is a and engine_for(tb, default) is b
    assert engine_for("unknown", default) is default
