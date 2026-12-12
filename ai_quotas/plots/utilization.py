"""Observed token counts and weekly quota pace. No price conversion."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from math import sqrt

import pandas as pd

from ai_quotas import config

from . import prep


def calibration_rows(rows: pd.DataFrame, provider: str, account: str | None) -> pd.DataFrame:
    """Apply a login's recorded rate change or long meter outage to estimates only."""
    accounts = config.section("token_calibration").get(provider)
    if not account or not isinstance(accounts, dict):
        return rows
    rule = accounts.get(account.strip().lower())
    if not isinstance(rule, dict):
        return rows
    since, outage = rule.get("since"), rule.get("exclude")
    if isinstance(since, datetime) and since.tzinfo:
        rows = rows[rows.ts_local >= since]
    # Only a long gap forces a segment break in prep._burn_segments.
    if (isinstance(outage, list) and len(outage) == 2
            and all(isinstance(t, datetime) and t.tzinfo for t in outage)
            and outage[1] - outage[0] > timedelta(hours=12)):
        rows = rows[~rows.ts_local.between(*outage)]
    return rows


def fable_entries(entries):
    """Select only scoped turns on both SQLite blocks and the legacy JSONL path."""
    def fable(model):
        return "fable" in (model or "").lower()

    if hasattr(entries, "groups"):
        from .spend_blocks import Scope

        return Scope([g for g in entries.groups if fable(g[1])])
    return [e for e in entries if fable(e[10])]


def rate_spread(kept: list[dict], mean: float) -> float | None:
    """Burn-weighted coefficient of variation in tokens per percentage point."""
    if len(kept) < 2:
        return None
    variance = sum(s["delta_pct"] * (s["raw"] / s["delta_pct"] / mean - 1) ** 2 for s in kept)
    return round(sqrt(variance / sum(s["delta_pct"] for s in kept)), 4)


def _confidence(cal: dict | None, shared: bool) -> str:
    if not cal:
        return "Unknown"
    spread = cal["token_rate_spread"]
    if shared or spread is None or spread > 0.4 or cal["burn_pct_sampled"] < 25:
        return "Low"
    if spread <= 0.2 and cal["segments"] >= 4 and cal["burn_pct_sampled"] >= 100:
        return "High"
    return "Medium"


def _by_model(entries, start: float, end: float) -> tuple[Counter, int, int]:
    models = Counter()
    cached = output = 0
    if hasattr(entries, "slices"):
        turns = ((m, t.raw, t.cached, t.output) for _, m, t in entries.slices(start, end, inclusive=True))
    else:
        turns = ((e[10], e[2], e[5], e[6]) for e in entries if start <= e[0] <= end)
    for model, tokens, reads, out in turns:
        if tokens and tokens > 0:
            models[model or "Unknown"] += tokens
            cached += reads
            output += out
    return models, cached, output


def _period(sub: pd.DataFrame, series: str) -> pd.DataFrame:
    rows = prep.real_quota_rows(sub[sub["series"] == series]).sort_values("ts_local")
    if rows.empty:
        return rows
    rows = rows[rows.ts_local >= rows.ts_local.iloc[-1] - timedelta(days=30)]
    # The observed Google upgrade may predate its billing record. Use the
    # contiguous current plan for actuals, and the ledger for calibration.
    if "plan" in rows and prep.base_vendor(rows.vendor.iloc[-1]) == "Gemini":
        plans = rows.plan.ffill()
        if pd.notna(plans.iloc[-1]):
            other = rows.loc[plans.ne(plans.iloc[-1]), "ts_local"]
            if not other.empty:
                rows = rows[rows.ts_local > other.iloc[-1]]
    return rows


def observed_burn(rows: pd.DataFrame) -> float:
    """Net within each cycle. Ignore small reversals and don't invent use across resets."""
    used = rows.used_percent.tolist()
    times = rows.ts_local.tolist()
    deadlines = rows.resets_at.tolist() if "resets_at" in rows else [None] * len(used)
    start = used[0]
    total = 0.0
    for i in range(1, len(used)):
        rollover = prep.is_deadline_rollover(deadlines[i - 1], deadlines[i], times[i])
        if rollover or used[i - 1] - used[i] >= 5:
            total += max(0, used[i - 1] - start)
            start = used[i]
    return total + max(0, used[-1] - start)


def usage_summary(sub, spend, vendor, primaries, cal, *, shared: bool) -> dict | None:
    """Keep the actual interval independent of which segments qualify for estimates."""
    series = prep.PRIMARY_SERIES.get(vendor)
    if not series or (shared and prep.base_vendor(vendor) != "Grok"):
        return None
    rows = _period(sub, series)
    if len(rows) < 2:
        return None
    first, last = rows.ts_local.iloc[0], rows.ts_local.iloc[-1]
    days = (last - first).total_seconds() / 86400
    if days <= 0:
        return None
    account, primary = prep._vendor_account_scope(vendor, primaries)
    entries = prep._as_spend_index(spend).for_vendor(vendor, account=account, is_primary=primary)
    models, cached, output = _by_model(entries, first.timestamp(), last.timestamp())
    if not models:
        return None
    burn = observed_burn(rows)
    return {
        "start": int(first.timestamp()), "end": int(last.timestamp()), "days": round(days, 2),
        "tokens": models.total(), "cached": cached, "output": output,
        "models": dict(models.most_common()), "shared": shared,
        "burn_pct": round(burn, 2), "utilization_pct": round(burn * 7 / days, 1),
        "full_week_tokens": round(100 * cal["tokens_per_pct"]) if cal else None,
        "trust": _confidence(cal, shared),
    }
