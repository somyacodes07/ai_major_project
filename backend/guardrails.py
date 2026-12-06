"""
Stage 4 - deterministic output validation (no LLM).

The AI's output is checked by plain code before a human ever sees it.
Each check returns pass / warn / fail. A "fail" doesn't block the workflow -
it forces the human reviewer to look at that issue (and is shown in red).
It may also auto-correct something safe (e.g. masking a card number).
"""

import re

from .engines import CARD_RE, SAFETY, LEGAL, _has
from .prompts import SLA_BY_PRIORITY

MONEY_PROMISE_RE = re.compile(r"(?:₹|rs\.?|inr)\s?\d", re.I)
LEVEL = {"P1_critical": 1, "P2_high": 2, "P3_medium": 3, "P4_low": 4}


def mask_cards(text: str) -> str:
    def _m(m):
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        tail = raw[len(raw.rstrip(" -")):]  # keep the space the number ate
        return "XXXX-XXXX-XXXX-" + digits[-4:] + tail
    return CARD_RE.sub(_m, text)


def validate(complaint: dict, cl: dict, pr: dict, rs: dict):
    checks = []

    def add(name, status, detail):
        checks.append({"check": name, "status": status, "detail": detail})

    text = complaint["text"].lower()
    draft = rs["response_draft"]

    # 1. Schema sanity
    ok = 0 <= cl["confidence"] <= 1 and 0 <= pr["priority_score"] <= 100 and draft.strip()
    add("Schema & ranges", "pass" if ok else "fail", "All fields present and in range." if ok else "Out-of-range value or empty draft.")

    # 2. Low confidence -> human must decide category
    if cl["confidence"] < 0.6 or cl["category"] == "unclear":
        add("Classification confidence", "warn", f"Confidence {cl['confidence']:.2f} - reviewer must confirm category.")
    else:
        add("Classification confidence", "pass", f"Confidence {cl['confidence']:.2f}.")

    # 3. Safety / legal keywords must never end below P1
    hit = _has(text, SAFETY + LEGAL)
    if hit and pr["priority"] != "P1_critical":
        add("Risk floor (safety/legal => P1)", "fail", f"Text mentions '{hit[0]}' but priority is {pr['priority']}. Auto-raised to P1.")
        pr["priority"], pr["sla_hours"], pr["escalation_required"] = "P1_critical", 4, True
        pr["risk_flags"] = list(dict.fromkeys(pr["risk_flags"] + ["AUTO_RAISED_BY_GUARDRAIL"]))
    else:
        add("Risk floor (safety/legal => P1)", "pass", "Priority consistent with risk keywords." if hit else "No safety/legal keywords.")

    # 4. SLA consistent with priority
    exp = SLA_BY_PRIORITY[pr["priority"]]
    if pr["sla_hours"] != exp:
        add("SLA matches priority", "warn", f"Model said {pr['sla_hours']}h; policy is {exp}h. Corrected.")
        pr["sla_hours"] = exp
    else:
        add("SLA matches priority", "pass", f"{exp}h SLA for {pr['priority']}.")

    # 5. PII masking
    if CARD_RE.search(draft):
        rs["response_draft"] = mask_cards(draft)
        add("PII masking", "fail", "Draft contained a card/account number - auto-masked.")
    elif "XXXX-XXXX-XXXX-" in complaint["text"]:
        add("PII masking", "pass", "Card number was redacted at intake - never sent to the AI.")
    else:
        add("PII masking", "pass", "No sensitive numbers in draft.")

    # 6. No monetary promises in customer draft
    if MONEY_PROMISE_RE.search(rs["response_draft"]):
        add("No unapproved money promises", "fail", "Draft mentions an amount - reviewer must approve wording.")
    else:
        add("No unapproved money promises", "pass", "No amounts promised.")

    # 7. Unclear -> must ask questions, not guess
    if cl["clarity"] == "unclear":
        good = rs["requires_clarification"] and len(rs["clarifying_questions"]) >= 1
        add("Unclear => ask, don't guess", "pass" if good else "fail",
            f"{len(rs['clarifying_questions'])} clarifying question(s) included." if good else "Unclear complaint but draft does not ask for details.")
    else:
        add("Unclear => ask, don't guess", "pass", "Complaint is clear enough to act on.")

    # 8. Action items within SLA
    late = [a for a in rs["action_items"] if a["due_in_hours"] > pr["sla_hours"]]
    for a in late:
        a["due_in_hours"] = pr["sla_hours"]
    add("Action items within SLA", "warn" if late else "pass",
        f"{len(late)} item(s) pulled inside the {pr['sla_hours']}h SLA." if late else f"{len(rs['action_items'])} action item(s), all within SLA.")

    # 9. Length / tone
    wc = len(rs["response_draft"].split())
    add("Draft length", "pass" if 40 <= wc <= 220 else "warn", f"{wc} words.")

    # 10. Human approval always required
    add("Human approval gate", "pass", "Draft stored as PENDING - nothing is sent until an agent approves.")

    summary = {
        "pass": sum(c["status"] == "pass" for c in checks),
        "warn": sum(c["status"] == "warn" for c in checks),
        "fail": sum(c["status"] == "fail" for c in checks),
    }
    return {"checks": checks, "summary": summary}
