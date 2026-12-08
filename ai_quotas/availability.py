"""Weekly availability: estimated tokens left per account, the dashboard's first panel.

Petr, 8 Dec 2026: «we did this new section on AI quotas, and I want that section to be the new.
So first of all, it should be part of our daily Telegram AI quotas report» · «I want similar
vertical bars preview in the terminal too». One model for the web panel's two copies here:
``availability_png`` (Telegram) and ``availability_term`` (the AI-launch pause). The web panel
is ``plots/static/availability.js``; keep the rules below in step with it.

Rules (as in the web panel): bar height = estimated tokens left (% × tokens per %), scaled to the
largest bar of its group; plans above $40/month are big squares, the rest one row of minis; a
Claude plan with Fable is split Opus | Fable; a reading older than 6 h or past its reset is «—».
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ai_quotas.stacked_plot import _price, load_panels

SMALL_MAX_USD = 40  # small_plans.js QUOTA_SMALL_MAX_USD
ASSUMED_USD = 20  # scaled.js QUOTA_SCALE_ASSUMED_USD: an unpriced plan counts as $20
FRESH_SECONDS = 6 * 3600
COLORS = {"claude": "#c38d58", "codex": "#568fc6", "agy": "#9c78b8", "grok": "#6f9e79", "muse": "#728bc7"}
FABLE_COLOR = "#c6a05d"


@dataclass(frozen=True)
class Bar:
    name: str  # "Opus" / "Fable" in a split square, "" otherwise
    pct: float | None
    tokens: float | None
    color: str


@dataclass(frozen=True)
class Account:
    name: str
    provider: str
    big: bool
    bars: tuple[Bar, ...]


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _reading(series: dict[str, Any] | None, now: float) -> tuple[float | None, float | None]:
    """(% left, tokens left) of the latest point; (None, None) when stale or past its reset."""
    if not series or not series.get("t") or not series.get("y"):
        return None, None
    t, y, resets = series["t"][-1], series["y"][-1], series.get("resets_at")
    if not (_finite(t) and _finite(y)) or now - t > FRESH_SECONDS or (resets and resets <= now):
        return None, None
    pct = max(0.0, min(100.0, float(y)))
    raw = series.get("tokens_per_pct")
    rate = float(raw) if isinstance(raw, (int, float)) and _finite(raw) and raw > 0 else None
    tokens = 0.0 if pct == 0 else pct * rate if rate else None
    return pct, tokens


def _plan_usd(panel: dict[str, Any]) -> float:
    price = _price(panel)
    return price if price and price > 0 else ASSUMED_USD


def accounts(doc: dict[str, Any] | None, now: float | None = None) -> list[Account]:
    """Configured, not-cancelled accounts in the dashboard's panel order."""
    moment = now if now is not None else datetime.now(UTC).timestamp()
    out: list[Account] = []
    for p in (doc or {}).get("panels") or []:
        if not p.get("configured") or (p.get("google_ai_billing") or {}).get("cancelled"):
            continue
        provider = p.get("provider") or ""
        series = p.get("series") or []

        def pool(key: str, series: list[dict[str, Any]] = series) -> dict[str, Any] | None:
            return next((s for s in series if s.get("window") == key and not s.get("observed_cap")), None)

        main = pool("week_gemini_pro" if provider == "agy" else "week")
        fable = pool("week_fable")
        split = provider == "claude" and bool(fable or (p.get("subscription") or {}).get("fable_included"))
        color = COLORS.get(provider, "#888888")
        bars = [Bar("Opus" if split else "", *_reading(main, moment), color)]
        if split:
            bars.append(Bar("Fable", *_reading(fable, moment), FABLE_COLOR))
        name = str(p.get("vendor") or "").split(" · ")[0]
        alias = p.get("account_alias")
        out.append(Account(f"{name} {alias}" if alias else name, provider,
                           _plan_usd(p) > SMALL_MAX_USD, tuple(bars)))
    return out


def peak(group: list[Account]) -> float:
    return max([b.tokens or 0.0 for a in group for b in a.bars] or [0.0])


def compact(tokens: float | None) -> str:
    """459M · 1.12B · 803K — three significant digits, like Intl compact."""
    if tokens is None:
        return "—"
    for unit, size in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if tokens >= size:
            v = tokens / size
            return (f"{v:.3g}" if v < 100 else f"{v:.0f}") + unit
    return f"{tokens:.0f}"


def percent(pct: float | None) -> str:
    return "—" if pct is None else f"{round(pct)}%"


def load(panels_file: str | Path | None = None, *, now: datetime | None = None) -> tuple[list[Account], datetime | None]:
    """Accounts from the dashboard's fresh panels.json and when it was written; ([], None) when stale."""
    doc = load_panels(panels_file, now=now)
    if not doc:
        return [], None
    written = datetime.fromisoformat(str(doc["written_at"]).replace("Z", "+00:00"))
    moment = (now or datetime.now(UTC)).timestamp()
    return accounts(doc, moment), written
