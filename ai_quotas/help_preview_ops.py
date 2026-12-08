"""Read-only preview builders for agent, action, account, and plumbing commands."""

from __future__ import annotations

import argparse
import html
import io
import json
import re
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ai_quotas.help_catalog import CommandItem

_TAG_RE = re.compile(r"</?(?:blockquote|code|pre|i|u|s|a)(?:\s[^>]*)?>", re.IGNORECASE)
_BOLD_RE = re.compile(r"<b>(.*?)</b>", re.IGNORECASE | re.DOTALL)


class _ThreadLocalStdout:
    """Thread-aware stdout proxy directing only active capture threads to StringIO."""

    def __init__(self, fallback: Any) -> None:
        self._fallback = fallback

    def write(self, data: str) -> int:
        stream = getattr(_CAPTURE_LOCAL, "stream", None) or self._fallback
        return stream.write(data)

    def writelines(self, lines: Any) -> None:
        stream = getattr(_CAPTURE_LOCAL, "stream", None) or self._fallback
        stream.writelines(lines)

    def flush(self) -> None:
        stream = getattr(_CAPTURE_LOCAL, "stream", None) or self._fallback
        stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fallback, name)


_CAPTURE_LOCK = threading.Lock()
_CAPTURE_LOCAL = threading.local()
_CAPTURE_DEPTH = 0
_SAVED_STDOUT: Any = None
_ACTIVE_PROXY: _ThreadLocalStdout | None = None


def capture_stdout(fn: Callable[[], Any]) -> str:
    """Run *fn* while capturing current thread's stdout safely."""
    global _CAPTURE_DEPTH, _SAVED_STDOUT, _ACTIVE_PROXY
    buf = io.StringIO()
    prev = getattr(_CAPTURE_LOCAL, "stream", None)
    with _CAPTURE_LOCK:
        if _CAPTURE_DEPTH == 0:
            _SAVED_STDOUT = sys.stdout
            _ACTIVE_PROXY = _ThreadLocalStdout(_SAVED_STDOUT)
            sys.stdout = _ACTIVE_PROXY
        _CAPTURE_DEPTH += 1
    _CAPTURE_LOCAL.stream = buf
    try:
        fn()
    finally:
        _CAPTURE_LOCAL.stream = prev
        with _CAPTURE_LOCK:
            _CAPTURE_DEPTH -= 1
            if _CAPTURE_DEPTH == 0:
                if sys.stdout is _ACTIVE_PROXY:
                    sys.stdout = _SAVED_STDOUT
                _SAVED_STDOUT = None
                _ACTIVE_PROXY = None
    return buf.getvalue().rstrip("\n")


def paint(text: str, code: str, *, color: bool) -> str:
    """Wrap *text* in ANSI SGR *code* when color is enabled."""
    return f"\033[{code}m{text}\033[0m" if color else text


def html_to_terminal(text: str, *, color: bool = True) -> str:
    """Convert simple Telegram HTML markup into readable terminal text."""
    lines: list[str] = []
    in_quote = False
    for raw in text.splitlines():
        low = raw.lower()
        opened = "<blockquote" in low
        closed = "</blockquote>" in low
        cleaned = _BOLD_RE.sub(lambda m: paint(m.group(1), "1", color=color), raw)
        cleaned = _TAG_RE.sub("", cleaned)
        cleaned = html.unescape(cleaned)
        if opened:
            in_quote = True
        if cleaned.strip():
            lines.append(f"  {cleaned}" if in_quote else cleaned)
        if closed:
            in_quote = False
    return "\n".join(lines)


def recent_samples(path: Path, *, days: int = 14, all_accounts: bool = False) -> list[dict[str, Any]]:
    """Load bounded recent samples for fast interactive previews."""
    from ai_quotas import core

    since = datetime.now(UTC) - timedelta(days=days)
    return core.load_samples(path, all_accounts=all_accounts, since=since)


def _action_banner(item: CommandItem, *, color: bool) -> str:
    """Short hint explaining how Enter behaves on an action or link item."""
    if item.hint_only:
        msg = f"Template only — press c to copy: {item.command}"
        return paint(msg, "2;33", color=color)
    msg = (
        f"Action — Enter asks confirmation, then runs: {item.command}"
        if item.confirm
        else f"Action — Enter exits TUI and runs: {item.command}"
    )
    return paint(msg, "33", color=color)


def _preview_verdicts(*, path: Path, **_: Any) -> tuple[str, str]:
    from ai_quotas import core, storage

    samples = recent_samples(path, days=14, all_accounts=True)
    credits = storage.load_reset_credits(path) if path.exists() and storage.is_database(path) else []
    result = core.evaluate_accounts(samples, credit_rows=credits)
    body = capture_stdout(lambda: core.print_pretty_accounts(result)).strip("\n")
    accounts = result.get("accounts") or []
    return body or "No quota accounts evaluated.", f"{len(accounts)} accounts evaluated"


def _preview_pick(*, path: Path, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import core, storage

    samples = recent_samples(path, days=14, all_accounts=True)
    credits = storage.load_reset_credits(path) if path.exists() and storage.is_database(path) else []
    result = core.evaluate_accounts(samples, credit_rows=credits)
    choice = core.pick_harness(result)
    chosen = choice.get("chosen") or {}
    acct = chosen.get("account") or "—"
    verdict = chosen.get("verdict") or "UNKNOWN"
    used = chosen.get("used_percent")
    used_s = f"{used:.0f}%" if isinstance(used, (int, float)) else "—"
    headline = paint(
        f"pick -> {choice.get('harness')} · {acct} · {verdict} · used {used_s}",
        "1;36",
        color=color,
    )
    return f"{headline}\n\n{json.dumps(choice, indent=2)}", f"pick={choice.get('harness')} ({verdict})"


def _preview_alerts(*, path: Path, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import alerts

    report = alerts.run_alerts(
        path=path, send=False, dry_run=True, photos=False, include_reset_soon=True,
    )
    firing = int(report.get("firing") or 0)
    new_n = int(report.get("new") or 0)
    header = paint(
        f"alerts · firing={firing} · undeduped={new_n} · dry-run (no send)",
        "1;36",
        color=color,
    )
    messages = list(report.get("messages") or [])
    if not messages and firing > 0:
        unseen = path.parent / ".__preview_no_state__.json"
        expanded = alerts.run_alerts(
            path=path, state_file=unseen, send=False, dry_run=True, photos=False, include_reset_soon=True,
        )
        messages = list(expanded.get("messages") or [])
        if expanded.get("urgent_message"):
            messages.append(str(expanded["urgent_message"]))
    rendered = [html_to_terminal(str(m), color=color) for m in messages]
    body = header if not rendered else f"{header}\n\n" + "\n\n".join(rendered)
    return body, f"firing={firing} new={new_n}"


def _preview_burn(*, path: Path, **_: Any) -> tuple[str, str]:
    from ai_quotas import burn

    samples = recent_samples(path, days=14)
    report = burn.run_dry(path, samples=samples)
    body = burn.format_log(report)
    return body, f"{report.get('selected', 0)} selected / {report.get('candidates', 0)} candidates"


def _preview_logins(*, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import owned

    root = owned.root_dir()
    logins, malformed = owned.discover(root)
    lines = [paint(f"owned logins in {root}", "1;36", color=color), ""]
    if not logins and not malformed:
        lines.append("(none) — create one with: ai-quotas login <provider> --name <id>")
    for login in logins:
        st = owned.status(login)
        acct = st.get("account") or "—"
        note = st.get("reason") or (f"last ok {st['last_ok_at']}" if st.get("last_ok_at") else "")
        lines.append(f"  {st['login']:<22} {st['state']:<14} {acct:<26} {note}".rstrip())
    for bad_path, reason in malformed:
        lines.append(f"  {bad_path.name:<22} malformed      {reason}")
    return "\n".join(lines), f"{len(logins)} owned logins"


def _preview_subscription(*, path: Path, **_: Any) -> tuple[str, str]:
    from ai_quotas import cli

    args = argparse.Namespace(provider=None, plan=None, apply=False, json=False)
    body = capture_stdout(lambda: cli._cmd_subscription_detect(args, path))
    return body or "No subscription data available.", "read-only detection"


def _preview_agentic_step(**_: Any) -> tuple[str, str]:
    from ai_quotas import agentic_step

    summary = agentic_step.report_agentic_step(since=agentic_step.DEFAULT_SINCE)
    verdict = agentic_step.evaluate_check(summary)
    return json.dumps(verdict, indent=2), f"verdict={verdict.get('verdict')}"


def _preview_sample(item: CommandItem, *, path: Path, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import core

    raw = core.load_samples(path, all_accounts=True, latest_only=True) if path.exists() else []
    latest = list(core.latest_by_key(raw).values()) if raw else []
    newest = max((str(r.get("ts") or "") for r in latest), default="none")
    counts: dict[str, int] = {}
    for row in latest:
        prov = str(row.get("provider") or "unknown")
        counts[prov] = counts.get(prov, 0) + 1
    lines = [_action_banner(item, color=color), "", f"store:         {path}", f"latest sample: {newest}", f"latest rows:   {len(latest)}", "", "cached providers:"]
    lines.extend(f"  {prov:<14} {cnt} windows" for prov, cnt in sorted(counts.items()))
    return "\n".join(lines), f"latest {newest[:19]}"


def _plots_status_lines(url: str | None = None) -> tuple[list[str], str]:
    from ai_quotas import paths

    pdir = paths.plots_dir()
    meta: dict[str, Any] = {}
    try:
        meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    html_files = sorted(pdir.glob("*.html")) if pdir.is_dir() else []
    gen = str(meta.get("generated_at") or "not generated")
    lines = [
        f"plots dir:     {pdir}",
        f"generated at:  {gen}",
        f"sampled at:    {meta.get('sampled_at') or '—'}",
        f"html outputs:  {len(html_files)} ({', '.join(p.name for p in html_files[:5])})",
    ]
    if url:
        lines.insert(0, f"monitor url:   {url}")
    return lines, f"generated {gen[:19]}"


def _preview_plot(item: CommandItem, *, color: bool, **_: Any) -> tuple[str, str]:
    details, status = _plots_status_lines()
    return "\n".join([_action_banner(item, color=color), "", *details]), status


def _preview_dash(item: CommandItem, *, url: str, color: bool, **_: Any) -> tuple[str, str]:
    details, status = _plots_status_lines(url=url)
    details.append("live server:   http://127.0.0.1:8765/ (regenerates on SQLite changes)")
    return "\n".join([_action_banner(item, color=color), "", *details]), status


def _preview_ingest(item: CommandItem, *, path: Path, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import config

    sources = config.ingest_sources()
    lines = [_action_banner(item, color=color), "", f"database: {path}", f"configured sources: {len(sources)}", ""]
    lines.extend(f"  {src.name:<16} {src.location} -> {src.dest_dir}" for src in sources)
    if not sources:
        lines.append("  (none configured in config.toml [[ingest]])")
    return "\n".join(lines), f"{len(sources)} ingest sources"


def _preview_grok_fix(item: CommandItem, *, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas.adapters.grok import auth_status

    info = auth_status()
    status_txt = "ok" if info.get("ok") else str(info.get("reason") or "needs heal")
    lines = [
        _action_banner(item, color=color), "",
        f"auth file:       {info.get('auth_file')} ({'present' if info.get('exists') else 'missing'})",
        f"live cli auth:   {info.get('live_cli_auth')} ({'present' if info.get('live_cli_exists') else 'missing'})",
        f"status:          {status_txt}",
        f"expires at:      {info.get('expires_at') or '—'}",
        f"heal tip:        {info.get('heal_tip') or '—'}",
    ]
    return "\n".join(lines), status_txt


def _preview_login(item: CommandItem, *, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import owned

    root = owned.root_dir()
    logins, _ = owned.discover(root)
    lines = [
        _action_banner(item, color=color), "",
        "Providers: ai-quotas login {claude,codex,gemini} --name <id>",
        f"Stored in {root}: {len(logins)} login(s)",
    ]
    return "\n".join(lines), f"{len(logins)} owned logins"


def _preview_sampler(item: CommandItem, *, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import owned

    logins, _ = owned.discover()
    lines = [
        _action_banner(item, color=color), "",
        f"Owned logins ready to tick: {len(logins)}",
        *(f"  - {lg.id} ({lg.provider}: {lg.account or '—'})" for lg in logins),
    ]
    return "\n".join(lines), f"{len(logins)} owned logins"


def _preview_migrate(item: CommandItem, *, path: Path, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import storage

    is_db = path.exists() and storage.is_database(path)
    lines = [_action_banner(item, color=color), "", f"store path: {path}", f"format:     {'sqlite' if is_db else 'jsonl/missing'}"]
    if is_db:
        lines.append(f"integrity:  {storage.integrity_check(path)}")
        counts = storage.row_counts(path)
        lines.append(f"rows:       {', '.join(f'{k}={v}' for k, v in counts.items())}")
    return "\n".join(lines), "sqlite healthy" if is_db else "jsonl/missing"


OPS_BUILDERS: dict[str, Callable[..., tuple[str, str]]] = {
    "verdicts": _preview_verdicts, "pick": _preview_pick, "alerts": _preview_alerts,
    "burn": _preview_burn, "logins": _preview_logins, "subscription": _preview_subscription,
    "agentic-step-check": _preview_agentic_step, "sample": _preview_sample, "plot": _preview_plot,
    "dash": _preview_dash, "ingest": _preview_ingest, "grok-fix": _preview_grok_fix,
    "login": _preview_login, "sampler": _preview_sampler, "migrate-storage": _preview_migrate,
}
