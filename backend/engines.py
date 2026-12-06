"""
Two interchangeable AI engines with the same interface:

  ClaudeEngine  - real LLM calls (Claude Opus 5.5, structured outputs)
  DemoEngine    - offline, deterministic rule engine that returns the SAME
                  JSON shapes. Used when no API key is present, so the demo
                  never dies on stage because of Wi-Fi, and so unit tests are
                  repeatable.

Each engine exposes run_stage(stage, prompt_text, schema, context) -> (dict, meta)
"""

from __future__ import annotations

import json
import os
import re
import time

from . import prompts as P

MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")


# ==========================================================================
# Real engine
# ==========================================================================
class ClaudeEngine:
    name = "claude"

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        import anthropic  # imported lazily so demo mode needs no key

        self.anthropic = anthropic
        self.model = model or MODEL
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=3) if api_key else anthropic.Anthropic(max_retries=3)
        self.label = f"Claude ({self.model})"

    def ping(self):
        self.client.messages.create(model=self.model, max_tokens=16, messages=[{"role": "user", "content": "Say ok"}])

    def run_stage(self, stage: str, prompt_text: str, schema: dict, context: dict):
        t0 = time.time()
        # Classification/prioritisation are quick decisions -> low effort.
        # The customer-facing draft benefits from a bit more thought.
        effort = "medium" if stage == "respond" else "low"
        resp = self.client.beta.messages.create(
            model=self.model,
            max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # if a safety classifier declines, retry on a fallback model
            system=P.SYSTEM,
            messages=[{"role": "user", "content": prompt_text}],
            output_config={
                "effort": effort,
                "format": {"type": "json_schema", "schema": schema},
            },
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError("Model declined this request; route to a human agent.")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("Model output was cut off (max_tokens).")
        text = "".join(b.text for b in resp.content if b.type == "text")
        data = json.loads(text)
        meta = {
            "engine": self.label,
            "latency_ms": int((time.time() - t0) * 1000),
            "input_tokens": resp.usage.input_tokens,
            "output_tokens": resp.usage.output_tokens,
        }
        return data, meta


# ==========================================================================
# Offline demo engine (rules that mimic what the prompts ask for)
# ==========================================================================
KW = {
    "delayed_delivery": [
        "not delivered", "not yet delivered", "still not", "delay", "delayed", "late", "where is my order",
        "stuck", "in transit", "expected delivery", "delivery date", "hasn't arrived", "has not arrived",
        "not arrived", "tracking", "courier", "shipment",
    ],
    "product_issue": [
        "defective", "damaged", "broken", "flicker", "not working", "stopped working", "wrong item",
        "but received", "instead of", "different item", "dent",
        "wrong product", "missing", "faulty", "crack", "spark", "smoke", "burn", "fire", "overheat",
        "replacement", "quality", "expired", "leak", "dead on arrival", "screen",
    ],
    "payment_problem": [
        "charged twice", "double charge", "debited twice", "deducted twice", "refund", "payment failed",
        "money deducted", "amount debited", "debited", "upi", "card", "emi", "wrong amount", "chargeback",
        "overcharged", "invoice", "₹", "rs.", "inr", "refund has", "refund is", "my account", "money back",
    ],
    "service_quality": [
        "rude", "no response", "nobody", "no one", "call dropped", "disconnected", "hold for", "waited",
        "unprofessional", "agent", "customer care", "support team", "ignored", "misbehav", "attitude",
    ],
}
SAFETY = ["spark", "smoke", "burn", "fire", "electric shock", "shock", "injur", "explode", "melt", "food poisoning"]
LEGAL = ["consumer court", "consumer forum", "legal", "lawyer", "police", "rbi", "ombudsman", "sue", "fir"]
ESSENTIAL = ["medicine", "medical", "insulin", "baby", "infant", "inhaler", "oxygen", "wheelchair"]
REPEAT = ["again", "third time", "3rd time", "second time", "multiple times", "already complained", "every time"]
ANGRY = ["worst", "pathetic", "disgusting", "fraud", "cheat", "useless", "!!!", "ridiculous", "horrible", "scam"]
CARD_RE = re.compile(r"\b(?:\d[ -]?){12,19}\b")
AMOUNT_RE = re.compile(r"(?:₹|rs\.?|inr)\s?([\d,]+)", re.I)
MASKED = "XXXX-XXXX-XXXX-"
ORDER_RE = re.compile(r"\b(?:ORD|OD|#)[-\s]?\d{4,}\b", re.I)

ISSUE_INPUT_MAP = {
    "Delayed delivery": "delayed_delivery",
    "Product issue": "product_issue",
    "Payment problem": "payment_problem",
    "Service quality": "service_quality",
    "Not sure": "unclear",
}
LABEL = {
    "delayed_delivery": "Delayed delivery",
    "product_issue": "Product issue",
    "payment_problem": "Payment problem",
    "service_quality": "Service quality",
    "unclear": "Unclear",
}


def _has(text: str, words) -> list[str]:
    """Keyword hits that start on a word boundary ('fir' must not match 'first', 'sue' not 'issue')."""
    return [w for w in words if re.search(r"(?<![a-z])" + re.escape(w) + (r"\b" if len(w) <= 4 else ""), text)]


class DemoEngine:
    name = "demo"
    label = "Offline demo engine (rule-based)"

    def ping(self):
        return True

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay

    def run_stage(self, stage: str, prompt_text: str, schema: dict, context: dict):
        t0 = time.time()
        fn = {"classify": self._classify, "prioritise": self._prioritise, "respond": self._respond}[stage]
        data = fn(context)
        if self.delay:
            time.sleep(self.delay)
        meta = {
            "engine": self.label,
            "latency_ms": int((time.time() - t0) * 1000),
            "input_tokens": len(prompt_text) // 4,
            "output_tokens": len(json.dumps(data)) // 4,
        }
        return data, meta

    # ---------------- stage 1 ----------------
    def _classify(self, ctx):
        c = ctx["complaint"]
        t = c["text"].lower()
        scores = {k: len(_has(t, v)) for k, v in KW.items()}
        if _has(t, SAFETY):
            scores["product_issue"] += 3
        hint = ISSUE_INPUT_MAP.get(c["issue_type_input"], "unclear")
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        best, best_score = ranked[0]
        second, second_score = ranked[1]
        words = len(t.split())
        has_order = bool(c.get("order_id")) or bool(ORDER_RE.search(c["text"]))

        if best_score == 0 or (words < 18 and best_score <= 1 and not has_order):
            category, clarity, confidence = "unclear", "unclear", 0.35
        else:
            category = best
            # tie -> prefer the customer's hint
            if second_score == best_score and hint in (best, second):
                category = hint
            margin = best_score - second_score
            confidence = round(min(0.97, 0.62 + 0.08 * best_score + 0.05 * margin), 2)
            clarity = "clear" if has_order and words >= 15 else "partially_clear"

        secondary = second if (category != "unclear" and second_score >= 2 and second != category) else "none"
        reclassified = category != "unclear" and hint not in ("unclear", category)
        missing = []
        if not has_order:
            missing.append("Order ID")
        if category == "unclear":
            missing += ["What exactly is not working", "Which product or service this is about"]
        if category == "payment_problem" and not AMOUNT_RE.search(c["text"]):
            missing.append("Amount and transaction reference")

        sentiment = "angry" if (_has(t, ANGRY) or _has(t, LEGAL)) else "frustrated" if (
            _has(t, REPEAT) or scores["service_quality"]) else "neutral"

        facts = []
        if (m := AMOUNT_RE.search(c["text"])):
            facts.append(f"Amount mentioned: ₹{m.group(1)}")
        if (m := ORDER_RE.search(c["text"])) or c.get("order_id"):
            facts.append(f"Order reference: {c.get('order_id') or m.group(0)}")
        for kw in (_has(t, SAFETY) + _has(t, LEGAL) + _has(t, ESSENTIAL) + _has(t, REPEAT))[:3]:
            facts.append(f"Customer mentions '{kw}'")
        if MASKED in c["text"]:
            facts.append("Card number was redacted at intake")
        facts.append(f"Incident date: {c['incident_date']}")

        sub = {
            "delayed_delivery": "Order not delivered by promised date",
            "product_issue": "Product safety hazard" if _has(t, SAFETY) else "Defective / damaged product",
            "payment_problem": "Duplicate debit" if _has(t, ["twice", "double"]) else "Refund / payment discrepancy",
            "service_quality": "Poor support experience",
            "unclear": "Insufficient detail to identify the issue",
        }[category]
        first = c["text"].strip().split(".")[0][:140]
        return {
            "category": category,
            "secondary_category": secondary,
            "sub_issue": sub,
            "reclassified": reclassified,
            "reclassification_reason": (
                f"Customer selected '{c['issue_type_input']}' but the text describes a {LABEL[category].lower()}."
                if reclassified else ""
            ),
            "sentiment": sentiment,
            "clarity": clarity,
            "confidence": confidence,
            "key_facts": facts,
            "missing_information": missing,
            "summary": f"{LABEL[category]}: {first}",
        }

    # ---------------- stage 2 ----------------
    def _prioritise(self, ctx):
        c, cl = ctx["complaint"], ctx["classification"]
        t = c["text"].lower()
        flags, reasons = [], []
        level = {"P1_critical": 1, "P2_high": 2, "P3_medium": 3, "P4_low": 4}
        p = 3
        team = {"delayed_delivery": "logistics", "product_issue": "quality_and_safety",
                "payment_problem": "finance", "service_quality": "customer_experience",
                "unclear": "none"}[cl["category"]]

        if s := _has(t, SAFETY):
            p = 1; flags.append("SAFETY_HAZARD"); reasons.append(f"safety signal ('{s[0]}')")
            team = "quality_and_safety"
        if l := _has(t, LEGAL):
            p = 1; flags.append("LEGAL_THREAT"); reasons.append(f"legal threat ('{l[0]}')")
            if team == "none":
                team = "legal"
        if cl["category"] == "payment_problem":
            p = min(p, 2); flags.append("FINANCIAL_IMPACT"); reasons.append("money involved")
            if _has(t, ["twice", "double"]):
                p = 1; reasons.append("duplicate debit")
        if e := _has(t, ESSENTIAL):
            p = min(p, 2); flags.append("ESSENTIAL_ITEM"); reasons.append(f"essential item ('{e[0]}')")
        if _has(t, REPEAT):
            p = min(p, 2); flags.append("REPEAT_COMPLAINT"); reasons.append("repeat complaint")
        if c["urgency_input"] == "Critical":
            p = min(p, 2); reasons.append("customer marked Critical")
        if cl["category"] == "unclear" and set(flags) <= {"REPEAT_COMPLAINT"}:
            p = 4 if not flags else 3
            reasons.append("unclear complaint - clarify first" + (" (repeat contact, so P3 not P4)" if flags else ""))
        if MASKED in c["text"]:
            flags.append("PII_IN_TEXT")
        if c["customer_category"] == "VIP" and p > 1:
            p -= 1; flags.append("VIP_CUSTOMER"); reasons.append("VIP tier raises one level")

        prio = {1: "P1_critical", 2: "P2_high", 3: "P3_medium", 4: "P4_low"}[p]
        sel = {"Low": 4, "Medium": 3, "High": 2, "Critical": 1}.get(c["urgency_input"], 3)
        override = "raised" if p < sel else "lowered" if p > sel else "none"
        score = {1: 92, 2: 74, 3: 50, 4: 22}[p] + min(6, len(flags) * 2)
        return {
            "priority": prio,
            "priority_score": min(100, score),
            "sla_hours": P.SLA_BY_PRIORITY[prio],
            "escalation_required": p == 1,
            "escalation_team": team if p <= 2 or team != "none" else "none",
            "risk_flags": flags,
            "urgency_override": override,
            "rationale": ("; ".join(reasons) or "standard handling") + f", so {prio.replace('_', ' ')}.",
        }

    # ---------------- stage 3 ----------------
    def _respond(self, ctx):
        c, cl, pr = ctx["complaint"], ctx["classification"], ctx["priority"]
        first = c["customer_name"].split()[0]
        sla = pr["sla_hours"]
        order = c.get("order_id") or "your order"
        cat = cl["category"]
        team = "Team " + P.COMPANY

        if cat == "unclear":
            qs = [
                "Which order or product is this about? (Order ID helps us find it instantly)",
                "What exactly is not working, and since when?",
                "Who have you already spoken to, so we don't make you repeat yourself?",
            ]
            body = (
                f"Hi {first},\n\nI'm sorry you've had to reach out again - that's frustrating, and we want to "
                f"fix it properly rather than guess. Could you help us with three quick details?\n\n"
                + "\n".join(f"{i+1}. {q}" for i, q in enumerate(qs))
                + f"\n\nAs soon as you reply, your case will be assigned to a specialist and you'll hear back "
                  f"within {min(sla, 24)} hours.\n\nWarm regards,\n{team}"
            )
            return {
                "subject": "We want to help - a few quick details please",
                "response_draft": body, "tone": "clarifying", "requires_clarification": True,
                "clarifying_questions": qs,
                "action_items": [
                    {"owner": "customer_experience", "task": "Send clarification request and set follow-up reminder", "due_in_hours": 2},
                    {"owner": "customer_experience", "task": "Search CRM by customer email for recent orders/tickets", "due_in_hours": 4},
                ],
                "compensation_suggestion": "none",
                "internal_note": "Low-information complaint. Do not commit to any fix until the customer replies.",
            }

        lines = {
            "delayed_delivery": (
                f"I'm really sorry that {order} hasn't reached you yet - especially when you were counting on it.",
                f"Our logistics team is checking the exact shipment status with the courier right now. "
                f"We'll share a confirmed delivery date within {sla} hours, and if the shipment is lost we'll "
                f"dispatch a replacement on priority.",
            ),
            "product_issue": (
                f"I'm sorry the product from {order} isn't working as it should."
                if "SAFETY_HAZARD" not in pr["risk_flags"] else
                f"Thank you for telling us immediately - your safety matters far more than the product. "
                f"Please stop using it and keep it unplugged and away from anything flammable.",
                f"Our quality team will arrange a pickup and a replacement or full refund - whichever you prefer. "
                f"A specialist will call you within {sla} hours to confirm the next step.",
            ),
            "payment_problem": (
                "I'm sorry about the payment trouble - seeing money leave your account incorrectly is stressful.",
                f"Our finance team is verifying the transaction with the payment gateway now. If a duplicate or "
                f"excess debit is confirmed, the extra amount will be reversed to the original payment method, and "
                f"we'll confirm the reference number within {sla} hours.",
            ),
            "service_quality": (
                "I'm sorry about the experience you had with our support team - that is not the standard we hold ourselves to.",
                f"I've shared your feedback with the customer experience lead, who will review the interaction. "
                f"A senior agent will contact you within {sla} hours to resolve your original issue end-to-end.",
            ),
        }[cat]
        tone = "urgent_and_apologetic" if pr["priority"] == "P1_critical" else "apologetic"
        body = f"Hi {first},\n\n{lines[0]}\n\n{lines[1]}\n\n"
        if "PII_IN_TEXT" in pr["risk_flags"]:
            body += "For your security, please don't share full card numbers or OTPs over email - we never need them.\n\n"
        body += f"Your complaint reference is {c['id']}.\n\nWarm regards,\n{team}"
        actions = {
            "delayed_delivery": [("logistics", "Get live shipment status from courier and confirm ETA"),
                                 ("logistics", "If lost/RTO: create priority re-dispatch")],
            "product_issue": [("quality_and_safety", "Schedule reverse pickup and inspect unit"),
                              ("warehouse", "Reserve replacement unit")],
            "payment_problem": [("finance", "Reconcile transaction with payment gateway"),
                                ("finance", "Initiate reversal of duplicate debit if confirmed")],
            "service_quality": [("customer_experience", "Pull call recording and review agent interaction"),
                                ("customer_experience", "Senior agent callback to resolve original issue")],
        }[cat]
        items = [{"owner": o, "task": tk, "due_in_hours": max(1, sla // (2 - i))} for i, (o, tk) in enumerate(actions)]
        if "SAFETY_HAZARD" in pr["risk_flags"]:
            items.insert(0, {"owner": "quality_and_safety", "task": "Log safety incident and check batch for other reports", "due_in_hours": 2})
        if "LEGAL_THREAT" in pr["risk_flags"]:
            items.append({"owner": "legal", "task": "Review case before response is sent", "due_in_hours": 2})
        comp = {
            "P1_critical": "Goodwill credit / fee waiver - needs supervisor approval",
            "P2_high": "Free shipping voucher on next order",
        }.get(pr["priority"], "none")
        return {
            "subject": f"Re: Your complaint {c['id']} - {LABEL[cat]}",
            "response_draft": body, "tone": tone, "requires_clarification": False,
            "clarifying_questions": [], "action_items": items,
            "compensation_suggestion": comp,
            "internal_note": "Verify " + ", ".join(cl["missing_information"] or ["order details"]) + " before approving.",
        }


def get_engine(force: str | None = None):
    mode = (force or os.getenv("ENGINE", "auto")).lower()
    if mode == "demo":
        return DemoEngine(delay=float(os.getenv("DEMO_DELAY", "0.9")))
    if mode in ("auto", "claude"):
        has_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
        if has_key or mode == "claude":
            try:
                return ClaudeEngine()
            except Exception as e:  # pragma: no cover
                print(f"[engine] Claude unavailable ({e}); falling back to demo engine")
    return DemoEngine(delay=float(os.getenv("DEMO_DELAY", "0.9")))
