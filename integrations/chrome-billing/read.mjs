// Runs inside the provider tab. Only return the billing fields needed by AI quotas.
export function readBillingPage([provider, page]) {
  const origin = provider === 'codex' ? 'https://platform.openai.com' : 'https://platform.claude.com';
  if (location.origin !== origin) return null;

  const usd = value => /^\$\d[\d,]*\.\d{2}$/.test(value) ? Number(value.slice(1).replaceAll(',', '')) : null;
  const date = value => {
    const timestamp = Date.parse(value);
    return Number.isFinite(timestamp) ? new Date(timestamp).toISOString() : null;
  };
  const lines = [...(document.querySelector('main') || document.body).innerText.split('\n')].map(line => line.trim()).filter(Boolean);
  const exactAmountAfter = label => {
    const index = lines.indexOf(label);
    return index < 0 ? null : usd(lines[index + 1] || '');
  };

  if (page === 'organization') {
    if (!/^\/settings\/organization(?:\/general)?\/?$/.test(location.pathname)) return null;
    const selector = provider === 'codex' ? 'input[aria-label="Organization ID"]' : 'input, [aria-label="Organization ID"], code';
    const id = Array.from(document.querySelectorAll(selector))
      .map(element => (element.value || element.innerText || '').trim())
      .find(value => provider === 'codex' ? /^org-[A-Za-z0-9]+$/.test(value) : /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(value));
    const nearby = lines.findIndex(line => /^Organization ID:?$/.test(line));
    if (nearby < 0) return null;
    const next = lines[nearby + 1];
    const textId = provider === 'claude' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(next || '') ? next : null;
    return id || textId || null;
  }

  if (provider === 'codex' && /\/settings\/organization\/billing(?:\/overview)?\/?$/.test(location.pathname)) {
    const amount = exactAmountAfter('API credit balance');
    if (amount === null) return null;
    const expiry = lines.join(' ').match(/Next expiration:\s*(\$[\d,]+\.\d{2}) on ([A-Za-z]{3,9} \d{1,2}, \d{4})\./);
    return expiry ? {amount, expiry: date(expiry[2] + ' 23:59:59 UTC'), expiring: usd(expiry[1])} : {amount};
  }

  if (provider !== 'claude' || !/^\/(?:spending|settings)\/billing\/?$/.test(location.pathname)) return null;
  if (!lines.includes('Credit balance') || !lines.includes('Promotional credits')) return null;
  const purchase = lines.slice(lines.indexOf('Credit balance') + 1, lines.indexOf('Promotional credits'))
    .map(usd).find(value => value !== null);
  if (purchase === undefined) return null;
  const promo = lines.join(' ').match(/(\$[\d,]+\.\d{2}) promotional credit available/);
  const rows = Array.from(document.querySelectorAll('table tbody tr'));
  const expirations = rows.map(row => {
    const cells = Array.from(row.cells, cell => cell.innerText.trim());
    const match = cells[1]?.match(/^(\$[\d,]+\.\d{2}) of \$[\d,]+\.\d{2}$/);
    return match ? {expiry: date(cells[3]), amount: usd(match[1])} : null;
  }).filter(row => row?.expiry && row.amount > 0).sort((a, b) => a.expiry.localeCompare(b.expiry));
  if (!promo && !lines.some(line => /^no (active )?promotional credits/i.test(line))) return null;
  const amount = Number((purchase + (promo ? usd(promo[1]) : 0)).toFixed(2));
  const expiry = expirations[0]?.expiry;
  const expiring = Number(expirations.filter(row => row.expiry === expiry).reduce((sum, row) => sum + row.amount, 0).toFixed(2));
  return expiry ? {amount, expiry, expiring} : {amount};
}
