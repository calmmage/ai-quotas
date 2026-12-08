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

  function getJson(url) {
    return fetchImpl(url, { cache: 'no-cache' }).then(function (r) {
      if (r.status === 404) return { __missing: true };
      if (!r.ok) throw new Error(url + ' ' + r.status);
      return r.json();
    });
  }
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
  function canUseGz(url) {
    if (typeof location === 'undefined' || typeof DecompressionStream !== 'function' || typeof Response !== 'function') return false;
    return /\.json$/i.test(String(url || ''));
  }
  function getDataJson(url, initial) {
    if (!canUseGz(url)) return getJson(url);
    var reqOpts = initial ? { mode: 'cors', credentials: 'same-origin' } : { cache: 'no-cache' };
    return fetchImpl(url + '.gz', reqOpts).then(function (r) {
      if (!r.ok || !r.body) return getJson(url);
      return new Response(r.body.pipeThrough(new DecompressionStream('gzip'))).json();
    }).catch(function () { return getJson(url); });
  }
  function loadData(initial) {
    return getDataJson(opts.dataUrl, initial).then(function (d) {
      if (d.__missing) throw new Error(opts.dataUrl + ' missing');
      if (shellOutdated(opts.shellVersion, d)) outdated = true;
      opts.onData(d, { initial: initial });
      return d;
    });
  }
  function readMeta() {
    return getJson(opts.metaUrl).then(function (m) {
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
      seen = m.generated_at || seen;
      if (changed) {
        fastNext = false;
        return loadData(false);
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
    return Promise.all([ping, meta, data]).then(function (r) { maybeReload(); schedule(); return r[2]; });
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
