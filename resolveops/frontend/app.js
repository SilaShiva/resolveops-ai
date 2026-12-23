/* ResolveOps AI console — build-free SPA. Every number rendered comes from
   the live API; nothing here is fabricated or hardcoded metrics. */

const state = { token: null, me: null, page: "command" };
const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  const res = await fetch(path, { ...opts, headers });
  if (res.status === 401) { signout(); throw new Error("unauthenticated"); }
  if (!res.ok) {
    let detail = res.statusText;
    try { const j = await res.json(); detail = j.detail || JSON.stringify(j); } catch {}
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json();
}

const money = (cents) => `$${(cents / 100).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const usd = (v) => `$${Number(v ?? 0).toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
const pct = (v) => v == null ? "—" : `${(v * 100).toFixed(1)}%`;
const when = (iso) => iso ? new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";

function statusPill(s) {
  const map = { resolved: "ok", open: "info", investigating: "info", awaiting_approval: "warn",
    escalated: "warn", rejected: "bad", blocked: "bad", approved: "info", executed: "ok",
    pending: "warn", expired: "muted" };
  return `<span class="pill ${map[s] || "muted"}">${esc(s)}</span>`;
}
function riskPill(r) {
  const map = { low: "ok", medium: "warn", high: "bad", critical: "crit" };
  return `<span class="pill ${map[r] || "muted"}">${esc(r)}</span>`;
}

// --------------------------------------------------------------------------
// Pages
// --------------------------------------------------------------------------

const PAGES = [
  { id: "command", label: "Command Center", roles: ["admin", "supervisor", "agent", "auditor"] },
  { id: "cases", label: "Investigation Workspace", roles: ["admin", "supervisor", "agent"] },
  { id: "approvals", label: "Approval Center", roles: ["admin", "supervisor"] },
  { id: "knowledge", label: "Knowledge", roles: ["admin", "supervisor", "agent", "auditor"] },
  { id: "mcp", label: "MCP Management", roles: ["admin", "supervisor", "agent", "auditor"] },
  { id: "evaluations", label: "Evaluation Studio", roles: ["admin", "supervisor", "auditor"] },
  { id: "observability", label: "Observability", roles: ["admin", "supervisor", "auditor"] },
  { id: "admin", label: "Administration", roles: ["admin"] },
];

function renderNav() {
  const role = state.me?.role || "agent";
  $("#nav").innerHTML = PAGES.filter(p => p.roles.includes(role))
    .map(p => `<button data-page="${p.id}" class="${state.page === p.id ? "active" : ""}">${p.label}</button>`).join("");
  $("#nav").onclick = (e) => {
    const b = e.target.closest("button[data-page]");
    if (b) { state.page = b.dataset.page; renderNav(); render(); }
  };
}

async function render() {
  const main = $("#main");
  main.innerHTML = `<div class="empty-state">Loading…</div>`;
  try {
    const pages = { command: pageCommand, cases: pageCases, approvals: pageApprovals,
      knowledge: pageKnowledge, mcp: pageMCP, evaluations: pageEvals,
      observability: pageObservability, admin: pageAdmin };
    main.innerHTML = await (pages[state.page] || pageCommand)();
    bindPage();
  } catch (e) {
    main.innerHTML = `<div class="card"><b>Error</b><div class="muted mt">${esc(e.message)}</div></div>`;
  }
}

// ---- Command Center ----
async function pageCommand() {
  const cc = await api("/api/analytics/command-center");
  const roi = await api("/api/analytics/business-impact");
  const cards = [
    { label: "Cases (30d)", value: cc.total_cases, sub: "from live DB" },
    { label: "Autonomous resolution", value: pct(cc.autonomous_resolution_rate), cls: cc.autonomous_resolution_rate >= .5 ? "ok" : "warn" },
    { label: "Pending approvals", value: cc.pending_approvals, cls: cc.pending_approvals ? "warn" : "ok" },
    { label: "SLA breaches", value: cc.sla_breaches, cls: cc.sla_breaches ? "bad" : "ok" },
    { label: "Escalations (30d)", value: cc.escalated_cases },
    { label: "Human hours saved", value: `${cc.human_hours_saved} h`, sub: "projected" },
    { label: "Est. cost savings", value: usd(cc.estimated_cost_savings_usd), sub: "projected" },
    { label: "AI cost (projected)", value: usd(cc.ai_cost_usd), sub: cc.provider },
  ];
  return `
  <h1>Operations Command Center</h1>
  <div class="page-sub">Live metrics from this tenant's database. Projections labeled.</div>
  <div class="grid cols-4">${cards.map(c => `
    <div class="stat"><div class="label">${c.label}</div>
      <div class="value ${c.cls || ""}">${c.value}</div>
      ${c.sub ? `<div class="sub">${esc(c.sub)}</div>` : ""}</div>`).join("")}
  </div>
  <h2>Business impact (projection over measured automation)</h2>
  <div class="grid cols-3">
    <div class="stat"><div class="label">AHT reduction</div><div class="value ok">${roi.aht_reduction_pct}%</div>
      <div class="sub">from ${roi.baseline.manual_handle_time_minutes} min baseline</div></div>
    <div class="stat"><div class="label">Net benefit (window)</div><div class="value">${usd(roi.net_operational_benefit_usd)}</div>
      <div class="sub">${esc(roi.label)}</div></div>
    <div class="stat"><div class="label">Projected annual benefit</div><div class="value">${usd(roi.projected_annual_benefit_usd)}</div>
      <div class="sub">break-even at ${pct(roi.break_even_automation_rate)} automation</div></div>
  </div>
  <h2>Cost per case: manual vs with ResolveOps</h2>
  <div class="card">${barChart([
    { label: "Manual baseline", value: roi.baseline.manual_cost_per_case_usd },
    { label: "With ResolveOps (proj.)",
      value: roi.total_cases ? (roi.gross_savings_usd - roi.net_operational_benefit_usd) / Math.max(1, roi.resolved_cases) : 0 },
  ])}</div>`;
}

function barChart(items) {
  const max = Math.max(...items.map(i => i.value), 0.0001);
  const W = 640, barH = 34, gap = 14;
  return `<svg class="chart" viewBox="0 0 ${W} ${items.length * (barH + gap) + 10}" width="100%">
    ${items.map((it, i) => {
      const w = Math.max(4, (it.value / max) * (W - 220));
      return `<g transform="translate(200, ${i * (barH + gap) + 8})">
        <text x="-10" y="${barH / 2 + 4}" text-anchor="end">${esc(it.label)}</text>
        <rect width="${w}" height="${barH}" rx="6" fill="url(#g${i % 2})" />
        <text x="${w + 8}" y="${barH / 2 + 4}">$${it.value.toFixed(2)}</text>
      </g>`;
    }).join("")}
    <defs>
      <linearGradient id="g0" x1="0" y1="0" x2="1" y2="0">
        <stop offset="0" stop-color="#5b8def"/><stop offset="1" stop-color="#7c5bef"/></linearGradient>
      <linearGradient id="g1" x1="0" y1="0" x2="1" y2="0">
        <stop offset="0" stop-color="#34c98e"/><stop offset="1" stop-color="#5b8def"/></linearGradient>
    </defs>
  </svg>`;
}

// ---- Investigation workspace ----
let selectedCase = null;
async function pageCases() {
  const data = await api("/api/cases?limit=50");
  const rows = data.cases.map(c => `
    <tr data-case="${c.id}" class="clickable" style="cursor:pointer">
      <td>${esc(c.id.slice(0, 14))}…</td>
      <td>${esc(c.subject.slice(0, 44))}</td>
      <td>${statusPill(c.status)}</td>
      <td class="muted">${esc(c.intent || "—")}</td>
      <td>${when(c.created_at)}</td></tr>`).join("");
  const detail = selectedCase ? await caseDetail(selectedCase) : `<div class="empty-state">Select a case</div>`;
  return `
  <h1>AI Investigation Workspace</h1>
  <div class="page-sub">Cases run through the live orchestrator. Traces are real execution records.</div>
  <div class="card"><form id="new-case" class="flex wrap">
    <input name="subject" placeholder="Subject" style="flex:1;min-width:200px" required>
    <input name="message" placeholder="Customer message (include order id like ord_meridian_000013)" style="flex:2;min-width:300px" required>
    <button class="primary">Create & Run</button></form></div>
  <div class="grid cols-2">
    <div class="card"><table><thead><tr><th>Case</th><th>Subject</th><th>Status</th><th>Intent</th><th>Created</th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    <div>${detail}</div>
  </div>`;
}

async function caseDetail(caseId) {
  const c = await api(`/api/cases/${caseId}`);
  const res = c.resolution || {};
  return `
  <div class="card">
    <div class="flex spread"><b>${esc(c.subject)}</b>${statusPill(c.status)}</div>
    <div class="muted mt">${esc(c.message)}</div>
    ${res.response ? `<div class="mt"><b>AI response:</b> ${esc(res.response)}</div>` : ""}
    ${res.justification ? `<div class="mt muted"><b>Justification:</b> ${esc(res.justification)}</div>` : ""}
    ${res.citations?.length ? `<div class="mt">${res.citations.map(x => `<span class="pill info">${esc(x)}</span>`).join(" ")}</div>` : ""}
    ${res.amount_cents ? `<div class="mt">Proposed amount: <b>${money(res.amount_cents)}</b></div>` : ""}
  </div>
  <div class="card"><h2 style="margin-top:0">Execution timeline</h2>
    <div class="timeline">${c.traces.map(t => `
      <div class="tl-item"><div class="tl-kind">${esc(t.step_kind)} · ${esc(t.component)}</div>
        <div class="tl-text">${esc(t.summary)}</div></div>`).join("") || '<div class="muted">No runs yet</div>'}
    </div></div>`;
}

function bindCases(root) {
  document.querySelectorAll("tr[data-case]").forEach(tr => {
    tr.onclick = () => { selectedCase = tr.dataset.case; render(); };
  });
  const form = $("#new-case");
  if (form) form.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    try {
      const c = await api("/api/cases", { method: "POST", body: JSON.stringify({
        subject: fd.get("subject"), message: fd.get("message") }) });
      const r = await api(`/api/cases/${c.case_id}/run`, { method: "POST" });
      selectedCase = c.case_id;
      render();
    } catch (err) { alert(err.message); }
  };
}

// ---- Approvals ----
async function pageApprovals() {
  const data = await api("/api/approvals");
  const rows = data.approvals.map(a => `
    <tr>
      <td>${esc(a.id.slice(0, 14))}…</td>
      <td>${esc(a.action_type)}</td>
      <td>${riskPill(a.risk_level)}</td>
      <td><b>${money(a.financial_impact_cents)}</b></td>
      <td>${esc((a.justification || "").slice(0, 60))}${(a.justification || "").length > 60 ? "…" : ""}</td>
      <td>${statusPill(a.status)}</td>
      <td>${a.status === "pending" ? `
        <button class="small primary" data-approve="${a.id}">Approve</button>
        <button class="small danger" data-reject="${a.id}">Reject</button>`
        : a.status === "approved" ? `<button class="small" data-execute="${a.id}">Execute</button>` : ""}
      </td>
    </tr>`).join("");
  return `
  <h1>Human Approval Center</h1>
  <div class="page-sub">Risk-based approvals. Tokens are bound to the exact action + params and single-use.</div>
  <div class="card"><table><thead><tr><th>ID</th><th>Action</th><th>Risk</th><th>Impact</th><th>Justification</th><th>Status</th><th></th></tr></thead>
  <tbody>${rows || '<tr><td colspan="7" class="muted">No approvals</td></tr>'}</tbody></table></div>`;
}

// ---- Knowledge ----
async function pageKnowledge() {
  const docs = await api("/api/knowledge/documents");
  const rows = docs.documents.map(d => `
    <tr><td>${esc(d.policy_key)}</td><td>v${d.version}</td><td>${esc(d.title.slice(0, 44))}</td>
    <td>${d.superseded ? '<span class="pill muted">superseded</span>' : '<span class="pill ok">current</span>'}</td>
    <td>${d.restricted ? '<span class="pill crit">restricted</span>' : '<span class="pill info">all roles</span>'}</td>
    <td class="muted">${when(d.effective_from)}</td></tr>`).join("");
  return `
  <h1>Knowledge Management</h1>
  <div class="page-sub">Versioned policy documents with effective dates, access control, and retrieval testing.</div>
  <div class="card"><h2 style="margin-top:0">Retrieval test</h2>
    <form id="rt" class="flex wrap"><input name="q" placeholder="e.g. refund window duplicate" style="flex:2;min-width:240px" required>
    <button class="primary">Search (hybrid RRF)</button></form>
    <div id="rt-results" class="mt"></div></div>
  <div class="card"><table><thead><tr><th>Key</th><th>Ver</th><th>Title</th><th>Status</th><th>Access</th><th>Effective</th></tr></thead>
  <tbody>${rows}</tbody></table></div>`;
}

// ---- MCP ----
async function pageMCP() {
  const data = await api("/api/mcp/servers");
  const cards = data.servers.map(s => `
    <div class="stat"><div class="label">resolveops-${esc(s.name)}</div>
      <div class="value ok">connected</div><div class="sub">${s.tool_count} tools: ${esc(s.tools.join(", "))}</div></div>`).join("");
  return `
  <h1>MCP Management</h1>
  <div class="page-sub">Live tool discovery over real MCP client sessions (SDK 2.4.1, in-memory transport).</div>
  <div class="grid cols-3">${cards}</div>`;
}

// ---- Evaluations ----
async function pageEvals() {
  const data = await api("/api/evaluations/latest");
  if (!data.run_id) return `<h1>Evaluation Studio</h1><div class="card">No evaluation runs yet. Run: <pre class="code">python -m resolveops.evaluations.runner</pre></div>`;
  const rows = data.results.map(r => `
    <tr><td>${esc(r.suite)}</td><td>${r.cases}</td><td class="${r.pass_rate >= .9 ? "ok" : r.pass_rate >= .7 ? "warn" : "bad"}"><b>${pct(r.pass_rate)}</b></td>
    <td>${esc(r.threshold)}</td><td>${r.pass_rate >= r.threshold ? '<span class="pill ok">PASS</span>' : '<span class="pill bad">FAIL</span>'}</td></tr>`).join("");
  return `
  <h1>Evaluation Studio</h1>
  <div class="page-sub">Run: <code>${esc(data.run_id)}</code> · dataset v${data.dataset_version} · provider: ${esc(data.provider)}</div>
  <div class="card"><table><thead><tr><th>Suite</th><th>Cases</th><th>Pass rate</th><th>Gate</th><th>Status</th></tr></thead>
  <tbody>${rows}</tbody></table></div>
  <div class="card"><b>Notes</b><div class="muted mt">${esc(data.notes || "")}</div></div>`;
}

// ---- Observability ----
async function pageObservability() {
  const tr = await api("/api/observability/traces?limit=200");
  const au = await api("/api/observability/audit?limit=100");
  const cost = tr.traces.reduce((s, t) => s + (t.cost_usd_micro || 0), 0);
  const tokens = tr.traces.reduce((s, t) => s + (t.token_in || 0) + (t.token_out || 0), 0);
  const byKind = {};
  tr.traces.forEach(t => byKind[t.step_kind] = (byKind[t.step_kind] || 0) + 1);
  const securityEvents = au.events.filter(e => e.severity === "security");
  return `
  <h1>Observability Center</h1>
  <div class="grid cols-4">
    <div class="stat"><div class="label">Trace spans</div><div class="value">${tr.traces.length}</div></div>
    <div class="stat"><div class="label">Tokens (mock estimate)</div><div class="value">${tokens.toLocaleString()}</div></div>
    <div class="stat"><div class="label">Cost (projected)</div><div class="value">${usd(cost / 1e6)}</div></div>
    <div class="stat"><div class="label">Security events</div><div class="value ${securityEvents.length ? "bad" : "ok"}">${securityEvents.length}</div></div>
  </div>
  <h2>Trace spans by kind</h2>
  <div class="card flex wrap">${Object.entries(byKind).map(([k, v]) =>
    `<span class="pill info">${esc(k)}: ${v}</span>`).join(" ")}</div>
  <h2>Recent audit events (security)</h2>
  <div class="card"><table><thead><tr><th>Time</th><th>Actor</th><th>Event</th><th>Detail</th></tr></thead><tbody>
    ${securityEvents.slice(0, 20).map(e => `<tr><td>${when(e.created_at)}</td><td>${esc(e.actor)}</td>
      <td>${esc(e.event_type)}</td><td class="muted">${esc((e.payload?.message || "").slice(0, 70))}</td></tr>`).join("")
      || '<tr><td colspan="4" class="muted">None</td></tr>'}
  </tbody></table></div>`;
}

// ---- Admin ----
async function pageAdmin() {
  const t = await api("/api/admin/tenants");
  const rows = t.tenants.map(x => `
    <tr><td>${esc(x.name)}</td><td class="muted">${esc(x.slug)}</td>
    <td><pre class="code" style="margin:0">${esc(JSON.stringify(x.config, null, 1))}</pre></td></tr>`).join("");
  return `
  <h1>Administration</h1>
  <div class="page-sub">Tenants and their policy configuration — onboarding a new customer is config-only.</div>
  <div class="card"><table><thead><tr><th>Tenant</th><th>Slug</th><th>Config</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

// ---- page-specific binding ----
function bindPage() {
  bindCases(document);
  document.querySelectorAll("[data-approve]").forEach(b => b.onclick = () => decide(b.dataset.approve, "approve"));
  document.querySelectorAll("[data-reject]").forEach(b => b.onclick = () => decide(b.dataset.reject, "reject"));
  document.querySelectorAll("[data-execute]").forEach(b => b.onclick = () => execute(b.dataset.execute));
  const rt = $("#rt");
  if (rt) rt.onsubmit = async (e) => {
    e.preventDefault();
    const q = new FormData(rt).get("q");
    const r = await api(`/api/knowledge/retrieval-test?query=${encodeURIComponent(q)}`);
    $("#rt-results").innerHTML = r.hits.map(h => `
      <div class="tl-item"><span class="pill info">${esc(h.citation)}</span>
      ${h.superseded ? '<span class="pill muted">superseded</span>' : ""}
      <div class="muted mt" style="font-size:12px">${esc(h.content.slice(0, 220))}…</div></div>`).join("") || '<div class="muted">No hits</div>';
  };
}

async function decide(id, decision) {
  try {
    const r = await api(`/api/approvals/${id}/decide`, { method: "POST", body: JSON.stringify({ decision }) });
    if (r.token) sessionStorage.setItem(`appr_${id}`, r.token); // server returns token once
    render();
  } catch (e) { alert(e.message); }
}
async function execute(id) {
  try {
    const r = await api(`/api/approvals/${id}/execute`, { method: "POST" });
    alert(r.success ? `Executed: ${r.transaction_id}` : `Refused: ${r.reason || JSON.stringify(r)}`);
    render();
  } catch (e) { alert(e.message); }
}

// --------------------------------------------------------------------------
// Auth lifecycle
// --------------------------------------------------------------------------

async function signout() {
  state.token = null; state.me = null;
  sessionStorage.removeItem("ro_token");
  $("#user-box").classList.add("hidden");
  $("#login-form").classList.remove("hidden");
  $("#nav").innerHTML = "";
  $("#main").innerHTML = `<div class="empty-state">Sign in to begin</div>`;
}

$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  try {
    const body = new URLSearchParams({ username: fd.get("email"), password: fd.get("password") });
    const res = await fetch("/api/auth/token", { method: "POST", body });
    if (!res.ok) throw new Error("invalid credentials");
    const data = await res.json();
    state.token = data.access_token;
    state.me = { role: data.role, tenant_id: data.tenant_id };
    sessionStorage.setItem("ro_token", data.access_token);
    state.me = await api("/api/me");
    $("#user-email").textContent = state.me.email;
    $("#user-role").textContent = `${state.me.role} @ ${state.me.tenant_id.replace("tenant_", "")}`;
    $("#user-box").classList.remove("hidden");
    $("#login-form").classList.add("hidden");
    $("#provider-banner").classList.remove("hidden");
    renderNav();
    state.page = PAGES.find(p => p.roles.includes(state.me.role)).id;
    render();
  } catch (err) { alert(err.message); }
};

// restore session
(async () => {
  const tok = sessionStorage.getItem("ro_token");
  if (!tok) return;
  state.token = tok;
  try {
    state.me = await api("/api/me");
    $("#user-email").textContent = state.me.email;
    $("#user-role").textContent = `${state.me.role} @ ${state.me.tenant_id.replace("tenant_", "")}`;
    $("#user-box").classList.remove("hidden");
    $("#login-form").classList.add("hidden");
    $("#provider-banner").classList.remove("hidden");
    renderNav();
    render();
  } catch { signout(); }
})();

$("#logout").onclick = signout;
