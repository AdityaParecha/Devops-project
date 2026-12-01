const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state = { scenarios: [], filter: 'All', running: null, plans: [], busy: false, events: [], series: {}, lastMetrics: null, beforeMetrics: null, watcherKey: null, watcherEnabled: true, autoHeal: false, lastAutoHealAt: null };

/* ---------------- toast ---------------- */
function toast(msg, type='info'){
  const el=$('toast'); el.textContent=msg; el.className=`toast show ${type}`;
  clearTimeout(toast.t); toast.t=setTimeout(()=>el.className='toast',3600);
}

/* ---------------- token + fetch ---------------- */
function token(){ try{ return localStorage.getItem('agentToken')||''; }catch(e){ return ''; } }
async function api(url, opts={}){
  const action=(opts.method||'GET').toUpperCase()!=='GET';
  let r=await send(url,opts, action?token():'');
  if(r.status===401 && action){
    const t=prompt('Agent API token (AGENT_API_TOKEN in .env):')||'';
    try{ localStorage.setItem('agentToken',t); }catch(e){}
    r=await send(url,opts,t);
  }
  const body=await r.json().catch(()=>({detail:r.statusText}));
  if(!r.ok) throw new Error(body.detail||body.error||`HTTP ${r.status}`);
  return body;
}
function send(url,opts,tok){
  return fetch(url,{cache:'no-store',...opts,headers:{'Content-Type':'application/json',...(tok?{'X-Agent-Token':tok}:{}),...(opts.headers||{})}});
}

/* ---------------- timeline ---------------- */
function event(msg, level='info'){
  state.events.unshift({msg, level, time:new Date().toLocaleTimeString()});
  state.events=state.events.slice(0,40);
  $('tlCount').textContent=`${state.events.length} events`;
  $('tl').innerHTML=state.events.map(e=>`<div class="tl-item ${e.level}"><span class="d"></span><div><small>${e.time}</small><p>${esc(e.msg)}</p></div></div>`).join('');
}

/* ---------------- stage ---------------- */
function stage(active, done=[], fail=null){
  document.querySelectorAll('#stage .st').forEach((el,i)=>{
    el.classList.toggle('active', i===active);
    el.classList.toggle('done', done.includes(i));
    el.classList.toggle('fail', i===fail);
  });
}

/* ---------------- scenarios ---------------- */
async function loadScenarios(){
  const data=await api('/api/demo/scenarios');
  state.scenarios=data.scenarios||[];
  $('scnNote').textContent=`${state.scenarios.length} scenarios`;
  const cats=['All',...[...new Set(state.scenarios.map(s=>s.category))]];
  $('filters').innerHTML=cats.map(c=>`<span class="chip ${c===state.filter?'on':''}" data-c="${esc(c)}">${esc(c)}</span>`).join('');
  document.querySelectorAll('.chip').forEach(ch=>ch.onclick=()=>{state.filter=ch.dataset.c;renderScenarios();
    document.querySelectorAll('.chip').forEach(x=>x.classList.toggle('on',x===ch));});
  renderScenarios();
}
function renderScenarios(){
  const list=state.scenarios.filter(s=>state.filter==='All'||s.category===state.filter);
  $('scnGrid').innerHTML=list.map(s=>`
    <div class="scn ${state.running===s.id?'running':''}" data-id="${esc(s.id)}">
      <div class="scn-top"><div class="scn-ic">${esc(s.icon||'●')}</div>
        <div><div class="cat">${esc(s.category)}</div><h3>${esc(s.title)}</h3></div></div>
      <p>${esc(s.description)}</p>
      <div class="scn-foot"><span class="sev ${esc(s.severity)}">${esc(s.severity)}</span>
        <span style="display:flex;gap:6px">
          <button class="btn primary sm launch" data-id="${esc(s.id)}" ${state.busy?'disabled':''}>⚡ Launch</button>
          <button class="btn ghost sm restore" data-id="${esc(s.id)}" ${state.busy?'disabled':''}>↺ Restore</button>
        </span></div>
    </div>`).join('');
  document.querySelectorAll('.launch').forEach(b=>b.onclick=()=>launch(b.dataset.id));
  document.querySelectorAll('.restore').forEach(b=>b.onclick=()=>restoreOne(b.dataset.id));
}

/* ---------------- the main loop ---------------- */
async function launch(id){
  if(state.busy) return;
  const sc=state.scenarios.find(s=>s.id===id); if(!sc) return;
  state.busy=true; state.running=id; state.plans=[];
  renderScenarios();
  $('agentBody').innerHTML=`<div class="empty">Launching <b>${esc(sc.title)}</b>…</div>`;
  stage(0);
  event(`Launching scenario: ${sc.title}`,'warning');
  try{
    const inj=await api('/api/demo/inject',{method:'POST',body:JSON.stringify({scenario:id})});
    if(!inj.ok) throw new Error(inj.result?.error||'Injection command failed');
    event(`Fault injected on ${sc.server}.`,'critical');
    stage(1,[0]);
    await countdown(inj.settle_seconds||5, sc.title);
    await investigateAndRender(sc);
  }catch(e){
    stage(0,[], 0);
    $('agentBody').innerHTML=`<div class="banner warn"><b>Launch failed</b>${esc(e.message)}</div>`;
    event(`Launch failed: ${e.message}`,'critical');
    toast(e.message,'error');
  }finally{
    state.busy=false; renderScenarios();
  }
}

function countdown(secs, title){
  return new Promise(res=>{
    let n=secs;
    const tick=()=>{
      $('agentBody').innerHTML=`<div class="empty">Fault is settling so monitoring can see it — investigating in <span class="countdown">${n}s</span>…</div>`;
      if(n--<=0){ clearInterval(iv); res(); }
    };
    tick(); const iv=setInterval(tick,1000);
  });
}

async function investigateAndRender(sc){
  stage(2,[0,1]);
  state.beforeMetrics = state.lastMetrics ? {...state.lastMetrics} : null;
  event('Agent collecting evidence and reasoning…','info');
  const data=await api('/api/agent/investigate',{method:'POST'});
  const diag=data.diagnosis||{};
  const findings=diag.findings||[];
  renderDiagnosisView(diag.status||data.agent_status||'ANALYZED', diag.summary||data.summary, findings, data.plans||[], sc, data.correlation, data.recall);
  event(findings.length?`Diagnosis: ${findings[0].title}`:'Agent found no actionable fault.', findings.length?'warning':'info');
  loadMemory();
}

function renderPlans(sc){
  const area=$('planArea'); if(!area) return;
  const actionable=state.plans.filter(p=>p.approval_required && p.action_id!=='manual_investigation');
  if(!actionable.length){
    area.innerHTML=`<div class="banner good"><b>No remediation needed / possible</b>
      The agent correctly proposed no automatic action here. Use <b>Restore</b> to clean up.</div>
      <button class="btn ghost sm" id="restoreCur">↺ Restore ${esc(sc.title)}</button>`;
    $('restoreCur').onclick=()=>restoreOne(sc.id);
    return;
  }
  area.innerHTML=actionable.map(p=>`
    <div class="plan">
      <h4>${esc(p.title)}</h4>
      <p>${esc(p.explanation||'')}</p>
      <div class="meta"><span>Target <b>${esc(p.affected_host||'—')}</b></span>
        <span>Risk <b>${esc(p.risk||'—')}</b></span>
        <span>Action <code>${esc(p.action_id)}</code></span></div>
      <button class="btn good approve" data-plan="${esc(p.plan_id)}">✓ Approve &amp; execute</button>
    </div>`).join('');
  document.querySelectorAll('.approve').forEach(b=>b.onclick=()=>approve(b.dataset.plan, sc, b));
}

async function approve(planId, sc, btn){
  const plan=state.plans.find(p=>p.plan_id===planId); if(!plan) return;
  btn.disabled=true; btn.textContent='Executing & verifying…';
  stage(4,[0,1,2,3]);
  event(`Human approved ${plan.action_id} on ${plan.affected_host}.`,'warning');
  try{
    const r=await api(`/api/agent/plans/${encodeURIComponent(planId)}/approve`,{method:'POST',body:JSON.stringify({approved:true})});
    const ok=r.status==='RECOVERED';
    stage(5,[0,1,2,3,4,5], ok?null:5);
    await loadMetrics();
    const b=state.beforeMetrics, a=state.lastMetrics;
    const fmtP95=v=>v==null?'—':`${Math.round(v*1000)}ms`;
    const fmtErr=v=>v==null?'—':`${(v*100).toFixed(1)}%`;
    const delta=(b&&a)?`<div style="color:var(--faint);font-size:12px;margin-top:3px">p95 latency: ${fmtP95(b.latency_p95_seconds)} → ${fmtP95(a.latency_p95_seconds)} · 5xx: ${fmtErr(b.error_ratio_5xx)} → ${fmtErr(a.error_ratio_5xx)}</div>`:'';
    const mttrTxt = r.mttr_seconds != null ? ` · MTTR ${r.mttr_seconds}s` : '';
    const area=$('planArea');
    area.insertAdjacentHTML('beforeend',`
      <div class="banner ${ok?'good':'warn'}">
        <b>${ok?'✓ Recovery verified':'! Not fully verified'}</b>
        ${esc(r.status)}${mttrTxt} · ${esc(r.execution?.description||r.execution?.action_id||'action attempted')}
        <div style="color:var(--faint);font-size:12px;margin-top:3px">verification: ${esc(r.verification?.status||'n/a')}</div>
        ${delta}
      </div>
      <button class="btn ghost sm" id="restoreCur">↺ Restore ${esc(sc.title)}</button>`);
    loadMemory();
    $('restoreCur').onclick=()=>restoreOne(sc.id);
    event(ok?'Remediation verified — shop healthy again.':`Remediation result: ${r.status}.`, ok?'success':'warning');
    toast(ok?'Recovered and verified.':'Finished; recovery not confirmed.', ok?'success':'error');
  }catch(e){
    stage(4,[0,1,2,3],4);
    btn.disabled=false; btn.textContent='Retry approve';
    event(`Execution failed: ${e.message}`,'critical'); toast(e.message,'error');
  }
}

/* ---------------- restore ---------------- */
async function restoreOne(id){
  if(state.busy) return; state.busy=true; renderScenarios();
  const sc=state.scenarios.find(s=>s.id===id);
  event(`Restoring ${sc?sc.title:id}…`,'info');
  try{
    await api('/api/demo/restore',{method:'POST',body:JSON.stringify({scenario:id})});
    if(state.running===id){ state.running=null; stage(-1); }
    event('Restore command sent.','success'); toast('Restored.','success');
  }catch(e){ event(`Restore failed: ${e.message}`,'critical'); toast(e.message,'error'); }
  finally{ state.busy=false; renderScenarios(); }
}
async function restoreAll(){
  if(state.busy) return; state.busy=true; renderScenarios();
  $('restoreAllBtn').disabled=true; $('restoreAllBtn').textContent='Restoring…';
  event('Restoring every tier in dependency order…','warning');
  try{
    const r=await api('/api/demo/restore-all',{method:'POST'});
    state.running=null; stage(-1);
    event(r.healthy?'All services restored — shop healthy.':'Restore ran; shop not yet healthy.', r.healthy?'success':'warning');
    toast(r.healthy?'Everything restored.':'Restored; shop still settling.', r.healthy?'success':'error');
  }catch(e){ event(`Restore-all failed: ${e.message}`,'critical'); toast(e.message,'error'); }
  finally{ state.busy=false; $('restoreAllBtn').disabled=false; $('restoreAllBtn').textContent='↺ Restore everything'; renderScenarios(); }
}

/* ---------------- live metrics + charts ---------------- */
const MAXPTS=60;
const hist={rps:[],p95ms:[],errpct:[],cpuMax:[],Frontend:[],Backend:[],Database:[]};
function push(k,v){ hist[k].push(v==null?0:v); if(hist[k].length>MAXPTS) hist[k].shift(); }

function spark(canvas, arr, color){
  const dpr=devicePixelRatio||1, w=canvas.clientWidth, h=canvas.clientHeight;
  canvas.width=w*dpr; canvas.height=h*dpr; const c=canvas.getContext('2d'); c.scale(dpr,dpr);
  c.clearRect(0,0,w,h); if(arr.length<2) return;
  const mx=Math.max(...arr,0.0001), step=w/(arr.length-1);
  c.beginPath(); arr.forEach((v,i)=>{const x=i*step,y=h-(v/mx)*(h-4)-2; i?c.lineTo(x,y):c.moveTo(x,y);});
  c.strokeStyle=color; c.lineWidth=1.6; c.stroke();
  c.lineTo(w,h); c.lineTo(0,h); c.closePath(); c.fillStyle=color+'22'; c.fill();
}
/* multi-series line chart with grid. series:[{data,color,norm?}] (norm = fixed y-max) */
function drawLine(canvas, series){
  const dpr=devicePixelRatio||1, w=canvas.clientWidth, h=canvas.clientHeight, pad=5;
  canvas.width=w*dpr; canvas.height=h*dpr; const c=canvas.getContext('2d'); c.scale(dpr,dpr);
  c.clearRect(0,0,w,h);
  c.strokeStyle='rgba(255,255,255,.06)'; c.lineWidth=1;
  for(let i=1;i<4;i++){const y=h*i/4;c.beginPath();c.moveTo(0,y);c.lineTo(w,y);c.stroke();}
  series.forEach(s=>{
    const d=s.data; if(d.length<2) return;
    const mx=s.norm||Math.max(...d,0.0001), step=w/(d.length-1);
    c.beginPath();
    d.forEach((v,i)=>{const x=i*step,y=h-pad-(Math.min(v,mx)/mx)*(h-2*pad); i?c.lineTo(x,y):c.moveTo(x,y);});
    c.strokeStyle=s.color; c.lineWidth=2; c.stroke();
    c.lineTo((d.length-1)*step,h); c.lineTo(0,h); c.closePath(); c.fillStyle=s.color+'18'; c.fill();
  });
}

async function loadMetrics(){
  try{
    const d=await api('/api/demo/metrics');
    const m=d.metrics||{};
    state.lastMetrics=m;
    const rps=m.requests_per_second, p95=m.latency_p95_seconds, err=m.error_ratio_5xx;
    $('m_rps').textContent=rps==null?'0.0':rps.toFixed(1);
    $('m_p95').innerHTML=p95==null?'—':(p95<1?`${Math.round(p95*1000)}<small> ms</small>`:`${p95.toFixed(2)}<small> s</small>`);
    $('m_err').innerHTML=err==null?'0.0<small> %</small>':`${(err*100).toFixed(1)}<small> %</small>`;
    setAlert('latency_p95_seconds', p95!=null && p95>1.0);
    setAlert('error_ratio_5xx', err!=null && err>0.05);
    push('rps',rps); push('p95ms',p95==null?0:p95*1000); push('errpct',err==null?0:err*100);
    const healthy=d.shop_healthy;
    $('shopState').textContent=healthy?'Shop healthy':'Shop unhealthy';
    $('shopPill').className='pill'+(healthy?'':' bad');
    if(d.load && $('loadSelect') && document.activeElement!==$('loadSelect')){
      $('loadSelect').value=String(d.load.users||0);
    }
    if(d.load && $('loadStat')){
      $('loadStat').textContent=`${d.load.users||0} active · ${d.load.requests||0} req`;
    }
    drawCharts();
  }catch(e){ /* keep last values */ }
}

async function loadHosts(){
  try{
    const o=await api('/api/overview');
    const srv=o.servers||{};
    const read=k=>{const v=srv[k]?.metrics?.cpu_utilization?.value; return v==null?0:Number(v);};
    const f=read('frontend'), b=read('backend'), db=read('database');
    push('Frontend',f); push('Backend',b); push('Database',db);
    const peak=Math.max(f,b,db);
    $('m_cpu').innerHTML=`${peak.toFixed(1)}<small> %</small>`;
    setAlert('cpu_max', peak>85);
    push('cpuMax',peak);
    drawCharts();
  }catch(e){ /* keep last */ }
}

function drawCharts(){
  // metric-tile sparklines
  const sp={requests_per_second:['rps','#5b8cff'],latency_p95_seconds:['p95ms','#f5b53d'],
            error_ratio_5xx:['errpct','#ff5d6c'],cpu_max:['cpuMax','#2fd480']};
  document.querySelectorAll('.metric').forEach(el=>{const k=el.dataset.k; if(sp[k]) spark(el.querySelector('canvas'),hist[sp[k][0]],sp[k][1]);});
  // big line charts
  drawLine($('ch_traffic'),[{data:hist.rps,color:'#5b8cff'},{data:hist.p95ms,color:'#f5b53d'}]);
  drawLine($('ch_cpu'),[{data:hist.Frontend,color:'#5b8cff',norm:100},{data:hist.Backend,color:'#8b5cff',norm:100},{data:hist.Database,color:'#2fd480',norm:100}]);
  drawLine($('ch_err'),[{data:hist.errpct,color:'#ff5d6c'}]);
}
function setAlert(k, on){ const el=document.querySelector(`.metric[data-k="${k}"]`); if(el) el.classList.toggle('alert',!!on); }

/* ---------------- live logs ---------------- */
async function loadLogs(){
  try{
    const d=await api('/api/logs?minutes=15&limit=25');
    const rows=d.logs||[];
    $('logs').innerHTML=rows.length?rows.slice(-18).reverse().map(r=>`
      <div class="logline ${/error|fail|critical|refused|timeout|404|5\d\d/i.test(r.line||'')?'err':''}">
        <span class="m"></span><div><p>${esc(r.line||'')}</p><small>${esc(r.host||r.job||'log')} · ${esc(r.timestamp||'')}</small></div></div>`).join('')
      :'<div class="empty">No recent log entries.</div>';
  }catch(e){ $('logs').innerHTML=`<div class="empty">Logs unavailable: ${esc(e.message)}</div>`; }
}

/* ---------------- grafana link ---------------- */
async function initGrafana(){
  try{
    const g=await api('/api/integrations');
    const dash=g.grafana?.dashboard_url||g.grafana?.url;
    [$('grafanaLink'),$('grafanaLink2'),$('grafanaLink3')].forEach(a=>{ if(!a) return; if(dash) a.href=dash; else a.style.display='none'; });
    const frame=$('grafanaFrame');
    if(frame && dash && /\/d\//.test(dash)){
      frame.src=dash+(dash.includes('?')?'&':'?')+'kiosk&theme=dark&refresh=30s';
    }else if(frame){
      frame.closest('.card').style.display='none';
    }
  }catch(e){ [$('grafanaLink'),$('grafanaLink2'),$('grafanaLink3')].forEach(a=>a&&(a.style.display='none')); const f=$('grafanaFrame'); if(f) f.closest('.card').style.display='none'; }
}

/* ---------------- live comparison ---------------- */
async function runCompare(){
  const btn=$('compareBtn');
  btn.disabled=true; btn.textContent='Comparing…';
  $('compareBody').innerHTML='<div class="empty">Collecting live evidence once and running Rules (T0) + LLM (T1) side-by-side…</div>';
  event('Running live Rules vs LLM comparison…','info');
  try{
    const data=await api('/api/agent/compare?modes=rules,llm',{method:'POST'});
    $('compareNote').textContent=`Evidence collected in ${data.collect_ms} ms`;
    const res=data.results||{};
    const cols=Object.keys(res).map(k=>{
      const r=res[k]||{};
      const toks=(r.tokens?.prompt_eval_count||0)+(r.tokens?.eval_count||0);
      const act=(r.plans||[]).find(p=>p.approval_required && p.action_id!=='manual_investigation');
      return `<div class="plan" style="margin:0">
        <h4>${esc(k.toUpperCase())} · <span class="st-chip">${esc(r.tier||'—')}</span></h4>
        <div class="meta">
          <span>Latency <b>${esc(r.duration_ms)} ms</b></span>
          <span>Tokens <b>${toks}</b></span>
          <span>Findings <b>${(r.findings||[]).length}</b></span>
          <span>Action <code>${esc(act?act.action_id:'none')}</code></span>
        </div>
        <p style="margin-top:8px">${esc(r.summary||'—')}</p>
      </div>`;
    }).join('');
    $('compareBody').innerHTML=`<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px">${cols}</div>`;
    event('Live Rules vs LLM comparison complete.','success');
  }catch(e){
    $('compareBody').innerHTML=`<div class="banner warn"><b>Comparison failed</b>${esc(e.message)}</div>`;
    event(`Comparison failed: ${e.message}`,'critical');
    toast(e.message,'error');
  }finally{
    btn.disabled=false; btn.textContent='⚖ Compare Rules vs LLM';
  }
}

/* ---------------- 24/7 auto-watcher ---------------- */
function renderDiagnosisView(titleLabel, summary, findings, plans, scObj, correlation=null, recall=null){
  state.plans = plans || [];
  const actionable = state.plans.filter(p=>p.approval_required && p.action_id!=='manual_investigation');
  stage(actionable.length?3:5,[0,1,2].concat(actionable.length?[]:[3,4,5]));
  const corrBadge = (correlation && correlation.suppressed_count > 0)
    ? `<span class="st-chip" style="margin-left:6px;background:rgba(91,140,255,.18);color:#8fb2ff">Suppressed ${correlation.suppressed_count} cascading alert(s)</span>`
    : '';
  const recallHtml = (recall && recall.seen_before)
    ? `<div class="banner good" style="margin:8px 0"><b>Hivemind Recall</b>Seen ${recall.seen_before}× before · ${recall.success_rate_pct}% recovered${recall.avg_mttr_seconds!=null?` · avg MTTR ${recall.avg_mttr_seconds}s`:''}${recall.recommended_action?` · best fix <code>${esc(recall.recommended_action)}</code>`:''}</div>`
    : '';
  $('agentBody').innerHTML=`
    <div class="diag">
      <span class="st-chip">${esc(titleLabel)}</span>${corrBadge}
      <h3>${findings.length?`${findings.length} finding${findings.length>1?'s':''}`:'No service failure confirmed'}</h3>
      <p>${esc(summary||'Investigation complete.')}</p>
      ${recallHtml}
      ${findings.map(f=>`<div class="finding"><b>${esc(f.title)}</b>
        <span class="sev ${esc((f.severity||'INFO'))}" style="float:right">${esc(f.severity||'INFO')}</span>
        <p>${esc(f.summary)}</p>
        <small>${esc((f.affected_hosts||[]).join(', ')||'host n/a')} · confidence ${Math.round((f.confidence||0)*100)}%</small></div>`).join('')}
    </div>
    <div id="planArea"></div>`;
  renderPlans(scObj || {id:'backend_stopped', title:'detected service'});
}

async function pollWatcher(){
  try{
    const w = await api('/api/agent/watcher');
    state.watcherEnabled = !!w.enabled;
    state.autoHeal = !!w.auto_heal;
    const ahBtn = $('autoHealBtn');
    if(ahBtn){
      ahBtn.textContent = state.autoHeal ? '⚡ Auto-Heal: ON' : '⚡ Auto-Heal: OFF';
      ahBtn.className = state.autoHeal ? 'btn good sm' : 'btn ghost sm';
    }
    if(w.last_auto_heal && w.last_auto_heal.at && w.last_auto_heal.at !== state.lastAutoHealAt){
      state.lastAutoHealAt = w.last_auto_heal.at;
      const h = w.last_auto_heal;
      const ok = h.status === 'RECOVERED';
      const msg = `Auto-Healed ${h.host || ''} via ${h.action_id} (${h.status}${h.mttr_seconds!=null?` · MTTR ${h.mttr_seconds}s`:''})`;
      stage(5,[0,1,2,3,4,5], ok?null:5);
      $('agentBody').innerHTML=`
        <div class="banner ${ok?'good':'warn'}">
          <b>${ok?'⚡ Auto-Healed & Verified':'! Auto-Heal attempted'}</b>
          ${esc(h.action_id)} on <b>${esc(h.host||'service')}</b> · ${esc(h.status)}${h.mttr_seconds!=null?` · MTTR <b>${h.mttr_seconds}s</b>`:''}
        </div>`;
      event(msg, ok ? 'success' : 'warning');
      toast(msg, ok ? 'success' : 'error');
      loadMemory();
    }
    const btn = $('watcherBtn');
    if(btn){
      if(!w.enabled){
        btn.textContent = '○ Watcher: OFF';
        btn.className = 'btn ghost sm';
      }else if(w.status === 'INCIDENT_DETECTED'){
        btn.textContent = `⚠ Incident (${w.findings.length})`;
        btn.className = 'btn danger sm';
      }else{
        btn.textContent = `● Watcher: ON (${w.interval_seconds}s)`;
        btn.className = 'btn ghost sm';
      }
    }
    if(w.enabled && w.status === 'INCIDENT_DETECTED' && !state.busy){
      const key = w.incident_key || 'incident';
      if(state.watcherKey !== key){
        state.watcherKey = key;
        state.beforeMetrics = state.lastMetrics ? {...state.lastMetrics} : null;
        const firstTitle = w.findings?.[0]?.title || 'Incident detected';
        renderDiagnosisView('AUTO-WATCHER', w.summary, w.findings||[], w.plans||[], null, w.correlation, w.recall);
        event(`Auto-Watcher detected: ${firstTitle}`, 'critical');
        toast(`⚠ Auto-Watcher: ${firstTitle}`, 'error');
        loadMemory();
      }
    }else if(w.enabled && w.status === 'HEALTHY' && state.watcherKey !== null){
      state.watcherKey = null;
      event('Auto-Watcher: All systems healthy again.', 'success');
      loadMemory();
    }
  }catch(e){ /* keep polling */ }
}

/* ---------------- memory & changes ---------------- */
async function loadMemory(){
  const el=$('memoryBody'); if(!el) return;
  try{
    const m=await api('/api/agent/memory?limit=8');
    $('memNote').textContent=`${m.total_incidents} logged · ${m.suppressed_alerts_total} noise suppressed`;
    const rows=(m.recent||[]).map(r=>`
      <div class="logline" style="padding:8px 0">
        <span class="m"></span>
        <div>
          <p><b>${esc(r.title)}</b> · <span class="st-chip">${esc(r.status)}</span>${r.mttr_seconds!=null?` · MTTR <b>${r.mttr_seconds}s</b>`:''}</p>
          <small>${esc(r.source)} · action <code>${esc(r.action_id||'none')}</code> · ${esc(r.detected_at||'')}</small>
        </div>
      </div>`).join('');
    el.innerHTML=`
      <div class="meta" style="margin-bottom:10px">
        <span>Total <b>${m.total_incidents}</b></span>
        <span>Recovered <b>${m.recovered_incidents} (${m.recovery_rate_pct}%)</b></span>
        <span>Avg MTTR <b>${m.avg_mttr_seconds!=null?m.avg_mttr_seconds+'s':'—'}</b></span>
        <span>Noise Suppressed <b>${m.suppressed_alerts_total}</b></span>
      </div>
      <div class="stream" style="max-height:220px">${rows||'<div class="empty">No incidents recorded yet.</div>'}</div>`;
  }catch(e){ el.innerHTML=`<div class="empty">Memory unavailable: ${esc(e.message)}</div>`; }
}

async function loadChanges(){
  const el=$('changesBody'); if(!el) return;
  try{
    const [c, n] = await Promise.all([api('/api/agent/changes?window_minutes=30'), api('/api/agent/notify/status')]);
    const commits=(c.git_recent_commits||[]).map(x=>`<div>• <code>${esc(x)}</code></div>`).join('')||'<div style="color:var(--faint)">No commits in last 30m</div>';
    const edits=(c.recent_config_edits||[]).map(x=>`<div>• <code>${esc(x.file)}</code> (${x.modified_minutes_ago}m ago)</div>`).join('')||'<div style="color:var(--faint)">No config edits in last 30m</div>';
    const ctrs=(c.containers||[]).slice(0,5).map(x=>`<div>• <b>${esc(x.name)}</b>: ${esc(x.status)}</div>`).join('')||'<div style="color:var(--faint)">No container telemetry</div>';
    const hooks=`Slack: <b>${n.slack_configured?'Configured':'Not set'}</b> · Discord: <b>${n.discord_configured?'Configured':'Not set'}</b>`;
    el.innerHTML=`
      <div class="meta" style="margin-bottom:10px"><span>${hooks}</span></div>
      <div style="font-size:12.5px;display:grid;gap:8px">
        <div><b>Git commits (30m)</b>${commits}</div>
        <div><b>Config / code edits (30m)</b>${edits}</div>
        <div><b>Podman containers</b>${ctrs}</div>
      </div>
      <div id="webhookPreview"></div>`;
  }catch(e){ el.innerHTML=`<div class="empty">Changes unavailable: ${esc(e.message)}</div>`; }
}

/* ---------------- boot ---------------- */
$('restoreAllBtn').onclick=restoreAll;
$('compareBtn').onclick=runCompare;
if($('watcherBtn')){
  $('watcherBtn').onclick=async()=>{
    try{
      const r=await api('/api/agent/watcher/toggle',{method:'POST',body:JSON.stringify({enabled:!state.watcherEnabled})});
      state.watcherEnabled=!!r.enabled;
      event(`24/7 Auto-Watcher ${r.enabled?'enabled':'paused'}.`,'info');
      pollWatcher();
    }catch(err){ toast(err.message,'error'); }
  };
}
if($('autoHealBtn')){
  $('autoHealBtn').onclick=async()=>{
    try{
      const r=await api('/api/agent/watcher/auto-heal',{method:'POST',body:JSON.stringify({enabled:!state.autoHeal})});
      state.autoHeal=!!r.auto_heal;
      event(`Autonomous Auto-Heal ${state.autoHeal?'ENABLED':'DISABLED'}.`, state.autoHeal?'warning':'info');
      toast(`Auto-Heal ${state.autoHeal?'ON':'OFF'}`, state.autoHeal?'success':'info');
      pollWatcher();
    }catch(err){ toast(err.message,'error'); }
  };
}
if($('loadSelect')){
  $('loadSelect').onchange=async(e)=>{
    const users=Number(e.target.value||0);
    try{
      const r=await api('/api/demo/load',{method:'POST',body:JSON.stringify({users})});
      event(`Active virtual users set to ${r.users}.`,'info');
      toast(`Active users: ${r.users}`,'success');
    }catch(err){ toast(err.message,'error'); }
  };
}
async function loadK8s(){
  const el=$('k8sBody'); if(!el) return;
  try{
    const k=await api('/api/agent/k8s/status');
    const p=k.hpa_policy||{};
    $('k8sNote').textContent=k.cluster_connected?`Cluster connected · ns=${k.namespace}`:`Helm & HPA ready · runtime=${k.runtime_mode}`;
    const podsHtml=(k.pods||[]).length
      ?(k.pods||[]).map(pd=>`<span class="st-chip" style="margin-right:6px">${esc(pd.name)}: ${esc(pd.phase)}</span>`).join('')
      :'<span style="color:var(--faint)">Local Podman active (run <code>kubectl apply -f infra/k8s/manifests/all-in-one.yaml</code> on a K8s cluster)</span>';
    el.innerHTML=`
      <div class="meta" style="margin-bottom:8px">
        <span>HPA Range <b>${p.min_replicas}–${p.max_replicas} replicas</b></span>
        <span>Target CPU <b>${p.target_cpu_pct}%</b></span>
        <span>Target Mem <b>${p.target_memory_pct}%</b></span>
        <span>Load-based Desired Replicas <b style="color:#8affc0">${p.recommended_replicas}</b></span>
      </div>
      <div style="font-size:12.5px"><b>Cluster / Pods:</b> ${podsHtml}</div>
      <div style="font-size:12px;color:var(--faint);margin-top:6px">Helm: <code>${esc(k.helm_chart)}</code> · Manifests: <code>${esc(k.manifests)}</code></div>`;
  }catch(e){ el.innerHTML=`<div class="empty">K8s status unavailable: ${esc(e.message)}</div>`; }
}

if($('testWebhookBtn')){
  $('testWebhookBtn').onclick=async()=>{
    try{
      const r=await api('/api/agent/notify/test',{method:'POST'});
      const dest=(r.delivered||[]).length?`Delivered to ${r.delivered.join(', ')}`:'No SLACK/DISCORD_WEBHOOK_URL set in .env (preview generated)';
      const prevEl=$('webhookPreview');
      if(prevEl && r.preview){
        prevEl.innerHTML=`<pre style="white-space:pre-wrap;margin:8px 0 0;padding:10px;border-radius:10px;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.08);font-size:12px">${esc(r.preview)}</pre>`;
      }
      event(`Webhook test: ${dest}`,'info');
      toast(dest,'success');
    }catch(err){ toast(err.message,'error'); }
  };
}
loadScenarios().catch(e=>{$('scnNote').textContent='failed';toast(e.message,'error');});
initGrafana(); loadMetrics(); loadHosts(); loadLogs(); pollWatcher(); loadMemory(); loadChanges(); loadK8s();
setInterval(loadMetrics,2000);
setInterval(loadHosts,2500);
setInterval(loadLogs,3000);
setInterval(pollWatcher,3000);
setInterval(loadChanges,15000);
setInterval(loadK8s,5000);
