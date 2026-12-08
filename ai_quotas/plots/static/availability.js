// Current weekly readings are independent of the history range and stack controls.
const AVAILABILITY_VENDOR = 'Weekly availability';
const availabilityNumber = new Intl.NumberFormat('en', {notation: 'compact', maximumSignificantDigits: 3});
const availabilityColors = {claude: '#c38d58', codex: '#568fc6', agy: '#9c78b8', grok: '#6f9e79', muse: '#728bc7'};

function availabilityReading(series, now) {
  const time = series?.t.at(-1);
  const value = series?.y.at(-1);
  const current = Number.isFinite(time) && now - time <= 6 * 3600 &&
    (!series.resets_at || series.resets_at > now) && Number.isFinite(value);
  const pct = current ? Math.max(0, Math.min(100, value)) : null;
  const rate = series?.tokens_per_pct;
  const tokens = pct === 0 ? 0 : pct !== null && Number.isFinite(rate) && rate > 0 ? pct * rate : null;
  return {pct, tokens};
}

function availabilityAccounts(panels, now) {
  const accounts = [];
  for (const p of panels) {
    if (!p.configured || p.google_ai_billing?.cancelled) continue;
    const week = p.provider === 'agy' ? 'week_gemini_pro' : 'week';
    const pool = key => p.series.find(s => s.window === key && !s.observed_cap);
    const main = pool(week);
    const big = quotaScalePlan(p).usd > QUOTA_SMALL_MAX_USD;
    const split = p.provider === 'claude' && (pool('week_fable') || p.subscription?.fable_included);
    const bars = [{name: split ? 'Opus' : '', ...availabilityReading(main, now)}];
    if (split) bars.push({name: 'Fable', ...availabilityReading(pool('week_fable'), now)});
    accounts.push({name: quotaSmallName(p), big, bars, provider: p.provider});
  }
  return accounts;
}

function availabilityBar(bar, account, max, mini) {
  const value = bar.tokens === null ? '—' : availabilityNumber.format(bar.tokens);
  const percent = bar.pct === null ? '—' : Math.round(bar.pct) + '%';
  const height = max && bar.tokens !== null ? 100 * bar.tokens / max : 0;
  const amount = bar.tokens === null ? 'Token estimate unavailable' : Math.round(bar.tokens).toLocaleString() + ' estimated tokens left';
  const reading = bar.pct === null ? 'No current reading' : percent + ' left';
  const title = [account.name, bar.name, reading, amount].filter(Boolean).join(' · ');
  const color = bar.name === 'Fable' ? '#c6a05d' : availabilityColors[account.provider] || '#888';
  return '<div class="availability-bar" title="' + quotaEscape(title) + '" aria-label="' + quotaEscape(title) +
    '" style="--ink:' + color + ';--fill:' + height + '%"><i></i><div>' +
    (bar.name ? '<small>' + bar.name + '</small>' : '') + '<strong>' + (mini ? percent : value) +
    '</strong><span>' + (mini ? value : percent) + '</span></div></div>';
}

function availabilityGroup(accounts, mini) {
  if (!accounts.length) return '';
  const peak = Math.max(0, ...accounts.flatMap(a => a.bars.map(b => b.tokens || 0)));
  return '<div class="' + (mini ? 'availability-mini' : 'availability-grid') + '">' +
    accounts.map(a => '<div class="availability-account"><div class="availability-well">' +
      a.bars.map(b => availabilityBar(b, a, peak, mini)).join('') + '</div><div class="availability-name">' +
      quotaEscape(a.name) + '</div></div>').join('') + '</div>';
}

function renderAvailability(grid, panels) {
  const accounts = availabilityAccounts(panels, Date.now() / 1000);
  let section = grid.querySelector('.availability-panel');
  if (!accounts.length) { section?.remove(); return; }
  if (!section) {
    section = document.createElement('section');
    section.className = 'panel availability-panel';
    section.dataset.vendor = AVAILABILITY_VENDOR;
    section.innerHTML = '<div class="phead"><h2>Weekly availability</h2><div class="sub">Estimated tokens left · % of weekly quota</div></div><div class="availability-body"></div>';
    grid.prepend(section);
  }
  const big = accounts.filter(a => a.big), small = accounts.filter(a => !a.big);
  const html = availabilityGroup(big, false) + (small.length ? '<h3>Small accounts</h3>' + availabilityGroup(small, true) : '');
  if (section._html !== html) {
    section.querySelector('.availability-body').innerHTML = html;
    section._html = html;
  }
}
