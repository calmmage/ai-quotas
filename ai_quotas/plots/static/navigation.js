// One navigation surface; quota charts stay mounted when another tab is open.
let quotaNavData=null,quotaNavTracking=null,quotaNavToken=null,quotaNavScope='all';
let quotaSubscriptionSnapshot = null, renderedSubscriptionCheck = null;
const quotaNavTabs=[['quotas','Quotas'],['subscriptions','Subscriptions'],['usage','Service usage'],['api','API balances'],['credits','Credits to claim'],['keys','API keys']];
const quotaApiProviders={claude:['Claude','https://platform.claude.com/settings/keys','https://platform.claude.com/settings/billing'],codex:['OpenAI','https://platform.openai.com/api-keys','https://platform.openai.com/settings/organization/billing/overview'],agy:['Google','https://aistudio.google.com/api-keys','https://console.cloud.google.com/billing'],grok:['xAI','https://console.x.ai/','https://console.x.ai/'],openrouter:['OpenRouter','https://openrouter.ai/settings/keys','https://openrouter.ai/settings/credits']};
const quotaLocalHosts=['localhost','127.0.0.1','[::1]','home','quotas','simple'];
const quotaApiEscape=v=>typeof quotaEscape==='function'?quotaEscape(String(v??'')):String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const quotaApiMoney=v=>Number.isFinite(v)?'$'+v.toFixed(2):'Unverified';
const quotaApiUsd=v=>Number.isFinite(v)?(v>0&&v<0.01?'<$0.01':'$'+v.toFixed(2)):'—';
const quotaApiTok=n=>{if(!Number.isFinite(n)||n<=0)return '—';if(n>=1e9)return (n/1e9).toFixed(2)+'B';if(n>=1e6)return (n/1e6).toFixed(1)+'M';if(n>=1e3)return (n/1e3).toFixed(1)+'k';return String(Math.round(n))};
const quotaApiDate=v=>v?new Date(v).toLocaleDateString(undefined,{day:'numeric',month:'short',year:'numeric',timeZone:'UTC'}):'Unknown';
const quotaApiShortDate=v=>v?new Date(v).toLocaleDateString(undefined,{day:'numeric',month:'short',timeZone:'UTC'}):'';
function quotaApiDaysLeft(v){if(!v)return null;const ms=Date.parse(v)-Date.now();return Number.isFinite(ms)?Math.ceil(ms/86400000):null}
function quotaApiInfo(provider){return quotaApiProviders[provider]||[provider,null,null]}
function quotaApiSettings(){return quotaNavData?.panels?.find(p=>p.subscription?.settings_url)?.subscription.settings_url||null}
function quotaApiHere(){const url=quotaApiSettings();return quotaLocalHosts.includes(location.hostname)||(url&&new URL(url,location.href).origin===location.origin)}
function quotaApiRows(){return (quotaNavTracking?.accounts||[]).filter(a=>quotaNavScope==='all'||a.account===quotaNavScope)}
function quotaNavigationLoadSubscriptions(data) {
 quotaSubscriptionSnapshot = data;
 if (typeof quotaSanityUpdate === 'function') quotaSanityUpdate(data);
 if (document.body.dataset.quotaTab === 'subscriptions') quotaNavigationRender();
}
function quotaNavigationUpdate(data){
 quotaNavData=data;
 quotaSubscriptionSnapshot=null;
 if(data.api_tracking&&(!quotaNavTracking||Date.parse(data.api_tracking.updated_at||'1970-01-01')>=Date.parse(quotaNavTracking.updated_at||'1970-01-01')))quotaNavTracking=data.api_tracking;
 if(document.querySelector('.quota-api-page')){
  renderHomeWidgets();
  quotaNavigationRender();
  if(document.body.dataset.quotaTab!=='quotas'&&!quotaNavToken&&quotaApiHere())quotaApiRefresh();
 }
 if(typeof quotaSanityUpdate==='function')quotaSanityUpdate(data);
}
function quotaNavigationSelect(tab){
 if(!quotaNavTabs.some(t=>t[0]===tab))tab='quotas';
 document.body.dataset.quotaTab=tab;
 document.querySelectorAll('[data-quota-nav]').forEach(b=>{if(b.dataset.quotaNav===tab)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current')});
 const page=document.querySelector('.quota-api-page');if(page)page.hidden=tab==='quotas';
 if(location.hash.slice(1)!==tab)history.replaceState(null,'','#'+tab);
 if(typeof quotaSanityUpdate==='function')quotaSanityUpdate(quotaNavData || quotaSubscriptionSnapshot);
 if(tab==='quotas'){renderHomeWidgets();if(window._quotaRawData&&typeof setCols==='function')setCols(null,false)}
 else {quotaNavigationRender();if(quotaApiHere())quotaApiRefresh()}
}
async function quotaApiRefresh(){
 try{const res=await fetch(new URL('../api/tracking',location.href),{cache:'no-store'});if(!res.ok)return;
  const payload=await res.json();quotaNavToken=payload.token;quotaNavTracking=payload.tracking;renderHomeWidgets();quotaNavigationRender();
  const q=new URLSearchParams(location.search);
  if(q.has('edit')&&!quotaApiRefresh.opened){quotaApiRefresh.opened=true;const a=quotaNavTracking.accounts.find(a=>a.provider===q.get('provider')&&a.account===q.get('account'));if(a)quotaApiEdit(q.get('edit'),a)}
 }catch(_){/* Published snapshots remain readable while the editor is unavailable. */}
}
const activityRows=[
 {key:'higgsfield',name:'Higgsfield',unit:'credits spent',color:'#ce76de'},
 {key:'meshy',name:'Meshy AI',unit:'credits · observed use¹',color:'#4db9ab'},
 {key:'openrouter',name:'OpenRouter',unit:'USD used by key',color:'#639fed'},
 {key:'deepseek',name:'DeepSeek',unit:'USD balance decrease¹',color:'#7c8cef'},
 {key:'elevenlabs',name:'ElevenLabs',unit:'characters used¹',color:'#db975e'},
 {key:'muse',name:'Muse Code',unit:'local sessions started',color:'#80b15c'}
];
function activitySummary(key,reading){
 const m=reading.metrics||{},fmt=n=>Number(n).toLocaleString(undefined,{maximumFractionDigits:2});
 const amount=(label,suffix)=>m[label]==null?'':fmt(m[label])+suffix;
 switch(key){
 case 'higgsfield':return [amount('Credits available',' left'),reading.daily&&fmt(Object.values(reading.daily).reduce((a,b)=>a+b,0))+' / 7d'].filter(Boolean).join(' · ');
 case 'meshy':return amount('Credits available',' left');
 case 'deepseek':return Object.entries(m).map(([label,n])=>fmt(n)+' '+label.replace('available','left')).join(' · ');
 case 'openrouter':return m['USD used by key']==null?'':'$'+fmt(m['USD used by key'])+' used';
 case 'elevenlabs':{const used=m['Characters used this cycle'],limit=m['Character allowance'];if(used==null||limit==null)return '';return fmt(Math.max(0,limit-used))+' left'}
 case 'muse':{const counts=Object.values(reading.activity||{});const used=amount('Weekly quota used (%)','% wk');return [counts.length&&fmt(counts.reduce((a,b)=>a+b,0))+' sess',used].filter(Boolean).join(' · ')}
 }
 return '';
}
function quotaGrantActive(g){
 if(!g||g.status!=='issued')return false;
 return !g.expires_at||Date.parse(g.expires_at)>Date.now();
}
function quotaBalanceCurrent(balance){
 const expiry=balance?.next_expiry_at||balance?.expires_at;
 return Number.isFinite(balance?.amount_usd)&&(!expiry||Date.parse(expiry)>Date.now());
}
function quotaApiOrganizationBalances(accounts){
 return new Map(accounts.filter(a=>quotaBalanceCurrent(a.balance)).map(a=>[a.provider+'|'+a.balance.organization,a.balance]));
}
function quotaCreditsModel(){
 const all=quotaNavTracking?.accounts||[];
 const primary=all.filter(a=>a.provider==='codex'||a.provider==='claude');
 let activeGrantUsd=0,eligibleUsd=0;
 const items=primary.map(a=>{
  const g=a.grant,active=quotaGrantActive(g);
  const gAmt=active&&Number.isFinite(g.remaining_usd)?g.remaining_usd:null;
  if(gAmt)activeGrantUsd+=gAmt;
  const subCredit=Number.isFinite(a.subscription_credit_usd)?a.subscription_credit_usd:null;
  const eligible=g?.status==='eligible'?subCredit:null;
  if(eligible)eligibleUsd+=eligible;
  return {...a,activeGrantUsd:gAmt,eligibleUsd:eligible,verifiedBalance:quotaBalanceCurrent(a.balance)?a.balance:null,daysLeft:quotaApiDaysLeft(g?.expires_at)};
 });
 const priority=a=>a.verifiedBalance?3:a.grant?2:a.subscription_credit_usd?1:0;
 items.sort((a,b)=>priority(b)-priority(a)||(b.verifiedBalance?.amount_usd||0)-(a.verifiedBalance?.amount_usd||0)||a.provider.localeCompare(b.provider));
 const uniqueOrgs=quotaApiOrganizationBalances(primary);
 const orgBalanceUsd=[...uniqueOrgs.values()].reduce((n,b)=>n+(Number.isFinite(b.amount_usd)?b.amount_usd:0),0);
 return {items,all,activeGrantUsd,eligibleUsd,orgBalanceUsd,orgCount:uniqueOrgs.size};
}
function quotaGatewayModel(){
 const readings=quotaNavData?.service_usage||{},gw=readings.model_gateway||{};
 const details=gw.key_details||{};
 let callers=Object.values(details);
 if(!callers.length&&gw.project_keys){
  callers=Object.entries(gw.project_keys).map(([name,act])=>({
   name,requests_90d:Object.values(act||{}).reduce((a,b)=>a+b,0),requests_7d:0,
   cost_90d:gw.costs?.[name]||0,cost_7d:0,tokens_90d:0,last_seen:Object.keys(act||{}).sort().pop()||'',
   budget_left:gw.budget_left?.[name],models:[]
  }));
 }
 callers.sort((a,b)=>(b.requests_7d||0)-(a.requests_7d||0)||(b.cost_90d||0)-(a.cost_90d||0)||(b.requests_90d||0)-(a.requests_90d||0));
 const totalReqs90=Object.values(gw.activity||{}).reduce((a,b)=>a+b,0)||callers.reduce((n,c)=>n+(c.requests_90d||0),0);
 const totalReqs7=callers.reduce((n,c)=>n+(c.requests_7d||0),0);
 const totalCost90=callers.reduce((n,c)=>n+(c.cost_90d||0),0);
 const totalCost7=callers.reduce((n,c)=>n+(c.cost_7d||0),0);
 const totalTokens90=callers.reduce((n,c)=>n+(c.tokens_90d||0),0);
 return {readings,gw,callers,models:gw.models||[],totalReqs90,totalReqs7,totalCost90,totalCost7,totalTokens90};
}
function renderCreditsCard(card){
 const m=quotaCreditsModel();
 const rows=m.items.slice(0,5).map(a=>{
  const [prov]=quotaApiInfo(a.provider);
  const balance=a.verifiedBalance,g=a.grant;
  let right='<small>Balance unverified</small>';
  if(balance){
   const time=balance.observed_at?new Date(balance.observed_at):null;
   const stale=time&&Date.now()-time.getTime()>86400000;
   const expiry=balance.next_expiry_at||balance.expires_at||(quotaGrantActive(g)&&g.expires_at);
   const nextAmount=balance.next_expiry_usd??(balance.expires_at?balance.amount_usd:g?.remaining_usd);
   const note=expiry?(nextAmount===balance.amount_usd?'exp ':'next ')+quotaApiShortDate(expiry):'';
   const details=[time?'Observed '+time.toLocaleString():'',expiry?(Number.isFinite(nextAmount)?quotaApiMoney(nextAmount)+' expires ':'Next expiration ')+new Date(expiry).toLocaleString():''].filter(Boolean).join(' · ');
   right='<span title="'+quotaApiEscape(details)+'" style="color:var(--'+(stale?'warn':'good')+')">'+quotaApiMoney(balance.amount_usd)+'</span>'+(note?'<small title="'+quotaApiEscape(details)+'">'+quotaApiEscape(note)+'</small>':'')+(stale?'<small>stale</small>':'');
  }else if(a.eligibleUsd)right='<small>Claim available</small>';
  else if(g?.status==='linked')right='<small>Linked · balance unverified</small>';
  else if(!g&&a.subscription_credit_usd)right='<small>Claim unverified</small>';
  const org=(balance?.organization||g?.organization||a.plan||'').replace(/\s*\(org-[^)]+\)/,'');
  return '<div class="qhw-row"><span class="qhw-row-left"><b>'+quotaApiEscape(prov+' · '+a.label)+'</b><span>'+quotaApiEscape(org)+'</span></span><span class="qhw-row-right">'+right+'</span></div>';
 }).join('');
 const pills=m.orgCount?'<span class="qhw-pill good" title="Most recent verified balance per billing organization">'+quotaApiMoney(m.orgBalanceUsd)+' last verified</span>':'';
 const arrow = typeof QUOTA_HOME_ARROW_SVG === 'string' ? QUOTA_HOME_ARROW_SVG : '';
 card.innerHTML='<div class="qhw-head"><h2>Codex &amp; Claude API credits</h2>'+pills+'<button type="button" class="qhw-expand" title="Open full API credits details">Open'+arrow+'</button></div>'+
  '<div class="qhw-list">'+(rows||'<span class="quota-api-muted">No API credit records yet</span>')+'</div>'+
  '<div class="qhw-foot"><span><a href="#credits" data-tab-jump="credits" title="Open Credits to claim tab">Credits</a> · <a href="#api" data-tab-jump="api" title="Open API balances tab">Balances</a></span></div>';
}
function renderUsageCard(card){
 const g=quotaGatewayModel();
 const chips=activityRows.map(({key,name})=>{
  const s=activitySummary(key,g.readings[key]||{});
  return s?'<span class="qhw-chip"><em>'+quotaApiEscape(name.replace(' AI','').replace(' Code',''))+'</em>'+quotaApiEscape(s)+'</span>':'';
 }).filter(Boolean).join('');
 const topCallers=g.callers.slice(0,4).map(c=>{
  const reqText=c.requests_7d?c.requests_7d.toLocaleString()+' / 7d':(c.requests_90d||0).toLocaleString()+' / 90d';
  const costText=c.cost_90d>0?' · '+quotaApiUsd(c.cost_90d):'';
  const topModel=c.models?.[0]?.model?.split('/').pop()||'';
  return '<div class="qhw-row"><span class="qhw-row-left"><b>'+quotaApiEscape(c.name)+'</b><span>'+quotaApiEscape(topModel)+'</span></span><span class="qhw-row-right">'+quotaApiEscape(reqText+costText)+'</span></div>';
 }).join('');
 const pill=g.totalReqs90?'<span class="qhw-pill">'+(g.totalReqs90>=1000?(g.totalReqs90/1000).toFixed(1)+'k':g.totalReqs90)+' reqs'+(g.totalCost90>0?' · '+quotaApiUsd(g.totalCost90):'')+'</span>':'';
 const arrow = typeof QUOTA_HOME_ARROW_SVG === 'string' ? QUOTA_HOME_ARROW_SVG : '';
 card.innerHTML='<div class="qhw-head"><h2>API values &amp; usage stats</h2>'+pill+'<button type="button" class="qhw-expand" title="Open full API usage stats">Open'+arrow+'</button></div>'+
  (chips?'<div class="qhw-chips">'+chips+'</div>':'')+
  '<div class="qhw-list">'+(topCallers||'<span class="quota-api-muted">Awaiting Gateway usage</span>')+'</div>'+
  '<div class="qhw-foot"><a href="#usage" data-tab-jump="usage" title="Open full Service usage view">Service usage ›</a></div>';
}
function buildActivityRows(readings,dates){
 const gateway=readings.model_gateway;
 const rows=[...activityRows],projectRows=[];
 function gatewayCoverage(observations){
  const days=Object.keys(observations||{}).sort();
  if(!days.length||!gateway?.ts)return observations||{};
  const through=gateway.ts.slice(0,10);
  return Object.fromEntries(dates.filter(d=>days[0]<=d&&d<=through).map(d=>[d,observations[d]||0]));
 }
 if(gateway){
  rows.unshift({key:'model_gateway',name:'Gateway API',unit:'requests',color:'#659fe3',data:{...gateway,activity:gatewayCoverage(gateway.activity)}});
  for(const [name,activity] of Object.entries(gateway.project_keys||{})){
   const total=Object.values(activity).reduce((a,b)=>a+b,0);
   projectRows.push({key:'project-'+name,name,unit:'requests',color:'#659fe3',data:{activity:gatewayCoverage(activity),ts:gateway.ts},total,cost:gateway.costs?.[name],budget:gateway.budget_left?.[name]});
  }
  projectRows.sort((a,b)=>b.total-a.total);
 }
 return {rows,projectRows};
}
function renderActivityCard(card){
 const readings=quotaNavData?.service_usage||{};
 const now=new Date().toISOString().slice(0,10),end=Date.parse(now+'T00:00:00Z');
 const dates=Array.from({length:30},(_,i)=>new Date(end-(29-i)*86400000).toISOString().slice(0,10));
 const {rows}=buildActivityRows(readings,dates);
 const mini=rows.map(({key,name,color,data})=>{
  const reading=data||readings[key]||{},days=reading.activity||{};
  const values=dates.map(d=>days[d]),peak=Math.max(0,...values.filter(Number.isFinite));
  const cells=values.map(v=>{
   if(!Number.isFinite(v))return '<i class="activity-gap"></i>';
   const intensity=v>0?0.33+0.67*Math.sqrt(v/peak):0;
   return '<i style="--intensity:'+Math.round(intensity*100)+'%"></i>';
  }).join('');
  let sum=activitySummary(key,reading)||'—';
  if(key==='model_gateway'&&reading.activity){const n=Object.values(readings.model_gateway?.activity||{}).reduce((a,b)=>a+b,0);sum=(n>=1000?(n/1000).toFixed(1)+'k':n)+' / 90d'}
  return '<div class="activity-row-mini" style="--activity-ink:'+color+'"><b>'+quotaApiEscape(name)+'</b><div class="activity-strip-mini">'+cells+'</div><small>'+quotaApiEscape(sum)+'</small></div>';
 }).join('');
 const arrow = typeof QUOTA_HOME_ARROW_SVG === 'string' ? QUOTA_HOME_ARROW_SVG : '';
 card.innerHTML='<div class="qhw-head"><h2>API &amp; service activity</h2><span class="qhw-pill">30d</span><button type="button" class="qhw-expand" title="Open full 90-day activity view">Open 90d'+arrow+'</button></div>'+
  '<div class="activity-rows-compact">'+mini+'</div>'+
  '<div class="qhw-foot"><a href="#usage" data-tab-jump="usage" title="Open full 90-day service activity">Details ›</a></div>';
}
function renderHomeWidgets(){
 const wrap=document.querySelector('.quota-home-widgets');
 if(!wrap||typeof wrap.querySelector!=='function'||!quotaNavData)return;
 const sig=new Date().toISOString().slice(0,10)+JSON.stringify(quotaNavData.service_usage||{})+JSON.stringify(quotaNavTracking||{});
 if(wrap._signature===sig)return;
 wrap._signature=sig;
 const c1=wrap.querySelector('[data-home-widget="credits"]');
 const c2=wrap.querySelector('[data-home-widget="usage"]');
 const c3=wrap.querySelector('[data-home-widget="activity"]');
 if(c1)renderCreditsCard(c1);
 if(c2)renderUsageCard(c2);
 if(c3)renderActivityCard(c3);
 const foldSum=document.querySelector('.quota-home-widgets-fold > summary');
 if(foldSum){
  const m=quotaCreditsModel(),g=quotaGatewayModel();
  const bits=[m.orgCount?'API credits '+quotaApiMoney(m.orgBalanceUsd):'',g.totalReqs90?(g.totalReqs90>=1000?(g.totalReqs90/1000).toFixed(1)+'k':g.totalReqs90)+' reqs':'','30d activity'].filter(Boolean);
  foldSum.textContent=bits.join(' · ');
 }
 quotaHomeMiniRender(wrap);
 wrap.querySelectorAll('[data-tab-jump]').forEach(a=>{a.onclick=e=>{e.preventDefault();e.stopPropagation();quotaNavigationSelect(a.dataset.tabJump)}});
}
function renderHomeActivity(){renderHomeWidgets()}
function openHomeWidgetModal(which){
 document.querySelector('.quota-widget-dialog')?.remove();
 const d=document.createElement('dialog');
 d.className='quota-widget-dialog';
 const closeBtn='<button type="button" class="qwd-close" data-qwd-close title="Close details dialog">Close</button>';
 if(which==='credits')renderCreditsModal(d,closeBtn);
 else if(which==='usage')renderUsageModal(d,closeBtn);
 else renderActivityModal(d,closeBtn);
 document.body.append(d);
 d.querySelector('[data-qwd-close]')?.addEventListener('click',()=>d.close());
 d.addEventListener('click',e=>{if(e.target===d)d.close()});
 d.addEventListener('close',()=>{if(typeof quotaLogEvent==='function')quotaLogEvent('home_modal_close',which,'');d.remove()},{once:true});
 d.showModal();
}
function renderCreditsModal(d,closeBtn){
 const m=quotaCreditsModel();
 const kpis='<div class="qwd-kpis">'+
  '<div class="qwd-kpi"><strong>'+(m.orgCount?quotaApiMoney(m.orgBalanceUsd):'Unverified')+'</strong><small>Last verified balances ('+m.orgCount+' orgs)</small></div>'+
  '<div class="qwd-kpi"><strong>'+quotaApiMoney(m.activeGrantUsd)+'</strong><small>Verified remaining in active grants</small></div></div>';
 const rows=m.items.map((a,i)=>{
  const [prov,,billing]=quotaApiInfo(a.provider),g=a.grant,active=quotaGrantActive(g);
  const claimUrl=a.provider==='codex'?'https://developers.openai.com/api/docs/guides/chatgpt-api-credits':'https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers';
  let status='<span class="qwd-badge">Not checked</span>';
  if(active)status='<span class="qwd-badge good">Issued'+(a.activeGrantUsd!=null?' · '+quotaApiMoney(a.activeGrantUsd)+' left':' · remainder unverified')+'</span>';
  else if(g?.status==='linked')status='<span class="qwd-badge good">Linked</span>';
  else if(g?.status==='expired')status='<span class="qwd-badge warn">Expired ('+quotaApiMoney(g.amount_usd)+')</span>';
  else if(a.eligibleUsd)status='<span class="qwd-badge warn">Eligible · '+quotaApiMoney(a.eligibleUsd)+'/mo</span>';
  const days=a.daysLeft!=null&&active?' ('+a.daysLeft+'d left)':'';
  const expText=g?.expires_at?quotaApiDate(g.expires_at)+days:'—';
  const orgText=g?.organization||a.balance?.organization||'Not linked';
  const balText=a.balance?quotaApiMoney(a.balance.amount_usd):'—';
  return '<tr><td><b>'+quotaApiEscape(prov+' · '+a.label)+'</b><small>'+quotaApiEscape(a.account)+' · '+quotaApiEscape(a.plan||'')+'</small></td>'+
   '<td>'+status+(g?.source?'<small>Source: '+quotaApiEscape(g.source)+'</small>':'')+'</td>'+
   '<td>'+quotaApiEscape(orgText)+'</td><td>'+quotaApiEscape(expText)+'</td>'+
   '<td class="num">'+(a.subscription_credit_usd?quotaApiMoney(a.subscription_credit_usd)+'/mo':'—')+'</td>'+
   '<td class="num">'+quotaApiEscape(balText)+'</td>'+
   '<td><div class="quota-api-actions"><button type="button" class="qwd-btn" data-qwd-grant="'+i+'">Record</button><a class="qwd-link" href="'+claimUrl+'" target="_blank" rel="noopener">Claim ↗</a><a class="qwd-link" href="'+billing+'" target="_blank" rel="noopener">Billing ↗</a></div></td></tr>';
 }).join('');
 d.innerHTML='<div class="qwd-head"><h2>Codex &amp; Claude API credits &amp; balances</h2><div class="qwd-head-actions"><button type="button" class="qwd-btn" data-qwd-tab="credits">Credits tab</button><button type="button" class="qwd-btn" data-qwd-tab="api">Balances tab</button>'+closeBtn+'</div></div>'+
  kpis+'<div class="qwd-table-wrap"><table class="qwd-table"><thead><tr><th>Account</th><th>API credit grant</th><th>Billing organization</th><th>Expires</th><th class="num">Plan benefit</th><th class="num">Org balance</th><th>Actions</th></tr></thead><tbody>'+rows+'</tbody></table></div>';
 d.querySelectorAll('[data-qwd-tab]').forEach(b=>b.onclick=()=>{d.close();quotaNavigationSelect(b.dataset.qwdTab)});
 d.querySelectorAll('[data-qwd-grant]').forEach(b=>b.onclick=()=>{const acct=m.items[Number(b.dataset.qwdGrant)];d.close();quotaApiEdit('grant',acct)});
}
function renderWhoUsedTables(g){
 const callerRows=g.callers.map(c=>{
  const models=(c.models||[]).slice(0,3).map(m=>'<span class="qwd-tag">'+quotaApiEscape(m.model)+' ('+m.requests.toLocaleString()+')</span>').join('');
  const budget=c.budget_left!=null?(quotaApiUsd(c.budget_left)+(c.max_budget?' / '+quotaApiUsd(c.max_budget):'')):'—';
  return '<tr><td><b>'+quotaApiEscape(c.name)+'</b>'+(c.last_seen?'<small>Last active '+quotaApiEscape(c.last_seen)+'</small>':'')+'</td>'+
   '<td class="num">'+(c.requests_7d||0).toLocaleString()+'</td>'+
   '<td class="num">'+(c.requests_90d||0).toLocaleString()+'</td>'+
   '<td class="num">'+quotaApiTok(c.tokens_90d)+'</td>'+
   '<td class="num">'+quotaApiUsd(c.cost_7d)+'</td>'+
   '<td class="num">'+quotaApiUsd(c.cost_90d)+'</td>'+
   '<td class="num">'+quotaApiEscape(budget)+'</td>'+
   '<td><div class="qwd-tags">'+(models||'<span class="quota-api-muted">—</span>')+'</div></td></tr>';
 }).join('');
 const modelRows=(g.models||[]).map(m=>{
  const who=(m.callers||[]).map(c=>'<span class="qwd-tag">'+quotaApiEscape(c)+'</span>').join('');
  return '<tr><td><code>'+quotaApiEscape(m.model)+'</code></td>'+
   '<td class="num">'+(m.requests_7d||0).toLocaleString()+'</td>'+
   '<td class="num">'+(m.requests||0).toLocaleString()+'</td>'+
   '<td class="num">'+quotaApiTok(m.tokens)+'</td>'+
   '<td class="num">'+quotaApiUsd(m.cost)+'</td>'+
   '<td><div class="qwd-tags">'+(who||'—')+'</div></td></tr>';
 }).join('');
 return '<h3 class="qwd-section">Who used Gateway API (callers / project keys · 90d)</h3>'+
  '<div class="qwd-table-wrap"><table class="qwd-table"><thead><tr><th>Caller / Project</th><th class="num">Reqs 7d</th><th class="num">Reqs 90d</th><th class="num">Tokens 90d</th><th class="num">Cost 7d</th><th class="num">Cost 90d</th><th class="num">Budget left</th><th>Top models</th></tr></thead><tbody>'+(callerRows||'<tr><td colspan="8" class="quota-api-muted">No caller data recorded yet.</td></tr>')+'</tbody></table></div>'+
  (modelRows?'<h3 class="qwd-section">Models used &amp; who called them (90d)</h3><div class="qwd-table-wrap"><table class="qwd-table"><thead><tr><th>Model</th><th class="num">Reqs 7d</th><th class="num">Reqs 90d</th><th class="num">Tokens 90d</th><th class="num">Est. cost</th><th>Callers</th></tr></thead><tbody>'+modelRows+'</tbody></table></div>':'');
}
function renderUsageModal(d,closeBtn){
 const g=quotaGatewayModel();
 const active7=g.callers.filter(c=>c.requests_7d>0).length;
 const kpis='<div class="qwd-kpis">'+
  '<div class="qwd-kpi"><strong>'+g.totalReqs7.toLocaleString()+'</strong><small>Gateway requests · 7d ('+g.totalReqs90.toLocaleString()+' / 90d)</small></div>'+
  '<div class="qwd-kpi"><strong>'+quotaApiUsd(g.totalCost7)+'</strong><small>Gateway cost · 7d ('+quotaApiUsd(g.totalCost90)+' / 90d)</small></div>'+
  '<div class="qwd-kpi"><strong>'+quotaApiTok(g.totalTokens90)+'</strong><small>Gateway tokens · 90d</small></div>'+
  '<div class="qwd-kpi"><strong>'+active7+' / '+g.callers.length+'</strong><small>Active callers · 7d / 90d</small></div></div>';
 const extUrls={higgsfield:'https://higgsfield.ai/me/settings',meshy:'https://www.meshy.ai/workspace',openrouter:'https://openrouter.ai/settings/credits',deepseek:'https://platform.deepseek.com/usage',elevenlabs:'https://elevenlabs.io/app/subscription',muse:''};
 const extRows=activityRows.map(({key,name})=>{
  const r=g.readings[key]||{},sum=activitySummary(key,r)||r.reason||'No reading';
  const ts=r.ts?new Date(r.ts).toLocaleString():'—';
  const link=extUrls[key]?'<a class="qwd-link" href="'+extUrls[key]+'" target="_blank" rel="noopener">Manage ↗</a>':'';
  return '<tr><td><b>'+quotaApiEscape(name)+'</b></td><td>'+quotaApiEscape(sum)+'</td><td>'+quotaApiEscape(ts)+'</td><td>'+link+'</td></tr>';
 }).join('');
 d.innerHTML='<div class="qwd-head"><h2>API values &amp; usage stats</h2><div class="qwd-head-actions"><button type="button" class="qwd-btn" data-qwd-tab="usage">Service usage tab</button>'+closeBtn+'</div></div>'+
  kpis+renderWhoUsedTables(g)+
  '<h3 class="qwd-section">External API services</h3><div class="qwd-table-wrap"><table class="qwd-table"><thead><tr><th>Service</th><th>Current status</th><th>Last sampled</th><th></th></tr></thead><tbody>'+extRows+'</tbody></table></div>';
 d.querySelector('[data-qwd-tab]')?.addEventListener('click',()=>{d.close();quotaNavigationSelect('usage')});
}
function renderActivityModal(d,closeBtn){
 const g=quotaGatewayModel(),readings=g.readings;
 const now=new Date().toISOString().slice(0,10),end=Date.parse(now+'T00:00:00Z');
 const dates=Array.from({length:90},(_,i)=>new Date(end-(89-i)*86400000).toISOString().slice(0,10));
 const showDate=dt=>new Intl.DateTimeFormat(undefined,{day:'numeric',month:'short',timeZone:'UTC'}).format(new Date(dt+'T00:00:00Z'));
 const {rows,projectRows}=buildActivityRows(readings,dates);
 const allRows=[...rows];
 if(projectRows.length)allRows.splice(1,0,...projectRows);
 let expanded=true;
 const parts=allRows.map(({key,name,unit,color,data,total,cost,budget})=>{
  const reading=data||readings[key]||{},days=reading.activity||{};
  const values=dates.map(dt=>days[dt]),peak=Math.max(0,...values.filter(Number.isFinite));
  const cells=values.map(v=>{
   if(!Number.isFinite(v))return '<i class="activity-gap"></i>';
   const intensity=v>0?0.33+0.67*Math.sqrt(v/peak):0;
   return '<i style="--intensity:'+Math.round(intensity*100)+'%"></i>';
  }).join('');
  let summary=activitySummary(key,reading)||'No current reading';
  if(key==='model_gateway'&&reading.activity)summary=Object.values(days).reduce((a,b)=>a+b,0).toLocaleString()+' requests / 90d';
  if(total!=null)summary=total.toLocaleString()+' reqs'+(cost>0?' · '+quotaApiUsd(cost):'')+(budget!=null?' · '+quotaApiUsd(budget)+' left':'');
  const project=total!=null;
  const label=key==='model_gateway'&&projectRows.length?'<button type="button" class="activity-expand" aria-expanded="true">Gateway API ▾</button>':'<b>'+quotaApiEscape(name)+'</b>';
  return '<div class="activity-row'+(project?' activity-project':'')+'" style="--activity-ink:'+color+'">'+label+
   '<div class="activity-strip" role="slider" tabindex="0" data-service="'+quotaApiEscape(key)+'" aria-label="'+quotaApiEscape(name)+' daily activity" aria-valuemin="0" aria-valuemax="89" aria-valuenow="89">'+cells+'</div>'+
   '<small>'+quotaApiEscape(summary)+'</small></div>';
 });
 d.innerHTML='<div class="qwd-head"><h2>API &amp; service activity · 90 days (UTC)</h2><div class="qwd-head-actions"><button type="button" class="qwd-btn" data-qwd-tab="usage">Service usage tab</button>'+closeBtn+'</div></div>'+
  parts.join('')+'<div class="activity-row activity-axis"><span></span><div><time>'+showDate(dates[0])+'</time><time>'+showDate(dates[44])+'</time><time>Today</time></div></div>'+
  '<div class="activity-foot"><span class="activity-detail" aria-live="polite">Hover or drag any row for daily usage</span><span>Hatched · no reading　¹ observed changes</span></div>'+
  renderWhoUsedTables(g);
 d.querySelector('[data-qwd-tab]')?.addEventListener('click',()=>{d.close();quotaNavigationSelect('usage')});
 const toggle=d.querySelector('.activity-expand');
 if(toggle)toggle.onclick=()=>{
  expanded=!expanded;toggle.setAttribute('aria-expanded',String(expanded));toggle.textContent='Gateway API '+(expanded?'▾':'▸');
  d.querySelectorAll('.activity-project').forEach(el=>el.hidden=!expanded);
 };
 for(const strip of d.querySelectorAll('.activity-strip')){
  const row=allRows.find(r=>r.key===strip.dataset.service);
  const {key,name,unit}=row,days=(row.data||readings[key])?.activity||{};
  const select=(index,announce=true)=>{
   const i=Math.max(0,Math.min(89,index)),dt=dates[i],val=days[dt];
   const text=name+' · '+showDate(dt)+' · '+(Number.isFinite(val)?val.toLocaleString(undefined,{maximumFractionDigits:6})+' '+unit:'No reading');
   strip.setAttribute('aria-valuenow',i);strip.setAttribute('aria-valuetext',text);
   if(announce){d.querySelectorAll('.activity-picked').forEach(el=>el.classList.remove('activity-picked'));strip.children[i].classList.add('activity-picked');d.querySelector('.activity-detail').textContent=text}
  };
  const point=e=>{const rect=strip.getBoundingClientRect();select(Math.floor(90*(e.clientX-rect.left)/rect.width))};
  strip.onpointermove=point;strip.onpointerdown=point;
  strip.onfocus=()=>select(Number(strip.getAttribute('aria-valuenow')));
  strip.onkeydown=e=>{const i=Number(strip.getAttribute('aria-valuenow'));const next={ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:89}[e.key];if(next!==undefined){e.preventDefault();select(next)}};
  select(89,false);
 }
}
function renderServiceUsage(host,readings){
 const services=[
  ['higgsfield','Higgsfield','Workspace spending','https://higgsfield.ai/me/settings'],
  ['meshy','Meshy AI','Finished API tasks only','https://www.meshy.ai/workspace'],
  ['openrouter','OpenRouter','API key usage','https://openrouter.ai/settings/credits'],
  ['deepseek','DeepSeek','API balance','https://platform.deepseek.com/usage'],
  ['elevenlabs','ElevenLabs','Subscription cycle','https://elevenlabs.io/app/subscription']
 ];
 const format=n=>Number(n).toLocaleString(undefined,{maximumFractionDigits:4});
 const blocks=services.map(([key,name,scope,url])=>{
  const reading=readings[key]||{},dayEntries=Object.entries(reading.daily||{}).sort(),metrics=Object.entries(reading.metrics||{});
  const metric=([label,value])=>'<div><strong>'+quotaApiEscape(format(value))+'</strong><small>'+quotaApiEscape(label)+'</small></div>';
  const peak=Math.max(1,...dayEntries.map(([,v])=>v));
  const bars=dayEntries.map(([day,v])=>'<div><small>'+quotaApiEscape(day.slice(5))+'</small><meter min="0" max="'+peak+'" value="'+Number(v)+'"></meter><span>'+format(v)+'</span></div>').join('');
  const sum=dayEntries.reduce((n,[,v])=>n+v,0),date=reading.ts?new Date(reading.ts).toLocaleString():'',stale=date&&Date.now()-Date.parse(reading.ts)>2*3600000;
  return '<article><header><h2>'+name+'</h2><a href="'+url+'" target="_blank" rel="noopener">Manage ↗</a></header><p>'+scope+'</p><section>'+metrics.map(metric).join('')+(bars?metric(['Credits spent · 7 UTC days',sum]):'')+'</section>'+
   (bars?'<details><summary>Daily spending</summary><div class="usage-bars">'+bars+'</div></details>':'')+
   (reading.balance_history?'<details><summary>Balance history · UTC</summary>'+Object.entries(reading.balance_history).map(([day,v])=>'<div>'+quotaApiEscape(day)+' · '+format(v)+' credits</div>').join('')+'</details>':'')+
   (reading.reason?'<p>'+quotaApiEscape(reading.reason)+'</p>':'')+'<small>'+quotaApiEscape(date?(stale?'Last reading · ':'Observed · ')+date:'Awaiting observation')+'</small></article>';
 });
 const g=quotaGatewayModel();
 host.innerHTML='<h1>Service usage</h1><div class="usage-cards">'+blocks.join('')+'</div>'+renderWhoUsedTables(g);
}
function quotaNavigationRender(){
 const host=document.querySelector('.quota-api-page'),tab=document.body.dataset.quotaTab;if(!host||tab==='quotas')return;
 if (tab === 'subscriptions' && typeof renderSubscriptionsTab === 'function') {
  const data = quotaNavData || quotaSubscriptionSnapshot || {};
  const check = JSON.stringify(data.sanity_check || null);
  if (check !== renderedSubscriptionCheck || !host.querySelector('.qsub-root')) {
   renderSubscriptionsTab(host, data);
   renderedSubscriptionCheck = check;
  }
  return;
 }
 if(tab==='usage'){renderServiceUsage(host,quotaNavData?.service_usage||{});return}
 const title=quotaNavTabs.find(t=>t[0]===tab)?.[1]||'API balances';
 const all=quotaNavTracking?.accounts||[],rows=quotaApiRows();
 const scopes=[...new Map(all.map(a=>[a.account,a.label+' · '+a.account])).entries()];
 let summary='';
 if(tab==='api'){
  const unique=quotaApiOrganizationBalances(rows);
  const amount=[...unique.values()].reduce((n,b)=>n+(Number.isFinite(b.amount_usd)?b.amount_usd:0),0);
  summary=unique.size?'<div class="quota-api-total" title="Recorded observations, counted once per provider billing organization. Grants are not added a second time.">Last recorded '+quotaApiMoney(amount)+' · '+unique.size+' billing '+(unique.size===1?'organization':'organizations')+'</div>':'';
 }
 const headings=tab==='api'?['Provider / account','API balance','Expires','Organization','']:tab==='credits'?['Provider / account','Claim status','Recorded grant','Expires','']:['Provider / account','Vault reference','Fingerprint','Source',''];
 host.innerHTML='<div class="quota-api-title"><h1>'+title+'</h1><select aria-label="API account filter"><option value="all">All accounts</option>'+scopes.map(([id,label])=>'<option value="'+quotaApiEscape(id)+'"'+(quotaNavScope===id?' selected':'')+'>'+quotaApiEscape(label)+'</option>').join('')+'</select></div>'+summary+
  (quotaNavTracking?.unavailable?'<p class="quota-api-notice">Saved API records are temporarily unavailable.</p>':'')+
  '<div class="quota-api-scroll"><table class="quota-api-table"><thead><tr>'+headings.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+rows.map((a,i)=>{
   const [provider,keys,billing]=quotaApiInfo(a.provider),r=tab==='api'?a.balance:tab==='credits'?a.grant:null;
   const identity='<td>'+quotaApiEscape(provider)+' · '+quotaApiEscape(a.label)+'<small title="'+quotaApiEscape(a.plan)+'">'+quotaApiEscape(a.account)+'</small></td>';
   let cells='';
   if(tab==='api')cells='<td class="quota-api-number" title="'+quotaApiEscape(r?'Recorded observation · '+r.observed_at:'No verified API billing observation for this account')+'">'+quotaApiMoney(r?.amount_usd)+(r&&!quotaBalanceCurrent(r)?'<small>Check after expiry</small>':'')+'</td><td>'+quotaApiDate(r?.next_expiry_at||r?.expires_at)+(r?.next_expiry_usd!=null?'<small>'+quotaApiMoney(r.next_expiry_usd)+'</small>':'')+'</td><td>'+quotaApiEscape(r?.organization||'Not linked')+'</td>';
   if(tab==='credits')cells='<td>'+quotaApiEscape(r?.status?.replaceAll('_',' ')||'Not checked')+'</td><td class="quota-api-number" title="Grant records are separate from subscription resets and are not added to API balances">'+quotaApiMoney(r?.amount_usd)+'</td><td>'+quotaApiDate(r?.expires_at)+'</td>';
   if(tab==='keys')cells='<td>'+((a.keys||[]).map(k=>'<code>'+quotaApiEscape(k.vault_name)+'</code>').join('<br>')||'<span class="quota-api-muted">Not linked</span>')+'</td><td>'+((a.keys||[]).map(k=>quotaApiEscape(k.fingerprint||'Not recorded')).join('<br>')||'—')+'</td><td title="Vault references only; this page never reads or reveals key values">Existing vault</td>';
   const link=tab==='credits'&&a.provider==='codex'?'https://developers.openai.com/api/docs/guides/chatgpt-api-credits':tab==='credits'&&a.provider==='claude'?'https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers':tab==='keys'?keys:billing,kind=tab==='api'?'balance':tab==='credits'?'grant':'key';
   return '<tr>'+identity+cells+'<td><div class="quota-api-actions"><button type="button" data-api-edit="'+i+'" title="'+(quotaApiHere()?'Record a verified observation':'Open this account in the local editor')+'">'+(tab==='keys'?'Link reference':'Record')+'</button>'+(link?'<a href="'+link+'" target="_blank" rel="noopener">Manage ↗</a>':'')+'<button type="button" data-api-quota="'+i+'" title="Return to this provider’s quota plot">↩</button></div></td></tr>';
  }).join('')+'</tbody></table></div>'+
  (tab==='keys'&&quotaNavTracking?.configured_key_names?.length?'<details class="quota-api-notice"><summary>Configured key names without a verified account link</summary>'+quotaNavTracking.configured_key_names.map(k=>'<p>'+quotaApiEscape(quotaApiInfo(k.provider)[0])+' · <code>'+quotaApiEscape(k.vault_name)+'</code></p>').join('')+'</details>':'')+(!all.length?'<p class="quota-api-notice">'+(quotaNavData?'No named accounts have been observed yet.':'Loading account observations…')+'</p>':'');
 host.querySelector('select').onchange=e=>{quotaNavScope=e.target.value;quotaNavigationRender()};
 host.querySelectorAll('[data-api-edit]').forEach(b=>b.onclick=()=>quotaApiEdit(tab==='api'?'balance':tab==='credits'?'grant':'key',rows[Number(b.dataset.apiEdit)]));
 host.querySelectorAll('[data-api-quota]').forEach(b=>b.onclick=()=>{
  const a=rows[Number(b.dataset.apiQuota)];if(a.provider==='agy'){quotaLayoutSave('quota-google-account',a.account);if(!quotaStackedShowStacks)render(window._quotaRawData)}
  quotaNavigationSelect('quotas');requestAnimationFrame(()=>{
   const panel=window._quotaPanels.find(p=>p.provider===a.provider&&(p.stacked||p.account===a.account||p.source?.account===a.account));
   const section=[...document.querySelectorAll('#grid>.panel')].find(el=>el.dataset.vendor===panel?.vendor||el.dataset.stacked===a.provider);section?.scrollIntoView({block:'start'});
  });
 });
}
async function quotaApiEdit(kind,a){
 if(!quotaNavToken){
  if(quotaApiHere())await quotaApiRefresh();
  if(!quotaNavToken){const settings=quotaApiSettings();if(!settings){alert('The local API editor is unavailable.');return}
   const url=new URL('10_uplot/index.html',settings.endsWith('/')?settings:settings+'/');url.hash=kind==='balance'?'api':kind==='grant'?'credits':'keys';
   url.search=new URLSearchParams({edit:kind,provider:a.provider,account:a.account});window.open(url,'_blank','noopener');return;
  }
 }
 document.querySelector('.quota-api-dialog')?.remove();const d=document.createElement('dialog');d.className='quota-api-dialog';
 const current=kind==='balance'?a.balance:kind==='grant'?a.grant:a.keys?.[0];
 const field=(name,label,type='text',value='',required=false)=>'<label>'+label+'<input name="'+name+'" type="'+type+'" value="'+quotaApiEscape(value??'')+'"'+(required?' required':'')+(type==='number'?' min="0" step="0.01"':'')+'></label>';
 d.innerHTML='<form><h2>'+(kind==='balance'?'Record API balance':kind==='grant'?'Record credit claim':'Link vault reference')+'</h2><p>'+quotaApiEscape(quotaApiInfo(a.provider)[0]+' · '+a.account)+'</p>'+
  (kind==='key'?field('vault_name','Vault variable name','text',current?.vault_name,true)+field('fingerprint','Masked fingerprint','text',current?.fingerprint):
   field('organization','Billing organization ID','text',current?.organization,kind==='balance')+
   (kind==='grant'?'<label>Claim status<select name="status">'+['not_checked','eligible','linked','issued','exhausted','expired','ineligible'].map(s=>'<option value="'+s+'"'+(s===(current?.status||'not_checked')?' selected':'')+'>'+s.replaceAll('_',' ')+'</option>').join('')+'</select></label>':'')+
   field('amount_usd',kind==='balance'?'Observed balance (USD)':'Issued grant (USD)','number',current?.amount_usd,kind==='balance')+
   (kind==='grant'?field('remaining_usd','Grant remaining (USD)','number',current?.remaining_usd):'')+
   field('expires_at','Expires (leave blank if unreported)','datetime-local',current?.expires_at?new Date(new Date(current.expires_at).getTime()-new Date(current.expires_at).getTimezoneOffset()*60000).toISOString().slice(0,16):'')+
   field('observed_at','Observed at','datetime-local',new Date(Date.now()-new Date().getTimezoneOffset()*60000).toISOString().slice(0,16),true))+
  '<p class="quota-api-error" role="alert"></p><footer><button type="button" data-cancel>Cancel</button><button type="submit">Save</button></footer></form>';
 document.body.append(d);d.querySelector('[data-cancel]').onclick=()=>d.close();d.addEventListener('close',()=>d.remove(),{once:true});
 d.querySelector('form').onsubmit=async e=>{e.preventDefault();const body={kind,provider:a.provider,account:a.account};
  for(const [key,value]of new FormData(e.target)){body[key]=key.endsWith('_at')&&value?new Date(value).toISOString():value}
  const save=d.querySelector('[type=submit]');save.disabled=true;
  try{const res=await fetch(new URL('../api/tracking',location.href),{method:'POST',headers:{'Content-Type':'application/json','X-Quota-Token':quotaNavToken},body:JSON.stringify(body)});const payload=await res.json();if(!res.ok)throw new Error(payload.error||'Could not save record');quotaNavTracking=payload.tracking;d.close();renderHomeWidgets();quotaNavigationRender()}
  catch(err){d.querySelector('[role=alert]').textContent=err.message;save.disabled=false}
 };d.showModal();
}
function quotaNavigationMount(){
 const navHints={quotas:'Quota charts, 1% token calibration & cost alerts',subscriptions:'Subscription history, 1% token yield, filtered outliers & Rippling audit',usage:'Service & gateway token usage stats',api:'API credit balances & expiration dates',credits:'Unclaimed API credits & workspace grants',keys:'API keys & environment bindings'};
 const bar=document.createElement('div');bar.className='quota-main-nav';bar.innerHTML='<strong>AI quotas</strong><nav aria-label="Main navigation">'+quotaNavTabs.map(([key,label])=>'<button type="button" data-quota-nav="'+key+'" title="'+(navHints[key]||label)+'">'+label+'</button>').join('')+'</nav>';
 document.body.prepend(bar);const host=document.createElement('main');host.className='quota-api-page';host.hidden=true;document.body.append(host);
 const fold=document.createElement('details');fold.className='quota-home-widgets-fold';
 fold.open=document.documentElement.dataset.view!=='phone';
 const foldSum=document.createElement('summary');foldSum.textContent='API credits · usage · activity';foldSum.title='Show API credits, service stats & 30d activity';
 const wrap=document.createElement('section');wrap.className='quota-home-widgets';wrap.setAttribute('aria-label','API credits, usage stats and service activity');
 for(const [key,label] of [['credits','Codex and Claude API credits'],['usage','API values and usage stats'],['activity','API and service activity']])wrap.append(quotaHomeCard(key,label));
 fold.append(foldSum,wrap);
 document.getElementById('grid')?.before(fold);renderHomeWidgets();
 bar.querySelectorAll('button').forEach(b=>b.onclick=()=>{if(typeof quotaLogEvent==='function')quotaLogEvent('tab_switch',b.dataset.quotaNav,'nav');quotaNavigationSelect(b.dataset.quotaNav)});
 const size=()=>{document.documentElement.style.setProperty('--quota-main-nav-height',bar.getBoundingClientRect().height+'px');if(window._quotaRawData&&document.body.dataset.quotaTab==='quotas')setCols(null,false)};
 new ResizeObserver(size).observe(bar);size();quotaNavigationSelect(location.hash.slice(1)||'quotas');
}
window.addEventListener('DOMContentLoaded',quotaNavigationMount,{once:true});
window.addEventListener('hashchange',()=>{if(document.querySelector('.quota-api-page'))quotaNavigationSelect(location.hash.slice(1)||'quotas')});
