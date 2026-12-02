const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state = {scenarios: [], running: null, busy: false, plans: [], events: []};
const HOSTS = [['frontend','Frontend','Nginx · web tier'], ['backend','Backend','FastAPI · app tier'], ['database','Database','PostgreSQL · data tier']];

/* ---------------- helpers ---------------- */
const operator = () => $('operator').value.trim();
function needOperator() {
  if (operator()) return true;
  $('operator').classList.add('need'); $('operator').focus();
  toast('Enter your name (top right) so the audit trail knows who did this.', 'error');
  return false;
}
async function api(url, method = 'GET') {
  const r = await fetch(url, {method, cache: 'no-store',
    headers: {'Content-Type': 'application/json', 'X-Operator': method === 'POST' ? operator() : ''},
    body: method === 'POST' && url.includes('/approve') ? JSON.stringify({approved: true}) : undefined});
  const body = await r.json().catch(() => ({detail: r.statusText}));
  if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
  return body;
}
function toast(msg, type = '') {
  const t = $('toast'); t.textContent = msg; t.className = `toast show ${type}`;
  clearTimeout(toast.h); toast.h = setTimeout(() => t.className = 'toast', 3500);
}
function event(msg, level = 'info') {
  state.events.unshift({msg, level, time: new Date().toLocaleTimeString()});
  state.events = state.events.slice(0, 50);
  $('tlCount').textContent = `${state.events.length} events`;
  $('timeline').innerHTML = state.events.map(e =>
    `<div class="line ${e.level}"><span class="m"></span><div><p>${esc(e.msg)}</p><small>${e.time}</small></div></div>`).join('');
}
function stage(active, done = [], fail = null) {
  [...$('stages').children].forEach((el, i) => {
    el.className = 'st' + (i === active ? ' active' : '') + (done.includes(i) ? ' done' : '') + (i === fail ? ' fail' : '');
  });
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
const dur = s => s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${(s / 3600).toFixed(1)} h`;

/* ---------------- status + header ---------------- */
async function loadStatus() {
  try {
    const s = await api('/api/status');
    const chip = (ok, label) => `<span class="chip ${ok ? 'ok' : 'bad'}"><i></i>${esc(label)}</span>`;
    $('chips').innerHTML = chip(s.zabbix, 'Zabbix') + chip(s.loki, 'Loki') + chip(s.prometheus, 'Prometheus')
      + chip(s.mistral, 'Mistral (T1)') + chip(s.groq, s.groq ? 'Groq (T2)' : 'Groq off');
    $('shopLink').href = s.shop_url;
    [$('grafanaLink'), $('grafanaLink2')].forEach(a => a.href = s.grafana_url);
    if (!$('grafanaFrame').src && /\/d\//.test(s.grafana_url)) $('grafanaFrame').src = s.grafana_url + '?kiosk&theme=dark&refresh=30s';
    if (!/\/d\//.test(s.grafana_url)) $('grafanaCard').style.display = 'none';
  } catch (e) { /* keep last */ }
}

/* ---------------- servers (Zabbix) ---------------- */
const hist = {rps: [], p95: [], err: [], Frontend: [], Backend: [], Database: []};
const push = (k, v) => { hist[k].push(v ?? 0); if (hist[k].length > 60) hist[k].shift(); };

async function loadServers() {
  try {
    const o = await api('/api/overview');
    let peak = 0;
    $('servers').innerHTML = HOSTS.map(([key, name, role]) => {
      const s = o.servers[key] || {}, m = s.metrics || {};
      const v = k => m[k]?.value ?? null;
      const cpu = v('cpu_utilization'); peak = Math.max(peak, cpu || 0); push(name, cpu);
      const stressed = cpu > 85 || v('memory_utilization') > 90 || v('disk_utilization') > 90;
      const label = s.status !== 'HEALTHY' ? (s.status || 'UNKNOWN') : stressed ? 'UNDER STRESS' : 'HEALTHY';
      const meter = (lbl, x) => `<div class="meter"><span class="muted">${lbl}</span>
        <div class="bar"><i class="${x > 85 ? 'hot' : ''}" style="width:${Math.min(100, x || 0)}%"></i></div>
        <b>${x == null ? '—' : x.toFixed(1) + '%'}</b></div>`;
      return `<div class="card server"><div class="server-top"><div><h3>${name}</h3><span class="note">${role}</span></div>
        <span class="badge ${label === 'HEALTHY' ? '' : 'bad'}">${esc(label)}</span></div>
        ${meter('CPU', cpu)}${meter('Memory', v('memory_utilization'))}${meter('Disk', v('disk_utilization'))}</div>`;
    }).join('');
    tile('t_cpu', `${peak.toFixed(1)}<small> %</small>`, peak > 85);
  } catch (e) {
    $('servers').innerHTML = `<div class="card server"><div class="empty">Zabbix unreachable: ${esc(e.message)}. Is Docker Desktop running?</div></div>`;
  }
}

/* ---------------- shop metrics (Prometheus) ---------------- */
function tile(id, html, alert) { $(id).querySelector('.v').innerHTML = html; $(id).classList.toggle('alert', !!alert); }

async function loadMetrics() {
  try {
    const d = await api('/api/metrics'), m = d.metrics || {};
    const rps = m.requests_per_second, p95 = m.latency_p95_seconds, err = m.error_ratio_5xx;
    tile('t_rps', (rps ?? 0).toFixed(1));
    tile('t_p95', p95 == null ? '—' : p95 < 1 ? `${Math.round(p95 * 1000)}<small> ms</small>` : `${p95.toFixed(2)}<small> s</small>`, p95 > 1);
    tile('t_err', `${((err ?? 0) * 100).toFixed(1)}<small> %</small>`, err > 0.05);
    push('rps', rps); push('p95', p95 == null ? 0 : p95 * 1000); push('err', (err ?? 0) * 100);
    const c = $('shopChip');
    c.className = 'chip ' + (d.shop_healthy ? 'ok' : 'bad');
    c.lastChild.textContent = d.shop_healthy ? 'Shop healthy' : 'Shop down';
    drawCharts();
  } catch (e) { /* keep last */ }
}

function drawLine(canvas, series) {
  const dpr = devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight, pad = 6;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const c = canvas.getContext('2d'); c.scale(dpr, dpr); c.clearRect(0, 0, w, h);
  c.strokeStyle = 'rgba(255,255,255,.06)';
  for (let i = 1; i < 4; i++) { c.beginPath(); c.moveTo(0, h * i / 4); c.lineTo(w, h * i / 4); c.stroke(); }
  for (const s of series) {
    const d = s.data; if (d.length < 2) continue;
    const max = s.max || Math.max(...d, 0.001), step = w / (d.length - 1);
    c.beginPath();
    d.forEach((v, i) => { const y = h - pad - Math.min(v, max) / max * (h - 2 * pad); i ? c.lineTo(i * step, y) : c.moveTo(0, y); });
    c.strokeStyle = s.color; c.lineWidth = 2; c.stroke();
  }
}
function drawCharts() {
  drawLine($('ch_traffic'), [{data: hist.rps, color: '#5b8cff'}, {data: hist.p95, color: '#f5b53d'}]);
  drawLine($('ch_cpu'), [{data: hist.Frontend, color: '#5b8cff', max: 100}, {data: hist.Backend, color: '#8b5cff', max: 100},
                         {data: hist.Database, color: '#2fd480', max: 100}]);
  drawLine($('ch_err'), [{data: hist.err, color: '#ff5d6c', max: Math.max(10, ...hist.err)}]);
}

/* ---------------- logs (Loki) ---------------- */
async function loadLogs() {
  try {
    const rows = (await api('/api/logs?minutes=15&limit=40')).logs || [];
    $('logs').innerHTML = rows.length ? rows.slice(-25).reverse().map(r => {
      const bad = /error|fail|critical|refused|timeout|exited|killed|\s5\d\d\s/i.test(r.line || '');
      return `<div class="line ${bad ? 'err' : ''}"><span class="m"></span><div><p>${esc(r.line)}</p>
        <small>${esc(r.host || r.job || 'log')} · ${esc(r.timestamp || '')}</small></div></div>`;
    }).join('') : '<div class="empty">No log lines in the last 15 minutes.</div>';
  } catch (e) { $('logs').innerHTML = `<div class="empty">Loki unreachable: ${esc(e.message)}</div>`; }
}

/* ---------------- SLO, post-mortems, audit trail ---------------- */
async function loadSlo() {
  try {
    const s = await api('/api/slo');
    if (s.error) { $('sloNote').textContent = s.error; return; }
    const avail = s.availability_percent, left = s.budget_remaining_percent, b = s.burn_rate;
    const cls = (bad, warn) => bad ? 'bad' : warn ? 'warn' : 'good';
    $('slo_avail').textContent = avail.toFixed(3) + '%';
    $('slo_avail').className = 'v ' + cls(avail < 99.9, avail < 99.95);
    $('slo_budget').textContent = left.toFixed(1) + '%';
    $('slo_budget').className = 'v ' + cls(left < 25, left < 60);
    $('slo_bar').style.width = Math.max(0, Math.min(100, left)) + '%';
    $('slo_bar').className = left < 25 ? 'hot' : '';
    $('slo_down').textContent = `${dur(s.downtime_seconds)} down of ${dur(s.budget_seconds)} allowed`;
    $('slo_burn').textContent = `${b['1h'] ?? 0}× / ${b['5m'] ?? 0}×`;
    $('slo_burn').className = 'v ' + cls((b['1h'] ?? 0) > 14.4, (b['1h'] ?? 0) > 1);
    $('slo_alert').textContent = s.alert === 'PAGE' ? '🔴 PAGE' : s.alert === 'WARN' ? '🟠 WARN' : '🟢 OK';
    $('sloNote').textContent = `measured over ${dur(s.measured_seconds)} so far (probe every 15 s through nginx)`;
  } catch (e) { $('sloNote').textContent = 'SLO unavailable: ' + e.message; }
}
async function loadReports() {
  try {
    const rows = (await api('/api/postmortems')).postmortems;
    if (rows.length) $('postmortems').innerHTML = rows.map(r => `<div class="entry"><div>
        <b>${esc(r.title)}</b><br><small>${new Date(r.resolved_at).toLocaleString()} · approved by ${esc(r.approved_by)}</small></div>
        <div><span class="res ${r.status === 'RECOVERED' ? 'good' : 'bad'}">${esc(r.status)}</span><br>
        <a href="/api/postmortems/${r.id}">📄 download</a></div></div>`).join('');
  } catch (e) { /* keep last */ }
}
async function loadAudit() {
  try {
    const rows = (await api('/api/audit?limit=40')).entries;
    if (rows.length) $('audit').innerHTML = rows.map(r => `<div class="entry"><div>
        <b>${esc(r.operator)}</b> ${esc(r.action)}${r.target ? ` → ${esc(r.target)}` : ''}<br>
        <small>${new Date(r.at).toLocaleTimeString()} · ${esc(r.source)}${r.detail ? ' · ' + esc(r.detail.slice(0, 90)) : ''}</small></div>
        <span class="res ${/RECOVERED|OK|healthy|T0|T1|T2/.test(r.result) ? 'good' : 'bad'}">${esc(r.result)}</span></div>`).join('');
  } catch (e) { /* keep last */ }
}
const refreshRecords = () => { loadReports(); loadAudit(); };

/* ---------------- user load simulator ---------------- */
function showLoad(s) {
  $('ld_users').textContent = s.users;
  $('ld_rps').textContent = s.rps.toFixed(1);
  $('ld_req').textContent = s.requests.toLocaleString();
  $('ld_err').textContent = s.errors; $('ld_err').className = 'v' + (s.errors ? ' bad' : '');
  $('ld_left').textContent = s.users ? `${Math.floor(s.seconds_left / 60)}:${String(s.seconds_left % 60).padStart(2, '0')}` : '—';
  document.querySelectorAll('[data-users]').forEach(b => b.classList.toggle('on', +b.dataset.users === s.users && s.users > 0));
}
async function loadLoad() { try { showLoad(await api('/api/load')); } catch (e) { /* keep last */ } }
async function setLoad(users) {
  if (!needOperator()) return;
  try {
    showLoad(await api(`/api/load?users=${users}`, 'POST'));
    event(users ? `${operator()} started ${users} simulated users.` : `${operator()} stopped the user load.`, 'warning');
    toast(users ? `${users} virtual shoppers are browsing the shop.` : 'User load stopped.', 'success');
    loadAudit();
  } catch (e) { toast(e.message, 'error'); }
}
document.querySelectorAll('[data-users]').forEach(b => b.onclick = () => setLoad(+b.dataset.users));

/* ---------------- scenarios ---------------- */
function renderScenarios() {
  $('scenarios').innerHTML = state.scenarios.map(s => `
    <div class="scn ${state.running === s.id ? 'running' : ''}">
      <div class="cat">${esc(s.category)} · ${esc(s.server)}</div><h3>${esc(s.title)}</h3>
      <p>${esc(s.description)}</p>
      <div class="fix">expected fix: <code>${esc(s.fix)}</code></div>
      <div class="btns"><button class="btn primary sm" data-launch="${s.id}" ${state.busy ? 'disabled' : ''}>⚡ Launch</button>
        <button class="btn sm" data-restore="${s.id}" ${state.busy ? 'disabled' : ''}>↺ Undo</button></div>
    </div>`).join('');
  document.querySelectorAll('[data-launch]').forEach(b => b.onclick = () => launch(b.dataset.launch));
  document.querySelectorAll('[data-restore]').forEach(b => b.onclick = () => restore(b.dataset.restore));
  $('investigateBtn').disabled = $('restoreAll').disabled = state.busy;
}
function setBusy(on, id = state.running) {
  state.busy = on; state.running = id; renderScenarios();
  if (!on) refreshRecords();
}

async function launch(id) {
  if (state.busy || !needOperator()) return;
  const s = state.scenarios.find(x => x.id === id);
  setBusy(true, id); stage(0);
  event(`${operator()} launched scenario: ${s.title}`, 'warning');
  $('agent').innerHTML = `<div class="empty">Injecting <b>${esc(s.title)}</b> on ${esc(s.server)}…</div>`;
  try {
    const inj = await api(`/api/scenarios/${id}/inject`, 'POST');
    if (!inj.ok) throw new Error(inj.error || 'inject command failed');
    event(`Fault injected on ${s.server}.`, 'critical');
    for (let n = inj.settle_seconds; n > 0; n--) {
      $('agent').innerHTML = `<div class="empty">Fault injected. Letting monitoring see it, investigating in <span class="countdown">${n}s</span>…</div>`;
      await sleep(1000);
    }
    await investigate(true);
  } catch (e) {
    stage(0, [], 0);
    $('agent').innerHTML = `<div class="banner warn"><b>Launch failed.</b> ${esc(e.message)}</div>`;
    event(`Launch failed: ${e.message}`, 'critical'); toast(e.message, 'error');
  } finally { setBusy(false); }
}

async function investigate(fromLaunch = false) {
  if (!fromLaunch && (state.busy || !needOperator())) return;
  if (!fromLaunch) setBusy(true, null);
  stage(1, [0]);
  event('Agent collecting evidence over SSH, Prometheus, Zabbix and Loki…');
  $('agent').innerHTML = '<div class="empty">Observing all three servers and reasoning… (usually 10–40 s)</div>';
  try {
    const d = await api('/api/agent/investigate', 'POST');
    const diag = d.diagnosis || {}, findings = diag.findings || [];
    state.plans = d.plans || [];
    const fixes = state.plans.filter(p => p.approval_required);
    stage(fixes.length ? 4 : 5, fixes.length ? [0, 1, 2, 3] : [0, 1, 2, 3, 4, 5]);
    $('agent').innerHTML = `
      <div class="diag"><span class="tier">${esc(d.tier)}</span>
        <h3>${findings.length ? `${findings.length} finding${findings.length > 1 ? 's' : ''}` : 'No problem found'}</h3>
        <p class="muted" style="margin:6px 0 0">${esc(d.summary)}</p>
        ${findings.map(f => `<div class="finding"><b>${esc(f.title)}</b><p>${esc(f.summary)}</p></div>`).join('')}
        <div class="meta">model: ${esc(d.model)}${d.duration_seconds ? ` · ${d.duration_seconds}s` : ''}</div>
        ${(d.warnings || []).filter(w => w.includes('discarded')).map(w =>
          `<div class="meta">🛡 Grounding check: ${esc(w)}</div>`).join('')}</div>
      ${fixes.map(p => `<div class="plan"><b>Proposed fix: ${esc(p.action_label)}</b>
        <p>${esc(p.explanation)}</p><div class="note" style="margin-bottom:10px">target <b>${esc(p.affected_host)}</b> · action <code>${esc(p.action_id)}</code></div>
        <button class="btn good" data-approve="${p.plan_id}">✓ Approve &amp; fix</button></div>`).join('')}
      ${!fixes.length && findings.length ? '<div class="banner warn"><b>No safe automatic fix.</b> This needs a human to look at it.</div>' : ''}
      <div id="result"></div>`;
    document.querySelectorAll('[data-approve]').forEach(b => b.onclick = () => approve(b.dataset.approve, b));
    event(findings.length ? `Diagnosis (${d.tier}): ${findings[0].title}` : 'Agent: no problem found.', findings.length ? 'warning' : 'info');
  } catch (e) {
    stage(1, [0], 1);
    $('agent').innerHTML = `<div class="banner warn"><b>Investigation failed.</b> ${esc(e.message)}</div>`;
    event(`Investigation failed: ${e.message}`, 'critical');
  } finally { if (!fromLaunch) setBusy(false); }
}

async function approve(planId, btn) {
  if (state.busy || !needOperator()) return;
  setBusy(true);
  btn.disabled = true; btn.textContent = 'Fixing and verifying…';
  stage(5, [0, 1, 2, 3, 4]);
  const plan = state.plans.find(p => p.plan_id === planId);
  event(`${operator()} approved ${plan.action_id} on ${plan.affected_host}.`, 'warning');
  try {
    const r = await api(`/api/agent/plans/${planId}/approve`, 'POST');
    const ok = r.status === 'RECOVERED';
    stage(5, ok ? [0, 1, 2, 3, 4, 5] : [0, 1, 2, 3, 4], ok ? null : 5);
    $('result').innerHTML = `<div class="banner ${ok ? 'good' : 'warn'}"><b>${ok ? '✓ Fixed and verified' : '! Not verified'}</b>
      ${esc(r.execution?.description || '')} · checked ${r.verification?.attempts ?? 0}×, shop health ${ok ? 'OK' : 'not OK yet'}.
      ${r.postmortem_url ? `<div style="margin-top:8px"><a class="btn sm" href="${r.postmortem_url}">📄 Download post-mortem</a></div>` : ''}</div>`;
    btn.remove();
    event(ok ? 'Recovery verified: the shop is healthy again. Post-mortem written.' : `Result: ${r.status}.`, ok ? 'info' : 'critical');
    toast(ok ? 'Fixed and verified.' : 'Action ran, but recovery is not verified.', ok ? 'success' : 'error');
    state.running = null;
  } catch (e) {
    btn.disabled = false; btn.textContent = 'Retry';
    event(`Fix failed: ${e.message}`, 'critical'); toast(e.message, 'error');
  } finally { setBusy(false); }
}

async function restore(id) {
  if (state.busy || !needOperator()) return;
  setBusy(true);
  try { await api(`/api/scenarios/${id}/restore`, 'POST'); event('Scenario undone.'); toast('Undone.', 'success'); }
  catch (e) { toast(e.message, 'error'); }
  finally { setBusy(false, null); stage(-1); }
}

async function restoreAll() {
  if (state.busy || !needOperator()) return;
  setBusy(true);
  $('restoreAll').textContent = 'Restoring…';
  event('Restoring every tier (database → backend → nginx)…', 'warning');
  try {
    const r = await api('/api/scenarios/restore-all', 'POST');
    event(r.shop_healthy ? 'Everything restored, shop healthy.' : 'Restored; shop is still starting up.', r.shop_healthy ? 'info' : 'warning');
    toast(r.shop_healthy ? 'Everything restored.' : 'Restored; shop still starting.', r.shop_healthy ? 'success' : 'error');
  } catch (e) { toast(e.message, 'error'); }
  finally { $('restoreAll').textContent = '↺ Restore everything'; setBusy(false, null); stage(-1); }
}

/* ---------------- boot ---------------- */
try { $('operator').value = localStorage.getItem('operator') || ''; } catch (e) {}
$('operator').oninput = () => { $('operator').classList.remove('need'); try { localStorage.setItem('operator', operator()); } catch (e) {} };
$('investigateBtn').onclick = () => investigate();
$('restoreAll').onclick = restoreAll;
api('/api/scenarios').then(d => { state.scenarios = d.scenarios; renderScenarios(); });
loadStatus(); loadServers(); loadMetrics(); loadLogs(); loadSlo(); refreshRecords(); loadLoad();
setInterval(loadLoad, 2000);
setInterval(loadMetrics, 3000);
setInterval(loadServers, 10000);
setInterval(loadLogs, 5000);
setInterval(loadSlo, 15000);
setInterval(refreshRecords, 10000);
setInterval(loadStatus, 30000);
