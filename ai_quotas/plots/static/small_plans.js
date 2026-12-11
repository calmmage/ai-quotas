// Small plans share one chart. Petr, 8 Dec 2026: «All 20$ +- subs should be
// stacked on ONE plot. And make it so that they take 100% height together
// (cancel $/based scaling for them)». Every small account gets an equal band;
// the chart's full height is all of them untouched. Needs stacked.js, scaled.js.
const QUOTA_SMALL_MAX_USD = 40;  // Pro, Plus and Team seats; an unknown price counts as the assumed $20
const QUOTA_SMALL_KEY = 'quota-small-bundle';
let quotaSmallOn = quotaLayoutRead(QUOTA_SMALL_KEY) !== 'false';

function quotaSmallName(p) {
  return (p.vendor || '').split(' · ')[0] + (p.account_alias ? ' ' + p.account_alias : '');
}
function quotaSmallPanels(panels) {
  return panels.filter(p => !p.stacked && !p.google_ai_billing?.cancelled && isConfiguredPanel(p)
    && (p.series || []).some(s => s.window === (p.provider === 'agy' ? 'week_gemini_pro' : 'week') && !s.observed_cap)
    && quotaScalePlan(p).usd <= QUOTA_SMALL_MAX_USD);
}
function quotaSmallBundle(panels) {
  const small = quotaSmallPanels(panels);
  if (!quotaSmallOn || small.length < 2) return panels;
  const bundle = quotaStackedBuild({provider: 'small', title: 'Small plans', windowName: 'week',
    candidates: small, equal: true, name: quotaSmallName});
  if (!bundle) return panels;
  Object.assign(bundle, {
    provider: 'small', vendor: 'Small plans', title: 'Small plans', small_bundle: true,
    stack_capacity: 1, order_vendors: small.map(p => p.vendor),
    distinguish: 'Plans up to $' + QUOTA_SMALL_MAX_USD + '/mo, one equal band each.',
  });
  bundle.subscription = {...bundle.subscription, label: 'Small plans',
    basis: 'Plans of $' + QUOTA_SMALL_MAX_USD + '/month or less share this chart, and so do plans with no price on record. ' +
      'Each account gets an equal band, full when its weekly quota is untouched. No price scaling. ' +
      'Dashed layers are stale readings.'};
  bundle.stack_accounts.forEach(a => {
    const label = small.find(p => p.vendor === a.vendor)?.subscription?.label;
    a.plan = label && !label.includes('@') ? label : '';
  });
  const drop = new Set(small.map(p => p.vendor));
  return [...panels.filter(p => !drop.has(p.vendor)), bundle];
}

const quotaSmallStackedPanels = quotaStackedPanels;
quotaStackedPanels = function(data) {
  const panels = quotaSmallStackedPanels(data);
  return quotaStackedShowStacks ? panels : quotaSmallBundle(panels);
};
const quotaSmallUnit = quotaStackedUnit;
quotaStackedUnit = (p, v) => p.small_bundle ? Math.round(v) + '%' : quotaSmallUnit(p, v);
const quotaSmallAxis = quotaStackedAxisLabel;
quotaStackedAxisLabel = p => p.small_bundle ? '% of all small plans' : quotaSmallAxis(p);

function quotaSmallRow(a) {
  const left = a.remaining == null ? 'no reading' : Math.round(a.remaining) + '% left';
  const price = a.price == null ? 'Set cost' : '$' + a.price.toFixed(0) + '/mo';
  return '<div class="google-billing-row"><strong>' + quotaEscape(a.label) + '</strong>' +
    '<button type="button" class="billing-price" data-small-price="' + quotaEscape(a.vendor) + '" ' +
    'title="Edit subscription cost for ' + quotaEscape(a.account) + '" ' +
    'aria-label="Edit subscription cost for ' + quotaEscape(a.account) + '">' + price + '</button>' +
    '<small>' + quotaEscape([a.plan, left, a.stale ? 'stale' : ''].filter(Boolean).join(' · ')) + '</small></div>';
}
const quotaSmallUpdate = updateQuotaHeader;
updateQuotaHeader = function(section, p, range) {
  quotaSmallUpdate(section, p, range);
  if (!p.small_bundle) return;
  const accounts = p.stack_accounts;
  section.querySelector('.quota-reset-summary').textContent = accounts.length + ' plans · equal share';
  const usage = section.querySelector('.usage-line');
  usage.textContent = accounts.map(a => a.label + ' ' + (a.remaining == null ? '—' : Math.round(a.remaining) + '%')).join(' · ');
  usage.title = 'Weekly quota left per account';
  const details = section.querySelector('.value-details');
  details.innerHTML = '<summary title="Expand small-plan accounts and pricing">Accounts</summary>' + accounts.map(quotaSmallRow).join('') +
    '<ul class="small-plans-notes">' +
    '<li><strong>Cutoff</strong> · ≤$' + QUOTA_SMALL_MAX_USD + '/mo or unpriced</li>' +
    '<li><strong>Height</strong> · Equal band each, 100% total (no $ scaling)</li>' +
    '<li><strong>Dashed</strong> · Stale reading</li></ul>';
  details.ontoggle = () => {
    if (typeof quotaLogEvent === 'function') quotaLogEvent('small_plans_accounts', details.open ? 'open' : 'closed', '');
  };
  details.querySelectorAll('[data-small-price]').forEach(button => {
    button.onclick = () => {
      if (typeof quotaLogEvent === 'function') quotaLogEvent('small_plans_edit_cost', button.dataset.smallPrice, '');
      const panel = window._quotaRawData.panels.find(item => item.vendor === button.dataset.smallPrice);
      if (panel) openSubscriptionSettings(panel);
    };
  });
};

// Lives in the Layout menu: a toolbar checkbox wrapped the toolbar onto a second line.
function quotaSmallControls() {
  const host = document.querySelector('.layout-controls .layout-options');
  if (!host) return;
  const label = document.createElement('label');
  label.className = 'auto-height';
  label.title = 'Plans of $' + QUOTA_SMALL_MAX_USD + '/month or less share one chart, one equal band each';
  label.innerHTML = '<input type="checkbox" data-small-plans>$20 plans on one chart';
  const cb = label.querySelector('input');
  cb.title = label.title;
  cb.checked = quotaSmallOn;
  cb.onchange = e => {
    quotaSmallOn = e.target.checked;
    quotaLayoutSave(QUOTA_SMALL_KEY, String(quotaSmallOn));
    if (typeof quotaLogEvent === 'function') quotaLogEvent('small_plans_toggle', 'small_bundle', quotaSmallOn ? 'on' : 'off');
    render(window._quotaRawData);
  };
  const resetBtn = host.querySelector('[data-layout-reset]');
  if (resetBtn) {
    host.insertBefore(label, resetBtn);
    resetBtn.addEventListener('click', () => {
      if (!quotaSmallOn) {
        quotaSmallOn = true;
        cb.checked = true;
        quotaLayoutSave(QUOTA_SMALL_KEY, 'true');
        if (typeof quotaLogEvent === 'function') quotaLogEvent('small_plans_toggle', 'small_bundle', 'reset_on');
      }
    });
  } else {
    host.append(label);
  }
}
window.addEventListener('DOMContentLoaded', quotaSmallControls, {once: true});
