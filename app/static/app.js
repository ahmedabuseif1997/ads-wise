'use strict';
const $=(x)=>document.getElementById(x);
const esc=(v)=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=(v)=>`AED ${Number(v||0).toLocaleString('en-AE',{minimumFractionDigits:2,maximumFractionDigits:2})}`;
const pretty=(v)=>({meta:'Meta Ads',google:'Google Ads',google_growth:'Google Growth',tiktok:'TikTok Ads',bookings:'Bookings',leads:'Enquiries',traffic:'Website traffic',awareness:'Awareness',owner:'Owner',manager:'Manager',viewer:'Viewer'}[v]||String(v??''));
const state={boot:null,workspace:null,tenant:null,tenantLoading:false,view:'overview',lastAI:null,busy:false,analyticsRange:'last_30_days',googleAccounts:[],tiktokAccounts:[],metaAssets:null,metaHealth:null,metaHealthLoading:false,metaPagePosts:null,metaChosenPost:null};
let tenantLoadVersion=0;
let toastTimeout;
const themeKey='adwise_product_theme';
function applyProductTheme(theme){const selected=theme==='light'?'light':'dark';document.documentElement.dataset.productTheme=selected;document.querySelectorAll('[data-theme-toggle]').forEach(button=>{button.textContent=selected==='dark'?'☀ Light':'☾ Dark';button.setAttribute('aria-pressed',String(selected==='light'))});document.querySelector('meta[name="theme-color"]')?.setAttribute('content',selected==='dark'?'#05060f':'#f5f6ff');try{localStorage.setItem(themeKey,selected)}catch{}}
try{applyProductTheme(localStorage.getItem(themeKey)||'dark')}catch{applyProductTheme('dark')}
function toast(text,bad=false){const el=$('toast');el.textContent=text;el.className=`toast${bad?' bad':''}`;clearTimeout(toastTimeout);toastTimeout=setTimeout(()=>el.classList.add('hidden'),4800)}
async function req(url,method='GET',body){let opt={method,credentials:'same-origin',headers:{}};if(body!==undefined){opt.headers['Content-Type']='application/json';opt.body=JSON.stringify(body)}if(method!=='GET'&&state.boot?.csrf){opt.headers['X-CSRF-Token']=state.boot.csrf}let r;try{r=await fetch(url,opt)}catch{throw Error('Network unavailable. Check your connection.')}const x=await r.json().catch(()=>({}));if(!r.ok)throw Error(typeof x.detail==='string'?x.detail:`Request failed (${r.status})`);return x}
function showAuth(){tenantLoadVersion++;state.boot=null;state.workspace=null;state.tenantLoading=false;$('appBootStatus')?.classList.add('hidden');$('app').classList.add('hidden');$('login').classList.remove('hidden')}
function setMobileMenu(open){document.body.classList.toggle('mobile-menu-open',open);$('mobileMenuButton')?.setAttribute('aria-expanded',String(open));}
function showApp(){ $('login').classList.add('hidden');$('app').classList.remove('hidden');$('userEmail').textContent=state.boot.user.email;$('userRoleLabel').textContent=state.boot.super_admin?'Super Admin':'Workspace Owner';$('superAdminLink').classList.toggle('hidden',!state.boot.super_admin);const sel=$('tenantSelect');sel.innerHTML=state.boot.tenants.map(t=>`<option value="${esc(t.id)}">${esc(t.name)}</option>`).join('');if(!state.tenant || !state.boot.tenants.some(t=>t.id===state.tenant))state.tenant=state.boot.tenants[0]?.id;sel.value=state.tenant;}
async function refresh(){
  const requested = state.boot ? null : state.tenant;
  // With a workspace in the URL, overlap both authenticated reads. Bootstrap still decides what may render.
  const preload = requested && req(`/api/workspaces/${encodeURIComponent(requested)}?include_heatmap=false`)
    .then(value => ({value}), error => ({error}));
  state.boot = await req('/api/bootstrap');
  showApp();
  $('appBootStatus')?.classList.add('hidden');
  if (state.tenant) await loadTenant(state.tenant, state.tenant === requested ? preload : null);
}

async function loadTenant(id, preload = null){
  const requested = String(id || '');
  if (!requested) return false;
  const version = ++tenantLoadVersion;
  const changingWorkspace = state.workspace?.tenant?.id !== requested;
  state.tenantLoading = true;
  $('tenantSelect').value = requested;
  if (changingWorkspace) {
    $('headAction').replaceChildren();
    $('viewContent').innerHTML = '<div class="panel panel-pad" role="status">Loading workspace…</div>';
  }
  try {
    const pending = preload ? await preload : {
      value: await req(`/api/workspaces/${encodeURIComponent(requested)}?include_heatmap=false`),
    };
    if (version !== tenantLoadVersion) return false;
    if (pending.error) throw pending.error;
    const workspace = pending.value;
    if (workspace?.tenant?.id !== requested) throw Error('Workspace response did not match the selected workspace.');
    state.tenant = requested;
    state.workspace = workspace;
    state.analyticsRange = workspace.google_metrics?.range || 'last_30_days';
    const url = new URL(location.href);
    url.searchParams.set('tenant', requested);
    history.replaceState({}, '', url.pathname + url.search + url.hash);
    state.tenantLoading = false;
    render();
    return true;
  } catch (error) {
    if (version !== tenantLoadVersion) return false;
    state.tenantLoading = false;
    if (state.workspace) {
      $('tenantSelect').value = state.workspace.tenant.id;
      render();
    }
    throw error;
  } finally {
    if (version === tenantLoadVersion) state.tenantLoading = false;
  }
}
function tenantReady(id=state.tenant){return !!id&&!state.tenantLoading&&state.workspace?.tenant?.id===id&&$('tenantSelect')?.value===id}
// Meta refreshes only when the owner explicitly chooses Sync Meta, so reloads never consume its API quota or cooling window.
const refreshingWorkspaces = new WeakSet();
async function autoSyncConnectedData(){
  const {workspace, tenant, analyticsRange} = state;
  if (!workspace || !tenant || refreshingWorkspaces.has(workspace)) return;
  const reports = [
    ['google', 'google_metrics', `google/sync?range=${encodeURIComponent(analyticsRange)}`, ['overview','analytics','accounts','seo']],
    ['google_growth', 'growth_metrics', 'google-growth/sync', ['seo','business']],
    ['tiktok', 'tiktok_metrics', 'tiktok/sync', ['analytics','accounts']],
  ].filter(([provider]) => workspace.integrations?.[provider]?.status === 'connected');
  if (!reports.length) return;
  refreshingWorkspaces.add(workspace);
  let renderFrame = null;
  const affectedViews = new Set();
  try {
    await Promise.allSettled(reports.map(async ([, key, path, views]) => {
      const previous = workspace[key];
      const value = await req(`/api/workspaces/${encodeURIComponent(tenant)}/integrations/${path}`, 'POST', {});
      if (state.workspace !== workspace || !state.boot || workspace[key] !== previous ||
          (key === 'google_metrics' && state.analyticsRange !== analyticsRange)) return;
      // A cache hit sends the same immutable snapshot. Keep the existing DOM and hover state.
      if (previous?.synced_at && previous.synced_at === value?.synced_at) return;
      workspace[key] = value;
      views.forEach(view => affectedViews.add(view));
      if (renderFrame !== null) return;
      renderFrame = requestAnimationFrame(() => {
        renderFrame = null;
        if (state.workspace === workspace && state.boot && affectedViews.has(state.view)) render();
        affectedViews.clear();
      });
    }));
  } finally {
    refreshingWorkspaces.delete(workspace);
  }
}
function section(name,title,subtitle,action=''){ $('currentBread').textContent=name.toUpperCase();$('pageEyebrow').textContent=name==='Overview'?'CAMPAIGN INTELLIGENCE':'GROWTH WORKSPACE';$('pageTitle').innerHTML=title;$('pageSubtitle').textContent=subtitle;$('headAction').innerHTML=action;document.querySelectorAll('.nav-item[data-view]').forEach(x=>x.classList.toggle('selected',x.dataset.view===state.view));$('approvalBadge').textContent=state.workspace?.counts?.pending?state.workspace.counts.pending:'';$('approvalBadge').style.display=state.workspace?.counts?.pending?'inline-block':'none'}
function btn(label,action,style='secondary',attrs=''){return `<button type="button" class="${style}" data-action="${action}" ${attrs}>${label}</button>`}
function badge(s){return `<span class="badge ${esc(s)}">${esc(s==='approved'?'Approved internally':s)}</span>`}
function campaignTable(cs){if(!cs.length)return `<div class="empty"><span class="empty-icon">◈</span><h3>Your first campaign starts here</h3><p>Create a draft or use the AI Studio to shape an offer, then move it through the approval workflow.</p>${btn('＋ Create campaign','new-campaign','primary')}</div>`;return `<div class="table-wrap"><table class="table"><thead><tr><th>Campaign</th><th>Platform / Objective</th><th>Planned budget</th><th>Status</th><th>Action</th></tr></thead><tbody>${cs.map(c=>`<tr><td><strong>${esc(c.name)}</strong><small>${esc(c.service||'General campaign')} · ${esc((c.created_at||'').slice(0,10))}</small></td><td>${esc(pretty(c.provider))}<small>${esc(pretty(c.objective))}</small></td><td><b>${esc(money(c.budget_aed))}</b><small>Approved ceiling</small></td><td>${c.publication?.status==='created'?'<span class="badge approved">Created · paused</span>':c.publication?.status==='active'?'<span class="badge approved">Live · active</span>':c.publication?.status==='paused'?'<span class="badge pending">Live · paused</span>':c.publication?.status==='failed'&&c.provider==='meta'?'<span class="badge rejected">Launch failed</span>':(state.workspace?.meta?.change_requests||[]).some(r=>r.campaign_id===c.id&&r.status==='awaiting_owner')?'<span class="badge pending">Launch awaiting owner</span>':badge(c.status)}</td><td><div class="line-actions">${c.status==='draft'?btn('Submit','submit','secondary mini',`data-id="${esc(c.id)}"`):''}${c.status==='pending'?btn('Approve','approve','primary mini',`data-id="${esc(c.id)}"`)+btn('Reject','reject','danger mini',`data-id="${esc(c.id)}"`):''}${c.status==='approved'&&c.provider==='google'&&c.publication?.status!=='created'?btn('Create in Google Ads','publish-google','primary mini',`data-id="${esc(c.id)}"`):''}${['pending','approved'].includes(c.status)&&c.provider==='meta'&&!['created','active','paused'].includes(c.publication?.status)&&!(state.workspace?.meta?.change_requests||[]).some(r=>r.campaign_id===c.id&&r.status==='awaiting_owner')&&['owner','manager'].includes(state.workspace?.current_role)?btn('Request Meta launch','publish-meta','primary mini',`data-id="${esc(c.id)}"`):''}${c.status!=='archived'?btn('Archive','archive','ghost mini',`data-id="${esc(c.id)}"`):''}</div></td></tr>`).join('')}</tbody></table></div>`}
function overview(){const d=state.workspace;section('Overview',`Advertising, <span class="accent">simplified.</span>`,`Welcome to ${d.tenant.name}. Plan, review and organize ads without risking live spend.`,btn('＋ New campaign','new-campaign','primary'));const k=[['Campaign drafts',d.counts.draft,'◈','Ready to be refined'],['Awaiting approval',d.counts.pending,'◷','Owner review required'],['Internally approved',d.counts.approved,'✓','Not yet published'],['Planned approvals',money(d.settings.approved_budget_aed),'◉','AED of internally approved budgets']];$('viewContent').innerHTML=`<div class="grid kpis">${k.map(c=>`<div class="card"><span class="icon">${c[2]}</span><span class="title">${esc(c[0])}</span><div class="value">${esc(c[1])}</div><span class="tiny">${esc(c[3])}</span></div>`).join('')}</div><div class="grid two-col"><div><div class="hero"><div><span class="eyebrow">MEET YOUR AI CAMPAIGN PARTNER</span><h2>Plan your next best campaign.</h2><p>Turn a treatment, objective and budget into a reviewable strategy. Launching stays separate from planning.</p></div>${btn('✦ Start planning','go-assistant','primary')}</div><div class="panel" style="margin-top:20px"><div class="panel-heading"><h3>Recent campaign activity</h3>${btn('View all →','go-campaigns','ghost mini')}</div>${campaignTable(d.campaigns.slice(0,5))}</div></div><div><div class="panel panel-pad"><h3>Launch readiness</h3><p class="sub">This is a standalone planning MVP. To run real ads, external API authorization and a reviewed publisher are required.</p><div class="checklist"><div class="check"><span class="check-icon">✓</span><div><b>Workspace secured</b><small>Owner-only access, private sessions and tenant separation.</small></div></div><div class="check"><span class="check-icon">✓</span><div><b>Approval and budget rules</b><small>Campaigns need owner approval; spending cap checked on the server.</small></div></div><div class="check"><span class="check-icon">${state.boot.ai_configured?'✓':'○'}</span><div><b>AI generation ${state.boot.ai_configured?'configured':'not connected'}</b><small>${state.boot.ai_configured?'MiniMax-powered planning and research enabled.':'Set the server AI credentials for true AI responses.'}</small></div></div><div class="check"><span class="check-icon">○</span><div><b>Advertising accounts</b><small>Official Google/Meta paid advertising OAuth not yet connected.</small></div></div></div><div class="notice warning">No live campaign metrics or actual spend available. All budgets shown are internal plans, not advertising charges.</div></div><div class="panel panel-pad" style="margin-top:20px"><h3>Safety status</h3><p class="sub">Automation mode: <b>${esc(d.settings.mode)}</b> · Owner cap: <b>${esc(money(d.settings.budget_limit_aed))}</b></p>${d.settings.stopped?'<div class="notice warning">Emergency stop active. Internal AI planning and approvals are blocked.</div>':'<div class="notice info">Supervised mode: launches and live changes go live only after Seed validation and owner approval. The emergency stop pauses every campaign Adswise launched.</div>'}</div></div></div>`}
function campaigns(){const d=state.workspace;section('Campaigns',`Campaign <span class="accent">library.</span>`,`Plan, approve and create complete Google Search or Meta campaigns.`,btn('＋ Create campaign','new-campaign','primary'));$('viewContent').innerHTML=`<div class="notice" style="margin-bottom:18px">After approval, Adwise can create Google Search or Meta campaign resources <b>paused</b>. Enabling spend is always a separate action.</div><div class="panel"><div class="panel-heading"><h3>All campaigns <span class="muted">(${d.campaigns.length})</span></h3><span class="pill">${d.counts.pending} awaiting approval</span></div>${campaignTable(d.campaigns)}</div>`}
function approvals(){const d=state.workspace;const pending=d.campaigns.filter(c=>c.status==='pending');section('Approvals',`Campaign <span class="accent">approvals.</span>`,`Review the scope, creative and planned budget before signing off.`);$('viewContent').innerHTML=`<div class="notice" style="margin-bottom:20px">Campaign approval below authorizes the plan and budget inside Adswise. Meta launches and live changes are approved separately in <b>Live Meta changes</b>, and only after Seed validation passes 100%.</div>${metaRequestsPanel()}<div class="panel"><div class="panel-heading"><h3>Pending decisions</h3><span class="badge pending">${pending.length} pending</span></div>${campaignTable(pending)}</div><div class="panel panel-pad" style="margin-top:20px"><h3>Approval rules</h3><div class="checklist"><div class="check"><span class="check-icon">✓</span><div><b>Owner confirmation</b><small>Approvals require the active owner session and CSRF validation.</small></div></div><div class="check"><span class="check-icon">✓</span><div><b>Workspace cap</b><small>Sum of internally approved budgets cannot exceed the configured allowance.</small></div></div><div class="check"><span class="check-icon">✓</span><div><b>Global stop</b><small>Emergency stop prevents new approvals and agent planning.</small></div></div></div></div>`}
function assistant(){section('AI Campaign Studio',`A creative partner for <span class="accent">growth.</span>`,`Brief the agent, get a structured campaign proposal, and save it as a draft.`);$('viewContent').innerHTML=`<div class="grid ai-grid"><div class="panel panel-pad"><div class="agent-intro"><span>✦</span><h3>Campaign Strategy Assistant</h3><p>Turn your services and objectives into a thoughtful advertising plan. AI-generated outputs are drafts and always require review.</p><span class="pill">${state.boot.ai_configured?'AI model connected':'Template planning mode'}</span></div><form id="agentForm" class="form-fields"><label>Which service do you want to promote?<input name="service" required maxlength="120" placeholder="e.g., Deep tissue massage"></label><label>Advertising channel<select name="provider"><option value="meta">Meta Ads (Facebook & Instagram)</option><option value="google">Google Ads</option></select></label><label>Your primary objective<select name="objective"><option value="bookings">Increase bookings</option><option value="leads">Generate qualified enquiries</option><option value="traffic">Bring visitors to the booking website</option><option value="awareness">Increase local brand awareness</option></select></label><label>Proposed total budget (AED)<input name="budget_aed" type="number" min="1" step="0.01" value="500" required></label><label>Tell the agent your goal<textarea rows="5" name="brief" required maxlength="3000" placeholder="Example: Promote our 60-minute massage package to people near our Dubai branch. Do not offer discounts without my approval."></textarea></label><button class="primary" type="submit">✦ ${state.boot.ai_configured?'Generate AI campaign plan':'Generate planning template'} →</button></form></div><div class="panel panel-pad"><h3>Campaign plan</h3><p class="sub">Your strategy appears here. It never launches automatically.</p><div id="aiOutput" class="agent-output">${state.lastAI?esc(state.lastAI.plan):'No plan generated yet. Complete the brief on the left to get started.'}</div><div style="margin-top:18px;display:flex;gap:9px;flex-wrap:wrap">${state.lastAI?btn('Save plan as campaign draft','save-plan','primary'):''}<span class="badge">No ad spend</span></div><hr><span class="eyebrow">SAFETY BY DESIGN</span><p class="sub">Never assume generated promises, discounts, targeting, projected revenue or pricing are correct. Validate against your service catalogue and provider advertising rules.</p></div></div>`}
function googleMetricsPanel(m){if(!m)return `<div class="panel panel-pad" style="margin-top:20px"><h3>Live Google Ads performance</h3><p class="sub">No metrics synced yet. Use “Sync last 30 days” above.</p></div>`;const t=m.totals||{},rows=m.campaigns||[],goals=m.conversion_actions||[];return `<div class="panel panel-pad" style="margin-top:20px"><div class="panel-heading" style="padding:0 0 16px"><div><h3>Live Google Ads performance</h3><p class="sub">${esc(m.period||'Google Ads')} · Synced ${esc((m.synced_at||'').replace('T',' ').slice(0,16))} UTC</p></div><span class="badge approved">Supervised controls</span></div><div class="stat-strip"><span>Impressions: ${Number(t.impressions||0).toLocaleString()}</span><span>Clicks: ${Number(t.clicks||0).toLocaleString()}</span><span>CTR: ${esc(t.ctr_percent||0)}%</span><span>Cost: ${esc(money(t.cost_aed||0))}</span><span>Conversions: ${esc(t.conversions||0)}</span></div>${rows.length?`<div class="table-wrap" style="margin-top:18px"><table class="table"><thead><tr><th>Campaign</th><th>Status / Type</th><th>Impressions</th><th>Clicks</th><th>Cost</th><th>Conversions</th><th>Control</th></tr></thead><tbody>${rows.map(c=>`<tr><td><strong>${esc(c.name)}</strong><small>ID ${esc(c.id)}</small></td><td>${esc(c.status)}<small>${esc(c.channel)}</small></td><td>${Number(c.impressions||0).toLocaleString()}</td><td>${Number(c.clicks||0).toLocaleString()}</td><td>${esc(money(c.cost_aed||0))}</td><td>${esc(c.conversions||0)}</td><td>${c.status==='ENABLED'?btn('Pause','google-campaign-pause','danger mini',`data-id="${esc(c.id)}"`):c.status==='PAUSED'?btn('Enable','google-campaign-enable','primary mini',`data-id="${esc(c.id)}"`):''}</td></tr>`).join('')}</tbody></table></div>`:'<div class="empty"><h3>No campaign activity</h3><p>Google returned no campaign metrics for the last 30 days.</p></div>'}<hr><div class="panel-heading" style="padding:0"><div><h3>Conversion goals</h3><p class="sub">Completed bookings, WhatsApp clicks and phone calls.</p></div>${btn(goals.length?'Recheck goals':'Set up all three','google-conversions-setup','secondary')}</div>${goals.length?`<div class="checklist">${goals.map(g=>`<div class="check"><span class="check-icon">✓</span><div><b>${esc(g.name)}</b><small>${esc(g.status)} · ${esc(g.type)} · Website tag installation required</small></div></div>`).join('')}</div>`:'<div class="notice warning">The three Google Ads conversion actions have not been configured yet.</div>'}</div>`}
function trendChart(rows, key, color = '#4169ff') {
  if (!rows.length) return '<div class="chart-empty">Sync Google Ads to load the daily trend.</div>';
  const w = 720, h = 250, p = 28;
  const values = rows.map(row => Number(row[key]) || 0);
  const max = Math.max(...values, 1);
  const step = (w - 2 * p) / Math.max(rows.length - 1, 1);
  const points = values.map((value, i) => ({
    x: rows.length === 1 ? w / 2 : p + i * step,
    y: h - p - Math.max(0, value) / max * (h - 2 * p),
  }));
  const coords = points.map(({x, y}) => `${x},${y}`);
  const area = `M ${points[0].x},${h-p} L ${coords.join(' L ')} L ${points.at(-1).x},${h-p} Z`;
  const zones = points.map(({x, y}, i) => {
    const left = i === 0 ? p : x - step / 2;
    const right = i === points.length - 1 ? w - p : x + step / 2;
    const tooltipX = Math.max(p, Math.min(x + 10, w - p - 124));
    const tooltipY = y < 75 ? y + 12 : y - 47;
    const date = esc(rows[i].date);
    const value = esc(values[i].toLocaleString(undefined, {maximumFractionDigits: 2}));
    return `<g class="chart-point" tabindex="${i === 0 ? 0 : -1}" role="img" aria-label="${date}: ${value}">
      <rect x="${left}" y="${p}" width="${right-left}" height="${h-2*p}" fill="transparent"/>
      <circle cx="${x}" cy="${y}" r="3" fill="${color}"/>
      <g class="chart-point-tooltip" aria-hidden="true">
        <line x1="${x}" x2="${x}" y1="${p}" y2="${h-p}" stroke="${color}" stroke-dasharray="3 4"/>
        <circle cx="${x}" cy="${y}" r="6" fill="${color}"/>
        <rect x="${tooltipX}" y="${tooltipY}" width="124" height="40" rx="7"/>
        <text x="${tooltipX+9}" y="${tooltipY+15}">${date}</text>
        <text x="${tooltipX+9}" y="${tooltipY+31}" font-weight="700">${value}</text>
      </g></g>`;
  }).join('');
  const label = key === 'cost_aed' ? 'Spend' : 'Clicks';
  return `<svg class="trend-chart" viewBox="0 0 ${w} ${h}" role="group" aria-label="${label} trend">
    <defs><linearGradient id="fill-${esc(key)}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".25"/><stop offset="1" stop-color="${color}" stop-opacity=".02"/></linearGradient></defs>
    ${[0,.25,.5,.75,1].map(v => `<line x1="${p}" y1="${p+v*(h-p*2)}" x2="${w-p}" y2="${p+v*(h-p*2)}" stroke="#e1e5f4"/>`).join('')}
    <path d="${area}" fill="url(#fill-${esc(key)})"/>
    <polyline points="${coords.join(' ')}" fill="none" stroke="${color}" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
    <text x="${p}" y="${h-5}" class="chart-label">${esc(rows[0].date.slice(5))}</text>
    <text x="${w-p}" y="${h-5}" text-anchor="end" class="chart-label">${esc(rows.at(-1).date.slice(5))}</text>
    ${zones}</svg>`;
}
function campaignBars(rows){if(!rows.length)return '<div class="chart-empty">No campaign data available.</div>';const max=Math.max(...rows.map(x=>Number(x.clicks||0)),1);return `<div class="campaign-bars">${rows.map(c=>`<div class="bar-row"><div><b>${esc(c.name)}</b><small>${Number(c.impressions||0).toLocaleString()} impressions · ${esc(money(c.cost_aed||0))}</small></div><div class="bar-track"><i style="width:${Math.max(2,Number(c.clicks||0)*100/max)}%"></i></div><strong>${Number(c.clicks||0).toLocaleString()} clicks</strong></div>`).join('')}</div>`}
function analytics(){const d=state.workspace,m=d.google_metrics,g=d.integrations?.google||{};section('Analytics',`Campaign <span class="accent">analytics.</span>`,`Live Google Ads performance for the last 30 days.`,g.status==='connected'?btn('↻ Refresh analytics','google-sync','primary'):'');if(!m){$('viewContent').innerHTML=`<div class="panel empty"><span class="empty-icon">⌁</span><h3>No analytics snapshot yet</h3><p>Connect Google Ads and sync the last 30 days to populate this dashboard.</p>${g.status==='connected'?btn('Sync now','google-sync','primary'):'<button class="secondary" data-view="accounts">Open Ad Accounts</button>'}</div>`;return}const t=m.totals||{},daily=m.daily||[],cpc=Number(t.clicks)?Number(t.cost_aed)/Number(t.clicks):0,cvr=Number(t.clicks)?Number(t.conversions)*100/Number(t.clicks):0;$('viewContent').innerHTML=`<div class="grid analytics-kpis"><div class="card"><span class="icon">◉</span><span class="title">Impressions</span><div class="value">${Number(t.impressions||0).toLocaleString()}</div><span class="tiny">Ad views</span></div><div class="card"><span class="icon">↗</span><span class="title">Clicks</span><div class="value">${Number(t.clicks||0).toLocaleString()}</div><span class="tiny">${esc(t.ctr_percent||0)}% click-through rate</span></div><div class="card"><span class="icon">د.إ</span><span class="title">Spend</span><div class="value">${esc(money(t.cost_aed||0))}</div><span class="tiny">${esc(money(cpc))} average CPC</span></div><div class="card"><span class="icon">✓</span><span class="title">Conversions</span><div class="value">${esc(t.conversions||0)}</div><span class="tiny">${cvr.toFixed(2)}% conversion rate</span></div></div><div class="grid analytics-grid"><div class="panel panel-pad"><div class="chart-head"><div><h3>Daily spend</h3><p class="sub">AED across all connected campaigns</p></div><span class="badge">30 days</span></div>${trendChart(daily,'cost_aed','#4169ff')}</div><div class="panel panel-pad"><div class="chart-head"><div><h3>Daily clicks</h3><p class="sub">Traffic generated from Google Ads</p></div><span class="badge">30 days</span></div>${trendChart(daily,'clicks','#32d7d5')}</div></div><div class="panel panel-pad" style="margin-top:18px"><div class="chart-head"><div><h3>Campaign comparison</h3><p class="sub">Clicks, impressions and spend by campaign</p></div><span class="badge approved">Live data</span></div>${campaignBars(m.campaigns||[])}</div><p class="analytics-note">Synced ${esc((m.synced_at||'').replace('T',' ').slice(0,16))} UTC · Conversion totals remain zero until website tracking tags are installed.</p>`}
function accounts(){const d=state.workspace,g=d.integrations?.google||{status:'not_connected'},connected=g.status==='connected',authorized=g.status==='authorized';section('Ad Accounts',`Platform <span class="accent">connections.</span>`,`Connect and supervise official paid advertising accounts.`,connected?btn('↻ Sync last 30 days','google-sync','primary'):'');const accountText=connected?`${esc(g.account_name||'Google Ads account')} · Customer ${esc(g.customer_id)}${g.login_customer_id?` · Manager ${esc(g.login_customer_id)}`:''}`:authorized?'OAuth complete. Choose the Google Ads account for this workspace.':'Connect the Google user who can access this business’s Ads account.';$('viewContent').innerHTML=`<div class="notice ${connected?'info':'warning'}" style="margin-bottom:20px">${connected?`Google Ads account <b>${esc(g.customer_id)}</b> is securely connected to this workspace.`:authorized?'Google OAuth is authorized. Select the correct account before syncing or publishing.':'Connect Google Ads through the official authorization screen.'}</div><div class="grid settings-grid"><div class="panel panel-pad"><h3>Advertising platforms</h3><div class="provider"><span class="provider-logo">G</span><div class="details"><h4>Google Ads</h4><p>${accountText}</p></div><span class="badge ${connected?'approved':authorized?'pending':''}">${esc(connected?'Connected':authorized?'Account required':'Not connected')}</span></div><div style="display:flex;gap:9px;margin:12px 0 20px;flex-wrap:wrap">${authorized?btn('Choose Google Ads account','google-select-account','primary'):btn(connected?'Reconnect Google Ads':'Connect Google Ads','google-connect','primary')}${connected?btn('Set up 3 conversion goals','google-conversions-setup','secondary'):''}${connected||authorized?btn('Disconnect','google-disconnect','danger'):''}</div><div class="provider"><span class="provider-logo">M</span><div class="details"><h4>Meta Ads</h4><p>Facebook and Instagram integration is not connected.</p></div><span class="badge">Not connected</span></div></div><div class="panel panel-pad"><h3>Connection safeguards</h3><div class="checklist"><div class="check"><span class="check-icon">✓</span><div><b>Official Google OAuth</b><small>Authorization uses Google Accounts and the Google Ads scope.</small></div></div><div class="check"><span class="check-icon">✓</span><div><b>Encrypted refresh token</b><small>The long-lived credential is encrypted before database storage.</small></div></div><div class="check"><span class="check-icon">✓</span><div><b>Tenant-specific account</b><small>Each workspace must select an account accessible to its own Google login.</small></div></div><div class="check"><span class="check-icon">○</span><div><b>Website tags still required</b><small>Google conversion actions alone cannot record bookings, WhatsApp clicks or calls until their snippets are installed on the public website.</small></div></div></div></div></div>${connected?googleMetricsPanel(d.google_metrics):''}`}
function settings(){const d=state.workspace,owner=d.current_role==='owner',members=d.members||[],me=state.boot?.user?.email||'',ownerCount=members.filter(m=>m.role==='owner').length;section('Controls & Team',`Control the <span class="accent">boundaries.</span>`,`Tenant roles protect campaigns, budgets and advertising connections.`);$('viewContent').innerHTML=`<div class="grid settings-grid"><div class="panel panel-pad"><h3>Automation and spending policy</h3><p class="sub">The cap controls the sum of internally approved draft budgets. It is not a provider-side spending guarantee.</p>${owner?`<form id="settingsForm" class="form-fields"><label>Planning mode<select name="mode"><option value="manual" ${d.settings.mode==='manual'?'selected':''}>Manual</option><option value="supervised" ${d.settings.mode==='supervised'?'selected':''}>Supervised (recommended)</option><option value="autonomous" ${d.settings.mode==='autonomous'?'selected':''}>Autonomous (policy only)</option></select></label><label>Maximum approved budget (AED)<input name="budget_limit_aed" type="number" step="0.01" min="0" value="${esc(d.settings.budget_limit_aed)}" required></label><button class="primary" type="submit">Save controls →</button></form>`:'<div class="notice info">Only the workspace owner can change budgets and automation controls.</div>'}</div><div class="panel panel-pad"><h3>Team access</h3><p class="sub">Owners control accounts and approvals. Managers create campaign drafts. Viewers have read-only access.</p><div class="checklist">${members.map(m=>`<div class="check"><span class="check-icon">${m.role==='owner'?'◆':'○'}</span><div><b>${esc(m.email)}</b><small>${esc(pretty(m.role))}${m.email===me?' · You':''}</small></div>${owner&&m.email!==me&&!(m.role==='owner'&&ownerCount<2)?btn('Remove','member-remove','danger',`data-id="${esc(m.email)}" style="margin-left:auto" aria-label="Remove ${esc(m.email)} from this workspace"`):''}</div>`).join('')}</div>${owner?`<hr><form id="inviteForm" class="form-fields"><label>Email address<input name="email" type="email" required></label><label>Role<select name="role"><option value="manager">Manager</option><option value="viewer">Viewer</option></select></label><button class="secondary" type="submit">Create invitation link</button></form>`:''}</div><div class="panel panel-pad"><h3>Emergency stop</h3><div class="notice ${d.settings.stopped?'warning':'info'}" style="margin-bottom:18px">${d.settings.stopped?'● Stop is ACTIVE.':'● No emergency stop active.'}</div>${owner?(d.settings.stopped?btn('Resume supervised planning','resume','primary'):btn('STOP internal automation','stop','danger')):''}</div><div class="panel panel-pad"><h3>Privacy and isolation</h3><p class="sub">HttpOnly sessions, origin checks, CSRF protection, password hashing, encrypted provider tokens, tenant-scoped access and an audit trail.</p><p class="sub">Your role: <b>${esc(pretty(d.current_role))}</b></p></div></div>`}
function activity(){const d=state.workspace;section('Activity Log',`Every action, <span class="accent">accountable.</span>`,`Review campaign and policy changes for this spa workspace.`);$('viewContent').innerHTML=`<div class="panel"><div class="panel-heading"><h3>Recent activity</h3><span class="badge">Last 40 entries</span></div>${!d.audit.length?'<div class="empty"><span class="empty-icon">◷</span><h3>No activity yet</h3><p>Actions taken in this workspace will appear here.</p></div>':d.audit.map(x=>`<div class="audit-row"><div><b>${esc(x.action.replaceAll('.',' / ').replaceAll('_',' '))}</b><p>${esc(x.email||'System')} · ${esc(JSON.stringify(x.detail).slice(0,400))}</p></div><time>${esc((x.created_at||'').replace('T',' ').slice(0,16))} UTC</time></div>`).join('')}</div>`}
function seedAnalysisPanel(){const latest=state.workspace.seed_analysis,a=latest?.analysis,f=a?.forecast||{};return `<div class="panel panel-pad seed-analysis"><div class="panel-heading"><div><span class="eyebrow">SEED PERFORMANCE ANALYST</span><h3>Predict and improve campaign performance</h3><p class="sub">Tenant-scoped aggregate data only. Recommendations never change a live campaign automatically.</p></div>${state.boot.seed_configured?btn(latest?'Analyze latest data again':'Analyze with Seed','seed-analyze','primary'):'<span class="badge">Server setup required</span>'}</div>${a?`<div class="notice info"><b>${esc(a.executive_summary)}</b><p>Confidence: ${esc(a.confidence)} · Model: ${esc(latest.model||'Seed')} · ${esc((latest.created_at||'').replace('T',' ').slice(0,16))} UTC</p></div><div class="grid kpis seed-forecast"><div class="card"><span class="title">Predicted clicks</span><div class="value">${f.next_30_day_clicks==null?'—':Number(f.next_30_day_clicks).toLocaleString()}</div><span class="tiny">Next 30 days</span></div><div class="card"><span class="title">Predicted conversions</span><div class="value">${f.next_30_day_conversions==null?'—':Number(f.next_30_day_conversions).toLocaleString()}</div></div><div class="card"><span class="title">Predicted CPA</span><div class="value">${f.predicted_cpa_aed==null?'—':money(f.predicted_cpa_aed)}</div></div></div><p class="sub">${esc(f.basis||'')}</p><div class="seed-recommendations">${(a.recommendations||[]).map(r=>`<article><span class="badge ${esc(r.priority)}">${esc(r.priority)} priority</span><h4>${esc(r.title)}</h4><p>${esc(r.action)}</p><small>${esc(r.rationale)} · Watch: ${esc(r.metric_to_watch)}</small><div class="notice warning">Owner approval required before applying this change.</div></article>`).join('')}</div>${a.data_quality_notes?.length?`<div class="notice warning"><b>Data quality</b>${a.data_quality_notes.map(x=>`<p>${esc(x)}</p>`).join('')}</div>`:''}`:'<div class="empty"><p>Run an analysis after syncing Google Ads and collecting website behavior data.</p></div>'}</div>`}
function analyticsV2(){analytics();const labels={yesterday:'Yesterday',this_week:'This week',last_week:'Last week',last_30_days:'Last 30 days'},bar=document.createElement('div');bar.className='panel panel-pad';bar.style.marginBottom='18px';bar.innerHTML=`<div class="line-actions">${Object.entries(labels).map(([key,label])=>btn(label,'analytics-range',key===state.analyticsRange?'primary mini':'secondary mini',`data-range="${key}"`)).join('')}</div><p class="sub" style="margin:10px 0 0">Reporting period: <b>${esc(state.workspace.google_metrics?.period||labels[state.analyticsRange])}</b></p>`;$('viewContent').prepend(bar);if(state.workspace.integrations?.meta?.status==='connected')$('viewContent').insertAdjacentHTML('beforeend',metaMetricsPanel());$('viewContent').insertAdjacentHTML('beforeend',seedAnalysisPanel())}
function growthActions(){const connected=state.workspace.integrations?.google_growth?.status==='connected';return connected?`${btn('↻ Sync data','growth-sync','primary')}${btn('Disconnect','growth-disconnect','danger')}`:btn('Connect Google','growth-connect','primary')}
function ga4Panel(m){const g=m?.google_analytics,t=g?.totals||{};return `<div class="panel panel-pad" style="margin-top:18px"><div class="panel-heading" style="padding:0 0 16px"><div><h3>Google Analytics 4</h3><p class="sub">Website traffic for the previous 30 complete days. Only this workspace’s assigned property is displayed.</p></div>${g?'<span class="badge approved">Live GA4 data</span>':'<span class="badge">Not assigned</span>'}</div><form id="ga4PropertyForm" class="form-fields"><label>Exact GA4 property ID<input name="property" value="${esc(g?.property||'')}" placeholder="properties/123456789" pattern="properties/[0-9]+" required></label><button class="secondary" type="submit">Verify & assign to this workspace</button></form>${g?`<div class="grid kpis" style="margin-top:18px"><div class="card"><span class="title">Active users</span><div class="value">${Number(t.activeUsers||0).toLocaleString()}</div></div><div class="card"><span class="title">New users</span><div class="value">${Number(t.newUsers||0).toLocaleString()}</div></div><div class="card"><span class="title">Sessions</span><div class="value">${Number(t.sessions||0).toLocaleString()}</div></div><div class="card"><span class="title">Events</span><div class="value">${Number(t.eventCount||0).toLocaleString()}</div></div></div><div class="table-wrap" style="margin-top:18px"><table class="table"><thead><tr><th>Top page</th><th>Sessions</th><th>Active users</th></tr></thead><tbody>${(g.top_pages||[]).map(x=>`<tr><td><strong>${esc(x.page||'/')}</strong></td><td>${Number(x.sessions||0).toLocaleString()}</td><td>${Number(x.active_users||0).toLocaleString()}</td></tr>`).join('')||'<tr><td colspan="3">No page activity returned.</td></tr>'}</tbody></table></div>`:'<div class="notice info" style="margin-top:18px">Enter this workspace’s exact GA4 property ID to load its data. Other profiles are never listed.</div>'}</div>`}
function seo(){const d=state.workspace,m=d.growth_metrics,s=m?.search_console,t=s?.totals||{},sites=m?.search_console_sites||[],connected=d.integrations?.google_growth?.status==='connected';section('SEO Console',`Turn search into <span class="accent">customers.</span>`,`Monitor Search Console, Google Analytics and landing-page performance for this workspace.`,growthActions());if(!connected){$('viewContent').innerHTML='<div class="panel empty"><span class="empty-icon">↗</span><h3>Connect Google growth services</h3><p>Each tenant authorizes its own Google account. Adwise stores the authorization encrypted and keeps data inside that workspace.</p></div>';return}const sitePicker=sites.length?`<div class="panel panel-pad" style="margin-bottom:18px"><form id="searchConsolePropertyForm" class="form-fields"><label>Search Console property<select name="site_url" required>${sites.map(x=>`<option value="${esc(x.siteUrl)}" ${x.siteUrl===s?.site_url?'selected':''}>${esc(x.siteUrl)}</option>`).join('')}</select></label><button class="secondary" type="submit">Use this property</button></form></div>`:'';if(!s){$('viewContent').innerHTML=`${sitePicker}<div class="panel empty"><span class="empty-icon">↗</span><h3>No Search Console performance yet</h3><p>Sync the connected properties to load the previous 30 complete days.</p>${btn('Sync now','growth-sync','primary')}</div>${ga4Panel(m)}${m?.errors?.length?`<div class="notice warning" style="margin-top:18px">${m.errors.map(esc).join(' · ')}</div>`:''}`;return}const table=(rows,label)=>`<div class="panel panel-pad"><h3>${label}</h3><div class="table-wrap"><table class="table"><thead><tr><th>${label==='Top queries'?'Query':'Page'}</th><th>Clicks</th><th>Impressions</th></tr></thead><tbody>${(rows||[]).map(x=>`<tr><td><strong>${esc(x.name)}</strong></td><td>${Number(x.clicks||0).toLocaleString()}</td><td>${Number(x.impressions||0).toLocaleString()}</td></tr>`).join('')||'<tr><td colspan="3">No rows returned.</td></tr>'}</tbody></table></div></div>`;const sitemapDefault=s.site_url.startsWith('https://')?new URL('/sitemap.xml',s.site_url).href:'';$('viewContent').innerHTML=`${sitePicker}<div class="grid kpis"><div class="card"><span class="title">Organic clicks</span><div class="value">${Number(t.clicks||0).toLocaleString()}</div><span class="tiny">Last 30 complete days</span></div><div class="card"><span class="title">Impressions</span><div class="value">${Number(t.impressions||0).toLocaleString()}</div><span class="tiny">Google Search visibility</span></div><div class="card"><span class="title">Average CTR</span><div class="value">${esc(t.ctr_percent||0)}%</div><span class="tiny">Clicks per impression</span></div><div class="card"><span class="title">Average position</span><div class="value">${esc(t.position||0)}</div><span class="tiny">Across returned queries</span></div></div><div class="notice info" style="margin:18px 0">Property: <b>${esc(s.site_url)}</b> · ${esc(s.start_date)} to ${esc(s.end_date)}</div><div class="grid settings-grid">${table(s.top_queries,'Top queries')}${table(s.top_pages,'Top pages')}</div><div class="panel panel-pad" style="margin-top:18px"><h3>Submit a sitemap</h3><p class="sub">Send an approved tenant sitemap directly to the connected Search Console property.</p><form id="sitemapForm" class="form-fields"><label>Search Console property<input name="site_url" value="${esc(s.site_url)}" readonly required></label><label>Sitemap URL<input name="sitemap_url" type="url" value="${esc(sitemapDefault)}" placeholder="https://example.com/sitemap.xml" required></label><button class="primary" type="submit">Submit sitemap to Google →</button></form><div class="notice warning">This changes the tenant’s Search Console account and always requires confirmation.</div></div>${ga4Panel(m)}${m.errors?.length?`<div class="notice warning" style="margin-top:18px">${m.errors.map(esc).join(' · ')}</div>`:''}`}
function businessProfile(){const d=state.workspace,m=d.growth_metrics||{},connected=d.integrations?.google_growth?.status==='connected',locations=m.locations||[],accounts=m.business_accounts||[],account=accounts[0];section('Business Profile',`Local presence, <span class="accent">organized.</span>`,`Review only the Business Profile assigned to this workspace.`,growthActions());if(!connected){$('viewContent').innerHTML='<div class="panel empty"><span class="empty-icon">⌖</span><h3>Connect Google Business Profile</h3><p>Use the Google account that owns or manages this tenant’s business locations.</p></div>';return}$('viewContent').innerHTML=`<div class="panel panel-pad" style="margin-bottom:18px"><form id="businessAccountForm" class="form-fields"><label>Exact Business Profile account ID<input name="account_name" value="${esc(account?.name||'')}" placeholder="accounts/123456789" pattern="accounts/[0-9]+" required></label><button class="secondary" type="submit">Verify & assign to this workspace</button></form><p class="sub">Other Business Profile accounts are never listed in this workspace.</p></div><div class="grid settings-grid"><div class="panel panel-pad"><h3>Assigned business account</h3>${account?`<div class="check"><span class="check-icon">✓</span><div><b>${esc(account.accountName||account.name)}</b><small>${esc(account.type||'Google Business Profile')} · ${esc(account.verificationState||'')}</small></div></div>`:'<div class="empty"><p>No Business Profile is assigned yet.</p></div>'}</div><div class="panel panel-pad"><h3>Locations</h3>${locations.length?locations.map(x=>`<div class="check"><span class="check-icon">⌖</span><div><b>${esc(x.title||x.name)}</b><small>${esc(x.websiteUri||'Website not added')} · ${x.phoneNumbers?'Phone added':'Phone not added'}</small></div></div>`).join(''):'<div class="empty"><p>No locations are available for the assigned account.</p></div>'}</div></div>${m.errors?.length?`<div class="notice warning" style="margin-top:18px">${m.errors.map(esc).join(' · ')}</div>`:''}`}
function heatmapVisual(h){const max=Math.max(1,...(h.points||[]).map(x=>Number(x.clicks)));return `<div class="heatmap-canvas" aria-label="Click heatmap">${(h.points||[]).map(x=>{const n=Number(x.clicks),size=18+30*n/max;return `<i title="${n} click${n===1?'':'s'}" style="left:${(Number(x.x_bucket)+.5)*5}%;top:${(Number(x.y_bucket)+.5)*5}%;width:${size}px;height:${size}px;opacity:${.35+.55*n/max}"></i>`}).join('')}<span>Top of page</span><span>Bottom of page</span></div>`}
function tracking(){const t=state.workspace.tracking||{},e=t.events||{},h=state.workspace.heatmap||{},f=h.forecast||{},meta=!!t.meta_pixel_id,tiktok=!!t.tiktok_pixel_id,heat=!!t.heatmaps_enabled,ready=meta||tiktok||heat,snippet=`<!-- In your consent callback, set window.adwiseAnalyticsConsent=true before loading this tag. -->\n<script async src="${location.origin}/tracking/${state.tenant}.js"></script>`;section('Pixels & Tracking',`Measure every <span class="accent">interaction.</span>`,`Configure tenant-specific pixels and privacy-safe click heatmaps.`);$('viewContent').innerHTML=`<div class="grid settings-grid"><div class="panel panel-pad"><h3>Tenant tracking configuration</h3><form id="trackingForm" class="form-fields"><label>Meta Pixel ID<input name="meta_pixel_id" inputmode="numeric" value="${esc(t.meta_pixel_id||'')}" placeholder="Numbers only"></label><label>TikTok Pixel ID<input name="tiktok_pixel_id" value="${esc(t.tiktok_pixel_id||'')}" placeholder="TikTok Pixel ID"></label><label>Lead event<input name="lead_event" value="${esc(e.lead||'Lead')}" required></label><label>Booking event<input name="booking_event" value="${esc(e.booking||'Schedule')}" required></label><label class="check-row"><input name="heatmaps_enabled" type="checkbox" ${heat?'checked':''}> Enable first-party click and engagement heatmaps</label><label>Approved website domains<textarea name="allowed_domains" rows="3" placeholder="example.com&#10;www.example.com">${esc((t.allowed_domains||[]).join('\n'))}</textarea><small>Exact domains only. Data from any other website is rejected.</small></label><button class="primary" type="submit">Save tracking setup →</button></form>${ready?`<div style="margin-top:20px"><h3>Website installation</h3><p class="sub">Load this only after the consent manager permits analytics. Set the consent flag to false when consent is withdrawn.</p><pre class="notice info" id="trackingSnippet" style="white-space:pre-wrap;word-break:break-all">${esc(snippet)}</pre>${btn('Copy installation tag','copy-tracking-code','secondary')}<p class="sub">Add <code>data-adwise-private</code> to any section that must never be measured. Adwise never captures text, form values, keystrokes, IP addresses or visitor IDs.</p></div>`:''}</div><div class="panel panel-pad"><h3>Installation status</h3><div class="checklist"><div class="check"><span class="check-icon">${meta?'✓':'○'}</span><div><b>Meta Pixel ${meta?'configured':'not configured'}</b></div></div><div class="check"><span class="check-icon">${tiktok?'✓':'○'}</span><div><b>TikTok Pixel ${tiktok?'configured':'not configured'}</b></div></div><div class="check"><span class="check-icon">${heat?'✓':'○'}</span><div><b>Heatmaps ${heat?'enabled':'disabled'}</b><small>${heat?'90-day retention · consent gated · workspace isolated':'Enable and add the tenant website domain.'}</small></div></div></div><div class="notice warning">Update the website privacy notice before enabling analytics heatmaps.</div></div></div><div class="panel panel-pad heatmap-panel"><div class="panel-heading"><div><h3>Website behavior heatmap</h3><p class="sub">${h.selected_page?`${esc(h.selected_page)} · previous ${h.range_days} days`:'Waiting for consented website activity.'}</p></div>${h.pages?.length?btn('Delete heatmap data','heatmap-clear','danger mini'):''}</div>${h.pages?.length?`<div class="grid kpis heatmap-kpis"><div class="card"><span class="title">Next-period views</span><div class="value">${Number(f.next_period_views||0).toLocaleString()}</div><span class="tiny">${esc(f.confidence||'low')} confidence estimate</span></div><div class="card"><span class="title">Clicks per view</span><div class="value">${esc(f.clicks_per_view||0)}</div></div><div class="card"><span class="title">Active time / view</span><div class="value">${esc(f.active_seconds_per_view||0)}s</div></div><div class="card"><span class="title">Average scroll</span><div class="value">${esc(f.average_scroll_percent||0)}%</div></div></div><div class="notice info heatmap-insights"><b>What to improve next</b>${(h.recommendations||[]).map(x=>`<p>${esc(x)}</p>`).join('')}</div>`:''}${h.selected_page?heatmapVisual(h):'<div class="empty"><p>No heatmap events received yet.</p></div>'}${h.pages?.length?`<div class="table-wrap" style="margin-top:18px"><table class="table"><thead><tr><th>Page</th><th>Views</th><th>Clicks</th><th>Active time</th><th>Max scroll</th></tr></thead><tbody>${h.pages.map(x=>`<tr><td><button class="link-button" data-action="heatmap-page" data-page="${esc(x.page_path)}">${esc(x.page_path)}</button></td><td>${Number(x.views||0).toLocaleString()}</td><td>${Number(x.clicks||0).toLocaleString()}</td><td>${Math.round(Number(x.active_seconds||0)/60)} min</td><td>${Number(x.max_scroll||0)}%</td></tr>`).join('')}</tbody></table></div>`:''}</div>`}
function accountsV2(){accounts();const panels=$('viewContent').querySelectorAll('.panel'),platforms=panels[0];if(platforms){platforms.insertAdjacentHTML('beforeend','<div class="provider"><span class="provider-logo">T</span><div class="details"><h4>TikTok Ads</h4><p>Campaign planning is available. Official TikTok Business authorization and Marketing API approval are required for publishing.</p></div><span class="badge">Not connected</span></div>');const meta=[...platforms.querySelectorAll('h4')].find(x=>x.textContent==='Meta Ads');if(meta)meta.nextElementSibling.textContent='Campaign planning is available. Official Meta Business authorization and Marketing API permissions are required for publishing.'}}
function accountsV3(){accounts();const panel=$('viewContent').querySelector('.panel'),meta=state.workspace.integrations?.meta||{status:'not_connected'},tiktok=state.workspace.integrations?.tiktok||{status:'not_connected'},metaHeading=[...panel.querySelectorAll('h4')].find(x=>x.textContent==='Meta Ads'),metaRow=metaHeading?.closest('.provider');if(metaRow){metaHeading.nextElementSibling.textContent=meta.status==='connected'?`${meta.account_name||'Meta Ads'} · ${meta.customer_id}`:'Connect Facebook and Instagram advertising through official Meta authorization.';const badge=metaRow.querySelector('.badge');badge.textContent=meta.status==='connected'?'Connected':'Not connected';badge.className=`badge ${meta.status==='connected'?'approved':''}`;metaRow.insertAdjacentHTML('afterend',`<div class="line-actions" style="margin:10px 0 20px">${btn(meta.status==='connected'?'Reconnect Meta Ads':'Connect Meta Ads','meta-connect','primary')}${meta.status==='connected'?btn('Disconnect','meta-disconnect','danger'):''}</div>`)}const connected=tiktok.status==='connected',authorized=tiktok.status==='authorized',tiktokText=connected?`${esc(tiktok.account_name||'TikTok Ads')} · Advertiser ${esc(tiktok.customer_id)}`:authorized?'TikTok authorization complete. Choose the advertiser account for this workspace.':'Connect TikTok Ads Manager through the official advertiser authorization flow.';panel.insertAdjacentHTML('beforeend',`<div class="provider"><span class="provider-logo">T</span><div class="details"><h4>TikTok Ads Manager</h4><p>${tiktokText}</p></div><span class="badge ${connected?'approved':authorized?'pending':''}">${connected?'Connected':authorized?'Account required':'Not connected'}</span></div><div class="line-actions" style="margin:10px 0 0">${authorized?btn('Choose TikTok advertiser','tiktok-select-account','primary'):btn(connected?'Reconnect TikTok Ads':'Connect TikTok Ads','tiktok-connect','primary')}${connected?btn('Sync TikTok Ads','tiktok-sync','secondary'):''}${connected||authorized?btn('Disconnect','tiktok-disconnect','danger'):''}</div>${connected?tiktokMetricsPanel(state.workspace.tiktok_metrics):''}`)}

function tiktokMetricsPanel(data){if(!data)return '<div class="notice info" style="margin-top:14px">Connected. TikTok Ads data will appear after the first sync.</div>';const t=data.totals||{};return `<div class="grid kpis" style="margin-top:18px"><div class="card"><span class="title">Campaigns</span><div class="value">${Number(t.campaigns||0).toLocaleString()}</div></div><div class="card"><span class="title">Spend</span><div class="value">${esc(data.currency||'')} ${Number(t.spend||0).toLocaleString()}</div></div><div class="card"><span class="title">Impressions</span><div class="value">${Number(t.impressions||0).toLocaleString()}</div></div><div class="card"><span class="title">Clicks</span><div class="value">${Number(t.clicks||0).toLocaleString()}</div></div></div><p class="sub">TikTok Ads Manager synced ${esc(data.updated_at||'')}</p>`}
function overviewV2(){overview();const integrations=state.workspace.integrations||{},connected=['google','meta','tiktok'].filter(provider=>integrations[provider]?.status==='connected'),accountCheck=[...document.querySelectorAll('.check')].find(item=>item.querySelector('b')?.textContent==='Advertising accounts'),emptyNotice=[...document.querySelectorAll('.notice.warning')].find(item=>item.textContent.includes('No live campaign metrics'));if(accountCheck){accountCheck.querySelector('.check-icon').textContent=connected.length?'✓':'○';accountCheck.querySelector('small').textContent=connected.length?`${connected.map(provider=>provider==='google'?'Google Ads':provider==='meta'?'Meta Ads':'TikTok Ads').join(', ')} connected to this workspace.`:'No advertising platform is connected to this workspace.'}if(emptyNotice&&connected.length){emptyNotice.className='notice info';emptyNotice.textContent='Live advertising data is available from the connected platforms. Campaign changes still require explicit confirmation.'}}
function googleAudiencePanel(metrics) {
  if (!metrics) return '';
  const breakdowns = metrics.audience_breakdowns;
  const currency = /^[A-Z]{3}$/.test(metrics.currency || '') ? metrics.currency : 'AED';
  const number = value => Number(value || 0).toLocaleString();
  const amount = value => value == null ? '—' : `${esc(currency)} ${number(value)}`;
  const sections = [['age', 'Age ranges'], ['location', 'Country location'], ['gender', 'Gender'],
                    ['device', 'Devices'], ['network', 'Ad networks']];
  const report = ([key, label]) => {
    const group = breakdowns[key];
    if (!group?.rows?.length) return `<details><summary>${label}</summary><p class="sub">${group?.status === 'unavailable'
      ? 'Google Ads could not return this breakdown.' : 'No rows for this reporting period.'}</p></details>`;
    return `<details ${key === 'age' || key === 'location' ? 'open' : ''}><summary>${label}</summary>
      <div class="table-wrap"><table class="table"><thead><tr><th scope="col">Segment</th><th scope="col">Clicks</th>
      <th scope="col">Impressions</th><th scope="col">CTR</th><th scope="col">Spend</th><th scope="col">Avg. CPC</th>
      <th scope="col">Conversions</th></tr></thead><tbody>${group.rows.map(row => `<tr><th scope="row">${esc(row.label)}</th>
      <td>${number(row.clicks)}</td><td>${number(row.impressions)}</td><td>${row.ctr_percent == null ? '—' : number(row.ctr_percent) + '%'}</td>
      <td>${amount(row.cost)}</td><td>${amount(row.average_cpc)}</td><td>${number(row.conversions)}</td></tr>`).join('')}
      </tbody></table></div></details>`;
  };
  return `<div class="panel panel-pad" style="margin-top:18px"><h3>Google Ads audience breakdowns</h3>
    <p class="sub">${esc(metrics.period)} · Aggregate data. Country is Google-reported location. Google Ads does not provide nationality.
    Google may withhold some rows, so breakdown totals can differ from campaign totals.</p>
    ${breakdowns ? sections.map(report).join('') : '<p>Refresh analytics to load the breakdowns.</p>'}</div>`;
}

function growthAdvicePanel() {
  const ads = state.workspace.google_metrics;
  const search = state.workspace.growth_metrics?.search_console;
  const number = value => Number(value || 0).toLocaleString();
  const reviewCampaign = [...(ads?.campaigns || [])].filter(row => row.clicks >= 30 && !Number(row.conversions))
    .sort((a, b) => b.clicks - a.clicks)[0];
  const country = ads?.audience_breakdowns?.location?.rows?.find(row => row.clicks >= 20 && row.label !== 'Unknown');
  const query = [...(search?.top_queries || [])].filter(row => row.impressions >= 100 && row.clicks / row.impressions < 0.02)
    .sort((a, b) => b.impressions - a.impressions)[0];
  const priorityPage = [...(search?.top_pages || [])].filter(row => row.impressions >= 100)
    .sort((a, b) => b.impressions - a.impressions)[0];
  const adsTip = reviewCampaign
    ? `${esc(reviewCampaign.name)} recorded ${number(reviewCampaign.clicks)} clicks and no recorded conversions. Check conversion tags, search intent, and the landing page before changing spend.`
    : ads ? 'Compare conversion cost and volume across campaigns. Review tracking and use a longer period when results are sparse.'
      : 'Connect Google Ads and sync performance to get campaign-specific suggestions.';
  const locationTip = country ? `Review targeting for ${esc(country.label)} (${number(country.clicks)} clicks). Compare conversions and spend with the locations you serve before adjusting targeting.` : '';
  const seoTip = query ? `“${esc(query.name)}” has ${number(query.impressions)} impressions and ${number(query.clicks)} clicks. Review which page ranks and test a title and description that better match that search.`
    : search ? 'Use Search Console to find pages with sustained impressions and few clicks. Improve titles, page content, and internal links where they match search intent.'
      : 'Connect a Search Console property and sync it to identify query and page opportunities.';
  return `<div class="panel panel-pad" style="margin-top:18px"><h3>Growth recommendations</h3>
    <div class="grid settings-grid">
      <div><h4>Google Ads</h4><p>${adsTip}</p>${locationTip ? `<p>${locationTip}</p>` : ''}</div>
      <div><h4>SEO</h4><p>${seoTip}</p></div>
      <div><h4>GEO · AI search visibility</h4><p>Make key service and location information easy to find in visible page text.
        Answer common customer questions directly, support important claims, and keep your business details consistent.</p>
        ${priorityPage ? `<p>Start by reviewing <strong style="overflow-wrap:anywhere">${esc(priorityPage.name)}</strong>, which recorded ${number(priorityPage.impressions)} Search impressions in the selected property.</p>` : ''}
        <p>Check indexing and make sure any structured data matches what visitors can read. Search Console includes Google AI feature traffic in its overall Web search report.</p>
        <p><a href="https://developers.google.com/search/docs/appearance/ai-features" target="_blank" rel="noopener noreferrer">Google’s AI search guidance</a></p></div>
    </div></div>`;
}

const googleAdStatusByWorkspace = new WeakMap();

function adStatusTable(ads, statusFor) {
  if (!ads.length) return '<p class="sub">No ads in this report.</p>';
  return `<div class="table-wrap"><table class="table"><thead><tr><th scope="col">Ad</th>
    <th scope="col">Campaign / ad group</th><th scope="col">Status</th></tr></thead><tbody>
    ${ads.map(ad => {
      const [value, configured] = statusFor(ad);
      const label = ({ELIGIBLE:'Active · eligible', ACTIVE:'Active', LIMITED:'Limited',
        ENABLED:'Enabled · delivery unknown', DISABLED:'Inactive'})[value] || value.replaceAll('_', ' ').toLowerCase();
      const tone = ['ACTIVE','ELIGIBLE'].includes(value) ? 'approved' : value === 'LIMITED' ? 'pending' : '';
      const name = ad.name || (ad.type ? ad.type.replaceAll('_',' ').toLowerCase() : 'Ad');
      return `<tr><th scope="row">${esc(name)}<small>ID ${esc(ad.id)}</small></th>
        <td>${esc(ad.campaign || '—')}${ad.ad_group ? `<small>${esc(ad.ad_group)}</small>` : ''}</td>
        <td><span class="badge ${tone}">${esc(label)}</span>
        ${configured && configured !== value ? `<small>Setting: ${esc(configured.toLowerCase())}</small>` : ''}</td></tr>`;
    }).join('')}</tbody></table></div>`;
}

function adDeliveryPanel() {
  const workspace = state.workspace;
  const google = googleAdStatusByWorkspace.get(workspace);
  const meta = workspace.meta?.metrics;
  const tiktok = workspace.tiktok_metrics;
  const sections = [];
  if (workspace.integrations?.google?.status === 'connected') {
    sections.push(`<div><h4>Google Ads</h4><button class="secondary mini" type="button" data-google-ad-status
      ${google?.loading ? 'disabled' : ''}>${google?.loading ? 'Checking…' : google?.ads ? 'Refresh ad status' : 'Load ad status'}</button>
      ${google?.error ? `<p class="sub" role="status">${esc(google.error)}</p>` : ''}
      ${google?.ads ? `<p class="sub">Checked ${esc(google.checked_at)}</p>` +
        adStatusTable(google.ads, ad => [ad.primary_status || 'UNKNOWN', ad.status]) : ''}</div>`);
  }
  if (workspace.integrations?.meta?.status === 'connected') {
    sections.push(`<div><h4>Meta Ads</h4>${meta?.ads ? `<p class="sub">Last sync ${esc(meta.synced_at)}</p>` +
      adStatusTable(meta.ads.map(ad => ({...ad,campaign:(meta.campaigns || []).find(c => c.id === ad.campaign_id)?.name})),
        ad => [ad.effective_status || 'UNKNOWN', ad.status]) : '<p class="sub">Ad statuses appear after the next Meta sync.</p>'}</div>`);
  }
  if (workspace.integrations?.tiktok?.status === 'connected') {
    sections.push(`<div><h4>TikTok Ads</h4>${tiktok?.ads ? `<p class="sub">Last sync ${esc(tiktok.updated_at)}</p>` +
      adStatusTable(tiktok.ads.map(ad => ({id:ad.ad_id,name:ad.ad_name,status:ad.operation_status,
        campaign:(tiktok.campaigns || []).find(c => c.campaign_id === ad.campaign_id)?.campaign_name,
        delivery:ad.secondary_status})), ad => [ad.delivery || 'UNKNOWN', ad.status]) :
      '<p class="sub">Ad statuses appear after the next TikTok sync.</p>'}</div>`);
  }
  return sections.length ? `<div id="adDeliveryPanel" class="panel panel-pad" style="margin-top:18px">
    <h3>Individual ad status</h3><p class="sub">Eligibility can differ from the ad’s on/off setting. An eligible ad may not have recent impressions.</p>
    ${sections.join('<hr>')}</div>` : '';
}

document.addEventListener('click', async event => {
  if (!event.target.closest('[data-google-ad-status]') || !tenantReady()) return;
  const workspace = state.workspace;
  const previous = googleAdStatusByWorkspace.get(workspace);
  if (previous?.loading) return;
  const repaint = () => {
    const panel = $('adDeliveryPanel');
    if (state.workspace === workspace && tenantReady() && panel) panel.outerHTML = adDeliveryPanel();
  };
  googleAdStatusByWorkspace.set(workspace, {...previous, error:null, loading:true});
  repaint();
  try {
    const data = await req(`/api/workspaces/${encodeURIComponent(workspace.tenant.id)}/integrations/google/ad-status`);
    googleAdStatusByWorkspace.set(workspace, data);
  } catch {
    googleAdStatusByWorkspace.set(workspace, {...previous, error:'Google Ads status could not be refreshed. Try again.'});
  }
  repaint();
});

function analyticsWithAdvice() {
  analyticsV2();
  $('viewContent').insertAdjacentHTML('beforeend', adDeliveryPanel() + googleAudiencePanel(state.workspace.google_metrics) + growthAdvicePanel());
}

function seoWithAdvice() {
  seo();
  $('viewContent').insertAdjacentHTML('beforeend', growthAdvicePanel());
}

const pendingHeatmaps = new WeakSet();
function trackingWithHeatmap() {
  tracking();
  const workspace = state.workspace;
  if (workspace.heatmap || !workspace.tracking?.heatmaps_enabled || pendingHeatmaps.has(workspace)) return;
  pendingHeatmaps.add(workspace);
  req(`/api/workspaces/${encodeURIComponent(workspace.tenant.id)}/heatmap`).then(report => {
    if (state.workspace !== workspace || workspace.heatmap) return;
    workspace.heatmap = report;
    if (state.view === 'tracking') render();
  }).catch(() => {
    if (state.workspace === workspace && state.view === 'tracking') toast('Heatmap could not be loaded.',true);
  }).finally(() => pendingHeatmaps.delete(workspace));
}

function render(){if(!state.workspace||state.tenantLoading)return;({overview:overviewV2,analytics:analyticsWithAdvice,seo:seoWithAdvice,business:businessProfile,tracking:trackingWithHeatmap,campaigns,approvals,assistant:assistantV2,accounts:accountsV4,settings,activity}[state.view]||overviewV2)();document.querySelectorAll('select[name="provider"]').forEach(select=>{if(!select.querySelector('option[value="tiktok"]'))select.insertAdjacentHTML('beforeend','<option value="tiktok">TikTok Ads</option>')})}
async function syncAnalyticsRange(range) {
  if (state.busy || !tenantReady()) return;
  const workspace = state.workspace;
  state.busy = true;
  toast('Refreshing Google Ads analytics…');
  const button = document.querySelector('[data-action="google-sync"]');
  const oldLabel = button?.textContent;
  if (button) { button.disabled = true; button.textContent = 'Refreshing…'; }
  try {
    const result = await req(`/api/workspaces/${encodeURIComponent(workspace.tenant.id)}/integrations/google/sync?range=${encodeURIComponent(range)}&force=true`,'POST',{});
    if (state.workspace !== workspace || !tenantReady()) return;
    state.analyticsRange = range;
    workspace.google_metrics = result;
    render();
    toast(`${result.period} analytics loaded.`);
  } catch (error) {
    if (state.workspace === workspace) toast(error.message, true);
  } finally {
    if (button?.isConnected) { button.disabled = false; button.textContent = oldLabel; }
    state.busy = false;
  }
}
async function heatmapAction(act,page=''){if(state.busy)return;try{state.busy=true;const base=`/api/workspaces/${encodeURIComponent(state.tenant)}/heatmap`;if(act==='heatmap-clear'){if(!confirm('Delete all heatmap events for this workspace? This cannot be undone.'))return;await req(base,'DELETE',{});await loadTenant(state.tenant);toast('Heatmap data deleted.');return}state.workspace.heatmap=await req(`${base}?page=${encodeURIComponent(page)}`);render()}catch(e){toast(e.message,true)}finally{state.busy=false}}
async function seedAnalysis(){if(state.busy)return;if(!confirm('Send this workspace’s aggregate campaign and website metrics to Seed for advisory analysis? No live changes will be made.'))return;try{state.busy=true;toast('Seed is analyzing current performance…');const result=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/agent/performance-analysis`,'POST',{});state.workspace.seed_analysis={analysis:result.analysis,model:result.model,created_at:result.created_at};render();toast(result.cached?'Current Seed analysis loaded.':'New Seed analysis completed.')}catch(e){toast(e.message,true)}finally{state.busy=false}}
function updateAssetRequirements(){const provider=$('campaignForm').elements.provider.value,text={google:'Google Search uses headlines and descriptions during the publishing step. Optional images must be public HTTPS URLs.',meta:'Meta requires at least one public HTTPS image or video URL. Recommended starting formats: square/vertical images and short vertical video.',tiktok:'TikTok requires at least one public HTTPS video URL. Use a mobile-first vertical video with clear audio, captions and a strong opening.'}[provider];$('assetRequirements').textContent=text}
async function suggestAudience(){if(state.busy)return;const f=$('campaignForm'),service=f.elements.service.value.trim(),location=f.elements.audience_location.value.trim(),box=$('campaignResearch');if(!service||!location){toast('Add the service and target location before researching.',true);return}const payload={provider:f.elements.provider.value,objective:f.elements.objective.value,service,budget_aed:f.elements.budget_aed.value||'0',audience_location:location,landing_url:f.elements.landing_url.value.trim(),brief:f.elements.brief.value.trim()};try{state.busy=true;box.className='notice info';box.textContent='Researching current platform and business sources…';const x=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/agent/recommend-campaign`,'POST',payload),r=x.recommendation,e=x.evidence;f.elements.audience_source.value='suggested';f.elements.audience_age_min.value=r.audience_age_min;f.elements.audience_age_max.value=r.audience_age_max;f.elements.audience_gender.value=r.audience_gender;f.elements.audience_interests.value=r.audience_interests.join(', ');f.elements.placements.value=r.placements.join(', ');f.elements.call_to_action.value=r.call_to_action;f.elements.research_payload.value=JSON.stringify({recommendation:r,evidence:e});const list=(title,items)=>items?.length?`<p><b>${esc(title)}:</b> ${items.map(esc).join(' · ')}</p>`:'';box.innerHTML=`<p><b>Research confidence: ${esc(r.confidence)}</b> · ${esc(r.audience_summary)}</p><p class="sub">AI: ${esc(e.ai_provider||'configured provider')} · Research: ${esc(e.research_mode||'source grounded')}</p>${list('Creative angles',r.creative_angles)}${list('Assets to provide',r.asset_requirements)}${list('Missing inputs',r.missing_inputs)}${list('Assumptions',r.assumptions)}${e.sources?.length?`<p><b>Sources:</b> ${e.sources.map(s=>`<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title)}</a>`).join(' · ')}</p>`:''}<p class="sub">Advisory draft only. Review account eligibility and current specifications before publishing.</p>`;toast('Research-backed recommendation added. Review every field.');updateAssetRequirements()}catch(e){box.className='notice warning';box.textContent=e.message;toast(e.message,true)}finally{state.busy=false}}
async function action(act,id){if(state.busy)return;const tid=encodeURIComponent(state.tenant), base=`/api/workspaces/${tid}`;try{state.busy=true;if(act==='logout'){await req('/api/logout','POST',{});showAuth();return}if(act==='member-remove'){if(!confirm(`Remove ${id} from "${state.workspace?.tenant?.name||'this workspace'}"?\n\nThey lose access to this workspace immediately. Their other workspaces, this workspace's integrations and its history are not affected.`))return;await req(`${base}/members/remove`,'POST',{email:id});await loadTenant(state.tenant);toast(`${id} no longer has access to this workspace.`);return}if(act==='new-campaign'){$('campaignForm').reset();$('campaignResearch').className='notice info hidden';$('campaignResearch').textContent='';$('campaignDialog').showModal();return}if(act==='close-dialog'){$('campaignDialog').close();return}if(act==='close-publish'){$('publishDialog').close();return}if(act==='publish-google'){const c=state.workspace.campaigns.find(x=>x.id===id);if(!c)throw Error('Campaign not found');const f=$('publishForm');f.reset();f.elements.campaign_id.value=c.id;f.elements.daily_budget_aed.value=dailyWithinBudget(c.budget_aed,f.elements.duration_days.value);f.elements.final_url.value=c.landing_url;f.elements.keywords.value=[c.service,`${c.service} Abu Dhabi`,`${c.service} near me`].filter(Boolean).join('\n');f.elements.headlines.value=[c.name.slice(0,30),(c.service||'Be Relax Massage').slice(0,30),'Book Your Massage Today'].join('\n');f.elements.descriptions.value=[(c.copy||'Relax with professional spa treatments and book your appointment today.').slice(0,90),'Professional massage treatments in Abu Dhabi. Book your relaxing visit online.'].join('\n');f.elements.callouts.value='Professional Therapists\nEasy Online Booking\nRelaxing Spa Experience';$('publishDialog').showModal();return}if(act==='go-assistant'||act==='go-campaigns'){state.view=act==='go-assistant'?'assistant':'campaigns';render();return}if(act==='google-connect'){const x=await req(`${base}/integrations/google/start`,'POST',{});window.location.assign(x.authorization_url);return}if(act==='google-disconnect'){if(!confirm('Disconnect Google Ads from this workspace?'))return;await req(`${base}/integrations/google/disconnect`,'POST',{});await loadTenant(state.tenant);toast('Google Ads disconnected.');return}if(act==='save-plan'){if(!state.lastAI)return;state.view='campaigns';render();$('campaignForm').reset();for(let k of ['provider','objective','service','budget_aed']){$('campaignForm').elements[k].value=state.lastAI.input[k]}$('campaignForm').elements['name'].value=state.lastAI.input.service+' — campaign';$('campaignForm').elements['brief'].value=state.lastAI.plan.slice(0,6000);$('campaignDialog').showModal();toast('Plan attached. Review ad copy and add an HTTPS booking URL.');return}if(act==='approve'&&!confirm('Approve this campaign plan internally? NO ads will be published.'))return;if(act==='stop'&&!confirm('Stop internal planning and approvals for this spa?'))return;if(act==='archive'&&!confirm('Archive this internal campaign proposal?'))return;let endpoint={submit:'submit',approve:'approve',reject:'reject',archive:'archive'}[act];if(endpoint){await req(`${base}/campaigns/${encodeURIComponent(id)}/${endpoint}`,'POST',{});toast(`Campaign ${endpoint} completed (internal only).`)}else if(act==='stop'||act==='resume'){await req(`${base}/${act==='stop'?'emergency-stop':'resume-automation'}`,'POST',{});toast(act==='stop'?'Emergency stop enabled.':'Supervised planning resumed.')}await loadTenant(state.tenant)}catch(e){toast(e.message,true)}finally{state.busy=false}}
function metaPublishAction(act,id){if(act==='close-meta-publish'){$('metaPublishDialog').close();return}const c=state.workspace.campaigns.find(x=>x.id===id);if(!c){toast('Campaign not found',true);return}const f=$('metaPublishForm'),spec=c.spec||{};f.reset();f.elements.campaign_id.value=c.id;f.elements.daily_budget_aed.value=dailyWithinBudget(c.budget_aed,f.elements.duration_days.value);f.elements.final_url.value=c.landing_url||'';f.elements.primary_text.value=(c.copy||`Discover ${c.service||'our wellness services'} and book your visit.`).slice(0,2200);f.elements.headline.value=c.name.slice(0,255);f.elements.image_url.value=(spec.image_urls||[])[0]||'';f.elements.call_to_action.value=['BOOK_NOW','LEARN_MORE','CONTACT_US'].includes(spec.call_to_action)?spec.call_to_action:'BOOK_NOW';metaPublishAssetsSummary();$('metaPublishDialog').showModal()}
async function googleAccountAction(act){if(act==='close-google-account'){$('googleAccountDialog').close();return}if(state.busy)return;try{state.busy=true;const x=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/google/accounts`);state.googleAccounts=x.accounts||[];const select=$('googleAccountForm').elements.account;select.innerHTML=state.googleAccounts.map((a,i)=>`<option value="${i}">${esc(a.account_name)} · Customer ${esc(a.customer_id)}${a.login_customer_id?` · Manager ${esc(a.login_customer_id)}`:''}</option>`).join('');if(!state.googleAccounts.length)throw Error('No accessible Google Ads customer accounts were found.');$('googleAccountDialog').showModal()}catch(e){toast(e.message,true)}finally{state.busy=false}}
async function tiktokAccountAction(act){if(act==='close-tiktok-account'){$('tiktokAccountDialog').close();return}if(state.busy)return;try{state.busy=true;if(act==='tiktok-sync'){state.workspace.tiktok_metrics=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/tiktok/sync`,'POST',{});render();toast('TikTok Ads Manager data synced.');return}const x=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/tiktok/accounts`);state.tiktokAccounts=x.accounts||[];const select=$('tiktokAccountForm').elements.account;select.innerHTML=state.tiktokAccounts.map((a,i)=>`<option value="${i}">${esc(a.account_name)} · Advertiser ${esc(a.advertiser_id)}</option>`).join('');if(!state.tiktokAccounts.length)throw Error('No TikTok advertiser accounts were granted.');$('tiktokAccountDialog').showModal()}catch(e){toast(e.message,true)}finally{state.busy=false}}
async function googleAction(act,id){if(state.busy)return;const base=`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/google`;try{state.busy=true;if(act==='google-conversions-setup'){if(!confirm('Create or verify all three Google Ads conversion goals? Website tags will still need installation.'))return;const x=await req(`${base}/conversions/setup`,'POST',{});await loadTenant(state.tenant);toast(`${x.created} conversion goal${x.created===1?'':'s'} created; all three are configured.`);return}const status=act==='google-campaign-pause'?'PAUSED':'ENABLED';if(!confirm(`${status==='PAUSED'?'Pause':'Enable'} Google Ads campaign ${id}? This changes the live account immediately.`))return;await req(`${base}/campaigns/${encodeURIComponent(id)}/status`,'POST',{status});state.workspace.google_metrics=await req(`${base}/sync?range=${encodeURIComponent(state.analyticsRange)}&force=true`,'POST',{});render();toast(`Live campaign ${status==='PAUSED'?'paused':'enabled'}.`)}catch(e){toast(e.message,true)}finally{state.busy=false}}
async function providerAction(act){if(state.busy)return;const tenant=state.tenant;if(!tenantReady(tenant)){toast('Wait for the selected workspace to finish loading before connecting an ad account.',true);return}const [provider,operation]=act.split('-'),base=`/api/workspaces/${encodeURIComponent(tenant)}/integrations/${provider}`;try{state.busy=true;if(operation==='connect'){const x=await req(`${base}/start`,'POST',{});window.location.assign(x.authorization_url);return}if(!confirm(provider==='meta'?`Disconnect Meta Ads from "${state.workspace?.tenant?.name||'this workspace'}"?\n\nThis deletes this workspace's stored Meta token and its ad account, Page, Instagram and Pixel choices, and cancels its pending Meta requests. Other workspaces are not affected. Campaigns already live in Meta keep running, so pause them first if needed.`:'Disconnect TikTok Ads from this workspace?'))return;await req(`${base}/disconnect`,'POST',{});if(state.tenant===tenant)await loadTenant(tenant);toast(`${provider==='meta'?'Meta Ads':'TikTok Ads'} disconnected.`)}catch(e){toast(e.message,true)}finally{state.busy=false}}
async function growthAction(act){if(state.busy)return;const base=`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/google-growth`;try{state.busy=true;if(act==='growth-connect'){const x=await req(`${base}/start`,'POST',{});window.location.assign(x.authorization_url);return}if(act==='growth-disconnect'){if(!confirm('Disconnect Google Business Profile, Search Console and Analytics from this workspace?'))return;await req(`${base}/disconnect`,'POST',{});await loadTenant(state.tenant);toast('Google growth services disconnected.');return}state.workspace.growth_metrics=await req(`${base}/sync?force=true`,'POST',{});render();toast('Google Business Profile, Search Console and Analytics synced.')}catch(e){toast(e.message,true)}finally{state.busy=false}}
async function init(){const q=new URLSearchParams(location.search),requestedView=q.get('view'),views=['overview','analytics','seo','business','tracking','campaigns','approvals','assistant','accounts','settings','activity'];if(q.get('tenant'))state.tenant=q.get('tenant');if(views.includes(requestedView))state.view=requestedView;if(q.has('google')||q.has('meta')||q.has('tiktok'))state.view='accounts';if(q.has('google_growth'))state.view='seo';try{await refresh();autoSyncConnectedData();for(const provider of ['google','google_growth','meta','tiktok'])if(q.has(provider)){const result=q.get(provider),name={google:'Google Ads',google_growth:'Google Growth',meta:'Meta Ads',tiktok:'TikTok Ads Manager'}[provider];if(provider==='meta'){const reason=q.get('reason')||'';toast(metaReasons[reason]||(result==='connected'?'Meta Ads connected.':result==='authorized'?'Meta authorized. Choose the ad account, Page, Instagram account and Pixel for this workspace.':'Meta authorization failed.'),result==='error'||reason==='permissions');history.replaceState({},'',location.pathname);break}toast(result==='connected'?`${name} connected successfully.`:result==='authorized'?`${name} authorized. Choose the ${provider==='google'?'Google Ads':'TikTok advertiser'} account for this workspace.`:`${name} authorization failed.`,result==='error');history.replaceState({},'',location.pathname);break}}catch(e){showAuth()}}
document.addEventListener('click',ev=>{const feedback=ev.target.closest('button,a,[role="button"]');if(feedback){feedback.classList.remove('tap-feedback');void feedback.offsetWidth;feedback.classList.add('tap-feedback');setTimeout(()=>feedback.classList.remove('tap-feedback'),240)}const themeButton=ev.target.closest('[data-theme-toggle]');if(themeButton){applyProductTheme(document.documentElement.dataset.productTheme==='dark'?'light':'dark');return}const button=ev.target.closest('[data-action],[data-view]');if(!button)return;if(button.dataset.view){state.view=button.dataset.view;setMobileMenu(false);render();return}const act=button.dataset.action;if(act==='toggle-mobile-menu'){setMobileMenu(!document.body.classList.contains('mobile-menu-open'));return}if(act==='close-mobile-menu'){setMobileMenu(false);return}if(act==='copy-tracking-code'){navigator.clipboard.writeText($('trackingSnippet')?.textContent||'').then(()=>toast('Installation tag copied.')).catch(()=>toast('Copy the installation tag manually.',true));return}if(act==='suggest-audience')suggestAudience();else if(act==='analytics-range'||act==='google-sync')syncAnalyticsRange(button.dataset.range||state.analyticsRange);else if(act==='seed-analyze')seedAnalysis();else if(act==='heatmap-page'||act==='heatmap-clear')heatmapAction(act,button.dataset.page||'');else if(act.startsWith('growth-'))growthAction(act);else if(act==='google-select-account'||act==='close-google-account')googleAccountAction(act);else if(['tiktok-select-account','tiktok-sync','close-tiktok-account'].includes(act))tiktokAccountAction(act);else if(act==='publish-meta'||act==='close-meta-publish')metaPublishAction(act,button.dataset.id);else if(/^meta-(assets|health|sync|approve|reject|pause|enable|budget|page-posts|choose-post|clear-post)$/.test(act)||act==='close-meta-assets')metaAction(act,button.dataset.id);else if(/^((meta|tiktok)-(connect|disconnect))$/.test(act))providerAction(act);else if(act==='google-conversions-setup'||act==='google-campaign-pause'||act==='google-campaign-enable')googleAction(act,button.dataset.id);else action(act,button.dataset.id)});
document.addEventListener('keydown',ev=>{
  if(ev.key==='Escape')setMobileMenu(false);
  const point=ev.target.closest?.('.chart-point');
  if(!point||!['ArrowLeft','ArrowRight','Home','End'].includes(ev.key))return;
  const points=[...point.closest('.trend-chart').querySelectorAll('.chart-point')];
  const index=points.indexOf(point);
  const next=ev.key==='Home'?points[0]:ev.key==='End'?points.at(-1):
    points[index+(ev.key==='ArrowLeft'?-1:1)];
  ev.preventDefault();
  if(next&&next!==point){point.setAttribute('tabindex','-1');next.setAttribute('tabindex','0');next.focus()}
});
$('loginForm').addEventListener('submit',async ev=>{ev.preventDefault();const form=ev.currentTarget,f=new FormData(form);$('loginError').classList.add('hidden');try{await req('/api/login','POST',{email:f.get('email'),password:f.get('password')});form.reset();await refresh();autoSyncConnectedData()}catch(e){$('loginError').textContent=e.message;$('loginError').classList.remove('hidden')}});
$('tenantSelect').addEventListener('change',async ev=>{try{if(await loadTenant(ev.target.value)){setMobileMenu(false);autoSyncConnectedData()}}catch(e){toast(e.message,true)}});
$('campaignForm').elements.provider.addEventListener('change',updateAssetRequirements);
$('newWorkspace').addEventListener('click',async()=>{const name=window.prompt('Name of the new private business workspace:');if(!name||!name.trim())return;try{const t=await req('/api/workspaces','POST',{name:name.trim()});state.tenant=t.id;state.view='overview';await refresh();toast('New business workspace created.')}catch(e){toast(e.message,true)}});
$('campaignForm').addEventListener('submit',async ev=>{ev.preventDefault();let v=Object.fromEntries(new FormData(ev.currentTarget).entries());try{await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/campaigns`,'POST',v);$('campaignDialog').close();state.view='campaigns';await loadTenant(state.tenant);toast('Campaign draft saved securely.')}catch(e){toast(e.message,true)}});
$('googleAccountForm').addEventListener('submit',async ev=>{ev.preventDefault();const selected=state.googleAccounts[Number(new FormData(ev.currentTarget).get('account'))];if(!selected){toast('Choose a Google Ads account.',true);return}try{await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/google/account`,'POST',{customer_id:selected.customer_id,login_customer_id:selected.login_customer_id||''});$('googleAccountDialog').close();await loadTenant(state.tenant);toast(`${selected.account_name} connected to this workspace.`)}catch(e){toast(e.message,true)}});
$('tiktokAccountForm').addEventListener('submit',async ev=>{ev.preventDefault();const selected=state.tiktokAccounts[Number(new FormData(ev.currentTarget).get('account'))];if(!selected){toast('Choose a TikTok advertiser account.',true);return}try{await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/tiktok/account`,'POST',{advertiser_id:selected.advertiser_id});$('tiktokAccountDialog').close();await loadTenant(state.tenant);autoSyncConnectedData();toast(`${selected.account_name} connected to this workspace.`)}catch(e){toast(e.message,true)}});
function googleTextAssets(value,type){const marker=type==='HEADLINE'?'H':'D',pattern=new RegExp(`^\\[(${marker}[123])\\]\\s*`,'i');return String(value||'').split('\n').map(x=>x.trim()).filter(Boolean).map(line=>{const match=line.match(pattern),asset={text:line.replace(pattern,'').trim()};if(match)asset.pinned_field=`${type}_${match[1].slice(1)}`;return asset})}
function googleSchedules(value){const minutes={0:'ZERO',15:'FIFTEEN',30:'THIRTY',45:'FORTY_FIVE'};return String(value||'').split('\n').map(x=>x.trim()).filter(Boolean).map(line=>{const match=line.match(/^(MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY|SATURDAY|SUNDAY)\s+(\d{1,2}):(00|15|30|45)-(\d{1,2}):(00|15|30|45)$/i);if(!match)throw Error(`Invalid ad schedule: ${line}`);return{day_of_week:match[1].toUpperCase(),start_hour:Number(match[2]),start_minute:minutes[Number(match[3])],end_hour:Number(match[4]),end_minute:minutes[Number(match[5])]}})}
$('publishForm').addEventListener('submit',async ev=>{ev.preventDefault();const form=ev.currentTarget,f=new FormData(form),lines=name=>String(f.get(name)||'').split(/[\n,]/).map(x=>x.trim()).filter(Boolean),campaignId=f.get('campaign_id');try{const audience_segments=[...lines('user_interest_ids').map(id=>({kind:'user_interest',id})),...lines('user_list_ids').map(id=>({kind:'user_list',id}))],snippetValues=lines('snippet_values'),sitelinks=String(f.get('sitelinks')||'').split('\n').map(x=>x.trim()).filter(Boolean).map(line=>{const parts=line.split('|').map(x=>x.trim());if(parts.length<2)throw Error(`Invalid sitelink: ${line}`);return{text:parts[0],final_url:parts[1],description1:parts[2]||'',description2:parts[3]||''}}),structured_snippets=f.get('snippet_header')&&snippetValues.length?[{header:f.get('snippet_header'),values:snippetValues}]:[];const payload={version:2,daily_budget_aed:f.get('daily_budget_aed'),duration_days:Number(f.get('duration_days')),bidding_strategy:f.get('bidding_strategy'),target_cpa_aed:f.get('target_cpa_aed'),target_roas:f.get('target_roas')?Number(f.get('target_roas')):null,max_cpc_bid_aed:f.get('max_cpc_bid_aed'),target_impression_share_percent:Number(f.get('target_impression_share_percent')),target_impression_share_location:f.get('target_impression_share_location'),search_partners:f.has('search_partners'),content_network:f.has('content_network'),final_url:f.get('final_url'),location_ids:lines('location_ids'),excluded_location_ids:lines('excluded_location_ids'),language_ids:lines('language_ids'),ad_schedules:googleSchedules(f.get('ad_schedules')),excluded_devices:lines('excluded_devices').map(x=>x.toUpperCase()),excluded_age_ranges:lines('excluded_age_ranges').map(x=>x.toUpperCase()),excluded_genders:lines('excluded_genders').map(x=>x.toUpperCase()),keywords:lines('keywords'),keyword_match_type:f.get('keyword_match_type'),negative_keywords:lines('negative_keywords'),negative_keyword_match_type:f.get('negative_keyword_match_type'),headlines:googleTextAssets(f.get('headlines'),'HEADLINE'),descriptions:googleTextAssets(f.get('descriptions'),'DESCRIPTION'),path1:f.get('path1'),path2:f.get('path2'),callouts:lines('callouts'),sitelinks,structured_snippets,image_asset_ids:lines('image_asset_ids'),audience_mode:f.get('audience_mode'),audience_segments,phone_number:f.get('phone_number'),phone_country_code:'AE',tracking_url_template:f.get('tracking_url_template'),final_url_suffix:f.get('final_url_suffix')};if(!confirm('Validate and create this Google Search campaign as PAUSED? It cannot spend until separately enabled.'))return;const x=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/campaigns/${encodeURIComponent(campaignId)}/publish/google-search`,'POST',payload);form.closest('dialog').close();await loadTenant(state.tenant);toast(`Google Ads campaign ${x.campaign_id||''} created paused.`)}catch(e){toast(e.message,true)}});
$('metaPublishForm').addEventListener('submit',async ev=>{ev.preventDefault();const form=ev.currentTarget,f=new FormData(form),list=name=>String(f.get(name)||'').split(/[,\n]/).map(x=>x.trim()).filter(Boolean),campaignId=f.get('campaign_id'),publish={version:1,daily_budget_aed:f.get('daily_budget_aed'),duration_days:Number(f.get('duration_days')),countries:list('countries'),interest_ids:list('interest_ids'),primary_text:f.get('primary_text'),headline:f.get('headline'),image_url:f.get('image_url'),final_url:f.get('final_url'),call_to_action:f.get('call_to_action'),conversion_event:f.get('conversion_event')};const chosenPost=f.get('use_page_post')?metaChosenPost():null;if(chosenPost)publish.object_story_id=chosenPost.id;if(!confirm('Send this launch to Seed validation? If every check passes, the owner is asked to approve it. On approval it goes live on Meta as ACTIVE and can spend up to the approved budget.'))return;try{const x=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/meta/change-requests`,'POST',{action:'publish',campaign_id:campaignId,publish});form.closest('dialog').close();await loadTenant(state.tenant);metaRequestToast(x);if(x.status==='awaiting_owner'){state.view='approvals';render()}}catch(e){toast(e.message,true)}});
document.addEventListener('submit',async ev=>{if(ev.target.id==='sitemapForm'){ev.preventDefault();const data=Object.fromEntries(new FormData(ev.target).entries());if(!confirm(`Submit ${data.sitemap_url} to Google Search Console for ${data.site_url}?`))return;try{await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/google-growth/sitemaps`,'POST',data);toast('Sitemap submitted to Google Search Console.')}catch(e){toast(e.message,true)}}else if(ev.target.id==='agentForm'){ev.preventDefault();const f=Object.fromEntries(new FormData(ev.target).entries());const out=$('aiOutput');out.textContent='Preparing your strategy…';try{const result=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/agent/plan`,'POST',f);state.lastAI={...result,input:f};render();toast(result.mode.startsWith('Template')?'Template generated — AI not configured.':'AI campaign draft generated.')}catch(e){out.textContent='Unable to generate plan: '+e.message;toast(e.message,true)}}else if(ev.target.id==='settingsForm'){ev.preventDefault();const data=Object.fromEntries(new FormData(ev.target).entries());try{await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/settings`,'POST',data);await loadTenant(state.tenant);toast('Policy updated. No provider budgets were changed.')}catch(e){toast(e.message,true)}}else if(ev.target.id==='trackingForm'){ev.preventDefault();const data=Object.fromEntries(new FormData(ev.target).entries());data.heatmaps_enabled=ev.target.elements.heatmaps_enabled.checked;try{await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/tracking`,'POST',data);await loadTenant(state.tenant);toast('Tracking and heatmap settings saved for this workspace.')}catch(e){toast(e.message,true)}}else if(ev.target.id==='inviteForm'){ev.preventDefault();const data=Object.fromEntries(new FormData(ev.target).entries());try{const result=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/invitations`,'POST',data);window.prompt('Copy this secure invitation link. It expires in 7 days:',result.invite_url);toast('Invitation link created.')}catch(e){toast(e.message,true)}}});
document.addEventListener('submit',async ev=>{if(ev.target.id!=='ga4PropertyForm')return;ev.preventDefault();const data=Object.fromEntries(new FormData(ev.target).entries());try{state.workspace.growth_metrics=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/google-growth/analytics-property`,'POST',data);render();toast('Google Analytics property selected.')}catch(e){toast(e.message,true)}});
document.addEventListener('submit',async ev=>{if(ev.target.id!=='searchConsolePropertyForm')return;ev.preventDefault();const data=Object.fromEntries(new FormData(ev.target).entries());try{state.workspace.growth_metrics=await req(`/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/google-growth/search-console-property`,'POST',data);render();toast('Search Console property selected.')}catch(e){toast(e.message,true)}});
/* ---- Meta Ads: verified assets, API health, metrics and Seed-validated live changes (owner approval) ---- */
const metaReasons={session:'Your Adswise session expired during the Meta login. Sign in and connect again.',denied:'The Meta login was cancelled or permission was declined.',state:'That Meta login link expired or belongs to another workspace. Start again from this workspace.',invalid:'Meta did not return an authorization code. Start the connection again.',not_configured:'The Meta app is not configured on the server yet.',app_mismatch:'Meta returned a token for a different app, so nothing was saved.',token_expired:'Meta authorization expired. Reconnect Meta Ads.',token_invalid:'Meta authorization is not valid. Reconnect Meta Ads.',permissions:'Meta connected, but some required permissions were not granted. Reconnect and approve every requested permission.',cooling_down:'Meta asked Adswise to slow down. Wait for the cool-down to end before trying again.',rate_limited:'Meta is rate limiting requests. Wait a few minutes before trying again.',verification_pending:'Meta connected. Token verification finishes on the next health check.',missing_permission:'Meta denied a required permission. Reconnect and approve every requested permission.',asset_unavailable:'The previously selected ad account is no longer available. Choose an ad account.',network:'Meta could not be reached. Try again shortly.',temporary:'Meta is temporarily unavailable. Try again shortly.',short_lived_token:'Meta connected, but only issued a short-lived token (about an hour). Reconnect Meta Ads; if this repeats, check the Meta app secret in Vercel.'};
const metaStatusText={executed:'Executed live',awaiting_owner:'Awaiting owner',seed_failed:'Blocked by Seed',executing:'Executing',failed:'Failed',rejected:'Rejected',cancelled:'Cancelled'};
const metaHealthText={healthy:'Healthy',attention:'Needs attention',reauth_required:'Reconnect required',cooling_down:'Cooling down (Meta rate limit)',not_connected:'Not connected',not_configured:'Meta app not configured'};
function metaBase(){return `/api/workspaces/${encodeURIComponent(state.tenant)}/integrations/meta`}
function metaIsOwner(){return state.workspace?.current_role==='owner'}
function metaCanRequest(){return ['owner','manager'].includes(state.workspace?.current_role)}
function metaTime(v){return v?String(v).replace('T',' ').slice(0,16)+' UTC':''}
function metaActionText(r){const p=r.payload||{};if(r.action==='publish'){const c=state.workspace.campaigns.find(x=>x.id===r.campaign_id);return `Launch “${c?.name||r.campaign_id}” · AED ${p.publish?.daily_budget_aed}/day × ${p.publish?.duration_days} days → ACTIVE`}if(r.action==='set_budget')return `Set the daily budget of Meta campaign ${r.target_id} to AED ${p.daily_budget_aed}`;return `Set Meta campaign ${r.target_id} to ${p.status}`}
function metaSeedReport(report){const checks=report?.checks||[];if(!checks.length)return '';return `<div class="checklist" style="margin-top:10px">${checks.map(c=>`<div class="check"><span class="check-icon">${c.passed?'✓':'✕'}</span><div><b>${esc(c.label)}</b>${c.passed?'':`<small>${esc(c.detail||'Failed')}</small>`}${c.key==='seed_ai_review'&&c.summary?`<small>Seed: ${esc(c.summary)}</small>`:''}</div></div>`).join('')}</div>`}
function metaRequestsPanel(){const list=state.workspace.meta?.change_requests||[],open=list.filter(r=>r.status==='awaiting_owner'),recent=list.filter(r=>r.status!=='awaiting_owner').slice(0,8),owner=metaIsOwner();const row=r=>`<div class="panel panel-pad" style="margin-top:12px"><div class="panel-heading"><h3 style="font-size:1rem">${esc(metaActionText(r))}</h3><span class="badge ${r.status==='executed'?'approved':r.status==='awaiting_owner'?'pending':['seed_failed','failed'].includes(r.status)?'rejected':''}">${esc(metaStatusText[r.status]||r.status)}</span></div><p class="sub">Requested by ${esc(r.requested_by||'—')} · ${esc(metaTime(r.created_at))}${r.decided_by?` · decided by ${esc(r.decided_by)}`:''}</p>${r.last_error?`<div class="notice warning">${esc(r.last_error)}</div>`:''}${metaSeedReport(r.seed_report)}${r.status==='awaiting_owner'&&owner?`<div class="line-actions" style="margin-top:12px">${btn('Approve &amp; go live','meta-approve','primary',`data-id="${esc(r.id)}"`)}${btn('Reject','meta-reject','danger',`data-id="${esc(r.id)}"`)}</div>`:''}${r.status==='seed_failed'&&owner?`<div class="line-actions" style="margin-top:12px">${btn('Dismiss','meta-reject','ghost mini',`data-id="${esc(r.id)}"`)}</div>`:''}</div>`;return `<div class="panel panel-pad" style="margin-bottom:20px"><div class="panel-heading"><h3>Live Meta changes</h3><span class="badge pending">${open.length} awaiting owner</span></div><p class="sub">Every launch, enable or budget change runs Seed validation first: strict rule checks plus the Seed AI review. Only a 100% pass reaches the owner. Owner approval executes it live on Meta (ACTIVE) and writes it to the audit log. The emergency stop pauses every campaign Adswise launched.</p>${open.map(row).join('')||'<p class="sub">Nothing is waiting for approval.</p>'}${recent.length?`<h4 style="margin-top:18px">Recent decisions</h4>${recent.map(row).join('')}`:''}</div>`}
function metaRequestToast(x){if(x.status==='awaiting_owner'){toast(x.duplicate?'This request is already waiting for owner approval.':'Seed validation passed 100%. The owner has been asked to approve it in Approvals.');return}const failed=(x.seed_report?.checks||[]).filter(c=>!c.passed).map(c=>c.detail||c.label);toast(`Seed blocked this request: ${failed.join('; ')||'validation failed'}`,true)}
function metaMetricsPanel(){const m=state.workspace.meta?.metrics,owner=metaIsOwner(),canRequest=metaCanRequest();if(!m)return `<div class="panel panel-pad" style="margin-top:20px"><h3>Live Meta Ads performance</h3><p class="sub">No Meta metrics synced yet for this workspace’s ad account.</p>${owner?btn('↻ Sync Meta','meta-sync','primary'):''}</div>`;const t=m.totals||{},cur=m.currency||'AED',amount=v=>`${esc(cur)} ${Number(v||0).toLocaleString('en-AE',{minimumFractionDigits:2,maximumFractionDigits:2})}`;return `<div class="panel" style="margin-top:20px"><div class="panel-heading"><h3>Live Meta Ads performance <span class="muted">${esc(m.period)} · ${esc(m.start_date)} → ${esc(m.end_date)}</span></h3>${owner?btn('↻ Sync Meta','meta-sync','secondary mini'):''}</div><div class="grid kpis" style="padding:0 18px 18px"><div class="card"><span class="title">Spend</span><div class="value">${amount(t.spend)}</div></div><div class="card"><span class="title">Impressions</span><div class="value">${Number(t.impressions||0).toLocaleString()}</div></div><div class="card"><span class="title">Clicks</span><div class="value">${Number(t.clicks||0).toLocaleString()}</div><span class="tiny">${esc(t.ctr_percent||0)}% CTR</span></div><div class="card"><span class="title">Conversions</span><div class="value">${Number(t.conversions||0).toLocaleString()}</div><span class="tiny">Lead, schedule, contact, purchase and registration events</span></div></div><div class="table-wrap"><table class="table"><thead><tr><th>Campaign</th><th>Status</th><th>Spend</th><th>Impr.</th><th>Clicks</th><th>Conv.</th><th>Live changes</th></tr></thead><tbody>${(m.campaigns||[]).map(x=>{const live=x.status==='ACTIVE';return `<tr><td><strong>${esc(x.name)}</strong><small>${esc(x.id)}${x.managed_by_adswise?' · launched by Adswise':''}</small></td><td>${esc(x.effective_status||x.status)}</td><td>${amount(x.spend)}</td><td>${Number(x.impressions||0).toLocaleString()}</td><td>${Number(x.clicks||0).toLocaleString()}</td><td>${esc(x.conversions)}</td><td><div class="line-actions">${canRequest?(live?btn('Request pause','meta-pause','ghost mini',`data-id="${esc(x.id)}"`):x.managed_by_adswise?btn('Request enable','meta-enable','secondary mini',`data-id="${esc(x.id)}"`):'')+(x.managed_by_adswise?btn('Request budget','meta-budget','secondary mini',`data-id="${esc(x.id)}"`):''):''}</div></td></tr>`}).join('')||'<tr><td colspan="7">No campaigns in this ad account for the period.</td></tr>'}</tbody></table></div><p class="sub" style="padding:0 18px 18px">Synced ${esc(metaTime(m.synced_at))} from ad account ${esc(m.ad_account_id)}. Requests go through Seed validation and owner approval before anything changes on Meta.</p></div>`}
function metaPanel(){const d=state.workspace,m=d.meta||{},c=d.integrations?.meta||{status:'not_connected'},h=state.metaHealth?.tenant===state.tenant?state.metaHealth:null,a=m.assets||{},owner=metaIsOwner();if(c.status==='not_connected')return '';const asset=(label,name,id)=>`<div class="check"><span class="check-icon">${id?'✓':'○'}</span><div><b>${label}</b><small>${id?`${esc(name||id)} · ${esc(id)}`:'Not selected'}</small></div></div>`;const health=h?`<div class="checklist">${[['Overall',metaHealthText[h.overall]||h.overall,h.overall==='healthy'],['Token',h.token.never_expires?'Does not expire':h.token.days_left!=null?`${h.token.days_left} days left`:'Not verified yet',h.token.never_expires||(h.token.days_left!=null&&h.token.days_left>7)],['Permissions',h.permissions.missing_required.length?`Missing: ${h.permissions.missing_required.join(', ')}`:(h.permissions.granted.length?'All required permissions granted':'Not verified yet'),!h.permissions.missing_required.length&&h.permissions.granted.length>0],['Graph API',h.graph_version,true],['Last sync',h.last_sync_at?metaTime(h.last_sync_at):'Not synced yet',!!h.last_sync_at]].map(([k,v,ok])=>`<div class="check"><span class="check-icon">${ok?'✓':'!'}</span><div><b>${esc(k)}</b><small>${esc(v)}</small></div></div>`).join('')}${Object.entries(h.assets||{}).filter(([,x])=>x.id&&x.available===false).map(([k,x])=>`<div class="check"><span class="check-icon">✕</span><div><b>${esc(k.replace('_',' '))} unavailable</b><small>${esc(x.detail)}</small></div></div>`).join('')}</div>${h.cooldown_until?`<div class="notice warning">Meta asked Adswise to slow down. Meta calls for this workspace are paused until ${esc(metaTime(h.cooldown_until))}; Adswise does not retry before then.</div>`:''}${h.last_error?.message?`<div class="notice warning">Last Meta error (${esc(metaTime(h.last_error.at))}): ${esc(h.last_error.message)}</div>`:''}`:'<p class="sub">Loading connection health…</p>';return `<div class="grid settings-grid" style="margin-top:20px"><div class="panel panel-pad"><h3>Meta assets for this workspace</h3><p class="sub">Only assets the Meta user connected to this workspace can access are offered, and each asset can belong to one workspace only.</p><div class="checklist">${asset('Ad account',c.account_name,c.customer_id)}${asset('Facebook Page',a.page_name,a.page_id)}${asset('Instagram account',a.instagram_username?'@'+a.instagram_username:'',a.instagram_account_id)}${asset('Meta Pixel',a.pixel_name,a.pixel_id)}</div>${owner&&c.status!=='reauth_required'?`<div class="line-actions" style="margin-top:12px">${btn('Choose Meta assets','meta-assets','primary')}</div>`:''}</div><div class="panel panel-pad"><div class="panel-heading"><h3>Connection &amp; API health</h3>${btn('Check with Meta','meta-health','secondary mini')}</div>${health}</div></div>${c.status==='connected'?metaMetricsPanel():''}`}
async function loadMetaHealth(live){const tenant=state.tenant;try{const h=await req(`${metaBase()}/health${live?'?live=true':''}`);if(state.tenant===tenant){state.metaHealth={...h,tenant};if(state.view==='accounts')render()}}catch(e){if(live)toast(e.message,true)}}
function renderMessengerPanel() {
  if (!state.workspace.messenger_enabled) return;
  const tenant = state.tenant;
  const base = `/api/workspaces/${encodeURIComponent(tenant)}/integrations/meta/messenger`;
  const panel = document.createElement('section');
  panel.className = 'panel panel-pad';
  panel.style.marginTop = '20px';
  panel.innerHTML = `
    <h3>Messenger inbox</h3>
    <div class="line-actions">
      <button type="button" class="secondary">Refresh inbox</button>
    </div>
    <p class="sub" role="status"></p>
    <label hidden>Conversation <select></select></label>
    <div data-messenger-thread></div>`;
  $('viewContent').append(panel);

  const refreshButton = panel.querySelector('button');
  const status = panel.querySelector('[role="status"]');
  const select = panel.querySelector('select');
  const thread = panel.querySelector('[data-messenger-thread]');
  const active = () => panel.isConnected && tenantReady(tenant) && state.view === 'accounts';
  let loadVersion = 0;
  let sending = false;

  async function loadThread() {
    const contact = select.value;
    const version = ++loadVersion;
    thread.replaceChildren();
    if (!contact) return;
    status.textContent = 'Loading conversation…';
    try {
      const data = await req(`${base}/${encodeURIComponent(contact)}`);
      if (!active() || version !== loadVersion) return;
      status.textContent = '';
      const messages = document.createElement('ul');
      const delivery = {
        sent: 'sent', sending: 'awaiting confirmation', failed: 'failed', unknown: 'delivery unconfirmed'
      };
      for (const message of data.messages) {
        const row = document.createElement('li');
        const label = message.direction === 'incoming' ? 'Customer' : `Adswise (${delivery[message.status]})`;
        row.textContent = `${label} · ${new Date(message.occurred_at).toLocaleString()} — ${message.body}`;
        row.style.whiteSpace = 'pre-wrap';
        row.style.overflowWrap = 'anywhere';
        messages.append(row);
      }
      thread.append(messages);
      if (!data.can_reply) {
        const note = document.createElement('p');
        note.className = 'sub';
        note.textContent = 'The 24-hour reply window has closed.';
        thread.append(note);
        return;
      }
      const form = document.createElement('form');
      form.innerHTML = `
        <label>Reply <textarea name="reply" rows="3" maxlength="2000" required></textarea></label>
        <button class="primary" type="submit">Send reply</button>`;
      const input = form.elements.reply;
      form.addEventListener('submit', async event => {
        event.preventDefault();
        const text = input.value.trim();
        if (!active() || sending || !text || select.value !== contact) return;
        const button = form.querySelector('button');
        input.readOnly = true;
        sending = refreshButton.disabled = select.disabled = button.disabled = true;
        try {
          const result = await req(`${base}/${encodeURIComponent(contact)}/reply`, 'POST', {
            text, request_id: crypto.randomUUID()
          });
          if (!active()) return;
          toast(result.status === 'sent' ? 'Messenger reply sent.' :
            result.status === 'failed' ? 'Meta rejected the reply.' :
            'Delivery is unconfirmed. Check Messenger before sending again.', result.status !== 'sent');
          await loadThread();
        } catch (error) {
          if (active()) {
            toast(error.message, true);
            await loadThread();
          }
        } finally {
          sending = refreshButton.disabled = select.disabled = button.disabled = false;
          input.readOnly = false;
        }
      });
      thread.append(form);
    } catch (error) {
      if (active() && version === loadVersion) status.textContent = error.message;
    }
  }

  async function loadInbox() {
    const version = ++loadVersion;
    const selected = select.value;
    select.disabled = refreshButton.disabled = true;
    thread.replaceChildren();
    status.textContent = 'Loading Messenger inbox…';
    try {
      const data = await req(base);
      if (!active() || version !== loadVersion) return;
      select.replaceChildren(...data.conversations.map(({contact_id, preview}) =>
        new Option(`${contact_id} · ${preview.slice(0, 80)}`, contact_id)));
      select.parentElement.hidden = !data.conversations.length;
      if (!data.conversations.length) {
        status.textContent = 'No Messenger messages yet.';
        return;
      }
      if (data.conversations.some(item => item.contact_id === selected)) select.value = selected;
      await loadThread();
    } catch (error) {
      if (active()) status.textContent = error.message;
    } finally {
      select.disabled = refreshButton.disabled = false;
    }
  }

  select.addEventListener('change', loadThread);
  refreshButton.addEventListener('click', loadInbox);
  loadInbox();
}

function accountsV4(){accountsV3();const d=state.workspace,c=d.integrations?.meta||{status:'not_connected'},panel=$('viewContent').querySelector('.panel'),heading=[...panel.querySelectorAll('h4')].find(x=>x.textContent==='Meta Ads'),row=heading?.closest('.provider');if(row){heading.nextElementSibling.textContent=c.status==='connected'?`${c.account_name||'Meta Ads'} · ${c.customer_id}`:c.status==='authorized'?'Meta authorized. Choose the ad account, Page, Instagram account and Pixel for this workspace.':c.status==='reauth_required'?'Meta authorization expired or was revoked. Reconnect to continue.':'Connect Facebook and Instagram advertising through official Meta authorization.';const b=row.querySelector('.badge');b.textContent={connected:'Connected',authorized:'Assets required',reauth_required:'Reconnect required'}[c.status]||'Not connected';b.className=`badge ${c.status==='connected'?'approved':c.status==='not_connected'?'':'pending'}`;const actions=row.nextElementSibling;if(actions?.classList.contains('line-actions'))actions.innerHTML=`${btn(c.status==='not_connected'?'Connect Meta Ads':'Reconnect Meta Ads','meta-connect','primary')}${(c.status==='authorized'||c.status==='connected')&&metaIsOwner()?btn('Choose Meta assets','meta-assets','secondary'):''}${c.status!=='not_connected'?btn('Disconnect','meta-disconnect','danger','style="margin-left:auto"'):''}`}$('viewContent').insertAdjacentHTML('beforeend',metaPanel());renderMessengerPanel();renderMetaSocialPanel();if(c.status!=='not_connected'&&state.metaHealth?.tenant!==state.tenant&&!state.metaHealthLoading){state.metaHealthLoading=true;loadMetaHealth(false).finally(()=>{state.metaHealthLoading=false})}}
function metaOptions(items,selected,placeholder){return `${placeholder?`<option value="">${esc(placeholder)}</option>`:''}${items.map(i=>`<option value="${esc(i.id)}" ${i.id===selected?'selected':''} ${i.available===false?'disabled':''}>${esc(i.name||(i.username?'@'+i.username:i.id))} · ${esc(i.id)}${i.currency?` · ${esc(i.currency)}`:''}${i.status_label&&i.status_label!=='Active'?` (${esc(i.status_label)})`:''}${i.available===false?` — ${esc(i.unavailable_reason)}`:''}</option>`).join('')}`}
async function openMetaAssets(adAccount=''){const x=await req(`${metaBase()}/assets${adAccount?`?ad_account_id=${encodeURIComponent(adAccount)}`:''}`),f=$('metaAssetsForm'),s=x.selected||{};state.metaAssets=x;f.elements.ad_account_id.innerHTML=metaOptions(x.ad_accounts,x.ad_account_id,x.ad_account_id?'':'Choose an ad account');f.elements.page_id.innerHTML=metaOptions(x.pages,s.page_id,'No Page yet (required before launching)');f.elements.instagram_account_id.innerHTML=metaOptions(x.instagram_accounts,s.instagram_account_id,'No Instagram account');f.elements.pixel_id.innerHTML=metaOptions(x.pixels,s.pixel_id,'No Pixel (required for booking and lead campaigns)');$('metaAssetsWarnings').textContent=(x.warnings||[]).join(' ');$('metaAssetsWarnings').classList.toggle('hidden',!(x.warnings||[]).length)}
function dailyWithinBudget(total,days){return Math.min(Math.floor(Number(total||0)*100/Math.max(1,Number(days)||1))/100,70).toFixed(2)}
function metaChosenPost(){return state.metaChosenPost?.tenant===state.tenant?state.metaChosenPost:null}
function metaPostsPanel(){const d=state.workspace,c=d.integrations?.meta||{},a=d.meta?.assets||{};if(c.status!=='connected'||!a.page_id||!['owner','manager'].includes(d.current_role))return '';const p=state.metaPagePosts?.tenant===state.tenant?state.metaPagePosts:null,chosen=metaChosenPost();return `<div id="metaPostsPanel" class="panel panel-pad" style="margin-top:20px"><div class="panel-heading"><h3>${p?.page?.picture?`<img src="${esc(p.page.picture)}" alt="" width="28" height="28" style="border-radius:50%;vertical-align:middle;margin-right:8px">`:''}Your Facebook Page posts <span class="muted">${esc(p?.page?.name||a.page_name||'')}</span></h3><div class="line-actions">${chosen?btn('Clear selection','meta-clear-post','ghost mini'):''}${btn(p?'↻ Refresh posts':'Load 10 recent posts','meta-page-posts','secondary mini')}</div></div><p class="sub">Read-only from the Facebook Page selected for this workspace. Pick a post to run as your Meta ad creative. Nothing goes live until Seed validation passes and the owner approves.</p>${p?(p.posts.length?`<div class="grid kpis">${p.posts.map(x=>`<div class="card"${chosen?.id===x.id?' style="outline:2px solid #4169ff"':''}>${x.picture?`<img src="${esc(x.picture)}" alt="" loading="lazy" style="width:100%;height:140px;object-fit:cover;border-radius:10px">`:''}<span class="tiny">${esc((x.created_time||'').slice(0,10))}</span><p class="sub" style="margin:6px 0">${esc((x.message||'(no text)').slice(0,220))}${(x.message||'').length>220?'…':''}</p>${x.eligible_for_promotion?btn(chosen?.id===x.id?'✓ Selected as ad creative':'Use as ad creative','meta-choose-post',chosen?.id===x.id?'primary mini':'secondary mini',`data-id="${esc(x.id)}"`):'<span class="badge">Not eligible for promotion</span>'}</div>`).join('')}</div>`:'<p class="sub">This Page has no posts yet.</p>'):''}</div>`}
function assistantV2(){assistant();$('viewContent').insertAdjacentHTML('beforeend',metaPostsPanel());const select=$('agentForm')?.elements.provider;if(select){const toggle=()=>$('metaPostsPanel')?.classList.toggle('hidden',select.value!=='meta');select.addEventListener('change',toggle);toggle()}}
function metaPublishAssetsSummary(){const post=metaChosenPost(),form=$('metaPublishForm');$('metaPublishPost').innerHTML=post?`<label class="notice info" style="display:flex;gap:10px;align-items:flex-start"><input type="checkbox" name="use_page_post" checked style="width:auto">${post.picture?`<img src="${esc(post.picture)}" alt="" width="64" height="64" style="object-fit:cover;border-radius:8px">`:''}<span>Use the selected Page post as the ad creative.<br><small>${esc((post.message||'').slice(0,160))}</small></span></label>`:'';const syncRequired=()=>{const usePost=!!form.elements.use_page_post?.checked;for(const name of ['primary_text','headline','image_url'])form.elements[name].required=!usePost};syncRequired();form.elements.use_page_post?.addEventListener('change',syncRequired);const a=state.workspace.meta?.assets||{},c=state.workspace.integrations?.meta||{};$('metaPublishAssets').innerHTML=c.status==='connected'?`Uses this workspace’s verified Meta assets: ad account <b>${esc(c.account_name||c.customer_id)}</b>, Page <b>${esc(a.page_name||'not selected')}</b>, Instagram <b>${esc(a.instagram_username?'@'+a.instagram_username:'none')}</b>, Pixel <b>${esc(a.pixel_name||'none')}</b>. Change them in Ad Accounts.`:'Connect Meta Ads and choose this workspace’s assets in Ad Accounts first.'}
async function metaAction(act,id){if(act==='close-meta-assets'){$('metaAssetsDialog').close();return}if(act==='meta-choose-post'){const post=(state.metaPagePosts?.posts||[]).find(x=>x.id===id);if(!post)return;state.metaChosenPost={tenant:state.tenant,...post};render();toast('Post selected as your Meta ad creative. Use “Request Meta launch” on an approved campaign to run it.');return}if(act==='meta-clear-post'){state.metaChosenPost=null;render();return}if(state.busy)return;try{state.busy=true;if(act==='meta-page-posts'){const x=await req(`${metaBase()}/page-posts`);state.metaPagePosts={...x,tenant:state.tenant};render();return}if(act==='meta-assets'){await openMetaAssets();$('metaAssetsDialog').showModal();return}if(act==='meta-health'){await loadMetaHealth(true);toast('Meta connection checked.');return}if(act==='meta-sync'){const m=await req(`${metaBase()}/sync?range=${encodeURIComponent(state.analyticsRange)}&force=true`,'POST',{});state.workspace.meta={...(state.workspace.meta||{}),metrics:m};render();toast('Meta metrics synced.');return}if(act==='meta-approve'){const r=(state.workspace.meta?.change_requests||[]).find(x=>x.id===id);if(!confirm(`Approve and execute live now?\n\n${r?metaActionText(r):''}\n\nSeed re-checks every rule first. If it passes, this goes live on Meta immediately and can spend money.`))return;const x=await req(`${metaBase()}/change-requests/${encodeURIComponent(id)}/approve`,'POST',{});await loadTenant(state.tenant);toast(x.status==='executed'?'Approved and executed live on Meta.':`Request ${x.status}.`);return}if(act==='meta-reject'){if(!confirm('Reject this request? Nothing changes on Meta.'))return;await req(`${metaBase()}/change-requests/${encodeURIComponent(id)}/reject`,'POST',{});await loadTenant(state.tenant);toast('Request rejected.');return}let body=null;if(act==='meta-pause')body={action:'set_status',target_id:id,status:'PAUSED'};if(act==='meta-enable')body={action:'set_status',target_id:id,status:'ACTIVE'};if(act==='meta-budget'){const value=prompt('New daily budget (AED) for this Meta campaign:');if(!value)return;body={action:'set_budget',target_id:id,daily_budget_aed:value.trim()}}if(body){const x=await req(`${metaBase()}/change-requests`,'POST',body);await loadTenant(state.tenant);metaRequestToast(x)}}catch(e){toast(e.message,true)}finally{state.busy=false}}
$('metaAssetsForm').elements.ad_account_id.addEventListener('change',ev=>{if(ev.target.value)openMetaAssets(ev.target.value).catch(e=>toast(e.message,true))});
$('metaAssetsForm').addEventListener('submit',async ev=>{ev.preventDefault();const f=new FormData(ev.currentTarget),body={ad_account_id:f.get('ad_account_id')||'',page_id:f.get('page_id')||'',instagram_account_id:f.get('instagram_account_id')||'',pixel_id:f.get('pixel_id')||''};if(!body.ad_account_id){toast('Choose an ad account.',true);return}try{await req(`${metaBase()}/assets`,'POST',body);$('metaAssetsDialog').close();state.metaHealth=null;await loadTenant(state.tenant);toast('Meta assets verified and saved for this workspace only.')}catch(e){toast(e.message,true)}});
if('serviceWorker'in navigator)addEventListener('load',()=>navigator.serviceWorker.register('/service-worker.js').catch(()=>{}));init();


// Organic social review features use the workspace session and explicit owner actions.
function confirmSocialAction(message) {
  const dialog = document.createElement('dialog');
  dialog.className = 'dialog';
  dialog.innerHTML = '<form method="dialog"><div class="dialog-head"><div><span class="eyebrow">META SOCIAL</span><h2 id="socialConfirmTitle">Confirm social action</h2><p></p></div></div><div class="dialog-actions"><button class="secondary" value="cancel" autofocus>Cancel</button><button class="primary" value="confirm">Confirm</button></div></form>';
  dialog.setAttribute('aria-labelledby', 'socialConfirmTitle');
  dialog.querySelector('p').textContent = message;
  document.body.append(dialog);
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      const approved = dialog.returnValue === 'confirm';
      dialog.remove();
      resolve(approved);
    }, {once: true});
    dialog.showModal();
  });
}

function renderMetaSocialPanel() {
  const tenant = state.tenant;
  if (!state.workspace.meta_social_enabled || !metaCanRequest()) return;
  const panel = document.createElement('section');
  panel.className = 'panel panel-pad';
  panel.style.marginTop = '20px';
  panel.innerHTML = '<h3>Social inbox, content and leads</h3><button type="button" class="secondary" data-social-refresh>Load social workspace</button><p role="status" class="sub"></p><div data-social-content></div>';
  $('viewContent').append(panel);
  const base = `/api/workspaces/${encodeURIComponent(tenant)}/integrations/meta/social`;
  const msg = panel.querySelector('[role="status"]');
  const content = panel.querySelector('[data-social-content]');
  const active = () => panel.isConnected && tenantReady(tenant) && state.view === 'accounts';
  const owner = metaIsOwner();
  if (owner) {
    const mcp = document.createElement('div');
    mcp.innerHTML = '<h4>Meta Ads MCP</h4><p>Test access to the official Meta MCP tool directory and read the selected account.</p><button type="button" class="secondary">Test Ads MCP connection</button> <button type="button" class="secondary" data-mcp-read>Test Ads MCP account read</button><p role="status" class="sub"></p>';
    panel.append(mcp);
    const button = mcp.querySelector('button');
    const readButton = mcp.querySelector('[data-mcp-read]');
    const status = mcp.querySelector('[role="status"]');
    async function testMcp(readAccount) {
      if (!active() || button.disabled) return;
      button.disabled = true;
      readButton.disabled = true;
      status.textContent = 'Connecting to Meta Ads MCP…';
      try {
        const result = await req(base + '/ads-mcp/test' + (readAccount ? '?read_account=true' : ''), 'POST');
        if (active()) status.textContent = readAccount ? `Account read verified: ${result.account_id}.` : `Connected. ${result.tool_count} tools available.`;
      } catch (error) {
        if (active()) status.textContent = error.message;
      } finally { button.disabled = false; readButton.disabled = false; }
    }
    button.addEventListener('click', () => testMcp(false));
    readButton.addEventListener('click', () => testMcp(true));
    const igTest = document.createElement('div');
    igTest.innerHTML = '<h4>Instagram test connection</h4><button type="button" class="secondary">Verify Instagram profile</button> <button type="button" class="secondary" data-ig-check="messages">Test Instagram messages read</button> <button type="button" class="secondary" data-ig-check="comments">Test Instagram comments read</button> <button type="button" class="secondary" data-ig-check="insights">Read Instagram test post reach</button> <button type="button" class="secondary" data-ig-check="profile" data-ig-facebook-check>Test Facebook Login Instagram profile</button> <button type="button" class="secondary" data-ig-check="partnerships" data-ig-facebook-check>Test Instagram partnership permissions read</button><p role="status" class="sub"></p>';
    panel.append(igTest);
    const igButton = igTest.querySelector('button');
    const igStatus = igTest.querySelector('[role="status"]');
    igButton.addEventListener('click', async () => {
      if (!active() || igButton.disabled) return;
      igButton.disabled = true;
      igStatus.textContent = 'Verifying Instagram account…';
      try {
        const result = await req(base + '/instagram/test', 'POST');
        if (active()) { igStatus.textContent = `Verified @${result.username}.`; await load(); }
      } catch (error) {
        if (active()) igStatus.textContent = error.message;
      } finally { igButton.disabled = false; }
    });
    for (const button of igTest.querySelectorAll('[data-ig-check]')) button.addEventListener('click', async () => {
      if (!active() || button.disabled) return;
      button.disabled = true;
      igStatus.textContent = `Checking Instagram ${button.dataset.igCheck}…`;
      try {
        const path = button.hasAttribute('data-ig-facebook-check') ? '/instagram/facebook-check/' : '/instagram/check/';
        const result = await req(base + path + button.dataset.igCheck, 'POST');
        if (active()) igStatus.textContent = result.operation === 'insights' ? `Instagram insights read verified. Reach: ${result.reach ?? 'not available'}.` : `Instagram ${result.operation} read verified.`;
      } catch (error) {
        if (active()) igStatus.textContent = error.message;
      } finally { button.disabled = false; }
    });
  }
  const path = value => encodeURIComponent(value);
  const uuid = () => crypto.randomUUID();
  const replyForm = (action, identifier, channel) => owner
    ? `<form data-social-action="${action}" data-id="${esc(identifier)}" data-channel="${esc(channel)}"><label>Reply <textarea name="text" required maxlength="1000"></textarea></label><button type="submit" class="secondary">Send reply</button></form>` : '';
  async function load() {
    msg.textContent = 'Loading social workspace…';
    try {
      const data = await req(base);
      if (!active()) return;
      const channels = Object.keys(data.channels);
      const publishChannels = channels.filter(c => c !== 'whatsapp');
      const options = publishChannels.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('');
      const latest = new Map();
      for (const message of data.messages) {
        const key = `${message.channel}:${message.contact_id}`;
        if (!latest.has(key)) latest.set(key, message);
      }
      content.innerHTML = `
        <h4>Connected channels</h4><p>${channels.map(esc).join(', ') || 'Connect a Page or Instagram account first.'}</p>
        ${owner ? `<details><summary>Connect WhatsApp phone</summary><form data-social-action="whatsapp"><label>WhatsApp Business Account ID <input name="business_account_id" required pattern="[0-9]+"></label><label>Phone number ID <input name="phone_number_id" required pattern="[0-9]+"></label><button type="submit" class="secondary">Verify and connect</button></form></details>` : ''}
        <h4>Unified messages</h4>
        ${[...latest.values()].map(m => `<details><summary>${esc(m.channel)} · ${esc(m.contact_id)} · ${esc(m.body.slice(0,100))}</summary><p>${esc(m.occurred_at)}</p>${data.messages.filter(x=>x.channel===m.channel&&x.contact_id===m.contact_id).slice().reverse().map(x=>`<p>${esc(x.body)}</p>`).join('')}${replyForm('message',m.contact_id,m.channel)}</details>`).join('') || '<p>No incoming messages.</p>'}
        <h4>Comments</h4>
        ${data.comments.map(c=>`<div class="notice"><b>${esc(c.asset_type)} · ${esc(c.status)}</b><p>${esc(c.comment_text)}</p>${c.status==='awaiting_human'?replyForm('comment',c.id,c.asset_type):''}</div>`).join('') || '<p>No comments received.</p>'}
        <h4>Schedule a post</h4>
        ${owner && options ? `<form data-social-action="post"><label>Channel <select name="channel">${options}</select></label><label>Caption <textarea name="text" required maxlength="2200"></textarea></label><label>Public HTTPS image URL (required for Instagram) <input name="image_url" type="url"></label><label>Publish at (local time) <input name="due_at" type="datetime-local" required></label><button type="submit" class="primary">Approve and schedule</button></form>` : ''}
        ${data.actions.filter(a=>a.kind==='post').map(a=>`<div class="line-actions"><span>${esc(a.channel)} · ${esc(a.due_at)} · ${esc(a.status)}</span>${owner&&a.status==='queued'? `<button class="secondary" data-social-button="publish" data-id="${esc(a.id)}">Publish if due</button><button class="secondary" data-social-button="cancel" data-id="${esc(a.id)}">Cancel</button>`:''}</div>`).join('')}
        <h4>Automation</h4>
        ${owner ? `<form data-social-action="automation"><label><input type="checkbox" name="automatic_leads" ${data.automation.automatic_leads?'checked':''}> Automatically import new leads</label><label>Exact routine comment match <input name="comment_match" maxlength="200" value="${esc(data.automation.comment_match)}"></label><label>Approved automatic reply <textarea name="comment_reply" maxlength="1000">${esc(data.automation.comment_reply)}</textarea></label><button type="submit" class="secondary">Save automation rules</button></form>` : ''}
        <h4>Lead inbox / CRM</h4>
        ${data.leads.map(l=>`<details><summary>${esc(l.lead_id)} · ${esc(l.status)}</summary><p>${esc(l.received_at)}</p>${l.fields.map(f=>`<p>${esc(f.name)}: ${esc((f.values||[]).join(', '))}</p>`).join('')}${owner&&l.status==='pending'?`<button data-social-button="import" data-id="${esc(l.lead_id)}" class="secondary">Import lead</button>`:''}</details>`).join('') || '<p>No Lead Ads submissions received.</p>'}
      `;
      msg.textContent = 'Social workspace loaded.';
    } catch (error) {
      if (active()) msg.textContent = error.message;
    }
  }
  panel.querySelector('[data-social-refresh]').addEventListener('click', load);
  content.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.dataset.socialAction || !active() || !owner) return;
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    const action = form.dataset.socialAction;
    let suffix, body, confirmation;
    if (action === 'whatsapp') {
      suffix = '/whatsapp'; body = values;
    } else if (action === 'automation') {
      suffix = '/automation'; body = {...values, automatic_leads: !!values.automatic_leads};
      confirmation = 'Approve these automation rules for new events?';
    } else if (action === 'post') {
      suffix = '/posts'; body = {...values, request_id: uuid(), due_at: new Date(values.due_at).toISOString()};
      confirmation = 'Approve this post for publication at the selected time?';
    } else {
      suffix = action === 'message' ? `/messages/${path(form.dataset.channel)}/${path(form.dataset.id)}/reply` : `/comments/${path(form.dataset.id)}/reply`;
      body = {request_id: uuid(), text: values.text};
      confirmation = 'Send this reply to Meta?';
    }
    const button = form.querySelector('button[type="submit"]');
    if (button.disabled) return;
    button.disabled = true;
    try {
      if (confirmation && !await confirmSocialAction(confirmation)) return;
      if (!active() || !form.isConnected) return;
      const result = await req(base+suffix,'POST',body);
      toast(result.error || result.status || 'Saved', Boolean(result.error));
      if(active()) await load();
    }
    catch(error) { if(active()) msg.textContent = error.message; }
    finally { button.disabled = false; }
  });
  content.addEventListener('click', async event => {
    const button = event.target.closest('[data-social-button]');
    if (!button || button.disabled || !active() || !owner) return;
    const action = button.dataset.socialButton, id = path(button.dataset.id);
    const suffix = action==='import' ? `/leads/${id}/import` : `/posts/${id}/${action}`;
    button.disabled = true;
    try {
      if (action === 'publish' && !await confirmSocialAction('Publish this approved post if due?')) return;
      if (!active() || !button.isConnected) return;
      const result = await req(base+suffix,'POST');
      toast(result.error || result.status || 'Saved', Boolean(result.error));
      if(active()) await load();
    }
    catch(error) { if(active()) msg.textContent = error.message; }
    finally { button.disabled = false; }
  });
}
