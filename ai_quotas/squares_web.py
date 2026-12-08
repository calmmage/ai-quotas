"""Standalone local web server & static bundle writer for AI quotas squares."""

from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ai_quotas import config
from ai_quotas.squares import load_squares_payload, load_squares_payloads
from ai_quotas.squares_refresh import ProbeFn, SquaresRefreshState
from ai_quotas.squares_term import render_web_frame

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8877


def squares_html_bytes() -> bytes:
    """Load the squares HTML page with view_mode.js inlined for mobile/desktop toggling."""
    template = files("ai_quotas.squares_static").joinpath("index.html").read_text(encoding="utf-8")
    view_js = files("ai_quotas.plots.static").joinpath("view_mode.js").read_text(encoding="utf-8")
    return template.replace("__VIEW_MODE_JS__", view_js.rstrip("\n")).encode("utf-8")


def _write_json(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(path)


def _store_squares_view(dest: Path, name: str, payload: dict, refresh_state: SquaresRefreshState | None) -> None:
    if refresh_state is not None:
        refresh_state.apply_warnings(payload)
    payload["can_refresh"] = False
    payload["live_url"] = config.live_url()
    _write_json(dest / name, payload)


def read_squares_snapshot(out_dir: Path, *, include_all: bool = False) -> dict | None:
    """Worker-written squares snapshot. None when the file is missing or broken.

    The long-lived dashboard serves this instead of opening the sample database.
    """
    name = "data-all.json" if include_all else "data.json"
    try:
        payload = json.loads((out_dir / "squares" / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def write_squares_static(
    out_dir: Path,
    db_path: Path | None = None,
    *,
    refresh_state: SquaresRefreshState | None = None,
    credit_rows: list[dict] | None = None,
) -> Path:
    """Write ``squares/index.html`` plus ``data.json`` and ``data-all.json`` when a db exists."""
    dest = out_dir / "squares"
    dest.mkdir(parents=True, exist_ok=True)
    html_path = dest / "index.html"
    tmp_html = html_path.with_suffix(".html.tmp")
    tmp_html.write_bytes(squares_html_bytes())
    tmp_html.replace(html_path)

    if db_path is not None and db_path.exists():
        shown, full = load_squares_payloads(db_path, credit_rows=credit_rows)
        _store_squares_view(dest, "data.json", shown, refresh_state)
        _store_squares_view(dest, "data-all.json", full, refresh_state)
    return html_path


def _open_browser(url: str) -> None:
    opener = shutil.which("open") or shutil.which("xdg-open")
    if opener:
        subprocess.run([opener, url], check=False)


def _is_already_running(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/squares", timeout=1.0) as resp:
            if resp.status != 200:
                return False
            body = json.loads(resp.read().decode("utf-8"))
            return body.get("kind") == "ai-quotas-squares"
    except Exception:
        return False


class _SquaresServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        db_path: Path,
        default_all: bool,
        *,
        probe_fn: ProbeFn | None = None,
    ) -> None:
        self.db_path = db_path
        self.default_all = default_all
        self.refresh_token = secrets.token_urlsafe(24)
        self.refresh_state = SquaresRefreshState(probe_fn=probe_fn)
        super().__init__(server_address, _SquaresHandler)


class _SquaresHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        self._send_bytes(status, "application/json; charset=utf-8", json.dumps(payload).encode("utf-8"))

    def _authorized(self, srv: _SquaresServer) -> bool:
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != (self.headers.get("Host") or ""):
            return False
        return secrets.compare_digest(self.headers.get("X-Quota-Token", ""), srv.refresh_token)

    def _include_all(self, query: str, srv: _SquaresServer) -> bool:
        qs = parse_qs(query)
        all_param = qs.get("all", [None])[0]
        return srv.default_all if all_param is None else all_param in ("1", "true", "yes")

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        route = parsed.path
        if route in ("/", "", "/squares", "/squares/", "/squares/index.html"):
            self._send_bytes(200, "text/html; charset=utf-8", squares_html_bytes())
            return
        if route == "/api/squares":
            srv = self.server
            assert isinstance(srv, _SquaresServer)
            payload = load_squares_payload(srv.db_path, include_all=self._include_all(parsed.query, srv))
            srv.refresh_state.apply_warnings(payload)
            payload["can_refresh"] = True
            payload["refresh_token"] = srv.refresh_token
            self._send_json(200, payload)
            return
        self._send_bytes(404, "text/plain; charset=utf-8", b"Not found\n")

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path != "/api/squares/refresh":
            self._send_json(404, {"error": "Not found"})
            return
        srv = self.server
        assert isinstance(srv, _SquaresServer)
        if not self._authorized(srv):
            self._send_json(403, {"error": "Reload the page before refreshing."})
            return
        try:
            payload = srv.refresh_state.recheck(
                srv.db_path, include_all=self._include_all(parsed.query, srv),
            )
        except BlockingIOError:
            self._send_json(409, {"error": "Recheck already in progress."})
            return
        payload["can_refresh"] = True
        payload["refresh_token"] = srv.refresh_token
        self._send_json(200, payload)


def make_squares_server(
    db_path: Path,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    include_all: bool = False,
    probe_fn: ProbeFn | None = None,
) -> _SquaresServer:
    """Create a ThreadingHTTPServer serving the squares UI and /api/squares."""
    return _SquaresServer((host, port), db_path, include_all, probe_fn=probe_fn)


def run_squares_web(
    path: Path,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    include_all: bool = False,
    open_browser: bool = True,
    color: bool | None = None,
) -> int:
    """Serve the web squares view, print framed command/URL, and auto-open it."""
    use_color = sys.stdout.isatty() if color is None else color
    cmd = "ai-quotas squares --web" if port == DEFAULT_PORT else f"ai-quotas squares --web --port {port}"
    url = f"http://{host}:{port}"

    if port != 0 and _is_already_running(host, port):
        print(render_web_frame(command=cmd, url=url, color=use_color))
        print("  (Already running on this port — opening in browser.)\n")
        if open_browser:
            _open_browser(url)
        return 0

    try:
        httpd = make_squares_server(path, host=host, port=port, include_all=include_all)
    except OSError as exc:
        print(f"Could not bind {host}:{port}: {exc}", file=sys.stderr)
        return 1

    actual_port = int(httpd.server_address[1])
    url = f"http://{host}:{actual_port}"
    if port != DEFAULT_PORT and port != 0:
        cmd = f"ai-quotas squares --web --port {actual_port}"

    ready = threading.Event()

    def _serve() -> None:
        ready.set()
        httpd.serve_forever(poll_interval=0.3)

    thread = threading.Thread(target=_serve, name="ai-quotas-squares", daemon=True)
    thread.start()
    if not ready.wait(timeout=2.0):
        print("Squares web server failed to start.", file=sys.stderr)
        httpd.server_close()
        return 1

    print(render_web_frame(command=cmd, url=url, color=use_color))
    sys.stdout.flush()

    if open_browser:
        _open_browser(url)

    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        print()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)
    return 0
