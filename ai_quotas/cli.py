"""ai-quotas — subscription quota table (canonical human view).

Quota, remaining balance, reset and reading age for each account.
Immediately shows stored readings for every account. ``--refresh`` / ``-r``
collects first; regular samplers keep the cache updated. ``--full`` adds rates.

``--full`` retains the detailed burn/need rates and source notes.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_quotas import core
from ai_quotas.boosts import as_json_list, boost_states, format_boost_line, visible_boosts
from ai_quotas.reset_credits import remaining_total, summarize
from ai_quotas.accounts import latest_source, primary_accounts, primary_only, source_text, split_accounts
from ai_quotas.storage import load_boosts, load_reset_credits
from ai_quotas.collector import sample_now, sample_now_split
from ai_quotas.paths import ENV_AFTER_REGEN, database_path, samples_path, spend_path

ORDER = {"claude": 0, "codex": 1, "grok": 2, "openrouter": 3, "agy": 4, "muse": 5}
ADVISORY_VENDORS = ("claude", "codex", "grok", "agy")
VENDOR_SHORT = {
    "claude": "Claude",
    "codex": "Codex",
    "grok": "Grok",
    "agy": "Antigravity",
    "openrouter": "OpenRouter",
    "muse": "Muse",
}
DEFAULT_ALL_PROVIDERS = frozenset({"claude", "codex", "grok"})
AGY_DEFAULT_WINDOWS = frozenset(
    {
        "5h_gemini_pro",
        "week_gemini_pro",
        "week_gemini_argon",
    }
)
TITLES: dict[tuple[str, str], str] = {
    ("claude", "5h"): "Claude 5h",
    ("claude", "week"): "Claude week",
    ("claude", "week_fable"): "Claude Fable",
    ("codex", "week"): "Codex week",
    ("grok", "week"): "Grok week",
    ("agy", "5h_gemini_flash"): "Gemini Flash 5h",
    ("agy", "5h_gemini_pro"): "Gemini 5h",
    ("agy", "week_gemini_flash"): "Gemini Flash week",
    ("agy", "week_gemini_pro"): "Gemini week",
    ("agy", "week_gemini_argon"): "Argon cap",
    ("agy", "worst"): "Agy worst",
    ("openrouter", "credits"): "OpenRouter",
    ("openrouter", "unknown"): "OpenRouter",
    ("openrouter", "free_daily"): "OpenRouter free",
    ("muse", "week"): "Muse week",
    ("muse", "5h"): "Muse 5h",
}
_ANSI_DIM = "\033[2m"
VENDOR_COLOR: dict[str, str] = {
    "claude": "\033[38;5;180m",
    "codex": "\033[38;5;110m",
    "grok": "\033[38;5;114m",
    "agy": "\033[38;5;176m",
    "openrouter": "\033[38;5;245m",
    "muse": "\033[38;5;33m",
}

_INDENT = 2
_GAP = 2

REFRESH_MIN_AGE_SECONDS = 5 * 60
# Samplers on other machines tick on their own clocks: a row this close to
# the newest one is from the same round, not "carried over".
TICK_TOLERANCE_SECONDS = 45 * 60

_ANSI_RESET = "\033[0m"
_ANSI_RED = "\033[91m"
_ANSI_ORANGE = "\033[33m"
_ANSI_GREEN = "\033[32m"
_ANSI_CYAN = "\033[36m"
_ANSI_BLUE = "\033[94m"
_ANSI_SOFT_AMBER = "\033[38;5;180m"
_RESET_RED_FRAC = 1.0 / 7.0
_RESET_ORANGE_FRAC = 1.0 / 3.0
_RATE_GREEN_MAX = 1.5
_RATE_GREEN_MIN = 1.0 / _RATE_GREEN_MAX
_RATE_ORANGE_MAX = 2.0
_RATE_ORANGE_MIN = 1.0 / _RATE_ORANGE_MAX
_NEED_REM_SOFT = 1.5
_NEED_REM_STRONG = 2.0

PERIOD_RANK = {"month": 0, "week": 1, "5h": 2}
PERIOD_RANK_OTHER = 9


@dataclass(frozen=True)
class TableLayout:
    title: int
    used: int
    resets: int
    rate: int
    show_need: bool
    note: int


@dataclass
class DisplayRow:
    """Structured display model for ``--json`` (not raw sample rows)."""

    provider: str
    window: str
    title: str
    used_percent: float | None
    resets_at: str | None
    hours_to_reset: float | None
    window_hours: float | None
    burn_24h: float | None
    need_rem: float | None
    burn_tot: float | None
    need_avg: float | None
    unit: str
    scale: float
    colors: dict[str, str]
    status: str
    ts: str | None
    note: str | None = None
    # reset credits (docs/CONTRACT.md → "Reset credits"): only the vendor's
    # primary window carries them; other rows keep None.
    reset_credits_available: int | None = None
    remaining_percent_total: float | None = None

    @property
    def remaining_percent(self) -> float | None:
        if self.used_percent is None:
            return None
        return round(max(0.0, 100.0 - self.used_percent), 2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "window": self.window,
            "title": self.title,
            "used_percent": self.used_percent,
            "remaining_percent": self.remaining_percent,
            "reset_credits_available": self.reset_credits_available,
            "remaining_percent_total": self.remaining_percent_total,
            "resets_at": self.resets_at,
            "hours_to_reset": self.hours_to_reset,
            "window_hours": self.window_hours,
            "burn_24h": self.burn_24h,
            "need_rem": self.need_rem,
            "burn_tot": self.burn_tot,
            "need_avg": self.need_avg,
            "unit": self.unit,
            "scale": self.scale,
            "colors": self.colors,
            "status": self.status,
            "ts": self.ts,
            "note": self.note,
        }


def terminal_columns() -> int:
    raw = os.environ.get("COLUMNS")
    if raw:
        try:
            n = int(raw)
            if n > 0:
                return n
        except ValueError:
            pass
    return shutil.get_terminal_size(fallback=(80, 24)).columns


def _table_width(layout: TableLayout) -> int:
    n_rates = 4 if layout.show_need else 2
    w = (
        _INDENT
        + layout.title
        + 1
        + layout.used
        + _GAP
        + layout.resets
        + n_rates * (_GAP + layout.rate)
    )
    if layout.note > 0:
        w += _GAP + layout.note
    return w


def compute_layout(*, full: bool = False, columns: int | None = None) -> TableLayout:
    term = columns if columns is not None else terminal_columns()
    budget = max(40, term - 1)

    def shrink(
        title: int,
        used: int,
        resets: int,
        rate: int,
        *,
        show_need: bool,
        note: int,
        note_floor: int = 0,
    ) -> TableLayout:
        floors = {
            "title": 12,
            "used": 4,
            "resets": 7,
            "rate": 7,
            "note": note_floor,
        }
        cur = TableLayout(
            title=title,
            used=used,
            resets=resets,
            rate=rate,
            show_need=show_need,
            note=note,
        )
        order = ("title", "rate", "resets", "used", "note")
        for _ in range(200):
            if _table_width(cur) <= budget:
                return cur
            progressed = False
            for attr in order:
                val = getattr(cur, attr)
                floor = floors[attr]
                if val <= floor:
                    continue
                kwargs = {
                    "title": cur.title,
                    "used": cur.used,
                    "resets": cur.resets,
                    "rate": cur.rate,
                    "show_need": cur.show_need,
                    "note": cur.note,
                }
                kwargs[attr] = val - 1
                cur = TableLayout(**kwargs)
                progressed = True
                break
            if not progressed:
                return cur
        return cur

    lay = shrink(
        18, 5, 8, 8, show_need=True, note=18 if full else 0, note_floor=8 if full else 0
    )
    if _table_width(lay) <= budget:
        return lay
    lay = shrink(
        lay.title,
        lay.used,
        lay.resets,
        lay.rate,
        show_need=False,
        note=lay.note,
        note_floor=8 if full and lay.note else 0,
    )
    if _table_width(lay) <= budget or not lay.note:
        return lay
    return shrink(
        lay.title, lay.used, lay.resets, lay.rate, show_need=lay.show_need, note=0
    )


def rate_headers(rate_w: int) -> tuple[str, str, str, str]:
    if rate_w >= 8:
        return "burn 24h", "need rem", "burn tot", "need avg"
    return "b24h", "need", "btot", "navg"


def _fit_title(title: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(title) <= width:
        return f"{title:<{width}}"
    if width <= 1:
        return title[:width]
    return title[: width - 1] + "…"


def load_latest(path: Path | None = None) -> tuple[list[dict], str | None]:
    samples = core.without_orca_antigravity(core.load_samples(path))
    latest = core.latest_by_key(samples)
    newest = None
    for row in samples:
        ts = row.get("ts")
        if isinstance(ts, str) and (newest is None or ts > newest):
            newest = ts
    return list(latest.values()), newest


def human_delta(resets_at: str | None) -> str:
    if not resets_at:
        return "—"
    try:
        dt = datetime.fromisoformat(resets_at.replace("Z", "+00:00"))
    except ValueError:
        return "—"
    secs = (dt - datetime.now(timezone.utc)).total_seconds()
    if secs < 0:
        return "due"
    hours = int(secs) // 3600
    d, h = divmod(hours, 24)
    if d:
        return f"{d}d {h}h"
    return f"{h}h"


def color_resets_in(
    text: str,
    *,
    hours_to_reset: float | None,
    window_hours: float | None,
    width: int = 8,
) -> str:
    padded = f"{text:>{width}}"
    if text in {"—", "?"} or window_hours is None or window_hours <= 0:
        return padded
    if text == "due" or hours_to_reset is None or hours_to_reset <= 0:
        return f"{_ANSI_RED}{padded}{_ANSI_RESET}"
    frac = hours_to_reset / window_hours
    if frac <= _RESET_RED_FRAC:
        return f"{_ANSI_RED}{padded}{_ANSI_RESET}"
    if frac <= _RESET_ORANGE_FRAC:
        return f"{_ANSI_ORANGE}{padded}{_ANSI_RESET}"
    return padded


def color_enum_vs_ref(rate: float | None, ref: float | None) -> str:
    """Color enum for JSON display model."""
    if rate is None or ref is None or ref <= 0:
        return "neutral"
    if rate <= 0:
        return "under_strong"
    ratio = rate / ref
    if ratio >= _RATE_ORANGE_MAX:
        return "over_strong"
    if ratio > _RATE_GREEN_MAX:
        return "over_mild"
    if ratio <= _RATE_ORANGE_MIN:
        return "under_strong"
    if ratio < _RATE_GREEN_MIN:
        return "under_mild"
    return "on_target"


def color_enum_need_rem(need_rem: float | None, need_avg: float | None) -> str:
    if need_rem is None or need_avg is None or need_avg <= 0:
        return "neutral"
    ratio = need_rem / need_avg
    if ratio >= _NEED_REM_STRONG:
        return "pressure_strong"
    if ratio >= _NEED_REM_SOFT:
        return "pressure_soft"
    return "neutral"


def color_enum_resets(
    hours_to_reset: float | None, window_hours: float | None
) -> str:
    if window_hours is None or window_hours <= 0:
        return "neutral"
    if hours_to_reset is None or hours_to_reset <= 0:
        return "due"
    frac = hours_to_reset / window_hours
    if frac <= _RESET_RED_FRAC:
        return "soon"
    if frac <= _RESET_ORANGE_FRAC:
        return "approaching"
    return "ok"


def color_vs_ref(text: str, rate: float | None, ref: float | None) -> str:
    if rate is None or ref is None or ref <= 0:
        return text
    if rate <= 0:
        return f"{_ANSI_BLUE}{text}{_ANSI_RESET}"
    ratio = rate / ref
    if ratio >= _RATE_ORANGE_MAX:
        return f"{_ANSI_RED}{text}{_ANSI_RESET}"
    if ratio > _RATE_GREEN_MAX:
        return f"{_ANSI_ORANGE}{text}{_ANSI_RESET}"
    if ratio <= _RATE_ORANGE_MIN:
        return f"{_ANSI_BLUE}{text}{_ANSI_RESET}"
    if ratio < _RATE_GREEN_MIN:
        return f"{_ANSI_CYAN}{text}{_ANSI_RESET}"
    return f"{_ANSI_GREEN}{text}{_ANSI_RESET}"


def color_need_rem_pressure(
    text: str,
    need_rem: float | None,
    need_avg: float | None,
) -> str:
    if need_rem is None or need_avg is None or need_avg <= 0:
        return text
    ratio = need_rem / need_avg
    if ratio >= _NEED_REM_STRONG:
        return f"{_ANSI_ORANGE}{text}{_ANSI_RESET}"
    if ratio >= _NEED_REM_SOFT:
        return f"{_ANSI_SOFT_AMBER}{text}{_ANSI_RESET}"
    return text


def fmt_rate_value(rate: float | None, *, scale: float) -> str:
    if rate is None:
        return "—"
    v = rate * scale
    if abs(v) >= 100:
        return f"{v:.0f}"
    if abs(v) >= 10:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    if abs(v) >= 1:
        return f"{v:.1f}"
    return f"{v:.2f}".rstrip("0").rstrip(".")


def same_tick(ts: Any, newest: str | None) -> bool:
    """True when ``ts`` belongs to the newest sampling round."""
    if not isinstance(ts, str) or not newest:
        return True
    if ts == newest:
        return True
    a, b = core.parse_ts(ts), core.parse_ts(newest)
    if a is None or b is None:
        return False
    return (b - a).total_seconds() <= TICK_TOLERANCE_SECONDS


def human_ago(ts: str) -> str:
    try:
        secs = (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds()
    except ValueError:
        return "?"
    mins = int(secs // 60)
    if mins < 60:
        return f"{mins}m"
    return f"{mins // 60}h{mins % 60:02d}m"


def used_cell(row: dict) -> str:
    pct = row.get("used_percent")
    if pct is not None:
        return f"{float(pct):.0f}%"
    return "—"


def format_rate_cell(
    rate: float | None,
    *,
    scale: float,
    unit: str,
    width: int = 8,
    ref: float | None = None,
    color: bool = False,
) -> str:
    raw = fmt_rate_value(rate, scale=scale)
    if raw == "—":
        body = "—"
    else:
        body = f"{raw}{unit}"
    padded = f"{body:>{width}}"
    if not color:
        return padded
    pad = max(0, width - len(body))
    colored = color_vs_ref(body, rate, ref)
    return " " * pad + colored


def filter_default_rows(rows: list[dict], *, full: bool = False) -> list[dict]:
    if full:
        return list(rows)
    out: list[dict] = []
    for r in rows:
        provider = str(r.get("provider") or "?")
        window = str(r.get("window") or "")
        if window.startswith("5h"):
            continue
        if provider in DEFAULT_ALL_PROVIDERS:
            out.append(r)
        elif provider == "agy" and window in AGY_DEFAULT_WINDOWS:
            out.append(r)
    return out


def row_title(provider: str, window: str) -> str:
    return TITLES.get((provider, window), f"{provider} {window}")


def color_title(provider: str, title: str, *, width: int = 18) -> str:
    padded = _fit_title(title, width)
    color = VENDOR_COLOR.get(provider)
    if not color:
        return padded
    return f"{color}{padded}{_ANSI_RESET}"


def period_rank(window: str) -> int:
    w = (window or "").lower()
    if w == "month" or w.startswith("month"):
        return PERIOD_RANK["month"]
    if w == "week" or w.startswith("week"):
        return PERIOD_RANK["week"]
    if w == "5h" or w.startswith("5h"):
        return PERIOD_RANK["5h"]
    return PERIOD_RANK_OTHER


def sort_rows(rows: list[dict], *, by: str = "period") -> list[dict]:
    def vendor_key(r: dict) -> tuple:
        provider = str(r.get("provider") or "?")
        window = str(r.get("window") or "?")
        return (
            ORDER.get(provider, 9),
            period_rank(window),
            row_title(provider, window),
        )

    def period_key(r: dict) -> tuple:
        provider = str(r.get("provider") or "?")
        window = str(r.get("window") or "?")
        return (
            period_rank(window),
            ORDER.get(provider, 9),
            row_title(provider, window),
        )

    key = vendor_key if by == "vendor" else period_key
    return sorted(rows, key=key)


LEGEND_LINES = (
    "used      = used% of quota (all vendors; no absolute tokens/units for now)",
    "burn 24h  ↔ need rem   recent rate vs rate to finish remaining by reset",
    "burn tot  ↔ need avg   period-average vs even-spend over full window",
    "units     = %/h (5h windows) or %/d (week/month) — share of quota",
    "lanes     = month / week / 5h swimlanes (period sort)",
    "colors    = green on target · warm=OVER (orange→red) · cool=UNDER (cyan→blue)",
    "need rem  = soft amber/orange when ≫ need avg (must accelerate to finish quota)",
    "resets    = red ≤1/7 of window left · orange ≤1/3 · white otherwise",
    "default   = every account; weekly/monthly quotas; --full adds burn rates and all windows",
    "refresh   = immediate saved readings; -r fetches now; --no-refresh stays offline",
)


def print_legend() -> None:
    print()
    for line in LEGEND_LINES:
        if line.startswith("colors"):
            print(
                "  colors    = "
                f"{_ANSI_GREEN}green{_ANSI_RESET} on target · "
                f"OVER {_ANSI_ORANGE}orange{_ANSI_RESET}→{_ANSI_RED}red{_ANSI_RESET} · "
                f"UNDER {_ANSI_CYAN}cyan{_ANSI_RESET}→{_ANSI_BLUE}blue{_ANSI_RESET}"
            )
        elif line.startswith("need rem"):
            print(
                "  need rem  = "
                f"{_ANSI_SOFT_AMBER}amber{_ANSI_RESET}/"
                f"{_ANSI_ORANGE}orange{_ANSI_RESET} when ≫ need avg "
                "(accelerate to finish quota)"
            )
        elif line.startswith("resets"):
            print(
                "  resets    = "
                f"{_ANSI_RED}red{_ANSI_RESET} ≤1/7 of window left · "
                f"{_ANSI_ORANGE}orange{_ANSI_RESET} ≤1/3 · white otherwise"
            )
        else:
            print(f"  {line}")
    print()


def _pick_primary_row(rows: list[dict], provider: str) -> dict | None:
    group = [r for r in rows if str(r.get("provider")) == provider]
    if not group:
        return None
    by_win = {str(r.get("window") or ""): r for r in group}
    if provider == "claude":
        return by_win.get("week")
    for key in ("week", "month"):
        if key in by_win:
            return by_win[key]
    weekish = [
        r
        for r in group
        if str(r.get("window") or "").startswith("week")
        and str(r.get("window")) != "worst"
    ]
    if weekish:
        return max(weekish, key=lambda r: float(r.get("used_percent") or 0))
    five = [r for r in group if str(r.get("window") or "").startswith("5h")]
    if five:
        return max(five, key=lambda r: float(r.get("used_percent") or 0))
    return group[0]


def _fmt_left(hours: float | None) -> str:
    if hours is None:
        return "?"
    if hours < 0:
        return "due"
    if hours < 24:
        return f"{int(hours)}h left"
    d, h = divmod(int(hours), 24)
    return f"{d}d {h}h left" if h else f"{d}d left"


def corrective_advisory(
    rows: list[dict],
    metrics_by_key: dict[tuple[str, str], dict[str, Any]],
) -> list[str]:
    snaps: list[dict[str, Any]] = []
    for provider in ADVISORY_VENDORS:
        r = _pick_primary_row(rows, provider)
        if r is None:
            continue
        used = float(r["used_percent"])
        window = str(r.get("window") or "?")
        m = metrics_by_key.get((provider, window)) or {}
        htr = m.get("hours_to_reset")
        wh = m.get("window_hours")
        hours = float(htr) if htr is not None else None
        win_h = float(wh) if wh is not None and float(wh) > 0 else None
        burn_tot = m.get("trend_total_pct_per_hour")
        burn_24h = m.get("trend_24h_pct_per_hour")
        need_avg = (100.0 / win_h) if win_h else None
        rem = max(0.0, 100.0 - used)
        need_rem = (rem / hours) if hours is not None and hours > 0 else None

        frac_left: float | None = None
        if hours is not None and win_h:
            frac_left = max(0.0, min(1.0, hours / win_h))
        elapsed_frac = (1.0 - frac_left) if frac_left is not None else None

        less = 0.0
        reason_less = ""
        if used >= 85:
            less, reason_less = 100 + used, "near cap"
        elif used >= 70 and frac_left is not None and frac_left > 0.25:
            less, reason_less = 70 + used, "heavy use"
        if (
            hours is not None
            and hours > 0
            and burn_tot is not None
            and need_avg is not None
            and need_avg > 0
            and float(burn_tot) >= 1.5 * need_avg
            and used >= 40
        ):
            score = 60 + float(burn_tot) / need_avg * 10
            if score > less:
                less, reason_less = score, "burn ≫ pace"
        if (
            hours is not None
            and hours > 0
            and burn_24h is not None
            and need_rem is not None
            and need_rem > 0
            and float(burn_24h) >= 1.5 * need_rem
            and rem <= 40
        ):
            score = 85 + float(burn_24h) / need_rem * 10
            if score > less:
                less, reason_less = score, "24h will exhaust"

        more = 0.0
        reason_more = ""
        deep_into = elapsed_frac is not None and elapsed_frac >= 0.40
        if deep_into and used <= 8:
            more, reason_more = 90 - used, "barely touched"
        elif (
            deep_into
            and elapsed_frac is not None
            and used < 0.35 * (elapsed_frac * 100)
            and used <= 25
        ):
            more, reason_more = 70 + (elapsed_frac * 100 - used), "far behind clock"
        elif (
            deep_into
            and burn_tot is not None
            and need_avg is not None
            and need_avg > 0
            and float(burn_tot) <= 0.30 * need_avg
            and used <= 15
        ):
            more, reason_more = 65, "burn ≪ pace"
        if hours is not None and hours > 0:
            if hours <= 24 and rem >= 30:
                score = 80 + rem * 0.2
                if score > more:
                    more, reason_more = score, "reset soon · burn remaining"
            elif hours <= 48 and rem >= 50:
                score = 65 + rem * 0.15
                if score > more:
                    more, reason_more = score, "half left · <2d"
        if more > 0:
            more += (4 - ORDER.get(provider, 4)) * 2

        snaps.append(
            {
                "provider": provider,
                "window": window,
                "used": used,
                "hours": hours,
                "less": less,
                "more": more,
                "reason_less": reason_less,
                "reason_more": reason_more,
                "name": VENDOR_SHORT.get(provider, provider),
            }
        )

    if not snaps:
        return []

    HEAVY = 60.0
    lines: list[str] = []

    throttle = max(snaps, key=lambda s: (s["less"], -ORDER.get(s["provider"], 9)))
    throttled = throttle["less"] >= HEAVY
    if throttled:
        why = f" · {throttle['reason_less']}" if throttle["reason_less"] else ""
        lines.append(
            f"use less  {throttle['name']}  "
            f"({throttle['used']:.0f}% · {_fmt_left(throttle['hours'])}{why})"
        )

    boost = max(snaps, key=lambda s: (s["more"], -ORDER.get(s["provider"], 9)))
    boost_ok = boost["more"] >= HEAVY and (
        not throttled or boost["provider"] != throttle["provider"]
    )
    if boost_ok:
        why = f" · {boost['reason_more']}" if boost["reason_more"] else ""
        lines.append(
            f"use more  {boost['name']}  "
            f"({boost['used']:.0f}% · {_fmt_left(boost['hours'])}{why})"
        )

    if throttled:
        free = [
            s
            for s in snaps
            if ORDER.get(s["provider"], 9) > ORDER.get(throttle["provider"], 0)
            and s["used"] <= 12
            and (s["hours"] is None or s["hours"] >= 48)
        ]
        free.sort(key=lambda s: ORDER.get(s["provider"], 9))
        if free:
            names = " / ".join(s["name"] for s in free[:2])
            lines.append(f"spill     {names}  (free)")

    return lines[:3]


def print_corrective(lines: list[str]) -> None:
    if not lines:
        return
    print(f"  {_ANSI_DIM}corrective{_ANSI_RESET}")
    for line in lines:
        if line.startswith("use less"):
            print(f"  {_ANSI_ORANGE}→{_ANSI_RESET} {line}")
        elif line.startswith("use more"):
            print(f"  {_ANSI_GREEN}→{_ANSI_RESET} {line}")
        else:
            print(f"  {_ANSI_DIM}→{_ANSI_RESET} {line}")
    print()


def prepare_rows(
    rows: list[dict],
    newest: str | None,
    *,
    full: bool,
    sort_by: str = "period",
) -> tuple[list[dict], dict[tuple[str, str], dict[str, Any]], list[dict]]:
    """Filter/sort rows and compute metrics. Returns (rows, metrics, stale)."""
    fresh_providers = {r.get("provider") for r in rows if same_tick(r.get("ts"), newest)}
    rows = [
        r
        for r in rows
        if not (
            not same_tick(r.get("ts"), newest)
            and r.get("status") != "ok"
            and r.get("provider") in fresh_providers
        )
    ]
    rows = [
        r
        for r in rows
        if r.get("status") == "ok"
        and r.get("used_percent") is not None
        and str(r.get("window") or "") != "overage_credits"
    ]
    rows = filter_default_rows(rows, full=full)
    rows = sort_rows(rows, by=sort_by)

    samples = core.load_samples()
    # Prefer path that matches what load_latest used — caller sets env/path
    metrics_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    now = datetime.now(timezone.utc).astimezone()
    for r in rows:
        if r.get("status") != "ok" or r.get("used_percent") is None:
            continue
        key = (str(r.get("provider")), str(r.get("window")))
        metrics_by_key[key] = core.metrics_for_row(samples, r, now)

    stale: list[dict] = []
    for r in rows:
        if not same_tick(r.get("ts"), newest):
            stale.append(r)
    return rows, metrics_by_key, stale


def table_rows(
    *,
    full: bool = False,
    sort_by: str = "period",
    percent_only: bool = True,
    path: str | Path | None = None,
    samples: list[dict] | None = None,
    reset_credits: dict[str, dict[str, Any]] | None = None,
) -> list[DisplayRow]:
    """Lib surface: build display-model rows (metrics + burn pairs + color enums)."""
    del percent_only  # always %-only by contract
    if samples is None:
        samples = core.load_samples(path)
    samples = core.without_orca_antigravity(samples)
    latest = core.latest_by_key(samples)
    rows = list(latest.values())
    newest = None
    for row in samples:
        ts = row.get("ts")
        if isinstance(ts, str) and (newest is None or ts > newest):
            newest = ts
    rows, metrics_by_key, _stale = prepare_rows(
        rows, newest, full=full, sort_by=sort_by
    )
    # Recompute metrics from the samples we already have
    now = datetime.now(timezone.utc).astimezone()
    metrics_by_key = {}
    for r in rows:
        key = (str(r.get("provider")), str(r.get("window")))
        metrics_by_key[key] = core.metrics_for_row(samples, r, now)

    credits = reset_credit_summary(path) if reset_credits is None else reset_credits
    primary_windows = {
        str(p): str(w)
        for p, w in (
            (r.get("provider"), r.get("window"))
            for r in (_pick_primary_row(rows, prov) for prov in {str(x.get("provider")) for x in rows})
            if r is not None
        )
    }
    out: list[DisplayRow] = []
    for r in rows:
        provider = str(r.get("provider") or "?")
        window = str(r.get("window") or "?")
        m = metrics_by_key.get((provider, window))
        bm = core.burn_metrics(r, m)
        note = None
        if not same_tick(r.get("ts"), newest):
            note = f"stale {human_ago(r['ts'])}"
        avail: int | None = None
        total: float | None = None
        block = credits.get(provider, {})
        show_resets = primary_windows.get(provider) == window or (provider == "claude" and window == "week_fable")
        if show_resets and block.get("status") in {"available", "none"}:
            avail = sum((c.get("scope") or "week") == window for c in block.get("credits", []))
            total = remaining_total(
                float(r["used_percent"]) if r.get("used_percent") is not None else None,
                avail,
            )
        out.append(
            DisplayRow(
                provider=provider,
                window=window,
                title=row_title(provider, window),
                used_percent=float(r["used_percent"])
                if r.get("used_percent") is not None
                else None,
                resets_at=r.get("resets_at") if isinstance(r.get("resets_at"), str) else None,
                hours_to_reset=bm["hours_to_reset"],
                window_hours=bm["window_hours"],
                burn_24h=bm["burn_24h"],
                need_rem=bm["need_rem"],
                burn_tot=bm["burn_tot"],
                need_avg=bm["need_avg"],
                unit=str(bm["unit"]),
                scale=float(bm["scale"]),
                colors={
                    "burn_24h": color_enum_vs_ref(bm["burn_24h"], bm["need_rem"]),
                    "burn_tot": color_enum_vs_ref(bm["burn_tot"], bm["need_avg"]),
                    "need_rem": color_enum_need_rem(bm["need_rem"], bm["need_avg"]),
                    "resets": color_enum_resets(
                        bm["hours_to_reset"], bm["window_hours"]
                    ),
                },
                status=str(r.get("status") or "ok"),
                ts=r.get("ts") if isinstance(r.get("ts"), str) else None,
                note=note,
                reset_credits_available=avail,
                remaining_percent_total=total,
            )
        )
    return out


def reset_credit_summary(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Per-provider reset-credit block of the primary account (see
    ai_quotas.reset_credits.summarize; other logins: account_source_lines)."""
    try:
        rows = load_reset_credits(samples_path(path))
        rows = primary_only(rows, core.load_samples(path))
    except Exception:
        return {}
    return summarize(rows)


def account_source_lines(
    path: str | Path | None = None, providers: list[str] | None = None
) -> list[str]:
    """Where the table's numbers came from, plus each other login's latest reading.

        source  claude  alice@example.com · example-mac
        other   codex   bob@example.com · example-mac  week 14% left · 1 reset
    """
    try:
        samples = core.without_orca_antigravity(core.load_samples(path, all_accounts=True))
    except Exception:
        return []
    try:
        credit_rows = load_reset_credits(samples_path(path))
    except Exception:
        credit_rows = []
    primaries = primary_accounts([*samples, *credit_rows])
    primary, others = split_accounts(samples, primaries)
    _, other_credits = split_accounts(credit_rows, primaries)
    wanted = providers or sorted({str(r.get("provider")) for r in primary})
    width = max([len(p) for p in wanted] + [len(p) for p, _ in others] + [6])
    lines: list[str] = []
    label = "source"
    for prov in wanted:
        text = source_text(latest_source(r for r in primary if r.get("provider") == prov))
        if text:
            lines.append(f"{label:<7} {prov:<{width}}  {text}")
            label = ""
    label = "other"
    for (prov, acct), rows in sorted(others.items()):
        src = latest_source(rows)
        bits: list[str] = []
        latest = core.latest_ok_by_provider_window(rows)
        for (_p, window), row in sorted(latest.items(), key=lambda kv: period_rank(kv[0][1])):
            if window in {"overage_credits", "credits_balance"} or window.startswith("5h"):
                continue
            if prov == "agy" and window not in AGY_DEFAULT_WINDOWS:
                continue  # same two buckets as the table, not every model alias
            name = TITLES.get((prov, window), window) if prov == "agy" else window
            bits.append(f"{name} {100 - float(row['used_percent']):.0f}% left")
        block = summarize(other_credits.get((prov, acct), [])).get(prov, {})
        if block.get("status") in {"available", "none"}:
            n = int(block.get("available") or 0)
            bits.append(f"{n} reset{'s' if n != 1 else ''}")
        if not bits:
            status = next((r for r in reversed(rows) if r.get("reason")), None)
            bits.append(f"no reading: {status.get('reason')}" if status else "no reading")
        lines.append(f"{label:<7} {prov:<{width}}  {source_text(src) or acct}  {' · '.join(bits)}")
        label = ""
    return lines


def boost_summary(path: str | Path | None = None) -> list[dict[str, Any]]:
    """All stored boosts with derived lifecycle (docs/CONTRACT.md → Boosts)."""
    try:
        rows = load_boosts(samples_path(path))
    except Exception:
        return []
    return as_json_list(boost_states(rows))


def format_reset_credit_line(credits: dict[str, dict[str, Any]], providers: list[str]) -> str:
    """One-line human summary: `resets: codex 1 (exp 21 Sep, 17d) · grok 1 (exp 12 Sep, 8d) · claude —`."""
    parts: list[str] = []
    for prov in providers:
        block = credits.get(prov)
        if block is None:
            parts.append(f"{prov} ?")
            continue
        n = int(block.get("available") or 0)
        if n and block.get("status") == "available":
            nxt = block["credits"][0]
            exp = core.parse_ts(nxt.get("expires_at"))
            hrs = nxt.get("expires_in_hours")
            when = exp.astimezone().strftime("%d %b") if exp else "?"
            left = f", {hrs / 24:.0f}d" if isinstance(hrs, (int, float)) and hrs >= 48 else (
                f", {hrs:.0f}h" if isinstance(hrs, (int, float)) else ""
            )
            parts.append(f"{prov} {n} (exp {when}{left})")
        elif block.get("status") == "none":
            parts.append(f"{prov} 0")
        else:
            parts.append(f"{prov} —")
    return "resets: " + " · ".join(parts)


def _usd_text(amount: float) -> str:
    cents = int(round(float(amount) * 100))
    sign = "-" if cents < 0 else ""
    dollars, rem = divmod(abs(cents), 100)
    if rem:
        return f"{sign}${dollars}.{rem:02d}"
    return f"{sign}${dollars}"


def _expiry_phrase(expires_at: str, *, now: datetime | None = None) -> str:
    exp = core.parse_ts(expires_at)
    if exp is None:
        return "exp ?"
    ref = now or datetime.now(timezone.utc).astimezone()
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    when = exp.astimezone().strftime("%d %b")
    hours = (exp - ref).total_seconds() / 3600.0
    if hours >= 48:
        return f"exp {when}, {hours / 24:.0f}d"
    if hours >= 0:
        return f"exp {when}, {hours:.0f}h"
    return f"exp {when}"


def format_credit_balance_line(rows: list[dict], *, now: datetime | None = None) -> str:
    """`credits: grok $10 (no expiry published)` or with a vendor expiry date.

    Null used% rows never appear in the quota table. This line is that figure.
    """
    latest: dict[str, dict] = {}
    grants: dict[str, str] = {}
    for row in rows:
        if row.get("status") != "ok":
            continue
        provider = row.get("provider")
        if not isinstance(provider, str):
            continue
        if row.get("window") == "credits_balance" and isinstance(row.get("remaining"), (int, float)):
            prev = latest.get(provider)
            if prev is None or str(row.get("ts") or "") >= str(prev.get("ts") or ""):
                latest[provider] = row
        if row.get("window") == "credit_grant" and isinstance(row.get("expires_at"), str):
            exp_raw = row["expires_at"]
            exp = core.parse_ts(exp_raw)
            ref = now or datetime.now(timezone.utc)
            if exp is not None and (exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)) <= (
                ref if ref.tzinfo else ref.replace(tzinfo=timezone.utc)
            ):
                continue
            prev_exp = grants.get(provider)
            if prev_exp is None or exp_raw < prev_exp:
                grants[provider] = exp_raw
    if not latest:
        return ""
    parts: list[str] = []
    for provider in sorted(latest, key=lambda name: (ORDER.get(name, 9), name)):
        row = latest[provider]
        unit = row.get("unit") or "credits"
        remaining = float(row["remaining"])
        amount = _usd_text(remaining) if unit == "usd" else f"{round(remaining):,} {unit}"
        expires_at = row.get("expires_at") if isinstance(row.get("expires_at"), str) else None
        if expires_at is None:
            expires_at = grants.get(provider)
        if expires_at:
            parts.append(f"{provider} {amount} ({_expiry_phrase(expires_at, now=now)})")
        elif row.get("expiry") == "unknown":
            parts.append(f"{provider} {amount} (no expiry published)")
        else:
            parts.append(f"{provider} {amount}")
    return "credits: " + " · ".join(parts)


def print_live_table(
    rows: list[dict],
    newest: str | None,
    *,
    full: bool,
    sort_by: str = "period",
    legend: bool = False,
    advisory: bool = True,
    samples_path_override: Path | None = None,
    samples: list[dict] | None = None,
    columns: int | None = None,
) -> int:
    # Load samples for metrics through the same path resolution
    if samples is None:
        if samples_path_override is not None:
            samples = core.load_samples(samples_path_override)
        else:
            samples = core.load_samples()

    fresh_providers = {r.get("provider") for r in rows if same_tick(r.get("ts"), newest)}
    rows = [
        r
        for r in rows
        if not (
            not same_tick(r.get("ts"), newest)
            and r.get("status") != "ok"
            and r.get("provider") in fresh_providers
        )
    ]
    rows = [
        r
        for r in rows
        if r.get("status") == "ok"
        and r.get("used_percent") is not None
        and str(r.get("window") or "") != "overage_credits"
    ]
    rows = filter_default_rows(rows, full=full)
    rows = sort_rows(rows, by=sort_by)

    metrics_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    now = datetime.now(timezone.utc).astimezone()
    for r in rows:
        if r.get("status") != "ok" or r.get("used_percent") is None:
            continue
        key = (str(r.get("provider")), str(r.get("window")))
        metrics_by_key[key] = core.metrics_for_row(samples, r, now)

    age = ""
    if newest:
        try:
            delta = datetime.now(timezone.utc) - datetime.fromisoformat(newest)
            mins = int(delta.total_seconds() // 60)
            age = f"  (as of {mins}m ago)" if mins else "  (just now)"
        except ValueError:
            pass

    lay = compute_layout(full=full, columns=columns)
    h_b24, h_need, h_btot, h_navg = rate_headers(lay.rate)
    mode = "" if full else "  [default; --full for all + notes]"
    print(f"\n  AI SUBSCRIPTION QUOTA{age}{mode}\n")
    gap = " " * _GAP
    header = (
        f"{' ' * _INDENT}{'quota':<{lay.title}} {'used':>{lay.used}}"
        f"{gap}{'resets':>{lay.resets}}"
        f"{gap}{h_b24:>{lay.rate}}"
    )
    rule = (
        f"{' ' * _INDENT}{'─' * lay.title} {'─' * lay.used}"
        f"{gap}{'─' * lay.resets}"
        f"{gap}{'─' * lay.rate}"
    )
    if lay.show_need:
        header += f"{gap}{h_need:>{lay.rate}}"
        rule += f"{gap}{'─' * lay.rate}"
    header += f"{gap}{h_btot:>{lay.rate}}"
    rule += f"{gap}{'─' * lay.rate}"
    if lay.show_need:
        header += f"{gap}{h_navg:>{lay.rate}}"
        rule += f"{gap}{'─' * lay.rate}"
    if lay.note > 0:
        header += f"{gap}{'note':<{lay.note}}"
        rule += f"{gap}{'─' * lay.note}"
    print(header)
    print(rule)

    def period_lane_name(window: str) -> str:
        rank = period_rank(window)
        return {0: "month", 1: "week", 2: "5h"}.get(rank, "other")

    def print_swimlane(name: str) -> None:
        print(f"  {_ANSI_DIM}· · · {name} · · ·{_ANSI_RESET}")

    stale: list[dict] = []
    last_lane: str | None = None
    for r in rows:
        provider = str(r.get("provider", "?"))
        raw_window = str(r.get("window") or "?")
        title = row_title(provider, raw_window)
        m = metrics_by_key.get((provider, raw_window))
        bm = core.burn_metrics(r, m)
        scale = float(bm["scale"])
        unit = str(bm["unit"])

        if sort_by == "period":
            lane = period_lane_name(raw_window)
            if lane != last_lane:
                print_swimlane(lane)
                last_lane = lane

        used_txt = f"{used_cell(r):>{lay.used}}"
        resets_col = color_resets_in(
            human_delta(r.get("resets_at")),
            hours_to_reset=bm["hours_to_reset"],
            window_hours=bm["window_hours"],
            width=lay.resets,
        )
        burn_24h_txt = format_rate_cell(
            bm["burn_24h"],
            scale=scale,
            unit=unit,
            width=lay.rate,
            ref=bm["need_rem"],
            color=True,
        )
        burn_tot_txt = format_rate_cell(
            bm["burn_tot"],
            scale=scale,
            unit=unit,
            width=lay.rate,
            ref=bm["need_avg"],
            color=True,
        )

        title_txt = color_title(provider, title, width=lay.title)
        line = (
            f"{' ' * _INDENT}{title_txt} {used_txt}"
            f"{gap}{resets_col}"
            f"{gap}{burn_24h_txt}"
        )
        if lay.show_need:
            need_rem_txt = format_rate_cell(
                bm["need_rem"], scale=scale, unit=unit, width=lay.rate
            )
            need_rem_txt = color_need_rem_pressure(
                need_rem_txt, bm["need_rem"], bm["need_avg"]
            )
            need_avg_txt = format_rate_cell(
                bm["need_avg"], scale=scale, unit=unit, width=lay.rate
            )
            line += f"{gap}{need_rem_txt}"
        line += f"{gap}{burn_tot_txt}"
        if lay.show_need:
            line += f"{gap}{need_avg_txt}"

        if not same_tick(r.get("ts"), newest):
            stale.append(r)
            if lay.note > 0:
                note = f"stale {human_ago(r['ts'])}"
                line += f"{gap}{note:<{lay.note}}"
        elif lay.note > 0:
            line += f"{gap}{'':<{lay.note}}"
        print(line)

    credits = reset_credit_summary(samples_path_override)
    if credits:
        provs: list[str] = []
        for r in rows:
            prov = str(r.get("provider"))
            if prov not in provs:
                provs.append(prov)
        print(f"\n{' ' * _INDENT}{format_reset_credit_line(credits, provs)}")
    balance = format_credit_balance_line(samples)
    if balance:
        print(f"{' ' * _INDENT}{balance}" if credits else f"\n{' ' * _INDENT}{balance}")
    for text in account_source_lines(samples_path_override, provs if credits else None):
        print(f"{' ' * _INDENT}{_ANSI_DIM}{text}{_ANSI_RESET}")
    try:
        boost_rows = load_boosts(samples_path(samples_path_override))
    except Exception:
        boost_rows = []
    boost_line = format_boost_line(visible_boosts(boost_rows))
    if boost_line:
        print(f"{' ' * _INDENT}{boost_line}")
    if stale:
        names = ", ".join(f"{r['provider']}/{r['window']}" for r in stale)
        print(f"\n  ⚠  {len(stale)} row(s) carried over from an earlier tick: {names}")
        print(
            "     The last collection did not refresh them — treat as indicative, not current."
        )
    print()
    if advisory:
        print_corrective(corrective_advisory(rows, metrics_by_key))
    if legend:
        print_legend()
    return 0


def sample_age_seconds(newest: str | None) -> float | None:
    if not newest:
        return None
    try:
        ts = datetime.fromisoformat(newest.replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts.astimezone(timezone.utc)).total_seconds()


def should_soft_refresh(
    newest: str | None, *, min_age: float = REFRESH_MIN_AGE_SECONDS
) -> bool:
    age = sample_age_seconds(newest)
    if age is None:
        return True
    return age >= min_age


def _cmd_table(args: argparse.Namespace, path: Path) -> int:
    if args.refresh and not args.no_refresh:
        print("Fetching current quotas…", file=sys.stderr, flush=True)
        sample_now(path=path, progress=True)

    if not args.full and not args.json:
        from ai_quotas.quick_table import print_quick_table
        samples = core.without_orca_antigravity(
            core.load_samples(path, all_accounts=True, latest_only=True)
        )
        result = print_quick_table(samples, path=path, sort_by=args.sort)
        if args.legend:
            print_legend()
        return result

    rows, newest = load_latest(path)
    if not rows:
        print(
            "no samples yet — collect failed or samples path empty",
            file=sys.stderr,
        )
        return 1

    if args.json:
        display = table_rows(
            full=args.full,
            sort_by=args.sort,
            path=path,
        )
        payload = {
            "ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "newest_sample_ts": newest,
            "rows": [d.as_dict() for d in display],
            "reset_credits": reset_credit_summary(path),
            "boosts": boost_summary(path),
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    return print_live_table(
        rows,
        newest,
        full=args.full,
        sort_by=args.sort,
        legend=args.legend,
        advisory=args.advisory,
        samples_path_override=path,
    )


def _harvest_best_effort(*, max_seconds: float | None, dest: Path | None = None) -> dict:
    """Fail-open: spend harvest must never break quota sampling."""
    try:
        from ai_quotas.spend import harvest

        return harvest(dest=dest, max_seconds=max_seconds)
    except Exception as exc:
        return {"new": 0, "error": str(exc), "scanned_files": 0, "skipped_unchanged": 0}


def _cmd_grok_fix(args: argparse.Namespace) -> int:
    from ai_quotas.adapters import grok

    report = grok.diagnose_and_heal()
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        print(f"auth file: {report.get('auth_file')}")
        print(f"expires_at: {report.get('expires_at')}  expired={report.get('expired')}")
        for step in report.get("heals") or []:
            print(f"healed: {step}")
        if report.get("sample"):
            for row in report["sample"]:
                reason = f"  {row.get('reason')}" if row.get("reason") else ""
                print(f"  grok/{row.get('window')}: {row.get('status')}{reason}")
        if report.get("ok"):
            print("grok: ok")
        else:
            print(f"grok: still broken  {report.get('reason') or ''}".rstrip())
            print(f"tip: {report.get('heal_tip')}")
    return 0 if report.get("ok") else 1


def _cmd_login(args: argparse.Namespace) -> int:
    from ai_quotas import login

    return login.run(args.provider, args.name, move=args.move_to, default=args.default)


def _cmd_logins(args: argparse.Namespace) -> int:
    from ai_quotas import owned

    logins, skipped = owned.discover()
    infos = [owned.status(login) for login in logins]
    if args.json:
        print(json.dumps({"logins_dir": str(owned.root_dir()), "logins": infos,
                          "skipped": [{"path": str(p), "why": why} for p, why in skipped]},
                         indent=2, ensure_ascii=False))
        return 0
    print(f"owned logins in {owned.root_dir()}")
    if not infos:
        print("  (none) — make one: ai-quotas login claude --name work")
    for info in infos:
        line = f"  {info['login']:<22} {info['state']:<14} {info.get('account') or '—'}"
        if info.get("last_ok_at"):
            line += f"  last ok {info['last_ok_at']}"
        print(line)
        if info["state"] == "needs-relogin":
            why = f"{info.get('reason')}. " if info.get("reason") else ""
            print(f"      {why}fix: {info['relogin']}")
        elif info.get("reason"):
            print(f"      {info['reason']}")
    for path, why in skipped:
        print(f"  skipped {path.name}: {why}")
    return 0


def _cmd_sampler(args: argparse.Namespace, path: Path) -> int:
    from ai_quotas import config, owned, sampler

    database = path if args.to == "db" or args.database_given else None
    if args.all:
        if not args.once:
            print("--all runs each owned login once; loop one login per process instead", file=sys.stderr)
            return 2
        logins, _ = owned.discover()
        if not logins:
            print(f"no owned logins in {owned.root_dir()}", file=sys.stderr)
            return 1
        worst = 0
        for login in logins:
            worst = max(worst, sampler.run(login.id, once=True, mode=args.to, database=database))
        return worst
    if not args.login:
        print("name a login: --login claude-work (see: ai-quotas logins)", file=sys.stderr)
        return 2
    every = config.parse_duration(args.every) if args.every else None
    if args.every and every is None:
        print(f"--every: use 30m, 1h, 900 (seconds); got {args.every!r}", file=sys.stderr)
        return 2
    return sampler.run(args.login, once=args.once, every=every, mode=args.to, database=database)


def _cmd_ingest(args: argparse.Namespace, path: Path) -> int:
    from ai_quotas import config, spool

    sources = [config.IngestSource(Path(p).expanduser()) for p in args.path] if args.path else None
    report = spool.ingest(path, sources, do_pull=not args.no_pull)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        if not report["sources"]:
            print("no ingest sources (set [[ingest]] in the config or pass --path)")
        for src in report["sources"]:
            pulled = f" (pull {src['pull']})" if src["pull"] != "skip" else ""
            print(f"ingest {src['path']}{pulled}: +{src['imported']} rows from {src['files']} file(s)")
        for err in report["errors"]:
            print(f"  error: {err}", file=sys.stderr)
    return 1 if report["errors"] else 0


def _window_tokens_by_provider(path: Path) -> dict[str, float]:
    """Best-effort spend calibration. Missing plot extra → empty."""
    out: dict[str, float] = {}
    try:
        from ai_quotas.plots.prep import PRIMARY_SERIES, prepare, tokens_per_percent
        from ai_quotas.storage import load_spend
    except Exception:
        return out
    try:
        df, resets, _cutoff = prepare(path)
        spend_rows = load_spend(path)
    except Exception:
        return out
    # Catalog vendor key stays "Gemini". Display titles say Antigravity.
    vendor_provider = {"Claude": "claude", "Codex": "codex", "Grok": "grok", "Gemini": "agy"}
    for vendor, provider in vendor_provider.items():
        tpp = tokens_per_percent(df, resets, spend_rows, vendor, PRIMARY_SERIES.get(vendor))
        if tpp:
            out[provider] = float(tpp) * 100.0
    return out


def _cmd_subscription_detect(args: argparse.Namespace, path: Path) -> int:
    from ai_quotas.subscriptions import detect_versions, pick_detection, configure

    try:
        samples = core.load_samples(path)
    except OSError as exc:
        print(f"cannot read samples ({path}): {exc}", file=sys.stderr)
        samples = []
    latest_plan: dict[str, str | None] = {}
    for row in samples:
        if row.get("status") != "ok":
            continue
        provider = row.get("provider")
        if isinstance(provider, str):
            latest_plan[provider] = row.get("plan")
    if args.provider:
        providers = [args.provider]
        if args.plan is not None:
            latest_plan[args.provider] = args.plan
    else:
        providers = sorted(latest_plan)
    window_tokens = _window_tokens_by_provider(path)
    payload = []
    for provider in providers:
        plan = latest_plan.get(provider)
        versions = detect_versions(provider, plan, window_tokens=window_tokens.get(provider))
        picked = pick_detection(versions)
        payload.append({"provider": provider, "plan": plan, "versions": versions, "picked": picked})
        if args.apply and picked and picked.get("monthly_usd") is not None:
            hours = 168.0
            regular = 720.0 / hours
            saved = configure(
                provider,
                str(picked.get("plan") or plan or ""),
                float(picked["monthly_usd"]),
                regular,
                0.0,
            )
            payload[-1]["saved"] = str(saved)
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
        return 0
    for item in payload:
        print(f"{item['provider']}  reported plan={item['plan']!r}")
        for version in item["versions"]:
            usd = version.get("monthly_usd")
            usd_s = f"${usd:g}/mo" if usd is not None else "unpriced"
            mark = "confident" if version.get("confident") else "weak"
            extra = ""
            if version.get("window_tokens"):
                extra = f"  window≈{version['window_tokens']:.0f} tok"
            elif version.get("multiplier"):
                extra = f"  {version['multiplier']}x"
            print(f"  [{version['id']}] {mark} {usd_s}  {version.get('label') or ''}{extra}")
            print(f"      {version.get('note')}")
        picked = item.get("picked")
        if picked:
            print(f"  pick: {picked.get('label')} ${picked.get('monthly_usd'):g}/mo via {picked['id']}")
        else:
            print("  pick: none (set manually: ai-quotas subscription --provider …)")
        if item.get("saved"):
            print(f"  saved {item['saved']}")
    return 0


def _cmd_sample(args: argparse.Namespace, path: Path) -> int:
    from ai_quotas import config

    providers = tuple(args.provider) if args.provider else None
    sampler_node = config.role() == "sampler"
    if sampler_node:
        args.no_alert = True  # only a hub alerts; two nodes must not double-send
    rows, credits, boosts = sample_now_split(
        path=path, append=not args.no_append, providers=providers, progress=True
    )
    if sampler_node and not args.no_append:
        from ai_quotas.sampler import spool_borrowed

        sent = spool_borrowed(rows, credits, boosts)
        for step in ("spool", "push"):
            if sent[step].startswith("error"):
                print(f"  {step} {sent[step]}", file=sys.stderr)
    owned_results: list[dict[str, Any]] = []
    if not args.no_append and not getattr(args, "no_owned", False):
        from ai_quotas import sampler
        from ai_quotas.storage import is_database

        if sampler_node or is_database(path):
            owned_results = sampler.tick_all(
                providers=providers,
                database=path if is_database(path) else None,
            )
    if not args.no_append and not getattr(args, "no_ingest", False) and not sampler_node:
        from ai_quotas import spool
        from ai_quotas.storage import is_database

        if config.ingest_sources() and is_database(path):
            got = spool.ingest(path)
            if not args.json:
                print(f"  ingest +{got['imported']} rows from {got['files']} spool file(s)")
            for err in got["errors"]:
                print(f"  ingest error: {err}", file=sys.stderr)
    spend_info = _harvest_best_effort(max_seconds=20.0)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        print(f"sampled {len(rows)} row(s) → {path}")
        for r in rows:
            status = r.get("status")
            pct = r.get("used_percent")
            pct_s = f"{float(pct):.0f}%" if pct is not None else "—"
            extra = ""
            if status not in ("ok", None) and r.get("reason"):
                extra = f"  {r.get('reason')}"
            src = source_text({"account": r.get("account"), "device": r.get("device")})
            src = f"  [{src}]" if src else ""
            print(f"  {r.get('provider')}/{r.get('window')}: {status} {pct_s}{src}{extra}")
        if owned_results:
            from ai_quotas.sampler import format_tick

            for res in owned_results:
                print(f"  owned {format_tick(res)}")
        if spend_info.get("error"):
            print(f"  spend harvest skipped: {spend_info['error']}")
        else:
            extra = " (partial)" if spend_info.get("timed_out") else ""
            print(
                f"  spend +{spend_info.get('new', 0)} turns"
                f" scanned {spend_info.get('scanned_files', 0)}"
                f"{extra} → {spend_path()}"
            )
    if (not sampler_node and not args.no_append and providers is None
            and path == samples_path() and path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}):
        from ai_quotas.api_credits_sync import sync_due

        sync_due()
        if config.section("claude_reset_profiles"):
            from ai_quotas.claude_reset_worker import check_due

            check_due(path)
    if sampler_node:
        from ai_quotas.notify import ping_role

        hc = ping_role("sample")  # the dead-man switch still runs without alerts
        if hc and hc != "skip":
            print(f"  healthchecks sample {hc}", file=sys.stderr)
    elif not getattr(args, "no_alert", False):
        from ai_quotas.alerts import run_after_sample
        from ai_quotas.notify import alerts_enabled

        # AI_QUOTAS_ALERTS=off: this node samples and pings but another sends.
        extra = run_after_sample(path=path, send=alerts_enabled())
        alerts = extra.get("alerts") or {}
        n_new = alerts.get("new") if isinstance(alerts, dict) else None
        delivery = alerts.get("delivery") if isinstance(alerts, dict) else None
        if n_new:
            print(f"  alerts {n_new} new ({delivery})", file=sys.stderr)
            msg = alerts.get("message") or ""
            if msg and delivery in ("sent", "dry-run", "not-sent", "skip"):
                print(msg.rstrip(), file=sys.stderr)
        hc = extra.get("healthchecks")
        if hc and hc != "skip":
            print(f"  healthchecks sample {hc}", file=sys.stderr)
    return 0


def _cmd_alert(args: argparse.Namespace, path: Path) -> int:
    from ai_quotas.alerts import run_alerts

    if getattr(args, "morning", False):
        from ai_quotas.morning import run_morning

        # A preview never marks today's scheduled report as sent.
        report = run_morning(path=path, force=True, record=False,
                             send=not (args.dry_run or args.no_send))
        print(f"morning delivery={report['delivery']} events_delivery={report.get('events_delivery')} "
              f"photos={len(report.get('photos') or [])} alerts={report.get('alerts')}")
        print(report.get("caption") or "")
        if report.get("alerts") and report.get("events_fallback"):
            print()
            print("bundled events report:")
            print(report["events_fallback"])
        if args.png_dir:
            out = Path(args.png_dir).expanduser()
            out.mkdir(parents=True, exist_ok=True)
            for index, png in enumerate(report.get("photos") or []):
                (out / f"morning-{index}.png").write_bytes(png)
        return 2 if str(report.get("delivery", "")).startswith("error") else 0

    report = run_alerts(
        path=path,
        send=not args.no_send,
        dry_run=args.dry_run,
        include_reset_soon=args.reset_soon,
    )
    if args.json:
        dump = dict(report)
        dump.pop("items", None)
        dump["items"] = [
            {k: v for k, v in it.items() if k != "pace"} for it in report.get("items") or []
        ]
        print(json.dumps(dump, indent=2, ensure_ascii=False, default=str))
    else:
        print(
            f"alerts firing={report['firing']} new={report['new']} "
            f"delivery={report['delivery']} urgent={report.get('urgent', 'skip')}"
        )
        if report.get("messages"):
            print("queued for next-day report:")
            for text in report["messages"]:
                print(text)
                print()
        if report.get("urgent_message"):
            print("urgent (petrlavrovurgent / calm-notifications / notch banner):")
            print(report["urgent_message"])
        if args.png_dir and args.dry_run:
            from ai_quotas import core
            from ai_quotas.alert_plot import plot_png
            from ai_quotas.alert_text import local_tz

            out = Path(args.png_dir).expanduser()
            out.mkdir(parents=True, exist_ok=True)
            rows = core.load_samples(path, all_accounts=True)
            for index, item in enumerate(report.get("items") or []):
                png = plot_png(rows, str(item.get("provider")), item.get("account"),
                               now=datetime.now(timezone.utc), tz=local_tz())
                if png:
                    (out / f"alert-{index}-{item.get('provider')}.png").write_bytes(png)
    if report.get("delivery", "").startswith("error"):
        return 2
    return 0


def _cmd_spend(args: argparse.Namespace, path: Path) -> int:
    dest = spend_path(getattr(args, "spend", None))
    info: dict = {"new": 0, "scanned_files": 0, "skipped_unchanged": 0, "elapsed_s": 0}
    if not args.no_harvest:
        from ai_quotas.spend import harvest

        info = harvest(dest=dest, max_seconds=args.max_seconds)
    if getattr(args, "agentic_step", False):
        return _cmd_spend_agentic(args, dest, info)
    from ai_quotas.spend import load_spend, print_spend, session_rollups, summarize

    rows = load_spend(dest)
    summary = summarize(rows)
    sessions = session_rollups(rows) if args.sessions else None
    if args.json:
        payload = {
            "harvest": {k: v for k, v in info.items() if k != "rows"},
            "summary": summary,
            "file": str(dest),
        }
        if sessions is not None:
            payload["sessions"] = sessions[: args.session_limit]
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    print_spend(
        summary,
        dest=dest,
        harvest_info=info,
        sessions=sessions,
        session_limit=args.session_limit,
    )
    return 0


def _cmd_spend_agentic(
    args: argparse.Namespace, dest: Path, info: dict
) -> int:
    from ai_quotas.agentic_step import print_agentic_step, report_agentic_step

    jobs = getattr(args, "jobs", None)
    try:
        summary = report_agentic_step(
            jobs_path=jobs,
            spend=dest,
            caller=getattr(args, "caller", None),
            task_slug=getattr(args, "task_slug", None),
            since=getattr(args, "since", None),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        payload = {
            "harvest": {k: v for k, v in info.items() if k != "rows"},
            **summary,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    if not args.no_harvest and info and not info.get("error"):
        extra = ""
        if info.get("timed_out"):
            extra = "  (partial harvest)"
        print(
            f"  harvested +{info.get('new', 0)} turns"
            f"  scanned {info.get('scanned_files', 0)}"
            f"  {info.get('elapsed_s', 0)}s{extra}"
        )
    print_agentic_step(summary)
    return 0


def _cmd_agentic_step_check(args: argparse.Namespace, path: Path) -> int:
    from ai_quotas.agentic_step import (
        DEFAULT_SINCE,
        DEFAULT_THRESHOLD_TOKENS,
        DEFAULT_THRESHOLD_USD,
        evaluate_check,
        report_agentic_step,
    )

    dest = spend_path(getattr(args, "spend", None))
    since = getattr(args, "since", None) or DEFAULT_SINCE
    try:
        summary = report_agentic_step(
            jobs_path=getattr(args, "jobs", None),
            spend=dest,
            caller=getattr(args, "caller", None),
            task_slug=getattr(args, "task_slug", None),
            since=since,
        )
    except ValueError as exc:
        print(
            json.dumps({"error": str(exc), "verdict": "error"}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    verdict = evaluate_check(
        summary,
        threshold_tokens=getattr(args, "threshold_tokens", DEFAULT_THRESHOLD_TOKENS),
        threshold_usd=getattr(args, "threshold_usd", DEFAULT_THRESHOLD_USD),
    )
    print(json.dumps(verdict, indent=2, ensure_ascii=False))
    return 1 if verdict.get("verdict") == "substantial" else 0


def _evaluate_every_account(path: Path) -> dict[str, Any]:
    """Verdicts for every login with its banked resets (Petr, 29 Nov 2026:
    "MAKE SURE IT LOOKS AT ALL ACCOUNTS NOT JUST ONE" · "TAKE THE RESETS INTO ACCOUNT")."""
    from ai_quotas import advice

    samples = core.load_samples(path, all_accounts=True)
    try:
        credit_rows = load_reset_credits(samples_path(path))
    except Exception:  # noqa: BLE001 — no credit store: judge without resets
        credit_rows = []
    return core.evaluate_accounts(samples, credit_rows, labels=advice.labels())


def _cmd_verdicts(args: argparse.Namespace, path: Path) -> int:
    if not args.no_refresh and (args.refresh or should_soft_refresh(load_latest(path)[1])):
        if not args.no_sample:
            sample_now(path=path)
    result = _evaluate_every_account(path)
    if args.pretty:
        core.print_pretty_accounts(result)
    else:
        print(json.dumps(result, indent=2 if args.json else None, ensure_ascii=False))
    return core.exit_code(result)


def _cmd_pick(args: argparse.Namespace, path: Path) -> int:
    if not args.no_refresh and (args.refresh or should_soft_refresh(load_latest(path)[1])):
        if not args.no_sample:
            sample_now(path=path)
    result = _evaluate_every_account(path)
    from ai_quotas.tiers import candidates_for

    tier = getattr(args, "tier", None) or None
    raw_candidates = getattr(args, "candidates", None)
    if tier and not raw_candidates:
        role = getattr(args, "role", None) or None
        candidates = candidates_for(tier, role=role)
    else:
        candidates = tuple(
            c.strip() for c in str(raw_candidates or "grok,claude,codex").split(",") if c.strip()
        ) or core.DEFAULT_PICK_CANDIDATES
    explicit = tuple(
        c.strip() for c in str(getattr(args, "explicit", None) or "").split(",") if c.strip()
    )
    only = str(getattr(args, "account", None) or "").strip().lower()
    if only and result.get("accounts") is not None:
        # A caller that launches on one login must be judged on that login alone.
        result = dict(result)
        result["accounts"] = [
            b for b in result["accounts"]
            if (only == "primary" and b.get("primary"))
            or only in {str(b.get("label") or "").lower(), str(b.get("account") or "").lower()}
        ]
    picked = core.pick_harness(
        result, candidates=candidates, prefer=args.prefer or None, explicit=explicit or None,
    )
    if only:
        picked["account_filter"] = only
    if tier:
        picked["tier"] = tier
    print(json.dumps(picked, indent=2, ensure_ascii=False))
    return 0 if picked.get("harness") else 2


def _cmd_advice(args: argparse.Namespace, path: Path) -> int:
    """Which models need more usage. Reads stored readings; never samples."""
    from datetime import timedelta
    import time

    from ai_quotas import advice, advice_pools
    from ai_quotas.ui_log import log_ui_event

    t0 = time.perf_counter()
    now = datetime.now(timezone.utc)
    samples = core.load_samples(
        path,
        all_accounts=True,
        since=now - timedelta(days=30),
        windows=advice_pools.ADVICE_WINDOWS,
    )
    report = advice.build(samples, load_reset_credits(path), now=now)
    reason = None
    if args.gate:
        reason = advice.gate(report, now=now)
        if reason is None:
            ms = round((time.perf_counter() - t0) * 1000)
            log_ui_event("advice_gate", "skip", f"not due · {ms}ms")
            return 3  # not due at this launch: print nothing
    if args.json:
        print(json.dumps({**report, "reason": reason}, indent=2, ensure_ascii=False, default=str))
        return 0
    color = args.color == "always" or (args.color == "auto" and sys.stdout.isatty()
                                       and not os.getenv("NO_COLOR"))
    if args.gate:
        # The AI-launch pause: the Weekly availability squares, then the advice in a line each.
        from ai_quotas import availability
        from ai_quotas.advice_render import brief
        from ai_quotas.availability_term import render as squares

        accounts, written = availability.load()
        block = squares(accounts, written=written, color=color)
        if block:
            when = f"{now.astimezone():%a %-d %b %H:%M}" + (f" · {reason}" if reason else "")
            dim = ("\033[2m", "\033[0m") if color else ("", "")
            print(f"\n  {dim[0]}{when}{dim[1]}\n" + block + "\n\n" + brief(report, color=color))
            ms = round((time.perf_counter() - t0) * 1000)
            log_ui_event("advice_gate", "shown", f"{reason or 'due'} · {len(accounts)} accounts · {ms}ms")
            return 0
    text = advice.render(report, reason=reason, color=color)
    has_squares = False
    if sys.stdout.isatty():  # Petr, 8 Dec 2026: the squares lead the advice too; agents' pipes stay text
        from ai_quotas.availability_term import current

        squares = current(color=color)
        has_squares = bool(squares)
        text = f"{squares}\n\n{text}" if squares else text
    print("\n" + text)
    ms = round((time.perf_counter() - t0) * 1000)
    log_ui_event("advice_render", "tty" if sys.stdout.isatty() else "pipe",
                 f"squares={int(has_squares)} more={len(report.get('more') or [])} less={len(report.get('less') or [])} · {ms}ms")
    return 0


def _cmd_availability(args: argparse.Namespace, path: Path) -> int:
    """Weekly availability squares (the dashboard's first panel) in the terminal, or as a PNG."""
    from ai_quotas import availability
    from ai_quotas.ui_log import log_ui_event

    accounts, written = availability.load()
    if not accounts:
        msg = "no fresh dashboard data (panels.json): run `ai-quotas sample` or `make deploy`"
        print(msg, file=sys.stderr)
        log_ui_event("availability_error", "panels.json", msg, ok=False)
        return 2
    if args.png:
        from ai_quotas.availability_png import availability_png

        png = availability_png(accounts, written=written)
        if not png:
            msg = "PNG needs Pillow: `uv sync` (dependency group `report`)"
            print(msg, file=sys.stderr)
            log_ui_event("availability_error", "png", msg, ok=False)
            return 2
        Path(args.png).write_bytes(png)
        print(args.png)
        log_ui_event("availability_render", "png", f"{len(accounts)} accounts · {len(png)}B -> {args.png}")
        return 0
    from ai_quotas.availability_term import render

    color = args.color == "always" or (args.color == "auto" and sys.stdout.isatty() and not os.getenv("NO_COLOR"))
    print("\n" + render(accounts, written=written, color=color))
    log_ui_event("availability_render", "term", f"{len(accounts)} accounts · color={int(color)}")
    return 0


def _cmd_burn(args: argparse.Namespace, path: Path) -> int:
    """Propose burn rows. Ignores refresh: this command never samples or launches."""
    from ai_quotas.burn import format_log, run_dry

    visions = Path(args.visions) if getattr(args, "visions", None) else None
    report = run_dry(path, visions_path=visions)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_log(report))
    return 0


def _cmd_history(args: argparse.Namespace, path: Path) -> int:
    samples = core.load_samples(path)
    history = core.history_from_samples(samples)
    history["ts"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    if args.json:
        print(json.dumps(history, indent=2, ensure_ascii=False))
    else:
        core.print_history(history)
    return 0


def _cmd_legend(_args: argparse.Namespace, _path: Path) -> int:
    print_legend()
    return 0


def _cmd_migrate_storage(args: argparse.Namespace) -> int:
    from ai_quotas.storage import (
        ensure_database,
        import_cursor,
        import_jsonl,
        integrity_check,
        row_counts,
        schema_version,
    )

    database = database_path(args.target_database or args.database)
    ensure_database(database)
    reports: list[dict[str, Any]] = []
    if args.samples_jsonl:
        reports.append(import_jsonl(database, args.samples_jsonl, kind="samples"))
    if args.spend_jsonl:
        reports.append(import_jsonl(database, args.spend_jsonl, kind="spend"))
    if args.cursor_json:
        reports.append(import_cursor(database, args.cursor_json))
    payload = {
        "database": str(database),
        "schema_version": schema_version(database),
        "integrity_check": integrity_check(database),
        "counts": row_counts(database),
        "imports": reports,
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    rejected = sum(int(report.get("rejected") or 0) for report in reports)
    return 1 if rejected or payload["integrity_check"] != "ok" else 0



def _cmd_plot(args: argparse.Namespace, path: Path) -> int:
    """Generate plot dashboards under plots_dir (or --out)."""
    try:
        from ai_quotas.plots.generate import generate_plots
        from ai_quotas.plots.prep import format_money_report, load_credit_events, prepare
    except ImportError as e:
        print(
            "plot extras missing — install with: uv sync --extra plot\n"
            f"  ({e})",
            file=sys.stderr,
        )
        return 2

    # Use root --samples / env / default via `path` from main() — do not
    # redeclare --samples on this subparser (it clobbers the root flag).
    engines: tuple[str, ...]
    if args.engine == "all":
        engines = ("plotly", "uplot")
    else:
        engines = (args.engine,)

    out = Path(args.out).expanduser() if args.out else None
    try:
        result = generate_plots(samples=path, out_dir=out, engines=engines)
    except FileNotFoundError as e:
        print(f"no samples: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"plot failed: {e}", file=sys.stderr)
        return 1

    print(f"INDEX {result['index']}")
    print(f"OUT   {result['out_dir']}")
    print(f"rows={result['n_rows']} resets={result['n_resets']}")
    if args.money:
        _, resets, _ = prepare(path)
        credits = load_credit_events(path, resets=resets)
        print()
        print(format_money_report(resets, credits))

    if args.open:
        index = result["index"]
        opener = shutil.which("open") or shutil.which("xdg-open")
        if opener:
            import subprocess

            subprocess.run([opener, str(index)], check=False)
        else:
            print(f"(no open/xdg-open — open manually: {index})", file=sys.stderr)
    return 0


def _cmd_squares(args: argparse.Namespace, path: Path) -> int:
    """Filled-squares visualization of remaining quota (terminal or web)."""
    color = True if args.color == "always" else False if args.color == "never" else None
    if args.json:
        from ai_quotas.squares import load_squares_payload

        print(json.dumps(load_squares_payload(path, include_all=args.all), indent=2))
        return 0
    if args.web:
        from ai_quotas.squares_web import run_squares_web

        return run_squares_web(
            path,
            port=args.port,
            include_all=args.all,
            open_browser=not args.no_open,
            color=color,
        )
    from ai_quotas.squares_term import run_squares_terminal

    return run_squares_terminal(
        path,
        include_all=args.all,
        color=color,
        watch=args.watch,
    )


def _cmd_dash(args: argparse.Namespace, path: Path) -> int:
    """Generate dashboards and serve them locally until Ctrl-C."""
    import importlib.util

    if importlib.util.find_spec("pandas") is None:
        print(
            "plot extras missing — install with: uv sync --extra plot\n"
            "  (No module named 'pandas')",
            file=sys.stderr,
        )
        return 2
    from ai_quotas.plots.dash import run_dash

    # Use root --samples / env / default via `path` from main() — do not
    # redeclare --samples on this subparser (it clobbers the root flag).
    if args.engine == "all":
        engines: tuple[str, ...] = ("plotly", "uplot")
    else:
        engines = (args.engine,)

    out = Path(args.out).expanduser() if args.out else None
    after = (args.after_regen or os.environ.get(ENV_AFTER_REGEN, "")).strip() or None
    return run_dash(
        samples=path,
        out_dir=out,
        port=args.port,
        interval=args.interval,
        engines=engines,
        open_browser=args.open,
        after_regen=after,
        idle_interval=getattr(args, "idle_interval", None),
        viewer_ttl=getattr(args, "viewer_ttl", None),
    )


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _tui_available() -> bool:
    import importlib.util

    if _env_truthy("AI_QUOTAS_PLAIN") or _env_truthy("NO_TUI"):
        return False
    return sys.stdin.isatty() and sys.stdout.isatty() and importlib.util.find_spec("textual") is not None


def _wants_direct_table(args: argparse.Namespace) -> bool:
    return any(
        (
            getattr(args, "plain", False),
            args.refresh,
            args.no_refresh,
            args.json,
            args.full,
            args.legend,
            args.history,
            args.sort != "period",
            not args.advisory,
        )
    )


def _cmd_help(ap: argparse.ArgumentParser, args: argparse.Namespace, path: Path) -> int:
    if not getattr(args, "plain", False) and _tui_available():
        from ai_quotas.tui import run_tui

        return run_tui(path=path, initial_id="table", parser=ap)
    from ai_quotas.help_catalog import format_grouped_help

    use_color = sys.stdout.isatty() and not os.getenv("NO_COLOR")
    print(format_grouped_help(ap, color=use_color))
    return 0


def _cmd_tui(ap: argparse.ArgumentParser, args: argparse.Namespace, path: Path) -> int:
    if _tui_available():
        from ai_quotas.tui import run_tui

        return run_tui(path=path, initial_id=args.item, parser=ap)
    from ai_quotas.help_catalog import format_grouped_help

    print(
        "ai-quotas tui requires a TTY with textual installed (uv sync --extra tui); showing grouped help.",
        file=sys.stderr,
    )
    print(format_grouped_help(ap, color=sys.stdout.isatty() and not os.getenv("NO_COLOR")))
    return 0


def _cmd_morning(args: argparse.Namespace, path: Path) -> int:
    import re
    from datetime import timedelta

    from ai_quotas import morning
    from ai_quotas.help_previews import format_morning_text

    if args.send:
        report = morning.run_morning(path=path, force=True)
        payload = {**report, "photos": len(report.get("photos") or [])}
        print(json.dumps(payload, indent=2, default=str))
        return 0
    want_photos = bool(args.png_dir)
    report = morning.build(
        path=path,
        include_photos=want_photos,
        since=datetime.now(timezone.utc) - timedelta(days=30),
    )
    if args.png_dir:
        out_dir = Path(args.png_dir).expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)
        names = list(report.get("panels") or [])
        for idx, blob in enumerate(report.get("photos") or []):
            stem = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(names[idx])) if idx < len(names) else f"panel-{idx:02d}"
            (out_dir / f"{idx:02d}-{stem.strip('-') or 'chart'}.png").write_bytes(blob)
    if args.json:
        payload = {**report, "photos": len(report.get("photos") or [])}
        print(json.dumps(payload, indent=2, default=str))
        return 0
    use_color = sys.stdout.isatty() and not os.getenv("NO_COLOR")
    print(format_morning_text(report, color=use_color))
    return 0


def _cmd_weekly_summary(args: argparse.Namespace, path: Path) -> int:
    from ai_quotas import weekly_sanity

    report = weekly_sanity.run_weekly_sanity(
        path=path,
        send=bool(args.send),
        force=bool(args.force or not args.send),
        refresh=not bool(args.no_regen),
        record=not bool(args.no_record),
    )
    if args.json:
        print(json.dumps(report, indent=2, default=str))
        return 0
    s = report.get("summary") or {}
    print(f"Weekly AI Subscriptions ({report.get('week')}) · delivery={report.get('delivery')} · digest={report.get('digest', 'skip')}")
    if s:
        print(
            f"  Run-rate: ${s.get('monthly_run_rate_usd', 0):,.0f}/mo ({s.get('active_paid_count', 0)} active)"
            f" · 7d API-eq: ${s.get('api_equiv_7d_usd', 0):,.0f} ({s.get('blended_yield_7d') or '—'}x)"
            f" · outliers filtered: {s.get('outliers_filtered_count', 0)}"
        )
    for d in report.get("discrepancies") or []:
        if d.get("severity") == "warn":
            print(f"  [!] {d.get('title')} -> {d.get('proposed_action')}")
    return 0


def _cmd_money(args: argparse.Namespace, path: Path) -> int:
    from datetime import timedelta

    if args.json:
        from ai_quotas import morning_money, spend, stacked_plot, storage
        from ai_quotas.alert_text import local_tz

        now = datetime.now(timezone.utc)
        doc = stacked_plot.load_panels(now=now)
        spend_arg = path if path.exists() and storage.is_database(path) else None
        sec = morning_money.money_section(
            doc, spend_rows=spend.load_spend(spend_arg), now=now, tz=local_tz(), since=now - timedelta(days=30),
        )
        print(json.dumps(sec, indent=2))
        return 0
    from ai_quotas.help_previews import format_money_text

    use_color = sys.stdout.isatty() and not os.getenv("NO_COLOR")
    body, _ = format_money_text(path=path, color=use_color)
    print(body)
    return 0


def build_parser() -> argparse.ArgumentParser:
    epilog = (
        "column legend (also: ai-quotas legend):\n"
        + "\n".join(f"  {line}" for line in LEGEND_LINES)
        + "\n\nlive viewer: ai-quotas dash --open"
        "  (generate + local 127.0.0.1 server + regen on database changes)\n"
    )
    ap = argparse.ArgumentParser(
        prog="ai-quotas",
        description=__doc__,
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,
    )
    ap.add_argument(
        "-h",
        "--help",
        action="store_true",
        dest="show_help",
        help="show this help message and exit",
    )
    ap.add_argument(
        "--plain",
        "--no-tui",
        action="store_true",
        dest="plain",
        help="plain text output; do not launch interactive TUI",
    )
    store_group = ap.add_mutually_exclusive_group()
    store_group.add_argument(
        "--database",
        type=str,
        default=None,
        help="SQLite path (default: ~/.local/share/ai-quotas/ai-quotas.sqlite3)",
    )
    store_group.add_argument(
        "--samples",
        type=str,
        default=None,
        help="legacy JSONL source/target (fixtures and migration compatibility)",
    )

    sub = ap.add_subparsers(dest="command")

    # Default table flags also available on root for back-compat
    refresh_g = ap.add_mutually_exclusive_group()
    refresh_g.add_argument(
        "--refresh",
        "-r",
        action="store_true",
        help="fetch current quotas before displaying (default: immediate saved readings)",
    )
    refresh_g.add_argument(
        "--no-refresh",
        action="store_true",
        help="never collect; use cached samples only",
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="machine-readable display model (metrics + burn pairs + color enums)",
    )
    ap.add_argument(
        "--full",
        action="store_true",
        help="detailed burn rates, every provider window and source notes",
    )
    ap.add_argument(
        "--sort",
        choices=("period", "vendor"),
        default="period",
        help="row order: period (default) or vendor",
    )
    ap.add_argument(
        "--legend",
        action="store_true",
        help="print column/color legend after the table",
    )
    ap.add_argument(
        "--advisory",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="2–3 use-more/use-less lines in the detailed --full view (default: on)",
    )
    ap.add_argument(
        "--history",
        action="store_true",
        help="peak used%% per reset period (shorthand for: ai-quotas history)",
    )

    p_sample = sub.add_parser("sample", help="run adapters and append samples")
    p_sample.add_argument(
        "--no-append",
        action="store_true",
        help="probe only; do not write the database",
    )
    p_sample.add_argument(
        "--provider",
        action="append",
        default=None,
        help="probe only this provider (repeatable). Example: --provider claude",
    )
    p_sample.add_argument("--json", action="store_true")
    p_sample.add_argument(
        "--no-alert",
        action="store_true",
        help="skip remaining/burn Telegram alerts and sample Healthchecks ping",
    )
    p_sample.add_argument(
        "--no-ingest",
        action="store_true",
        help="hub: skip importing configured sampler spools before alerts",
    )
    p_sample.add_argument(
        "--no-owned",
        action="store_true",
        help="skip sampling owned logins (~/.config/ai-quotas/logins/)",
    )

    p_alert = sub.add_parser(
        "alert",
        help="Telegram low-reserve burn alerts (300%% WARN / 500%% STOP; deduped until reset)",
    )
    p_alert.add_argument("--json", action="store_true")
    p_alert.add_argument(
        "--reset-soon",
        action="store_true",
        help="also warn when spare quota will wipe at reset: >50%% left within 48h, >25%% left within 24h (off on this command; on after sample)",
    )
    p_alert.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be sent; do not persist or deliver",
    )
    p_alert.add_argument(
        "--no-send",
        action="store_true",
        help="compute + print, do not call Telegram",
    )
    p_alert.add_argument(
        "--morning",
        action="store_true",
        help="the morning report now (plots + alerts since yesterday), even if already sent today",
    )
    p_alert.add_argument(
        "--png-dir",
        default=None,
        help="with --dry-run: write each message's plot PNG here",
    )

    p_verdicts = sub.add_parser("verdicts", help="STOP/WARN/OK JSON (collector dialect)")
    p_verdicts.add_argument("--json", action="store_true", default=True)
    p_verdicts.add_argument("--pretty", action="store_true")
    p_verdicts.add_argument("--no-sample", action="store_true")
    p_verdicts.add_argument("--refresh", "-r", action="store_true")
    p_verdicts.add_argument("--no-refresh", action="store_true")

    p_pick = sub.add_parser(
        "pick",
        help="pick a spawn harness that is not STOP/WARN (default grok,claude,codex)",
    )
    p_pick.add_argument(
        "--candidates",
        default=None,
        help="comma list; default grok,claude,codex. Also muse, agy, gemini-flash, gemini-argon",
    )
    p_pick.add_argument(
        "--tier",
        choices=("smart", "cheap", "middle"),
        default=None,
        help="use Petr's tier map instead of the default three (ignored when --candidates is set)",
    )
    p_pick.add_argument(
        "--role",
        choices=("build", "plan", "context", "either"),
        default=None,
        help="with --tier smart, role=plan selects Fable (Fable never builds)",
    )
    p_pick.add_argument(
        "--prefer",
        default="",
        help="use this harness when it is still OK; otherwise the lowest-used OK",
    )
    p_pick.add_argument(
        "--explicit",
        default=None,
        help="comma list Petr named: returned unless really over (100%% used with no reset "
             "banked, or an individual cap); the pace verdict stays on the row as a note",
    )
    p_pick.add_argument(
        "--account",
        default=None,
        help="judge one login only: its label (work, shared, main), its email, or 'primary'; "
             "for a caller that cannot launch on another login",
    )
    p_pick.add_argument("--json", action="store_true", default=True, help="always JSON (accepted for symmetry)")
    p_pick.add_argument("--no-sample", action="store_true")
    p_pick.add_argument("--refresh", "-r", action="store_true")
    p_pick.add_argument("--no-refresh", action="store_true")

    p_advice = sub.add_parser(
        "advice",
        help="which models need more usage: every account, pool and banked reset (stored readings)",
    )
    p_advice.add_argument("--json", action="store_true")
    p_advice.add_argument("--color", choices=("auto", "always", "never"), default="auto",
                          help="auto: colour on a terminal (NO_COLOR switches it off)")
    p_advice.add_argument(
        "--gate",
        action="store_true",
        help="AI-launch gate: print only on the first launch of the day, after a 6h pause, "
             "or after a reset; exit 3 when not due",
    )

    p_burn = sub.add_parser(
        "burn",
        help="propose agent_run rows from spare quota; dry-run only, never launches",
    )
    p_burn.add_argument(
        "--dry-run",
        action="store_true",
        help="the only mode; accepted so the command line matches the night report",
    )
    p_burn.add_argument("--json", action="store_true")
    p_burn.add_argument(
        "--visions",
        default=None,
        help="visions JSON (default: the 13 Oct visions board). state=code rows are the partial queue",
    )
    p_burn.add_argument(
        "--no-sample",
        action="store_true",
        help="accepted; burn never samples",
    )

    p_history = sub.add_parser("history", help="peak used%% per reset period")
    p_history.add_argument("--json", action="store_true")

    sub.add_parser("legend", help="print column/color legend")

    p_plot = sub.add_parser(
        "plot",
        help="generate multi-vendor plot dashboards (needs ai-quotas[plot]; see also: dash)",
    )
    # samples path: use root --samples / env / default only (same as sample/history)
    p_plot.add_argument(
        "--out",
        type=str,
        default=None,
        help="output directory (default: <data_dir>/plots)",
    )
    p_plot.add_argument(
        "--engine",
        choices=("plotly", "uplot", "all"),
        default="all",
        help="which dashboard engine(s) to write (default: all)",
    )
    p_plot.add_argument(
        "--open",
        action="store_true",
        help="open the index HTML after generation (macOS open / xdg-open)",
    )
    p_plot.add_argument(
        "--money",
        action="store_true",
        help="print money report to stdout after generation",
    )

    p_spend = sub.add_parser(
        "spend",
        help="harvest + show per-session token/$ from local grok/claude/codex logs",
    )
    p_spend.add_argument(
        "--no-harvest",
        action="store_true",
        help="print cached spend rows only; do not scan session files",
    )
    p_spend.add_argument(
        "--sessions",
        action="store_true",
        help="also list recent sessions",
    )
    p_spend.add_argument(
        "--session-limit",
        type=int,
        default=12,
        help="how many sessions to list with --sessions (default 12)",
    )
    p_spend.add_argument(
        "--max-seconds",
        type=float,
        default=None,
        help="stop harvest after N seconds (partial; cursor keeps progress)",
    )
    p_spend.add_argument("--json", action="store_true")
    p_spend.add_argument(
        "--agentic-step",
        action="store_true",
        help="attribute spend to agentic_step jobs.jsonl (join on provider+chat_id)",
    )
    p_spend.add_argument(
        "--caller",
        type=str,
        default=None,
        help="with --agentic-step: only this job caller",
    )
    p_spend.add_argument(
        "--task-slug",
        type=str,
        default=None,
        dest="task_slug",
        help="with --agentic-step: only this task_slug",
    )
    p_spend.add_argument(
        "--since",
        type=str,
        default=None,
        help="with --agentic-step: window like 7d or 30d (default: all jobs)",
    )
    p_spend.add_argument(
        "--jobs",
        type=str,
        default=None,
        help="override agentic_step jobs.jsonl (env AGENTIC_STEP_JOBS)",
    )
    p_spend.add_argument(
        "--spend",
        type=str,
        default=None,
        help="legacy spend.jsonl override (env AI_QUOTAS_SPEND)",
    )

    from ai_quotas.agentic_step import (
        DEFAULT_SINCE as _AS_SINCE,
        DEFAULT_THRESHOLD_TOKENS as _AS_TOK,
        DEFAULT_THRESHOLD_USD as _AS_USD,
    )

    p_as_check = sub.add_parser(
        "agentic-step-check",
        help="exit 1 if agentic_step burn in the window is substantial (JSON verdict)",
    )
    p_as_check.add_argument(
        "--since",
        type=str,
        default=_AS_SINCE,
        help=f"window like 7d or 30d (default {_AS_SINCE})",
    )
    p_as_check.add_argument(
        "--threshold-tokens",
        type=int,
        default=_AS_TOK,
        dest="threshold_tokens",
        help=f"substantial if total_tokens >= N (default {_AS_TOK})",
    )
    p_as_check.add_argument(
        "--threshold-usd",
        type=float,
        default=_AS_USD,
        dest="threshold_usd",
        help=f"substantial if known cost_usd >= M (default {_AS_USD})",
    )
    p_as_check.add_argument("--caller", type=str, default=None)
    p_as_check.add_argument(
        "--task-slug", type=str, default=None, dest="task_slug"
    )
    p_as_check.add_argument(
        "--jobs",
        type=str,
        default=None,
        help="override agentic_step jobs.jsonl (env AGENTIC_STEP_JOBS)",
    )
    p_as_check.add_argument(
        "--spend",
        type=str,
        default=None,
        help="legacy spend.jsonl override (env AI_QUOTAS_SPEND)",
    )

    p_migrate = sub.add_parser(
        "migrate-storage",
        help="idempotently import legacy JSONL data into SQLite",
    )
    p_migrate.add_argument(
        "--target-database",
        type=str,
        default=None,
        help="destination SQLite path (default: standard app database)",
    )
    p_migrate.add_argument("--samples-jsonl", type=str, default=None)
    p_migrate.add_argument("--spend-jsonl", type=str, default=None)
    p_migrate.add_argument("--cursor-json", type=str, default=None)

    p_dash = sub.add_parser(
        "dash",
        help="serve generated dashboards on 127.0.0.1 (regen on database changes)",
    )
    # samples path: use root --samples / env / default only (same as plot)
    p_dash.add_argument(
        "--out",
        type=str,
        default=None,
        help="output directory (default: <data_dir>/plots)",
    )
    p_dash.add_argument(
        "--engine",
        choices=("plotly", "uplot", "all"),
        default="all",
        help="which dashboard engine(s) to write (default: all)",
    )
    p_dash.add_argument(
        "--port",
        type=int,
        default=8765,
        help="bind 127.0.0.1:PORT (default: 8765; 0 = ephemeral, printed)",
    )
    p_dash.add_argument(
        "--interval",
        type=float,
        default=15,
        help="seconds between database change checks while a viewer is active (default: 15)",
    )
    p_dash.add_argument(
        "--idle-interval",
        type=float,
        default=None,
        help="max seconds between background refreshes when idle (default: 1800; env AI_QUOTAS_DASH_IDLE_INTERVAL)",
    )
    p_dash.add_argument(
        "--viewer-ttl",
        type=float,
        default=None,
        help="seconds a viewer stays active after a page/ping request (default: 120; env AI_QUOTAS_DASH_VIEWER_TTL)",
    )
    p_dash.add_argument(
        "--open",
        action="store_true",
        help="open the live URL after the server starts (macOS open / xdg-open)",
    )
    p_dash.add_argument(
        "--after-regen",
        metavar="CMD",
        default=None,
        help=(
            "shell command run after each successful regen, incl. the first "
            f"(env {ENV_AFTER_REGEN}; 60s timeout; skipped while a previous run is going)"
        ),
    )

    p_subscription = sub.add_parser(
        "subscription",
        help="set per-user subscription valuation, or --detect 5x/20x/Plus from plan + token window",
    )
    p_subscription.add_argument("--detect", action="store_true", help="print plan-label / 5x-20x / token-window guesses")
    p_subscription.add_argument("--apply", action="store_true", help="with --detect: save the first confident guess")
    p_subscription.add_argument("--provider", default=None)
    p_subscription.add_argument("--plan", default=None, help="exact plan label reported by the provider; empty if not reported")
    p_subscription.add_argument("--monthly-usd", type=float, default=None)
    p_subscription.add_argument("--regular-allocations", type=float, default=None, help="regular primary quota allocations per billing month")
    p_subscription.add_argument("--included-resets", type=float, default=0)
    p_subscription.add_argument("--json", action="store_true")

    p_login = sub.add_parser(
        "login",
        help="make an OWNED login for a sampler (a new vendor login; your CLI login is untouched)",
    )
    p_login.add_argument("provider", choices=("claude", "codex", "grok"))
    p_login.add_argument("--name", required=True, help="short name, e.g. work → login dir claude-work")
    p_login.add_argument("--move-to", default=None, metavar="HOST[:DIR]",
                         help="after login, move the login dir to this ssh host (local copy removed)")
    p_login.add_argument("--default", action="store_true",
                         help="mark as the provider's default (primary) login")

    p_logins = sub.add_parser("logins", help="list owned logins: ok / refresh due / needs re-login")
    p_logins.add_argument("--json", action="store_true")

    p_sampler = sub.add_parser(
        "sampler",
        help="sample one owned login (refreshes its tokens itself); loop or --once",
    )
    p_sampler.add_argument("--login", default=None, help="owned login id, e.g. claude-work")
    p_sampler.add_argument("--all", action="store_true", help="with --once: every owned login in turn")
    p_sampler.add_argument("--once", action="store_true", help="one tick, then exit (cron, xyOps, systemd timer)")
    p_sampler.add_argument("--every", default=None, help="loop interval (default [sampler] every, 30m)")
    p_sampler.add_argument("--to", choices=("db", "spool"), default=None,
                           help="write the hub database or the spool (default: by [node] role)")

    p_ingest = sub.add_parser("ingest", help="import sampler spool files into the database (idempotent)")
    p_ingest.add_argument("--path", action="append", default=None,
                          help="spool/inbox dir (repeatable; default: [[ingest]] in the config)")
    p_ingest.add_argument("--no-pull", action="store_true", help="skip the configured rsync pull")
    p_ingest.add_argument("--json", action="store_true")

    p_grok = sub.add_parser(
        "grok-fix",
        help="heal Grok auth (OIDC refresh + same-account copy from ~/.grok/auth.json) and print the login tip",
    )
    p_grok.add_argument("--json", action="store_true")

    p_help = sub.add_parser(
        "help",
        help="grouped command explorer (TUI on TTY, plain grouped text otherwise)",
    )
    p_help.add_argument(
        "--plain",
        "--no-tui",
        action="store_true",
        dest="plain",
        help="print grouped help text and exit",
    )

    p_tui = sub.add_parser(
        "tui",
        help="launch the interactive help and preview TUI",
    )
    p_tui.add_argument("--item", type=str, default="table", help="initial command item to focus")

    p_morning = sub.add_parser(
        "morning",
        help="show or send the daily morning quota digest",
    )
    p_morning.add_argument("--send", action="store_true", help="send morning digest album now")
    p_morning.add_argument("--json", action="store_true", help="machine-readable morning report")
    p_morning.add_argument("--png-dir", type=str, default=None, help="optional directory to save chart PNGs")

    p_weekly = sub.add_parser(
        "weekly-summary",
        help="refresh subscriptions dashboard and preview or send weekly summary",
    )
    p_weekly.add_argument("--send", action="store_true", help="deliver weekly summary card now")
    p_weekly.add_argument("--force", action="store_true", help="run even if not scheduled or already sent this week")
    p_weekly.add_argument("--no-regen", action="store_true", help="reuse existing panels.json without regenerating")
    p_weekly.add_argument("--no-record", action="store_true", help="do not mark this ISO week as sent in alert-state.json")
    p_weekly.add_argument("--json", action="store_true", help="machine-readable weekly summary report")

    p_money = sub.add_parser(
        "money",
        help="unused subscription $, expiring credits, and yesterday burn",
    )
    p_money.add_argument("--json", action="store_true", help="machine-readable money summary")

    p_avail = sub.add_parser(
        "availability",
        help="Weekly availability squares: estimated tokens left per account (terminal or --png)",
    )
    p_avail.add_argument("--png", metavar="FILE", help="write the Telegram picture to FILE instead")
    p_avail.add_argument("--color", choices=("auto", "always", "never"), default="auto")

    p_squares = sub.add_parser(
        "squares",
        help="simple filled-squares view of remaining quota (terminal or --web)",
    )
    p_squares.add_argument("--web", action="store_true", help="launch web version and auto-open in browser")
    p_squares.add_argument("--port", type=int, default=8877, help="web server port (default: 8877)")
    p_squares.add_argument("--no-open", action="store_true", help="do not auto-open browser with --web")
    p_squares.add_argument("--all", action="store_true", help="include excluded and stale/missing accounts")
    p_squares.add_argument("--watch", type=float, default=None, help="refresh terminal view every N seconds")
    p_squares.add_argument("--color", choices=("auto", "always", "never"), default="auto")
    p_squares.add_argument("--json", action="store_true", help="machine-readable squares JSON")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    path = database_path(args.database) if args.database else samples_path(args.samples)

    if getattr(args, "show_help", False):
        return _cmd_help(ap, args, path)

    # Back-compat: --history on root
    if getattr(args, "history", False) and not args.command:
        return _cmd_history(args, path)

    cmd = args.command
    if cmd == "help":
        return _cmd_help(ap, args, path)
    if cmd == "tui":
        return _cmd_tui(ap, args, path)
    if cmd == "morning":
        return _cmd_morning(args, path)
    if cmd == "weekly-summary":
        return _cmd_weekly_summary(args, path)
    if cmd == "money":
        return _cmd_money(args, path)
    if cmd == "subscription":
        if args.detect:
            return _cmd_subscription_detect(args, path)
        if args.provider is None or args.plan is None or args.monthly_usd is None or args.regular_allocations is None:
            ap.error("subscription set mode needs --provider --plan --monthly-usd --regular-allocations (or use --detect)")
        from ai_quotas.subscriptions import configure
        try:
            saved = configure(args.provider, args.plan, args.monthly_usd, args.regular_allocations, args.included_resets)
        except (ValueError, KeyError) as exc:
            ap.error(str(exc))
        print(f"Subscription valuation saved: {saved}")
        return 0
    if cmd == "grok-fix":
        return _cmd_grok_fix(args)
    if cmd == "login":
        return _cmd_login(args)
    if cmd == "logins":
        return _cmd_logins(args)
    if cmd == "sampler":
        args.database_given = bool(args.database)
        return _cmd_sampler(args, database_path(args.database) if args.database else database_path())
    if cmd == "ingest":
        return _cmd_ingest(args, path)
    if cmd == "sample":
        return _cmd_sample(args, path)
    if cmd == "alert":
        return _cmd_alert(args, path)
    if cmd == "verdicts":
        return _cmd_verdicts(args, path)
    if cmd == "pick":
        return _cmd_pick(args, path)
    if cmd == "advice":
        return _cmd_advice(args, path)
    if cmd == "burn":
        return _cmd_burn(args, path)
    if cmd == "history":
        return _cmd_history(args, path)
    if cmd == "legend":
        return _cmd_legend(args, path)
    if cmd == "migrate-storage":
        return _cmd_migrate_storage(args)
    if cmd == "plot":
        return _cmd_plot(args, path)
    if cmd == "spend":
        return _cmd_spend(args, path)
    if cmd == "agentic-step-check":
        return _cmd_agentic_step_check(args, path)
    if cmd == "dash":
        return _cmd_dash(args, path)
    if cmd == "availability":
        return _cmd_availability(args, path)
    if cmd == "squares":
        return _cmd_squares(args, path)

    # Default: interactive TUI on bare TTY runs, otherwise quick/detailed table
    if not _wants_direct_table(args) and _tui_available():
        from ai_quotas.tui import run_tui

        return run_tui(path=path, initial_id="table", parser=ap)
    return _cmd_table(args, path)


if __name__ == "__main__":
    sys.exit(main())
