// Account stacks share the native renderer; ordinary panels pass through unchanged.
let quotaStackedShowStacks = quotaLayoutRead('quota-stack-accounts') === 'true'
  && !(typeof location !== 'undefined' && new URLSearchParams(location.hash.slice(1)).has('resets'));
function quotaStackedMix(color,bg,ratio) {
  const rgb = h => {const n=parseInt(h.replace('#',''),16);return [n>>16&255,n>>8&255,n&255]};
  const a=rgb(color),b=rgb(bg);
  return '#'+a.map((v,i)=>Math.round(v*ratio+b[i]*(1-ratio)).toString(16).padStart(2,'0')).join('');
}
const quotaStackedNames = {};
// Price is an explicit, inspectable proxy. It is not a measured token limit.
function quotaStackedPrice(panel) {
  const price=panel.declared_subscription?.monthly_usd ?? panel.subscription?.monthly_usd;
  // Starter access is not evidence of this Google account's subscription bill.
  if(panel.provider==='agy'&&price===0&&!panel.declared_subscription&&panel.subscription?.source!=='configured')return null;
  return Number.isFinite(price) && price>=0 ? price : null;
}
let quotaStackedWeights={};
try{quotaStackedWeights=JSON.parse(quotaLayoutRead('quota-account-weights')||'{}')}catch{}
function quotaStackedWeightKey(provider,account,panel){
  return [provider,account,panel.declared_subscription?.plan||panel.subscription?.plan||''].join('|');
}
function quotaStackedObservations(s){
  return s.t.flatMap((t,i)=>Number.isFinite(s.y[i])?[{t,y:s.y[i],i}]:[]);
}
function quotaStackedSample(a,t){
  const rows=a.observations;
  let lo=0,hi=rows.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(rows[mid].t<=t)lo=mid+1;else hi=mid}
  const left=rows[lo-1],right=rows[lo];
  if(!left)return {value:null,state:'not observed',at:null};
  if(left.t===t)return {value:left.y,state:'measured',at:left.t};
  if(right){
    const gap=right.i-left.i>1||right.t-left.t>43200;
    return {value:gap?left.y+(right.y-left.y)*(t-left.t)/(right.t-left.t):left.y,
      state:gap?'interpolated':'last reading',at:left.t};
  }
  return {value:left.y,state:a.stale?'stale':'last reading',at:left.t};
}
// Locate the filled account territory at a time; do not carry across gaps.
function quotaStackedTerritory(p,layer,t) {
  const s=p.series[layer+1];
  if(!s)return null;
  let lo=0,hi=s.t.length;
  while(lo<hi){const m=(lo+hi)>>1;if(s.t[m]<=t)lo=m+1;else hi=m}
  const i=lo-1;
  if(i<0||t-s.t[i]>43200||!Number.isFinite(s.y[i]))return null;
  const base=p.series[layer].y[i];
  return Number.isFinite(base)?[base,s.y[i]]:null;
}
function quotaStackedGuides(p,layer,groups) {
  const weight=p.series[layer+1].stack_weight;
  return groups.map(g=>({...g,stack_layer:layer,segs:g.segs.flatMap(seg=>{
    const pieces=[];let piece=[];
    for(let i=0;i+1<seg.length;i++){
      const [t0,y0]=seg[i],[t1,y1]=seg[i+1];
      const times=[t0,...p.series[0].t.filter(t=>t>t0&&t<t1),t1];
      for(const t of times){
        const bounds=quotaStackedTerritory(p,layer,t);
        if(!bounds){if(piece.length>1)pieces.push(piece);piece=[];continue}
        const y=y0+(y1-y0)*(t-t0)/(t1-t0||1);
        piece.push([t,Math.max(bounds[0],Math.min(bounds[1],bounds[0]+y*weight))]);
      }
    }
    if(piece.length>1)pieces.push(piece);return pieces;
  })})).filter(g=>g.segs.length);
}
function quotaStackedTicks(p) {
  const rough=p.stack_capacity/5;
  const power=10**Math.floor(Math.log10(rough));
  const step=[1,2,5,10].map(n=>n*power).find(n=>n>=rough);
  const ticks=[];
  for(let n=0;n<=p.stack_capacity+1e-9;n+=step) ticks.push(Math.round(n*1e8)/1e8*100);
  if(ticks.at(-1)<p.stack_capacity*100-1e-6) ticks.push(p.stack_capacity*100);
  return ticks;
}
function quotaStackedUnit(p, value) {
  return p.google_pools ? Math.round(value)+'%' : String(Number((value/100).toFixed(2)));
}
function quotaStackedAxisLabel(p) {
  return p.google_pools ? '% of $200 Claude' : 'weighted quota';
}
function quotaStackedWhen(t){
  return Number.isFinite(t)?new Date(t*1000).toLocaleString(undefined,{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}):'unavailable';
}
function quotaStackedHover(s,y,t) {
  const parts=[];
  const i=s.t.indexOf(t),state=s.stack_state?.[i];
  if(state==='not observed')return ' · not observed yet';
  if(state==='stale')parts.push('last seen '+quotaStackedWhen(s.stack_observed[i])+' · stale');
  if (s.google_price_scale) {
    parts.push(s.stack_price === null ? 'AI cost unverified' :
      '$'+s.stack_price.toFixed(2)+'/mo × '+Number(y).toFixed(1)+'% = '+(y*s.stack_weight).toFixed(2)+'% of $200 Claude');
    return ' · '+parts.join(' · ');
  }
  if(state==='interpolated')parts.push('interpolated sampling gap');
  if(s.stack_weight_source==='assumed')parts.push('assumed weight '+s.stack_weight);
  const tokTxt = typeof quotaHoverTokenText === 'function' ? quotaHoverTokenText(s, y) : (s.tokens_per_pct ? fmtTok(y * s.tokens_per_pct) : '');
  parts.push(tokTxt || 'tokens unmeasured');
  const usd=s.window_usd;
  parts.push(Number.isFinite(usd) ? '~$'+(y/100*usd*(s.share??1)).toFixed(2) : 'USD unknown');
  return ' · '+parts.join(' · ');
}
function quotaStackedDrawGaps(u,p){
  if(!p.stacked)return;
  const ctx=u.ctx,{left,top,width,height}=u.bbox;
  const dpr=u.pxRatio||1;
  for(const [a,b]of p.stack_gaps){
    if(b<u.scales.x.min||a>u.scales.x.max)continue;
    const x0=Math.max(left,u.valToPos(a,'x',true)),x1=Math.min(left+width,u.valToPos(b,'x',true));
    ctx.save();ctx.beginPath();ctx.rect(x0,top,x1-x0,height);ctx.clip();
    ctx.strokeStyle='#b6c3d2';ctx.globalAlpha=.14;ctx.lineWidth=dpr;
    for(let x=x0-height;x<x1;x+=14*dpr){ctx.beginPath();ctx.moveTo(x,top+height);ctx.lineTo(x+height,top);ctx.stroke()}
    ctx.restore();
  }
}
const QUOTA_CLAUDE_REFERENCE_USD = 200;
const GOOGLE_POOLS = {
  week_gemini_pro: 'Gemini · week', week_gemini_argon: 'Argon · week',
  '5h_gemini_pro': 'Gemini · 5h', '5h_gemini_argon': 'Argon · 5h',
};
let quotaGooglePool = quotaLayoutRead('quota-google-pool') || 'week_gemini_pro';

function quotaGoogleBillingPrice(billing, today) {
  if (billing?.cancelled) return 0;
  if (billing?.valid_before && today >= billing.valid_before) return null;
  const price = billing?.monthly_usd;
  return Number.isFinite(price) && price >= 0 ? price : null;
}

const QUOTA_STACK_GROUPS = [
  ['claude','Claude','week'], ['codex','Codex','week'],
  ['agy','Google','week_gemini_pro'], ['grok','Grok','week'],
];
function quotaStackedStacks(raw, googleOnly = false) {
  return QUOTA_STACK_GROUPS.filter(([provider]) => !googleOnly || provider === 'agy')
    .map(([provider, title, windowName]) => quotaStackedBuild({provider, title, windowName,
      candidates: raw.panels.filter(p => p.provider === provider)}))
    .filter(Boolean);
}
// One stacked panel from a group of account panels. equal: every observed
// account gets the same band (1/N of the height) instead of a price weight.
function quotaStackedBuild({provider, title, windowName, candidates, equal = false, name = null}) {
  const today = new Date().toISOString().slice(0, 10);
  const google = provider === 'agy';
  const pools = google ? Object.keys(GOOGLE_POOLS).filter(key =>
    (!key.startsWith('5h') || (typeof layout !== 'undefined' && layout.sessions())) &&
    candidates.some(p => (p.series || []).some(s => s.window === key && !s.observed_cap && s.y.some(Number.isFinite)))) : [];
  const selectedWindow = google ? (pools.includes(quotaGooglePool) ? quotaGooglePool : pools[0]) : windowName;
  const unique = new Map();
  for (const p of candidates) {
    const s = (p.series || []).find(s => s.window === selectedWindow && !s.observed_cap);
    const account = p.account || (p.source || {}).account;
    if (!account || (!google && !s)) continue;
    quotaStackedNames[account]=p.account_label||(!p.account?'personal':account.split('@')[0]);
    const i = s ? s.y.findLastIndex(Number.isFinite) : -1;
    const latest = i < 0 ? 0 : s.t[i];
    const key = p.provider + '|' + account;
    if (!unique.has(key) || unique.get(key).latest < latest)
      unique.set(key, {panel:p, series:s, account, latest, name:name ? name(p) : quotaStackedNames[account],
        observations:s ? quotaStackedObservations(s) : []});
  }
  const all = [...unique.values()];
  const observed = Math.max(0, ...all.map(a => a.latest));
  const now = google ? Math.max(observed, Date.now()/1000) : observed;
  const reference=google ? 1 : Math.min(...all.map(a=>quotaStackedPrice(a.panel)).filter(p=>p>0).map(p=>p/100));
  const defaultWeight=Number.isFinite(reference)?reference:1;
  all.forEach(a=>{
    a.stale = !!a.latest && (now-a.latest>7200 || !!(a.series?.resets_at && a.series.resets_at<=now)
      || (google && !!a.panel.source?.failing));
    if (google) {
      a.price = quotaGoogleBillingPrice(a.panel.google_ai_billing, today);
      a.weight = (a.price ?? 0) / QUOTA_CLAUDE_REFERENCE_USD;
      a.weightSource = a.price === null ? 'unknown' : 'billing';
      return;
    }
    a.price=quotaStackedPrice(a.panel);
    a.weightKey=quotaStackedWeightKey(provider,a.account,a.panel);
    const manual=quotaStackedWeights[a.weightKey];
    a.weight=Number.isFinite(manual)&&manual>0?manual:a.price>0?a.price/100:defaultWeight;
    a.weightSource=Number.isFinite(manual)&&manual>0?'manual':a.price>0?'price':'assumed';
  });
  const known = all.filter(a=>a.observations.length);
  if (google ? !all.length : (all.length<2 || !known.length)) return null;
  if (equal) known.forEach(a => {a.weight = 1/known.length; a.weightSource = 'equal'});
  const capacity=known.reduce((n,a)=>n+a.weight,0);
  const xs = [...new Set(known.flatMap(a => a.series.t).concat(observed || Math.floor(now)))].sort((a,b) => a-b);
  const samples=known.map(a=>xs.map(t=>quotaStackedSample(a,t)));
  const rawValues=samples.map(rows=>rows.map(r=>r.value));
  // Missing accounts never erase other accounts. Display interpolation is
  // explicitly marked; original samples are untouched. Not-yet-observed
  // layers have no height and no numeric tooltip reading.
  const sum=xs.map(()=>0);
  const first = (known[0] || all[0]).panel;
  const series = [{label:'Stack baseline', window:'stack_baseline', color:'transparent',
    focus:false, dim:false, t:xs, y:[...sum], resets_at:null}];
  known.forEach((a,i) => {
    const baseColor = a.series.color;
    const color = i === 0 ? baseColor : quotaStackedMix(baseColor, '#e8e8e8', Math.max(.35, .8-i*.18));
    const y = xs.map((_,j) => (sum[j] += (rawValues[i][j]??0)*a.weight));
    series.push({label:a.name,
      window:'stack_'+i, color, focus:false, dim:false, t:xs, y,
      stack_raw:rawValues[i], stack_weight:a.weight, stack_price:a.price,
      stack_account:a.account,stack_weight_source:a.weightSource,stack_stale:a.stale,
      stack_state:samples[i].map(r=>r.state),stack_observed:samples[i].map(r=>r.at),
      resets_at:a.series.resets_at,
      google_price_scale:google,
      window_usd:google || a.price==null?null:a.price/((a.panel.subscription.regular_allocations||720/168)+(a.panel.subscription.included_resets||0)),
      share:a.series.share??1,
      point_usd:[], tokens_per_pct:a.series.tokens_per_pct??null,
      flagship_tokens_per_pct:a.series.flagship_tokens_per_pct??null,
      api_usd_per_pct:a.series.api_usd_per_pct??null,
      flagship_unit:a.series.flagship_unit??null});
  });
  const last = sum.findLastIndex(v => Number.isFinite(v));
  const panel={...first, vendor:'Stacked '+title, title:title+' · all accounts',
    stacked:true, stack_count:known.length, stack_capacity:google ? Math.max(1, Math.ceil(capacity)) : capacity,
    google_pools:google ? pools : null, google_pool:selectedWindow,
    stack_priced_usd:google ? all.reduce((n,a)=>n+(a.price ?? 0),0) : null,
    stack_total:last < 0 ? null : sum[last]/100,
    stack_observed_total:known.reduce((n,a)=>n+(a.stale?0:quotaLastNumber(a.series.y)*a.weight/100),0),
    stack_stale:known.filter(a=>a.stale).length,
    stack_assumed:known.filter(a=>a.weightSource==='assumed').length,
    stack_gaps:known.flatMap(a=>a.observations.slice(1).flatMap((r,i)=>{
      const l=a.observations[i];return r.i-l.i>1||r.t-l.t>43200?[[l.t,r.t]]:[];
    })),
    stack_missing:all.length-known.length,
    stack_accounts:all.map(a=>({vendor:a.panel.vendor,label:a.name,account:a.account,provider:a.panel.provider,weight:a.weight,
      plan:a.panel.subscription?.plan || a.panel.subscription?.label,billing:a.panel.google_ai_billing,
      failure:a.panel.source?.failing,reset:a.series?.resets_at,
      remaining:a.series ? quotaLastNumber(a.series.y) : null,included:known.includes(a),
      reason:a.stale?'stale':a.weightSource==='assumed'?'assumed weight':'',latest:a.latest,
      stale:a.stale,weightSource:a.weightSource,weightKey:a.weightKey,price:a.price})),
    account:null,
    source:{account:null,device:first.source && first.source.device,ts:first.source && first.source.ts},
    subscription:{...first.subscription,plan:'',label:title+' · all accounts',monthly_usd:null,
      basis:google ? 'All chart dates use the currently recorded monthly prices. Each account contributes its monthly AI subscription price × the fraction of its selected quota remaining. A full $200 Claude subscription sets the 100% reference. Each pool is shown separately. Unknown costs are excluded. Dashed layers retain stale observations. Google does not publish a fixed token allowance.' : 'All accounts are plotted. Known prices use monthly USD / $100 as a weight proxy. Unknown or free-plan capacity uses the smallest known positive weight for this provider until edited here; ? marks that assumed weight, not a claimed price or verified token allowance. Stale layers show the last observation as a dashed ghost and are not included in the observed current subtotal. Hatched intervals bridge sampling gaps for display only; hover identifies interpolation. Original measurements stay unchanged.'},
    declared_subscription:null, google_account:null, google_accounts:null,
    model_limits:[], argon_quota:null, missing_windows:[], short_reading:null,
    credits_balance:null, reset_credits:{status:'unavailable',checked_at:null,available:null,credits:[]},
    underutilised:[],usage_periods:[],boosts:[],series,burn_ticks:[],budget:[],inferred:[],spend:[],
    resets:[],
    sanity_alerts:[...new Map(all.flatMap(a => a.panel.sanity_alerts || []).map(x => [x.kind + '|' + x.title, x])).values()],
    distinguish:google ? 'Monthly AI subscription prices calibrated to the $200 Claude plan.' : 'All '+title+' accounts; ? = assumed weight, dashed = stale observation.',configured:true};
  panel.stack_gaps=panel.stack_gaps.sort((a,b)=>a[0]-b[0]).reduce((ranges,r)=>{
    const last=ranges.at(-1);if(last&&r[0]<=last[1])last[1]=Math.max(last[1],r[1]);else ranges.push([...r]);return ranges;
  },[]);
  known.forEach((a,layer)=>{
    if (google && !a.weight) return;
    const color=series[layer+1].color;
    for(const b of a.panel.burn_ticks||[]){
      if(b.color!==a.series.color)continue;
      const pts=b.pts.flatMap(([t,y])=>{
        const bounds=quotaStackedTerritory(panel,layer,t);
        return bounds?[[t,Math.max(bounds[0],Math.min(bounds[1],bounds[0]+y*a.weight)),bounds[0]]]:[];
      });
      panel.burn_ticks.push({color,pts,stack_layer:layer});
    }
    panel.budget.push(...quotaStackedGuides(panel,layer,(a.panel.budget||[]).filter(b=>b.color===a.series.color)));
    panel.inferred.push(...quotaStackedGuides(panel,layer,(a.panel.inferred||[]).filter(b=>b.color===a.series.color)));
    for(const r of a.panel.resets||[]){
      if (google && r.line_color !== a.series.color) continue;
      const bounds=quotaStackedTerritory(panel,layer,r.t);
      if(!bounds)continue;
      panel.resets.push({...r,stack_layer:layer,stack_bounds:bounds,
        tooltip:a.name+' · '+(r.tooltip||r.label||'')});
    }
  });
  return panel;
}
function quotaStackedPanels(data) {
  const originals = quotaGooglePanels(data.panels);
  const stacks = quotaStackedStacks(data, !quotaStackedShowStacks).filter(p => quotaStackedShowStacks || p.provider === 'agy');
  const byProvider = new Map(stacks.map(p=>[p.provider,p]));
  stacks.forEach(stack => {
    stack.order_vendors = originals.filter(p => p.provider === stack.provider).map(p => p.vendor);
  });
  const emitted=new Set();
  return originals.flatMap(p=>{
    const stack=byProvider.get(p.provider);
    if(!stack)return [p];
    if(emitted.has(p.provider))return [];
    emitted.add(p.provider);return [stack];
  });
}
const quotaStackedOriginalTitle = quotaDisplayTitle;
quotaDisplayTitle = function(p) {
  return p.stacked ? p.title : quotaStackedOriginalTitle(p);
};
const quotaStackedOriginalLegend=quotaSeriesLegend;
quotaSeriesLegend=function(p,label){
  if(!p.stacked)return quotaStackedOriginalLegend(p,label);
  const s=p.series.find(s=>s.label===label);
  return label+(s?.stack_weight_source==='assumed'?' ?':'')+(s?.stack_stale?' · stale':'');
};
const quotaStackedOriginalHeader = quotaHeader;
quotaHeader = function(p) {
  const html = quotaStackedOriginalHeader(p);
  if (!p.stacked) return html;
  const box = document.createElement('div');
  box.innerHTML = html;
  box.querySelectorAll('.account-name,.subscription-edit,.subscription-note').forEach(el => el.remove());
  if (p.google_pools) box.querySelectorAll('.reset-reserve,.credit-balance').forEach(el => el.remove());
  if (p.google_pools?.length > 1) {
    const picker = document.createElement('label');
    picker.className = 'google-account-picker';
    picker.innerHTML = 'Quota pool<select aria-label="Google quota pool" title="Choose Google quota pool to display">'+p.google_pools.map(key =>
      '<option value="'+key+'">'+GOOGLE_POOLS[key]+'</option>').join('')+'</select>';
    box.querySelector('h2').after(picker);
  }
  return box.innerHTML;
};
const quotaStackedOriginalFill = fillPanel;
fillPanel = function(c,p) {
  quotaStackedOriginalFill(c,p);
  if(p.stacked && c.legend) c.legend.querySelector('span')?.remove();
};
function quotaGooglePriceText(account) {
  const bill = account.billing;
  if (account.price === null) {
    return bill?.valid_before && Number.isFinite(bill.monthly_usd) ? 'Price expired '+bill.valid_before : 'Set price';
  }
  if (Number.isFinite(bill?.amount)) {
    return bill.currency+' '+bill.amount.toLocaleString('en-US', {maximumFractionDigits:6})+'/'+(bill.period === 'year' ? 'yr' : 'mo');
  }
  return '$'+account.price.toFixed(2)+'/mo';
}

async function openGoogleBilling(account) {
  const endpoint = new URL('../api/google-billing', location.href);
  endpoint.searchParams.set('account', account);
  const dialog = document.createElement('dialog');
  dialog.className = 'subscription-dialog billing-dialog';
  dialog.setAttribute('aria-label', 'Edit Google subscription');
  dialog.innerHTML = `<form><h2>Edit Google subscription</h2><p class="billing-account"></p>
    <fieldset disabled><label>Subscription cost<input name="amount" type="number" min="0" step="any" placeholder="Unknown"></label>
    <div class="billing-pair"><label>Currency<input name="currency" maxlength="3" pattern="[A-Za-z]{3}" required></label>
    <label>Billing period<select name="period"><option value="month">Monthly</option><option value="year">Yearly</option></select></label></div>
    <label class="billing-fx">USD per unit of currency<input name="usd_rate" type="number" min="0.000000001" step="any"></label>
    <p class="billing-preview" aria-live="polite"></p>
    <details><summary>Plan and billing details</summary>
    <label>Plan name<input name="plan" maxlength="2000"></label>
    <label>Billing note<textarea name="description" maxlength="2000" rows="3"></textarea></label>
    <div class="billing-pair"><label>As of<input name="as_of" type="date"></label><label>Valid before<input name="valid_before" type="date"></label></div>
    </details></fieldset><p class="subscription-status" role="status">Loading billing settings…</p>
    <div class="subscription-actions"><button type="button">Cancel</button><button type="submit" disabled>Save subscription</button></div></form>`;
  const form = dialog.querySelector('form');
  const field = key => form.elements.namedItem(key);
  const status = dialog.querySelector('[role=status]');
  const save = dialog.querySelector('[type=submit]');
  const fields = dialog.querySelector('fieldset');
  dialog.querySelector('.billing-account').textContent = account;
  document.body.append(dialog);
  dialog.showModal();
  const cancel = dialog.querySelector('[type=button]');
  cancel.onclick = () => dialog.close();
  dialog.addEventListener('close', () => dialog.remove());
  let expected, token;
  const currency = () => field('currency').value.trim().toUpperCase();
  function preview() {
    const fx = currency() !== 'USD' && field('amount').value !== '';
    dialog.querySelector('.billing-fx').hidden = !fx;
    field('usd_rate').required = fx;
    field('usd_rate').disabled = !fx;
    const rate = fx ? field('usd_rate').valueAsNumber : 1;
    const monthly = field('amount').valueAsNumber * rate / (field('period').value === 'year' ? 12 : 1);
    dialog.querySelector('.billing-preview').textContent = Number.isFinite(monthly) && monthly >= 0
      ? '$'+monthly.toFixed(2)+' per month on the quota chart' : 'Enter a price and conversion rate to see the monthly chart value.';
  }
  form.addEventListener('input', preview);
  form.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled || !form.reportValidity()) return;
    const billing = Object.fromEntries(new FormData(form));
    billing.amount = field('amount').value === '' ? null : field('amount').valueAsNumber;
    billing.currency = currency();
    billing.usd_rate = currency() === 'USD' ? 1 : field('usd_rate').valueAsNumber;
    save.disabled = fields.disabled = cancel.disabled = true;
    dialog.oncancel = e => e.preventDefault();
    status.textContent = 'Saving…';
    try {
      const res = await fetch(endpoint, {method:'POST', headers:{'Content-Type':'application/json','X-Quota-Token':token},
        body:JSON.stringify({expected,billing}), signal:AbortSignal.timeout(15000)});
      const result = await res.json();
      if (!res.ok || !result.saved) throw Error(result.error || 'Could not save billing.');
      dialog.close();
      const raw = window._quotaRawData;
      for (const p of raw.panels) {
        if (p.provider === 'agy' && (p.account || p.source?.account) === account) p.google_ai_billing = result.billing;
      }
      render(raw);
    } catch (e) {
      status.textContent = e.message;
    } finally {
      save.disabled = fields.disabled = cancel.disabled = false;
      dialog.oncancel = null;
    }
  };
  try {
    const res = await fetch(endpoint, {cache:'no-store', signal:AbortSignal.timeout(10000)});
    if (!res.ok) throw Error();
    const data = await res.json();
    if (!data.token || !('billing' in data)) throw Error();
    expected = data.billing;
    token = data.token;
    const bill = expected || {};
    for (const key of ['plan','description','as_of','valid_before']) field(key).value = bill[key] || '';
    field('amount').value = bill.amount ?? bill.monthly_usd ?? '';
    field('currency').value = bill.currency || 'USD';
    field('period').value = bill.period || 'month';
    field('usd_rate').value = bill.usd_rate ?? '';
    let previousCurrency = currency();
    field('currency').addEventListener('input', () => {
      if (currency() !== previousCurrency) field('usd_rate').value = '';
      previousCurrency = currency();
    });
    fields.disabled = save.disabled = false;
    preview();
    status.textContent = '';
    field('amount').focus();
    field('amount').select();
  } catch (_) {
    status.textContent = 'Could not load billing settings. Reopen the editor to retry.';
  }
}

function quotaGoogleStackHeader(section, p) {
  const accounts = p.stack_accounts;
  const unknown = accounts.filter(a => a.price === null).length;
  const currentPaid = accounts.filter(a => a.price > 0 && a.included && !a.stale);
  const summary = section.querySelector('.quota-reset-summary');
  summary.textContent = '$'+p.stack_priced_usd.toFixed(2)+'/mo priced · '+
    Number((100*p.stack_priced_usd/QUOTA_CLAUDE_REFERENCE_USD).toFixed(2))+'% of $200 Claude';
  const coverage = [accounts.length+' accounts'];
  if (unknown) coverage.push(unknown+' unpriced');
  if (p.stack_stale) coverage.push(p.stack_stale+' stale');
  if (p.stack_missing) coverage.push(p.stack_missing+' without a pool reading');
  const usage = section.querySelector('.usage-line');
  usage.textContent = coverage.join(' · ');
  const value = section.querySelector('.value-line');
  value.textContent = currentPaid.length
    ? 'Current paid quota · '+Number((100*p.stack_observed_total).toFixed(2))+'% on the $200 scale · '+currentPaid.length+' '+(currentPaid.length===1?'account':'accounts')
    : 'Current paid quota unavailable';
  const select = section.querySelector('[aria-label="Google quota pool"]');
  if (select) {
    select.value = p.google_pool;
    select.onchange = () => {
      quotaGooglePool = select.value;
      quotaLayoutSave('quota-google-pool', quotaGooglePool);
      render(window._quotaRawData);
    };
  }
  const details = section.querySelector('.value-details');
  const rows = accounts.map(a => {
    const cost = quotaGooglePriceText(a);
    const remaining = a.included ? Number(a.remaining.toFixed(2))+'% remaining' : 'No pool reading';
    const status = [remaining];
    if (a.stale) status.push('last seen '+quotaStackedWhen(a.latest));
    if (a.failure) status.push(/verify your account/i.test(a.failure) ? 'verification required' : 'quota check failed');
    if (a.reset) status.push('reset '+quotaStackedWhen(a.reset));
    const evidence = [a.billing?.description, a.billing?.as_of].filter(Boolean).join(' · ');
    const plan = [a.billing?.plan, a.plan].filter((v,i,items)=>v && items.indexOf(v)===i).join(' · ');
    return '<div class="google-billing-row"><strong>'+quotaEscape(a.account)+'</strong><button type="button" class="billing-price" data-billing-account="'+quotaEscape(a.account)+'" aria-label="Edit subscription cost for '+quotaEscape(a.account)+'">'+quotaEscape(cost)+'</button>'+
      '<small>'+quotaEscape([plan,status.join(' · '),evidence].filter(Boolean).join(' · '))+'</small></div>';
  }).join('');
  const html = '<summary>Accounts &amp; billing</summary>'+rows+'<p>'+quotaEscape(p.subscription.basis)+'</p>';
  if (details.dataset.billingHtml !== html) {
    details.innerHTML = html;
    details.dataset.billingHtml = html;
  }
  details.onclick = event => {
    const button = event.target.closest('[data-billing-account]');
    if (button) openGoogleBilling(button.dataset.billingAccount);
  };
}
const quotaStackedOriginalUpdate = updateQuotaHeader;
updateQuotaHeader = function(section,p,range) {
  if (!p.stacked) return quotaStackedOriginalUpdate(section,p,range);
  section.dataset.stacked = p.provider;
  const warnings = p.stack_accounts.filter(a => a.stale || a.failure || !a.included ||
    (p.google_pools && a.price === null)).map(a => ({
      text:a.account, detail:[a.failure ? (/verify your account/i.test(a.failure) ? 'Verification required' : 'Quota check failed') : '',
        a.stale ? 'Last reading '+quotaStackedWhen(a.latest) : '', !a.included ? 'No pool reading' : '',
        p.google_pools && a.price === null ? 'AI price unverified' : ''].filter(Boolean).join(' · ')
    }));
  quotaRenderWarnings(section, warnings);
  if (p.google_pools) return quotaGoogleStackHeader(section, p);
  section.querySelector('.quota-reset-summary').textContent =
    p.stack_stale?`${p.stack_observed_total.toFixed(2)} observed units · ${p.stack_stale} stale`:
    `${p.stack_total == null ? 'Unknown' : p.stack_total.toFixed(2)} / ${Number(p.stack_capacity.toFixed(2))} weighted quota units`;
  section.querySelector('.usage-line').textContent = 'Weighted estimate'+(p.stack_assumed?` · ${p.stack_assumed} assumed ${p.stack_assumed===1?'weight':'weights'} ?`:'');
  section.querySelector('.usage-line').title=p.subscription.basis;
  section.querySelector('.value-line').textContent = '';
  section.querySelectorAll('.reset-reserve,.credit-balance').forEach(el => {el.hidden=true});
  section.querySelector('.stack-account-status')?.remove();
  const details = section.querySelector('.value-details');
  details.innerHTML = '<summary>Details & settings</summary><p>'+quotaEscape(p.subscription.basis)+'</p><button type="button" data-reset-stack-weights aria-label="Reset weights" title="Restore automatic weights for these accounts">↺</button>'+p.stack_accounts.map(a=>
    '<div style="display:flex;align-items:center;gap:8px;margin:6px 0" title="'+quotaEscape(a.account+' · '+(a.stale?'last seen '+quotaStackedWhen(a.latest):a.plan||'Plan unknown'))+'">'+
    '<span style="min-width:90px">'+quotaEscape(a.label)+'</span><input aria-label="'+quotaEscape(a.label)+' weight" data-stack-weight="'+quotaEscape(a.weightKey)+'" type="number" min="0.01" step="0.1" value="'+Number(a.weight.toFixed(2))+'" style="width:70px">'+
    '<button type="button" class="subscription-edit" data-stack-price="'+quotaEscape(a.vendor)+'" aria-label="Edit subscription cost for '+quotaEscape(a.account)+'">'+
    (a.price == null ? 'Set cost' : '$'+a.price.toFixed(2)+'/mo')+'</button><small>'+
    (a.weightSource==='price'?'':a.weightSource==='assumed'?'assumed weight · ':'manual weight · ')+(a.remaining??'?')+'%'+(a.stale?' · stale':'')+'</small></div>').join('');
  details.querySelectorAll('[data-stack-price]').forEach(button => {
    button.onclick = () => {
      const panel = window._quotaRawData.panels.find(item => item.vendor === button.dataset.stackPrice);
      if (panel) openSubscriptionSettings(panel);
    };
  });
  details.querySelectorAll('[data-stack-weight]').forEach(input=>input.onchange=()=>{
    const value=Number(input.value);if(!(value>0&&Number.isFinite(value)))return;
    quotaStackedWeights[input.dataset.stackWeight]=value;
    quotaLayoutSave('quota-account-weights',JSON.stringify(quotaStackedWeights));
    render(window._quotaRawData);
    const next=document.querySelector('[data-stacked="'+p.provider+'"] .value-details');
    if(next)next.open=true;
  });
  details.querySelector('[data-reset-stack-weights]').onclick=()=>{
    p.stack_accounts.forEach(a=>delete quotaStackedWeights[a.weightKey]);
    quotaLayoutSave('quota-account-weights',JSON.stringify(quotaStackedWeights));
    render(window._quotaRawData);
    const next=document.querySelector('[data-stacked="'+p.provider+'"] .value-details');if(next)next.open=true;
  };
  section.querySelectorAll('.legend span').forEach((el,i)=>{
    const s=p.series[i+1];if(s)el.title=s.label+' · '+s.stack_weight+' units · '+s.stack_weight_source+' weight'+(s.stack_stale?' · last seen '+quotaStackedWhen(quotaLastNumber(s.stack_observed)):'');
  });
};
function quotaStackedControls() {
  const controls = document.querySelector('header .controls');
  const label = document.createElement('label');
  label.className = 'stack-control';
  label.title='Stack the other providers by account. Google accounts always share one chart.';
  label.innerHTML = '<input type="checkbox" data-show-stacked>Stack accounts';
  const cb = label.querySelector('input');
  cb.title = label.title;
  cb.checked=quotaStackedShowStacks;
  cb.onchange = e => {
    quotaStackedShowStacks=e.target.checked;
    quotaLayoutSave('quota-stack-accounts',String(quotaStackedShowStacks));
    if (typeof quotaLogEvent === 'function') quotaLogEvent('stack_accounts', quotaStackedShowStacks ? 'on' : 'off', '');
    render(window._quotaRawData);
  };
  controls.insertBefore(label,controls.querySelector('.layout-controls'));
}
window.addEventListener('DOMContentLoaded',quotaStackedControls,{once:true});
