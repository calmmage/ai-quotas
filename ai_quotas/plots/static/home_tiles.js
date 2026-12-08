// Top row: one line of stats per widget; a click expands it to the full card,
// Open shows the full details. Petr, 8 Dec 2026: «Make the top row take up
// slightly less space. Actually, make the reports show extremely simplified
// stats. Make it minimalistic. Click to expand the widget to current state.
// Open for full details page.» Needs navigation.js.
const QUOTA_HOME_OPEN_KEY = 'quota-home-expanded';
const quotaHomeExpanded = (() => {
  try {
    const saved = JSON.parse(quotaLayoutRead(QUOTA_HOME_OPEN_KEY) || '[]');
    return new Set(Array.isArray(saved) ? saved : []);
  } catch (_) { return new Set(); }
})();

function quotaHomeCount(n) {
  return n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(n);
}
const QUOTA_HOME_ARROW_SVG = '<svg class="qhw-arrow" width="10" height="10" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 8.5 8.5 3.5M4.5 3.5h4v4"/></svg>';
function quotaHomeLine(label, valueHtml, note) {
  return '<span class="qhw-mini-label">' + label + '</span><strong class="qhw-mini-value">' + valueHtml + '</strong>' +
    (note ? '<span class="qhw-mini-meta" title="' + quotaApiEscape(note) + '">' + quotaApiEscape(note) + '</span>' : '') +
    '<button type="button" class="qhw-open" data-home-open title="Open full details">Open' + QUOTA_HOME_ARROW_SVG + '</button>';
}
function quotaHomeNextExpiry(m) {
  const times = m.items.map(a => a.verifiedBalance?.next_expiry_at || a.verifiedBalance?.expires_at
    || (quotaGrantActive(a.grant) && a.grant.expires_at)).filter(Boolean).map(Date.parse).filter(t => t > Date.now());
  return times.length ? 'next exp ' + quotaApiShortDate(Math.min(...times)) : '';
}
// Bars: how many services were used each day. Units differ per service, a count does not.
function quotaHomeActivity() {
  const readings = quotaNavData?.service_usage || {};
  const end = Date.parse(new Date().toISOString().slice(0, 10) + 'T00:00:00Z');
  const dates = Array.from({length: 30}, (_, i) => new Date(end - (29 - i) * 86400000).toISOString().slice(0, 10));
  const days = buildActivityRows(readings, dates).rows.map(r => (r.data || readings[r.key] || {}).activity || {});
  const perDay = dates.map(d => days.filter(a => a[d] > 0).length);
  const peak = Math.max(1, ...perDay);
  const bars = perDay.map(n => '<i' + (n ? ' style="height:' + Math.round(25 + 75 * n / peak) + '%"' : ' class="none"') + '></i>').join('');
  const used = days.filter(a => dates.some(d => a[d] > 0)).length;
  return {bars, note: used + '/' + days.length + ' services'};
}
function quotaHomeMini(key) {
  if (key === 'credits') {
    const m = quotaCreditsModel();
    return quotaHomeLine('API credits', quotaApiEscape(m.orgCount ? quotaApiMoney(m.orgBalanceUsd) : '—'), quotaHomeNextExpiry(m));
  }
  if (key === 'usage') {
    const g = quotaGatewayModel();
    return quotaHomeLine('API usage 90d', quotaApiEscape(g.totalReqs90 ? quotaHomeCount(g.totalReqs90) + ' reqs' : '—'),
      g.totalCost90 > 0 ? quotaApiUsd(g.totalCost90) : '');
  }
  const a = quotaHomeActivity();
  return quotaHomeLine('Activity 30d', '<span class="qhw-spark" title="Services used per day, last 30 days">' + a.bars + '</span>', a.note);
}
function quotaHomeMiniRender(wrap) {
  wrap.querySelectorAll('[data-home-card]').forEach(card => {
    card.querySelector('.qhw-mini').innerHTML = quotaHomeMini(card.dataset.homeCard);
  });
}

function quotaHomeApply(card) {
  const open = quotaHomeExpanded.has(card.dataset.homeCard);
  card.classList.toggle('expanded', open);
  card.setAttribute('aria-expanded', String(open));
  card.querySelector('.qhw-mini').hidden = open;
  card.querySelector('.qhw-full').hidden = !open;
}
function quotaHomeToggle(card) {
  const key = card.dataset.homeCard;
  if (!quotaHomeExpanded.delete(key)) quotaHomeExpanded.add(key);
  quotaLayoutSave(QUOTA_HOME_OPEN_KEY, JSON.stringify([...quotaHomeExpanded]));
  quotaHomeApply(card);
  if (typeof quotaLogEvent === 'function') {
    quotaLogEvent('home_tile_toggle', key, quotaHomeExpanded.has(key) ? 'expanded' : 'collapsed');
  }
}
function quotaHomeClick(card, e) {
  if (e.target.closest('[data-home-open],.qhw-expand')) {
    e.stopPropagation();
    if (typeof quotaLogEvent === 'function') quotaLogEvent('home_tile_open', card.dataset.homeCard, 'modal');
    openHomeWidgetModal(card.dataset.homeCard);
  } else if (!e.target.closest('a,button,input,select')) {
    quotaHomeToggle(card);
  }
}
function quotaHomeCard(key, label) {
  const card = document.createElement('article');
  card.className = 'quota-home-card' + (key === 'activity' ? ' quota-home-activity' : '');
  card.dataset.homeCard = key;
  card.tabIndex = 0;
  card.setAttribute('role', 'button');
  card.setAttribute('aria-label', label + ': click to expand, Open for full details');
  card.title = 'Click to expand or fold · Open for full details';
  card.innerHTML = '<div class="qhw-mini"></div><div class="qhw-full" data-home-widget="' + key + '"></div>';
  card.onclick = e => quotaHomeClick(card, e);
  card.onkeydown = e => {
    if ((e.key === 'Enter' || e.key === ' ') && e.target === card) { e.preventDefault(); quotaHomeToggle(card); }
  };
  quotaHomeApply(card);
  return card;
}
