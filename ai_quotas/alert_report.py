"""Structured event bundling and next-day comprehensive report card.

Petr, 12 Dec 2026: «For my 'ai-tools' alerts -> please instead of delivering them
immediately, bundle them all together and deliver a comprehensive report of events
on the next day».
"""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from ai_quotas import core
from ai_quotas.alert_text import first_line

QUOTAS_URL = "https://home.tail845ace.ts.net/quotas/"
MAX_SECTION_ITEMS = 20
_HEX_ID_RE = re.compile(r"\b[0-9a-f]{32,}\b", re.I)
_HEX_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_EMPTY_RE = re.compile(r"\b(unknown|N/A)\b", re.I)
_PRICE_RE = re.compile(r"(?<![\\$])\$(?=\d)")


def _clean_line(text: str) -> str:
    cleaned = _HEX_UUID_RE.sub("", _HEX_ID_RE.sub("", str(text or "")))
    cleaned = _EMPTY_RE.sub("", cleaned)
    return " ".join(cleaned.split()).strip(" ·-:")


def _rich_escape(text: str) -> str:
    return _PRICE_RE.sub(r"\$", html.escape(_clean_line(text)))


def build_log_entry(message: dict[str, Any], *, ts: str, urgent: bool = False) -> dict[str, Any]:
    """Convert one alert message into a backward-compatible structured JSONL record."""
    items = list(message.get("items") or [])
    primary = items[0] if items else {}
    head_text = str(message.get("title") or first_line(str(message.get("text") or "")))
    entry: dict[str, Any] = {
        "ts": ts,
        "kind": str(message.get("kind") or primary.get("kind") or "alert"),
        "head": head_text,
        "provider": message.get("provider") or primary.get("provider"),
        "account": message.get("account") or primary.get("account"),
        "window": primary.get("window"),
        "severity": primary.get("severity"),
        "urgent": bool(urgent),
        "visible": str(message.get("visible") or ""),
        "details": [str(line) for line in (message.get("fold") or []) if str(line).strip()],
    }
    if primary.get("refresh"):
        entry["refresh"] = primary["refresh"]
    return entry


def _window_start(state: dict[str, Any], now: datetime, tz: tzinfo) -> tuple[datetime, bool]:
    raw = state.get("bundle_cursor")
    cursor = core.parse_ts(raw) if isinstance(raw, str) else None
    if cursor is not None:
        cursor_utc = cursor.replace(tzinfo=cursor.tzinfo or UTC).astimezone(UTC)
        floor = now - timedelta(days=7)
        return (cursor_utc if cursor_utc > floor else floor), True
    local = now.astimezone(tz)
    yesterday_start = local.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    return yesterday_start.astimezone(UTC), False


def _parse_bundled_line(
    line: str, *, since: datetime, strict: bool, moment: datetime,
) -> dict[str, Any] | None:
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(entry, dict):
        return None
    ts = core.parse_ts(entry.get("ts"))
    if ts is None:
        return None
    ts_utc = ts.replace(tzinfo=ts.tzinfo or UTC).astimezone(UTC)
    if ts_utc > moment or (ts_utc <= since if strict else ts_utc < since):
        return None
    return entry


def read_bundled_events(
    log_file: Path, *, state: dict[str, Any], now: datetime, tz: tzinfo,
) -> list[dict[str, Any]]:
    """Read unbundled events from ``alert-log.jsonl`` using ``bundle_cursor`` when set."""
    if not log_file.is_file():
        return []
    moment = now.replace(tzinfo=now.tzinfo or UTC).astimezone(UTC)
    since, strict = _window_start(state, moment, tz)
    try:
        lines = log_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for line in lines[-2000:]:
        entry = _parse_bundled_line(line, since=since, strict=strict, moment=moment)
        if entry is None:
            continue
        key = (str(entry.get("ts") or ""), str(entry.get("kind") or ""),
               str(entry.get("head") or ""), str(entry.get("visible") or ""))
        if key not in seen:
            seen.add(key)
            out.append(entry)
    return out


def _categorize(events: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    buckets: dict[str, list[dict[str, Any]]] = {"burns": [], "spares": [], "resets": [], "other": []}
    for ev in events:
        kind = str(ev.get("kind") or "")
        if kind in {"urgent_burn", "burn"}:
            buckets["burns"].append(ev)
        elif kind in {"spare", "spare_urgent", "reset_soon", "credit_expiring"}:
            buckets["spares"].append(ev)
        elif kind == "reset":
            buckets["resets"].append(ev)
        else:
            buckets["other"].append(ev)
    return buckets


def _card_icon(buckets: dict[str, list[dict[str, Any]]]) -> str:
    if any(ev.get("kind") == "urgent_burn" or ev.get("severity") == "STOP" for ev in buckets["burns"]):
        return "stop"
    if buckets["burns"]:
        return "fire"
    if buckets["spares"]:
        return "clock"
    return "retry"


def _summary_line(events: list[dict[str, Any]], buckets: dict[str, list[dict[str, Any]]]) -> str:
    total = len(events)
    if not total:
        return "No quota events since yesterday"
    parts = []
    if n := len(buckets["burns"]):
        parts.append(f"{n} burn" if n == 1 else f"{n} burns")
    if n := len(buckets["spares"]):
        parts.append(f"{n} unused/expiring")
    if n := len(buckets["resets"]):
        parts.append(f"{n} refresh" if n == 1 else f"{n} refreshes")
    if n := len(buckets["other"]):
        parts.append(f"{n} other")
    lead = "1 event bundled since yesterday" if total == 1 else f"{total} events bundled since yesterday"
    return f"{lead} · {', '.join(parts)}" if parts else lead


def _attention_line(buckets: dict[str, list[dict[str, Any]]]) -> str:
    top = next((ev for ev in buckets["burns"] if ev.get("kind") == "urgent_burn"), None)
    if top is None and buckets["burns"]:
        top = buckets["burns"][0]
    if top is None:
        top = next((ev for ev in buckets["resets"] if ev.get("refresh") in {"manual", "unexpected"}), None)
    if top is None:
        return ""
    head_s = _clean_line(str(top.get("head") or ""))
    vis_s = _clean_line(str(top.get("visible") or ""))
    return f"Top item: {head_s} ({vis_s})" if vis_s else f"Top item: {head_s}"


def _event_stamp(entry: dict[str, Any], tz: tzinfo) -> str:
    ts = core.parse_ts(entry.get("ts"))
    if ts is None:
        return ""
    local = ts.replace(tzinfo=ts.tzinfo or UTC).astimezone(tz)
    return f"{local:%a %H:%M}"


def _format_rich_item(entry: dict[str, Any], tz: tzinfo) -> str:
    stamp = _event_stamp(entry, tz)
    head_s = _rich_escape(str(entry.get("head") or entry.get("kind") or "event"))
    vis_s = _rich_escape(str(entry.get("visible") or ""))
    details = [_rich_escape(d) for d in (entry.get("details") or []) if _clean_line(str(d))]
    prefix = f"{html.escape(stamp)} · " if stamp else ""
    body = f"<b>{head_s}</b>" + (f" — {vis_s}" if vis_s else "")
    if details:
        body += f" ({'; '.join(details[:3])})"
    return f"<li>{prefix}{body}</li>"


def _dashboard_buttons_html() -> str:
    try:
        import tg_kit

        specs = [tg_kit.buttons.spec("Quotas dashboard", url=QUOTAS_URL)]
        return tg_kit.buttons.row_html(tg_kit.buttons.row(specs))
    except Exception:
        return ""


def _format_fallback(
    title: str,
    summary: str,
    attention: str,
    sections: list[tuple[str, list[dict[str, Any]]]],
    tz: tzinfo,
) -> str:
    lines: list[str] = []
    for label, rows in sections:
        lines.append(f"{label} ({len(rows)})")
        for ev in rows:
            stamp = _event_stamp(ev, tz)
            head_s = _clean_line(str(ev.get("head") or ev.get("kind") or "event"))
            vis_s = _clean_line(str(ev.get("visible") or ""))
            details = [_clean_line(str(d)) for d in (ev.get("details") or []) if _clean_line(str(d))]
            row = f"{stamp} {head_s}".strip()
            if vis_s:
                row += f" — {vis_s}"
            if details:
                row += f" ({'; '.join(details[:2])})"
            lines.append(row)
    head_parts = [f"<b>{html.escape(title)}</b>", html.escape(summary)]
    if attention:
        head_parts.append(html.escape(attention))
    out = "\n".join(head_parts)
    if not lines:
        return out
    body = "\n".join(lines)
    if len(out) + len(body) > 3900:
        body = body[:3850].rsplit("\n", 1)[0] + "\n…"
    return out + "\n<blockquote expandable>" + html.escape(body) + "</blockquote>"


def format_events_card(
    events: list[dict[str, Any]], *, today: datetime, tz: tzinfo,
) -> tuple[str, str]:
    """Return ``(levs_card_rich_html, standard_html_fallback)`` for bundled events."""
    buckets = _categorize(events)
    icon = _card_icon(buckets)
    title = f"AI tools events · {today:%a} {today.day} {today:%b}"
    summary = _summary_line(events, buckets)
    attention = _attention_line(buckets)
    sections = [
        ("Burn alerts", buckets["burns"]),
        ("Unused quota and expiring resets", buckets["spares"]),
        ("Quota refreshes", buckets["resets"]),
        ("Other quota events", buckets["other"]),
    ]
    non_empty = [(label, rows) for label, rows in sections if rows]
    parts = [f"<p><b>{{{icon}}} {_rich_escape(title)}</b></p>", f"<p>{_rich_escape(summary)}</p>"]
    if attention:
        parts.append(f"<p>{_rich_escape(attention)}</p>")
    for label, rows in non_empty:
        shown = rows[:MAX_SECTION_ITEMS]
        items_html = "".join(_format_rich_item(ev, tz) for ev in shown)
        if len(rows) > MAX_SECTION_ITEMS:
            items_html += f"<li>…and {len(rows) - MAX_SECTION_ITEMS} more</li>"
        parts.append(f"<details><summary>{html.escape(label)} ({len(rows)})</summary><ul>{items_html}</ul></details>")
    if btn := _dashboard_buttons_html():
        parts.append(btn)
    fallback = _format_fallback(title, summary, attention, non_empty, tz)
    return "".join(parts), fallback
