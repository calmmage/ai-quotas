// Plan-price scale for account plots (Petr, 19 Nov 2026: "even with unstacked
// mode, scale the plots accordingly"). Readings stay exactly as measured; only
// the y axis grows, so a $100 plan fills a fifth of the height a $500 plan does.
// Needs stacked.js: the same plan price and the same edited account weights.
const QUOTA_SCALE_KEY = 'quota-plot-scale';
const QUOTA_SCALE_MODES = {
  none: 'Every plot uses its full height.',
  provider: 'The priciest account of each provider fills its plot; other accounts of that provider shrink by plan price.',
  all: 'The priciest plan on the page fills its plot; every other plot shrinks by plan price.',
};
// No positive price on record: drawn as this plan, marked "?" (his suggestion).
const QUOTA_SCALE_ASSUMED_USD = 20;
let quotaScaleMode = (() => {
  const saved = quotaLayoutRead(QUOTA_SCALE_KEY);
  return Object.hasOwn(QUOTA_SCALE_MODES, saved) ? saved : 'provider';
})();
function quotaScaleAccount(p) {
  return p.account || (p.source || {}).account || '';
}
function quotaScalePlan(p) {
  const manual = quotaStackedWeights[quotaStackedWeightKey(p.provider, quotaScaleAccount(p), p)];
  if (Number.isFinite(manual) && manual > 0) return {usd: manual * 100, source: 'manual'};
  const price = quotaStackedPrice(p);
  if (price > 0) return {usd: price, source: 'price'};
  return {usd: QUOTA_SCALE_ASSUMED_USD, source: 'assumed'};
}
function quotaScaleMoney(usd) {
  return '$' + Number(usd.toFixed(usd < 10 ? 2 : 0));
}
function quotaScaleName(p) {
  return p.account_alias || p.account_label || quotaScaleAccount(p).split('@')[0] || p.vendor;
}
// One entry per plotted account; the latest panel of an account wins, as in stacks.
function quotaScaleAccounts(raw) {
  const rows = new Map();
  (raw || []).filter(p => !p.stacked && isConfiguredPanel(p)).forEach(p => {
    rows.set(p.provider + '|' + (quotaScaleAccount(p) || p.vendor), {p, plan: quotaScalePlan(p)});
  });
  return [...rows.values()];
}
function quotaScaleFor(p, accounts, mode) {
  if (mode === 'none' || p.stacked || !isConfiguredPanel(p)) return null;
  const group = mode === 'all' ? accounts : accounts.filter(a => a.p.provider === p.provider);
  if (group.length < 2) return null;
  const top = group.reduce((best, a) => a.plan.usd > best.plan.usd ? a : best);
  const plan = quotaScalePlan(p);
  const factor = Math.min(1, plan.usd / top.plan.usd);
  return {mode, factor, usd: plan.usd, source: plan.source, max_usd: top.plan.usd, max_name: quotaScaleName(top.p)};
}
function quotaScalePanels(panels, raw) {
  const accounts = quotaScaleAccounts(raw);
  return panels.map(p => {
    const plot_scale = quotaScaleFor(p, accounts, quotaScaleMode);
    return plot_scale ? {...p, plot_scale} : p;
  });
}
// Plot units: 100 is the reference plan. Data units stay % of this account.
function quotaScaleTop(p) {
  return p.plot_scale ? 100 / p.plot_scale.factor : 100;
}
function quotaScaleTicks(p) {
  const k = 1 / p.plot_scale.factor;
  return [0, 20, 40, 60, 80, 100].map(v => v * k);
}
function quotaScaleTickText(p, v) {
  return String(Math.round(v * p.plot_scale.factor));
}
function quotaScaleAxisLabel(p) {
  return '% of ' + quotaScaleMoney(p.plot_scale.max_usd) + ' plan';
}
function quotaScaleShrunk(p) {
  return !!(p.plot_scale && p.plot_scale.factor < 0.999);
}
function quotaScaleCeilingText(p) {
  const s = p.plot_scale;
  return quotaScaleMoney(s.usd) + (s.source === 'assumed' ? '? plan' : ' plan');
}
function quotaScaleCeilingColor(p) {
  return p.plot_scale.source === 'assumed' ? '#d9a443' : '#8a8f98';
}
function quotaScaleTooltip(p) {
  const s = p.plot_scale;
  const who = quotaScaleAccount(p) || p.vendor;
  const plan = s.source === 'assumed'
    ? `Plan price unknown, drawn as an assumed ${quotaScaleMoney(s.usd)}/month plan. Set cost to fix.`
    : s.source === 'manual'
      ? `Drawn as a ${quotaScaleMoney(s.usd)}/month plan from the weight you set under Stack accounts.`
      : `${quotaScaleMoney(s.usd)}/month plan.`;
  const share = quotaScaleShrunk(p)
    ? ` Height ${Math.round(s.factor * 100)}% of the ${quotaScaleMoney(s.max_usd)} plan (${s.max_name}).`
    : ` This is the largest plan here, so it uses the full height.`;
  return who + ': ' + plan + share + ' Readings and hovers stay as measured.';
}
// Legend chip under the title: the ceiling line, its price, "?" when assumed.
function quotaScaleLegend(p) {
  if (!p.plot_scale || (!quotaScaleShrunk(p) && p.plot_scale.source !== 'assumed')) return '';
  const color = quotaScaleCeilingColor(p);
  const line = p.plot_scale.source === 'assumed'
    ? `repeating-linear-gradient(90deg,${color} 0 3px,transparent 3px 5px)` : color;
  return `<span class="scale-key" title="${quotaEscape(quotaScaleTooltip(p))}"><i style="width:14px;height:2px;background:${line}"></i>${quotaEscape(quotaScaleCeilingText(p))}</span>`;
}
// uPlot drawClear hook: hatch the unreachable part above this account's plan.
function quotaScaleDrawCeiling(u, p) {
  if (!p.plot_scale || (!quotaScaleShrunk(p) && p.plot_scale.source !== 'assumed')) return;
  const ctx = u.ctx, {left, top, width} = u.bbox;
  const dpr = u.pxRatio || window.devicePixelRatio || 1;
  const y = u.valToPos(100, 'y', true);
  const color = quotaScaleCeilingColor(p);
  ctx.save();
  if (y > top + 2 * dpr) {
    ctx.beginPath(); ctx.rect(left, top, width, y - top); ctx.clip();
    ctx.strokeStyle = '#b6c3d2'; ctx.globalAlpha = .08; ctx.lineWidth = dpr;
    for (let x = left - (y - top); x < left + width; x += 14 * dpr) {
      ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + (y - top), top); ctx.stroke();
    }
  }
  ctx.restore(); ctx.save();
  ctx.strokeStyle = color; ctx.globalAlpha = .9; ctx.lineWidth = 1.2 * dpr;
  if (p.plot_scale.source === 'assumed') ctx.setLineDash([4 * dpr, 3 * dpr]);
  ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(left + width, y); ctx.stroke();
  ctx.setLineDash([]);
  ctx.font = `600 ${Math.round(11 * dpr)}px system-ui`;
  ctx.fillStyle = color; ctx.textAlign = 'right'; ctx.textBaseline = 'bottom';
  ctx.fillText(quotaScaleCeilingText(p), left + width - 4 * dpr, y - 3 * dpr);
  ctx.restore();
}
function quotaScaleControls() {
  const controls = document.querySelector('header .controls');
  if (!controls) return;
  const label = document.createElement('label');
  label.className = 'scale-control';
  label.style.cssText = 'display:inline-flex;align-items:center;gap:5px;white-space:nowrap';
  label.title = 'Scale account plots by monthly plan price. Unknown price: assumed '
    + quotaScaleMoney(QUOTA_SCALE_ASSUMED_USD) + ', dashed and marked ?. Stacked plots are weighted already.';
  label.innerHTML = 'scale<select data-plot-scale aria-label="Scale plots by plan price" style="height:2rem;padding:0 6px;border:1px solid #8888;border-radius:6px;background:transparent;color:inherit;font:inherit;font-weight:600">'
    + '<option value="none">none</option><option value="provider">by provider</option><option value="all">across all</option></select>';
  const select = label.querySelector('select');
  select.value = quotaScaleMode;
  select.querySelectorAll('option').forEach(o => { o.title = QUOTA_SCALE_MODES[o.value]; });
  select.onchange = () => {
    quotaScaleMode = select.value;
    quotaLayoutSave(QUOTA_SCALE_KEY, quotaScaleMode);
    render(window._quotaRawData);
  };
  controls.insertBefore(label, controls.querySelector('.layout-controls'));
}
window.addEventListener('DOMContentLoaded', quotaScaleControls, {once: true});
