"""Local live viewer for generated plot dashboards.

Stdlib only at import time. ``generate_plots`` (optional plot extras) is imported
inside ``run_dash`` so ``make_server`` stays usable in tests without pandas.
"""

from __future__ import annotations

import email.utils
import html
import json
import secrets
import sqlite3
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from functools import partial
from importlib.resources import files
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ai_quotas.notify import env_or_dotenv, hc_interval, heartbeat_due, ping_role
from ai_quotas.storage import fingerprint
from ai_quotas import subscriptions, api_tracking, config, google_billing

# Loopback unless asked: a container hub sets AI_QUOTAS_DASH_HOST=0.0.0.0 and
# publishes the port on the host's loopback (deploy/docker/compose.example.yaml).
HOST = (os.environ.get("AI_QUOTAS_DASH_HOST") or "").strip() or "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_INTERVAL = 15.0
# 30 min, not 60. quota-freshness fails when rendered samples are older than
# 120 min. A sample can already be ~30 min old when an idle regen publishes it,
# so a 60 min floor leaves one failed regen over the limit. Failures retry sooner.
DEFAULT_IDLE_INTERVAL = 1800.0
IDLE_RETRY_S = 180.0
DEFAULT_VIEWER_TTL = 120.0
IDLE_CODE_CHECK_S = 300.0
WORKER_TIMEOUT_S = 180.0
ENV_IDLE_INTERVAL = "AI_QUOTAS_DASH_IDLE_INTERVAL"
ENV_VIEWER_TTL = "AI_QUOTAS_DASH_VIEWER_TTL"
ENV_IN_PROCESS = "AI_QUOTAS_DASH_IN_PROCESS"
HEALTH_PROBE_UA = "Calm-Health/"
LIVE_NAME = "live.html"
INDEX_NAME = "00_INDEX.html"
META_NAME = "meta.json"
# A read-only mirror (adr 0025 §10) shows "stale" once the newest stamp is older
# than this. Samples land every 30 min; 2 h tolerates a short sleep of the Mac.
STALE_AFTER_S = 2 * 3600
HOOK_TIMEOUT = 60.0
# Manual "Check now" on a stale card. These three are the ones the button offers.
CHECK_PROVIDERS = ("claude", "codex", "grok")
# One probe per login per ten minutes, whoever asks. A page view must not
# hit the vendor again while the last reading is still fresh.
PROBE_INTERVAL_S = 600.0
# Loopback and local nginx aliases allowed to trigger local browser reset checks.
LOCAL_RESET_HOSTS = frozenset({"localhost", "127.0.0.1", "home", "quotas", "simple"})
# checks at once; the second waits for the first instead of failing. Stays
# under the page's 45 s request timeout.
SAMPLE_WAIT_S = 30.0

# Client-side stale logic for live.html (plain functions; tests run it under node).
# The plots sit in this page's iframe, so this page's viewport tag decides the
# phone or desktop width (Safari "Request Desktop Website", the header toggle).
VIEW_MODE_JS = files("ai_quotas.plots.static").joinpath("view_mode.js").read_text(encoding="utf-8")

STALE_JS = """\
var MONTHS=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
function pad2(n){return (n<10?"0":"")+n;}
function fmtStamp(d){return pad2(d.getDate())+" "+MONTHS[d.getMonth()]+" "+d.getFullYear()+" "+pad2(d.getHours())+":"+pad2(d.getMinutes());}
function staleState(iso,nowMs,maxAgeMs){var t=Date.parse(iso);if(isNaN(t)){return {stale:false,text:""};}return {stale:(nowMs-t)>maxAgeMs,text:"plots generated "+fmtStamp(new Date(t))+" \u00b7 stale"};}
"""


class DashHandler(SimpleHTTPRequestHandler):
    """Serve a plots directory. ``/`` → ``live.html``.

    Files go out ``Cache-Control: no-cache``: the browser keeps them and
    revalidates with ``If-Modified-Since``, getting a 304 until the dash
    regenerates. A ``<file>.gz`` sibling (``generate_plots`` writes one next to
    the shells and ``panels.json``) is served as-is to gzip-capable clients.
    API responses are ``no-store``.
    """

    _cache = "no-cache"

    def end_headers(self) -> None:
        self.send_header("Cache-Control", self._cache)
        if self._cache == "no-cache":
            self.send_header("Vary", "Accept-Encoding")
        super().end_headers()

    def do_GET(self) -> None:  # noqa: N802 — stdlib name
        route = self.path.split("?", 1)[0]
        # Metadata probes and unattended billing capture also GET this server.
        # Only page navigation and the two visible-page polls indicate a viewer.
        if route.endswith(("/", ".html")) or route in {"/squares", "/api/ping", "/api/squares"}:
            _mark_viewer(self.server, self.headers.get("User-Agent", ""))
        if route == "/api/ping":
            self._json(200, {
                "ok": True,
                "viewer_active": _is_viewer_active(self.server),
                "refreshing": bool(getattr(self.server, "regen_in_progress", False)),
                "dirty": _samples_dirty(self.server),
                "generated_at": getattr(self.server, "last_generated_at", None),
            })
            return
        if route in ("/squares", "/squares/"):
            from ai_quotas.squares_web import squares_html_bytes

            body = squares_html_bytes()
            self._cache = "no-store"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if route == "/api/squares":
            from ai_quotas.squares_web import read_squares_snapshot

            qs = parse_qs(urlsplit(self.path).query)
            include_all = qs.get("all", [""])[0] in ("1", "true", "yes")
            payload = read_squares_snapshot(Path(self.directory), include_all=include_all)
            if payload is None:
                self._json(503, {"error": "Squares snapshot is not ready"})
                return
            self.server.squares_refresh.apply_warnings(payload)
            payload["can_refresh"] = True
            payload["refresh_token"] = self.server.settings_token
            self._json(200, payload)
            return
        if route == "/api/ui-events":
            with self.server.ui_events_lock:
                events = list(self.server.ui_events)
            self._json(200, {"events": events})
            return
        if route == "/api/google-billing":
            self._google_billing(save=False)
            return
        if route == "/api/reset-check":
            from ai_quotas.claude_reset_worker import profiles

            account = parse_qs(urlsplit(self.path).query).get("account", [""])[0]
            if not self._can_check_resets(account):
                self._json(403, {"error": "Reset checks require a configured account on the local dashboard."})
                return
            key = account.lower()
            with self.server.reset_lock:
                job = dict(self.server.reset_jobs.get(key, {}))
                extra = (
                    {"accounts": list(profiles()), "jobs": {k: dict(v) for k, v in self.server.reset_jobs.items()}}
                    if key == "all"
                    else {}
                )
            self._json(200, {"token": self.server.settings_token, "job": job, **extra})
            return
        if route == "/api/tracking":
            try:
                panels = json.loads((Path(self.directory) / "panels.json").read_text()).get("panels", [])
                self._json(200, {"token": self.server.settings_token, "tracking": api_tracking.snapshot(panels)})
            except (OSError, ValueError):
                self._json(503, {"error": "Account observations are unavailable"})
            return
        if route == "/api/sample":
            self._cache = "no-store"
            self._json(200, {"token": self.server.settings_token, "providers": list(CHECK_PROVIDERS)})
            return
        if route == "/api/subscriptions":
            try:
                with self.server.settings_lock:
                    config = subscriptions.load_config()
                    views = {provider: {**view, **subscriptions.resolve(provider, view.get("plan"), config),
                                        "entry": subscriptions.entry_for(config, provider, view.get("plan")),
                                        # Per reported plan: the form for a work account edits its own plan.
                                        "by_plan": {plan: {**subscriptions.resolve(provider, plan, config),
                                                           "entry": subscriptions.entry_for(config, provider, plan)}
                                                    for plan in self._reported_plans(view)}}
                             for provider, view in self._subscription_views().items()}
                    self._json(200, {"token": self.server.settings_token,
                                     "providers": views,
                                     "config": config,
                                     "writable": os.environ.get(subscriptions.ENV_JSON) is None})
            except (OSError, ValueError):
                self._json(503, {"error": "Subscription settings are temporarily unavailable."})
            return
        if self.path.split("?", 1)[0] in ("/", ""):
            self.send_response(302)
            self.send_header("Location", f"/{LIVE_NAME}")
            self.end_headers()
            return
        path = self.translate_path(self.path)
        if os.path.isfile(path) and self._send_precompressed(path):
            return
        super().do_GET()

    def _send_precompressed(self, path: str) -> bool:
        """Serve ``path.gz`` when the client accepts gzip. False = fall through."""
        if "gzip" not in self.headers.get("Accept-Encoding", ""):
            return False
        gz = path + ".gz"
        try:
            st_gz = os.stat(gz)
            st = os.stat(path)
        except OSError:
            return False
        if int(st_gz.st_mtime) < int(st.st_mtime):
            return False  # original rewritten after its .gz: never serve stale bytes
        if self._not_modified(st.st_mtime):
            self.send_response(304)
            self.end_headers()
            return True
        with open(gz, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", self.date_time_string(st.st_mtime))
        self.end_headers()
        self.wfile.write(body)
        return True

    def _not_modified(self, mtime: float) -> bool:
        """Same rule as ``SimpleHTTPRequestHandler.send_head`` (second precision)."""
        ims = self.headers.get("If-Modified-Since")
        if not ims or self.headers.get("If-None-Match"):
            return False
        try:
            since = email.utils.parsedate_to_datetime(ims)
        except (TypeError, IndexError, OverflowError, ValueError):
            return False
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        last = datetime.fromtimestamp(mtime, timezone.utc).replace(microsecond=0)
        return last <= since

    def _subscription_views(self):
        return json.loads((Path(self.directory) / "subscriptions-view.json").read_text())

    @staticmethod
    def _reported_plans(view: dict) -> list[str]:
        """Plans accounts of one provider report now; the primary's first."""
        plans = [view.get("plan"), *(view.get("plans") or [])]
        return list(dict.fromkeys(p for p in plans if isinstance(p, str) and p))

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self._cache = "no-store"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        """Same-origin plus the token from GET. The server is loopback-only."""
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != (self.headers.get("Host") or ""):
            return False
        return secrets.compare_digest(
            self.headers.get("X-Quota-Token", ""), self.server.settings_token
        )

    def _public_sample_row(self, row: dict) -> dict:
        reason = row.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            reason = None
        elif len(reason) > 180:
            reason = reason[:177] + "..."
        used = row.get("used_percent")
        try:
            used = None if used is None else round(float(used), 2)
        except (TypeError, ValueError):
            used = None
        return {
            "provider": row.get("provider"),
            "window": row.get("window"),
            "status": row.get("status") or "error",
            "used_percent": used,
            "resets_at": row.get("resets_at") if isinstance(row.get("resets_at"), str) else None,
            "reason": reason,
            "account": row.get("account") if isinstance(row.get("account"), str) else None,
        }

    def _sample_body(self, provider: str, rows: list, *, cached: bool) -> dict:
        return {
            "provider": provider,
            "cached": cached,
            "rows": [self._public_sample_row(r) for r in rows if isinstance(r, dict)],
        }

    def _post_sample(self) -> None:
        """Probe one provider and wake the plot loop so the card can redraw."""
        if not self._authorized():
            self._json(403, {"error": "Reload the dashboard before checking usage."})
            return
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": "Expected JSON"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError("Invalid request size")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected an object")
            provider = data.get("provider")
            if provider not in CHECK_PROVIDERS:
                raise ValueError("Unknown provider")
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc) or "Invalid check request"})
            return
        hit, cached_rows = _fresh_probe(self.server, provider)
        if hit:
            self._json(200, self._sample_body(provider, cached_rows, cached=True))
            return
        if not self.server.sample_lock.acquire(timeout=self.server.sample_wait_s):
            self._json(409, {"error": "Another usage check is still running. Try again in a minute."})
            return
        fresh = False
        try:
            hit, cached_rows = _fresh_probe(self.server, provider)
            if hit:
                rows = cached_rows
            else:
                fn = self.server.sample_provider
                rows = fn(provider) if fn is not None else _sample_provider(provider)
                if not isinstance(rows, list):
                    raise TypeError("sample returned non-list")
                _remember_probe(self.server, provider, rows)
                fresh = True
        except Exception as exc:
            print(f"sample {provider} failed: {exc}", file=sys.stderr)
            self._json(500, {"error": "Usage check failed."})
            return
        finally:
            self.server.sample_lock.release()
        if fresh:
            self.server.settings_changed.set()
        self._json(200, self._sample_body(provider, rows, cached=not fresh))

    def _can_check_resets(self, account: str) -> bool:
        from ai_quotas.claude_reset_worker import is_configured, profiles

        # Browser control is available only on the local dashboard and its live database.
        host = (self.headers.get("Host") or "").partition(":")[0].lower()
        if not (
            self.server.reset_checks_enabled
            and host in self.server.reset_hosts
            and self.client_address[0] == "127.0.0.1"
            and isinstance(account, str)
        ):
            return False
        if account.lower() == "all":
            return bool(profiles())
        return is_configured(account)

    def _post_reset_check(self):
        # The configured Mac editor may proxy to loopback with a rewritten Host.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        allowed_origins = {self.server.reset_editor_origin}
        if host.partition(":")[0].lower() in LOCAL_RESET_HOSTS:
            allowed_origins.add(f"http://{host}")
        if (origin and origin not in allowed_origins) or not secrets.compare_digest(
                self.headers.get("X-Quota-Token", ""), self.server.settings_token):
            self._json(403, {"error": "Reload the local dashboard to check resets."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < size <= 1024:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict) or set(data) != {"account"}:
                raise ValueError
            account = data["account"]
        except (TypeError, ValueError):
            self._json(400, {"error": "Expected a Claude account."})
            return
        if not self._can_check_resets(account):
            self._json(403, {"error": "This account has no local reset check."})
            return
        account = account.lower()
        server = self.server

        with server.reset_lock:
            if not server.reset_jobs.get(account, {}).get("running"):
                server.reset_jobs[account] = {"running": True}
                threading.Thread(target=_run_reset_check, args=(server, account),
                                 name="claude-reset-check", daemon=True).start()
        self._json(202, {"account": account, "running": True})

    def _google_billing(self, *, save):
        if save and not self._authorized():
            self._json(403, {"error": "Reload the dashboard before saving."})
            return
        try:
            account = parse_qs(urlsplit(self.path).query).get("account", [""])[0].lower()
            panels = json.loads((Path(self.directory) / "panels.json").read_text())["panels"]
            if not account or not any(p.get("provider") == "agy" and
                                      (p.get("account") or (p.get("source") or {}).get("account") or "").lower() == account
                                      for p in panels):
                raise ValueError("Unknown Google account.")
            with self.server.settings_lock:
                if not save:
                    self._json(200, {"billing": config.google_ai_billing(account),
                                     "token": self.server.settings_token})
                    return
                size = int(self.headers.get("Content-Length", "0"))
                if self.headers.get_content_type() != "application/json" or not 0 < size <= 8192:
                    raise ValueError("Expected billing settings as JSON.")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict) or "expected" not in data or not isinstance(data.get("billing"), dict):
                    raise ValueError("Invalid billing settings.")
                billing = google_billing.save(account, data["expected"], data["billing"])
            self.server.settings_changed.set()
            self._json(200, {"saved": True, "billing": billing})
        except google_billing.BillingConflict as exc:
            self._json(409, {"error": str(exc)})
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            self._json(400, {"error": str(exc)})
        except OSError:
            self._json(503, {"error": "Account billing settings are unavailable."})

    def _post_squares_refresh(self) -> None:
        if not self._authorized():
            self._json(403, {"error": "Reload the page before refreshing."})
            return
        from ai_quotas.paths import database_path

        qs = parse_qs(urlsplit(self.path).query)
        include_all = qs.get("all", [""])[0] in ("1", "true", "yes")
        db = Path(getattr(self.server, "samples_path", None) or database_path())
        try:
            payload = self.server.squares_refresh.recheck(db, include_all=include_all)
        except BlockingIOError:
            self._json(409, {"error": "Recheck already in progress."})
            return
        self.server.settings_changed.set()
        failed = [f"{sq.get('provider')}/{sq.get('label')}: {sq['recheck_warning']}"
                  for sq in payload.get("squares", []) if sq.get("recheck_warning")]
        print(f"{datetime.now().isoformat(timespec='seconds')} squares recheck: "
              f"{len(payload.get('squares', [])) - len(failed)} ok, {len(failed)} failed"
              + ("".join(f"\n  ! {line}" for line in failed)), file=sys.stderr, flush=True)
        payload["can_refresh"] = True
        payload["refresh_token"] = self.server.settings_token
        self._json(200, payload)

    def _post_ui_event(self) -> None:
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != (self.headers.get("Host") or ""):
            self._json(403, {"error": "Cross-origin UI event rejected."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2048:
                raise ValueError("Invalid event size")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object")
            event = str(data.get("event") or "").strip()[:64]
            if not event:
                raise ValueError("Missing event name")
            target = str(data.get("target") or "").strip()[:120]
            detail = str(data.get("detail") or "").strip()[:240]
            ok = bool(data.get("ok", True))
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            stamp = datetime.now().isoformat(timespec="seconds")
            self._record_ui_event({"ts": stamp, "event": "rejected", "target": "api/ui-event", "detail": str(exc)[:240], "ok": False})
            self._json(400, {"ok": False, "error": str(exc)})
            return
        stamp = datetime.now().isoformat(timespec="seconds")
        entry = {"ts": stamp, "event": event, "target": target, "detail": detail, "ok": ok}
        self._record_ui_event(entry)
        self._json(200, {"ok": True, "logged": True, "event": entry})

    def _record_ui_event(self, entry: dict) -> None:
        with self.server.ui_events_lock:
            self.server.ui_events.append(entry)
            if len(self.server.ui_events) > 100:
                del self.server.ui_events[:-100]
            log_path = getattr(self.server, "ui_events_path", None)
            if log_path:
                try:
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    with log_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                except OSError:
                    pass
        print(
            f"{entry['ts']} ui-event {entry['event']} target={entry['target'] or '-'} ok={str(entry['ok']).lower()}"
            + (f" {entry['detail']}" if entry["detail"] else ""),
            file=sys.stderr,
            flush=True,
        )

    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/ui-event":
            self._post_ui_event()
            return
        if path == "/api/squares/refresh":
            self._post_squares_refresh()
            return
        if path == "/api/google-billing":
            self._google_billing(save=True)
            return
        if path == "/api/reset-check":
            self._post_reset_check()
            return
        if path == "/api/tracking":
            if not self._authorized():
                self._json(403, {"error": "Reload the local editor before saving"})
                return
            if self.headers.get_content_type() != "application/json":
                self._json(415, {"error": "Expected a JSON record"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise ValueError("Invalid record size")
                data = json.loads(self.rfile.read(size))
                with self.server.settings_lock:
                    panels = json.loads((Path(self.directory) / "panels.json").read_text()).get("panels", [])
                    known = {(p.get("provider"), p.get("account") or (p.get("source") or {}).get("account")) for p in panels}
                    captured = self.headers.get("X-Quota-Observation-Source") == "provider-billing"
                    api_tracking.record(data, known_accounts=known, source="provider-billing" if captured else "user")
                    tracking = api_tracking.snapshot(panels)
                # Publish on the next eligible pass; a write during generation
                # stays pending for the following pass.
                self.server.tracking_changed.set()
                if _is_viewer_active(self.server):
                    self.server.wake_event.set()
                self._json(200, {"saved": True, "tracking": tracking})
            except (ValueError, TypeError, KeyError) as e:
                self._json(400, {"error": str(e)})
            except (OSError, sqlite3.Error):
                self._json(500, {"error": "Could not save the API record"})
            return
        if path == "/api/sample":
            self._post_sample()
            return
        if path != "/api/subscriptions":
            self._json(404, {"error": "Unknown endpoint"})
            return
        if not self._authorized():
            self._json(403, {"error": "Reload the dashboard before saving settings."})
            return
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": "Expected JSON settings"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8192:
                raise ValueError("Invalid settings size")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected settings object")
            with self.server.settings_lock:
                provider = data.get("provider")
                views = self._subscription_views()
                if not isinstance(provider, str) or provider not in views:
                    raise ValueError("Unknown provider")
                plan = data.get("plan") or ""
                reported = self._reported_plans(views[provider])
                known = plan in reported or (not plan and not views[provider].get("plan"))
                expected = subscriptions.entry_for(subscriptions.load_config(), provider, plan)
                if not known or data.get("expected") != expected:
                    print(f"subscription save refused {provider} plan={plan!r} "
                          f"(reported {reported}, saved entry changed: {data.get('expected') != expected})",
                          file=sys.stderr)
                    self._json(409, {"error": "Settings or reported plan changed. Close and reopen this form."})
                    return
                where = subscriptions.configure(provider, plan, data.get("monthly_usd"),
                                                data.get("regular_allocations"), data.get("included_resets"))
                saved_config = subscriptions.entry_for(subscriptions.load_config(), provider, plan)
                if saved_config is None:
                    raise OSError("saved entry did not read back")
                # The price this plan resolves to now: the form's immediate check.
                applied = subscriptions.resolve(provider, plan or None)
            print(f"subscription saved {provider} plan={plan!r} ${saved_config['monthly_usd']:g}/month → {where}",
                  file=sys.stderr)
            self.server.settings_changed.set()
            self._json(200, {"saved": True, "config": saved_config, "applied": applied})
        except (ValueError, TypeError, KeyError) as e:
            print(f"subscription save rejected: {e}", file=sys.stderr)
            self._json(400, {"error": str(e)})
        except OSError as e:
            print(f"subscription save failed: {e}", file=sys.stderr)
            self._json(500, {"error": "Could not save subscription settings. Check configuration file permissions."})

    def log_message(self, fmt: str, *args) -> None:
        stamp = datetime.now().isoformat(timespec="seconds")
        sys.stderr.write(f"{stamp} {self.address_string()} - {fmt % args}\n")


def _run_reset_check(server, account: str) -> None:
    """Run one reset check in the background; log and publish its result."""
    from ai_quotas.claude_reset_worker import check, check_all

    if account == "all":
        try:
            results = check_all(force=True)
        except Exception as exc:
            _log_reset("all", {"status": "error", "error": f"{type(exc).__name__}: {exc}"})
            results = {}
        for acct, res in results.items():
            _log_reset(acct, res)
        with server.reset_lock:
            for acct, res in results.items():
                server.reset_jobs[acct] = {"running": False, "result": res}
            server.reset_jobs["all"] = {"running": False, "results": results}
            server.reset_finished = time.monotonic()
        server.settings_changed.set()
        return
    try:
        result = check(account)
    except Exception as exc:
        result = {"account": account, "status": "error", "error": "Reset check failed."}
        _log_reset(account, {"status": "error", "error": f"{type(exc).__name__}: {exc}"})
    else:
        _log_reset(account, result)
    with server.reset_lock:
        server.reset_jobs[account] = {"running": False, "result": result}
        server.reset_finished = time.monotonic()
    server.settings_changed.set()


def _log_reset(account: str, result: dict) -> None:
    """One line per finished reset check: what was asked, what came back and why."""
    stamp = datetime.now().isoformat(timespec="seconds")
    detail = result.get("error") or result.get("checked_at") or ""
    print(f"{stamp} reset-check {account}: {result.get('status', '?')} {detail}"[:600],
          file=sys.stderr, flush=True)


def _sample_provider(provider: str) -> list:
    """Live probe for one provider. Tests replace this on the server."""
    from ai_quotas.collector import sample_now

    return sample_now(providers=(provider,))


def samples_mtime(path: Path):
    """Compatibility name: return a change token for JSONL or SQLite samples."""
    return fingerprint(path, kind="samples")


LIVE_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<script>
__VIEW_MODE_JS__
</script>
<meta name="generated-at" content="__GENERATED_AT__"/>
<title>ai-quotas · live</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2064%2064%22%20shape-rendering%3D%22crispEdges%22%3E%3Crect%20width%3D%2264%22%20height%3D%2264%22%20rx%3D%2212%22%20fill%3D%22%2313171c%22%2F%3E%3Cg%20fill%3D%22%239b8cff%22%3E%3Crect%20x%3D%2236%22%20y%3D%2212%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2212%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2236%22%20y%3D%2216%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2216%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2224%22%20y%3D%2220%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2228%22%20y%3D%2220%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2236%22%20y%3D%2220%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2220%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2224%22%20y%3D%2224%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2228%22%20y%3D%2224%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2236%22%20y%3D%2224%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2224%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2212%22%20y%3D%2228%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2216%22%20y%3D%2228%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2224%22%20y%3D%2228%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2228%22%20y%3D%2228%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2236%22%20y%3D%2228%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2228%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2212%22%20y%3D%2232%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2216%22%20y%3D%2232%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2224%22%20y%3D%2232%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2228%22%20y%3D%2232%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2236%22%20y%3D%2232%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2232%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2248%22%20y%3D%2232%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2252%22%20y%3D%2232%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2212%22%20y%3D%2236%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2216%22%20y%3D%2236%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2224%22%20y%3D%2236%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2228%22%20y%3D%2236%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2236%22%20y%3D%2236%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2236%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2248%22%20y%3D%2236%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2252%22%20y%3D%2236%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2212%22%20y%3D%2240%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2216%22%20y%3D%2240%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2224%22%20y%3D%2240%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2228%22%20y%3D%2240%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2236%22%20y%3D%2240%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2240%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2248%22%20y%3D%2240%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2252%22%20y%3D%2240%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%228%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2212%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2216%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2220%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2224%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2228%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2232%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2236%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2240%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2244%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2248%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3Crect%20x%3D%2252%22%20y%3D%2244%22%20width%3D%224%22%20height%3D%224%22%2F%3E%3C%2Fg%3E%3C%2Fsvg%3E" />
<style>
html,body{margin:0;height:100%;background:#fafafa}
body{display:flex;flex-direction:column}
#stale{display:none;font:12px system-ui,sans-serif;padding:4px 10px;background:#fff3cd;color:#5c4400;border-bottom:1px solid #e6c85a}
#stale.on{display:block}
html.night #stale{background:#3a2f00;color:#f3d77a;border-color:#6b5300}
iframe{border:0;width:100%;flex:1;min-height:0}
</style>
</head>
<body>
<div id="stale" data-stale-after="__STALE_AFTER__"></div>
<iframe id="plot" title="ai-quotas plots"></iframe>
<script>
__STALE_JS__
(function () {
  var phone = document.documentElement.dataset.view === "phone";
  var night = localStorage.getItem("quota-theme") === "night";
  document.documentElement.classList.toggle("night", phone || night);
  document.documentElement.style.background = phone ? "#0b0e14" : (night ? "#111318" : "#fafafa");
  document.getElementById("plot").src = phone
    ? "squares/index.html" + location.hash
    : (night ? "10_uplot/index.html" + location.hash : "03_plotly/index.html" + location.hash);
  var bar = document.getElementById("stale");
  var meta = document.querySelector('meta[name="generated-at"]');
  var iso = meta ? meta.content : "";
  var maxAge = (parseInt(bar.getAttribute("data-stale-after"), 10) || 7200) * 1000;
  function render() {
    var s = staleState(iso, Date.now(), maxAge);
    bar.textContent = s.text;
    bar.className = s.stale ? "on" : "";
  }
  var pingOff = false;
  function ping() {
    if (pingOff || document.hidden) return;
    try {
      fetch("api/ping", {cache: "no-store"})
        .then(function (r) {
          var type = (r.headers.get("content-type") || "");
          if (r.status === 404 || r.status === 405 || type.indexOf("application/json") < 0) pingOff = true;
        })
        .catch(function () {});
    } catch (e) {}
  }
  function refresh() {
    ping();
    try {
      fetch("meta.json", {cache: "no-store"})
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (j) { if (j && j.generated_at) { iso = j.generated_at; } render(); })
        .catch(render);
    } catch (e) { render(); }
  }
  render();
  ping();
  document.addEventListener("visibilitychange", function () { if (!document.hidden) ping(); });
  setInterval(refresh, 60000);
})();
</script>
</body>
__PAGE_CHAT__
</html>
"""


def page_chat_tag() -> str:
    """Owner opt-in only. Portable output contains no owner URL or paths."""
    if sys.platform != "darwin" or os.environ.get("AI_QUOTAS_PAGE_CHAT") != "1":
        return ""
    url = os.environ.get("AI_QUOTAS_PAGE_CHAT_URL", "").strip()
    code = os.environ.get("AI_QUOTAS_PAGE_CHAT_CODE", "").strip()
    data = os.environ.get("AI_QUOTAS_PAGE_CHAT_DATA", "").strip()
    if urlsplit(url).scheme != "https" or not urlsplit(url).netloc or not code or not data:
        return ""
    attrs = {"src": url, "data-code": code, "data-data": data}
    return '<script defer data-page-chat ' + ' '.join(
        f'{key}="{html.escape(value, quote=True)}"' for key, value in attrs.items()
    ) + '></script>'


def utc_stamp(now: datetime | None = None) -> str:
    """``YYYY-MM-DDTHH:MM:SSZ`` (second precision, always UTC)."""
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_meta(
    out_dir: Path,
    *,
    generated_at: str,
    stale_after_s: int = STALE_AFTER_S,
    interval: float,
    sampled_at: str | None = None,
) -> Path:
    """``meta.json`` next to the plots — the machine-readable freshness stamp a
    mirror or monitor reads (adr 0025 §10). Stable keys: ``generated_at``
    (UTC ISO), ``stale_after_s``, ``poll_interval_s``, ``host``, ``producer``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / META_NAME
    payload = {
        "generated_at": generated_at,
        "sampled_at": sampled_at,
        "stale_after_s": int(stale_after_s),
        "poll_interval_s": float(interval),
        "host": socket.gethostname(),
        "producer": "ai-quotas dash",
    }
    _write_atomic(path, json.dumps(payload, indent=1) + "\n")
    return path


def write_live_page(
    out_dir: Path,
    *,
    interval: float,
    generated_at: str | None = None,
    stale_after_s: int = STALE_AFTER_S,
) -> Path:
    """Thin wrapper that frames the plot (day=Plotly, night=uPlot).

    The engine pages poll ``meta.json`` themselves and redraw in place when
    ``generated_at`` changes (see ``static/live_refresh.js``); nothing reloads,
    so the wrapper never kicks the iframe back to the landing plot.
    ``interval`` is accepted so the CLI/docs stay aligned; the wrapper does not
    use it — the pages read ``poll_interval_s`` from ``meta.json``.

    Carries ``<meta name="generated-at">`` and a banner that appears only when
    the stamp is older than ``stale_after_s`` (re-checked every minute against
    ``meta.json`` so a mirror tab un-stales when the producer is back).
    """
    del interval
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / LIVE_NAME
    html = (
        LIVE_TEMPLATE.replace("__GENERATED_AT__", generated_at or utc_stamp())
        .replace("__STALE_AFTER__", str(int(stale_after_s)))
        .replace("__STALE_JS__", STALE_JS.rstrip("\n"))
        .replace("__PAGE_CHAT__", page_chat_tag())
        .replace("__VIEW_MODE_JS__", VIEW_MODE_JS.rstrip("\n"))
    )
    _write_atomic(path, html)
    return path


def _probe_key(provider: str, row: dict) -> str:
    account = row.get("account") if isinstance(row.get("account"), str) else ""
    return provider + "\n" + account.strip().lower()


def _fresh_probe(server, provider: str) -> tuple[bool, list]:
    """Last rows for this provider, when any of its logins is still inside the window."""
    now = server.probe_now()
    rows: list = []
    found = False
    for key, at in server.probe_at.items():
        # "claude" must not match a "claude-bot" key.
        if key.split("\n", 1)[0] != provider:
            continue
        if now - at < PROBE_INTERVAL_S:
            found = True
            rows.extend(server.probe_rows.get(key) or [])
    return found, rows


def _remember_probe(server, provider: str, rows: list) -> None:
    now = server.probe_now()
    for key in [key for key in server.probe_at if key.split("\n", 1)[0] == provider]:
        server.probe_at.pop(key, None)
        server.probe_rows.pop(key, None)
    grouped: dict[str, list] = {}
    for row in rows:
        if isinstance(row, dict):
            grouped.setdefault(_probe_key(provider, row), []).append(row)
    if not grouped:
        grouped[provider + "\n"] = []
    for key, group in grouped.items():
        server.probe_at[key] = now
        server.probe_rows[key] = group


def _load_ui_events(path: Path, limit: int = 100) -> list[dict]:
    if not path.is_file():
        return []
    events: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
            if not line.strip():
                continue
            item = json.loads(line)
            if isinstance(item, dict) and item.get("event"):
                events.append(item)
    except (OSError, ValueError):
        return []
    return events[-limit:]


class _WakeEvent(threading.Event):
    """Event that also wakes the dash sleep loop whenever it is set."""

    def __init__(self, wake: threading.Event) -> None:
        super().__init__()
        self._wake = wake

    def set(self) -> None:
        super().set()
        self._wake.set()


def _resolve_positive_float(value: float | None, env_name: str, default: float) -> float:
    if value is not None:
        return float(value)
    raw = (os.environ.get(env_name) or "").strip()
    if raw:
        try:
            parsed = float(raw)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return default


def _env_truthy(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _mark_viewer(server, user_agent: str = "") -> None:
    """Record an active human viewer and wake an idle dash loop."""
    if HEALTH_PROBE_UA in (user_agent or ""):
        return
    now = time.monotonic()
    with server.viewer_lock:
        was_idle = (now - server.last_viewer_at) > server.viewer_ttl_s
        server.last_viewer_at = now
        should_wake = was_idle or (now - server.last_wake_at) >= 2.0
        if should_wake:
            server.last_wake_at = now
    if should_wake:
        server.wake_event.set()


def _is_viewer_active(server, now: float | None = None) -> bool:
    cur = time.monotonic() if now is None else now
    with server.viewer_lock:
        return (cur - server.last_viewer_at) <= server.viewer_ttl_s


def _samples_dirty(server) -> bool:
    samples = getattr(server, "samples_path", None)
    last_fp = getattr(server, "last_samples_fp", None)
    if samples is None or last_fp is None:
        return False
    try:
        return samples_mtime(Path(samples)) != last_fp
    except Exception:
        return False


def _run_generate_plots(
    *,
    samples: Path,
    out_dir: Path,
    engines: tuple[str, ...],
    in_process: bool = False,
) -> dict:
    """Generate plots in a short-lived worker subprocess so RAM returns to the OS."""
    if in_process:
        from ai_quotas.plots.generate import generate_plots

        return generate_plots(samples=samples, out_dir=out_dir, engines=engines)

    from ai_quotas.plots._worker import MISSING_PREFIX, RESULT_PREFIX

    cmd = [
        sys.executable,
        "-m",
        "ai_quotas.plots._worker",
        "--samples",
        str(samples),
        "--out",
        str(out_dir),
        "--engines",
        ",".join(engines),
    ]
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=WORKER_TIMEOUT_S,
        check=False,
    )
    if proc.returncode == 3:
        msg = next(
            (line.removeprefix(MISSING_PREFIX) for line in proc.stderr.splitlines() if line.startswith(MISSING_PREFIX)),
            str(samples),
        )
        raise FileNotFoundError(msg)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"worker exited {proc.returncode}").strip()
        raise RuntimeError(detail.splitlines()[-1] if detail else f"worker exited {proc.returncode}")
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(RESULT_PREFIX):
            return json.loads(line.removeprefix(RESULT_PREFIX))
    raise RuntimeError("plot worker exited 0 without result payload")


def make_server(directory: Path, port: int) -> ThreadingHTTPServer:
    """Bind ``127.0.0.1:port`` (port 0 = ephemeral). Raises OSError on bind failure."""
    handler = partial(DashHandler, directory=str(directory))
    server = ThreadingHTTPServer((HOST, port), handler)
    server.settings_token = secrets.token_urlsafe(32)
    server.settings_lock = threading.Lock()
    server.wake_event = threading.Event()
    server.settings_changed = _WakeEvent(server.wake_event)
    server.tracking_changed = threading.Event()
    server.viewer_lock = threading.Lock()
    server.viewer_ttl_s = DEFAULT_VIEWER_TTL
    server.last_viewer_at = float("-inf")
    server.last_wake_at = float("-inf")
    server.regen_in_progress = False
    server.last_samples_fp = None
    server.last_generated_at = None
    server.sample_lock = threading.Lock()
    server.sample_wait_s = SAMPLE_WAIT_S
    server.sample_provider = None  # tests inject a probe; None calls the real adapters
    server.reset_lock = threading.Lock()
    server.reset_jobs = {}
    server.reset_finished = float("-inf")
    server.reset_checks_enabled = False
    server.reset_hosts = set(LOCAL_RESET_HOSTS)
    editor = urlsplit(env_or_dotenv("AI_QUOTAS_SETTINGS_URL") or "")
    server.reset_editor_origin = None
    if editor.scheme == "https" and editor.hostname:
        server.reset_hosts.add(editor.hostname)
        server.reset_editor_origin = f"{editor.scheme}://{editor.netloc}"
    from ai_quotas.squares_refresh import SquaresRefreshState

    server.squares_refresh = SquaresRefreshState()
    server.ui_events_lock = threading.Lock()
    server.ui_events_path = Path(directory).parent / "ui-events.jsonl"
    server.ui_events = _load_ui_events(server.ui_events_path)
    server.probe_at = {}
    server.probe_rows = {}
    server.probe_now = time.monotonic
    return server


def _open_url(url: str) -> None:
    opener = shutil.which("open") or shutil.which("xdg-open")
    if opener:
        subprocess.run([opener, url], check=False)
    else:
        print(f"(no open/xdg-open — open manually: {url})", file=sys.stderr)


class AfterRegenHook:
    """Run a shell command after each successful regeneration, off the serve loop.

    One run at a time (a fire while the previous run is going is skipped),
    bounded by ``timeout``; never raises into the caller. Output lines mirror
    the ``regen <ts>`` line: ``hook start`` / ``hook ok 3.2s`` on stdout,
    ``hook fail rc=N`` / ``hook timeout`` / ``hook error`` / ``hook skip`` on stderr.
    """

    def __init__(self, cmd: str, *, timeout: float = HOOK_TIMEOUT, cwd: Path | None = None):
        self.cmd = cmd
        self.timeout = float(timeout)
        self.cwd = cwd
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.last_error = False
        self.finished = threading.Event()
        self.finished.set()

    def needs_retry(self) -> bool:
        """True after a finished hook failed. A running hook is not ready to retry."""
        return self.finished.is_set() and self.last_error

    def fire(self) -> bool:
        """Start the command in a daemon thread. False = skipped (still running)."""
        if not self._lock.acquire(blocking=False):
            print("hook skip (previous run still going)", file=sys.stderr)
            return False
        self.last_error = False
        self.finished.clear()
        self._thread = threading.Thread(target=self._run, name="ai-quotas-hook", daemon=True)
        self._thread.start()
        return True

    def _run(self) -> None:
        t0 = time.monotonic()
        failed = True
        try:
            print(f"hook start {self.cmd}")
            sys.stdout.flush()
            proc = subprocess.run(
                self.cmd,
                shell=True,
                cwd=self.cwd,
                stdin=subprocess.DEVNULL,
                timeout=self.timeout,
                check=False,
            )
            dt = time.monotonic() - t0
            if proc.returncode == 0:
                failed = False
                print(f"hook ok {dt:.1f}s")
                sys.stdout.flush()
            else:
                print(f"hook fail rc={proc.returncode} {dt:.1f}s", file=sys.stderr)
        except subprocess.TimeoutExpired:
            print(f"hook timeout {self.timeout:.0f}s", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — a hook must never take the dash down
            print(f"hook error {e}", file=sys.stderr)
        finally:
            self.last_error = failed
            self.finished.set()
            self._lock.release()

    def join(self, timeout: float = 0.0) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)


def _patch_squares_warnings(out_dir: Path, refresh_state) -> None:
    """Copy live recheck warnings onto both worker snapshots. Skip a missing file."""
    if refresh_state is None:
        return
    for name in ("data.json", "data-all.json"):
        data_path = out_dir / "squares" / name
        if not data_path.is_file():
            continue
        try:
            payload = json.loads(data_path.read_text(encoding="utf-8"))
            before = json.dumps(payload, sort_keys=True)
            refresh_state.apply_warnings(payload)
            if json.dumps(payload, sort_keys=True) != before:
                _write_atomic(data_path, json.dumps(payload))
        except (OSError, ValueError):
            continue


def _stamp(
    out_dir: Path,
    interval: float,
    sampled_at: str | None = None,
    *,
    samples: Path | None = None,
    refresh_state=None,
    generated_at: str | None = None,
    write_squares: bool = True,
) -> Path:
    """Freshness stamp: ``meta.json`` first, then ``live.html`` carrying the same
    ``generated_at`` (a mirror never sees a live page newer than its meta).
    Open engine pages see the new ``generated_at`` on their next poll and
    re-fetch ``panels.json``."""
    stamp = generated_at or utc_stamp()
    if write_squares:
        from ai_quotas.squares_web import write_squares_static

        write_squares_static(out_dir, samples, refresh_state=refresh_state)
    else:
        _patch_squares_warnings(out_dir, refresh_state)
    write_meta(out_dir, generated_at=stamp, interval=interval, sampled_at=sampled_at)
    live = write_live_page(out_dir, interval=interval, generated_at=stamp)
    return live


def _code_mtime() -> float:
    """Newest package source — dash re-execs when this moves.

    ``*.py`` plus plot templates (``.html`` / ``.js`` / ``.css``). Template-only
    edits used to leave a running dash inlining a stale ``RANGE_NAV_JS``.
    """
    root = Path(__file__).resolve().parent.parent
    latest = 0.0
    for pattern in ("*.py", "*.html", "*.js", "*.css"):
        for path in root.rglob(pattern):
            try:
                latest = max(latest, path.stat().st_mtime)
            except OSError:
                continue
    return latest


def _next_wait_s(
    *,
    now_m: float,
    viewer_active: bool,
    has_samples: bool,
    interval: float,
    last_idle_check: float,
    idle_s: float,
    last_hc: float,
    hc_every: float,
    last_code_check: float,
    hook_at: float = float("inf"),
) -> float:
    if viewer_active or not has_samples:
        return interval
    deadlines = [
        max(0.0, (last_idle_check + idle_s) - now_m),
        max(0.0, (last_code_check + IDLE_CODE_CHECK_S) - now_m),
    ]
    # hc_every <= 0 means heartbeats are off. Treating that as "due now" spins at 0.2s.
    if hc_every > 0:
        base = hc_every if last_hc <= 0 else max(0.0, (last_hc + hc_every) - now_m)
        deadlines.append(base)
    if hook_at < float("inf"):
        deadlines.append(max(0.0, hook_at - now_m))
    return max(0.2, min(deadlines))


def _idle_checked_at(now_m: float, idle_s: float, *, failed: bool) -> float:
    """Next ``last_idle_check``. A failed regen is due again after ``IDLE_RETRY_S``."""
    if not failed:
        return now_m
    return now_m - idle_s + IDLE_RETRY_S


def _arm_hook_retry(hook: AfterRegenHook | None, now_m: float, not_before: float) -> float:
    """When to run a failed mirror hook again. ``inf`` means nothing is waiting."""
    if hook is None or not hook.needs_retry():
        return float("inf")
    if not_before == float("inf"):
        return now_m + IDLE_RETRY_S
    if now_m < not_before:
        return not_before
    if hook.fire():
        return float("inf")
    return now_m + IDLE_RETRY_S


def _maybe_reexec(httpd, code_mtime: float) -> bool:
    if _code_mtime() <= code_mtime:
        return False
    # Finish the browser read and deliver it to the polling dashboard.
    with httpd.reset_lock:
        if (any(job.get("running") for job in httpd.reset_jobs.values())
                or time.monotonic() - httpd.reset_finished < 6):
            return True
    print("code changed — reexec")
    sys.stdout.flush()
    argv = list(getattr(sys, "orig_argv", [sys.executable, *sys.argv]))
    argv[0] = sys.executable
    os.execv(sys.executable, argv)
    return False


def run_dash(
    *,
    samples: Path,
    out_dir: Path | None,
    port: int,
    interval: float,
    engines: tuple[str, ...],
    open_browser: bool = False,
    after_regen: str | None = None,
    idle_interval: float | None = None,
    viewer_ttl: float | None = None,
    in_process: bool | None = None,
) -> int:
    """Generate, serve on 127.0.0.1, and regenerate on demand when viewers look.

    When no viewer is active, the loop sleeps at 0% CPU and refreshes at most
    once per ``idle_interval`` (default 30 min, only if samples/settings changed)
    so local ``panels.json`` and the cloud mirror stay inside the 120 min
    freshness check. A failed regen or mirror hook retries in 3 min. Each
    regeneration runs in a short-lived worker subprocess so plot RAM returns
    to the OS immediately.
    """
    from ai_quotas.paths import database_path, plots_dir

    if interval <= 0:
        print("interval must be > 0", file=sys.stderr)
        return 1
    if port < 0 or port > 65535:
        print("port must be 0..65535", file=sys.stderr)
        return 1

    idle_s = _resolve_positive_float(idle_interval, ENV_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL)
    viewer_ttl_s = _resolve_positive_float(viewer_ttl, ENV_VIEWER_TTL, DEFAULT_VIEWER_TTL)
    use_in_process = in_process if in_process is not None else _env_truthy(ENV_IN_PROCESS)
    if idle_s <= 0 or viewer_ttl_s <= 0:
        print("idle_interval and viewer_ttl must be > 0", file=sys.stderr)
        return 1

    dest = Path(out_dir) if out_dir is not None else plots_dir()
    dest.mkdir(parents=True, exist_ok=True)
    # Bind first so `make deploy` can probe the port while the first generate runs.
    try:
        httpd = make_server(dest, port)
    except OSError as e:
        print(f"bind failed: {HOST}:{port}: {e}", file=sys.stderr)
        return 1

    httpd.viewer_ttl_s = viewer_ttl_s
    httpd.reset_checks_enabled = Path(samples).resolve() == database_path().resolve()
    httpd.samples_path = Path(samples)
    actual_port = int(httpd.server_address[1])
    url = f"http://{HOST}:{actual_port}/{LIVE_NAME}"

    ready = threading.Event()

    def _serve() -> None:
        ready.set()
        httpd.serve_forever(poll_interval=1.0)

    thread = threading.Thread(target=_serve, name="ai-quotas-dash", daemon=True)
    thread.start()
    if not ready.wait(timeout=2):
        print("server failed to start", file=sys.stderr)
        httpd.server_close()
        return 1

    print(f"LISTEN {url}")
    sys.stdout.flush()

    hook = AfterRegenHook(after_regen) if after_regen else None
    # Capture this before the first generate. A sample that lands while the
    # plots are being built must still trigger another pass; sampling the
    # fingerprint afterwards hides that write for the rest of the interval.
    last = samples_mtime(samples)
    httpd.last_samples_fp = last
    last_settings = subscriptions.load_config()
    try:
        httpd.regen_in_progress = True
        try:
            result = _run_generate_plots(
                samples=samples, out_dir=dest, engines=engines, in_process=use_in_process,
            )
            stamp = utc_stamp()
            _stamp(
                dest, interval, result.get("sampled_at"),
                samples=samples, refresh_state=httpd.squares_refresh,
                generated_at=stamp, write_squares=use_in_process,
            )
            httpd.last_generated_at = stamp
        finally:
            httpd.regen_in_progress = False
        print(f"INDEX {result['index']}")
        print(f"URL   {url}")
        sys.stdout.flush()
        if hook is not None:
            hook.fire()
    except FileNotFoundError as e:
        print(f"no samples: {e}", file=sys.stderr)
    except Exception as e:
        print(f"plot failed: {e}", file=sys.stderr)

    if open_browser:
        _open_url(url)

    last_hc = 0.0
    every = hc_interval()

    def _heartbeat() -> None:
        nonlocal last_hc
        now_m = time.monotonic()
        if last_hc != 0.0 and not heartbeat_due(last_hc, now_m, every):
            return
        status = ping_role("dash")
        last_hc = now_m
        if status != "skip":
            print(f"healthchecks dash {status}")
            sys.stdout.flush()

    # Ctrl-C must be a clean exit from here on — a SIGINT landing between the
    # URL line and the loop (the code-mtime scan takes a moment) used to kill
    # the process uncaught (rc -2).
    try:
        code_mtime = _code_mtime()
        last_code_check = time.monotonic()
        last_idle_check = last_code_check
        hook_not_before = float("inf")
        _heartbeat()
        while True:
            now_m = time.monotonic()
            hook_not_before = _arm_hook_retry(hook, now_m, hook_not_before)
            wait_s = _next_wait_s(
                now_m=now_m,
                viewer_active=_is_viewer_active(httpd, now_m),
                has_samples=last is not None,
                interval=interval,
                last_idle_check=last_idle_check,
                idle_s=idle_s,
                last_hc=last_hc,
                hc_every=every,
                last_code_check=last_code_check,
                hook_at=hook_not_before,
            )
            woken = httpd.wake_event.wait(wait_s)
            httpd.wake_event.clear()
            settings_changed = httpd.settings_changed.is_set()
            if settings_changed:
                httpd.settings_changed.clear()
            now_m = time.monotonic()
            _heartbeat()
            viewer_active = _is_viewer_active(httpd, now_m)
            if viewer_active or woken or (now_m - last_code_check) >= IDLE_CODE_CHECK_S:
                last_code_check = now_m
                if _maybe_reexec(httpd, code_mtime):
                    continue
            idle_due = (now_m - last_idle_check) >= idle_s
            if not (settings_changed or viewer_active or last is None or idle_due):
                continue
            now = samples_mtime(samples)
            if now is None:
                if idle_due:
                    last_idle_check = _idle_checked_at(now_m, idle_s, failed=False)
                continue
            # A database that appears after start (a new user's first
            # `make sample`) differs from "no database", so it regenerates:
            # the empty page must not stay up until the next restart.
            try:
                tracking_changed = httpd.tracking_changed.is_set()
                if tracking_changed:
                    httpd.tracking_changed.clear()
                current_settings = subscriptions.load_config()
                if now == last and current_settings == last_settings and not settings_changed and not tracking_changed:
                    if idle_due:
                        last_idle_check = _idle_checked_at(now_m, idle_s, failed=False)
                    continue
                httpd.regen_in_progress = True
                try:
                    result = _run_generate_plots(
                        samples=samples, out_dir=dest, engines=engines, in_process=use_in_process,
                    )
                    stamp = utc_stamp()
                    _stamp(
                        dest, interval, result.get("sampled_at"),
                        samples=samples, refresh_state=httpd.squares_refresh,
                        generated_at=stamp, write_squares=use_in_process,
                    )
                    httpd.last_generated_at = stamp
                finally:
                    httpd.regen_in_progress = False
                last = now
                httpd.last_samples_fp = now
                last_settings = current_settings
                last_idle_check = _idle_checked_at(time.monotonic(), idle_s, failed=False)
                print(f"regen {time.strftime('%Y-%m-%dT%H:%M:%S')}")
                sys.stdout.flush()
                if hook is not None and not hook.fire() and hook_not_before == float("inf"):
                    hook_not_before = time.monotonic() + IDLE_RETRY_S
            except Exception as e:
                if tracking_changed:
                    httpd.tracking_changed.set()
                print(f"regen failed: {e}", file=sys.stderr)
                if not _is_viewer_active(httpd):
                    last_idle_check = _idle_checked_at(time.monotonic(), idle_s, failed=True)
    except KeyboardInterrupt:
        print()
        return 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=3)
        if hook is not None:
            hook.join(timeout=2)
        if thread.is_alive():
            print("warning: server thread still running", file=sys.stderr)
    return 0
