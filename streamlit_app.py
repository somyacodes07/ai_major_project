"""Streamlit frontend for ResolveAI - AI complaint resolution workflow."""

from __future__ import annotations

import os
from datetime import date

import streamlit as st

from backend import db
from backend.engines import DemoEngine
from backend.providers import PROVIDERS, build_engine
from backend.samples import SAMPLES
from backend.workflow import TransitionError, create_complaint, decide, run_pipeline_sync

st.set_page_config(
    page_title="ResolveAI - AI Complaint Resolution",
    page_icon="🛡️",
    layout="wide",
)


def _list_cases() -> list[dict]:
    """Fetch all complaints ordered newest-first."""
    rows = db.query("SELECT * FROM complaints ORDER BY created_at DESC")
    return [db.row_to_complaint(r) for r in rows]


def _get_engine():
    """Return the active AI engine from session state, defaulting to DemoEngine."""
    provider = st.session_state.get("provider", "demo")
    api_key = st.session_state.get("api_key", "")
    model = st.session_state.get("model", "")
    if provider == "demo":
        return DemoEngine()
    try:
        return build_engine(provider, api_key=api_key, model=model)
    except Exception as exc:
        st.sidebar.warning(f"Falling back to Demo AI: {exc}")
        return DemoEngine()


def _status_badge(status: str) -> str:
    colors = {
        "NEW": "🆕 NEW",
        "AI_PROCESSING": "⚙️ AI_PROCESSING",
        "AWAITING_APPROVAL": "⏳ AWAITING_APPROVAL",
        "IN_PROGRESS": "🔧 IN_PROGRESS",
        "NEEDS_INFO": "❓ NEEDS_INFO",
        "RESOLVED": "✅ RESOLVED",
    }
    return colors.get(status, status)


st.title("ResolveAI — AI Complaint Resolution Workflow")
st.caption(
    "Three chained prompts classify, prioritise, and draft a reply. "
    "Ten deterministic guardrails validate the output. Nothing reaches the customer until an agent approves it."
)

# Sidebar: AI Provider configuration
with st.sidebar:
    st.header("AI Engine")
    provider_options = ["demo"] + [k for k in PROVIDERS.keys() if k != "ollama"]
    provider_labels = {"demo": "Demo AI (offline, deterministic)"}
    provider_labels.update({k: v["label"] for k, v in PROVIDERS.items()})

    selected = st.selectbox(
        "Provider",
        options=provider_options,
        format_func=lambda k: provider_labels.get(k, k),
        key="provider",
    )
    if selected != "demo":
        info = PROVIDERS[selected]
        st.caption(info.get("note", ""))
        st.text_input("API Key", type="password", key="api_key")
        st.text_input("Model (optional)", value=info.get("model", ""), key="model")

    st.divider()
    cases = _list_cases()
    st.metric("Total Complaints", len(cases))
    awaiting = sum(1 for c in cases if c["status"] == "AWAITING_APPROVAL")
    st.metric("Awaiting Approval", awaiting)

tab_submit, tab_queue, tab_outbox, tab_docs = st.tabs(
    ["1. Submit Complaint", "2. Approval Queue & Cases", "3. Outbox & Audit Log", "4. Workflow"]
)

# ------------------------------------------------------------------
# Tab 1: Submit Complaint
# ------------------------------------------------------------------
with tab_submit:
    st.subheader("Intake Form")
    sample_cols = st.columns(len(SAMPLES))
    for idx, sample in enumerate(SAMPLES):
        if sample_cols[idx].button(f"Load: {sample['title']}", use_container_width=True):
            st.session_state["form_prefill"] = sample

    prefill = st.session_state.get("form_prefill", {})

    with st.form("intake_form"):
        c1, c2, c3 = st.columns(3)
        customer_name = c1.text_input("Customer Name", value=prefill.get("customer_name", "Ananya Sharma"))
        customer_email = c2.text_input("Customer Email", value=prefill.get("customer_email", "ananya@example.com"))
        tier_opts = ["New", "Regular", "Premium", "VIP"]
        default_tier = prefill.get("customer_category", "Regular")
        customer_category = c3.selectbox(
            "Customer Tier",
            tier_opts,
            index=tier_opts.index(default_tier) if default_tier in tier_opts else 1,
        )

        c4, c5, c6 = st.columns(3)
        issue_type_options = [
            "Delayed delivery",
            "Product issue",
            "Payment problem",
            "Service quality",
            "Not sure",
        ]
        default_issue = prefill.get("issue_type_input", "Delayed delivery")
        issue_idx = issue_type_options.index(default_issue) if default_issue in issue_type_options else 0
        issue_type_input = c4.selectbox("Issue Type", issue_type_options, index=issue_idx)

        urgency_options = ["Low", "Medium", "High", "Critical"]
        default_urg = prefill.get("urgency_input", "High")
        urg_idx = urgency_options.index(default_urg) if default_urg in urgency_options else 2
        urgency_input = c5.selectbox("Urgency", urgency_options, index=urg_idx)

        order_id = c6.text_input("Order ID", value=prefill.get("order_id", "ORD-482913"))

        c7, c8 = st.columns(2)
        channel = c7.selectbox("Channel", ["Web form", "Email", "Chat", "Phone"])
        incident_date = c8.text_input("Incident Date", value=prefill.get("incident_date", str(date.today())))

        text = st.text_area(
            "Complaint Text (card numbers are automatically masked before storage)",
            value=prefill.get(
                "text",
                "My order ORD-482913 was supposed to arrive 5 days ago and still shows in transit.",
            ),
            height=130,
        )

        submitted = st.form_submit_button("Submit & Run 3-Stage AI Pipeline", type="primary")

    if submitted:
        if not text.strip():
            st.error("Please enter complaint text.")
        else:
            complaint = create_complaint(
                {
                    "customer_name": customer_name,
                    "customer_email": customer_email,
                    "customer_category": customer_category,
                    "issue_type_input": issue_type_input,
                    "incident_date": incident_date,
                    "urgency_input": urgency_input,
                    "channel": channel,
                    "order_id": order_id,
                    "text": text,
                },
                source="portal",
            )
            engine = _get_engine()
            with st.spinner(f"Running 3-stage prompt chain + 10 guardrails ({engine.label})..."):
                result = run_pipeline_sync(complaint["id"], engine)
            updated = (result or {}).get("complaint") or db.get(complaint["id"])
            st.success(f"Complaint **{updated['id']}** processed -> {_status_badge(updated['status'])}")

            col_a, col_b, col_c = st.columns(3)
            cls = updated.get("classification") or {}
            pri = updated.get("prioritisation") or {}
            val = (updated.get("validation") or {}).get("summary", {})
            col_a.metric("Category", cls.get("category", "-"))
            col_b.metric("Priority / SLA", f"{pri.get('priority', '-')} ({pri.get('sla_hours', '-')}h)")
            col_c.metric(
                "Guardrails",
                f"{val.get('pass', 0)} pass / {val.get('warn', 0)} warn / {val.get('fail', 0)} fail",
            )

# ------------------------------------------------------------------
# Tab 2: Approval Queue & Cases
# ------------------------------------------------------------------
with tab_queue:
    st.subheader("Approval Queue & Case Review")
    cases = _list_cases()
    if not cases:
        st.info("No complaints yet. Submit one in the first tab.")
    else:
        statuses = ["All"] + sorted({c["status"] for c in cases})
        status_filter = st.selectbox("Filter by status", statuses)
        filtered = cases if status_filter == "All" else [c for c in cases if c["status"] == status_filter]

        case_ids = [c["id"] for c in filtered]
        if not case_ids:
            st.info("No matching complaints.")
        else:
            selected_id = st.selectbox(
                "Select Case",
                case_ids,
                format_func=lambda cid: next(
                    f"{c['id']} | {_status_badge(c['status'])} | {c['customer_name']} ({c.get('priority') or 'unscored'})"
                    for c in filtered
                    if c["id"] == cid
                ),
            )
            case = db.get(selected_id)

            left, right = st.columns([1, 1])
            with left:
                st.markdown(f"**Customer:** {case['customer_name']} ({case['customer_category']}) — `{case['customer_email']}`")
                st.markdown(f"**Status:** {_status_badge(case['status'])} | **Engine:** `{case.get('engine') or '-'}`")
                st.markdown(f"**Complaint Text:**\n> {case['text']}")

                with st.expander("Stage 1: Classification", expanded=True):
                    st.json(case.get("classification") or {})
                with st.expander("Stage 2: Prioritisation", expanded=True):
                    st.json(case.get("prioritisation") or {})
                with st.expander("Guardrails Report"):
                    st.json(case.get("validation") or {})

            with right:
                resp = case.get("response") or {}
                drafts = db.query(
                    "SELECT * FROM drafts WHERE complaint_id=? ORDER BY version DESC LIMIT 1",
                    (case["id"],),
                )
                draft_body = drafts[0]["body"] if drafts else resp.get("response_draft", "")
                st.markdown(f"**Subject:** `{resp.get('subject', '(none)')}`")
                edited_body = st.text_area("Draft Reply (editable before approval)", value=draft_body, height=220, key=f"draft_{case['id']}")

                reviewer = st.text_input("Reviewer Name", value="Agent", key=f"rev_{case['id']}")
                note = st.text_input("Note / Redraft Feedback", value="", key=f"note_{case['id']}")

                b1, b2, b3, b4 = st.columns(4)
                if b1.button("Approve & Send", type="primary", disabled=case["status"] != "AWAITING_APPROVAL"):
                    try:
                        decide(case["id"], "approve", reviewer=reviewer, body=edited_body, note=note)
                        st.success("Approved and sent to outbox!")
                        st.rerun()
                    except TransitionError as exc:
                        st.error(str(exc))

                if b2.button("Redraft (AI)", disabled=case["status"] != "AWAITING_APPROVAL"):
                    try:
                        decide(case["id"], "regenerate", reviewer=reviewer, note=note or "Improve clarity and tone")
                        run_pipeline_sync(case["id"], _get_engine(), feedback=note or "Improve clarity and tone")
                        st.success("Redrafted!")
                        st.rerun()
                    except TransitionError as exc:
                        st.error(str(exc))

                if b3.button("Resolve", disabled=case["status"] not in {"IN_PROGRESS", "NEEDS_INFO"}):
                    try:
                        decide(case["id"], "resolve", reviewer=reviewer, note=note)
                        st.success("Case resolved!")
                        st.rerun()
                    except TransitionError as exc:
                        st.error(str(exc))

                if b4.button("Reopen", disabled=case["status"] != "RESOLVED"):
                    try:
                        decide(case["id"], "reopen", reviewer=reviewer, note=note)
                        st.success("Case reopened!")
                        st.rerun()
                    except TransitionError as exc:
                        st.error(str(exc))

# ------------------------------------------------------------------
# Tab 3: Outbox & Audit Log
# ------------------------------------------------------------------
with tab_outbox:
    st.subheader("Outbox (Approved & Automated Emails)")
    outbox_rows = db.query("SELECT id, complaint_id, ts, channel, recipient, subject, kind, delivery FROM outbox ORDER BY id DESC LIMIT 50")
    st.dataframe(outbox_rows, use_container_width=True)

    st.subheader("Recent Audit Events")
    event_rows = db.query("SELECT id, complaint_id, ts, actor, type, message FROM events ORDER BY id DESC LIMIT 50")
    st.dataframe(event_rows, use_container_width=True)

# ------------------------------------------------------------------
# Tab 4: Workflow Diagram
# ------------------------------------------------------------------
with tab_docs:
    st.subheader("ResolveAI Workflow Architecture")
    svg_path = os.path.join(os.path.dirname(__file__), "docs", "workflow.svg")
    if os.path.exists(svg_path):
        st.image(svg_path, use_container_width=True)
    st.markdown(
        """
        - **FastAPI Dashboard & Portal:** Run locally via `uvicorn backend.app:app --port 8000`
        - **Streamlit Cloud App:** Powered by `streamlit_app.py` using the same `backend/` workflow, guardrails, and SQLite persistence.
        """
    )
