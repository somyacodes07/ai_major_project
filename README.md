# ResolveAI - AI complaint resolution workflow

Case Study 50 (AI and Prompt Engineering). A complaint comes in. Three chained prompts **classify** it, set its **priority** and **draft a reply with action items**. Ten code checks validate the output. **Nothing reaches the customer until an agent approves it.**

![Workflow](docs/workflow.svg)

## Run it (2 minutes)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.app:app --port 8000
```

Open http://localhost:8000 (dashboard) and http://localhost:8000/portal (customer portal). It works offline out of the box with the demo AI. The automation engine starts with the server.

### Automation (runs by itself)

The **Automation** tab shows 9 rules that run every 5 seconds without anyone clicking:

| Rule | When | Then |
|---|---|---|
| Process new complaints | A complaint arrives from the portal, the `inbox/` folder or `POST /api/intake` | Run the 3 AI prompts and safety checks |
| Send a receipt | The AI finishes | Email the reference number and reply deadline |
| Alert on critical | P1 Critical | Post to Slack/Discord, assign a supervisor |
| Send approved replies | An agent approves | Email the reply, create tasks |
| Chase silent customers | No answer for N minutes | Send a reminder, then close the case |
| Re-read customer replies | The customer answers (subject has CMP-xxxx) | Add it to the complaint, rerun the AI |
| Escalate missed deadlines | A deadline passes | Supervisor and alert |
| Ask for feedback | Resolved | Send a survey |
| Daily report | 18:00 | `reports/digest-DATE.md` and a summary alert |

- **Real email:** set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` (for Gmail, `smtp.gmail.com`, 587 and an [app password](https://myaccount.google.com/apppasswords)). Without them, emails go to the outbox.
- **Real alerts:** paste a Slack or Discord incoming-webhook URL in the Automation tab.
- **Email inbox:** drop `.eml` or `.txt` files into `inbox/`. Read files move to `inbox/processed/`.
- **Webhook:** `curl -X POST localhost:8000/api/intake -H 'Content-Type: application/json' -d '{"customer_email":"a@b.com","text":"My parcel is 5 days late"}'`
- **Demo buttons** in the Automation tab drop an email, simulate a customer answer, move the clock forward so deadlines fall due, and write the report now.

### Use a real AI (free options)

Click **Change AI** in the top bar, pick a provider, paste a key, then press **Test and use**.

| Provider | Cost | Get a key | Default model |
|---|---|---|---|
| Google Gemini | Free tier | https://aistudio.google.com/apikey | `gemini-2.5-flash` |
| Groq | Free tier | https://console.groq.com/keys | `llama-3.3-70b-versatile` |
| OpenRouter | Free models (`:free`) | https://openrouter.ai/keys | `meta-llama/llama-3.3-70b-instruct:free` |
| Ollama | Free, runs on your laptop | https://ollama.com/download, then `ollama pull llama3.1` | `llama3.1` |
| Anthropic Claude | Paid, best quality | https://console.anthropic.com | `claude-opus-5-5` |
| Other | Any OpenAI-compatible `/v1` server (LM Studio, Together, Mistral...) | | |

Model names change often. If the default is rejected, type the provider's current model name in the **Model** box.

How keys are handled: the key is tested with one tiny call, then held **in server memory for that browser only**. It is never written to the database, logs or URL. "Remember the key in this browser" stores it in your own browser's localStorage. Leave it unticked on shared computers.

You can also set a server-wide Claude key: `export ANTHROPIC_API_KEY=...` before starting.

## Deliverables

| # | Required | Where |
|---|---|---|
| 1 | Functional complaint management workflow | `backend/`, `frontend/` (run above) |
| 2 | Three prompts and generated responses | `backend/prompts.py`, `docs/prompts_and_responses.md` |
| 3 | Five complaint samples and resolution records | `backend/samples.py`, `docs/resolution_records.md` |
| 4 | Five test cases and verification | `tests/`, `docs/test_results.md` (`pytest -q`: 25 passed) |
| 5 | Workflow diagram and automation evidence | `docs/workflow.svg`, Automation tab and its log, `backend/automation.py`, `tests/test_automation.py`, `reports/`, `docs/screenshots/07-09` |
| 6 | Final PDF report and demo video | `docs/ResolveAI_Final_Report.pdf` (rebuild: `python -m scripts.build_report`), video script `docs/demo_script.md` |

Regenerate the docs with whatever AI is configured:

```bash
python -m scripts.generate_records   # records + prompts/responses
python -m scripts.run_live_eval      # 5 test cases -> docs/test_results.md
```

## How it works

1. **Intake.** Form with complaint text, customer tier, issue type, date, urgency, order ID and channel. Card numbers are masked before storage, so the AI never sees them.
2. **Prompt 1, Classify.** Category, sub-issue, sentiment, clarity, confidence, missing info. Re-sorts the complaint when the customer picked the wrong issue type.
3. **Prompt 2, Prioritise.** P1-P4 from an explicit priority matrix (SLA 4/12/48/72 h), tier and urgency adjustments, risk flags, escalation team, and a rationale.
4. **Prompt 3, Draft.** Reply email, action items with owners and due times, clarifying questions if unclear, goodwill suggestion for the agent.
5. **Safety checks (code, no AI).** Safety/legal complaints can't end below P1, SLA matches priority, card numbers masked, no money promises, unclear complaints must ask questions, and more.
6. **Agent approval.** Edit, approve, or "Redraft" with feedback (re-runs prompt 3 only). Approval sends the reply to the outbox, creates tasks, and records who approved it.
7. **Automation.** A background engine takes complaints in from the portal, email inbox and webhook, runs the AI on them, and sends receipts, reminders and surveys. It also alerts on critical cases, escalates missed deadlines and writes a daily report. Every step is logged.

## Project layout

```
backend/   prompts.py  engines.py  providers.py  guardrails.py  workflow.py  automation.py  db.py  app.py  samples.py
frontend/  index.html  portal.html  style.css  app.js  workflow.svg
tests/     test_workflow.py  test_providers.py  test_automation.py
scripts/   generate_records.py  run_live_eval.py
docs/      report.html  demo_script.md  *.md  screenshots/
```
