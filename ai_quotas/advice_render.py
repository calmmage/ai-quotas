"""Terminal rendering for quota advice: aligned columns, colour cues, width fallback."""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any

from ai_quotas.advice_capacity import format_portfolio_summary

OUT_LEFT = 5.0

VENDOR = {"claude": "38;5;180", "codex": "38;5;110", "grok": "38;5;114", "agy": "38;5;176"}
SECTIONS = (
    ("more", "▲", "USE MORE", "32", "used/left · cap · ↻ resets in · → send there"),
    ("idle", "○", "UNUSED", "34", "used/left · cap"),
    ("less", "▼", "USE LESS", "31", "used/left · cap · ↻ resets in · → switch to"),
    ("missing", "?", "NO READING", "33", "age of the last reading"),
)
NOTE = {
    "banked": "35",
    "banked_soon": "33",
    "banked_urgent": "1;31",
    "five_hour": "1;31",
    "five_hour_info": "33",
    "second": "2",
    "burn": "1;31",
    "idle": "2",
}
BAR = 8
_ANSI = re.compile(r"\033\[[0-9;]*m")
_CAP_MODES = {"full": "label_full", "total": "label_total", "usd": "label_usd"}
# (bars, short_notes, cap_mode, compact_layout)
_TABLE_TIERS = (
    (True, False, "full", False),
    (True, True, "full", False),
    (True, True, "total", False),
    (False, True, "total", False),
    (False, True, "usd", False),
    (False, True, "usd", True),
    (False, True, "none", True),
)


def span(hours: float) -> str:
    if hours < 1:
        return f"{max(1, round(hours * 60))}m"
    days, rest = divmod(int(hours), 24)
    return f"{days}d {rest}h" if days and rest else f"{days}d" if days else f"{rest}h"


def paint(text: str, code: str, on: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if on and code and text.strip() else text


def terminal_width() -> int:
    for fd in (1, 0, 2):  # at a launch stdout is captured, stdin is still the terminal
        try:
            return os.get_terminal_size(fd).columns
        except (OSError, ValueError):
            continue
    return int(os.getenv("COLUMNS") or 120)


def _cap_cell(row: dict[str, Any], cap_mode: str) -> tuple[str, bool]:
    field = _CAP_MODES.get(cap_mode)
    if not field:
        return "", False
    cap = row.get("capacity") or {}
    return str(cap.get(field) or ""), cap.get("price_kind") == "free"


def _row_cells(
    rows: list[dict[str, Any]],
    tone: str,
    *,
    bars: bool,
    short: bool,
    cap_mode: str,
    compact: bool,
) -> list[dict[str, Any]]:
    cells: list[dict[str, Any]] = []
    for row in rows:
        left, hours = row.get("left"), row.get("hours")
        used = row.get("used")
        if used is None and left is not None:
            used = max(0.0, 100.0 - float(left))
        fill = round(float(left) / 100 * BAR) if left is not None else 0
        pct = f"{float(used):.0f}/{float(left):.0f}%" if left is not None and used is not None else ""
        cap_txt, is_free = _cap_cell(row, cap_mode)
        arrow_txt = str(row.get("arrow") or "")
        if compact:
            arrow_txt = arrow_txt.replace(" has ", " ").replace("builds, basic tasks", "builds/basic")
        arrow = f"→ {arrow_txt}" if arrow_txt else ""
        note_idx = 2 if short else 1
        row_notes = []
        for n in row.get("notes") or []:
            txt = n[note_idx]
            if compact:
                txt = txt.replace(" · exp ", " ")
            row_notes.append((n[0], txt))
        cells.append({
            "name": row.get("title", ""),
            "account": row.get("label", ""),
            "fill": "█" * fill if left is not None and bars else "",
            "rest": "░" * (BAR - fill) if left is not None and bars else "",
            "used_prefix": f"{float(used):.0f}/" if pct else "",
            "left_suffix": f"{float(left):.0f}%" if pct else "",
            "pct": pct,
            "cap": cap_txt,
            "cap_free": is_free,
            "reset": f"↻ {span(hours)}" if hours else "",
            "hours": hours,
            "notes": row_notes,
            "arrow": arrow,
            "provider": row.get("provider"),
            "out": tone == "31" and left is not None and float(left) <= OUT_LEFT,
        })
    return cells


def _format_pct(cell: dict[str, Any], width: int, *, color: bool) -> str:
    pct = cell["pct"]
    pad = " " * max(0, width - len(pct))
    if not pct:
        return pad
    left_tone = "1;31" if cell["out"] else "1"
    return pad + paint(cell["used_prefix"], "2", color) + paint(cell["left_suffix"], left_tone, color)


def _table(
    rows: list[dict[str, Any]],
    tone: str,
    *,
    color: bool,
    bars: bool,
    short: bool = False,
    cap_mode: str = "full",
    compact: bool = False,
) -> list[str]:
    """Name · account · bar · used/left% · cap · ↻ resets in · notes · → where."""
    cells = _row_cells(rows, tone, bars=bars, short=short, cap_mode=cap_mode, compact=compact)

    def wide(key: str) -> int:
        return max(len(c[key]) for c in cells)

    cap_wide = wide("cap")
    notes_wide = max(len(" · ".join(text for _, text in c["notes"])) for c in cells)
    pct_wide = wide("pct")
    indent, gap = ("  ", " ") if compact else ("    ", "  ")
    lines: list[str] = []
    for c in cells:
        near = "1;31" if c["hours"] and c["hours"] < 24 else "33" if c["hours"] and c["hours"] < 48 else "2"
        plain_notes = " · ".join(text for _, text in c["notes"])
        notes = " · ".join(paint(text, NOTE.get(kind, ""), color) for kind, text in c["notes"])
        notes += " " * (notes_wide - len(plain_notes))
        parts = [
            paint(f"{c['name']:<{wide('name')}}", f"1;{VENDOR.get(c['provider'], '37')}", color),
            f"{c['account']:<{wide('account')}}",
        ]
        if bars:
            parts.append(paint(c["fill"], tone, color) + paint(c["rest"], "2", color) + " " * (BAR - len(c["fill"] + c["rest"])))
        parts.append(_format_pct(c, pct_wide, color=color))
        if cap_wide:
            cap_tone = "2" if c["cap_free"] else "36"
            parts.append(paint(f"{c['cap']:<{cap_wide}}", cap_tone, color))
        if wide("reset"):
            parts.append(paint(f"{c['reset']:<{wide('reset')}}", near, color))
        if notes_wide:
            parts.append(notes)
        if wide("arrow"):
            parts.append(paint(c["arrow"], "36", color))
        lines.append((indent + gap.join(parts)).rstrip())
    return lines


def _banner_line(advice: dict[str, Any], room: int, *, color: bool) -> str | None:
    cap = advice.get("capacity")
    if not isinstance(cap, dict) or not cap.get("priced_accounts"):
        return None
    for short in (False, True):
        text = format_portfolio_summary(cap, short=short)
        if not text:
            continue
        line = "  " + paint("capacity", "1", color) + "  " + paint(text, "36", color)
        if len(_ANSI.sub("", line)) <= room or short:
            return line
    return None


def _legend_for(legend: str, has_cap: bool) -> str:
    return legend if (not legend or has_cap) else legend.replace(" · cap", "")


def render(
    advice: dict[str, Any],
    *,
    reason: str | None = None,
    color: bool = False,
    width: int | None = None,
) -> str:
    """Sections with an icon and a colour, rows in aligned columns with graceful width degradation."""
    stamp = datetime.fromisoformat(advice["ts"])
    when = f" · {stamp:%a} {stamp.day} {stamp:%b} {stamp:%H:%M}" + (f" · {reason}" if reason else "")
    room = width or terminal_width()

    def fits(block: list[str]) -> bool:
        return all(len(_ANSI.sub("", row)) <= room for row in block)

    lines = ["  " + paint("quota advice", "1", color) + paint(when, "2", color)]
    if banner := _banner_line(advice, room, color=color):
        lines.append(banner)

    has_sections = False
    for key, icon, title, tone, legend in SECTIONS:
        rows = advice.get(key) or []
        if not rows:
            continue
        has_sections = True
        chosen_cap = "none"
        if key == "missing":
            names = max(len(row["title"]) for row in rows)
            table = [
                "    " + paint(f"{row['title']:<{names}}", f"1;{VENDOR.get(row['provider'], '37')}", color)
                + "  " + " · ".join(f"{label} {paint(age, '2', color)}" for label, age in row["ages"])
                for row in rows
            ]
            table = table if fits(table) else None
        else:
            table = None
            for bars, short, cap_mode, compact in _TABLE_TIERS:
                cand = _table(rows, tone, color=color, bars=bars, short=short, cap_mode=cap_mode, compact=compact)
                if fits(cand):
                    table, chosen_cap = cand, cap_mode
                    break
        has_cap = chosen_cap != "none" and any(_cap_cell(r, chosen_cap)[0] for r in rows)
        eff_legend = _legend_for(legend, has_cap)
        head = "  " + paint(f"{icon} {title}", f"1;{tone}", color)
        if table and eff_legend and fits([f"  {icon} {title}   {eff_legend}"]):
            head += paint(f"   {eff_legend}", "2", color)
        lines += ["", head, *(table or [f"    {row['text']}" for row in rows])]

    if not has_sections:
        lines += ["", "  " + paint("✓ nothing to change: every pool is on pace", "32", color)]
    return "\n".join(lines)


def brief(advice: dict[str, Any], *, color: bool = False) -> str:
    """The launch pause under the availability squares: one line per section, names and where to send.

    Petr, 8 Dec 2026: «right now the launcher shows some terminal version. I don't really find
    clear. So I want similar vertical bars preview» — the squares carry the numbers; this keeps
    his 23 Nov ask «which models need more usage» in a line each. Full table: ``ai-quotas advice``.
    """
    lines = []
    for key, icon, title, tone, _ in SECTIONS:
        rows = advice.get(key) or []
        if not rows or key == "missing":
            continue
        names = []
        for row in rows:
            name = f"{row['title']} {row.get('label') or ''}".strip()
            arrow = row.get("arrow")
            names.append(name + (paint(f" → {arrow}", "2", color) if arrow and key == "more" else ""))
        lines.append("  " + paint(f"{icon} {title.lower()}", f"1;{tone}", color) + "  " + " · ".join(names))
    return "\n".join(lines)
