"""Read-only preview engine for ai-quotas TUI and digest CLI commands."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ai_quotas.help_catalog import CommandItem, extract_subparser_options
from ai_quotas.help_preview_ops import (
    OPS_BUILDERS,
    capture_stdout,
    html_to_terminal,
    paint,
    recent_samples,
)

_DEFAULT_MONITOR_URL = "http://127.0.0.1:8765/live.html"
_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


@dataclass(frozen=True)
class PreviewResult:
    """Rendered preview payload for a catalog command item."""

    item: CommandItem
    body: str
    status: str
    open_url: str | None = None
    options: tuple[tuple[str, str], ...] = ()


def resolve_monitor_url() -> str:
    """Resolve the live web monitor URL from environment or local fallback."""
    return os.environ.get("AI_QUOTAS_MONITOR_URL", "").strip() or _DEFAULT_MONITOR_URL


def format_morning_text(report: dict[str, Any], *, color: bool = True) -> str:
    """Format a morning.build() report as clean ANSI/plain terminal text."""
    caption = str(report.get("caption") or "").strip()
    if not caption:
        return "No morning digest data available."
    text = html_to_terminal(caption, color=color)
    lines = text.splitlines()
    if lines and color and not lines[0].startswith("\033["):
        lines[0] = paint(lines[0], "1;36", color=True)
    panels = report.get("panels") or []
    if panels:
        lines.append("")
        lines.append(paint(f"panels: {len(panels)} stacked charts", "2", color=color))
    return "\n".join(lines)


def _load_credits(path: Path) -> list[dict[str, Any]]:
    from ai_quotas import storage

    if path.exists() and storage.is_database(path):
        return storage.load_reset_credits(path)
    return []


def _money_txt_lines() -> list[str]:
    from ai_quotas import paths

    money_file = paths.plots_dir() / "money.txt"
    if not money_file.is_file():
        return []
    raw_lines = money_file.read_text(encoding="utf-8").splitlines()
    return [line for line in raw_lines if line.strip()][3:]


def format_money_text(*, path: Path, color: bool = True) -> tuple[str, str]:
    """Build subscription money / waste / banked resets summary text."""
    from ai_quotas import morning_money, reset_credits, spend, stacked_plot, storage
    from ai_quotas.alert_text import local_tz

    now = datetime.now(UTC)
    tz = local_tz()
    doc = stacked_plot.load_panels(now=now)
    spend_path_arg = path if path.exists() and storage.is_database(path) else None
    sp_rows = spend.load_spend(spend_path_arg)
    sec = morning_money.money_section(doc, spend_rows=sp_rows, now=now, tz=tz, since=now - timedelta(days=30))
    credits_summary = reset_credits.summarize(_load_credits(path), now=now)
    lines: list[str] = [paint("MONEY & SUBSCRIPTION VALUE (30d)", "1;36", color=color), ""]
    visible = [str(x) for x in sec.get("visible") or [] if x]
    fold = [str(x) for x in sec.get("fold") or [] if x]
    lines.extend(visible or ["(no recent panels/spend snapshot yet — run ai-quotas dash or plot)"])
    if fold:
        lines.extend(["", paint("BREAKDOWN", "1", color=color), *(f"  {row}" for row in fold)])
    banked_rows = [
        (prov, blk) for prov, blk in credits_summary.items() if blk.get("available")
    ]
    if banked_rows:
        lines.extend(["", paint("BANKED RESETS", "1", color=color)])
        for prov, blk in banked_rows:
            exp = min(
                (str(c.get("expires_at") or "")[:10] for c in blk.get("credits") or [] if c.get("expires_at")),
                default="—",
            )
            lines.append(f"  {prov:<12} {blk['available']} available (first exp {exp})")
    renewals = _money_txt_lines()
    if renewals:
        lines.extend(["", paint("RENEWAL WASTE ESTIMATE", "1", color=color), *(f"  {ln}" for ln in renewals)])
    status = visible[0] if visible else "money summary"
    return "\n".join(lines), status


def _with_squares(body: str, *, width: int, color: bool) -> str:
    """Weekly availability squares first (Petr, 8 Dec 2026: «make this new view part of the first tab»)."""
    from ai_quotas.availability_term import current

    try:
        squares = current(color=color, columns=width)
    except Exception:  # a broken panels.json must not blank the tab
        squares = ""
    return f"{squares}\n\n{body}" if squares else body


def _preview_table(*, path: Path, width: int, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import core, quick_table

    samples = core.load_samples(path, all_accounts=True, latest_only=True) if path.exists() else []
    if not samples:
        return _with_squares("No cached quota samples yet — run ai-quotas sample.", width=width, color=color), "no samples"
    body = capture_stdout(lambda: quick_table.print_quick_table(samples, path=path, sort_by="period", color=color))
    return _with_squares(body, width=width, color=color), f"{len(samples)} latest readings"


def _preview_advice(*, path: Path, width: int, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import advice, advice_pools, advice_render, core

    now = datetime.now(UTC)
    samples = (
        core.load_samples(
            path,
            all_accounts=True,
            since=now - timedelta(days=30),
            windows=advice_pools.ADVICE_WINDOWS,
        )
        if path.exists()
        else []
    )
    report = advice.build(samples, _load_credits(path), now=now)
    body = _with_squares(advice_render.render(report, color=color, width=max(60, width)).strip("\n"),
                         width=width, color=color)
    more_n = len(report.get("more") or [])
    less_n = len(report.get("less") or [])
    return body, f"{more_n} use-more · {less_n} use-less"


def _preview_morning(*, path: Path, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import morning

    report = morning.build(path=path, include_photos=False, since=datetime.now(UTC) - timedelta(days=30))
    body = format_morning_text(report, color=color)
    return body, f"morning {report.get('date') or ''}".strip()


def _format_markdown_line(line: str, *, color: bool) -> str:
    return _MD_BOLD_RE.sub(lambda m: paint(m.group(1), "1", color=color), line)


def _preview_weekly_review(*, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import config, paths

    review_path = paths.data_dir() / "private-review.json"
    if not review_path.is_file():
        cmd = str(config.section("telegram").get("private_review_command") or "").strip()
        note = f"No cached weekly review at {review_path}."
        if cmd:
            note += f"\nConfigured generator: {cmd}"
        return note, "not cached"
    data = json.loads(review_path.read_text(encoding="utf-8"))
    review_date = str(data.get("date") or "unknown")
    lines = [paint(f"WEEKLY PORTFOLIO REVIEW · {review_date}", "1;36", color=color)]
    for key, val in data.items():
        if key.endswith("_md") and isinstance(val, dict):
            title = str(val.get("title") or key)
            body = str(val.get("body") or "").strip()
            lines.extend(["", paint(title, "1", color=color)])
            lines.extend(_format_markdown_line(ln, color=color) for ln in body.splitlines())
    return "\n".join(lines), f"cached {review_date}"


def _preview_dashboard(*, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import paths

    url = resolve_monitor_url()
    pdir = paths.plots_dir()
    meta: dict[str, Any] = {}
    meta_file = pdir / "meta.json"
    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
    html_files = sorted(pdir.glob("*.html")) if pdir.is_dir() else []
    gen = str(meta.get("generated_at") or "not generated")
    lines = [
        paint("DASHBOARD VIEWER", "1;36", color=color),
        "",
        paint(f"Enter opens in browser: {url}", "33", color=color),
        "",
        f"plots dir:    {pdir}",
        f"generated at: {gen}",
        f"sampled at:   {meta.get('sampled_at') or '—'}",
        f"html views:   {len(html_files)} ({', '.join(p.name for p in html_files[:5])})",
    ]
    return "\n".join(lines), url


def _preview_full(*, path: Path, width: int, **_: Any) -> tuple[str, str]:
    from ai_quotas import cli, core

    samples = recent_samples(path, days=14)
    if not samples:
        return "No cached quota samples yet — run ai-quotas sample.", "no samples"
    rows = list(core.latest_by_key(samples).values())
    newest = max((str(r.get("ts") or "") for r in rows), default=None)
    body = capture_stdout(
        lambda: cli.print_live_table(
            rows,
            newest,
            full=True,
            sort_by="period",
            legend=False,
            advisory=True,
            samples_path_override=path,
            samples=samples,
            columns=max(76, width),
        )
    )
    return body, f"{len(rows)} latest windows"


def _preview_spend(*, path: Path, **_: Any) -> tuple[str, str]:
    from ai_quotas import spend, storage

    spend_arg = path if path.exists() and storage.is_database(path) else None
    rows = spend.load_spend(spend_arg)
    summary = spend.summarize(rows)
    body = capture_stdout(lambda: spend.print_spend(summary, dest=path))
    return body.strip("\n"), f"{len(rows)} spend turns"


def _preview_history(*, path: Path, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import core

    samples = recent_samples(path, days=30)
    history = core.history_from_samples(samples)
    averages = list(history.get("averages") or [])
    periods = sorted(
        list(history.get("periods") or []),
        key=lambda r: str(r.get("period_end") or ""),
        reverse=True,
    )
    lines = [paint("QUOTA HISTORY (30d averages first, then newest 25 periods)", "1;36", color=color), ""]
    lines.append(paint("  AVERAGES", "1", color=color))
    if not averages:
        lines.append("    (no complete reset periods in window)")
    for row in averages:
        lines.append(
            f"    {row.get('provider')!s:<11} {row.get('window')!s:<18} "
            f"avg {row.get('avg_peak_used_percent', 0.0):>5.1f}%  ({row.get('periods_n', 0)} periods)"
        )
    lines.extend(["", paint("  LATEST RESET PERIODS (newest 25)", "1", color=color)])
    for row in periods[:25]:
        flag = "sparse" if row.get("sparse") else ""
        lines.append(
            f"    {row.get('provider')!s:<11} {row.get('window')!s:<18} "
            f"{row.get('period_end')!s:<26} {row.get('peak_used_percent', 0.0):>5.1f}%  "
            f"n={int(row.get('samples_n') or 0):<4} {flag}".rstrip()
        )
    return "\n".join(lines), f"{len(periods)} periods in 30d"


def _preview_legend(*, color: bool, **_: Any) -> tuple[str, str]:
    from ai_quotas import cli

    lines = [paint("COLUMN & PACE LEGEND", "1;36", color=color), ""]
    lines.extend(f"  {ln}" for ln in cli.LEGEND_LINES)
    return "\n".join(lines), f"{len(cli.LEGEND_LINES)} entries"


_BUILDERS: dict[str, Callable[..., tuple[str, str]]] = {
    "table": _preview_table,
    "advice": _preview_advice,
    "morning": _preview_morning,
    "weekly-review": _preview_weekly_review,
    "dashboard": _preview_dashboard,
    "full": _preview_full,
    "spend": _preview_spend,
    "money": lambda **kw: format_money_text(path=kw["path"], color=kw["color"]),
    "history": _preview_history,
    "legend": _preview_legend,
    **OPS_BUILDERS,
}


def _append_options_footer(body: str, options: tuple[tuple[str, str], ...], *, color: bool) -> str:
    if not options:
        return body
    lines = [body, "", paint("FLAGS", "2;36", color=color)]
    for flag, desc in options:
        lines.append(paint(f"  {flag:<24} {desc}", "2", color=color))
    return "\n".join(lines)


def render_preview(
    item: CommandItem,
    *,
    path: Path,
    width: int = 100,
    parser: argparse.ArgumentParser | None = None,
    color: bool = True,
) -> PreviewResult:
    """Render a read-only preview for *item* without mutating stores or network."""
    options = tuple(extract_subparser_options(parser, item.subparser)) if parser is not None else ()
    url = resolve_monitor_url() if item.kind == "web" or item.id == "dash" else None
    builder = _BUILDERS.get(item.id)
    if builder is None:
        return PreviewResult(item=item, body=item.summary, status=item.command, open_url=url, options=options)
    try:
        body, status = builder(item=item, path=path, width=width, color=color, url=url)
    except Exception as exc:
        err = paint(f"Preview unavailable ({exc})", "31", color=color)
        body = f"{err}\n\nCommand: {item.command}\n{item.summary}"
        status = f"error: {type(exc).__name__}"
    body = _append_options_footer(body, options, color=color)
    return PreviewResult(item=item, body=body, status=status, open_url=url, options=options)
