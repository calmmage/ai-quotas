// Subscription 1% token-capacity sanity checks, Rippling audit modal, vision popover & UI event log.
let quotaSanityData = null;
let quotaSanityTab = 'proportions';

const QUOTA_WARN_SVG = '<svg class="qsi-icon" width="12" height="12" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.5 14.8 13.5H1.2L8 1.5zm0 4.2a.85.85 0 0 0-.85.85v2.9a.85.85 0 0 0 1.7 0v-2.9A.85.85 0 0 0 8 5.7zm0 6.3a.95.95 0 1 0 0-1.9.95.95 0 0 0 0 1.9z"/></svg>';
const QUOTA_VISION_QUOTES = [
  { who: 'Petr · 7 Dec 2026 (agy 78d674b0)', text: '1) Can we count not only what % of usage but also absolute token values or something? Not sure which model though..' },
  { who: 'Petr · 7 Dec 2026 (agy 78d674b0)', text: '2) Use those numbers to sanity-check subscription cost — detect any discrepency when 1% of one subscription and 1% of another subscription doesn\'t match up against the configured $ value proportions?' },
  { who: 'Petr · 7 Dec 2026 (agy 78d674b0)', text: '3) Display that info somehow - alerts, if present.' },
  { who: 'Petr · 7 Dec 2026 (agy 78d674b0)', text: '4) Separately, sanity-check against actual invoices / claims we\'re submitting to rippling for reimbursement' },
  { who: 'Petr · 8 Dec 2026 (claude 1bc4228b)', text: '1) Let\'s bundle together \'small\' unimportant subscriptions so that they stop taking the space. All 20$ +- subs should be stacked on ONE plot. And make it so that they take 100% height together (cancel $/based scaling for them)' },
  { who: 'Petr · 8 Dec 2026 (claude 1bc4228b)', text: '2) Make the top row take up slightly less space. Actually, make the reports show extremely simplified stats. Make it minimalistic. Click to expand the widget to current state. Open for full details page.' },
  { who: 'Petr · 8 Dec 2026 (agy 78d674b0)', text: 'For the anti-gravity Claude and ChatGPT subscription, please exclude them from scans and from like stats and from AI quotas page, etc.' },
];

const QSUB_VISION_QUOTES = [
  { who: 'Petr · 7 Dec 2026 (agy 78d674b0)', text: 'have like temporal dimension to it. Basically, when was each? Basically, when I had which subscription?' },
  { who: 'Petr · 7 Dec 2026 (agy 78d674b0)', text: 'are you sure like there is no outliers that we should have filtered out that broke the statistics?' },
  { who: 'Petr · 7 Dec 2026 (agy 78d674b0)', text: 'the reason the shared spend is not matching up with the subscription cost, is because other accounts are using that too. So for shared, you can expect to not have a match. ... same logic for Codex shared. ... Except Grok, I think Grok I also configured just for somebody.' },
  { who: 'Petr · 7 Dec 2026 (agy 78d674b0)', text: 'Now make a dashboard with all this data, make it update weekly and send the summary. Have some. Most prominent discrepancies in the alerts surfaced, excluding the ones that I just corrected, explained, and propose what we do.' },
];

function quotaSubVisionHtml(metaLine) {
  const items = QSUB_VISION_QUOTES.map(q =>
    `<li><strong>${quotaSanityEsc(q.who)}</strong><span>${quotaSanityEsc(q.text)}</span></li>`
  ).join('');
  return `<div class="qsv-title">Original vision · Petr's words</div><ul class="qsv-quotes">${items}</ul>
    <ul class="qsv-method">
      ${metaLine ? `<li><strong>Status</strong> · ${quotaSanityEsc(metaLine)}</li>` : ''}
      <li><strong>Outliers</strong> · Two-stage filter drops unsynced holes (&lt;50k tok/1%) and &lt;0.2× / &gt;4× rate spikes.</li>
      <li><strong>Shared</strong> · Claude shared, Codex shared &amp; Grok main are split separately, excluded from solo mismatch alerts.</li>
    </ul>`;
}

function quotaHasLiveApi() {
  if (typeof location === 'undefined') return false;
  if (/^(127\.0\.0\.1|localhost|quotas|home|simple)$/i.test(location.hostname)) return true;
  return !!(quotaSanityData && quotaSanityData.settings_url);
}

function quotaLogEvent(event, target, detail, ok = true) {
  if (typeof fetch !== 'function' || !quotaHasLiveApi()) return;
  if (!/^https?:$/.test(location.protocol)) return;
  try {
    const url = new URL('../api/ui-event', location.href);
    fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ event: String(event || ''), target: String(target || ''), detail: String(detail || ''), ok: !!ok }),
      keepalive: true,
    }).catch(() => {});
  } catch (_) {}
}

function quotaFmtFlagship(n, unit) {
  if (!Number.isFinite(n) || !(n > 0)) return '';
  const u = unit || 'tok';
  if (n >= 1e6) return `~${(n / 1e6).toFixed(2)}M ${u}`;
  if (n >= 1e3) return `~${(n / 1e3).toFixed(0)}k ${u}`;
  return `~${Math.round(n)} ${u}`;
}

function quotaFmtRawTok(n) {
  if (!Number.isFinite(n) || !(n > 0)) return '—';
  if (n >= 1e9) return `${(n / 1e9).toFixed(2)}B`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(0)}k`;
  return String(Math.round(n));
}

function quotaHoverTokenText(s, y) {
  if (!s || y == null || !(y > 0)) return '';
  if (Number.isFinite(s.flagship_tokens_per_pct) && s.flagship_tokens_per_pct > 0) {
    const tok = quotaFmtFlagship(y * s.flagship_tokens_per_pct, s.flagship_unit);
    if (Number.isFinite(s.api_usd_per_pct) && s.api_usd_per_pct > 0) {
      const apiUsd = y * s.api_usd_per_pct;
      if (apiUsd >= 0.05) {
        const usdTxt = apiUsd >= 10 ? `$${apiUsd.toFixed(0)}` : `$${apiUsd.toFixed(2)}`;
        return `${tok} (~${usdTxt} API-eq)`;
      }
    }
    return tok;
  }
  if (Number.isFinite(s.tokens_per_pct) && s.tokens_per_pct > 0) {
    return typeof fmtTok === 'function' ? fmtTok(y * s.tokens_per_pct) : `${quotaFmtRawTok(y * s.tokens_per_pct)} tok`;
  }
  return '';
}

function quotaCalibrationLine(cal) {
  if (!cal || !Number.isFinite(cal.flagship_tokens_per_pct)) return '';
  const tok = quotaFmtFlagship(cal.flagship_tokens_per_pct, cal.flagship_unit);
  const api = Number.isFinite(cal.api_usd_per_pct) ? `$${cal.api_usd_per_pct.toFixed(2)} API-eq` : '';
  const cache = Number.isFinite(cal.cache_share) ? `${Math.round(cal.cache_share * 100)}% cache` : '';
  const burn = Number.isFinite(cal.burn_pct_sampled) ? `${Math.round(cal.burn_pct_sampled)}% burn` : '';
  const meta = [api, cache, burn].filter(Boolean).join(' · ');
  return `1% ≈ ${tok}${meta ? ` (${meta})` : ''}`;
}

function quotaSanityEsc(v) {
  return typeof quotaEscape === 'function' ? quotaEscape(String(v ?? ''))
    : String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function quotaSanityFindPanel(provider, account, vendor) {
  const panels = (quotaSanityData && quotaSanityData.panels) || [];
  if (vendor) {
    const exact = panels.find(p => p.vendor === vendor);
    if (exact) return exact;
  }
  const acct = account ? String(account).toLowerCase() : null;
  return panels.find(p => {
    const pProv = String(p.provider || (p.subscription && p.subscription.provider) || '').toLowerCase();
    const pAcct = String((p.source && p.source.account) || p.account || '').toLowerCase() || null;
    return pProv === String(provider || '').toLowerCase() && (!acct || pAcct === acct);
  }) || null;
}

function quotaEditRowCost(r, dialog) {
  if (!r) return;
  quotaLogEvent('sanity_edit_cost', `${r.provider}:${r.account_label || r.account || ''}`, r.title || '');
  if (r.provider === 'agy' && r.account && typeof openGoogleBilling === 'function') {
    if (dialog) dialog.close();
    openGoogleBilling(r.account);
    return;
  }
  const panel = quotaSanityFindPanel(r.provider, r.account, r.vendor);
  if (panel && typeof openSubscriptionSettings === 'function') {
    if (dialog) dialog.close();
    openSubscriptionSettings(panel);
  }
}

function quotaVisionHtml() {
  const items = QUOTA_VISION_QUOTES.map(q =>
    `<li><strong>${quotaSanityEsc(q.who)}</strong><span>${quotaSanityEsc(q.text)}</span></li>`
  ).join('');
  return `<div class="qsv-title">Original vision · Petr's words</div><ul class="qsv-quotes">${items}</ul>
    <ul class="qsv-method">
      <li><strong>1% calibration</strong> · 30d same-plan burn normalized to API list-$ &amp; flagship-eq tokens.</li>
      <li><strong>Alerts</strong> · fire when 1% diverges from $/mo (&lt;0.65× or &gt;1.50×) or configured price differs from invoices/Rippling.</li>
    </ul>`;
}

function quotaBindHeaderVision() {
  const info = document.querySelector('header .title-block .info');
  if (!info || info.dataset.visionBound) return;
  info.dataset.visionBound = '1';
  info.setAttribute('role', 'button');
  info.setAttribute('aria-label', 'Page vision & methodology');
  let pop = document.getElementById('quota-vision-popover');
  if (!pop) {
    pop = document.createElement('div');
    pop.id = 'quota-vision-popover';
    pop.className = 'quota-vision-pop';
    pop.setAttribute('popover', 'auto');
    pop.innerHTML = quotaVisionHtml();
    document.body.append(pop);
  }
  const show = () => {
    const r = info.getBoundingClientRect();
    pop.style.top = `${Math.min(window.innerHeight - 160, r.bottom + 8)}px`;
    pop.style.left = `${Math.max(8, Math.min(window.innerWidth - 376, r.left))}px`;
    if (!pop.matches(':popover-open')) pop.showPopover();
    quotaLogEvent('vision_open', 'header_info', 'main');
  };
  info.addEventListener('click', e => {
    e.stopPropagation();
    if (pop.matches(':popover-open')) pop.hidePopover(); else show();
  });
  info.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); show(); } });
}

function quotaSanityEnsureChrome() {
  if (typeof document === 'undefined') return { pill: null, preview: null };
  quotaBindHeaderVision();
  const oldBanner = document.getElementById('quota-sanity-banner');
  if (oldBanner) oldBanner.remove();
  const titleBlock = document.querySelector('header .title-block');
  let wrap = document.getElementById('quota-sanity-wrap');
  let pill = document.getElementById('quota-sanity-pill');
  let preview = document.getElementById('quota-sanity-preview');
  if (!wrap && titleBlock) {
    wrap = document.createElement('span');
    wrap.id = 'quota-sanity-wrap';
    wrap.className = 'quota-sanity-wrap';
    wrap.hidden = true;
    pill = document.createElement('button');
    pill.id = 'quota-sanity-pill';
    pill.type = 'button';
    pill.className = 'quota-sanity-pill';
    pill.onclick = () => quotaOpenSanityModal();
    preview = document.createElement('div');
    preview.id = 'quota-sanity-preview';
    preview.className = 'quota-sanity-preview';
    preview.setAttribute('role', 'tooltip');
    wrap.append(pill, preview);
    titleBlock.append(wrap);
  }
  return { wrap, pill, preview };
}

function quotaShortAlert(a) {
  const t = String(a.title || '');
  const m = t.match(/^([^:]+):\s*(.+)$/);
  return m ? { head: m[1], body: m[2] } : { head: t, body: '' };
}

function quotaSanityUpdate(data) {
  quotaSanityData = data;
  const { wrap, pill, preview } = quotaSanityEnsureChrome();
  const sc = (data && data.sanity_check) || {};
  const alerts = Array.isArray(sc.alerts) ? sc.alerts : [];
  if (wrap) wrap.hidden = !alerts.length;
  if (!pill || !alerts.length) return;
  pill.innerHTML = `${QUOTA_WARN_SVG}<span>${alerts.length} ${alerts.length === 1 ? 'alert' : 'alerts'}</span>`;
  pill.title = `${alerts.length} subscription cost & Rippling billing alerts — click to compare`;
  if (preview) {
    const top = alerts.slice(0, 3).map(a => {
      const s = quotaShortAlert(a);
      return `<li><strong>${quotaSanityEsc(s.head)}</strong> ${quotaSanityEsc(s.body)}</li>`;
    }).join('');
    const rest = alerts.length > 3 ? `<div class="qsp-foot">+${alerts.length - 3} more · click to compare or open Subscriptions</div>`
      : '<div class="qsp-foot">Click to compare &amp; proposed actions</div>';
    preview.innerHTML = `<ul>${top}</ul>${rest}`;
  }
}

function quotaSanityStatusTag(status, note) {
  const map = {
    ok: ['OK', 'ok'],
    ok_vat: ['OK · VAT', 'info'],
    shared: ['Shared', 'info'],
    high_yield: ['High yield', 'ok'],
    employer_paid: ['Employer', 'info'],
    cancelling: ['Cancelling', 'info'],
    cancelled: ['Cancelled', 'muted'],
    mismatch: ['Mismatch', 'warn'],
    missing: ['Unpriced', 'warn'],
    unpriced: ['Unpriced', 'warn'],
    yield_outlier: ['Low yield', 'warn'],
    unverified: ['Unverified', 'warn'],
    uncalibrated: ['No data', 'muted'],
    unknown: ['Unknown', 'muted'],
  };
  const [label, cls] = map[status] || [status || '—', 'muted'];
  return `<span class="qsd-tag ${cls}" title="${quotaSanityEsc(note || label)}">${quotaSanityEsc(label)}</span>`;
}

function quotaSanityRipplingTag(status) {
  const map = {
    paid: ['Paid', 'ok'],
    approved: ['Approved', 'ok'],
    pending_approval: ['Pending', 'info'],
    submitted: ['Submitted', 'info'],
    excluded_post_cutoff: ['Post-cutoff', 'muted'],
    employer_paid: ['Employer', 'info'],
    not_reimbursable: ['Personal', 'muted'],
    unclaimed: ['Unclaimed', 'warn'],
    unverified: ['Unverified', 'warn'],
    none: ['—', 'muted'],
  };
  const [label, cls] = map[status] || [status || '—', 'muted'];
  return `<span class="qsd-tag ${cls}" title="Rippling: ${quotaSanityEsc(status || 'none')}">${quotaSanityEsc(label)}</span>`;
}

function quotaPropRowHtml(r, i, showEdit) {
  const cal = r.calibration;
  const tok = cal ? quotaFmtFlagship(cal.flagship_tokens_per_pct, cal.flagship_unit) : '—';
  const bd = cal && cal.breakdown
    ? `Raw ~${quotaFmtRawTok(cal.tokens_per_pct)} · ${Math.round((cal.cache_share || 0) * 100)}% cache · ${Math.round(cal.burn_pct_sampled || 0)}% burn · uncached ${quotaFmtRawTok(cal.breakdown.uncached_in)}, cache-w ${quotaFmtRawTok(cal.breakdown.cache_write)}, cache-r ${quotaFmtRawTok(cal.breakdown.cached_in ?? cal.breakdown.cache_read)}, out ${quotaFmtRawTok(cal.breakdown.output)}`
    : 'No 30d burn segments';
  const api1 = cal && Number.isFinite(cal.api_usd_per_pct) ? `$${cal.api_usd_per_pct.toFixed(2)}` : '—';
  const apiTitle = Number.isFinite(r.monthly_api_usd) ? `~$${Math.round(r.monthly_api_usd)}/mo API-eq` : 'No API-$ calibration';
  const yld = Number.isFinite(r.yield_per_usd)
    ? `${r.yield_is_lower_bound ? '≥' : ''}${r.yield_per_usd.toFixed(1)}×` : '—';
  const cfg = Number.isFinite(r.monthly_usd) ? `$${r.monthly_usd.toFixed(0)}` : '—';
  const propTxt = r.shared_usage && Number.isFinite(r.personal_share)
    ? `~${Math.round(r.personal_share * 100)}% you`
    : Number.isFinite(r.proportion_ratio)
      ? `${r.proportion_ratio.toFixed(2)}×`
      : (Number.isFinite(r.implied_monthly_usd) ? `~$${Math.round(r.implied_monthly_usd)}` : '—');
  const propTitle = r.note || (r.capacity_ratio != null ? `${r.capacity_ratio.toFixed(2)}× cap / ${(r.price_ratio || 1).toFixed(2)}× $` : '');
  const editCls = showEdit ? 'qsd-edit' : 'qsd-edit qsd-edit-subtle';
  const editBtn = `<button type="button" class="${editCls}" data-edit-prop="${i}" title="Edit monthly price for ${quotaSanityEsc(r.title)} (${quotaSanityEsc(r.account_label)})">Edit</button>`;
  return `<tr>
    <td class="qsd-sub" data-label="Plan"><strong>${quotaSanityEsc(r.title)}</strong> <span class="qsd-acct">${quotaSanityEsc(r.account_label)}</span></td>
    <td class="num" data-label="Plan $" title="${quotaSanityEsc(r.price_source || '')}"><span class="qsd-val-wrap">${quotaSanityEsc(cfg)} ${editBtn}</span></td>
    <td class="num" data-label="1% Tok" title="${quotaSanityEsc(bd)}">${quotaSanityEsc(tok)}</td>
    <td class="num" data-label="1% API-$" title="${quotaSanityEsc(apiTitle)}">${quotaSanityEsc(api1)}</td>
    <td class="num" data-label="Yield">${quotaSanityEsc(yld)}</td>
    <td class="num" data-label="vs Ref" title="${quotaSanityEsc(propTitle)}">${quotaSanityEsc(propTxt)}</td>
    <td class="qsd-st" data-label="Status">${quotaSanityStatusTag(r.status, r.note)}</td>
  </tr>`;
}

function quotaBillRowHtml(r, i, showEdit) {
  const cfg = Number.isFinite(r.configured_usd) ? `$${r.configured_usd.toFixed(0)}` : '—';
  const paid = r.payer === 'employer' ? 'Employer'
    : r.paid_display || (Number.isFinite(r.expected_monthly_usd) ? `$${r.expected_monthly_usd.toFixed(2)}/mo` : 'No invoice');
  const paidTitle = [r.paid_display, Number.isFinite(r.expected_monthly_usd) ? `~$${r.expected_monthly_usd.toFixed(2)}/mo` : '', r.price_note].filter(Boolean).join(' · ');
  const delta = Number.isFinite(r.delta_pct) && r.delta_pct !== 0 ? ` ${r.delta_pct > 0 ? '+' : ''}${r.delta_pct.toFixed(0)}%` : '';
  const inv = r.latest_invoice;
  const invTxt = inv ? `${inv.date || ''} · ${inv.currency === 'USD' ? '$' : inv.currency + ' '}${Number(inv.net_amount).toFixed(0)}` : '—';
  const editCls = showEdit ? 'qsd-edit' : 'qsd-edit qsd-edit-subtle';
  const editBtn = `<button type="button" class="${editCls}" data-edit-bill="${i}" title="Edit monthly price for ${quotaSanityEsc(r.title)} (${quotaSanityEsc(r.account_label)})">Edit</button>`;
  return `<tr>
    <td class="qsd-sub" data-label="Plan"><strong>${quotaSanityEsc(r.title)}</strong> <span class="qsd-acct">${quotaSanityEsc(r.account_label)}</span></td>
    <td class="num" data-label="Config"><span class="qsd-val-wrap">${quotaSanityEsc(cfg)} ${editBtn}</span></td>
    <td data-label="Paid" title="${quotaSanityEsc(paidTitle)}">${quotaSanityEsc(paid)}</td>
    <td class="qsd-st" data-label="Check">${quotaSanityStatusTag(r.price_status, (r.price_note || '') + delta)}</td>
    <td data-label="Invoice" title="${quotaSanityEsc((inv && inv.note) || '')}">${quotaSanityEsc(invTxt)}</td>
    <td class="qsd-st" data-label="Rippling">${quotaSanityRipplingTag(r.rippling_status)}</td>
  </tr>`;
}

function quotaWrapTable(headHtml, rowsHtml) {
  return `<div class="qsd-scroll"><table><thead><tr>${headHtml}</tr></thead><tbody>${rowsHtml}</tbody></table></div>`;
}

function quotaSanityProportionsHtml(sc) {
  const rows = (sc.proportions && sc.proportions.rows) || [];
  const warnStatuses = new Set(['mismatch', 'unpriced', 'missing', 'yield_outlier']);
  const indexed = rows.map((r, i) => ({ r, i }));
  const flagged = indexed.filter(x => warnStatuses.has(x.r.status));
  const okRows = indexed.filter(x => !warnStatuses.has(x.r.status) && x.r.calibration);
  const uncalRows = indexed.filter(x => !warnStatuses.has(x.r.status) && !x.r.calibration);
  const thead = '<th>Plan</th><th class="num">$/mo</th><th class="num">1% Tok</th><th class="num">1% $</th><th class="num">Yield</th><th class="num">vs Ref</th><th>Status</th>';
  const allAlerts = (sc.proportions && sc.proportions.alerts) || [];
  const subsAlerts = (sc.alerts || []).filter(a => a.tab === 'subscriptions');
  const propBullets = allAlerts.slice(0, 4).map(a => {
    const s = quotaShortAlert(a);
    const act = a.proposed_action ? ` <em>→ ${quotaSanityEsc(a.proposed_action)}</em>` : '';
    return `<li title="${quotaSanityEsc(a.detail)}"><strong>${quotaSanityEsc(s.head)}</strong> · ${quotaSanityEsc(s.body)}${act}</li>`;
  }).join('');
  const subsBullets = subsAlerts.slice(0, 3).map(a => {
    const s = quotaShortAlert(a);
    return `<li title="${quotaSanityEsc(a.detail)}"><strong>${quotaSanityEsc(s.head)}</strong> · ${quotaSanityEsc(s.body)}<button type="button" class="qsd-subs-jump" title="Open Subscriptions tab to review employer-seat actions">Subscriptions →</button></li>`;
  }).join('');
  const bullets = propBullets + subsBullets + (allAlerts.length > 4 ? `<li class="qsd-tree-more">+${allAlerts.length - 4} more in table below</li>` : '');
  return `${bullets ? `<ul class="qsd-tree">${bullets}</ul>` : '<p class="qsd-ok-line">All calibrated subscriptions match their $/mo proportions.</p>'}
    ${flagged.length ? `<div class="qsd-sec-label">Needs attention (${flagged.length})</div>${quotaWrapTable(thead, flagged.map(x => quotaPropRowHtml(x.r, x.i, true)).join(''))}` : ''}
    ${okRows.length ? `<details class="qsd-fold"><summary>Matched · ${okRows.length} plans</summary>${quotaWrapTable(thead, okRows.map(x => quotaPropRowHtml(x.r, x.i, false)).join(''))}</details>` : ''}
    ${uncalRows.length ? `<details class="qsd-fold"><summary>No 30d burn data · ${uncalRows.length} plans</summary>${quotaWrapTable(thead, uncalRows.map(x => quotaPropRowHtml(x.r, x.i, false)).join(''))}</details>` : ''}`;
}

function quotaSanityBillingHtml(sc) {
  const bill = sc.billing || {};
  if (!bill.configured) return '<p class="qsd-ok-line">Billing ledger not configured in ~/.config/ai-quotas/config.toml.</p>';
  const rows = bill.rows || [];
  const warnStatuses = new Set(['mismatch', 'unverified', 'unclaimed', 'missing']);
  const indexed = rows.map((r, i) => ({ r, i }));
  const flagged = indexed.filter(x => warnStatuses.has(x.r.price_status) || warnStatuses.has(x.r.rippling_status));
  const okRows = indexed.filter(x => !flagged.includes(x) && !['cancelled', 'unknown'].includes(x.r.price_status) && (x.r.configured_usd || x.r.payer === 'employer'));
  const restRows = indexed.filter(x => !flagged.includes(x) && !okRows.includes(x));
  const thead = '<th>Plan</th><th class="num">Config</th><th>Paid</th><th>Check</th><th>Invoice</th><th>Rippling</th>';
  const allBillAlerts = bill.alerts || [];
  const bullets = allBillAlerts.slice(0, 5).map(a => {
    const s = quotaShortAlert(a);
    return `<li title="${quotaSanityEsc(a.detail)}"><strong>${quotaSanityEsc(s.head)}</strong> · ${quotaSanityEsc(s.body)}</li>`;
  }).join('') + (allBillAlerts.length > 5 ? `<li class="qsd-tree-more">+${allBillAlerts.length - 5} more in table below</li>` : '');
  const rep = bill.report || {};
  const metaTitle = [bill.as_of && `Ledger ${bill.as_of}`, bill.cutoff_date && `Cutoff ${bill.cutoff_date}`, rep.name && `${rep.name} ($${Number(rep.total_usd || 0).toFixed(0)} · ${rep.item_count || 0} items · ${rep.status || ''})`].filter(Boolean).join(' · ');
  return `${bullets ? `<ul class="qsd-tree" title="${quotaSanityEsc(metaTitle)}">${bullets}</ul>` : '<p class="qsd-ok-line">All configured plans match invoices &amp; Rippling claims.</p>'}
    ${flagged.length ? `<div class="qsd-sec-label">Needs attention (${flagged.length})</div>${quotaWrapTable(thead, flagged.map(x => quotaBillRowHtml(x.r, x.i, true)).join(''))}` : ''}
    ${okRows.length ? `<details class="qsd-fold"><summary>Matched &amp; employer-paid · ${okRows.length} plans</summary>${quotaWrapTable(thead, okRows.map(x => quotaBillRowHtml(x.r, x.i, false)).join(''))}</details>` : ''}
    ${restRows.length ? `<details class="qsd-fold"><summary>Free &amp; cancelled · ${restRows.length} plans</summary>${quotaWrapTable(thead, restRows.map(x => quotaBillRowHtml(x.r, x.i, false)).join(''))}</details>` : ''}`;
}

function quotaLoadUiLog(box) {
  if (!quotaHasLiveApi()) {
    box.innerHTML = '<span class="qsd-log-empty">Live event log is served on the local Mac dashboard (<code>~/.local/share/ai-quotas/ui-events.jsonl</code> &amp; <code>dash.log</code>).</span>';
    return;
  }
  box.textContent = 'Loading recent events…';
  fetch(new URL('../api/ui-events', location.href), { cache: 'no-store' })
    .then(r => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then(d => {
      const evs = (d && d.events) || [];
      box.innerHTML = evs.length
        ? `<ul class="qsd-log-list">${evs.slice(-12).reverse().map(e =>
            `<li class="${e.ok === false ? 'qsd-log-err' : ''}"><code>${quotaSanityEsc(e.ts || '')}</code> <strong>${quotaSanityEsc(e.event || '')}</strong> ${quotaSanityEsc(e.target || '')}${e.detail ? ` · ${quotaSanityEsc(e.detail)}` : ''}</li>`
          ).join('')}</ul>`
        : '<span class="qsd-log-empty">No UI events logged yet on this server.</span>';
    })
    .catch(() => { box.innerHTML = '<span class="qsd-log-empty">Live event log is served on the local Mac dashboard (<code>~/.local/share/ai-quotas/ui-events.jsonl</code> &amp; <code>dash.log</code>).</span>'; });
}

function quotaOpenSanityModal(initialTab) {
  if (typeof document === 'undefined') return;
  if (initialTab === 'subscriptions' && typeof quotaNavigationSelect === 'function') {
    quotaLogEvent('tab_switch', 'subscriptions', 'from_alert');
    quotaNavigationSelect('subscriptions');
    return;
  }
  const sc = (quotaSanityData && quotaSanityData.sanity_check) || {};
  quotaSanityTab = (initialTab === 'proportions' || initialTab === 'billing')
    ? initialTab
    : ((sc.proportions?.alerts || []).length ? 'proportions' : (sc.billing?.alerts || []).length ? 'billing' : 'proportions');
  quotaLogEvent('sanity_modal_open', quotaSanityTab, `alerts=${(sc.alerts || []).length}`);
  document.querySelectorAll('dialog.quota-sanity-dialog').forEach(d => d.remove());
  const dialog = document.createElement('dialog');
  dialog.className = 'quota-sanity-dialog';
  const propCount = (sc.proportions?.alerts || []).length;
  const billCount = (sc.billing?.alerts || []).length;
  const subsCount = (sc.alerts || []).filter(a => a.tab === 'subscriptions').length;
  dialog.innerHTML = `<div class="qsd-head">
      <div class="qsd-head-l"><h2>Cost &amp; Billing Check</h2>
        <button type="button" class="qsd-info-btn" aria-label="Original vision &amp; methodology" aria-expanded="false" title="Petr's original request &amp; calculation method">i</button>
      </div>
      <div class="qsd-head-r">
        <button type="button" class="qsd-timeline-btn" title="Open temporal subscription history, 8-week 1% trends &amp; ${subsCount ? subsCount + ' employer-seat alerts' : 'filtered outliers'}"><span class="qsd-tl-full">Timeline &amp; outliers</span><span class="qsd-tl-short">Timeline</span>${subsCount ? `<span class="qsd-badge">${subsCount}</span>` : ''} →</button>
        <button type="button" class="qsd-close" title="Close dialog (Esc)" aria-label="Close">Close</button>
      </div>
    </div>
    <div class="qsd-vision-panel" hidden>${quotaVisionHtml()}</div>
    <div class="qsd-tabs" role="tablist">
      <button type="button" class="qsd-tab" role="tab" data-tab="proportions" title="Empirical 1% flagship tokens vs configured $/mo" aria-selected="${quotaSanityTab === 'proportions'}">1% vs Plan $${propCount ? `<span class="qsd-badge">${propCount}</span>` : ''}</button>
      <button type="button" class="qsd-tab" role="tab" data-tab="billing" title="Configured $/mo vs invoices and Rippling reimbursement claims" aria-selected="${quotaSanityTab === 'billing'}">Invoices &amp; Rippling${billCount ? `<span class="qsd-badge">${billCount}</span>` : ''}</button>
    </div>
    <div class="qsd-body"></div>
    <details class="qsd-fold qsd-log-fold"><summary title="Recent live dashboard UI &amp; check events">Event log</summary><div class="qsd-log-box"></div></details>`;
  const body = dialog.querySelector('.qsd-body');
  const visionPanel = dialog.querySelector('.qsd-vision-panel');
  const infoBtn = dialog.querySelector('.qsd-info-btn');
  infoBtn.onclick = () => {
    const open = visionPanel.hidden;
    visionPanel.hidden = !open;
    infoBtn.setAttribute('aria-expanded', String(open));
    if (open) quotaLogEvent('vision_open', 'sanity_modal', quotaSanityTab);
  };
  const logFold = dialog.querySelector('.qsd-log-fold');
  logFold.addEventListener('toggle', () => {
    if (logFold.open) quotaLoadUiLog(dialog.querySelector('.qsd-log-box'));
  });
  function paint() {
    dialog.querySelectorAll('.qsd-tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.tab === quotaSanityTab)));
    body.innerHTML = quotaSanityTab === 'billing' ? quotaSanityBillingHtml(sc) : quotaSanityProportionsHtml(sc);
    body.querySelectorAll('[data-edit-prop]').forEach(btn => {
      btn.onclick = () => quotaEditRowCost((sc.proportions?.rows || [])[Number(btn.dataset.editProp)], dialog);
    });
    body.querySelectorAll('[data-edit-bill]').forEach(btn => {
      btn.onclick = () => quotaEditRowCost((sc.billing?.rows || [])[Number(btn.dataset.editBill)], dialog);
    });
    body.querySelectorAll('.qsd-subs-jump').forEach(btn => {
      btn.onclick = () => {
        quotaLogEvent('tab_switch', 'subscriptions', 'from_modal_alert');
        dialog.close();
        if (typeof quotaNavigationSelect === 'function') quotaNavigationSelect('subscriptions');
      };
    });
  }
  dialog.querySelectorAll('.qsd-tab').forEach(btn => {
    btn.onclick = () => {
      quotaSanityTab = btn.dataset.tab;
      quotaLogEvent('sanity_tab_switch', quotaSanityTab, '');
      paint();
    };
  });
  dialog.querySelector('.qsd-timeline-btn')?.addEventListener('click', () => {
    quotaLogEvent('tab_switch', 'subscriptions', 'from_modal');
    dialog.close();
    if (typeof quotaNavigationSelect === 'function') quotaNavigationSelect('subscriptions');
  });
  dialog.querySelector('.qsd-close').onclick = () => dialog.close();
  dialog.addEventListener('click', e => { if (e.target === dialog) dialog.close(); });
  dialog.addEventListener('close', () => dialog.remove());
  document.body.append(dialog);
  paint();
  dialog.showModal();
}
