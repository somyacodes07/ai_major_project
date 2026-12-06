# Demo video script (about 5 minutes)

Record with QuickTime (File > New Screen Recording) or OBS at 1440x900. Before you start: click **Clear demo data** on the Sent & activity tab. If you have a free Groq or Gemini key, connect it with **Change AI** so the judges see a real model working. Keep the offline demo AI as a backup if the Wi-Fi drops.

| Time | Show | Say |
|---|---|---|
| 0:00 | The empty "Log a complaint" screen | "Support teams get complaints about late deliveries, broken products, payments and bad service. Sorting and answering them by hand is slow, and urgent ones get buried. ResolveAI reads each complaint, decides how urgent it is and drafts a reply, but a person always approves it before anything is sent." |
| 0:25 | Click **Change AI**, pick Groq or Gemini, paste key, **Test and use** | "It works with any AI. Free keys from Gemini or Groq, a local Ollama model, or Claude. The key stays in memory and is never saved." |
| 0:45 | Click the sample **VIP charged twice, threatens consumer court**, then **Send to AI** | "A VIP customer was charged twice and is threatening consumer court. Their card number was in the message. Watch: it's already masked in blue, so the AI never sees it." |
| 1:00 | Steps light up, highlights appear, notes slide in | "Three prompts run in a chain. The first one classifies it as a payment problem. The second reads that result and sets P1 critical with a 4-hour deadline, because of the legal threat and the money involved. The third writes the reply and the tasks for finance and legal." |
| 1:30 | Open **See the prompt and JSON** | "This is the exact prompt and the JSON that came back. Every step must match a schema, so the app never has to guess." |
| 1:45 | Scroll to the safety checks | "Then plain code checks the AI's work. Ten rules: a safety or legal case can never be below P1, no money amounts promised, no card numbers, deadline matches priority." |
| 2:05 | Click **Review and approve**. Edit one line. Click **Approve and send** | "Now the agent. I can edit the draft. When I approve, the stamp records who approved it and when." |
| 2:30 | Back to Log a complaint, click **Process all five** | "Let's run all five samples: a late medicine order, a laptop filed under the wrong issue, a rude agent, and a vague one." |
| 2:55 | Review queue tab | "The queue is sorted by urgency, with live deadline timers. The laptop was filed as a delivery problem, but the AI re-sorted it as a product defect." |
| 3:15 | Open the vague "it's not working again" case | "When a complaint is unclear, it doesn't guess. Confidence is 35%, so it asks three questions instead. After approval it moves to 'Waiting on customer'." |
| 3:35 | **Automation** tab. Click **Drop a customer email in the inbox**, then wait 5 seconds | "Now the automation. Nobody clicks anything here. An email just landed in the support inbox. Within seconds the system read it, looked up the customer's tier, ran the three prompts and emailed a receipt. Critical cases also post an alert to Slack or Discord." |
| 4:05 | Open `/portal` in a new tab, submit a complaint | "Customers can also use this portal. They get a reference number and a tracking page that updates by itself." |
| 4:25 | Back in Automation, click **Move the clock forward 5 hours**, then **Customer answers our questions** | "If a customer doesn't answer our questions, it sends a reminder by itself. When they reply, the AI re-reads the complaint with the new details. Missed deadlines go to a supervisor. Every rule has a switch, and every action is in this log." |
| 4:50 | Sent & activity tab, then a terminal running `pytest -q` | "Every email the system sent is here: receipts, reminders, approved replies and surveys. 25 automated tests cover the five required cases and every automation rule." |
| 5:10 | How it works tab | "Intake, three chained prompts, code checks, a human gate, and automatic tracking. Thank you." |

## Questions judges may ask

- **Why three prompts and not one?** Each step is small and testable. The priority step works from a structured classification. A redraft only re-runs step 3.
- **What if the AI is wrong?** Code checks catch the dangerous mistakes (TC4 shows a "low urgency" fire hazard forced to P1), low confidence is flagged, and a human approves every reply.
- **What if the AI is down?** The failed step is logged and the complaint goes straight to an agent. The offline demo AI keeps the demo running.
- **Privacy?** Card numbers are masked before storage and before any AI call. API keys are never stored on disk.
