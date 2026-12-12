// Dashboard display units only. Leave provider readings and billing data untouched.
const quotaTokenModes = {
  adjusted: ['Cache-adjusted', 'Total tokens minus cache reads. Cache writes still count.'],
  raw: ['Raw', 'All reported tokens, including every cache read.'],
  weighted: ['Weighted · 5%', 'Each cache read counts as 0.05 tokens. Other tokens count in full.'],
  output: ['Output only', 'Only reported output tokens.']
};
const quotaTokenKey = 'quota-token-mode';
let quotaTokenMode = (() => {
  const requested = new URLSearchParams(location.search).get('tokens');
  const saved = quotaLayoutRead(quotaTokenKey);
  return [requested, saved].find(m => Object.hasOwn(quotaTokenModes, m)) || 'adjusted';
})();

function quotaTokenUnit() {
  return {adjusted:'cache-adjusted', raw:'raw', weighted:'weighted', output:'output'}[quotaTokenMode];
}

function quotaModeRate(source) {
  const rate = source?.token_modes?.[quotaTokenMode]?.rate;
  return rate ?? (quotaTokenMode === 'raw' ? source?.tokens_per_pct : null);
}

function quotaModeCount(row) {
  const n = row?.counts?.[quotaTokenMode] ?? (quotaTokenMode === 'raw' ? row?.tokens : null);
  return Number.isFinite(n) && n >= 0 ? Math.round(n) : null;
}

function quotaModeText(n) {
  return Number.isFinite(n) ? availabilityNumber.format(n) + ' ' + quotaTokenUnit() + ' tokens' : '';
}

function wireTokenMode(section) {
  const picker = section.querySelector('[data-token-mode]');
  for (const [key, [name]] of Object.entries(quotaTokenModes)) picker.add(new Option(name, key));
  picker.value = quotaTokenMode;
  picker.title = quotaTokenModes[quotaTokenMode][1];
  picker.addEventListener('change', () => {
    quotaTokenMode = picker.value;
    picker.title = quotaTokenModes[quotaTokenMode][1];
    quotaLayoutSave(quotaTokenKey, quotaTokenMode);
    const url = new URL(location.href);
    if (url.searchParams.has('tokens')) {
      url.searchParams.set('tokens', quotaTokenMode);
      history.replaceState(history.state, '', url);
    }
    if (typeof quotaLogEvent === 'function') quotaLogEvent('token_mode', quotaTokenMode, '');
    render(window._quotaRawData);
  });
}

// Apply the same unit to reset markers before panels are combined into stacks.
function quotaTokenPanels(data) {
  return {...data, panels:data.panels.map(p => {
    const series = new Map((p.series || []).map(s => [s.label, s]));
    const resets = (p.resets || []).map(r => {
      if (!r.token_series) return r;
      const rate = quotaModeRate(series.get(r.token_series));
      const extra = rate ? ' · ≈' + quotaModeText(rate * r.token_pct) : '';
      return {...r, tooltip:r.token_base + extra};
    });
    return {...p, resets};
  })};
}
