# ResolveAI in two minutes

## The problem

A company gets complaints about late deliveries, broken products, payment problems and bad service. Reading, sorting and answering each one by hand is slow. Urgent cases, like a double charge or a charger that caught fire, can sit in the same pile as small ones.

## What ResolveAI does

You paste in a complaint. About 3 seconds later you have:

1. **What it's about.** Delivery, product, payment, service, or "unclear". If the customer picked the wrong issue type, the AI re-sorts it.
2. **How urgent it is.** P1 Critical to P4 Low, with a reply deadline (4, 12, 48 or 72 hours), the team it goes to, and the reason.
3. **A draft reply and a task list.** A polite email to the customer, plus tasks for the right team. If the complaint is vague, the draft asks questions instead of guessing.
4. **Safety checks.** Ten code rules check the AI's work. For example, a fire or legal threat can never be ranked below P1, card numbers are never shown, and no money amounts are promised.
5. **A person approves it.** The agent edits, approves, or asks the AI to redraft. Only then is the reply sent and the tasks created.

Everything is tracked: status, every AI step, every edit, who approved it, and missed deadlines.

## What happens by itself (automation)

A background engine checks for work every 5 seconds. Nobody has to click anything:

- **Complaints come in alone.** From the customer portal (`/portal`), from emails dropped in the `inbox/` folder, or from other tools through a webhook. The AI processes each one straight away.
- **The customer gets a receipt** with their reference number and reply deadline.
- **Critical cases raise an alert** in Slack or Discord and go to a supervisor.
- **Approved replies are emailed** and the team's tasks are created.
- **Silent customers get a reminder.** If they still don't answer, the case is closed. If they reply later, the AI reads the complaint again with the new details.
- **Missed deadlines are escalated** to a supervisor.
- **Resolved complaints get a survey.** Every evening a **daily report** is written.

Every rule has an on/off switch in the **Automation** tab, and every automatic action shows up in its log. The one thing never automated is sending the AI's reply: a person approves it.

## How it works (the prompt chain)

```
Complaint form -> hide card numbers -> Prompt 1: classify -> Prompt 2: prioritise -> Prompt 3: draft reply
               -> 10 code checks -> agent approves -> reply sent + tasks created -> resolved
```

Each prompt receives the answers of the prompts before it. Every answer must be JSON in a fixed shape, so the app can read it reliably.

## Which AI it uses

Pick it in the app with **Change AI**:

- **Free:** Google Gemini, Groq, OpenRouter (free models), or Ollama on your own laptop.
- **Paid:** Anthropic Claude.
- **Offline demo:** no key and no internet. Rule-based, so the demo never fails.

Your key is tested once and kept in memory only. It is never saved to the database.

## Screens

| Screen | What you see |
|---|---|
| Log a complaint | The letter with highlights, the AI's notes, the draft reply and the checks, built live |
| Review queue | Board of all complaints by status, sorted by urgency, with deadline timers |
| Case file (click a card) | Edit the reply, approve it, or ask for a redraft. Approval adds a stamp |
| Automation | The 9 rules with switches, live demo buttons, and a log of everything done automatically |
| Customer portal (`/portal`) | What the customer sees: a form, then a tracking page that updates by itself |
| Sent & activity | Every email sent (replies, receipts, reminders, surveys), and a log of every step. Download as CSV |
| How it works | The workflow diagram |

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.app:app --port 8000
```

Then open http://localhost:8000. Run the tests with `pytest -q` (25 tests).

## Files to hand in

- `docs/ResolveAI_Final_Report.pdf`: the final report
- `docs/prompts_and_responses.md`: the three prompts and what they returned
- `docs/resolution_records.md`: the five sample complaints, start to finish
- `docs/test_results.md`: the five test cases and results
- `docs/workflow.svg` and `docs/screenshots/`: the diagram and automation evidence
- `docs/demo_script.md`: what to show and say in the demo video
