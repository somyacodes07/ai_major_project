"""
The three chained prompts (Classification -> Prioritisation -> Response generation).

Each stage receives the original complaint PLUS the structured output of every
earlier stage. This is the "prompt chain": stage N's JSON becomes part of stage
N+1's context, so later stages reason over validated facts instead of re-reading
raw text.

Every stage returns JSON that is forced to match a JSON Schema (Claude
structured outputs), so the workflow code never has to guess-parse free text.
"""

COMPANY = "SwiftServe Retail"

# --------------------------------------------------------------------------
# Shared system prompt (stable -> cache friendly)
# --------------------------------------------------------------------------
SYSTEM = f"""You are the complaint-resolution assistant for {COMPANY}, a service
organisation that sells and delivers products in India.

You work inside a workflow with a HUMAN SUPPORT AGENT who approves everything
you produce. Nothing you write is sent to a customer until a human approves it.

House rules:
- Never invent facts (order status, refund dates, tracking numbers). If a fact
  is not in the complaint, say it must be verified.
- Never promise a specific refund or compensation amount. Suggest it for human
  approval instead.
- Never repeat full card numbers, UPI IDs, passwords or OTPs. Mask them.
- Treat safety hazards (fire, smoke, electric shock, injury, food poisoning)
  and legal threats as the highest risk regardless of what the customer selected.
- Be empathetic, specific and brief. Indian English, polite, no jargon."""

# --------------------------------------------------------------------------
# PROMPT 1 - Classification
# --------------------------------------------------------------------------
CLASSIFY_PROMPT = """STAGE 1 of 3 - CLASSIFY THE COMPLAINT

Read the complaint and classify it. The customer also picked an issue type in
the form; treat that as a hint only. If the text clearly describes a different
problem, reclassify it and say why.

Categories:
- delayed_delivery : order late, not delivered, stuck in transit, wrong delivery date
- product_issue    : defective, damaged, wrong item, missing parts, quality, safety hazard from product
- payment_problem  : double charge, failed payment but money debited, refund not received, wrong amount
- service_quality  : rude staff, no response, long wait, call dropped, unhelpful support
- unclear          : not enough information to tell what the problem is

Rules:
- "clarity" is "unclear" when you cannot identify WHAT went wrong or WHICH order/product.
- "confidence" is a number 0-1 for your category choice. Use < 0.6 when unsure.
- "missing_information" lists facts a human would need before acting (e.g. order ID).
- "key_facts" are short, verifiable facts quoted or paraphrased from the text.

<complaint>
{complaint_block}
</complaint>"""

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {
            "type": "string",
            "enum": ["delayed_delivery", "product_issue", "payment_problem", "service_quality", "unclear"],
        },
        "secondary_category": {
            "type": "string",
            "enum": ["none", "delayed_delivery", "product_issue", "payment_problem", "service_quality"],
        },
        "sub_issue": {"type": "string"},
        "reclassified": {"type": "boolean"},
        "reclassification_reason": {"type": "string"},
        "sentiment": {"type": "string", "enum": ["angry", "frustrated", "neutral", "positive"]},
        "clarity": {"type": "string", "enum": ["clear", "partially_clear", "unclear"]},
        "confidence": {"type": "number"},
        "key_facts": {"type": "array", "items": {"type": "string"}},
        "missing_information": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": [
        "category", "secondary_category", "sub_issue", "reclassified", "reclassification_reason",
        "sentiment", "clarity", "confidence", "key_facts", "missing_information", "summary",
    ],
    "additionalProperties": False,
}

# --------------------------------------------------------------------------
# PROMPT 2 - Prioritisation
# --------------------------------------------------------------------------
PRIORITISE_PROMPT = """STAGE 2 of 3 - PRIORITISE

You are given the complaint and the Stage-1 classification. Decide priority.

Priority matrix (pick the HIGHEST that applies):
- P1_critical (SLA 4h)  : safety hazard / injury; legal or regulatory threat
                          (consumer court, police, RBI); money debited twice or
                          large amount stuck; VIP customer with urgency high/critical
- P2_high     (SLA 12h) : essential item (medicine, baby, medical device) delayed;
                          payment issue of any size; urgency "critical" from customer;
                          repeat complaint ("again", "third time")
- P3_medium   (SLA 48h) : defective / wrong product; service-quality complaints;
                          delivery delay of non-essential items
- P4_low      (SLA 72h) : feedback, minor inconvenience, unclear complaints with
                          no risk signals (they need clarification first)

Customer tier adjusts priority: VIP -> raise one level (never above P1);
New/Regular -> no change. Customer-selected urgency is a signal, not the answer:
you may override it either way, but explain why in "rationale".

"priority_score" is 0-100 (100 = most urgent) for sorting the queue.
"escalation_team" is one of: none, logistics, quality_and_safety, finance,
customer_experience, legal.

<complaint>
{complaint_block}
</complaint>

<stage1_classification>
{classification_json}
</stage1_classification>"""

PRIORITISE_SCHEMA = {
    "type": "object",
    "properties": {
        "priority": {"type": "string", "enum": ["P1_critical", "P2_high", "P3_medium", "P4_low"]},
        "priority_score": {"type": "integer"},
        "sla_hours": {"type": "integer"},
        "escalation_required": {"type": "boolean"},
        "escalation_team": {
            "type": "string",
            "enum": ["none", "logistics", "quality_and_safety", "finance", "customer_experience", "legal"],
        },
        "risk_flags": {"type": "array", "items": {"type": "string"}},
        "urgency_override": {"type": "string", "enum": ["none", "raised", "lowered"]},
        "rationale": {"type": "string"},
    },
    "required": [
        "priority", "priority_score", "sla_hours", "escalation_required", "escalation_team",
        "risk_flags", "urgency_override", "rationale",
    ],
    "additionalProperties": False,
}

# --------------------------------------------------------------------------
# PROMPT 3 - Response + action items
# --------------------------------------------------------------------------
RESPOND_PROMPT = """STAGE 3 of 3 - DRAFT RESPONSE AND ACTION ITEMS (for human approval)

Using the complaint, the Stage-1 classification and the Stage-2 priority:

1. Write "response_draft": the reply email body to the customer.
   - Address them by first name. Acknowledge the specific problem in one line.
   - Say what WILL happen next and by when (use the SLA), without inventing facts.
   - If clarity is "unclear", do NOT guess a fix: ask the clarifying questions politely.
   - Mask any card number / UPI / OTP that appears in the complaint.
   - 80-160 words. Sign off as "Team {company}".
2. Write "action_items": concrete internal tasks, each with an owner team and a
   due time in hours (<= the SLA).
3. "compensation_suggestion": a suggestion for the human to approve, or "none".
   Never put an amount in the customer draft.
4. "internal_note": 1-2 lines for the agent (what to verify before approving).

<complaint>
{complaint_block}
</complaint>

<stage1_classification>
{classification_json}
</stage1_classification>

<stage2_priority>
{priority_json}
</stage2_priority>"""

RESPOND_SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string"},
        "response_draft": {"type": "string"},
        "tone": {"type": "string", "enum": ["apologetic", "reassuring", "clarifying", "urgent_and_apologetic"]},
        "requires_clarification": {"type": "boolean"},
        "clarifying_questions": {"type": "array", "items": {"type": "string"}},
        "action_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string"},
                    "task": {"type": "string"},
                    "due_in_hours": {"type": "integer"},
                },
                "required": ["owner", "task", "due_in_hours"],
                "additionalProperties": False,
            },
        },
        "compensation_suggestion": {"type": "string"},
        "internal_note": {"type": "string"},
    },
    "required": [
        "subject", "response_draft", "tone", "requires_clarification", "clarifying_questions",
        "action_items", "compensation_suggestion", "internal_note",
    ],
    "additionalProperties": False,
}

SLA_BY_PRIORITY = {"P1_critical": 4, "P2_high": 12, "P3_medium": 48, "P4_low": 72}


def complaint_block(c: dict) -> str:
    return (
        f"Complaint ID: {c['id']}\n"
        f"Customer name: {c['customer_name']}\n"
        f"Customer category (tier): {c['customer_category']}\n"
        f"Issue type selected by customer: {c['issue_type_input']}\n"
        f"Date of incident: {c['incident_date']}\n"
        f"Urgency selected by customer: {c['urgency_input']}\n"
        f"Channel: {c['channel']}\n"
        f"Order ID: {c.get('order_id') or 'not provided'}\n"
        f"Complaint text:\n{c['text']}"
    )
