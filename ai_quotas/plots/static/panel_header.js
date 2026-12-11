function quotaEscape(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function quotaDate(t) {
  const d = new Date(t * 1000);
  return `${String(d.getDate()).padStart(2,'0')} ${d.toLocaleString('en', {month:'short'})} ${d.getFullYear()}`;
}
// Same clocks as ai_quotas/alerts.py spare reminders. Yellow = WARN, red = STOP.
// A primary window at or under 5% remaining is used up (at the cap, or near zero).
function quotaLimits() {
  return { staleS: 2 * 3600, deadZoneS: 4 * 3600, spare2dH: 48, spare1dH: 24, half: 50, quarter: 25, nearZero: 5 };
}
function quotaShellQuote(s) {
  return `'${String(s).replace(/'/g, `'\\''`)}'`;
}
function quotaShellWord(s) {
  return /^[A-Za-z0-9_./:-]+$/.test(s) ? s : quotaShellQuote(s);
}
function quotaStamp(sec) {
  const d = new Date(sec * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function quotaLastNumber(values) {
  if (!values) return null;
  for (let i = values.length - 1; i >= 0; i--) {
    if (typeof values[i] === 'number' && Number.isFinite(values[i])) return values[i];
  }
  return null;
}
function quotaFocusSeries(p) {
  return (p.series || []).filter(s => s && s.focus && !s.dim);
}
// An owned sampler login whose refresh chain is gone: only a new sign-in
// fixes it, so the command is that sign-in, not a troubleshooting agent.
function quotaReloginCommand(p) {
  const relogin = p && p.source && p.source.relogin;
  if (!relogin || !/^ai-quotas login [A-Za-z0-9_.:\/@ -]+$/.test(relogin)) return '';
  const cd = p.checkout ? `cd ${quotaShellQuote(p.checkout)} && ` : '';
  return `${cd}uv run ${relogin}`;
}
// The newest failed reading's reason, newer than the last good one.
function quotaFailing(p) {
  const why = p && p.source && p.source.failing;
  return typeof why === 'string' ? why.replace(/\s+/g, ' ').trim() : '';
}
// Short label for a sampler error; the full reason goes in the tooltip.
function quotaShortReason(reason) {
  const text = String(reason || '').replace(/\s+/g, ' ').trim();
  const expired = text.match(/expired (\d{1,2} [A-Z][a-z]{2})/);
  if (expired) return `login expired ${expired[1]}`;
  if (/nodename nor servname|Name or service not known|Temporary failure in name resolution|Network is unreachable/.test(text)) {
    return 'no network';
  }
  // A vendor's JSON body ("billing credits HTTP 503: {"code":…}") reads as
  // noise in the status line: keep what failed and the vendor's own message.
  const body = text.match(/^(.*?):\s*[[{]/);
  if (body) {
    const pick = key => {
      const m = text.match(new RegExp(`"${key}"\\s*:\\s*"([^"]+)"`));
      return m ? m[1] : '';
    };
    const sentence = s => / /.test(s) ? s : '';
    const said = pick('message') || sentence(pick('code')) || pick('error');
    const head = body[1].trim();
    const line = said ? `${head}: ${said}` : head;
    return line.length > 72 ? line.slice(0, 71) + '…' : line;
  }
  const head = text.split(/[;(]/)[0].trim();
  return head.length > 60 ? head.slice(0, 59) + '…' : head;
}
function quotaFixCommand(p) {
  const relogin = quotaReloginCommand(p);
  if (relogin) return relogin;
  const provider = (p.subscription && p.subscription.provider) || '';
  const failing = quotaFailing(p);
  const hints = {
    claude: 'The Claude CLI access token often expires. Run any claude command to refresh it, then uv run ai-quotas sample.',
    codex: 'Codex samples come from the codex CLI or codexbar. If codexbar timed out, find why, then uv run ai-quotas sample.',
    grok: 'If Grok sampling fails with HTTP 400, run grok login and make grok-fix, then uv run ai-quotas sample.',
  };
  const when = Number.isFinite(p.sampled_at) ? quotaStamp(p.sampled_at) : 'unknown';
  let hint = hints[provider] || 'Run uv run ai-quotas sample and confirm a fresh row.';
  if (failing) {
    hint = `Latest error: ${failing.slice(0, 220)} Or make a sampler login that refreshes itself: uv run ai-quotas login ${provider} --name NAME.`;
  }
  const prompt = `${p.vendor} quota data is stale. Last sample: ${when}. Database: ~/.local/share/ai-quotas/ai-quotas.sqlite3. ${hint} Fix sampling and confirm a fresh ${provider} row. Do not print tokens or secrets.`;
  const bin = quotaShellWord(p.troubleshoot_bin || 'grok');
  const cd = p.checkout ? `cd ${quotaShellQuote(p.checkout)} && ` : '';
  return `${cd}${bin} ${quotaShellQuote(prompt)}`;
}
function quotaSpareSeverity(p, nowSec) {
  const lim = quotaLimits();
  let warn = false;
  let stop = false;
  for (const s of quotaFocusSeries(p)) {
    const rem = quotaLastNumber(s.y);
    const at = s.resets_at;
    if (typeof rem !== 'number' || !Number.isFinite(at)) continue;
    const hours = (at - nowSec) / 3600;
    if (!(rem > 0 && rem <= 100) || !(hours > 0)) continue;
    if (hours <= lim.spare1dH && rem > lim.half) stop = true;
    else if (hours <= lim.spare1dH && rem > lim.quarter) warn = true;
    else if (hours <= lim.spare2dH && rem > lim.half) warn = true;
  }
  if (stop) return 'stop';
  if (warn) return 'warn';
  return null;
}
function quotaExhausted(p, nowSec) {
  const series = quotaFocusSeries(p);
  if (!series.length) return null;
  const readings = series.map(s => ({ label: s.label, rem: quotaLastNumber(s.y), at: s.resets_at }));
  if (readings.some(r => r.rem == null) || !readings.every(r => r.rem <= quotaLimits().nearZero)) return null;
  const future = readings.filter(r => Number.isFinite(r.at) && r.at > nowSec).sort((a, b) => a.at - b.at);
  const past = readings.filter(r => Number.isFinite(r.at)).sort((a, b) => b.at - a.at);
  const pick = future[0] || past[0] || null;
  return { at: pick ? pick.at : null, label: pick ? pick.label : '' };
}
function quotaCountdownText(at, nowMs) {
  if (!Number.isFinite(at)) return 'Reset time not reported';
  let sec = Math.floor(at - nowMs / 1000);
  if (sec <= 0) return 'Reset overdue';
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const pad = n => String(n).padStart(2, '0');
  if (d > 0) return `Resets in ${d}d ${pad(h)}:${pad(m)}:${pad(s)}`;
  return `Resets in ${pad(h)}:${pad(m)}:${pad(s)}`;
}
// True only when the latest reading shows an authentication / signed-out failure
// (not transient network errors, timeouts, rate limits, or a sleeping laptop).
function quotaNotSignedIn(p) {
  if (!p) return false;
  if (quotaReloginCommand(p)) return true;
  const failing = quotaFailing(p);
  if (!failing) return false;
  if (/nodename nor servname|Name or service not known|Temporary failure in name resolution|Network is unreachable|timed out|HTTP (?:429|5\d\d)|HTTP Error 5\d\d|Service Unavailable/i.test(failing)) {
    return false;
  }
  return /needs re-login|invalid_grant|expired\b|missing credentials|no stored credentials|no [a-z/ ]*oauth|no access ?token|no keychain item|token rejected|HTTP 401|unauthorized|signed out|not signed in|not logged in|verify your account|PERMISSION_DENIED/i.test(failing);
}
// Trailing missing data region: shown ONLY when the latest chunk is missing
// for more than deadZoneS (4h) AND the account is not signed in now.
function quotaDeadZone(p, nowMs) {
  if (!p || p.stacked || !Number.isFinite(p.sampled_at)) return null;
  const nowSec = (nowMs == null ? Date.now() : nowMs) / 1000;
  const missingS = nowSec - p.sampled_at;
  if (!(missingS > quotaLimits().deadZoneS)) return null;
  if (!quotaNotSignedIn(p)) return null;
  return {
    start: p.sampled_at,
    end: nowSec,
    missingS,
    reason: quotaShortReason(quotaFailing(p)) || 'signed out',
  };
}
// Stale Claude / Codex / Grok get a shell command that launches the troubleshooting agent.
function quotaPanelState(p, nowMs) {
  const nowSec = nowMs / 1000;
  const provider = (p.subscription && p.subscription.provider) || '';
  const stale = Number.isFinite(p.sampled_at) && nowSec - p.sampled_at > quotaLimits().staleS;
  const deadZone = quotaDeadZone(p, nowMs);
  const fixable = stale && ['claude', 'codex', 'grok'].includes(provider);
  const exhausted = quotaExhausted(p, nowSec);
  return {
    stale,
    deadZone,
    modelLimit: quotaArgonLimit(p, nowSec),
    modelLimitMuted: quotaArgonUnmeasured(p),
    modelLimitUsable: !!(p.argon_quota && p.argon_quota.status === 'ok' && p.argon_quota.used_percent < 95)
      || (p.model_limits || []).some(r => r.window === 'week_gemini_argon' && r.availability === 'usable'),
    modelLimitTitle: quotaArgonTitle(p, nowSec),
    fix: fixable ? quotaFixCommand(p) : '',
    spare: exhausted || (p.missing_windows || []).length || (p.model_limits || []).length
      ? null : quotaSpareSeverity(p, nowSec),
    exhausted,
  };
}
// Argon is the Gemini quota Petr cares about most (19 Oct 2026). A Gemini
// panel with no Argon observation says so instead of staying silent.
function quotaArgonUnmeasured(p) {
  return (p.google_account || /^Gemini\b/.test(p.vendor || '')) && !p.argon_quota && !(p.model_limits || []).some(r => r.window === 'week_gemini_argon');
}
function quotaArgonLimit(p, nowSec) {
  const quota = p.argon_quota;
  if (quota && quota.status === 'ok' && typeof quota.used_percent === 'number') {
    const checked = Date.parse(quota.ts) / 1000;
    const reset = Date.parse(quota.resets_at) / 1000;
    if (!(reset > nowSec)) return 'Argon · UNKNOWN · awaiting a new quota reading';
    const remaining = Math.round(100 - quota.used_percent);
    return nowSec - checked > quotaLimits().staleS
      ? `Argon · last reading ${remaining}% remaining · data stale`
      : `Argon · ${remaining}% remaining · ${quotaCountdownText(reset, nowSec * 1000)}`;
  }
  const row = (p.model_limits || []).find(r => r.window === 'week_gemini_argon');
  if (!row) return quotaArgonUnmeasured(p) ? 'Argon · not measured' : '';
  if (row.availability === 'usable') {
    const observed = Date.parse(row.observed_at || row.ts) / 1000;
    return nowSec - observed <= quotaLimits().staleS
      ? 'Argon · checked usable · quota unreported'
      : 'Argon · last check usable · quota unreported';
  }
  const at = Date.parse(row.resets_at) / 1000;
  if (!(at > nowSec)) return 'Argon · UNKNOWN · previous cap expired';
  return `Argon · STOP · cap reached · ${quotaCountdownText(at, nowSec * 1000)}`;
}
function quotaArgonTitle(p, nowSec) {
  if (p.argon_quota) {
    const quota = p.argon_quota;
    return `Separate Argon quota · provider reading ${quotaStamp(Date.parse(quota.ts) / 1000)} · reset ${quotaStamp(Date.parse(quota.resets_at) / 1000)}`;
  }
  const row = (p.model_limits || []).find(r => r.window === 'week_gemini_argon');
  if (!row) {
    return quotaArgonUnmeasured(p)
      ? 'No Argon quota reading has been returned for this account. An absent reading is not a zero balance.'
      : '';
  }
  const at = Date.parse(row.resets_at) / 1000;
  const observed = Date.parse(row.observed_at || row.ts) / 1000;
  const when = Number.isFinite(observed) ? ` · observed ${quotaStamp(observed)}` : '';
  if (row.availability === 'usable') return `Successful real Argon response${when}. Remaining percentage is not published; this is not a quota balance.`;
  if (!(at > nowSec)) return `Cap reset passed; awaiting a new observation${when}`;
  return `Individual quota reached · reset ${quotaStamp(at)}${when}`;
}
function quotaMissingText(p, showShort = true) {
  const windows = (p.missing_windows || []).filter(r => showShort || !r.window.startsWith('5h'));
  if (!windows.length) return '';
  const horizons = [...new Set(windows.map(r => r.window.startsWith('5h') ? '5h' : 'week'))];
  return `Gemini ${horizons.join(' / ')} · UNKNOWN · provider does not report this window. Chart shows history.`;
}
function quotaShortText(p, nowMs) {
  const r = p.short_reading;
  if (!r || typeof r.used_percent !== 'number') return '';
  const at = Date.parse(r.ts) / 1000;
  if (!Number.isFinite(at)) return '';
  const stale = nowMs / 1000 - at > quotaLimits().staleS;
  return `Gemini 5h · ${Math.round(100 - r.used_percent)}% remaining · ${stale ? 'last sample' : 'checked'} ${quotaStamp(at)} · separate Gemini pool`;
}
function quotaResetSummary(p, nowMs, showShort = true) {
  const now = nowMs / 1000;
  const parts = (p.series || []).filter(s => showShort || !s.dim).map(s => {
    const label = String(s.label || '').split(' · ')[0].replace(/^(Claude|Codex|Grok|Gemini|Antigravity|Muse)\s+/, '');
    const missing = (p.missing_windows || []).some(r => s.window ? r.window === s.window :
      !/Argon/.test(label) && (r.window.startsWith('week') ? /week|Fable/.test(label) : r.window.startsWith('5h') && /5h/.test(label)));
    const cap = (p.model_limits || []).find(r => r.window === s.window || (!s.window && /Argon/.test(label) && r.window === 'week_gemini_argon'));
    const capAt = cap ? Date.parse(cap.resets_at) / 1000 : null;
    const rem = cap ? (cap.availability !== 'usable' && capAt > now ? 0 : null) : missing || !s.y || !s.y.length ? null : s.y[s.y.length - 1];
    const at = cap ? capAt : missing ? null : s.resets_at;
    const left = typeof rem === 'number' && Number.isFinite(rem) ? `${Math.round(rem)}% remaining` : 'unknown';
    const reset = !Number.isFinite(at) ? 'reset not reported'
      : at <= now ? `reset overdue (${quotaStamp(at)})`
      : `resets ${new Date(at * 1000).toLocaleDateString('en', {weekday:'short', month:'short', day:'numeric'})} ${new Date(at * 1000).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'})}`;
    const stale = s.t && s.t.length && now - s.t[s.t.length - 1] > quotaLimits().staleS;
    return `${label} ${left}${stale ? ' (last reading)' : ''} · ${reset}`;
  });
  return parts.length ? parts.join(' · ') : 'Quota remaining unknown · reset not reported';
}
function quotaStatusItems(p, nowMs, state, showShort = true) {
  const items = [];
  if (state.modelLimit && !state.modelLimitMuted && /STOP/.test(state.modelLimit)) {
    items.push({text: state.modelLimit, detail: state.modelLimitTitle});
  }
  if (state.stale) {
    const failing = quotaFailing(p);
    items.push({text: `Data stale${failing ? ' · ' + quotaShortReason(failing) : ''}`,
      detail: `Last sample ${quotaStamp(p.sampled_at)}${failing ? ' · ' + failing : ''}`});
  }
  const missing = quotaMissingText(p, showShort);
  if (missing) items.push({text: missing, detail: missing});
  if (state.modelLimit && !/STOP/.test(state.modelLimit)) {
    items.push({text: state.modelLimit, detail: state.modelLimitTitle});
  }
  const short = quotaShortText(p, nowMs);
  if (showShort && short) items.push({text: short, detail: short});
  return items;
}
// A reset credit that was redeemed and whose grant has not expired yet.
function quotaUsedReset(credit, nowMs) {
  return ((credit && credit.items) || []).find(c => c && c.status === 'consumed'
    && Date.parse(c.expires_at || '') > nowMs) || null;
}
function quotaSampleCommand(p) {
  const provider = (p.subscription && p.subscription.provider) || '';
  const cd = p.checkout ? `cd ${quotaShellQuote(p.checkout)} && ` : '';
  return `${cd}uv run ai-quotas sample --provider ${quotaShellWord(provider)}`;
}
// Login the panel shows: an extra login's own, else the primary's source.
function quotaPanelAccount(p) {
  const acct = (p && (p.account || (p.source && p.source.account))) || '';
  return String(acct).toLowerCase();
}
// One check samples every login of the provider. The panel reads only its
// own login's rows: another login's week is not this panel's answer.
function quotaSampleSummary(rows, account) {
  let list = (Array.isArray(rows) ? rows : []).filter(Boolean);
  const want = String(account || '').toLowerCase();
  if (want && list.some(r => r.account)) {
    list = list.filter(r => String(r.account || '').toLowerCase() === want);
    if (!list.length) return 'Check failed · no reading for this login';
  }
  const ok = list.filter(r => r.status === 'ok' && typeof r.used_percent === 'number');
  if (!ok.length) {
    const reason = list.map(r => r.reason).find(Boolean);
    return reason ? `Check failed · ${quotaShortReason(reason)}` : 'Check failed';
  }
  const allModels = ok.find(r => r.window === 'week');
  const fable = ok.find(r => r.window === 'week_fable');
  if (fable || list.some(r => r.provider === 'claude')) {
    const left = r => Math.max(0, Math.round(100 - r.used_percent));
    const opusLeft = allModels && left(allModels);
    const scopedLeft = fable && left(fable);
    const fableLeft = opusLeft === 0 || scopedLeft === 0 ? 0
      : allModels && fable ? Math.min(opusLeft, scopedLeft) : null;
    const percent = value => value == null ? '—' : value + '%';
    return `Checked · Opus ${percent(opusLeft)} · Fable ${percent(fableLeft)} remaining`;
  }
  const week = allModels || ok[0];
  const left = Math.max(0, Math.round(100 - week.used_percent));
  const label = week.window || 'quota';
  return `Checked · ${label} ${left}% remaining`;
}
function quotaCopyCommand(text, button, restoreLabel) {
  const label = restoreLabel || 'Copy fix command';
  const done = ok => {
    if (!button) return;
    button.textContent = ok ? 'Copied' : 'Copy failed';
    setTimeout(() => { button.textContent = label; }, 1600);
  };
  const fallback = () => {
    try {
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.cssText = 'position:fixed;left:-9999px;top:0';
      document.body.append(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      return ok;
    } catch (_) {
      return false;
    }
  };
  const show = () => {
    const dialog = document.createElement('dialog');
    dialog.className = 'subscription-dialog';
    dialog.innerHTML = `<form>
      <h2>Troubleshooting command</h2>
      <p>Clipboard is blocked on this page. Select the command and paste it into a terminal.</p>
      <pre class="setup-cmd"></pre>
      <div class="subscription-actions"><button type="submit">Done</button></div>
    </form>`;
    dialog.querySelector('pre').textContent = text;
    document.body.append(dialog);
    dialog.querySelector('form').addEventListener('submit', event => {
      event.preventDefault();
      dialog.close();
    });
    dialog.addEventListener('close', () => dialog.remove());
    dialog.showModal();
  };
  if (typeof navigator !== 'undefined' && navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(() => done(true), () => {
      if (fallback()) done(true);
      else { done(false); show(); }
    });
    return;
  }
  if (fallback()) done(true);
  else { done(false); show(); }
}
async function quotaCheckNow(section, p, button, opts) {
  if (!button || button.disabled) return;
  const status = section.querySelector('.sample-status');
  button.disabled = true;
  button.textContent = 'Checking…';
  const restore = () => {
    button.disabled = false;
    setTimeout(() => { if (!button.disabled) button.textContent = 'Check now'; }, 2200);
  };
  try {
    const endpoint = new URL('../api/sample', location.href);
    let api;
    try {
      const meta = await fetch(endpoint, {cache: 'no-store', signal: AbortSignal.timeout(4000)});
      if (!meta.ok) throw Error('offline');
      api = await meta.json();
      if (!api || !api.token) throw Error('offline');
    } catch (_) {
      // No ../api/sample (the cloud mirror). A click may copy the command.
      // An automatic check has no user gesture: the clipboard write fails and
      // the fallback dialog would cover the page, so just restore the button.
      if (opts && opts.auto) {
        button.disabled = false;
        button.textContent = 'Check now';
        return;
      }
      quotaCopyCommand(quotaSampleCommand(p), button, 'Check now');
      return;
    }
    const response = await fetch(endpoint, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Quota-Token': api.token},
      body: JSON.stringify({provider: p.subscription.provider}),
      signal: AbortSignal.timeout(45000),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(result.error || 'Usage check failed');
    if (status) {
      status.hidden = false;
      status.textContent = quotaSampleSummary(result.rows, quotaPanelAccount(p));
      const mine = (result.rows || []).filter(r => r && r.reason &&
        (!r.account || String(r.account).toLowerCase() === quotaPanelAccount(p)));
      status.title = status.textContent.startsWith('Check failed') && mine.length ? mine[0].reason : '';
    }
    button.textContent = 'Checked';
    // The server already refused a second probe. Waiting on a regeneration
    // that will not happen would hold the button for 40 seconds.
    if (result.cached) return;
    const metaUrl = new URL('../meta.json', location.href);
    const before = await fetch(metaUrl, {cache: 'no-store'}).then(r => r.json()).catch(() => ({}));
    for (let attempt = 0; attempt < 40; attempt++) {
      await new Promise(resolve => setTimeout(resolve, 1000));
      const next = await fetch(metaUrl, {cache: 'no-store'}).then(r => r.json()).catch(() => ({}));
      if (next.generated_at && next.generated_at !== before.generated_at) {
        if (window.quotaRefresh) await window.quotaRefresh();
        break;
      }
    }
  } catch (error) {
    if (status) {
      status.hidden = false;
      status.textContent = error && error.message ? error.message : 'Usage check failed';
    }
    button.textContent = 'Check failed';
  } finally {
    restore();
  }
}
function quotaEnsureCountdown() {
  if (quotaEnsureCountdown.started || typeof document === 'undefined') return;
  quotaEnsureCountdown.started = true;
  setInterval(() => {
    document.querySelectorAll('.reset-countdown[data-at]').forEach(el => {
      const text = quotaCountdownText(Number(el.dataset.at), Date.now());
      if (el.textContent !== text) el.textContent = text;
    });
  }, 1000);
}
function quotaMaybeAutoCheck(section, p, check) {
  if (!check || check.disabled || !p || !p.subscription) return;
  const provider = p.subscription.provider;
  if (!window._quotaAutoCheckedProviders) {
    window._quotaAutoCheckedProviders = new Set();
  }
  if (window._quotaAutoCheckedProviders.has(provider)) return;
  window._quotaAutoCheckedProviders.add(provider);
  setTimeout(() => {
    if (check && !check.disabled && !check.hidden) {
      quotaCheckNow(section, p, check, {auto: true});
    }
  }, 400);
}
function quotaRenderWarnings(section, items) {
  const button = section.querySelector('.quota-warning');
  button.hidden = !items.length;
  if (button.hidden && button.popoverTargetElement?.matches(':popover-open')) button.popoverTargetElement.hidePopover();
  const sanityItem = items.find(i => i.sanityTab);
  const isSubsAlert = sanityItem && sanityItem.sanityTab === 'subscriptions';
  const bodyHtml = '<ul class="status-bullets">' + items.map(i =>
    `<li><strong>${quotaEscape(i.text)}</strong>${i.detail && i.detail !== i.text ? '<span class="status-detail-sub">'+quotaEscape(i.detail)+'</span>' : ''}</li>`).join('') + '</ul>' +
    (sanityItem ? `<button type="button" class="sanity-compare-btn" data-sanity-tab="${quotaEscape(sanityItem.sanityTab)}" title="${isSubsAlert ? 'Open Subscriptions tab to act on employer-seat alerts' : 'Open Cost &amp; Billing Check dialog'}">${isSubsAlert ? 'View action in Subscriptions ›' : 'Compare subscriptions &amp; invoices ›'}</button>` : '');
  const details = section.querySelector('.status-details');
  quotaSetHtml(details, bodyHtml);
  const cmpBtn = details && details.querySelector('.sanity-compare-btn');
  if (cmpBtn) {
    cmpBtn.onclick = () => {
      if (button.popoverTargetElement?.matches(':popover-open')) button.popoverTargetElement.hidePopover();
      if (typeof quotaOpenSanityModal === 'function') quotaOpenSanityModal(cmpBtn.dataset.sanityTab);
    };
  }
}
function quotaApplyPanelChrome(section, p, nowMs) {
  if (!section || !p) return;
  const now = nowMs == null ? Date.now() : nowMs;
  const state = quotaPanelState(p, now);
  const showShort = document.documentElement.dataset.sessions === 'dim';
  const items = quotaStatusItems(p, now, state, showShort);
  const resetSummary = section.querySelector('.quota-reset-summary');
  if (resetSummary) resetSummary.textContent = quotaResetSummary(p, now, showShort);
  const warnings = items.filter(item => item.text !== state.modelLimit || !state.modelLimitUsable);
  if (state.spare) warnings.push({text: state.spare === 'stop'
    ? 'Most of this quota is unused and resets within a day.' : 'Unused quota expires soon.'});
  if (state.exhausted) warnings.push({text:'Quota exhausted'});
  const credit = p.reset_credits;
  const hoursLeft = (Date.parse(credit?.next_expiry) - now) / 3600000;
  if (credit?.available > 0 && hoursLeft > 0 && hoursLeft <= 168 && now - Date.parse(credit.checked_at) <= 7200000)
    warnings.push({text:'Unused reset credits expire '+quotaStamp(Date.parse(credit.next_expiry)/1000)});
  for (const a of (p.sanity_alerts || [])) {
    warnings.push({text: a.title, detail: a.detail, sanityTab: a.tab || 'proportions'});
  }
  quotaRenderWarnings(section, warnings);
  section.classList.toggle('spare-warn', state.spare === 'warn');
  section.classList.toggle('spare-stop', state.spare === 'stop');
  section.classList.toggle('exhausted', !!state.exhausted);
  if (state.spare) section.dataset.spare = state.spare;
  else delete section.dataset.spare;
  if (state.exhausted) section.dataset.exhausted = '1';
  else delete section.dataset.exhausted;
  section.removeAttribute('title');
  const actions = section.querySelector('.stale-actions');
  if (actions) actions.hidden = !state.fix;
  const check = section.querySelector('.check-now');
  if (check && !check.disabled) {
    check.hidden = !state.fix;
    check.setAttribute('aria-label', `Check ${p.vendor} usage now`);
    check.onclick = state.fix ? () => { quotaCheckNow(section, p, check); } : null;
    if (state.fix) {
      quotaMaybeAutoCheck(section, p, check);
    }
  }
  const fix = section.querySelector('.stale-fix');
  if (fix) {
    fix.hidden = !state.fix;
    fix.title = state.fix || '';
    const signIn = state.fix && quotaReloginCommand(p);
    fix.setAttribute('aria-label', signIn ? `Copy the command that signs ${p.vendor} in again`
      : state.fix ? `Copy shell command to troubleshoot stale ${p.vendor} data` : 'Copy fix command');
    fix.onclick = state.fix ? () => quotaCopyCommand(state.fix, fix) : null;
  }
  const timer = section.querySelector('.reset-countdown');
  if (timer) {
    if (!state.exhausted) {
      timer.hidden = true;
      delete timer.dataset.at;
      timer.textContent = '';
    } else {
      timer.hidden = false;
      const at = state.exhausted.at;
      if (Number.isFinite(at)) timer.dataset.at = String(at);
      else delete timer.dataset.at;
      timer.textContent = quotaCountdownText(at, now);
    }
  }
  quotaEnsureCountdown();
}
// Swap text only when it changed; after the first paint, a change gets a short
// opacity dip (.tick, panel_header.css) so a refreshed number is noticeable
// without a page reload.
function quotaSetHtml(el, html) {
  if (el.innerHTML === html) return false;
  el.innerHTML = html;
  if (el.dataset.ready) { el.classList.remove('tick'); void el.offsetWidth; el.classList.add('tick'); }
  el.dataset.ready = '1';
  return true;
}
// "alice@example.com · example-mac": which login and machine the latest
// reading came from. Empty when neither is known.
function quotaSourceText(p) {
  const src = (p && p.source) || {};
  return [src.account, src.device].filter(Boolean).join(' · ');
}
function quotaUsd(n) {
  const cents = Math.round(Number(n) * 100);
  const sign = cents < 0 ? '-' : '';
  const abs = Math.abs(cents);
  const dollars = Math.floor(abs / 100);
  const rem = abs % 100;
  return rem ? `${sign}$${dollars}.${String(rem).padStart(2, '0')}` : `${sign}$${dollars}`;
}
function quotaBalanceText(p) {
  const bal = p && p.credits_balance;
  if (!bal || !Number.isFinite(bal.remaining)) return '';
  const unit = bal.unit || 'credits';
  let text = unit === 'usd'
    ? quotaUsd(bal.remaining)
    : `${Math.round(bal.remaining).toLocaleString('en-US')} ${unit}`;
  if (bal.expires_at) {
    const t = Date.parse(bal.expires_at);
    if (Number.isFinite(t)) text += ` · exp ${quotaDate(t / 1000).replace(/ \d{4}$/, '')}`;
  } else if (bal.expiry === 'unknown') {
    text += ' · no expiry';
  }
  return text;
}
// Same words as the Codex credits card: a big remaining figure, then
// "credits remaining" / "Current balance". A published expiry replaces the
// caption. An unknown expiry stays "Current balance"; the title says so.
function quotaBalanceParts(p) {
  const bal = p && p.credits_balance;
  if (!bal || !Number.isFinite(bal.remaining)) return null;
  const unit = bal.unit || 'credits';
  const amount = unit === 'usd'
    ? quotaUsd(bal.remaining)
    : Math.round(bal.remaining).toLocaleString('en-US');
  let caption = 'Current balance';
  if (bal.expires_at) {
    const t = Date.parse(bal.expires_at);
    if (Number.isFinite(t)) caption = `Expires ${quotaDate(t / 1000).replace(/ \d{4}$/, '')}`;
  }
  return {
    amount,
    label: unit === 'usd' ? 'remaining' : 'credits remaining',
    caption,
    title: quotaBalanceTitle(p),
  };
}
function quotaBalanceTitle(p) {
  const bal = p && p.credits_balance;
  if (!bal) return '';
  if ((bal.unit || '') === 'usd' && bal.expires_at) {
    return 'Purchased credits; the vendor published an expiry';
  }
  if ((bal.unit || '') === 'usd') {
    return 'Purchased credits; the vendor did not publish an expiry';
  }
  return 'Credits balance reported by the vendor; no dollar value';
}
function quotaDisplayTitle(p) {
  if (p.google_account) return p.title;
  if (p.declared_subscription) return p.declared_subscription.title;
  const base = (p.vendor || '').split(' · ')[0].trim();
  const provider = ((p.subscription && p.subscription.provider) || '').toLowerCase();
  const subLabel = (p.subscription && p.subscription.label) || '';
  const plan = (p.subscription && p.subscription.plan) || '';
  const monthly = p.subscription && p.subscription.monthly_usd;

  if (provider === 'claude' || base === 'Claude') {
    if (/max[ _-]?20x/i.test(plan) || /max[ _-]?20x/i.test(subLabel)) return 'Claude Max 20x';
    if (/max[ _-]?5x/i.test(plan) || /max[ _-]?5x/i.test(subLabel)) return 'Claude Max 5x';
    if (/pro/i.test(plan) || /pro/i.test(subLabel)) return 'Claude Pro';
    return 'Claude';
  }

  if (provider === 'grok' || base === 'Grok') {
    if (monthly === 300 || /ultra/i.test(plan) || /tier[ _-]?5/i.test(plan) || /ultra/i.test(subLabel)) {
      return 'Grok Ultra';
    }
    if (monthly === 100 || /pro/i.test(plan) || /tier[ _-]?4/i.test(plan)) {
      return 'Grok Pro';
    }
    return monthly ? 'Grok Ultra' : 'Grok';
  }

  const blob = `${plan} ${subLabel}`;
  const googleProduct = (product) => {
    if (/ultra/i.test(blob)) return product + ' Ultra';
    if (/pro/i.test(blob)) return product + ' Pro';
    if (/plus/i.test(blob)) return product + ' Plus';
    if (/starter/i.test(blob) || /free/i.test(blob)) return product + ' Free';
    return product;
  };
  if (base === 'Gemini' || provider === 'agy' || provider === 'gemini') return googleProduct('Gemini');
  if (base === 'Antigravity' || provider === 'antigravity') {
    return googleProduct('Antigravity');
  }

  if (provider === 'codex' || base === 'Codex') {
    if (/pro[ _-]?max/i.test(plan) || /promax/i.test(plan) || /pro[ _-]?max/i.test(subLabel)) return 'Codex Pro Max';
    if (/pro[ _-]?lite/i.test(plan) || /prolite/i.test(plan) || /pro[ _-]?lite/i.test(subLabel)) return 'Codex Pro Lite';
    if (/25x/i.test(plan) || /25x/i.test(subLabel)) return 'Codex Pro 25x';
    if (/20x/i.test(plan) || /20x/i.test(subLabel)) return 'Codex Pro 20x';
    if (/5x/i.test(plan) || /5x/i.test(subLabel)) return 'Codex Pro 5x';
    if (/plus/i.test(plan) || /plus/i.test(subLabel)) return 'Codex Plus';
    if (/pro/i.test(plan) || /pro/i.test(subLabel)) return 'Codex Pro';
    return 'Codex';
  }

  if (subLabel && !/plan not reported/i.test(subLabel) && !/configured subscription/i.test(subLabel) && !subLabel.includes('@')) {
    if (subLabel.toLowerCase().startsWith(base.toLowerCase())) return subLabel;
    return `${base} ${subLabel}`;
  }
  return base || p.vendor;
}

// Google subscriptions own several model pools. One card shows one login;
// changing this selector changes the view, never the CLI's authentication.
function quotaGooglePanels(panels) {
  const groups = new Map();
  const google = p => (p.vendor || '').split(' · ')[0] === 'Gemini'
    && p.subscription && p.subscription.provider === 'agy';
  panels.filter(google).forEach(p => {
    const account = (p.source && p.source.account) || p.account;
    if (!account) return;
    if (!groups.has(account)) groups.set(account, []);
    groups.get(account).push(p);
  });
  if (!groups.size) return panels;
  const options = [...groups].map(([account, rows]) => {
    const p = rows.find(r => r.vendor.startsWith('Gemini')) || rows[0];
    const starter = !p.declared_subscription && /starter|free/i.test(p.subscription.plan || '');
    const plan = starter ? 'Starter quota' : quotaDisplayTitle(p).replace(/^(Gemini|Antigravity)\s*/, '') || 'Plan unreported';
    return {account, plan: plan + (/Verify your account/i.test((p.source || {}).failing || '') ? ' · verification required' : '')};
  });
  const saved = quotaLayoutRead('quota-google-account');
  const account = groups.has(saved) ? saved : options[0].account;
  const rows = groups.get(account);
  const main = rows.find(p => p.vendor.startsWith('Gemini')) || rows[0];
  const starter = !main.declared_subscription && /starter|free/i.test(main.subscription.plan || '');
  const merged = {...main, vendor:'Google', google_account:account, account,
    configured:rows.some(p => p.configured),
    google_accounts:options, google_starter:starter,
    google_verification:/Verify your account/i.test((main.source || {}).failing || ''),
    title:starter ? 'Google' : quotaDisplayTitle(main).replace(/^(Gemini|Antigravity)/, 'Google'),
    distinguish:'One Google subscription; each line is a separate model quota pool.',
    series:rows.flatMap(p => p.series || []),
    budget:rows.flatMap(p => p.budget || []),
    inferred:rows.flatMap(p => p.inferred || []),
    burn_ticks:rows.flatMap(p => p.burn_ticks || []),
    resets:rows.flatMap(p => p.resets || []),
    usage_periods:rows.flatMap(p => p.usage_periods || []),
    underutilised:{...main.underutilised, events:rows.flatMap(p => (p.underutilised || {}).events || [])},
    token_calibration:main.token_calibration || (rows.find(p => p.token_calibration) || {}).token_calibration || null,
    sanity_alerts:[...new Map(rows.flatMap(p => p.sanity_alerts || []).map(a => [a.kind + '|' + a.title, a])).values()],
  };
  let inserted = false;
  return panels.flatMap(p => {
    if (!google(p) || !groups.has((p.source && p.source.account) || p.account)) return [p];
    if (inserted) return [];
    inserted = true;
    return [merged];
  });
}

function quotaAccountsForVendor(vendorOrProvider) {
  const all = window._quotaPanels || [];
  const base = (vendorOrProvider || '').split(' · ')[0].trim().toLowerCase();
  const accounts = new Set();
  for (const p of all) {
    if (!p) continue;
    const pBase = (p.vendor || '').split(' · ')[0].trim().toLowerCase();
    const pProv = ((p.subscription && p.subscription.provider) || '').toLowerCase();
    if (pBase === base || pProv === base) {
      const acct = (p.source && p.source.account) || p.account;
      if (acct) accounts.add(acct.toLowerCase());
    }
  }
  return accounts;
}
// The owner's short label ("main", "work") when set; otherwise the login's name part.
function quotaAccountUsername(p) {
  if (p && p.account_alias) return p.account_alias;
  const acct = (p.source && p.source.account) || p.account;
  if (!acct) return '';
  return acct.split('@')[0];
}
// Extra-login series keys keep " · email" so colors and panels.json stay stable.
// The header already shows that login, so the legend and trace name drop it.
function quotaSeriesLegend(panel, label) {
  const account = panel && panel.account;
  let text = String(label == null ? '' : label);
  if (account && text.endsWith(' · ' + account)) text = text.slice(0, -(' · ' + account).length);
  const series = panel && (panel.series || []).find(s => s.label === label);
  if (series && series.observed_cap && series.expired) text = text.replace('Argon week', 'Argon cap · history');
  if (!account) return text;
  return text;
}
function quotaGoogleRemaining(p, nowSec = Date.now()/1000) {
  return (p.series || []).filter(s => !s.dim && !/Argon|5h/.test(s.label)).map(s => {
    const label = quotaSeriesLegend(p, s.label).replace(/ week$/, '');
    const i = s.y.findLastIndex(y => typeof y === 'number');
    const missing = label === 'Gemini' && (p.missing_windows || []).some(r => r.window.startsWith('week'));
    const fresh = i >= 0 && nowSec - s.t[i] <= quotaLimits().staleS && !missing && !(p.source || {}).failing;
    return `${label} ${fresh ? Math.round(s.y[i])+'%' : 'unknown'}`;
  }).join(' · ') + ' remaining';
}
const QUOTA_LOCAL_HOSTS = ['localhost', '127.0.0.1', '[::1]', 'home', 'quotas', 'simple'];
function quotaIsLocalEditor(settingsUrl) {
  if (typeof location === 'undefined') return false;
  if (QUOTA_LOCAL_HOSTS.includes(location.hostname)) return true;
  if (!settingsUrl) return false;
  try { return new URL(settingsUrl, location.href).origin === location.origin; } catch (_) { return false; }
}
const quotaResetChecks = new Map();
// The dashboard tab selector normalises the hash to #quotas before chart paint.
let quotaResetTarget = typeof location === 'undefined' ? null :
  new URLSearchParams(location.hash.slice(1)).get('resets');
function quotaResetDate(stamp) {
  return new Intl.DateTimeFormat(undefined, {day:'numeric', month:'short', year:'numeric',
    hour:'2-digit', minute:'2-digit', timeZoneName:'short'}).format(new Date(stamp));
}
function quotaRenderInventory(section, p) {
  const trigger = section.querySelector('.reset-trigger');
  if (!trigger || !p.reset_inventory) return;
  const account = quotaPanelAccount(p);
  const key = p.provider+':'+account;
  const state = quotaResetChecks.get(key) || {};
  quotaResetChecks.set(key, state);
  const newest = r => Date.parse(r?.attempted_at || r?.checked_at || '') || 0;
  const reading = state.result && newest(state.result) >= newest(p.reset_inventory)
    ? state.result : p.reset_inventory;
  const groups = (reading.groups || []).filter(g => !g.expires_at || Date.parse(g.expires_at) > Date.now());
  const count = groups.reduce((n, g) => n + g.count, 0);
  const known = Boolean(reading.checked_at);
  const stale = known && Date.now() - Date.parse(reading.checked_at) > (p.provider === 'claude' ? 86400000 : 7200000);
  const failed = reading.status === 'error' || Boolean(reading.error);
  trigger.textContent = stale || failed ? 'Resets · unverified' : known ? 'Resets · '+count : 'Resets';
  trigger.setAttribute('aria-label', (p.provider === 'codex' ? 'Codex limit resets for ' : 'Limit resets for ')+account);
  const popup = trigger.popoverTargetElement;
  popup.querySelector('.inventory-account').textContent = account;
  popup.querySelector('.inventory-summary').textContent = known
    ? count+(count === 1 ? ' reset' : ' resets')+(stale || failed ? ' last observed' : ' available')
    : 'Limit resets unverified';
  quotaSetHtml(popup.querySelector('.inventory-groups'), groups.map(g =>
    '<div><strong>'+quotaEscape(g.title)+' × '+g.count+'</strong><time datetime="'+quotaEscape(g.expires_at || '')+'">'+
    (g.expires_at ? quotaEscape(quotaResetDate(g.expires_at)) : 'Expiry not reported')+'</time></div>').join(''));
  popup.querySelector('.inventory-checked').textContent = known
    ? 'Verified '+quotaResetDate(reading.checked_at)+(stale ? ' · stale' : '') : '';
  const error = String(state.error || reading.error || '').trim().split(/\r?\n/).pop();
  popup.querySelector('.inventory-status').textContent = state.running ? 'Checking Claude…' :
    error ? (reading.attempted_at && !state.error ? 'Check failed '+quotaResetDate(reading.attempted_at) : 'Check failed')+
      ' · '+error : '';
  // Existing email-only links open Claude. Qualified links distinguish providers sharing a login.
  if (quotaResetTarget === key || (p.provider === 'claude' && quotaResetTarget === account)) {
    quotaResetTarget = null;
    requestAnimationFrame(() => {
      trigger.scrollIntoView({block:'center'});
      trigger.click();
    });
  }
  if (p.provider !== 'claude') return;
  const action = popup.querySelector('.inventory-check');
  const shortcut = section.querySelector('.reset-check-now');
  for (const button of [action, shortcut]) {
    button.hidden = !state.token;
    button.disabled = !!state.running;
  }
  shortcut.textContent = state.running ? 'Refreshing…' : '↻ Refresh';
  shortcut.onclick = () => {
    if (!popup.matches(':popover-open')) trigger.click();
    action.click();
  };
  const endpoint = new URL('../api/reset-check', location.href);
  endpoint.searchParams.set('account', account);
  async function watch() {
    // Each request completes quickly even when the Mac editor is behind a proxy.
    state.running = true;
    try {
      for (let attempt = 0; attempt < 150; attempt++) {
        const response = await fetch(endpoint, {cache:'no-store', signal:AbortSignal.timeout(8000)});
        if (!response.ok) throw Error('Could not read the reset check');
        const {job} = await response.json();
        if (!job?.running) {
          const result = job?.result;
          if (!result || result.account !== account) throw Error('The check was interrupted');
          if (result.status === 'ok' || result.attempted_at) state.result = result;
          else state.error = result.error || 'The browser could not verify this account';
          return;
        }
        await new Promise(resolve => setTimeout(resolve, 2000));
      }
      throw Error('The check is still running on the Mac');
    } catch (e) { state.error = e.message || 'Reset check failed'; }
    finally {
      state.running = false;
      quotaRenderInventory(section, p);
    }
  }
  action.onclick = async () => {
    if (state.running) return;
    state.running = true;
    state.error = null;
    quotaRenderInventory(section, p);
    try {
      const res = await fetch(endpoint, {
        method:'POST', headers:{'Content-Type':'application/json','X-Quota-Token':state.token},
        body:JSON.stringify({account}), signal:AbortSignal.timeout(8000)
      });
      const result = await res.json();
      if (!res.ok || result.account !== account) throw Error(result.error || 'Unexpected check response');
      await watch();
    } catch (e) { state.error = e.message || 'Reset check failed'; }
    finally {
      state.running = false;
      quotaRenderInventory(section, p);
    }
  };
  let editor;
  try { editor = new URL(p.subscription.settings_url); } catch (_) {}
  const onEditor = quotaIsLocalEditor(p.subscription.settings_url);
  const link = popup.querySelector('.inventory-link');
  link.hidden = onEditor || !editor || editor.protocol !== 'https:';
  if (!link.hidden) {
    editor.hash = 'resets='+encodeURIComponent(account);
    link.href = editor.href;
  }
  if (!state.requested && onEditor) {
    state.requested = true;
    fetch(endpoint, {cache:'no-store'}).then(async res => {
      if (res.ok) {
        const capability = await res.json();
        state.token = capability.token;
        if (capability.job?.running && !state.running) {
          state.running = true;
          quotaRenderInventory(section, p);
          void watch();
        }
      }
      action.hidden = shortcut.hidden = !state.token;
    }).catch(() => { state.requested = false; });
  }
}

async function quotaRefreshAllResets(button) {
  if (!button || button.disabled) return;
  const settingsUrl = window._quotaRawData?.panels?.find(p => p.subscription?.settings_url)?.subscription?.settings_url || null;
  if (!quotaIsLocalEditor(settingsUrl)) {
    if (settingsUrl) window.open(settingsUrl, '_blank', 'noopener');
    else button.title = 'Open the local Mac dashboard to refresh reset info.';
    return;
  }
  const orig = 'Refresh reset info';
  button.disabled = true;
  button.textContent = 'Refreshing resets…';
  try {
    const endpoint = new URL('../api/reset-check?account=all', location.href);
    const capRes = await fetch(endpoint, {cache:'no-store', signal:AbortSignal.timeout(8000)});
    if (!capRes.ok) throw Error('Local reset refresh is unavailable on this server');
    const {token} = await capRes.json();
    // Kick live Codex + Claude samples in parallel so Codex reset credits refresh too.
    const sampleUrl = new URL('../api/sample', location.href);
    const samplePromises = ['codex', 'claude'].map(provider =>
      fetch(sampleUrl, {
        method:'POST',
        headers:{'Content-Type':'application/json','X-Quota-Token':token},
        body:JSON.stringify({provider}),
        signal:AbortSignal.timeout(35000),
      }).catch(() => null)
    );
    const postRes = await fetch(new URL('../api/reset-check', location.href), {
      method:'POST',
      headers:{'Content-Type':'application/json','X-Quota-Token':token},
      body:JSON.stringify({account:'all'}),
      signal:AbortSignal.timeout(8000),
    });
    if (!postRes.ok) {
      const err = await postRes.json().catch(() => ({}));
      throw Error(err.error || 'Could not start reset refresh');
    }
    let results = null;
    for (let i = 0; i < 150; i++) {
      const poll = await fetch(endpoint, {cache:'no-store', signal:AbortSignal.timeout(8000)});
      if (!poll.ok) throw Error('Could not read reset refresh status');
      const data = await poll.json();
      if (!data.job?.running) {
        results = data.job?.results || {};
        break;
      }
      await new Promise(r => setTimeout(r, 2000));
    }
    await Promise.allSettled(samplePromises);
    let okCount = 0, errCount = 0;
    const notes = [];
    for (const [acct, res] of Object.entries(results || {})) {
      const key = 'claude:' + acct;
      const st = quotaResetChecks.get(key) || {};
      st.result = res;
      st.running = false;
      st.error = res?.status === 'error' ? res.error : null;
      quotaResetChecks.set(key, st);
      if (res?.status === 'ok') okCount++;
      else { errCount++; notes.push(acct + ': ' + (res?.error || 'failed')); }
    }
    if (window._quotaRawData && typeof render === 'function') {
      try {
        const fresh = await fetch(new URL('../panels.json', location.href), {cache:'no-store'});
        if (fresh.ok) render(await fresh.json());
      } catch (_) {}
    }
    button.textContent = errCount
      ? `Refreshed (${okCount} ok, ${errCount} issue)`
      : `Resets refreshed (${okCount} ok)`;
    button.title = notes.length ? notes.join('\n') : 'All configured Claude & Codex resets refreshed';
  } catch (e) {
    button.textContent = 'Refresh failed';
    button.title = e.message || 'Could not refresh resets';
  } finally {
    button.disabled = false;
    setTimeout(() => { if (!button.disabled) button.textContent = orig; }, 8000);
  }
}
if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('DOMContentLoaded', () => {
    const btn = document.querySelector('[data-refresh-resets]');
    if (btn) btn.onclick = () => quotaRefreshAllResets(btn);
  }, {once:true});
}

let quotaPopoverId = 0;
let quotaPositionOpenPopover;
if (typeof window !== 'undefined' && window.addEventListener) {
  for (const event of ['resize', 'scroll'])
    window.addEventListener(event, () => quotaPositionOpenPopover?.(), {passive:true});
}
function bindQuotaPopovers(head) {
  for (const button of head.querySelectorAll('[popovertarget]')) {
    const popup = button.popoverTargetElement;
    let pinned = false, closeTimer;
    const cancelClose = () => clearTimeout(closeTimer);
    function place() {
      if (!popup.matches(':popover-open')) return;
      const anchor = button.getBoundingClientRect();
      if (anchor.bottom <= 0 || anchor.top >= innerHeight) { popup.hidePopover(); return; }
      const box = popup.getBoundingClientRect();
      const left = Math.max(6, Math.min(anchor.left, innerWidth - box.width - 6));
      const top = anchor.bottom + box.height + 6 <= innerHeight
        ? anchor.bottom + 3 : Math.max(6, anchor.top - box.height - 3);
      popup.style.left = left + 'px';
      popup.style.top = top + 'px';
    }
    const observer = new ResizeObserver(place);
    function open() {
      cancelClose();
      if (!popup.matches(':popover-open')) popup.showPopover({source:button});
      place();
    }
    function leave() {
      cancelClose();
      closeTimer = setTimeout(() => {
        if (!pinned && !popup.contains(document.activeElement) && !popup.matches(':hover') &&
            !button.matches(':hover,:focus-visible')) popup.hidePopover();
      }, 160);
    }
    button.onpointerenter = e => { if (e.pointerType === 'mouse') open(); };
    button.onpointerleave = leave;
    button.onfocus = () => { if (button.matches(':focus-visible')) open(); };
    button.onblur = leave;
    button.onclick = e => {
      e.preventDefault();
      if (pinned && popup.matches(':popover-open')) popup.hidePopover();
      else {
        open();
        pinned = true;
        if (typeof quotaLogEvent === 'function') {
          quotaLogEvent('panel_popover_open', button.getAttribute('aria-label') || popup.id || '', popup.id || '');
        }
      }
    };
    popup.onpointerenter = cancelClose;
    popup.onpointerleave = leave;
    popup.addEventListener('focusout', leave);
    popup.addEventListener('toggle', () => {
      const visible = popup.matches(':popover-open');
      button.setAttribute('aria-expanded', String(visible));
      if (visible) {
        observer.observe(popup);
        quotaPositionOpenPopover = place;
      } else {
        pinned = false;
        observer.disconnect();
        if (quotaPositionOpenPopover === place) quotaPositionOpenPopover = null;
      }
    });
  }
}
// The reset card floats right so the lines below it get the full panel width.
// "credits remaining" → "credits<span class=wordy> remaining</span>": the
// phone layout drops the second word; a single word stays as is.
function quotaWordyLabel(label) {
  const words = String(label || '').split(' ');
  if (words.length < 2) return quotaEscape(label);
  return `${quotaEscape(words[0])}<span class="wordy"> ${quotaEscape(words.slice(1).join(' '))}</span>`;
}
function quotaHeader(p) {
  const shownPrice = typeof quotaStackedPrice === 'function' ? quotaStackedPrice(p) : p.subscription.monthly_usd;
  const missingPrice = shownPrice == null;
  const provider = quotaEscape(p.subscription.provider);
  const settingsButton = missingPrice
    ? `<button type="button" class="subscription-edit" data-provider="${provider}" aria-label="Set subscription cost" title="Set subscription cost">Set cost</button>`
    : `<button type="button" class="subscription-edit" data-provider="${provider}" title="Edit subscription cost">$${Number(shownPrice).toFixed(2)}/mo</button>`;
  const title = quotaDisplayTitle(p);
  const baseVendor = (p.vendor || '').split(' · ')[0].trim();
  const accounts = quotaAccountsForVendor(baseVendor);
  const showAccount = accounts.size > 1;
  const username = quotaAccountUsername(p);
  const fullAccount = (p.source && p.source.account) || p.account || '';
  const srcText = quotaSourceText(p);
  const tooltip = (p && p.distinguish) || srcText || fullAccount || title;
  const id = 'quota-card-' + ++quotaPopoverId;
  const name = quotaEscape([title, showAccount && username].filter(Boolean).join(' '));
  return `<div class="value-summary">
    <h2><span class="vendor-name" title="${quotaEscape(tooltip)}">${quotaEscape(title)}</span>${showAccount && username ? `<span class="account-name" title="${quotaEscape(fullAccount)}">${quotaEscape(username)}</span>` : ''}
    ${p.reset_inventory && !p.stacked ? `<button type="button" class="quota-tip-trigger reset-trigger" title="Banked limit resets &amp; expiry for ${name}" aria-expanded="false" popovertarget="${id}-resets">Resets</button>` : ''}
    ${p.provider === 'claude' && p.reset_inventory && !p.stacked ? `<button type="button" class="quota-tip-trigger reset-check-now" title="Refresh Claude limit resets for ${quotaEscape(fullAccount)}" hidden>↻ Refresh</button>` : ''}
    <button type="button" class="quota-tip-trigger" aria-label="Information for ${name}" title="Details, 1% token calibration &amp; cost settings" aria-expanded="false" popovertarget="${id}-info"><svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.7" fill="none" stroke="currentColor" stroke-width="1.35"/><circle cx="8" cy="4.9" r=".9" fill="currentColor"/><path d="M8 7.3v4.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg></button>
    <button type="button" class="quota-tip-trigger quota-warning" aria-label="Alerts for ${name}" title="Cost proportion, billing or staleness alerts" aria-expanded="false" popovertarget="${id}-alert" hidden><svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round" d="M8 1.9 14.4 13.3H1.6L8 1.9z"/><path d="M8 5.9v3.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><circle cx="8" cy="11.5" r=".85" fill="currentColor"/></svg></button></h2>
    ${p.reset_inventory && !p.stacked ? `<div popover="auto" class="quota-popover inventory-popup" id="${id}-resets" role="region" aria-label="Limit resets">
      <div class="inventory-account"></div><div class="inventory-heading"><strong class="inventory-summary"></strong>
      <button class="inventory-check" type="button" hidden>Refresh reset info</button><a class="inventory-link" target="_blank" rel="noopener" hidden>Refresh on Mac ↗</a></div>
      <div class="inventory-groups"></div><div class="inventory-checked"></div><div class="inventory-status" role="status"></div></div>` : ''}
    <div popover="auto" class="quota-popover quota-info" id="${id}-info" role="region" aria-label="Quota information">
    <p class="quota-reset-summary"></p>
    <aside class="credit-balance" aria-label="Credits" hidden></aside><aside class="reset-reserve" aria-label="Available quota resets"></aside>
    <p class="source-line" hidden></p>
    ${p.google_accounts ? `<label class="google-account-picker">Viewing account<select aria-label="Google account">${p.google_accounts.map(a => `<option value="${quotaEscape(a.account)}"${a.account === fullAccount ? ' selected' : ''}>${quotaEscape(a.account)} · ${quotaEscape(a.plan)}</option>`).join('')}</select></label>` : ''}
    ${p.google_verification ? '<p class="subscription-note">Google requests account verification. Current balances are unknown.</p>' : ''}
    ${p.declared_subscription ? `<p class="subscription-note">${quotaEscape(p.declared_subscription.plan)} subscription · confirmed by you.${p.declared_subscription.mismatch ? ` Google currently reports ${quotaEscape(p.declared_subscription.reported_plan || 'an unknown quota tier')} access.` : ''}</p>` : ''}
    <div class="value-row"><p class="value-line"></p>${missingPrice ? settingsButton : ''}</div>
    <p class="usage-line"></p>
    <p class="token-calibration-line" hidden></p>
    <details class="value-details"><summary>Details & settings</summary>
      ${missingPrice ? '' : settingsButton}
      ${srcText ? `<p class="source-info">Source: <code>${quotaEscape(srcText)}</code></p>` : ''}
      <p>${quotaEscape(p.subscription.basis)}</p><p class="value-breakdown"></p>
      <p class="pace-detail"></p>
      <p>Dollar amounts estimate subscription value. Lost means unused quota at renewal or expired reset credits, offset by inferred bonus refills. Quota you can still spend is excluded.</p>
      <p>Plan utilisation averages the consumed percentage of observed quota periods ending in this view, expired unused credits (0% used), and the active period when its latest reading is in view. It includes each period's full usage, even if that period started before the view. Used effectively values that consumed quota at its allocation price; it does not measure output quality or cash savings. Allocation prices weight utilisation when known; unpriced or free periods use equal weights. Unspent spare resets are excluded. Sampling gaps may hide additional periods.</p>
    </details></div><div popover="auto" class="quota-popover" id="${id}-alert" role="region" aria-label="Quota alerts">
    <p class="sample-status" role="status" hidden></p><div class="status-details"></div>
    <p class="reset-countdown" role="timer" hidden></p>
    <div class="stale-actions" hidden><button type="button" class="check-now" hidden>Check now</button>
    <button type="button" class="stale-fix" hidden>Copy fix command</button></div></div></div>`;
}
// Dollars still above the line that reaches 0 at the next scheduled reset,
// at the last sample inside the visible range. Null when the series has no price.
function quotaAbovePace(p, start, end) {
  const series = (p.series || []).find(s => s.focus && s.window_usd);
  if (!series) return null;
  let y = null, t = null;
  for (let i = 0; i < series.t.length; i++) {
    if (series.t[i] > end) break;
    if (series.t[i] >= start && series.y[i] != null) { t = series.t[i]; y = series.y[i]; }
  }
  if (y == null || t == null) return null;
  let budget = null;
  for (const band of (p.budget || [])) {
    for (const seg of (band.segs || [])) {
      if (!seg || seg.length < 2) continue;
      const t0 = seg[0][0], y0 = seg[0][1];
      const t1 = seg[seg.length - 1][0], y1 = seg[seg.length - 1][1];
      if (t < t0 || t > t1) continue;
      const span = t1 - t0;
      const f = span > 0 ? (t - t0) / span : 1;
      budget = y0 + (y1 - y0) * f;
    }
  }
  if (budget == null) return null;
  const share = typeof series.share === 'number' ? series.share : 1;
  return Math.max(0, y - budget) / 100 * series.window_usd * share;
}
function quotaUsageSummary(p, start, end) {
  const visible = (p.usage_periods || []).filter(x => x.t >= start && x.t <= end);
  if (!visible.length) return { percent: null, usd: null, periods: 0 };
  // The open window is what the line shows. When its deadline does not match
  // the catalog week, the percent is the reading and the dollar stays unknown.
  const open = visible.find(x => x.active && x.period_ok === false);
  if (open) return { percent: open.used_pct, usd: null, periods: 1 };
  // A sliding or otherwise mismatched period stays out of the priced figure.
  // When every period mismatches, the percent of the readings still shows and
  // the dollar stays unknown.
  const matched = visible.filter(x => x.period_ok !== false);
  const rows = matched.length ? matched : visible.map(x => ({ ...x, allocation_usd: null }));
  const known = rows.filter(x => typeof x.allocation_usd === 'number' && x.allocation_usd > 0);
  const fullyPriced = rows.every(x => typeof x.allocation_usd === 'number' && x.allocation_usd > 0);
  if (known.length && fullyPriced) {
    const budget = known.reduce((sum, x) => sum + x.allocation_usd, 0);
    const usd = known.reduce((sum, x) => sum + x.used_pct / 100 * x.allocation_usd, 0);
    return { percent: usd / budget * 100, usd, periods: known.length };
  }
  // $0 allocations and missing prices report a percentage and no dollar.
  const percent = rows.reduce((sum, x) => sum + x.used_pct, 0) / rows.length;
  return { percent, usd: null, periods: rows.length };
}
function quotaLossHtml(total, missing, priced, freePlan) {
  if (freePlan) return 'Free plan';
  if (missing || !priced) return 'Loss value unknown';
  if (!(total >= 0.5)) return 'Nothing lost';
  return `$${total.toFixed(0)} lost <small>· estimated</small>`;
}
function quotaUsageHtml(usage) {
  if (!usage || usage.percent == null) return 'Utilisation unavailable for these dates';
  let html = `${usage.percent.toFixed(0)}% plan utilisation`;
  if (usage.usd != null && Math.abs(usage.usd) >= 0.5) {
    html += ` <small>·</small> $${usage.usd.toFixed(0)} used effectively`;
  }
  return html;
}
function updateQuotaHeader(section, p, range) {
  const accountPicker = section.querySelector('.google-account-picker select');
  if (accountPicker) accountPicker.onchange = () => {
    quotaLayoutSave('quota-google-account', accountPicker.value);
    render(window._quotaRawData);
  };
  section.querySelector('.subscription-edit').onclick = () => openSubscriptionSettings(p);
  quotaApplyPanelChrome(section, p);
  // Plotly paints after reflow, which can happen after window.load. Open a
  // deep link only once this provider's button and panel are actually ready.
  const wanted = new URLSearchParams(location.hash.slice(1)).get('subscription');
  if (wanted === p.subscription.provider) {
    history.replaceState(null, '', location.pathname + location.search);
    queueMicrotask(() => openSubscriptionSettings(p));
  }
  const title = quotaDisplayTitle(p);
  const baseVendor = (p.vendor || '').split(' · ')[0].trim();
  const accounts = quotaAccountsForVendor(baseVendor);
  const showAccount = accounts.size > 1;
  const username = quotaAccountUsername(p);
  const fullAccount = (p.source && p.source.account) || p.account || '';
  const srcText = quotaSourceText(p);
  const tooltip = (p && p.distinguish) || srcText || fullAccount || title;
  const vendorNameEl = section.querySelector('.vendor-name');
  if (vendorNameEl) {
    if (vendorNameEl.textContent !== title) vendorNameEl.textContent = title;
    vendorNameEl.title = tooltip;
  }
  let acctEl = section.querySelector('.account-name');
  if (showAccount && username) {
    if (!acctEl && vendorNameEl) {
      acctEl = document.createElement('span');
      acctEl.className = 'account-name';
      vendorNameEl.after(acctEl);
    }
    if (acctEl) {
      if (acctEl.textContent !== username) acctEl.textContent = username;
      acctEl.title = fullAccount;
      acctEl.hidden = false;
    }
  } else if (acctEl) {
    acctEl.hidden = true;
  }
  const sourceLine = section.querySelector('.source-line');
  if (sourceLine) sourceLine.hidden = true;
  const [a,b] = range;
  const events = (p.underutilised.events || []).filter(e => e.t >= a && e.t <= b);
  const known = events.filter(e => e.usd != null);
  const total = Math.max(0, known.reduce((sum,e) => sum + e.usd, 0));
  const missing = events.length - known.length;
  const gap = quotaAbovePace(p, a, b);
  const value = section.querySelector('.value-line');
  const priced = p.subscription.monthly_usd != null;
  const freePlan = p.subscription.monthly_usd === 0;
  const tierMismatch = !!(p.declared_subscription && p.declared_subscription.mismatch);
  section.querySelector('.value-row').hidden = tierMismatch;
  quotaSetHtml(value, p.google_starter ? 'Google reports Starter quota access' : quotaLossHtml(total, missing, priced, freePlan));
  value.title = 'Estimated value of quota lost at resets in the selected dates. Current unused quota remains spendable.';
  const usage = quotaUsageSummary(p, a, b);
  const positive = section.querySelector('.usage-line');
  quotaSetHtml(positive, (p.missing_windows || []).some(r => r.window.startsWith('week'))
    && !p.google_account ? 'Weekly allowance unknown · utilisation is historical'
    : p.google_account ? quotaEscape(quotaGoogleRemaining(p))
    : tierMismatch ? quotaUsageHtml({...usage, usd: null}).replace('plan utilisation', 'reported quota used')
    : quotaUsageHtml(usage));
  positive.title = p.google_account ? 'Latest measured balance in each pool. Missing or stale readings stay unknown. Argon is shown separately.'
    : 'Observed quota periods ending in view plus the active period. Dollars value quota consumed, not output quality or cash savings. See Details for calculation.';
  section.querySelector('.pace-detail').textContent = !(p.missing_windows || []).length && gap != null && gap >= 5 ? `$${gap.toFixed(0)} of spendable quota is above budget pace. Use it before reset.` : '';
  const calLine = section.querySelector('.token-calibration-line');
  if (calLine) {
    const calTxt = typeof quotaCalibrationLine === 'function' ? quotaCalibrationLine(p.token_calibration) : '';
    calLine.hidden = !calTxt;
    calLine.textContent = calTxt;
  }
  const expired = events.filter(e => e.kind === 'expired_reset').length;
  const bonus = events.filter(e => e.kind === 'bonus_refill').length;
  section.querySelector('.value-breakdown').textContent =
    `${events.length - expired - bonus} quota renewals · ${bonus} inferred bonus refills · ${expired} expired reset credits in view.` +
    (missing ? ` ${missing} event(s) have unknown value, so a full estimate is unavailable.` : '');
  const credit = p.reset_credits || {};
  const card = section.querySelector('.reset-reserve');
  const checked = Date.parse(credit.checked_at || '');
  const fresh = Number.isFinite(checked) && Date.now() - checked <= 2 * 3600 * 1000;
  const knownCredits = fresh && ['available','none'].includes(credit.status);
  const count = knownCredits ? credit.available : null;
  const expiry = Date.parse(credit.next_expiry || '');
  const days = (expiry - Date.now()) / 86400000;
  let expiryText = count ? 'Expiry not reported' : (knownCredits ? 'No spare quota resets' : 'Availability unverified');
  card.title = '';
  if (count && Number.isFinite(expiry)) {
    const left = days >= 2 ? `${Math.ceil(days)}d left` : `${Math.max(0,Math.ceil(days*24))}h left`;
    // Year dropped to keep the card one column wide; the tooltip has it.
    expiryText = `Expires ${quotaDate(expiry / 1000).replace(/ \d{4}$/, '')} · ${left}`;
    card.title = `Next reset credit expires ${quotaDate(expiry / 1000)}`;
  }
  // Petr, 19 Oct 2026: "The reset on main account was already used".
  const used = quotaUsedReset(credit, Date.now());
  if (knownCredits && !count && used) {
    expiryText = 'Already used';
    card.title = [used.title, used.label].filter(Boolean).join(' · ');
  }
  if (credit.status === 'unavailable') expiryText = 'Provider does not report resets';
  // Vendors whose reset credits were never checked have nothing to show.
  card.hidden = !credit.checked_at && !['available', 'none', 'unavailable'].includes(credit.status);
  const cardClass = 'reset-reserve' + (count ? '' : ' empty') + (count && days <= 7 ? ' expiring' : '')
    + (credit.status === 'unavailable' ? ' unreported' : '');
  if (card.className.replace(' tick', '') !== cardClass) card.className = cardClass;
  const extra = count && credit.relaxation ? '<span class="reset-policy">Burn alerts relaxed</span>' : '';
  quotaSetHtml(card, `<strong>${count == null ? '—' : count}</strong><span class="reset-text">
    <span class="reset-label">${quotaWordyLabel(count === 1 ? 'reset available' : 'resets available')}</span>
    <span class="reset-expiry">${quotaEscape(expiryText)}</span>` +
    (extra ? `<span class="reset-extra">${extra}</span>` : '') + '</span>');
  if (count && credit.relaxation) card.title = [card.title, 'Burn alerts relaxed'].filter(Boolean).join(' · ');
  if (p.reset_inventory) {
    card.hidden = true;
    quotaRenderInventory(section, p);
  }
  const balance = section.querySelector('.credit-balance');
  const parts = quotaBalanceParts(p);
  if (balance) {
    balance.hidden = !parts;
    balance.title = parts ? parts.title : '';
    if (parts) {
      quotaSetHtml(balance, `<strong>${quotaEscape(parts.amount)}</strong><span class="reset-text">
        <span class="reset-label">${quotaWordyLabel(parts.label)}</span>
        <span class="reset-extra">${quotaEscape(parts.caption)}</span></span>`);
    }
  }
  // Phone: these are one short line each; a tap shows the rest in place.
  [card, balance].forEach(el => {
    if (!el) return;
    el.onclick = () => { if (el.hasAttribute('data-open')) el.removeAttribute('data-open'); else el.setAttribute('data-open', ''); };
  });
}

function quotaPanelName(panel) {
  return panel.account_alias ? `${panel.vendor.split(' · ')[0]} ${panel.account_alias}` : panel.vendor;
}

// After a saved price: the header line says "redrawing" until the plot shows
// the new price; it turns into an error only if that never happens.
async function quotaWatchSavedPrice(panel, payload, before, metaUrl) {
  const live = document.getElementById('live');
  const name = quotaPanelName(panel);
  const say = (text, error) => {
    if (!live || !live.lastElementChild) return;
    live.hidden = false;
    live.classList.toggle('error', !!error);
    live.lastElementChild.textContent = text;
  };
  say(`${name} $${payload.monthly_usd} saved · redrawing…`);
  window.quotaSettingsPending = true;
  let shown;
  try {
    for (let attempt = 0; attempt < 90; attempt++) {
      await new Promise(resolve => setTimeout(resolve, 1000));
      const meta = await fetch(metaUrl, {cache:'no-store'}).then(r => r.json()).catch(() => ({}));
      if (!meta.generated_at || meta.generated_at === before.generated_at) continue;
      before.generated_at = meta.generated_at;
      if (!window.quotaRefresh) { location.reload(); return; }
      await window.quotaRefresh();
      // A routine sample regen can land first, so keep waiting for the next one.
      const fresh = ((window._quotaRawData || {}).panels || []).find(p => p.vendor === panel.vendor);
      shown = fresh && fresh.subscription ? fresh.subscription.monthly_usd : null;
      if (shown === payload.monthly_usd) return;
    }
    say(shown === undefined
      ? `${name} price saved · plots not redrawn yet, reload shortly`
      : `${name} $${payload.monthly_usd} saved, plot shows ${shown == null ? 'no price' : '$' + shown} · check dash log`, true);
  } catch (_) {
    say(`${name} price saved · reload to see it`, true);
  } finally { window.quotaSettingsPending = false; }
}

async function openSubscriptionSettings(panel) {
  const agyAccount = (panel.provider === 'agy' || panel.subscription?.provider === 'agy')
    && (panel.account || panel.source?.account);
  if (agyAccount && typeof openGoogleBilling === 'function') return openGoogleBilling(agyAccount);
  const sub = panel.subscription;
  const dialog = document.createElement('dialog');
  dialog.className = 'subscription-dialog';
  dialog.innerHTML = `<form>
    <h2>${quotaEscape(quotaPanelName(panel))} subscription</h2>
    <p>Enter what you pay. This is saved for your dashboard; nothing is sent to the provider.</p>
    <p class="subscription-plan"></p>
    <label>Monthly cost (USD)<input name="monthly_usd" type="number" min="0" step="0.01" required placeholder="e.g. 30"></label>
    <small>For annual billing, divide your yearly total by 12. Enter 0 for a free plan.</small>
    <details><summary>Quota calculation</summary>
      <label>Regular quota allocations per month<input name="regular_allocations" type="number" min="0.000001" step="any" required></label>
      <small>Default: 30 days divided by the quota window. Change this if your subscription includes a fixed number.</small>
      <label>Extra full resets included per month<input name="included_resets" type="number" min="0" step="1" required></label>
      <small>Included allowance, not your current number of available resets.</small>
    </details>
    <p class="subscription-preview" aria-live="polite"></p>
    <p class="subscription-status" role="status">Loading saved settings…</p>
    <div class="subscription-actions"><button type="button" class="subscription-cancel">Cancel</button><button type="submit" disabled>Save subscription</button></div>
  </form>`;
  document.body.append(dialog);
  const form = dialog.querySelector('form');
  form.addEventListener('submit', event => event.preventDefault());
  const status = dialog.querySelector('.subscription-status');
  const save = form.querySelector('[type=submit]');
  const field = name => form.elements.namedItem(name);
  const preview = () => {
    const cost = Number(field('monthly_usd').value);
    const regular = Number(field('regular_allocations').value);
    const extra = Number(field('included_resets').value);
    dialog.querySelector('.subscription-preview').textContent = field('monthly_usd').value !== '' && regular > 0 && extra >= 0 && cost >= 0
      ? `$${cost.toFixed(2)} ÷ (${regular.toFixed(2).replace(/\.00$/, '')} regular + ${extra} extra) = $${(cost / (regular + extra)).toFixed(2)} per full allocation`
      : 'Enter your monthly cost to preview the calculation.';
  };
  let current = sub, api;
  function fill() {
    field('monthly_usd').value = current.monthly_usd == null ? '' : current.monthly_usd;
    field('regular_allocations').value = current.regular_allocations || 720 / (current.window_hours || sub.window_hours);
    field('included_resets').value = current.included_resets || 0;
    const who = panel.account ? `${panel.account_alias || panel.account} account · ` : '';
    dialog.querySelector('.subscription-plan').textContent = current.plan ? `${who}reported plan: ${current.plan}. These settings apply to this plan.` : 'The provider does not report a plan. Update this setting if you change subscriptions.';
    preview();
  }
  fill();
  form.addEventListener('input', preview);
  dialog.querySelector('.subscription-cancel').onclick = () => dialog.close();
  dialog.addEventListener('close', () => dialog.remove());
  dialog.showModal();
  field('monthly_usd').focus();
  const endpoint = new URL('../api/subscriptions', location.href);
  try {
    const response = await fetch(endpoint, {cache:'no-store', signal:AbortSignal.timeout(5000)});
    if (!response.ok) throw Error('unavailable');
    api = await response.json();
    if (!api.providers || !api.token || !api.providers[sub.provider]) throw Error('unavailable');
    // This panel's own plan: an extra account (work Team seat) has its own price.
    const view = api.providers[sub.provider];
    const own = sub.plan ? (view.by_plan || {})[sub.plan] : (view.plan ? null : view);
    if (own) {
      current = own;
      // Do not overwrite input typed while the request was in flight.
      if (!form.dataset.edited) fill();
    }
    if (!api.writable) {
      status.textContent = 'Settings are supplied by the server environment. Update AI_QUOTAS_SUBSCRIPTIONS_JSON there to change the price.';
    } else if (!own) {
      status.textContent = 'This account reports a different plan now. Reload the dashboard, then set the cost.';
    } else {
      status.textContent = current.monthly_usd == null ? 'Price not reported. Enter your subscription cost above.' : 'Saved for this reported plan.';
      save.disabled = false;
    }
  } catch (_) {
    status.textContent = 'This copy cannot save settings. Open the live dashboard to configure your subscription.';
    try {
      const target = new URL(sub.settings_url);
      if (['http:','https:'].includes(target.protocol)) {
        target.hash = 'subscription=' + encodeURIComponent(sub.provider);
        const link = document.createElement('a');
        link.href = target.href;
        link.target = '_blank'; link.rel = 'noopener';
        link.textContent = 'Open live subscription settings';
        status.append(document.createElement('br'), link);
      }
    } catch (_) {
      status.append(' Start ai-quotas dash on the computer holding your quota data.');
    }
  }
  form.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled || !form.reportValidity()) return;
    save.disabled = true;
    const payload = {provider:sub.provider, plan:current.plan || '', expected:current.entry || null};
    for (const name of ['monthly_usd','regular_allocations','included_resets']) payload[name] = Number(field(name).value);
    status.textContent = 'Saving…';
    let persisted = false;
    try {
      const metaUrl = new URL('../meta.json', location.href);
      const before = await fetch(metaUrl, {cache:'no-store'}).then(r=>r.json()).catch(()=>({}));
      const response = await fetch(endpoint, {method:'POST', headers:{'Content-Type':'application/json', 'X-Quota-Token':api.token}, body:JSON.stringify(payload), signal:AbortSignal.timeout(10000)});
      const result = await response.json();
      if (!response.ok || !result.saved) throw Error(result.error || 'Save failed. Please try again.');
      persisted = true;
      // A saved price survives a failed render. The next edit must compare
      // against that saved version, not the config from opening the form.
      current.entry = result.config || Object.fromEntries(
        ['plan','monthly_usd','regular_allocations','included_resets'].map(k => [k, payload[k]]));
      // The server reports the price this plan resolves to after the save:
      // that is the check. The redraw takes ~15 s, so it runs after closing.
      const applied = result.applied ? result.applied.monthly_usd : payload.monthly_usd;
      if (applied !== payload.monthly_usd) {
        status.textContent = `Saved, but ${payload.plan || 'this plan'} now resolves to ${applied == null ? 'no price' : '$' + applied}. Check the dash log.`;
        return;
      }
      dialog.close();
      quotaWatchSavedPrice(panel, payload, before, metaUrl);
    } catch (error) {
      status.textContent = persisted ? 'Saved. Reload this dashboard to see the updated price.' : error.message;
    } finally { save.disabled = false; }
  };
  // Keep the reported plan from the server but preserve edits during loading.
}
function openVendorSetup(panel) {
  const setup = panel.setup || {};
  const dialog = document.createElement('dialog');
  dialog.className = 'subscription-dialog';
  const viaOrca = setup.source === 'orca';
  dialog.innerHTML = `<form>
    <h2>Set up ${quotaEscape(panel.vendor)}</h2>
    <p>${quotaEscape(setup.body || 'This vendor is not configured.')}</p>
    ${viaOrca ? '<p>Orca already tracks this quota. After you sign in there, collect a sample.</p>' : ''}
    ${setup.command ? `<pre class="setup-cmd">${quotaEscape(setup.command)}</pre>` : ''}
    <div class="subscription-actions"><button type="submit">Done</button></div>
  </form>`;
  document.body.append(dialog);
  dialog.querySelector('form').addEventListener('submit', event => {
    event.preventDefault();
    dialog.close();
  });
  dialog.addEventListener('close', () => dialog.remove());
  dialog.showModal();
}

if (typeof document !== 'undefined') {
document.addEventListener('input', event => {
  const form = event.target.closest('.subscription-dialog form');
  if (form) form.dataset.edited = '1';
});
window.addEventListener('hashchange', () => {
  const wanted = new URLSearchParams(location.hash.slice(1)).get('subscription');
  const button = [...document.querySelectorAll('.subscription-edit')].find(b => b.dataset.provider === wanted);
  if (button && button.onclick) {
    history.replaceState(null, '', location.pathname + location.search);
    button.click();
  }
});
}
