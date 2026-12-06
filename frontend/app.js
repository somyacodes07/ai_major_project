const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (path, opts = {}) => {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};

const CAT = { delayed_delivery: "Delayed delivery", product_issue: "Product issue", payment_problem: "Payment problem", service_quality: "Service quality", unclear: "Unclear", none: "None" };
const PRIO = { P1_critical: "P1 Critical", P2_high: "P2 High", P3_medium: "P3 Medium", P4_low: "P4 Low" };
const PCLS = { P1_critical: "p1", P2_high: "p2", P3_medium: "p3", P4_low: "p4" };
const STATUS = { NEW: "New", AI_PROCESSING: "AI working", AWAITING_APPROVAL: "Needs your approval", NEEDS_INFO: "Waiting on customer", IN_PROGRESS: "In progress", RESOLVED: "Resolved" };
const TEAM = { none: "No team yet", logistics: "Logistics", quality_and_safety: "Quality & safety", finance: "Finance", customer_experience: "Customer experience", legal: "Legal", warehouse: "Warehouse" };
const team = (t) => TEAM[t] || t.replaceAll("_", " ");
const COLS = [
  ["AI working", ["NEW", "AI_PROCESSING"]],
  ["Needs your approval", ["AWAITING_APPROVAL"]],
  ["Waiting on customer", ["NEEDS_INFO"]],
  ["In progress", ["IN_PROGRESS"]],
  ["Resolved", ["RESOLVED"]],
];
let SAMPLES = [], busy = false, openId = null, current = null;

function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.add("show"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 2800); }

/* ---------- highlighter: marks the parts of a letter that matter ---------- */
const RISK = ["sparked", "spark", "smoke", "burnt", "burned", "fire", "electric shock", "injured", "injury", "consumer court", "chargeback", "legal action", "police", "lawyer",
  "medicine", "again", "three times", "twice", "rude", "not my problem", "defective", "flicker(?:ing)?", "disconnected", "nobody is helping"];
const MARK_RE = new RegExp(`(XXXX-XXXX-XXXX-\\d{4})|((?:₹|Rs\\.?|INR)\\s?[\\d,]+)|(\\bORD-\\d+\\b)|\\b(${RISK.join("|")})\\b`, "gi");
const markup = (text) => esc(text).replace(MARK_RE, (m, pii, amt, ord, risk) =>
  pii ? `<mark class="pii" title="Card number hidden before the AI saw it">${m}</mark>` : risk ? `<mark class="risk">${m}</mark>` : `<mark>${m}</mark>`);
const LEGEND = `<div class="legend"><span><i style="background:var(--hi)"></i>Facts</span><span><i style="background:#FFC9CF"></i>Risk words</span><span><i style="background:#CFE0FF"></i>Hidden card number</span></div>`;

/* ---------- tabs ---------- */
$$("#tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));
function showTab(name) {
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  window.scrollTo({ top: 0 });
  refresh();
  if (name === "automation") pollAuto(true);
}

let STATELESS = false;
const localStore = {
  get() { try { return JSON.parse(sessionStorage.getItem("resolveai.cases") || "[]"); } catch { return []; } },
  set(v) { try { sessionStorage.setItem("resolveai.cases", JSON.stringify(v.slice(0, 50))); } catch {} },
};
let localCases = localStore.get();
function upsertLocal(c) {
  if (!c || !c.id) return;
  const idx = localCases.findIndex((x) => x.id === c.id);
  if (idx >= 0) localCases[idx] = c;
  else localCases.unshift(c);
  localStore.set(localCases);
}

/* ---------- boot ---------- */
(async function boot() {
  try {
    const h = await api("/api/health");
    STATELESS = !!h.stateless;
  } catch {}
  await initAI();
  SAMPLES = await api("/api/samples");
  $("#sampleList").innerHTML = SAMPLES.map((s, i) => `<li><button type="button" data-i="${i}">
      <span class="lt">${esc(s.title)}</span>
      <span class="lm">${esc(s.customer_name)}, filed as ${esc(s.issue_type_input.toLowerCase())}</span>
      <span class="tier pill">${esc(s.customer_category)}</span></button></li>`).join("");
  $$("#sampleList button").forEach((b) => (b.onclick = () => { fillForm(SAMPLES[+b.dataset.i]); $$("#sampleList button").forEach((x) => x.classList.toggle("on", x === b)); }));
  $("#form").incident_date.value = new Date().toLocaleDateString("en-CA");
  refresh();
  if (!STATELESS) {
    setInterval(refresh, 5000);
    setInterval(pollAuto, 3000);
  }
  setInterval(tickSla, 1000);
})();

function fillForm(s) {
  const f = $("#form");
  for (const k of ["customer_name", "customer_email", "customer_category", "issue_type_input", "incident_date", "urgency_input", "channel", "order_id", "text"]) f[k].value = s[k] ?? "";
}

/* ---------- intake ---------- */
$("#form").onsubmit = async (e) => {
  e.preventDefault();
  if (!busy) await submitAndRun(Object.fromEntries(new FormData(e.target).entries()));
};

async function submitAndRun(data) {
  setBusy(true);
  try {
    if (STATELESS) {
      await runPostStream(`/api/complaints/run${AI.token ? `?s=${encodeURIComponent(AI.token)}` : ""}`, data);
    } else {
      const c = await api("/api/complaints", { method: "POST", body: JSON.stringify(data) });
      startCase(c);
      await runStream(`/api/complaints/${c.id}/run${AI.token ? `?s=${encodeURIComponent(AI.token)}` : ""}`);
    }
  } catch (err) { toast("Could not send: " + err.message); }
  setBusy(false);
  refresh();
}
function setBusy(b) { busy = b; $("#submitBtn").disabled = b; $("#runAll").disabled = b; $("#submitBtn").textContent = b ? "AI is reading" : "Send to AI"; }

const HERO = $("#caseBody").innerHTML;
$("#caseBody").addEventListener("click", (e) => {
  if (e.target.closest("#tryUrgent") && !busy) {
    const i = SAMPLES.findIndex((s) => s.key === "payment");
    $$("#sampleList button")[i]?.click();
    submitAndRun({ ...SAMPLES[i] });
  }
  if (e.target.closest("#tryAll")) $("#runAll").click();
});
const triageTag = (prio, hours, drop) => `<span class="triage ${prio} ${drop ? "drop" : ""}"><b>${PRIO[prio]}</b>Reply within ${hours} h</span>`;

$("#runAll").onclick = async () => {
  if (busy) return;
  for (const [i, s] of SAMPLES.entries()) {
    $$("#sampleList button").forEach((x, j) => x.classList.toggle("on", i === j));
    fillForm(s);
    await submitAndRun({ ...s });
    await sleep(1200);
  }
  toast("All five are in the review queue");
};

/* ---------- the case file view ---------- */
function setStep(stage, state, sub) {
  const li = $(`#track li[data-stage="${stage}"]`);
  if (!li) return;
  li.className = state;
  if (sub != null) $(".tk-s", li).textContent = sub;
}
function resetTrack() { $$("#track li").forEach((li) => { li.className = ""; $(".tk-s", li).textContent = "waiting"; }); }

function startCase(c) {
  current = c;
  $(".casefile").classList.remove("idle");
  resetTrack();
  $("#caseBody").innerHTML = `
    <div class="case">
      <article class="letter ${c.priority ? "tagged" : ""}" id="letter">
        ${c.priority && c.prioritisation ? triageTag(c.priority, c.prioritisation.sla_hours) : ""}
        <div class="from">
          <div><div class="who">${esc(c.customer_name)}</div><div class="sub">${esc(c.customer_category)} customer, via ${esc(c.channel.toLowerCase())}, ${fmtDate(c.incident_date)}</div></div>
          <div class="caseid">${c.id}</div>
        </div>
        <div class="body">${markup(c.text)}</div>
        ${LEGEND}
      </article>
      <div class="notes" id="notes"></div>
    </div>
    <div id="more"></div>`;
}

function handleStreamEvent(ev, redraft, doneCb) {
  if (ev.type === "created") { upsertLocal(ev.complaint); startCase(ev.complaint); }
  else if (ev.type === "stage_start") { setStep(ev.stage, "running", "working"); pending(ev); }
  else if (ev.type === "stage_done") { setStep(ev.stage, "done", ev.meta.latency_ms > 5 ? (ev.meta.latency_ms / 1000).toFixed(1) + " s" : "done"); render(ev); }
  else if (ev.type === "error") { setStep(ev.stage, "fail", "sent to a person"); toast("The AI step failed, so the complaint went straight to an agent."); }
  else if (ev.type === "done") {
    upsertLocal(ev.complaint);
    setStep("human", "wait", "your turn");
    handoff(ev.complaint, redraft);
    refresh();
    doneCb(ev.complaint);
  }
}

async function runPostStream(url, payload, { redraft = false } = {}) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  if (!res.ok) throw new Error(await res.text());
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  let finalCase = null;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    const parts = buf.split("\n\n");
    buf = parts.pop() || "";
    for (const part of parts) {
      const line = part.split("\n").find((l) => l.startsWith("data: "));
      if (!line) continue;
      const ev = JSON.parse(line.slice(6));
      handleStreamEvent(ev, redraft, (c) => { finalCase = c; });
    }
  }
  return finalCase;
}

function runStream(url, { redraft = false } = {}) {
  return new Promise((resolve) => {
    const es = new EventSource(url);
    es.onmessage = (m) => {
      const ev = JSON.parse(m.data);
      handleStreamEvent(ev, redraft, (c) => { es.close(); resolve(c); });
    };
    es.onerror = () => { es.close(); resolve(null); };
  });
}

const PENDING_TEXT = { classify: "Reading the letter", prioritise: "Weighing the urgency", respond: "Writing a reply", validate: "Running safety checks" };
function pending(ev) {
  const html = `<div class="note pending" id="n-${ev.stage}"><h3>${ev.label}</h3><div class="dots">${PENDING_TEXT[ev.stage]}</div></div>`;
  if (ev.stage === "classify" || ev.stage === "prioritise") $("#notes").insertAdjacentHTML("beforeend", html);
  else if (ev.stage === "respond") $("#more").insertAdjacentHTML("beforeend", `<div class="reply" id="replyRow"><article class="letter"><div class="from"><div class="who">Draft reply</div></div><div class="body dots">${PENDING_TEXT.respond}</div></article>${html}</div>`);
  else $("#more").insertAdjacentHTML("beforeend", `<section class="sheet checks" id="n-validate"><h3 class="dots">${PENDING_TEXT.validate}</h3></section>`);
  $("#n-" + ev.stage).dataset.prompt = ev.prompt;
  $("#n-" + ev.stage).scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function rawBlock(prompt, out) {
  return `<details class="raw"><summary>See the prompt and JSON</summary><pre>${esc(prompt)}</pre><pre>${esc(JSON.stringify(out, null, 2))}</pre></details>`;
}
function timeOf(m) { return m.latency_ms > 5 ? `${(m.latency_ms / 1000).toFixed(1)} s` : ""; }

function render(ev) {
  const el = $("#n-" + ev.stage), o = ev.output, m = ev.meta, prompt = el.dataset.prompt;
  if (ev.stage === "classify") {
    el.className = "note";
    el.innerHTML = `<h3>What it's about <span class="time">${timeOf(m)}</span></h3>
      <div class="big">${CAT[o.category]}</div>
      <div class="line">${esc(o.sub_issue)}</div>
      <dl>
        <dt>Confidence</dt><dd>${Math.round(o.confidence * 100)}%<div class="conf ${o.confidence < 0.6 ? "low" : ""}"><i data-w="${o.confidence * 100}%"></i></div></dd>
        <dt>Mood</dt><dd>${cap(o.sentiment)}</dd>
        <dt>Clear?</dt><dd>${{ clear: "Yes", partially_clear: "Mostly", unclear: "No, needs details" }[o.clarity]}</dd>
        ${o.missing_information.length ? `<dt>Missing</dt><dd>${o.missing_information.map(esc).join(", ")}</dd>` : ""}
      </dl>
      ${o.reclassified ? `<div class="flag"><b>Re-sorted.</b> ${esc(o.reclassification_reason)}</div>` : ""}
      ${rawBlock(prompt, o)}`;
    requestAnimationFrame(() => { $("#letter").classList.add("marked"); $$(".conf i", el).forEach((b) => (b.style.width = b.dataset.w)); });
  } else if (ev.stage === "prioritise") {
    el.className = "note " + PCLS[o.priority];
    el.innerHTML = `<h3>How urgent <span class="time">${timeOf(m)}</span></h3>
      <div class="big">${PRIO[o.priority]}</div>
      <div class="line">Reply due within ${o.sla_hours} hours</div>
      <dl>
        <dt>Send to</dt><dd>${team(o.escalation_team)}${o.escalation_required ? ", escalate now" : ""}</dd>
        <dt>Why</dt><dd>${esc(o.rationale)}</dd>
      </dl>
      ${o.risk_flags.length ? `<div class="pills" style="margin-top:10px">${o.risk_flags.map((f) => `<span class="pill risk">${esc(flag(f))}</span>`).join("")}</div>` : ""}
      ${o.urgency_override !== "none" ? `<div class="flag amber">The customer chose <b>${esc(current.urgency_input.toLowerCase())}</b> urgency. The AI ${o.urgency_override} it after reading the letter.</div>` : ""}
      ${rawBlock(prompt, o)}`;
    const L = $("#letter"); // pin the triage tag onto the letter
    L.classList.add("tagged");
    $(".triage", L)?.remove();
    L.insertAdjacentHTML("afterbegin", triageTag(o.priority, o.sla_hours, true));
  } else if (ev.stage === "respond") {
    const row = $("#replyRow");
    $(".letter", row).innerHTML = `<div class="from"><div><div class="who">Draft reply to ${esc(current.customer_name.split(" ")[0])}</div><div class="sub">${esc(o.subject)}</div></div><span class="pill ${o.requires_clarification ? "warn" : ""}">${o.requires_clarification ? "Asks for details" : cap(o.tone.replaceAll("_", " "))}</span></div><div class="body"></div>`;
    typewriter($(".letter .body", row), o.response_draft);
    el.className = "note";
    el.innerHTML = `<h3>Tasks for the team <span class="time">${timeOf(m)}</span></h3>
      <ul class="tasks">${o.action_items.map((a) => `<li><span>${esc(a.task)}</span><span class="own">${team(a.owner)}</span><span class="due">${a.due_in_hours} h</span></li>`).join("")}</ul>
      ${o.compensation_suggestion && o.compensation_suggestion !== "none" ? `<div class="flag amber"><b>Goodwill idea for the agent:</b> ${esc(o.compensation_suggestion)}</div>` : ""}
      ${rawBlock(prompt, o)}`;
  } else if (ev.stage === "validate") {
    const s = o.summary;
    const row = (c) => `<li class="${c.status}"><span class="ic">${{ pass: "✓", warn: "!", fail: "✕" }[c.status]}</span><span>${esc(c.check.replace("=>", "→"))}</span><span class="d">${esc(c.detail)}</span></li>`;
    const issues = o.checks.filter((c) => c.status !== "pass");
    el.innerHTML = `<div class="checks-head"><h3>Safety checks, run by code before anyone sees the draft</h3>
      <div class="pills"><span class="pill ok">${s.pass} passed</span>${s.warn ? `<span class="pill warn">${s.warn} to look at</span>` : ""}${s.fail ? `<span class="pill risk">${s.fail} fixed automatically</span>` : ""}</div></div>
      ${issues.length ? `<ul class="checklist">${issues.map(row).join("")}</ul>` : `<div class="checks-ok"><span class="ic">✓</span>All ${s.pass} checks passed: priority, deadline, card numbers, money promises, tone and the approval gate.</div>`}
      <details class="checks-all"><summary>Show all ${o.checks.length} checks</summary><ul class="checklist">${o.checks.map(row).join("")}</ul></details>`;
  }
}

function handoff(c, redraft) {
  const el = document.createElement("div");
  el.className = "handoff";
  el.innerHTML = `<div><h3>${redraft ? "New draft ready" : "Ready for an agent"}</h3>
    <p>Saved as a draft for ${esc(c.assignee.toLowerCase())}. ${PRIO[c.priority]}, <span class="sla" data-due="${c.sla_due}" style="color:inherit"></span>. Nothing has been sent.</p></div>
    <button class="btn" type="button">Review and approve</button>`;
  $("button", el).onclick = () => openDrawer(c.id);
  $("#more").appendChild(el);
  el.scrollIntoView({ behavior: "smooth", block: "nearest" });
  tickSla();
}

function typewriter(el, text) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { el.textContent = text; return; }
  el.classList.add("typing");
  const t0 = performance.now(), cps = 260; // characters per second; time-based so it finishes even if frames are throttled
  const timer = setInterval(() => {
    const i = Math.min(text.length, Math.ceil(((performance.now() - t0) / 1000) * cps));
    el.textContent = text.slice(0, i);
    if (i >= text.length) { clearInterval(timer); el.classList.remove("typing"); }
  }, 16);
}

const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const flag = (f) => cap(f.toLowerCase().replaceAll("_", " ")).replace("Pii", "Card number").replace("Vip", "VIP");
const fmtDate = (d) => new Date(d + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
const fmtTime = (ts) => new Date(ts).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });

/* ---------- refresh: summary, board, sent ---------- */
async function refresh() {
  try {
    const [s, serverList] = await Promise.all([api("/api/stats"), api("/api/complaints")]);
    let list = serverList;
    if (STATELESS) {
      const byId = new Map(localCases.map((c) => [c.id, c]));
      for (const c of serverList) byId.set(c.id, c);
      list = Array.from(byId.values()).sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
      localCases = list;
      localStore.set(localCases);
    }
    const waiting = STATELESS
      ? list.filter((c) => c.status === "AWAITING_APPROVAL").length
      : (s.by_status.AWAITING_APPROVAL || 0);
    const total = STATELESS ? list.length : s.total;
    $("#awaitCount").textContent = waiting;
    $("#awaitCount").hidden = !waiting;
    $("#summary").innerHTML = total
      ? `<b>${total}</b> complaint${total > 1 ? "s" : ""} logged. ${s.open_p1 ? `<b class="red">${s.open_p1} critical</b> still open. ` : ""}<b>${waiting}</b> need${waiting === 1 ? "s" : ""} your approval. The AI took about <b>${s.avg_ai_seconds} s</b> per complaint${s.reclassified ? ` and re-sorted <b>${s.reclassified}</b> filed under the wrong issue` : ""}.${s.approved ? ` Agents edited <b>${s.edited_before_approval} of ${s.approved}</b> drafts before sending.` : ""}${s.sla_breached ? ` <b class="red">${s.sla_breached} missed the deadline.</b>` : ""}`
      : "No complaints yet. Log one to see it here.";
    renderBoard(list);
    if ($("#tab-outbox").classList.contains("active")) renderSent();
  } catch { /* server restarting */ }
}

let boardSig = "";
function renderBoard(list) {
  const sig = JSON.stringify(list.map((c) => [c.id, c.status, c.priority, c.sla_breached]));
  if (sig === boardSig) return;
  boardSig = sig;
  $("#board").innerHTML = COLS.map(([label, sts], i) => {
    const items = list.filter((c) => sts.includes(c.status));
    return `<section class="col ${i === 1 ? "focus" : ""}"><div class="col-h"><h3>${label}</h3><span>${items.length}</span></div>
      ${items.map((c) => `<button class="ticket ${c.priority || ""}" data-id="${c.id}">
        ${c.priority ? `<span class="tab">${PRIO[c.priority]}</span>` : ""}
        <div class="top"><span class="name">${esc(c.customer_name)}</span><span class="id">${c.id}</span></div>
        <div class="sum">${esc(c.text)}</div>
        <div class="pills">${c.category ? `<span class="pill">${CAT[c.category]}</span>` : ""}<span class="pill">${esc(c.customer_category)}</span></div>
        <div class="foot">${c.sla_due && c.status !== "RESOLVED" ? `<span class="sla" data-due="${c.sla_due}" data-short="1"></span>` : `<span class="sla">${c.status === "RESOLVED" ? "Closed" : ""}</span>`}${(c.prioritisation?.risk_flags || []).length ? `<span class="pill risk">${flag(c.prioritisation.risk_flags[0])}</span>` : ""}</div>
      </button>`).join("") || `<div class="empty-col">Nothing here</div>`}
    </section>`;
  }).join("");
  $$("#board .ticket").forEach((t) => (t.onclick = () => openDrawer(t.dataset.id)));
  tickSla();
}

function tickSla() {
  const now = Date.now();
  $$(".sla[data-due]").forEach((el) => {
    const d = new Date(el.dataset.due).getTime() - now;
    const a = Math.abs(d), h = Math.floor(a / 36e5), m = Math.floor((a % 36e5) / 6e4), s = Math.floor((a % 6e4) / 1000);
    const t = el.dataset.short ? `${h}h ${m}m` : `${h}h ${String(m).padStart(2, "0")}m ${String(s).padStart(2, "0")}s`;
    el.textContent = d < 0 ? `Overdue by ${t}` : `${t} left`;
    el.classList.toggle("late", d < 0);
    el.classList.toggle("soon", d >= 0 && d < 2 * 36e5);
  });
}

async function renderSent() {
  const [mails, evs] = await Promise.all([api("/api/outbox"), api("/api/events?limit=80")]);
  $("#outboxList").innerHTML = mails.length
    ? mails.map((m) => {
        const kind = m.kind || "reply";
        const how = m.delivery === "email" ? "Emailed" : m.delivery === "manual" ? "Waiting to be sent by hand" : (m.delivery || "outbox").startsWith("outbox (") ? m.delivery.replace("outbox", "Saved in outbox") : "Saved in outbox";
        return `<article class="mail"><div class="mh"><span><span class="kind ${kind}">${KIND_LABEL[kind] || kind}</span>To <b>${esc(m.recipient)}</b><br>${esc(m.subject)}</span><span>${m.complaint_id}<br>${fmtTime(m.ts)}<br>${esc(how)}</span></div>${kind === "reply" ? '<span class="mini">Approved</span>' : ""}<div class="mb">${esc(m.body)}</div></article>`;
      }).join("")
    : `<div class="empty-sent">Nothing sent yet. Approved replies, receipts, reminders and surveys land here.</div>`;
  $("#auditList").innerHTML = evs.map((e) => `<li><span class="tm">${fmtTime(e.ts)}</span><span><span class="who">${esc(who(e.actor))}</span> ${esc(e.message)} <span class="tm">${e.complaint_id}</span></span></li>`).join("");
}
const KIND_LABEL = { reply: "Approved reply", receipt: "Automatic receipt", reminder: "Automatic reminder", survey: "Automatic survey" };
const who = (a) => ({ ai: "AI", system: "System", automation: "Automation", customer: "Customer" }[a] || a);

$("#resetBtn").onclick = async () => {
  if (!confirm("Delete all demo complaints, drafts and activity?")) return;
  await api("/api/reset", { method: "POST" });
  resetTrack(); boardSig = "";
  $("#caseBody").innerHTML = HERO;
  $(".casefile").classList.add("idle");
  refresh(); toast("Demo data cleared");
};

/* ---------- drawer: the agent's case file ---------- */
$("#scrim").onclick = closeDrawer;
document.addEventListener("keydown", (e) => e.key === "Escape" && closeDrawer());
function closeDrawer() { $("#drawer").classList.remove("open"); $("#scrim").classList.remove("open"); openId = null; }

async function openDrawer(id, { stamped = false } = {}) {
  openId = id;
  const c = await api("/api/complaints/" + id);
  const cl = c.classification, pr = c.prioritisation, rs = c.response, v = c.validation;
  const pending = c.drafts.filter((d) => d.status === "PENDING").at(-1);
  const approved = c.drafts.filter((d) => d.status === "APPROVED").at(-1);
  const approver = c.events.filter((e) => e.type === "approved").at(-1)?.actor;
  const kind = (a) => (a === "ai" ? "ai" : a === "system" ? "system" : a === "automation" ? "automation" : "human");
  const issues = v ? v.checks.filter((x) => x.status !== "pass") : [];

  $("#drawer").innerHTML = `
    <header class="dr-head">
      <div>
        <div class="t">${esc(c.customer_name)}</div>
        <div class="m">${c.priority ? `<span class="prio ${c.priority}">${PRIO[c.priority]}</span>` : ""}
          <span class="pill">${STATUS[c.status]}</span>
          ${c.category ? `<span class="pill">${CAT[c.category]}</span>` : ""}
          ${c.sla_due && c.status !== "RESOLVED" ? `<span class="sla" data-due="${c.sla_due}"></span>` : ""}
          <span>${c.id}</span></div>
      </div>
      <button class="btn ghost" id="closeDr">Close</button>
    </header>
    <div class="dr-body">
      <div>
        <h3>Customer's letter</h3>
        <article class="letter marked ${c.priority ? "tagged" : ""}">${c.priority ? triageTag(c.priority, pr.sla_hours) : ""}<div class="from"><div><div class="who">${esc(c.customer_name)}</div><div class="sub">${esc(c.customer_category)} customer, via ${esc(c.channel.toLowerCase())}, ${fmtDate(c.incident_date)}${c.order_id ? `, ${esc(c.order_id)}` : ""}</div></div></div>
          <div class="body">${markup(c.text)}</div></article>
        ${cl ? `
        <h3>What the AI found</h3>
        <div class="facts"><dl>
          <dt>Summary</dt><dd>${esc(cl.summary)}</dd>
          <dt>Customer said</dt><dd>${esc(c.issue_type_input)}, ${esc(c.urgency_input.toLowerCase())} urgency</dd>
          <dt>Confidence</dt><dd>${Math.round(cl.confidence * 100)}%, ${cl.sentiment}</dd>
          <dt>Why ${PRIO[c.priority].split(" ")[0]}</dt><dd>${esc(pr.rationale)}</dd>
          <dt>Send to</dt><dd>${team(pr.escalation_team)}${pr.escalation_required ? ", escalate now" : ""}</dd>
          <dt>Check first</dt><dd>${esc(rs.internal_note)}</dd>
        </dl>
        ${cl.reclassified ? `<div class="flag"><b>Re-sorted.</b> ${esc(cl.reclassification_reason)}</div>` : ""}
        ${rs.compensation_suggestion && rs.compensation_suggestion !== "none" ? `<div class="flag amber"><b>Goodwill idea:</b> ${esc(rs.compensation_suggestion)}. Decide before you approve.</div>` : ""}
        </div>
        <h3>Safety checks</h3>
        <div class="facts">${issues.length ? `<ul class="checklist" style="grid-template-columns:1fr">${issues.map((x) => `<li class="${x.status}"><span class="ic">${x.status === "warn" ? "!" : "✕"}</span><span>${esc(x.check.replace("=>", "→"))}</span><span class="d">${esc(x.detail)}</span></li>`).join("")}</ul><p class="hint" style="margin:8px 0 0">${v.summary.pass} other checks passed.</p>` : `<span class="pill ok">All ${v.summary.pass} checks passed</span>`}</div>
        <h3>Tasks for the team</h3>
        <div class="facts"><ul class="tasks">${rs.action_items.map((a) => `<li><span>${esc(a.task)}</span><span class="own">${team(a.owner)}</span><span class="due">${a.due_in_hours} h</span></li>`).join("")}</ul></div>` : ""}
      </div>

      <div>
        <h3>${pending ? "Reply to approve" : "Reply sent"}</h3>
        ${pending ? `
        <div class="editor">
          <div class="subj">${esc(pending.subject)}</div>
          <textarea id="draftBody" aria-label="Reply text">${esc(pending.body)}</textarea>
          <div class="ver">Draft ${pending.version}, written by ${pending.author === "ai" ? "the AI" : esc(pending.author)}. You can edit it before approving.</div>
          <div class="acts"><button class="btn approve" id="approveBtn">${rs.requires_clarification ? "Approve and ask customer" : "Approve and send"}</button></div>
          <div class="redo"><input id="fb" placeholder="Tell the AI what to change, e.g. offer a callback slot"><button class="btn ghost" id="redoBtn">Redraft</button></div>
        </div>` : approved ? `
        <div class="editor">
          <div class="subj">${esc(approved.subject)}</div>
          <div class="sent">${esc(approved.body)}</div>
          <div class="stamp ${c.status === "NEEDS_INFO" ? "info" : ""} ${stamped ? "drop" : ""}">${c.status === "NEEDS_INFO" ? "Asked" : "Approved"}<small>${esc(approver || "Agent")}, ${fmtTime(approved.created_at)}</small></div>
          <div class="ver">Version ${approved.version}, ${approved.author === "ai" ? "AI draft sent unchanged" : "edited by " + esc(approved.author)}.</div>
          <div class="acts">
            ${["IN_PROGRESS", "NEEDS_INFO"].includes(c.status) ? `<button class="btn primary" id="resolveBtn">Mark as resolved</button>` : ""}
            ${c.status === "RESOLVED" ? `<button class="btn ghost" id="reopenBtn">Reopen</button>` : ""}
          </div>
        </div>` : `<div class="facts">The AI is still working on this one.</div>`}

        <h3>Activity</h3>
        <ol class="timeline">${c.events.map((e) => `<li class="${kind(e.actor)}"><span class="ts">${fmtTime(e.ts)}, ${esc(who(e.actor))}</span>${esc(e.message)}</li>`).join("")}</ol>
      </div>
    </div>`;

  $("#closeDr").onclick = closeDrawer;
  $("#approveBtn") && ($("#approveBtn").onclick = () => decide("approve"));
  $("#resolveBtn") && ($("#resolveBtn").onclick = () => decide("resolve"));
  $("#reopenBtn") && ($("#reopenBtn").onclick = () => decide("reopen"));
  $("#redoBtn") && ($("#redoBtn").onclick = redraft);
  $("#drawer").classList.add("open");
  $("#scrim").classList.add("open");
  if (!stamped) $("#drawer").scrollTop = 0;
  tickSla();
}

async function decide(action) {
  const body = $("#draftBody")?.value;
  try {
    const c = await api(`/api/complaints/${openId}/decision`, { method: "POST", body: JSON.stringify({ action, body, reviewer: "Support agent" }) });
    if (action === "approve") {
      setStep("human", "done", "approved");
      toast(c.status === "NEEDS_INFO" ? "Approved. Questions sent to the customer." : "Approved. Reply sent and tasks created.");
    } else toast(action === "resolve" ? "Marked as resolved" : "Reopened");
    await openDrawer(openId, { stamped: action === "approve" });
    refresh();
  } catch (e) { toast(e.message); }
}

async function redraft() {
  const note = $("#fb").value.trim();
  if (!note) { toast("Write what the AI should change first"); $("#fb").focus(); return; }
  const id = openId;
  closeDrawer();
  showTab("intake");
  const c = await api("/api/complaints/" + id);
  startCase(c);
  ["classify", "prioritise"].forEach((s) => setStep(s, "done", "kept"));
  $("#notes").innerHTML = `<div class="note"><h3>Your feedback</h3><div class="line" style="font-size:15px;color:var(--ink)">“${esc(note)}”</div><div class="line">Only the reply is rewritten. The category and priority stay the same.</div></div>`;
  $("#letter").classList.add("marked");
  await runStream(`/api/complaints/${id}/regenerate?note=${encodeURIComponent(note)}${AI.token ? `&s=${AI.token}` : ""}`, { redraft: true });
}

/* ---------- choose your AI (bring your own key) ---------- */
const AI = { token: "", providers: {}, pick: "demo" };
const FREE = new Set(["gemini", "groq", "openrouter", "ollama", "demo"]);
const SUB = { gemini: "Free key", groq: "Free key, fast", openrouter: "Free models", ollama: "Local, no key", claude: "Paid, best", custom: "Any /v1 server", demo: "No key needed" };
const store = {
  get() { try { return JSON.parse(localStorage.getItem("resolveai.ai") || "null"); } catch { return null; } },
  set(v) { try { localStorage.setItem("resolveai.ai", JSON.stringify(v)); } catch {} },
};

function showEngine(label, live) {
  $("#engineLabel").textContent = label;
  $("#engine").classList.toggle("live", !!live);
}

async function initAI() {
  try {
    const r = await api("/api/providers");
    AI.providers = r.providers;
    const live = r.default.type !== "demo";
    showEngine(live ? r.default.engine : "Offline demo AI", live);
    AI.pick = live ? "claude" : "demo";
  } catch { showEngine("Server offline", false); return; }
  const saved = store.get();
  if (saved && saved.provider && saved.provider !== "demo" && (saved.api_key || !AI.providers[saved.provider]?.needs_key)) {
    try { await connect(saved, { quiet: true }); } catch { /* saved key no longer works: stay on default */ }
  }
}

$("#engine").onclick = openAI;
function openAI() {
  const saved = store.get() || {};
  AI.pick = saved.provider || AI.pick;
  $("#providerList").innerHTML = Object.entries(AI.providers).map(([id, p]) => `
    <button type="button" class="prov" role="radio" data-id="${id}" aria-checked="${id === AI.pick}">
      ${FREE.has(id) ? '<span class="free">Free</span>' : ""}
      <b>${esc(p.label.replace(" (on this computer)", "").replace(" (OpenAI-compatible)", ""))}</b><span>${SUB[id] || ""}</span>
    </button>`).join("");
  $$("#providerList .prov").forEach((b) => (b.onclick = () => selectProvider(b.dataset.id)));
  $("#aiRemember").checked = !!saved.api_key;
  selectProvider(AI.pick, saved);
  $("#aiDialog").showModal();
}

function selectProvider(id, saved = {}) {
  AI.pick = id;
  const p = AI.providers[id];
  $$("#providerList .prov").forEach((b) => b.setAttribute("aria-checked", b.dataset.id === id));
  $("#pNote").textContent = p.note;
  $("#keyRow").hidden = !p.needs_key && id !== "custom";
  $("#aiRemember").closest("label").hidden = $("#keyRow").hidden;
  $("#keyLink").hidden = !p.key_url;
  $("#keyLink").href = p.key_url || "#";
  $("#keyLink").textContent = id === "ollama" ? "Download Ollama" : `Get a ${FREE.has(id) ? "free " : ""}key from ${p.label}`;
  $("#aiKey").value = saved.provider === id ? saved.api_key || "" : "";
  $("#aiModel").value = saved.provider === id && saved.model ? saved.model : p.model;
  $("#aiModel").closest("label").hidden = id === "demo";
  $("#urlRow").hidden = !(id === "custom" || id === "ollama");
  $("#aiUrl").value = saved.provider === id && saved.base_url ? saved.base_url : p.base_url;
  $("#aiError").hidden = true;
  $("#aiConnect").textContent = id === "demo" ? "Use offline demo" : "Test and use";
}

$("#aiForm").onsubmit = (e) => {
  if (e.submitter?.value === "cancel") return; // Close button
  e.preventDefault();
  $("#aiConnect").click(); // Enter in a field = test and use
};

$("#showKey").onclick = () => {
  const k = $("#aiKey");
  k.type = k.type === "password" ? "text" : "password";
  $("#showKey").textContent = k.type === "password" ? "Show" : "Hide";
};

$("#aiConnect").onclick = async () => {
  const cfg = { provider: AI.pick, api_key: $("#aiKey").value.trim(), model: $("#aiModel").value.trim(), base_url: $("#aiUrl").value.trim() };
  const btn = $("#aiConnect");
  btn.disabled = true;
  btn.textContent = "Testing the connection";
  $("#aiError").hidden = true;
  try {
    await connect(cfg);
    store.set($("#aiRemember").checked ? cfg : { ...cfg, api_key: "" });
    $("#aiDialog").close();
  } catch (e) {
    $("#aiError").textContent = friendly(e.message);
    $("#aiError").hidden = false;
  }
  btn.disabled = false;
  btn.textContent = AI.pick === "demo" ? "Use offline demo" : "Test and use";
};

async function connect(cfg, { quiet = false } = {}) {
  const r = await api("/api/engine", { method: "POST", body: JSON.stringify(cfg) });
  AI.token = r.token;
  showEngine(r.type === "demo" ? "Offline demo AI" : r.engine, r.type !== "demo");
  if (!quiet) toast(r.type === "demo" ? "Using the offline demo AI" : `Connected. ${r.engine} will draft the replies.`);
}

function friendly(msg) {
  if (/needs an API key/i.test(msg)) return "Paste your API key first.";
  if (/401|403|invalid.*key|api key not valid|unauthor|authentication|permission/i.test(msg)) return "That key was rejected. Check you copied all of it and that it belongs to the provider you picked.";
  if (/429|rate|quota/i.test(msg)) return "The provider says you hit its free limit. Wait a minute or pick another provider.";
  if (/connect|refused|11434|timed out/i.test(msg)) return "Could not reach the server. For Ollama, make sure the app is running and you pulled the model.";
  if (/404|not found|does not exist|decommission/i.test(msg)) return "The provider doesn't know that model name. Check the spelling or use the default.";
  return "Could not connect: " + msg;
}

/* ---------- automation tab + live notices ---------- */
const RULE_NAMES = { intake: "New complaint", auto_process: "AI processing", receipt: "Receipt sent", p1_alert: "Critical alert",
  send_reply: "Reply sent", reminder: "Reminder", customer_reply: "Customer reply", sla: "Deadline missed", survey: "Survey sent",
  digest: "Daily report", demo: "Demo", inbox: "Inbox", processed: "AI processing", reminders: "Reminder" };
const TOAST_RULES = new Set(["intake", "p1_alert", "receipt", "reminder", "customer_reply", "sla", "digest", "survey"]);
let lastRunId = null;
const ago = (ts) => { const s = Math.max(0, Math.round((Date.now() - new Date(ts)) / 1000)); return s < 60 ? `${s} s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : fmtTime(ts); };

async function pollAuto(force = false) {
  let a;
  try { a = await api("/api/automation"); } catch { $("#autoDot").classList.add("off"); return; }
  $("#autoDot").classList.toggle("off", !a.running);
  const newest = a.runs[0]?.id ?? 0;
  if (lastRunId !== null && newest > lastRunId) {
    const fresh = a.runs.filter((r) => r.id > lastRunId).reverse();
    const dot = $("#autoDot");
    dot.classList.toggle("pulse", false); void dot.offsetWidth; dot.classList.toggle("pulse", true);
    const t = fresh.filter((r) => TOAST_RULES.has(r.rule)).at(-1);
    if (t && !$("#tab-automation").classList.contains("active")) toast(`Automation: ${t.result}${t.complaint_id ? ` (${t.complaint_id})` : ""}`);
    boardSig = "";
    refresh();
  }
  const prev = lastRunId;
  const isNew = (r) => prev !== null && r.id > prev;
  if (force || $("#tab-automation").classList.contains("active")) renderAuto(a, isNew);
  lastRunId = newest;
}

function renderAuto(a, isNew) {
  const lower = (s) => s.charAt(0).toLowerCase() + s.slice(1);
  $("#autoPulse").textContent = a.running
    ? `Running by itself. It checks for work every ${a.interval} seconds${a.last_tick ? `, last check ${ago(a.last_tick)}` : ""}.`
    : "Not running. Start the server to turn it on.";
  $("#autoStats").innerHTML = `<div class="astat"><b>${a.actions_today}</b><span>actions today</span></div>
    <div class="astat"><b>${a.rules.filter((r) => r.enabled).length}/${a.rules.length}</b><span>rules on</span></div>
    <div class="astat"><b>${a.inbox_waiting}</b><span>emails waiting</span></div>`;
  if (!document.activeElement?.closest?.("#rules")) {
    $("#rules").innerHTML = a.rules.map((r) => `<li class="rule ${r.enabled ? "" : "off"} ${a.runs.some((x) => isNew(x) && x.rule === r.id) ? "flash" : ""}">
      <label class="switch"><input type="checkbox" data-rule="${r.id}" ${r.enabled ? "checked" : ""} aria-label="${esc(r.name)}"><span></span></label>
      <div class="rtext"><b>${esc(r.name)}</b><div class="w"><i>When</i> ${esc(lower(r.when))}<br><i>Then</i> ${esc(lower(r.then))}</div></div>
      <div class="rmeta"><b>${r.count}</b>${r.last ? `last ${ago(r.last)}` : "not run yet"}</div></li>`).join("");
    $$("#rules input[data-rule]").forEach((i) => (i.onchange = async () => {
      await api(`/api/automation/rules/${i.dataset.rule}`, { method: "POST", body: JSON.stringify({ enabled: i.checked }) });
      toast(`${i.closest(".rule").querySelector("b").textContent} is ${i.checked ? "on" : "off"}`);
      pollAuto(true);
    }));
  }
  const s = a.settings;
  $("#hookUrl").placeholder = s.webhook_set ? `Saved: ${s.webhook_hint}` : "https://hooks.slack.com/services/...";
  $("#hookState").textContent = s.webhook_set ? "Alerts post to your channel." : "Not set. Alerts are kept in the log below.";
  $("#smtpState").textContent = a.smtp_ready ? "Sent for real through your mail server." : "Saved in the outbox. To send real email, set SMTP_HOST, SMTP_USER and SMTP_PASSWORD (a Gmail app password works).";
  $("#inboxState").innerHTML = `Drop .eml or .txt files into <code>${esc(a.inbox)}/</code>. They are picked up within ${a.interval} seconds.`;
  if (document.activeElement !== $("#remMin")) $("#remMin").value = s.reminder_minutes;
  if (document.activeElement !== $("#digTime")) $("#digTime").value = s.digest_time;
  $("#runLog").innerHTML = a.runs.map((r) => `<li class="${isNew(r) ? "new" : ""}"><span class="tm">${fmtTime(r.ts)}</span><span class="rl">${RULE_NAMES[r.rule] || esc(r.rule)}</span>
    <span>${r.complaint_id ? `<button class="cid" data-id="${r.complaint_id}">${r.complaint_id}</button> ` : ""}${esc(r.result)}${r.detail ? ` <span class="dt">(${esc(r.detail)})</span>` : ""}</span></li>`).join("")
    || `<li><span></span><span></span><span class="dt">Nothing yet. Press a button under "Try it live".</span></li>`;
  $$("#runLog .cid").forEach((b) => (b.onclick = () => openDrawer(b.dataset.id)));
}

const autoPost = (path, body = {}) => api(path, { method: "POST", body: JSON.stringify(body) });
$$(".try [data-act]").forEach((b) => (b.onclick = async () => {
  b.disabled = true;
  try {
    const act = b.dataset.act;
    if (act === "email") { const r = await autoPost("/api/automation/simulate-email", { kind: "new" }); toast(`Email ${r.file} dropped in the inbox. Watch the log.`); }
    if (act === "reply") { await autoPost("/api/automation/simulate-email", { kind: "reply" }); toast("The customer's answer is in the inbox. The AI will re-read the complaint."); }
    if (act === "ff") { const r = await autoPost("/api/automation/fast-forward", { hours: 5 }); toast(`Moved ${r.moved} open complaint(s) 5 hours ahead. Rules react within seconds.`); }
    if (act === "digest") { const r = await autoPost("/api/automation/digest"); toast(`Report written to ${r.path}`); }
    pollAuto(true);
  } catch (e) { toast(e.message); }
  setTimeout(() => (b.disabled = false), 1200);
}));
$("#hookSave").onclick = async () => {
  try { await autoPost("/api/automation/settings", { webhook_url: $("#hookUrl").value.trim() }); $("#hookUrl").value = ""; toast("Webhook saved"); pollAuto(true); }
  catch (e) { toast(e.message); }
};
$("#hookTest").onclick = async () => { const r = await autoPost("/api/automation/test-alert"); toast(`Test alert: ${r.result}`); pollAuto(true); };
$("#remMin").onchange = () => autoPost("/api/automation/settings", { reminder_minutes: +$("#remMin").value }).then(() => { toast("Reminder time saved"); pollAuto(true); }).catch((e) => toast(e.message));
$("#digTime").onchange = () => autoPost("/api/automation/settings", { digest_time: $("#digTime").value }).then(() => { toast("Report time saved"); pollAuto(true); }).catch((e) => toast(e.message));

pollAuto();
