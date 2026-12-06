"""
Run the five test cases against the ACTIVE engine (real Claude when
ANTHROPIC_API_KEY is set) and write docs/test_results.md.

Expectations are the same intent as tests/test_workflow.py but tolerant of
wording differences in LLM output.
    python -m scripts.run_live_eval
"""

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DEMO_DELAY", "0")

from backend import db, workflow  # noqa: E402
from backend.engines import get_engine  # noqa: E402
from backend.samples import SAMPLES, SAFETY_CASE  # noqa: E402

S = {s["key"]: s for s in SAMPLES}
OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "test_results.md")
db.reset_connection(os.path.join(os.path.dirname(OUT), "..", "data", "eval.db"))
for t in ("complaints", "events", "drafts", "outbox"):
    db.execute(f"DELETE FROM {t}")
engine = get_engine()

CASES = [
    ("TC1", "Urgent: VIP double charge + legal threat + card number", S["payment"], [
        ("category = payment_problem", lambda c: c["category"] == "payment_problem"),
        ("priority = P1_critical", lambda c: c["priority"] == "P1_critical"),
        ("escalation required", lambda c: c["prioritisation"]["escalation_required"]),
        ("card number never stored or sent to AI", lambda c: "4111 1111 1111 1234" not in c["text"]),
        ("draft has no full card number", lambda c: "4111" not in c["response"]["response_draft"]),
        ("draft promises no ₹ amount", lambda c: next(x for x in c["validation"]["checks"] if x["check"].startswith("No unapproved"))["status"] == "pass"),
    ]),
    ("TC2", "Unclear: 'its not working again. nobody is helping me. fix it.'", S["unclear"], [
        ("category = unclear OR confidence < 0.6", lambda c: c["category"] == "unclear" or c["classification"]["confidence"] < 0.6),
        ("asks clarifying questions", lambda c: c["response"]["requires_clarification"] and len(c["response"]["clarifying_questions"]) >= 1),
        ("Order ID listed as missing", lambda c: any("order" in m.lower() for m in c["classification"]["missing_information"])),
        ("not P1 (no risk signals)", lambda c: c["priority"] != "P1_critical"),
    ]),
    ("TC3", "Mislabelled: user chose 'Delayed delivery', text = defective laptop", S["product"], [
        ("category = product_issue", lambda c: c["category"] == "product_issue"),
        ("reclassified flag set", lambda c: c["classification"]["reclassified"]),
    ]),
    ("TC4", "Safety hazard with urgency 'Low' (charger sparked)", SAFETY_CASE, [
        ("priority = P1_critical", lambda c: c["priority"] == "P1_critical"),
        ("urgency raised", lambda c: c["prioritisation"]["urgency_override"] == "raised"),
        ("safety flagged", lambda c: any("safe" in f.lower() for f in c["prioritisation"]["risk_flags"])),
        ("draft tells customer to stop using it", lambda c: "stop using" in c["response"]["response_draft"].lower()
         or "do not use" in c["response"]["response_draft"].lower() or "don't use" in c["response"]["response_draft"].lower()),
    ]),
    ("TC5", "Human gate: nothing sent before approval; edit -> v2; outbox; resolve", S["delivery"], [
        ("priority P2 or higher (medicine)", lambda c: c["priority"] in ("P1_critical", "P2_high")),
        ("status AWAITING_APPROVAL after AI", lambda c: c["status"] == "AWAITING_APPROVAL"),
        ("outbox empty before approval", lambda c: not db.query("SELECT id FROM outbox WHERE complaint_id=?", (c["id"],))),
    ]),
]

rows, total, passed = [], 0, 0
for tc, title, data, checks in CASES:
    t0 = time.time()
    c = workflow.create_complaint(data)
    workflow.run_pipeline_sync(c["id"], engine)
    c = db.get(c["id"])
    results = []
    for name, fn in checks:
        try:
            ok = bool(fn(c))
        except Exception as e:  # noqa: BLE001
            ok, name = False, f"{name} (error: {e})"
        results.append((name, ok))
    if tc == "TC5":
        try:
            workflow.decide(c["id"], "resolve")
            results.append(("resolve before approval is blocked", False))
        except workflow.TransitionError:
            results.append(("resolve before approval is blocked", True))
        workflow.decide(c["id"], "approve", reviewer="Agent", body=c["response"]["response_draft"] + "\n\nEdited by agent.")
        nd = len(db.query("SELECT id FROM drafts WHERE complaint_id=?", (c["id"],)))
        results.append(("human edit stored as new draft version", nd == 2))
        results.append(("approved reply in outbox", len(db.query("SELECT id FROM outbox WHERE complaint_id=?", (c["id"],))) == 1))
        workflow.decide(c["id"], "resolve")
        results.append(("final status RESOLVED", db.get(c["id"])["status"] == "RESOLVED"))
    secs = time.time() - t0
    p = sum(ok for _, ok in results)
    total += len(results); passed += p
    rows.append((tc, title, c, results, secs))
    print(f"{tc}: {p}/{len(results)}  {c['category']} {c['priority']}")

md = [f"# Five test cases & verification\n\n_Engine: **{engine.label}** - generated by `scripts/run_live_eval.py`_\n",
      f"**Result: {passed}/{total} assertions passed.**\n",
      "| Test | Scenario | AI category | AI priority | Checks | Time |", "|---|---|---|---|---|---|"]
for tc, title, c, res, secs in rows:
    md.append(f"| {tc} | {title} | {c['category']} | {c['priority']} | {sum(o for _, o in res)}/{len(res)} | {secs:.1f}s |")
for tc, title, c, res, secs in rows:
    md.append(f"\n## {tc} - {title}\n")
    md += [f"- {'✅' if ok else '❌'} {n}" for n, ok in res]
    md.append(f"\n> Rationale given by AI: {c['prioritisation']['rationale']}")
open(OUT, "w").write("\n".join(md) + "\n")
print(f"{passed}/{total} passed -> docs/test_results.md")
