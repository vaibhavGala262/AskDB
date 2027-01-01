"use strict";
// Everything from the server or the database goes in through textContent, never as HTML.

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
};
const button = (label, onclick, className = "") => el("button", { type: "button", textContent: label, className, onclick });

const STORE = "askkdb.key";
let me = null;
let lastAnswered = null; // the run a follow-up would continue

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

async function api(path, body) {
  let reply;
  try {
    reply = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: `Bearer ${sessionStorage.getItem(STORE)}`, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("The server could not be reached. Is it still running?", 0);
  }
  const data = await reply.json().catch(() => ({}));
  if (reply.ok) return data;
  if (reply.status === 401 && me) signOut("Your key is no longer valid. Sign in again.");
  const detail = typeof data.detail === "string" ? data.detail : "The request was not accepted.";
  throw new ApiError(detail, reply.status);
}

/* ---------- SQL, laid out for reading. Copy always gives the exact text. ---------- */
const WORDS = new Set("SELECT FROM WHERE JOIN LEFT RIGHT INNER OUTER FULL ON AND OR NOT AS GROUP ORDER BY HAVING LIMIT OFFSET WITH UNION ALL DISTINCT CASE WHEN THEN ELSE END IN IS NULL LIKE ILIKE BETWEEN EXISTS INSERT INTO VALUES UPDATE SET DELETE RETURNING ASC DESC CAST COUNT SUM AVG MIN MAX COALESCE OVER PARTITION".split(" "));
const BREAK_BEFORE = new Set(["FROM", "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "JOIN", "LEFT", "RIGHT", "INNER", "FULL", "UNION", "SET", "VALUES", "RETURNING"]);

function highlight(sql) {
  const pre = el("pre", { className: "sql" });
  const parts = sql.match(/'(?:[^']|'')*'|"[^"]*"|%\([a-z_]\w*\)s|::\w+|:[a-z_]\w*|[A-Za-z_]\w*|\s+|./gi) || [];
  let previous = "";
  for (const part of parts) {
    const upper = part.toUpperCase();
    const isWord = WORDS.has(upper);
    const joined = ["LEFT", "RIGHT", "INNER", "FULL", "OUTER", "DELETE"].includes(previous);
    if (BREAK_BEFORE.has(upper) && pre.hasChildNodes() && !joined) pre.append("\n");
    const kind = isWord ? "k" : part[0] === "'" ? "l" : /^(%\(|:[a-z_])/i.test(part) ? "p" : "";
    pre.append(kind ? el("span", { className: kind, textContent: part }) : part);
    if (part.trim()) previous = upper;
  }
  return pre;
}

function copyButton(label, text) {
  const node = button(label, async () => {
    try { await navigator.clipboard.writeText(text); node.textContent = "Copied"; }
    catch { node.textContent = "Copy failed"; }
    setTimeout(() => (node.textContent = label), 1500);
  }, "small quiet");
  return node;
}

// A cell starting with = + - @ would run as a formula in a spreadsheet.
const csvCell = (v) => {
  let s = v === null ? "" : String(v);
  if (typeof v === "string" && /^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  return /[",\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s;
};

function resultView({ columns, rows, truncated, duration_ms }) {
  const csv = [columns, ...rows].map((r) => r.map(csvCell).join(",")).join("\n");
  const tools = el("div", { className: "tools muted" },
    `${rows.length} ${rows.length === 1 ? "row" : "rows"} in ${Math.round(duration_ms)} ms`,
    truncated ? ", cut off at the limit" : "",
    rows.length ? copyButton("Copy as CSV", csv) : null);
  const label = (c) => c.replaceAll("_", " ");
  if (!rows.length) return el("div", {}, el("p", { textContent: "No rows matched." }), tools);
  if (rows.length === 1 && columns.length === 1) {
    return el("div", {}, el("p", { className: "figure", textContent: /^-?\d+(\.\d+)?$/.test(String(rows[0][0])) ? grouped(rows[0][0]) : show(rows[0][0]) }), el("p", { className: "muted", textContent: label(columns[0]) }), tools);
  }
  const numeric = columns.map((_, i) => rows.every((r) => r[i] === null || (String(r[i]).trim() !== "" && Number.isFinite(Number(r[i])))));
  const cell = (tag, text, i) => el(tag, { textContent: text, className: numeric[i] ? "num" : "" });
  const table = el("table", {},
    el("thead", {}, el("tr", {}, ...columns.map((c, i) => cell("th", label(c), i)))),
    el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map((v, i) => cell("td", amount(v), i))))));
  return el("div", {}, el("div", { className: "scroll", tabIndex: 0 }, table), tools);
}
// Thousands separators on amounts only: whole numbers in a table are often ids.
const grouped = (v) => String(v).replace(/^(-?\d+)(?=\.\d+$|$)/, (n) => n.replace(/\B(?=(\d{3})+$)/g, ","));
const amount = (v) => (/^-?\d+\.\d+$/.test(String(v)) ? grouped(v) : show(v));
const show = (v) => (v === null ? "empty" : typeof v === "object" ? JSON.stringify(v) : String(v));

function effectsView(effects) {
  const line = (t, knockOn) => {
    const keys = t.rows.map(([key]) => key).filter(Boolean);
    return el("tr", {},
      el("td", { textContent: t.table }),
      el("td", { textContent: t.action }),
      el("td", { className: "num", textContent: t.rows.length }),
      el("td", { textContent: keys.length ? keys.slice(0, 8).join(", ") + (keys.length > 8 ? " and more" : "") : "new" }),
      el("td", { textContent: knockOn ? "follows from a foreign key" : "the statement itself" }));
  };
  return el("div", { className: "scroll", tabIndex: 0 }, el("table", {},
    el("thead", {}, el("tr", {}, ...["Table", "Will be", "Rows", "Row keys", "Why"].map((h) => el("th", { textContent: h })))),
    el("tbody", {}, line(effects.direct, false), ...effects.knock_on.map((t) => line(t, true)))));
}

// Long SQL starts folded, so the answer stays in view.
function sqlView(sql) {
  const pre = highlight(sql);
  if (sql.length < 280) return pre;
  pre.classList.add("folded");
  const toggle = button("Show all of the SQL", () => {
    const folded = pre.classList.toggle("folded");
    toggle.textContent = folded ? "Show all of the SQL" : "Show less";
    toggle.ariaExpanded = String(!folded);
  }, "small quiet");
  toggle.ariaExpanded = "false";
  return el("div", {}, pre, toggle);
}

/* ---------- One run: understood, written, checked, then what happened ---------- */
const step = (title, tone, ...body) => el("li", { className: `step ${tone}` }, el("h3", { textContent: title }), el("div", {}, ...body));
const VERDICT = {
  answered: ["pass", "Allowed, read only"],
  applied: ["pass", "Approved and applied"],
  awaiting_approval: ["hold", "Changes data, so a second person must approve"],
  awaiting_answer: ["hold", "Waiting for you"],
  refused: ["stop", "Refused by the safety rules"],
  rejected: ["stop", "Rejected by a person"],
  expired: ["hold", "The approval expired"],
  stale: ["hold", "The data changed, so nothing was done"],
  failed: ["stop", "The database could not run it"],
  cannot_answer: ["stop", "Not answered"],
};

function render(item, run) {
  const steps = el("ol", { className: "steps" });
  // "Answered" without a result is a change that matched no rows.
  const nothing = run.status === "answered" && !run.result;
  const [tone, verdict] = nothing ? ["hold", "Nothing was changed"] : VERDICT[run.status] || ["", run.status];

  if (run.interpretation.length || run.answered.length) {
    steps.append(step("Understood as", "pass",
      el("ul", { className: "plain" },
        ...run.interpretation.map((t) => el("li", { textContent: t })),
        ...run.answered.map((a) => el("li", { textContent: `${a.question} ${a.answer}` })))));
  }
  if (run.sql) {
    const params = run.params.map((p) => `${p.name} = ${show(p.value)}`).join(", ");
    steps.append(step("SQL", tone,
      sqlView(run.sql),
      el("div", { className: "tools" }, copyButton("Copy SQL", run.sql), params ? el("span", { className: "muted", textContent: `with ${params}` }) : null),
      run.attempts.length ? el("details", { className: "problem" },
        el("summary", { textContent: `Corrected itself after ${run.attempts.length} failed ${run.attempts.length === 1 ? "try" : "tries"}` }),
        ...run.attempts.map((a) => el("p", { textContent: a.problem }))) : null));
  }
  steps.append(step("Safety check", tone,
    el("p", { className: "verdict", textContent: verdict }),
    run.message ? el("p", { textContent: run.message }) : null));

  if (run.status === "awaiting_answer" && run.clarification) steps.append(askBack(item, run));
  if (run.status === "awaiting_approval" && run.approval) {
    steps.append(step("Preview", "hold",
      effectsView(run.approval.effects),
      el("p", { className: "muted", textContent: `Nothing has changed yet. Expires ${new Date(run.approval.expires_at).toLocaleString()}.` }),
      el("div", { className: "choices" },
        button("Check status", () => act(item, () => api(`/v1/runs/${run.run_id}`))),
        me.role === "approver" ? button("Reject", () => act(item, () => api(`/v1/approvals/${run.run_id}`, { approve: false })), "danger") : null)));
  }
  if (run.result) steps.append(step("Result", "pass", resultView(run.result)));

  const meta = el("div", { className: "meta" },
    el("span", { textContent: run.spent.llm_calls ? `${run.spent.llm_calls} model ${run.spent.llm_calls === 1 ? "call" : "calls"}, ${run.spent.tokens.toLocaleString()} tokens` : "" }));
  if (run.status === "answered" && run.result) {
    meta.append(button("Report a wrong answer", (event) => reportForm(item, run, event.target), "small quiet"));
    lastAnswered = run;
    $("follow").hidden = false;
    $("follow-on").checked = true;
    $("follow-text").textContent = run.question;
  }
  item.replaceChildren(el("h2", { textContent: run.question }), steps, meta);
  if (run.status === "awaiting_approval") countApprovals();
}

function askBack(item, run) {
  const reply = (answer) => act(item, () => api(`/v1/runs/${run.run_id}/answer`, { answer }));
  const own = el("input", { placeholder: "Or say it in your own words", maxLength: 2000, required: true, ariaLabel: "Your own answer" });
  return step("Which one?", "hold",
    el("p", { textContent: run.clarification.question }),
    el("div", { className: "choices" }, ...run.clarification.options.map((o, i) => button(o, () => reply(String(i + 1))))),
    el("form", { className: "field", onsubmit: (e) => { e.preventDefault(); reply(own.value); } }, own, el("button", { textContent: "Send" })));
}

function reportForm(item, run, opener) {
  opener.hidden = true;
  const reason = el("input", { placeholder: "What is wrong with it?", required: true, maxLength: 2000, ariaLabel: "What is wrong" });
  const status = el("p", { className: "problem", role: "status" });
  const form = el("form", { className: "report" },
    el("div", { className: "field" }, reason, el("button", { textContent: "Send report" })), status);
  form.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api(`/v1/runs/${run.run_id}/report`, { reason: reason.value });
      form.replaceChildren(el("p", { className: "muted", textContent: "Reported. A reviewer will check it against the right query." }));
    } catch (error) { status.textContent = error.message; }
  };
  item.append(form);
  reason.focus();
}

// Runs a request for one run, with loading and error states in its place.
async function act(item, request, retry = true) {
  const question = item.querySelector("h2").textContent;
  const before = [...item.childNodes];
  item.setAttribute("aria-busy", "true");
  item.replaceChildren(el("h2", { textContent: question }),
    el("ol", { className: "steps" }, step("Working", "", el("div", { className: "wait" }), el("div", { className: "wait" }))));
  try {
    render(item, await request());
  } catch (error) {
    item.replaceChildren(el("h2", { textContent: question }),
      el("ol", { className: "steps" }, step("Problem", "stop", el("p", { className: "verdict", textContent: error.message }),
        el("div", { className: "choices" },
          retry ? button("Try again", () => act(item, request)) : button("Go back", () => item.replaceChildren(...before))))));
  } finally {
    item.removeAttribute("aria-busy");
  }
}

async function ask(question) {
  const after = lastAnswered && $("follow-on").checked ? lastAnswered.run_id : null;
  const item = el("li", { className: "run" }, el("h2", { textContent: question }));
  $("empty").hidden = true;
  $("runs").append(item);
  item.scrollIntoView({ block: "start" });
  $("send").disabled = true;
  await act(item, () => api("/v1/questions", { question, after }));
  $("send").disabled = false;
  item.scrollIntoView({ block: "nearest" });
}

/* ---------- Approvals ---------- */
async function loadApprovals() {
  const box = $("approvals");
  box.replaceChildren(el("div", { className: "wait" }));
  let waiting;
  try { waiting = await api("/v1/approvals"); }
  catch (error) {
    box.replaceChildren(el("p", { className: "notice", textContent: error.message }), button("Try again", loadApprovals));
    return;
  }
  $("approvals-count").textContent = waiting.length || "";
  if (!waiting.length) {
    box.replaceChildren(el("p", { className: "notice", textContent: "Nothing is waiting. A change someone asks for will appear here." }));
    return;
  }
  box.replaceChildren(...waiting.map((w) => {
    const status = el("p", { className: "error-text", role: "alert" });
    const decide = async (approve, node) => {
      node.disabled = true;
      try {
        const done = await api(`/v1/approvals/${w.run_id}`, { approve });
        const [tone, verdict] = VERDICT[done.status] || ["", done.status];
        node.closest(".run").replaceChildren(el("p", { className: `verdict ${tone}`, textContent: verdict }), el("p", { textContent: done.message }));
        countApprovals();
      } catch (error) { status.textContent = error.message; node.disabled = false; }
    };
    const own = w.requested_by === me.name;
    return el("section", { className: "run" },
      el("h2", { textContent: `Requested by ${w.requested_by}` }),
      highlight(w.sql),
      el("p", { className: "muted", textContent: Object.entries(w.params).map(([k, v]) => `${k} = ${show(v)}`).join(", ") }),
      effectsView(w.approval.effects),
      el("div", { className: "choices" },
        own ? el("span", { className: "muted", textContent: "Somebody else has to approve your change." })
            : button("Approve change", (e) => decide(true, e.target), "primary"),
        button(own ? "Withdraw" : "Reject", (e) => decide(false, e.target), "danger")),
      status);
  }));
}

async function countApprovals() {
  if (me?.role !== "approver") return;
  try { $("approvals-count").textContent = (await api("/v1/approvals")).length || ""; }
  catch { /* the Approvals view shows the error when opened */ }
}

function route() {
  const view = location.hash === "#approvals" && me?.role === "approver" ? "approvals" : "ask";
  $("view-ask").hidden = view !== "ask";
  $("view-approvals").hidden = view !== "approvals";
  for (const link of document.querySelectorAll("[data-view]")) {
    if (link.dataset.view === view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (view === "approvals") loadApprovals();
}

/* ---------- Sign in and out ---------- */
async function enter() {
  me = await api("/v1/me");
  $("signin").hidden = true;
  $("app").hidden = false;
  $("who-name").textContent = me.name;
  $("who-role").textContent = me.role;
  $("approvals-link").hidden = me.role !== "approver";
  $("approvals-count").textContent = "";
  route();
  countApprovals();
}

function signOut(message = "") {
  sessionStorage.removeItem(STORE);
  me = null;
  lastAnswered = null;
  $("runs").replaceChildren();
  $("approvals").replaceChildren();
  $("empty").hidden = false;
  $("follow").hidden = true;
  $("app").hidden = true;
  $("signin").hidden = false;
  $("signin-error").textContent = message;
  $("key").value = "";
  $("key").focus();
}

$("signin-form").onsubmit = async (e) => {
  e.preventDefault();
  sessionStorage.setItem(STORE, $("key").value.trim());
  try { await enter(); $("key").value = ""; }
  catch (error) { sessionStorage.removeItem(STORE); $("signin-error").textContent = error.status === 401 ? "That key was not recognised." : error.message; }
};
$("signout").onclick = () => signOut();
$("composer").onsubmit = (e) => {
  e.preventDefault();
  const question = $("question").value.trim();
  if (!question || $("send").disabled) return;
  $("question").value = "";
  ask(question);
};
$("question").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); }
};
for (const node of document.querySelectorAll("[data-q]")) node.onclick = () => ask(node.dataset.q);
window.onhashchange = route;

if (sessionStorage.getItem(STORE)) enter().catch(() => signOut());
else $("signin").hidden = false;
