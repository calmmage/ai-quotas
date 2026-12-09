// live_refresh.js — in-place refresh for the engine pages, no page reload.
// Plain functions and one poller; tests run this file under node with a fake fetch.
//
// Contract with the renderer (dash.py / generate.py):
//   meta.json    {generated_at, poll_interval_s}  rewritten after every regeneration
//   panels.json  {shell_version, panels, ...}      the data the page draws
// The page polls meta.json (tiny) and re-fetches panels.json only when
// generated_at changes. No meta.json (plain `ai-quotas plot` output, 404) means
// one paint and no polling. A different shell_version means the page sources
// were redeployed: one full reload, deferred while a dialog is open.
function pollDelayMs(meta, fallbackMs) {
  var s = meta && Number(meta.poll_interval_s);
  if (!(s > 0)) return fallbackMs;
  return Math.max(5000, Math.round(s * 1000));
}
function metaChanged(prev, meta) {
  return !!(meta && meta.generated_at && meta.generated_at !== prev);
}
function shellOutdated(shellVersion, data) {
  return !!(shellVersion && data && data.shell_version && data.shell_version !== shellVersion);
}
function quotaCanUseGzip(url) {
  return typeof location !== 'undefined' && typeof DecompressionStream === 'function'
    && typeof Response === 'function' && /\.json$/i.test(String(url || ''));
}

async function quotaFetchJson(fetchImpl, url, signal) {
  const response = await fetchImpl(url, { cache: 'no-cache', signal });
  if (response.status === 404) return { __missing: true };
  if (!response.ok) throw new Error(url + ' ' + response.status);
  return response.json();
}

async function quotaFetchData(fetchImpl, url, initial, signal) {
  if (quotaCanUseGzip(url)) {
    const options = initial ? { mode: 'cors', credentials: 'same-origin' } : { cache: 'no-cache' };
    try {
      const response = await fetchImpl(url + '.gz', { ...options, signal });
      if (response.ok && response.body) {
        return await new Response(response.body.pipeThrough(new DecompressionStream('gzip'))).json();
      }
    } catch (_) { /* Older static mirrors may only have the JSON file. */ }
  }
  return quotaFetchJson(fetchImpl, url, signal);
}

// Called in the head so the requested view's data can travel with the shell.
function prepareQuotaEntry(dataUrl, snapshotUrl, libraryUrl) {
  const subscriptions = location.hash === '#subscriptions';
  let library;
  function loadLibrary() {
    return library ||= new Promise(resolve => {
      const script = document.createElement('script');
      script.src = libraryUrl;
      script.onload = script.onerror = resolve;
      document.head.append(script);
    });
  }
  if (!subscriptions) {
    if (quotaCanUseGzip(dataUrl)) {
      const preload = document.createElement('link');
      preload.rel = 'preload';
      preload.as = 'fetch';
      preload.crossOrigin = 'anonymous';
      preload.href = dataUrl + '.gz';
      document.head.append(preload);
    }
    loadLibrary();
  }
  const timeout = typeof AbortSignal !== 'undefined' && AbortSignal.timeout?.(2000);
  const snapshot = subscriptions
    ? quotaFetchData(fetch, snapshotUrl, true, timeout || undefined).catch(() => null)
    : null;
  return { snapshot, loadLibrary };
}

async function showQuotaEntry(snapshot, shellVersion) {
  const data = await snapshot;
  if (location.hash !== '#subscriptions' || data?.shell_version !== shellVersion
      || !data.sanity_check?.timeline || !data.sanity_check.billing
      || !data.sanity_check.proportions || !Array.isArray(data.panels)) return;
  if (document.readyState === 'loading') {
    await new Promise(resolve => document.addEventListener('DOMContentLoaded', resolve, { once: true }));
  }
  if (location.hash !== '#subscriptions') return;
  quotaNavigationLoadSubscriptions(data);
  // Give the populated timeline a frame before starting the chart download.
  if (!document.hidden) {
    await new Promise(resolve => {
      const timeout = setTimeout(resolve, 100);
      requestAnimationFrame(() => requestAnimationFrame(() => { clearTimeout(timeout); resolve(); }));
    });
  }
}

function startQuotaDashboard(entry, opts) {
  const poller = createLivePoller({
    ...opts,
    onData: data => entry.loadLibrary().then(() => opts.onData(data)),
  });
  const history = showQuotaEntry(entry.snapshot, opts.shellVersion).catch(() => {}).then(() => {
    entry.loadLibrary();
    return poller.start();
  });
  window.quotaHistoryReady = history.catch(opts.onError);
  window.quotaRefresh = () => window.quotaHistoryReady.then(() => poller.refresh());
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) window.quotaHistoryReady.then(() => poller.wake());
  });
}

function createLivePoller(opts) {
  // opts: fetchImpl, metaUrl, dataUrl, shellVersion, onData(data, {initial}),
  //       onOutdated(), isBusy() (dialog open), hidden() (tab in background),
  //       pingUrl (optional viewer heartbeat for on-demand local dash),
  //       fallbackMs, setTimeoutImpl / clearTimeoutImpl (tests)
  var fetchImpl = opts.fetchImpl;
  var setT = opts.setTimeoutImpl || function (fn, ms) { return setTimeout(fn, ms); };
  var clearT = opts.clearTimeoutImpl || function (id) { clearTimeout(id); };
  var seen = null, timer = null, stopped = false, outdated = false;
  var delay = opts.fallbackMs || 15000;
  var pingDisabled = !opts.pingUrl;
  var fastMs = opts.fastRefreshMs || 4000;
  var fastNext = false;

  function sendPing() {
    if (pingDisabled || (opts.hidden && opts.hidden())) return Promise.resolve(null);
    return fetchImpl(opts.pingUrl, { cache: 'no-store' }).then(function (r) {
      var type = (r.headers && r.headers.get && r.headers.get('content-type')) || '';
      // http://quotas/ used to answer /api/ping with live.html and HTTP 200.
      if (r.status === 404 || r.status === 405 || !r.ok || type.indexOf('application/json') < 0) {
        pingDisabled = true;
        return null;
      }
      return r.json().catch(function () { pingDisabled = true; return null; });
    }).then(function (p) {
      if (p && (p.refreshing || p.dirty)) fastNext = true;
      return p;
    }).catch(function () { return null; });
  }
  function loadData(initial) {
    return quotaFetchData(fetchImpl, opts.dataUrl, initial).then(async function (d) {
      if (d.__missing) throw new Error(opts.dataUrl + ' missing');
      if (shellOutdated(opts.shellVersion, d)) outdated = true;
      await opts.onData(d, { initial: initial });
      return d;
    });
  }
  function readMeta() {
    return quotaFetchJson(fetchImpl, opts.metaUrl).then(function (m) {
      if (m.__missing) { stopped = true; return null; }
      delay = pollDelayMs(m, delay);
      return m;
    });
  }
  function maybeReload() {
    if (!outdated) return false;
    if (opts.isBusy && opts.isBusy()) return false;
    if (opts.onOutdated) opts.onOutdated();
    return true;
  }
  function schedule() {
    if (stopped) return;
    clearT(timer);
    var nextDelay = fastNext ? Math.min(delay, fastMs) : delay;
    fastNext = false;
    timer = setT(tick, nextDelay);
  }
  function tick() {
    if (opts.hidden && opts.hidden()) { schedule(); return Promise.resolve(false); }
    var changed = false;
    return sendPing().then(function () {
      return readMeta();
    }).then(function (m) {
      if (!m) return;
      changed = metaChanged(seen, m);
      if (changed) {
        fastNext = false;
        return loadData(false).then(function () { seen = m.generated_at; });
      }
    }).catch(function () {}).then(function () {
      maybeReload();
      schedule();
      return changed;
    });
  }
  function start() {
    // meta first: a regeneration landing between the two fetches is then
    // caught on the next tick instead of waiting for the one after
    var ping = sendPing();
    var meta = readMeta().then(function (m) { if (m) seen = m.generated_at || null; }).catch(function () {});
    var data = loadData(true);
    return Promise.allSettled([ping, meta, data]).then(function (r) {
      if (r[2].status === 'rejected') {
        seen = null;
        throw r[2].reason;
      }
      maybeReload();
      return r[2].value;
    }).finally(schedule);
  }
  function refresh() {
    return loadData(false).then(function (d) { maybeReload(); return d; });
  }
  function wake() {
    if (stopped) return Promise.resolve(false);
    clearT(timer);
    return tick();
  }
  function stop() { stopped = true; clearT(timer); }
  return { start: start, refresh: refresh, wake: wake, stop: stop,
           _state: function () { return { seen: seen, delay: delay, stopped: stopped, outdated: outdated, pingDisabled: pingDisabled }; } };
}
