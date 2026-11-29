const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state = { scenarios: [], filter: 'All', running: null, plans: [], busy: false, events: [], series: {} };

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
  event('Agent collecting evidence and reasoning…','info');
  const data=await api('/api/agent/investigate',{method:'POST'});
  state.plans=data.plans||[];
  const diag=data.diagnosis||{};
  const findings=diag.findings||[];
  const actionable=state.plans.filter(p=>p.approval_required && p.action_id!=='manual_investigation');
  stage(actionable.length?3:5,[0,1,2].concat(actionable.length?[]:[3,4,5]));

  $('agentBody').innerHTML=`
    <div class="diag">
      <span class="st-chip">${esc(diag.status||data.agent_status||'ANALYZED')}</span>
      <h3>${findings.length?`${findings.length} finding${findings.length>1?'s':''}`:'No service failure confirmed'}</h3>
      <p>${esc(diag.summary||data.summary||'Investigation complete.')}</p>
      ${findings.map(f=>`<div class="finding"><b>${esc(f.title)}</b>
        <span class="sev ${esc((f.severity||'INFO'))}" style="float:right">${esc(f.severity||'INFO')}</span>
        <p>${esc(f.summary)}</p>
        <small>${esc((f.affected_hosts||[]).join(', ')||'host n/a')} · confidence ${Math.round((f.confidence||0)*100)}%</small></div>`).join('')}
    </div>
    <div id="planArea"></div>`;
  renderPlans(sc);
  event(findings.length?`Diagnosis: ${findings[0].title}`:'Agent found no actionable fault.', findings.length?'warning':'info');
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
    const area=$('planArea');
    area.insertAdjacentHTML('beforeend',`
      <div class="banner ${ok?'good':'warn'}">
        <b>${ok?'✓ Recovery verified':'! Not fully verified'}</b>
        ${esc(r.status)} · ${esc(r.execution?.description||r.execution?.action_id||'action attempted')}
        <div style="color:var(--faint);font-size:12px;margin-top:3px">verification: ${esc(r.verification?.status||'n/a')}</div>
      </div>
      <button class="btn ghost sm" id="restoreCur">↺ Restore ${esc(sc.title)}</button>`);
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
function pushSeries(k,v){ (state.series[k]=state.series[k]||[]).push(v==null?0:v); if(state.series[k].length>40) state.series[k].shift(); }
function spark(canvas, arr, color){
  const dpr=window.devicePixelRatio||1, w=canvas.clientWidth, h=canvas.clientHeight;
  canvas.width=w*dpr; canvas.height=h*dpr; const c=canvas.getContext('2d'); c.scale(dpr,dpr);
  c.clearRect(0,0,w,h); if(arr.length<2) return;
  const mx=Math.max(...arr,0.0001), step=w/(arr.length-1);
  c.beginPath(); arr.forEach((v,i)=>{const x=i*step,y=h-(v/mx)*(h-4)-2; i?c.lineTo(x,y):c.moveTo(x,y);});
  c.strokeStyle=color; c.lineWidth=1.6; c.stroke();
  c.lineTo(w,h); c.lineTo(0,h); c.closePath(); c.fillStyle=color+'22'; c.fill();
}
async function loadMetrics(){
  try{
    const d=await api('/api/demo/metrics');
    const m=d.metrics||{};
    const rps=m.requests_per_second, p95=m.latency_p95_seconds, err=m.error_ratio_5xx, up=m.scrape_up;
    $('m_rps').textContent=rps==null?'0.0':rps.toFixed(1);
    $('m_p95').innerHTML=p95==null?'—':(p95<1?`${Math.round(p95*1000)}<small> ms</small>`:`${p95.toFixed(2)}<small> s</small>`);
    $('m_err').innerHTML=err==null?'0.0<small> %</small>':`${(err*100).toFixed(1)}<small> %</small>`;
    $('m_up').textContent=up===1?'UP':(up==null?'—':'DOWN');
    setAlert('latency_p95_seconds', p95!=null && p95>1.0);
    setAlert('error_ratio_5xx', err!=null && err>0.05);
    setAlert('scrape_up', up!==1);
    pushSeries('requests_per_second',rps); pushSeries('latency_p95_seconds',p95);
    pushSeries('error_ratio_5xx',err); pushSeries('scrape_up',up);
    const colors={requests_per_second:'#5b8cff',latency_p95_seconds:'#f5b53d',error_ratio_5xx:'#ff5d6c',scrape_up:'#2fd480'};
    document.querySelectorAll('.metric').forEach(el=>{const k=el.dataset.k; spark(el.querySelector('canvas'),state.series[k]||[],colors[k]);});
    const healthy=d.shop_healthy;
    $('shopState').textContent=healthy?'Shop healthy':'Shop unhealthy';
    $('shopPill').className='pill'+(healthy?'':' bad');
  }catch(e){ /* keep last values */ }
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
  try{ const g=await api('/api/integrations'); const url=g.grafana?.url||g.grafana?.dashboard_url; if(url) $('grafanaLink').href=url; else $('grafanaLink').style.display='none'; }
  catch(e){ $('grafanaLink').style.display='none'; }
}

/* ---------------- boot ---------------- */
$('restoreAllBtn').onclick=restoreAll;
loadScenarios().catch(e=>{$('scnNote').textContent='failed';toast(e.message,'error');});
initGrafana(); loadMetrics(); loadLogs();
setInterval(loadMetrics,2000);
setInterval(loadLogs,3000);
