// Dedicated #subscriptions dashboard: temporal epochs, 1% value trends, outliers, shared splits & Rippling audit.

function qsubEsc(v) {
  return typeof quotaSanityEsc === 'function' ? quotaSanityEsc(v)
    : String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function qsubUsd(v, digits = 0) {
  if (!Number.isFinite(v)) return '—';
  return '$' + v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function qsubShortDate(iso) {
  if (!iso) return 'now';
  const d = new Date(iso.length === 10 ? iso + 'T12:00:00Z' : iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', timeZone: 'UTC' });
}

function qsubParseMs(iso, fallbackMs) {
  if (!iso) return fallbackMs;
  const ms = Date.parse(iso.length === 10 ? iso + 'T00:00:00Z' : iso);
  return Number.isFinite(ms) ? ms : fallbackMs;
}

function qsubLog(ev, target, detail) {
  if (typeof quotaLogEvent === 'function') quotaLogEvent(ev, target, detail || '');
}

function qsubReasonLabel(reason) {
  if (reason === 'unsynced_coverage_hole') return 'Unsynced hole';
  if (reason === 'rate_outlier') return 'Rate outlier';
  return String(reason || 'Excluded').replaceAll('_', ' ');
}

function qsubShortAction(text) {
  const s = String(text || '').split(/\.\s+|\.$/)[0].trim();
  return s.length > 56 ? s.slice(0, 53).trimEnd() + '…' : s;
}

async function qsubJumpToPlot(provider, account) {
  if (typeof quotaNavigationSelect !== 'function') return;
  qsubLog('qsub_jump_plot', `${provider}:${account || ''}`, 'to_quotas');
  quotaNavigationSelect('quotas');
  await window.quotaHistoryReady;
  requestAnimationFrame(() => {
    if (document.body.dataset.quotaTab !== 'quotas') return;
    const panels = window._quotaPanels || (quotaNavData && quotaNavData.panels) || [];
    const acct = account ? String(account).toLowerCase() : null;
    const panel = panels.find(p => String(p.provider || '').toLowerCase() === String(provider || '').toLowerCase()
      && (!acct || String((p.source && p.source.account) || p.account || '').toLowerCase() === acct));
    const el = [...document.querySelectorAll('#grid>.panel')].find(n => n.dataset.vendor === panel?.vendor || n.dataset.stacked === provider);
    if (el) el.scrollIntoView({ block: 'start', behavior: 'smooth' });
  });
}

function qsubKpiHtml(sum, bill) {
  const rep = (bill && bill.report) || {};
  const y30 = Number.isFinite(sum.blended_yield_30d) ? `${sum.blended_yield_30d.toFixed(1)}×` : '—';
  const y7 = Number.isFinite(sum.blended_yield_7d) ? `${sum.blended_yield_7d.toFixed(1)}×` : '—';
  const schedChip = sum.next_scheduled_date ? qsubShortDate(sum.next_scheduled_date) : 'none';
  const schedVal = sum.scheduled_savings_monthly_usd > 0 ? `-${qsubUsd(sum.scheduled_savings_monthly_usd)}/mo` : '$0/mo';
  const pendChip = Number.isFinite(rep.total_usd) ? `${qsubUsd(rep.total_usd)} claim` : 'no claim';
  const tip1 = `${sum.active_paid_count || 0} active plans · ${qsubUsd(sum.reimbursable_monthly_usd)} reimbursable · ${qsubUsd(sum.personal_monthly_usd)} personal`;
  const tip2 = `7d harvested: ${qsubUsd(sum.api_equiv_7d_usd)} vs ${qsubUsd(sum.sub_cost_7d_usd)} (${y7})\n30d harvested: ${qsubUsd(sum.api_equiv_30d_usd)} vs ${qsubUsd(sum.sub_cost_30d_usd)} (${y30})`;
  const tip3 = sum.next_scheduled_date ? `Scheduled change on ${qsubShortDate(sum.next_scheduled_date)}: -${qsubUsd(sum.scheduled_savings_monthly_usd)}/mo` : 'No scheduled plan changes';
  const tip4 = `${sum.outliers_filtered_count || 0} outlier segments excluded from 1% stats\nRippling: ${Number.isFinite(rep.total_usd) ? `${qsubUsd(rep.total_usd, 2)} pending (${rep.item_count || 0} items)` : 'no open claim'}`;
  return `<section class="qsub-kpis" aria-label="Subscription summary">
    <div class="qsub-kpi" data-tip="${qsubEsc(tip1)}"><span class="qsub-kpi-lbl">Run-rate</span>
      <div class="qsub-kpi-val">${qsubUsd(sum.monthly_run_rate_usd)}/mo <span class="qsub-kpi-chip muted">${sum.active_paid_count || 0} active</span></div></div>
    <div class="qsub-kpi" data-tip="${qsubEsc(tip2)}"><span class="qsub-kpi-lbl">30d API-$</span>
      <div class="qsub-kpi-val">${qsubUsd(sum.api_equiv_30d_usd)} <span class="qsub-kpi-chip good">${y30}</span></div></div>
    <div class="qsub-kpi" data-tip="${qsubEsc(tip3)}"><span class="qsub-kpi-lbl">Scheduled</span>
      <div class="qsub-kpi-val">${qsubEsc(schedVal)} <span class="qsub-kpi-chip">${qsubEsc(schedChip)}</span></div></div>
    <div class="qsub-kpi" data-tip="${qsubEsc(tip4)}"><span class="qsub-kpi-lbl">Outliers &amp; Rippling</span>
      <div class="qsub-kpi-val">${sum.outliers_filtered_count || 0} cut <span class="qsub-kpi-chip muted">${qsubEsc(pendChip)}</span></div></div>
  </section>`;
}

function qsubActionRowHtml(d, idx, rank) {
  const isWarn = d.severity === 'warn';
  const isHot = isWarn && rank < 3;
  const isGap = d.kind === 'proportion_mismatch';
  const impactText = isGap ? `~${qsubUsd(d.dollar_impact_usd)}/mo gap` : `${qsubUsd(d.dollar_impact_usd)}/mo`;
  const impact = d.dollar_impact_usd >= 1 ? `<span class="qsub-impact">${impactText}</span>` : '';
  const tip = `${d.detail || ''}\nProposed: ${d.proposed_action || ''}`;
  const colon = String(d.title || '').indexOf(':');
  const head = colon > 0 ? d.title.slice(0, colon) : d.title;
  const metric = colon > 0 ? d.title.slice(colon + 1).trim() : '';
  return `<li class="qsub-act ${isHot ? 'hot' : ''}" data-tip="${qsubEsc(tip)}">
    <span class="qsub-badge ${isWarn ? 'warn' : 'info'}">${isWarn ? 'Action' : 'Insight'}</span>
    <span class="qsub-act-main"><strong>${qsubEsc(head)}</strong> · ${qsubEsc(metric)}<span class="qsub-act-arrow">→ ${qsubEsc(qsubShortAction(d.proposed_action))}</span></span>
    ${impact}
    <span class="qsub-act-btns">
      <button type="button" class="qsub-btn sm" data-qsub-edit="${idx}" data-tip="Edit monthly price for ${qsubEsc(head)}">Edit</button>
      <button type="button" class="qsub-btn sm" data-qsub-plot="${idx}" data-tip="Jump to ${qsubEsc(head)} quota plot">Plot</button>
    </span>
  </li>`;
}

function qsubDiscrepanciesHtml(items) {
  const indexed = (items || []).map((d, idx) => ({ d, idx }));
  const warns = indexed.filter(x => x.d.severity === 'warn');
  const infos = indexed.filter(x => x.d.severity !== 'warn');
  const warnBlock = warns.length
    ? `<ul class="qsub-actions">${warns.slice(0, 5).map((x, r) => qsubActionRowHtml(x.d, x.idx, r)).join('')}</ul>`
    : '<div class="qsub-ok">All solo subscriptions match their $/mo proportions and invoice ledger.</div>';
  const infoFold = infos.length
    ? `<details class="qsub-fold inline" data-fold="insights"><summary data-tip="Show non-urgent insights &amp; upcoming renewals">Insights · ${infos.length}<span class="qsub-fold-meta">${qsubEsc(infos.map(x => x.d.title.split(':')[0]).join(' · '))}</span></summary>
        <ul class="qsub-actions">${infos.map((x, r) => qsubActionRowHtml(x.d, x.idx, r + 5)).join('')}</ul></details>` : '';
  return `<section class="qsub-sec">
    <div class="qsub-sec-head">
      <h2>Needs attention (${warns.length})</h2>
      <span class="qsub-muted" data-tip="Claude shared, Codex shared &amp; Grok main are excluded from solo mismatch warnings and shown in Shared splits below">Solo discrepancies</span>
    </div>
    ${warnBlock}${infoFold}
  </section>`;
}

function qsubLaneRowHtml(a, pct, maxMs, nowMs, cutoffLeft, todayLeft) {
  const bars = (a.epochs || []).map(ep => {
    const s = qsubParseMs(ep.start, nowMs - 120 * 86400000);
    const e = ep.end ? qsubParseMs(ep.end, nowMs) : (a.scheduled_change ? qsubParseMs(a.scheduled_change.date, nowMs) : nowMs);
    const left = pct(s), width = Math.max(1.1, pct(Math.min(e, maxMs)) - left);
    const cls = a.shared_usage ? 'shared' : ep.payer === 'employer' ? 'employer' : (ep.monthly_usd <= 0 ? 'free' : ep.reimbursable ? 'reimb' : 'personal');
    const tip = `${a.title} (${a.account_label}) · ${ep.plan || ''}\n${qsubShortDate(ep.start)} → ${ep.end ? qsubShortDate(ep.end) : 'active'} · ${qsubUsd(ep.monthly_usd, 2)}/mo (${ep.payer === 'employer' ? 'employer' : ep.reimbursable ? 'reimbursable' : 'personal'})`;
    const lbl = width > 14 ? `${ep.plan || ''}${ep.monthly_usd > 0 ? ' · $' + Math.round(ep.monthly_usd) : ''}` : (width > 5 && ep.monthly_usd > 0 ? '$' + Math.round(ep.monthly_usd) : '');
    return `<span class="qsub-ep ${cls}" style="left:${left.toFixed(2)}%;width:${width.toFixed(2)}%" data-tip="${qsubEsc(tip)}">${qsubEsc(lbl)}</span>`;
  }).join('');
  let schedBar = '';
  if (a.scheduled_change && a.scheduled_change.date) {
    const scStart = qsubParseMs(a.scheduled_change.date, nowMs);
    if (scStart < maxMs) {
      const left = pct(scStart), width = Math.max(2, 100 - left);
      const tip = `Scheduled ${qsubShortDate(a.scheduled_change.date)}: ${a.scheduled_change.plan} ($${a.scheduled_change.monthly_usd}/mo)\n${a.scheduled_change.note || ''}`;
      schedBar = `<span class="qsub-ep scheduled" style="left:${left.toFixed(2)}%;width:${width.toFixed(2)}%" data-tip="${qsubEsc(tip)}">→ $${Math.round(a.scheduled_change.monthly_usd)}</span>`;
    }
  }
  const badge = a.shared_usage ? '<span class="qsub-mini">shared</span>' : a.cancelled ? '<span class="qsub-mini muted">off</span>' : '';
  const trackStyle = `${cutoffLeft !== null ? `--cut:${cutoffLeft.toFixed(2)}%;` : ''}--tod:${todayLeft.toFixed(2)}%`;
  return `<div class="qsub-lane">
    <div class="qsub-lane-lbl" data-tip="${qsubEsc(a.account || a.title)}"><strong>${qsubEsc(a.provider)}</strong> · ${qsubEsc(a.account_label)}${badge}</div>
    <div class="qsub-lane-track" style="${trackStyle}">${bars}${schedBar}</div>
  </div>`;
}

function qsubSwimlanesHtml(accounts, cutoffIso, asOfIso) {
  const nowMs = qsubParseMs(asOfIso, Date.now());
  const maxMs = nowMs + 32 * 86400000;
  let minMs = nowMs - 120 * 86400000;
  for (const a of accounts) for (const ep of a.epochs || []) minMs = Math.min(minMs, qsubParseMs(ep.start, nowMs));
  const span = Math.max(86400000, maxMs - minMs);
  const pct = ms => Math.max(0, Math.min(100, ((ms - minMs) / span) * 100));
  const months = [], cur = new Date(minMs);
  cur.setUTCDate(1); cur.setUTCHours(0, 0, 0, 0);
  while (cur.getTime() <= maxMs) {
    if (cur.getTime() >= minMs) months.push({ left: pct(cur.getTime()), label: cur.toLocaleDateString(undefined, { month: 'short', timeZone: 'UTC' }) });
    cur.setUTCMonth(cur.getUTCMonth() + 1);
  }
  const cutoffLeft = cutoffIso ? pct(qsubParseMs(cutoffIso, 0)) : null;
  const todayLeft = pct(nowMs);
  const withEp = accounts.filter(a => (a.epochs || []).length);
  const active = withEp.filter(a => !a.cancelled && (a.current_monthly_usd > 0 || a.payer === 'employer'));
  const inactive = withEp.filter(a => !active.includes(a));
  const byProv = new Map();
  for (const a of active) { byProv.set(a.provider, [...(byProv.get(a.provider) || []), a]); }
  const groups = [...byProv.values()].map(list =>
    `<div class="qsub-prov-grp">${list.map(a => qsubLaneRowHtml(a, pct, maxMs, nowMs, cutoffLeft, todayLeft)).join('')}</div>`
  ).join('');
  const inactiveFold = inactive.length
    ? `<details class="qsub-fold inline" data-fold="inactive-lanes"><summary data-tip="Show free and cancelled subscription lanes">Free &amp; cancelled · ${inactive.length}</summary>
        <div class="qsub-prov-grp">${inactive.map(a => qsubLaneRowHtml(a, pct, maxMs, nowMs, cutoffLeft, todayLeft)).join('')}</div></details>` : '';
  return `<section class="qsub-sec">
    <div class="qsub-sec-head"><h2>Subscription timeline (${active.length} active)</h2>
      <div class="qsub-legend">
        <span data-tip="Eligible for Rippling reimbursement"><i class="reimb"></i>Reimb</span>
        <span data-tip="Personal out-of-pocket subscription"><i class="personal"></i>Personal</span>
        <span data-tip="Employer-paid workspace seat"><i class="employer"></i>Employer</span>
        <span data-tip="Shared multi-user account"><i class="shared"></i>Shared</span>
        <span data-tip="Upcoming scheduled plan change"><i class="scheduled"></i>Scheduled</span>
      </div>
    </div>
    <div class="qsub-tl-box">
      <div class="qsub-axis">${months.map(m => `<span class="${Math.abs(m.left - todayLeft) < 9 ? 'qsub-axis-mo-near' : ''}" style="left:${m.left.toFixed(2)}%">${qsubEsc(m.label)}</span>`).join('')}
        ${cutoffLeft !== null ? `<span class="qsub-axis-mark cutoff" style="left:${cutoffLeft.toFixed(2)}%">Nov 15</span>` : ''}
        <span class="qsub-axis-mark today" style="left:${todayLeft.toFixed(2)}%">Today</span>
      </div>
      ${groups}
    </div>
    ${inactiveFold}
  </section>`;
}

function qsubWeeklyFoldHtml(weekly, sum) {
  if (!weekly || !weekly.length) return '';
  const maxApi = Math.max(1, ...weekly.map(w => Math.max(w.weekly_api_equiv_usd || 0, w.weekly_sub_cost_usd || 0)));
  const hPct = v => v > 0 ? Math.max(4, Math.min(100, (Math.log10(v + 10) / Math.log10(maxApi + 10)) * 100)) : 0;
  const byMonth = new Map();
  for (const w of weekly) {
    const mo = String(w.week_label || '').split(' ').pop() || 'Other';
    byMonth.set(mo, [...(byMonth.get(mo) || []), w]);
  }
  const blocks = [...byMonth.entries()].map(([mo, list]) => `<div class="qsub-wk-mo">
    <div class="qsub-wk-mo-lbl">${qsubEsc(mo)}</div>
    <div class="qsub-wk-row">${list.map(w => {
      const tip = `Week of ${w.week_label} (${w.active_count} active)\nRun-rate: ${qsubUsd(w.monthly_run_rate_usd)}/mo · Weekly cost: ${qsubUsd(w.weekly_sub_cost_usd)}\nHarvested API-$: ${qsubUsd(w.weekly_api_equiv_usd)}${w.weekly_yield ? ` (${w.weekly_yield.toFixed(1)}×)` : ''}`;
      return `<div class="qsub-wk" data-tip="${qsubEsc(tip)}">
        <div class="qsub-wk-val">${w.weekly_yield ? `${w.weekly_yield.toFixed(0)}×` : ''}</div>
        <div class="qsub-wk-bars"><span class="sub" style="height:${hPct(w.weekly_sub_cost_usd).toFixed(1)}%"></span><span class="api" style="height:${hPct(w.weekly_api_equiv_usd).toFixed(1)}%"></span></div>
        <div class="qsub-wk-lbl">${qsubEsc(String(w.week_label || '').split(' ')[0])}</div>
      </div>`;
    }).join('')}</div></div>`).join('');
  const y7 = Number.isFinite(sum.blended_yield_7d) ? `${sum.blended_yield_7d.toFixed(1)}×` : '—';
  const y30 = Number.isFinite(sum.blended_yield_30d) ? `${sum.blended_yield_30d.toFixed(1)}×` : '—';
  return `<details class="qsub-fold" data-fold="weekly">
    <summary data-tip="Expand 14-week plan cost vs harvested API-$ bars">14-week cost vs harvested API-$<span class="qsub-fold-meta">7d ${qsubUsd(sum.api_equiv_7d_usd)} (${y7}) · 30d ${qsubUsd(sum.api_equiv_30d_usd)} (${y30})</span></summary>
    <div class="qsub-fold-body">
      <div class="qsub-legend" style="padding-top:7px"><span data-tip="Pro-rated weekly subscription cost"><i class="sub"></i>Weekly plan $</span><span data-tip="Harvested API-equivalent value (log scale)"><i class="api"></i>Harvested API-$ (log)</span></div>
      <div class="qsub-wk-months">${blocks}</div>
    </div>
  </details>`;
}

function qsubSparkHtml(rates) {
  const vals = (rates || []).map(r => r.api_usd_per_pct).filter(v => Number.isFinite(v) && v > 0);
  if (!vals.length) return '<span class="qsub-muted">—</span>';
  const max = Math.max(...vals);
  return '<span class="qsub-spark">' + (rates || []).map(r => {
    const v = r.api_usd_per_pct, h = Number.isFinite(v) && v > 0 ? Math.max(16, Math.round((v / max) * 100)) : 6;
    const tip = `${r.week_label}: ${Number.isFinite(v) ? `$${v.toFixed(2)}/1% (${r.burn_pct}% burn${r.dominant_model ? ' · ' + r.dominant_model : ''})` : 'no burn'}`;
    return `<i class="${Number.isFinite(v) && v > 0 ? '' : 'empty'}" style="height:${h}%" data-tip="${qsubEsc(tip)}"></i>`;
  }).join('') + '</span>';
}

function qsubCalibrationFoldHtml(accounts, outliers) {
  const calAccts = accounts.filter(a => a.calibration);
  const byProv = new Map();
  for (const a of calAccts) byProv.set(a.provider, [...(byProv.get(a.provider) || []), a]);
  const tbodies = [...byProv.entries()].map(([prov, list]) => {
    const rows = list.map(a => {
      const c = a.calibration;
      const tok = typeof quotaFmtFlagship === 'function' ? quotaFmtFlagship(c.flagship_tokens_per_pct, c.flagship_unit) : '—';
      const yld = Number.isFinite(c.yield_per_usd) ? `${c.yield_is_lower_bound ? '≥' : ''}${c.yield_per_usd.toFixed(1)}×` : '—';
      const dom = c.dominant_model ? `${qsubEsc(c.dominant_model)} <span class="qsd-acct">${Math.round((c.dominant_model_share || 0) * 100)}%</span>` : '—';
      const st = typeof quotaSanityStatusTag === 'function' ? quotaSanityStatusTag(a.status, a.shared_note || '') : qsubEsc(a.status);
      const rawTip = c.outliers_filtered > 0 ? `Raw $${Number(c.raw_api_usd_per_pct || 0).toFixed(2)}/1% (${c.outliers_filtered} cut)` : `${c.segments || 0} clean segments · ${Math.round(c.burn_pct_sampled || 0)}% burn`;
      return `<tr>
        <td><strong>${qsubEsc(a.title)}</strong> <span class="qsd-acct">${qsubEsc(a.account_label)}</span></td>
        <td class="num">${a.payer === 'employer' ? 'Employer' : qsubUsd(a.current_monthly_usd)}</td>
        <td class="num" data-tip="${qsubEsc(rawTip)}"><strong>$${Number(c.api_usd_per_pct || 0).toFixed(2)}</strong></td>
        <td class="num">${qsubEsc(tok)}</td><td class="num">${qsubEsc(yld)}</td>
        <td>${qsubSparkHtml(a.weekly_rates)}</td><td>${dom}</td><td>${st}</td>
      </tr>`;
    }).join('');
    return `<tbody><tr class="qsub-grp-row"><td colspan="8">${qsubEsc(prov)}</td></tr>${rows}</tbody>`;
  }).join('');
  const outRows = (outliers || []).map(o => `<tr>
    <td><strong>${qsubEsc(o.title)}</strong> <span class="qsd-acct">${qsubEsc(o.account_label)}</span></td>
    <td>${qsubEsc(o.start || '')} → ${qsubEsc(o.end || '')}</td>
    <td class="num">${Number(o.delta_pct || 0).toFixed(0)}%</td>
    <td class="num">$${Number(o.raw_api_usd_per_pct || 0).toFixed(2)}</td>
    <td><span class="qsd-tag muted">${qsubEsc(qsubReasonLabel(o.reason))}</span></td>
  </tr>`).join('');
  const outFold = `<details class="qsub-fold inline" data-fold="outliers">
    <summary data-tip="Segments dropped by two-stage coverage &amp; rate outlier filter">Filtered statistical outliers · ${(outliers || []).length} cut</summary>
    ${outRows ? `<div class="quota-api-scroll"><table class="qsub-tbl"><thead><tr><th>Subscription</th><th>Window</th><th class="num">Δ%</th><th class="num">Raw $/1%</th><th>Reason</th></tr></thead><tbody>${outRows}</tbody></table></div>`
      : '<div class="qsub-empty">None dropped (30d).</div>'}
  </details>`;
  return `<details class="qsub-fold" data-fold="calibration">
    <summary data-tip="Expand empirical 1% API-$ value, 8-week trends &amp; model mix">Empirical 1% value &amp; model mix<span class="qsub-fold-meta">${calAccts.length} calibrated · ${(outliers || []).length} outliers cut</span></summary>
    <div class="qsub-fold-body">
      <div class="quota-api-scroll"><table class="qsub-tbl"><thead><tr>
        <th>Subscription</th><th class="num">Paid</th><th class="num">1% $</th><th class="num">1% Flagship</th>
        <th class="num">Yield</th><th>8w $/1%</th><th>Model</th><th>Status</th>
      </tr></thead>${tbodies}</table></div>${outFold}
    </div>
  </details>`;
}

function qsubSharedFoldHtml(splits) {
  if (!splits || !splits.length) return '';
  const meta = splits.map(s => Number.isFinite(s.personal_share) ? `${s.provider} ~${Math.round(s.personal_share * 100)}%` : `${s.provider} ≥${Number(s.yield_per_usd || 0).toFixed(0)}×`).join(' · ');
  const cards = splits.map(s => {
    const bar = Number.isFinite(s.personal_share)
      ? `<div class="qsub-split-bar"><span style="width:${Math.round(s.personal_share * 100)}%"></span></div>
         <div class="qsub-split-nums"><strong>~${Math.round(s.personal_share * 100)}% you</strong><span>~${Math.round((s.others_share || 0) * 100)}% others</span></div>`
      : `<div class="qsub-split-nums"><strong>≥$${Number(s.local_api_usd_per_pct || 0).toFixed(2)}/1%</strong><span>≥${Number(s.yield_per_usd || 0).toFixed(1)}× lower bound</span></div>`;
    return `<article class="qsub-shared-card" data-tip="${qsubEsc(s.note || 'Shared multi-user account')}">
      <div class="qsub-shared-head"><strong>${qsubEsc(s.title)}</strong> <span class="qsd-acct">${qsubEsc(s.account_label)}</span><span class="qsub-muted">${qsubUsd(s.monthly_usd)}/mo</span></div>
      ${bar}</article>`;
  }).join('');
  return `<details class="qsub-fold" data-fold="shared">
    <summary data-tip="Shared multi-user seats excluded from solo mismatch warnings">Shared multi-user splits · ${splits.length}<span class="qsub-fold-meta">${qsubEsc(meta)}</span></summary>
    <div class="qsub-fold-body"><div class="qsub-shared-grid">${cards}</div></div>
  </details>`;
}

function qsubBillingFoldHtml(bill) {
  if (!bill || !bill.configured) return '';
  const allRows = (bill.rows || []).map((r, i) => ({ r, i }));
  const byProv = new Map();
  for (const x of allRows) byProv.set(x.r.provider, [...(byProv.get(x.r.provider) || []), x]);
  const tbodies = [...byProv.entries()].map(([prov, list]) => {
    const trs = list.map(x => typeof quotaBillRowHtml === 'function' ? quotaBillRowHtml(x.r, x.i, x.r.price_status === 'mismatch') : '').join('');
    return `<tbody><tr class="qsub-grp-row"><td colspan="6">${qsubEsc(prov)}</td></tr>${trs}</tbody>`;
  }).join('');
  const rep = bill.report || {};
  const meta = rep.total_usd ? `${allRows.length} plans · ${qsubUsd(rep.total_usd)} pending (${rep.item_count || 0})` : `${allRows.length} plans`;
  return `<details class="qsub-fold" data-fold="billing">
    <summary data-tip="Compare configured $/mo against invoices &amp; Rippling claims">Invoices &amp; Rippling audit<span class="qsub-fold-meta">${qsubEsc(meta)}</span></summary>
    <div class="qsub-fold-body"><div class="quota-api-scroll"><table class="qsub-tbl"><thead><tr>
      <th>Plan</th><th class="num">Config</th><th>Paid</th><th>Check</th><th>Latest invoice</th><th>Rippling</th>
    </tr></thead>${tbodies}</table></div></div>
  </details>`;
}

function qsubEnsureTooltip(host) {
  let tip = document.getElementById('qsub-float-tip');
  if (!tip) {
    tip = document.createElement('div');
    tip.id = 'qsub-float-tip';
    tip.className = 'qsub-tip';
    tip.setAttribute('role', 'tooltip');
    document.body.append(tip);
  }
  let cur = null;
  const hide = () => { cur = null; tip.classList.remove('open'); };
  const show = el => {
    const txt = el.getAttribute('data-tip');
    if (!txt) return hide();
    cur = el;
    tip.textContent = txt;
    const r = el.getBoundingClientRect();
    tip.style.left = '0px'; tip.style.top = '0px';
    const tr = tip.getBoundingClientRect();
    const x = Math.max(8, Math.min(window.innerWidth - tr.width - 8, r.left + r.width / 2 - tr.width / 2));
    const y = r.top > tr.height + 12 ? r.top - tr.height - 7 : Math.min(window.innerHeight - tr.height - 8, r.bottom + 7);
    tip.style.left = `${Math.round(x)}px`;
    tip.style.top = `${Math.round(y)}px`;
    tip.classList.add('open');
  };
  host.onpointerover = e => {
    if (e.pointerType === 'touch') return;
    const el = e.target.closest('[data-tip]');
    if (el && el !== cur) show(el);
  };
  host.onpointerout = e => {
    if (!cur) return;
    const rel = e.relatedTarget;
    if (!rel || !cur.contains(rel)) hide();
  };
  host.onpointerdown = hide;
  host.onscroll = hide;
}

function qsubBindVision(host, metaLine) {
  const btn = host.querySelector('[data-qsub-vision]');
  if (!btn) return;
  let pop = document.getElementById('qsub-vision-popover');
  if (!pop) {
    pop = document.createElement('div');
    pop.id = 'qsub-vision-popover';
    pop.className = 'qsub-vision-pop';
    pop.setAttribute('popover', 'auto');
    document.body.append(pop);
  }
  pop.innerHTML = typeof quotaSubVisionHtml === 'function' ? quotaSubVisionHtml(metaLine) : qsubEsc(metaLine);
  btn.onclick = e => {
    e.stopPropagation();
    document.getElementById('qsub-float-tip')?.classList.remove('open');
    if (pop.matches(':popover-open')) { pop.hidePopover(); btn.setAttribute('aria-expanded', 'false'); return; }
    const r = btn.getBoundingClientRect();
    pop.style.top = `${Math.min(window.innerHeight - 160, r.bottom + 8)}px`;
    pop.style.left = `${Math.max(8, Math.min(window.innerWidth - 402, r.left))}px`;
    pop.showPopover();
    btn.setAttribute('aria-expanded', 'true');
    qsubLog('vision_open', 'subscriptions_info', 'subscriptions');
  };
  pop.ontoggle = () => btn.setAttribute('aria-expanded', String(pop.matches(':popover-open')));
}

function renderSubscriptionsTab(host, data) {
  const sc = (data && data.sanity_check) || {};
  const tl = sc.timeline;
  const bill = sc.billing || {};
  if (!tl) {
    host.innerHTML = '<div class="qsub-root"><div class="qsub-top"><h1>Subscriptions &amp; 1% Value</h1></div><p class="quota-api-notice">Loading subscription timeline…</p></div>';
    return;
  }
  const openFolds = new Set([...host.querySelectorAll('details[data-fold][open]')].map(det => det.dataset.fold));
  const disc = tl.discrepancies || [];
  const metaLine = `As of ${tl.as_of || ''} · Weekly auto-updated · Epoch-bounded & outlier-filtered`;
  host.innerHTML = `<div class="qsub-root">
    <div class="qsub-top">
      <div class="qsub-top-l">
        <h1>Subscriptions &amp; 1% Value</h1>
        <button type="button" class="qsub-info-btn" data-qsub-vision aria-label="Original vision &amp; methodology" aria-expanded="false" data-tip="Petr's original request &amp; methodology (${qsubEsc(tl.as_of || '')})">i</button>
      </div>
      <div class="qsub-top-r">
        <button type="button" class="qsub-btn accent" data-qsub-open-modal data-tip="Open side-by-side 1% vs Plan $ and Rippling comparison">Quick compare</button>
      </div>
    </div>
    ${qsubKpiHtml(tl.summary || {}, bill)}
    ${qsubDiscrepanciesHtml(disc)}
    ${qsubSwimlanesHtml(tl.accounts || [], bill.cutoff_date, tl.as_of)}
    <section class="qsub-folds" aria-label="Detailed breakdowns">
      ${qsubWeeklyFoldHtml(tl.weekly || [], tl.summary || {})}
      ${qsubCalibrationFoldHtml(tl.accounts || [], tl.outliers || [])}
      ${qsubSharedFoldHtml(tl.shared_splits || [])}
      ${qsubBillingFoldHtml(bill)}
      <details class="qsub-fold" data-fold="event-log"><summary data-tip="Recent live dashboard UI &amp; check events">Event log<span class="qsub-fold-meta">live UI events</span></summary><div class="qsub-fold-body qsub-log-box"></div></details>
    </section>
  </div>`;
  qsubEnsureTooltip(host);
  qsubBindVision(host, metaLine);
  host.querySelector('[data-qsub-open-modal]')?.addEventListener('click', () => {
    qsubLog('qsub_open_modal', 'subscriptions', `alerts=${disc.length}`);
    if (typeof quotaOpenSanityModal === 'function') quotaOpenSanityModal();
  });
  host.querySelectorAll('[data-qsub-edit]').forEach(btn => {
    btn.onclick = () => {
      const d = disc[Number(btn.dataset.qsubEdit)];
      if (d && typeof quotaEditRowCost === 'function') quotaEditRowCost(d, null);
    };
  });
  host.querySelectorAll('[data-qsub-plot]').forEach(btn => {
    btn.onclick = () => {
      const d = disc[Number(btn.dataset.qsubPlot)];
      if (d) qsubJumpToPlot(d.provider, d.account);
    };
  });
  host.querySelectorAll('[data-edit-bill]').forEach(btn => {
    btn.onclick = () => {
      const r = (bill.rows || [])[Number(btn.dataset.editBill)];
      if (r && typeof quotaEditRowCost === 'function') quotaEditRowCost(r, null);
    };
  });
  host.querySelectorAll('details[data-fold]').forEach(det => {
    const loadEvents = () => {
      if (det.dataset.fold === 'event-log' && det.open && typeof quotaLoadUiLog === 'function') {
        quotaLoadUiLog(det.querySelector('.qsub-log-box'));
      }
    };
    let wasOpen = det.open = openFolds.has(det.dataset.fold);
    if (wasOpen) loadEvents();
    det.addEventListener('toggle', () => {
      if (det.open === wasOpen) return;
      wasOpen = det.open;
      qsubLog('qsub_fold_toggle', det.dataset.fold || '', det.open ? 'open' : 'close');
      loadEvents();
    });
  });
}
