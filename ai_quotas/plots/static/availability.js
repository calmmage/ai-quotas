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
    accounts.push({name: quotaSmallName(p), vendor: p.vendor || '', big, bars, provider: p.provider});
  }
  return accounts;
}

function availabilityTipText(bar, account) {
  const percent = bar.pct === null ? '—' : Math.round(bar.pct) + '%';
  const amount = bar.tokens === null ? 'Token estimate unavailable' : Math.round(bar.tokens).toLocaleString() + ' est. tokens left';
  const reading = bar.pct === null ? 'No current reading' : percent + ' left';
  return [account.name, bar.name, reading, amount, 'Click to jump'].filter(Boolean).join(' · ');
}

function availabilityBar(bar, account, max, mini) {
  const value = bar.tokens === null ? '—' : availabilityNumber.format(bar.tokens);
  const percent = bar.pct === null ? '—' : Math.round(bar.pct) + '%';
  const height = max && bar.tokens !== null ? 100 * bar.tokens / max : 0;
  const tip = availabilityTipText(bar, account);
  const color = bar.name === 'Fable' ? '#c6a05d' : availabilityColors[account.provider] || '#888';
  return '<span class="availability-bar" data-tip="' + quotaEscape(tip) + '" aria-label="' + quotaEscape(tip) +
    '" style="--ink:' + color + ';--fill:' + height + '%"><i></i><span>' +
    (bar.name ? '<small>' + bar.name + '</small>' : '') + '<strong>' + (mini ? percent : value) +
    '</strong><em>' + (mini ? value : percent) + '</em></span></span>';
}

function availabilityGroup(accounts, mini) {
  if (!accounts.length) return '';
  const peak = Math.max(0, ...accounts.flatMap(a => a.bars.map(b => b.tokens || 0)));
  return '<div class="' + (mini ? 'availability-mini' : 'availability-grid') + '">' +
    accounts.map(a => {
      const tip = a.bars.map(b => availabilityTipText(b, a)).join(' | ');
      const ink = availabilityColors[a.provider] || '#888';
      return '<div class="availability-account"><button type="button" class="availability-well" style="--card-ink:' + ink +
        '" data-account="' + quotaEscape(a.name) + '" data-vendor="' + quotaEscape(a.vendor) + '" data-provider="' + quotaEscape(a.provider) + '" data-small="' + (a.big ? '0' : '1') +
        '" data-tip="' + quotaEscape(tip) + '" aria-label="' + quotaEscape(tip) + '">' +
        a.bars.map(b => availabilityBar(b, a, peak, mini)).join('') + '</button><div class="availability-name">' +
        quotaEscape(a.name) + '</div></div>';
    }).join('') + '</div>';
}

function availabilityTipEl() {
  let tip = document.getElementById('availability-tip');
  if (!tip) {
    tip = document.createElement('div');
    tip.id = 'availability-tip';
    tip.className = 'availability-tip';
    tip.setAttribute('role', 'tooltip');
    document.body.appendChild(tip);
  }
  return tip;
}

function wireAvailabilityInteractions(section) {
  if (section._availabilityWired) return;
  section._availabilityWired = true;
  let hideTimer;
  const showTip = el => {
    const text = el?.getAttribute('data-tip');
    if (!text) return;
    clearTimeout(hideTimer);
    const tip = availabilityTipEl();
    tip.textContent = text;
    tip.classList.add('open');
    const r = el.getBoundingClientRect();
    const tw = tip.offsetWidth || 220;
    const th = tip.offsetHeight || 28;
    const left = Math.max(8 + tw / 2, Math.min(window.innerWidth - 8 - tw / 2, r.left + r.width / 2));
    const above = r.top - th - 8 >= 8;
    tip.style.left = left + 'px';
    tip.style.top = (above ? r.top - th - 8 : r.bottom + 8) + 'px';
    tip.dataset.side = above ? 'top' : 'bottom';
  };
  const hideTip = () => {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      const tip = document.getElementById('availability-tip');
      if (tip) tip.classList.remove('open');
    }, 50);
  };
  section.addEventListener('pointerover', e => {
    if (e.pointerType !== 'mouse') return;
    const bar = e.target.closest?.('.availability-bar, .availability-well');
    if (bar && section.contains(bar)) showTip(bar);
  });
  section.addEventListener('pointerout', e => {
    if (e.pointerType !== 'mouse') return;
    const related = e.relatedTarget;
    if (!related || !section.contains(related) || !related.closest?.('.availability-bar, .availability-well')) hideTip();
  });
  section.addEventListener('focusin', e => {
    const well = e.target.closest?.('.availability-well');
    if (well) showTip(well);
  });
  section.addEventListener('focusout', hideTip);
  section.addEventListener('click', e => {
    const well = e.target.closest?.('.availability-well');
    if (!well) return;
    const vendor = well.dataset.vendor || '';
    const isSmall = well.dataset.small === '1';
    const panels = [...document.querySelectorAll('#grid > .panel:not(.availability-panel)')];
    let target = panels.find(p => p.dataset.vendor === vendor);
    if (!target && isSmall) target = panels.find(p => p.dataset.vendor === 'Small plans');
    if (!target && well.dataset.provider) target = panels.find(p => p.dataset.stacked === well.dataset.provider);
    if (target) {
      target.scrollIntoView({behavior: 'smooth', block: 'center'});
      target.classList.remove('availability-jump-glow');
      void target.offsetWidth;
      target.classList.add('availability-jump-glow');
      setTimeout(() => target.classList.remove('availability-jump-glow'), 1800);
    }
    if (typeof quotaLogEvent === 'function') {
      quotaLogEvent('availability_click', well.dataset.account || vendor, target ? (target.dataset.vendor || 'panel') : 'not-found');
    }
  });
}

function renderAvailability(grid, panels) {
  const accounts = availabilityAccounts(panels, Date.now() / 1000);
  let section = grid.querySelector('.availability-panel');
  if (!accounts.length) { section?.remove(); return; }
  if (!section) {
    section = document.createElement('section');
    section.className = 'panel availability-panel';
    section.dataset.vendor = AVAILABILITY_VENDOR;
    section.innerHTML =
      '<div class="phead"><h2>Weekly availability' +
      '<button type="button" class="quota-tip-trigger" aria-label="Information for Weekly availability" title="Bar scale &amp; original request" aria-expanded="false" popovertarget="availability-info">' +
      '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.7" fill="none" stroke="currentColor" stroke-width="1.35"/><circle cx="8" cy="4.9" r=".9" fill="currentColor"/><path d="M8 7.3v4.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg></button>' +
      '<div popover="auto" class="quota-popover quota-info" id="availability-info" role="region" aria-label="Weekly availability information">' +
      '<p><strong>Bar height</strong> = estimated tokens left · <strong>%</strong> = weekly quota · <strong>&gt;$40/mo</strong> = big squares (Claude split Opus | Fable).</p>' +
      '<p class="availability-quote">“Just a square grid of remaining availablitity on all BIG accounts (and one simple mini-barplot for the small ones) · For fable &amp; opus split have both as half · bar height = remaining quota, in abs values + % digit” — Petr, 8 Dec 2026 (Codex 01a25391)</p>' +
      '</div></h2></div><div class="availability-body"><div class="availability-inner"></div></div>';
    grid.prepend(section);
    if (typeof bindQuotaPopovers === 'function') bindQuotaPopovers(section.querySelector('.phead'));
    wireAvailabilityInteractions(section);
  }
  const big = accounts.filter(a => a.big), small = accounts.filter(a => !a.big);
  const html = availabilityGroup(big, false) + (small.length ? '<h3>Small accounts</h3>' + availabilityGroup(small, true) : '');
  if (section._html !== html) {
    section.querySelector('.availability-inner').innerHTML = html;
    section._html = html;
  }
}
