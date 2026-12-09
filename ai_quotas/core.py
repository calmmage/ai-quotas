"""Trend math, verdicts, and history — the pure analysis layer.

Ported from the private quota-providers watchdog. Stdlib only.
All rates are percent of quota per hour unless a display helper scales them.
"""

from __future__ import annotations

from bisect import bisect_left
from calendar import monthrange
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ai_quotas.accounts import normalize_account, split_accounts
from ai_quotas.paths import samples_path as resolve_samples_path
from ai_quotas.storage import load_samples as load_stored_samples
from ai_quotas.tiers import HARNESS_SPEC

# ---------------------------------------------------------------------------
# Thresholds (module-level; tune here, not via flags)
# ---------------------------------------------------------------------------
STOP_PROJECTED = 100.0
STOP_USED = 85.0
STOP_HOURS = 24.0
WARN_PROJECTED = 70.0
WARN_USED = 60.0
WARN_HOURS = 48.0
SHORT_WINDOW_MAX_HOURS = 12.0
_WEEK_HOURS = 168.0
EXHAUSTED_USED = 99.5               # shown as 100%: nothing left in the window
_VERDICT_RANK = {"OK": 0, "WARN": 1, "STOP": 2}
TREND_24H_LOOKBACK = timedelta(hours=24)
MIN_BURN_INTERVAL = timedelta(minutes=30)
QUANTIZED_DELTA_MAX = 1.0
QUANTIZED_MIN_INTERVAL = timedelta(hours=2)
# Vendor reset timestamps can drift across polls (subseconds or rounded minutes).
RESET_TIMESTAMP_TOLERANCE = timedelta(minutes=2)
PROJECTED_FINAL_CAP = 999.0
PACE_RED_ABOVE = 150.0
PACE_YELLOW_AT = 100.0
HISTORY_SPARSE_BELOW = 5
COLLAPSE_ABOVE = 3

# Built-in public providers (agy is a private drop-in only — gate G3).
BUILTIN_PROVIDERS = ("claude", "codex", "grok", "openrouter")
# Verdict loop still lists known names; extra adapters may add more at runtime.
DEFAULT_VERDICT_PROVIDERS = BUILTIN_PROVIDERS

_RATE_COL = 10
_NON_QUOTA_WINDOWS = frozenset({
    "overage_credits", "credits_balance", "credit_grant", "unknown", "—",
})
# Metrics the provider no longer enforces or we explicitly exclude. Old rows
# stay in storage but are dropped on load so no dashboard, verdict or alert
# reads them. Grok month: the API still returns monthlyLimit, but it has been
# 0/1000 since 11 Aug 2026. Grok Bot = the Grok quota (Petr, 19 Oct 2026).
# Antigravity Claude/GPT windows are excluded everywhere (Petr, 8 Dec 2026).
AGY_CLAUDE_GPT_WINDOWS: frozenset[tuple[str, str]] = frozenset(
    ("agy", w)
    for w in (
        "week_opus",
        "5h_opus",
        "week_gpt",
        "5h_gpt",
        "week_sonnet",
        "5h_sonnet",
        "week_claude",
        "5h_claude",
    )
)
RETIRED_WINDOWS: frozenset[tuple[str, str]] = (
    frozenset({("grok", "month"), ("grok-bot", "week")}) | AGY_CLAUDE_GPT_WINDOWS
)
RETIRED_PROVIDERS = frozenset({"grok-bot", "grok_bot"})


def is_retired(row: dict) -> bool:
    return (row.get("provider") in RETIRED_PROVIDERS
            or (row.get("provider"), row.get("window")) in RETIRED_WINDOWS)

# Merge of several samplers (docs/SAMPLERS.md): an owned ok row shadows a
# borrowed ok row of the same series this close in time; a failed row hides
# an ok row only when the ok row is older than FALLBACK_OK.
OWNED_SHADOW = timedelta(minutes=15)
FALLBACK_OK = timedelta(minutes=90)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def hours_until(resets_at: str | None, now: datetime) -> float | None:
    reset = parse_ts(resets_at)
    if reset is None:
        return None
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=timezone.utc)
    delta = (reset - now).total_seconds() / 3600.0
    return max(0.0, delta)


def load_samples(
    path: str | Path | None = None,
    *,
    all_accounts: bool = False,
    latest_only: bool = False,
    since: datetime | None = None,
    windows: Iterable[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Stored quota rows, retired windows dropped.

    By default only each provider's primary account (ai_quotas.accounts), so
    verdicts, alerts and the table never blend two logins into one series.
    ``all_accounts=True`` keeps every login (plots split them per account).
    ``latest_only=True`` reads a bounded snapshot for the immediate table;
    omit it for history, trends, alerts and plots.
    ``since`` reads and filters recent observations for a lightweight trend.
    """
    p = resolve_samples_path(path)
    stored = load_stored_samples(
        p, latest_only=latest_only, since=since, windows=windows,
    )
    rows = normalize_sample_history(stored, since=since)
    return rows if all_accounts else split_accounts(rows)[0]


def normalize_sample_history(stored, *, since: datetime | None = None) -> list[dict[str, Any]]:
    """Normalize one history or one complete provider's part of it."""
    rows = []
    for row in stored:
        if is_retired(row):
            continue
        # Cached provider evidence keeps its collection receipt in storage,
        # but charts, burn rates and source selection use the observation time.
        if (row.get("quota_source") in {"codex_rollout", "orca_cache"}
                and parse_ts(row.get("observed_at")) is not None):
            row = {**row, "collected_at": row.get("ts"), "ts": row["observed_at"]}
        if since is not None:
            observed = parse_ts(row.get("ts"))
            if observed is None or _epoch(observed) < _epoch(since):
                continue
        rows.append(row)
    return merge_sources(rows)


def merge_sources(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One series per (provider, account, window) from several samplers.

    A ``source: owned`` ok row (a sampler that holds its own login) beats a
    borrowed ok row of the same series within ±OWNED_SHADOW. Everything else
    stays, so when owned samplers stop, borrowed rows carry the series, and
    when the borrowing machine is off, owned rows do (docs/SAMPLERS.md).
    """
    owned: dict[tuple[str, str, str], list[float]] = {}
    for row in rows:
        if row.get("source") != "owned" or row.get("status") != "ok":
            continue
        key = _series_key(row)
        ts = parse_ts(row.get("ts"))
        if key is not None and ts is not None:
            owned.setdefault(key, []).append(_epoch(ts))
    if not owned:
        return rows
    for times in owned.values():
        times.sort()
    shadow = OWNED_SHADOW.total_seconds()
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.get("source") != "owned" and row.get("status") == "ok":
            key = _series_key(row)
            times = owned.get(key) if key is not None else None
            ts = parse_ts(row.get("ts")) if times else None
            if times and ts is not None:
                t = _epoch(ts)
                i = bisect_left(times, t - shadow)
                if i < len(times) and times[i] <= t + shadow:
                    continue
        out.append(row)
    return out


def _series_key(row: dict[str, Any]) -> tuple[str, str, str] | None:
    account = normalize_account(row.get("account"))
    provider, window = row.get("provider"), row.get("window")
    if account is None or not isinstance(provider, str) or not isinstance(window, str):
        return None
    return provider, account, window


def _epoch(ts: datetime) -> float:
    return (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).timestamp()


def ok_numeric(row: dict[str, Any]) -> bool:
    if row.get("status") != "ok":
        return False
    pct = row.get("used_percent")
    if pct is None:
        return False
    try:
        float(pct)
    except (TypeError, ValueError):
        return False
    return True


def latest_ok_by_provider_window(
    samples: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Most recent ok+numeric row per (provider, window), by sample ts."""
    best: dict[tuple[str, str], dict[str, Any]] = {}
    best_ts: dict[tuple[str, str], datetime] = {}
    for row in samples:
        if not ok_numeric(row):
            continue
        provider = row.get("provider")
        window = row.get("window")
        if not isinstance(provider, str) or not isinstance(window, str):
            continue
        ts = parse_ts(row.get("ts"))
        if ts is None:
            continue
        key = (provider, window)
        prev = best_ts.get(key)
        if prev is None or _epoch(ts) >= _epoch(prev):
            best[key] = row
            best_ts[key] = ts
    return best


def window_not_reported(row: dict[str, Any]) -> bool:
    """The provider answered and omitted this window (vs. a failed fetch)."""
    if row.get("window_missing"):
        return True
    return "not reported by" in str(row.get("reason") or "").lower()


def latest_by_key(
    samples: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Latest row per (provider, window) (append-order / ts).

    A failed row hides an ok one only when no ok row is within FALLBACK_OK
    of it: with several samplers, one sampler's error must not blank a fresh
    reading from another (and one failed tick shows the last good value).
    A provider that answered but no longer lists the window is not a failed
    tick: that absence always wins (an old success is not current truth).
    """
    newest = _latest_any_by_key(samples)
    good = latest_ok_by_provider_window(samples)
    for key, row in newest.items():
        if (row.get("status") == "ok" or key not in good or window_not_reported(row)
                or row.get("individual_cap") and row.get("availability")):
            continue
        bad_ts, ok_ts = parse_ts(row.get("ts")), parse_ts(good[key].get("ts"))
        if bad_ts is not None and ok_ts is not None and _epoch(bad_ts) - _epoch(ok_ts) <= FALLBACK_OK.total_seconds():
            newest[key] = good[key]
    return newest


def newest_by_key(
    samples: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Newest row per (provider, window), failures included, no fallback."""
    return _latest_any_by_key(samples)


def _latest_any_by_key(
    samples: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    best: dict[tuple[str, str], dict[str, Any]] = {}
    best_ts: dict[tuple[str, str], datetime | None] = {}
    for row in samples:
        provider = row.get("provider")
        window = row.get("window")
        if not isinstance(provider, str) or not isinstance(window, str):
            continue
        key = (provider, window)
        # Re-reading an old CLI rejection must not outrank a newer successful
        # run merely because the sampler emitted that rejection again today.
        ts = parse_ts((row.get("observed_at") if row.get("individual_cap") else None)
                      or row.get("ts"))
        prev_ts = best_ts.get(key)
        if key not in best:
            best[key] = row
            best_ts[key] = ts
            continue
        if ts is not None and (prev_ts is None or ts >= prev_ts):
            best[key] = row
            best_ts[key] = ts
        elif ts is None and prev_ts is None:
            # append-only fallback
            best[key] = row
    return best


def window_length(window: str) -> timedelta | None:
    w = (window or "").lower()
    if w == "5h" or w.startswith("5h"):
        return timedelta(hours=5)
    if w == "week" or w.startswith("week"):
        return timedelta(days=7)
    if w in {"month", "overage_credits"}:
        return None
    if w.endswith("d") and w[:-1].isdigit():
        return timedelta(days=int(w[:-1]))
    if w.endswith("h") and w[:-1].isdigit():
        return timedelta(hours=int(w[:-1]))
    return None


def window_hours(window: str, now: datetime | None = None) -> float | None:
    """Quota window length in hours for sustainable-pace math."""
    now = now or datetime.now(timezone.utc).astimezone()
    w = (window or "").lower()
    if w == "5h" or w.startswith("5h"):
        return 5.0
    if w == "week" or w.startswith("week"):
        return 168.0
    if w == "free_daily" or w.endswith("_daily"):
        return 24.0
    if w in {"month", "overage_credits", "credits"}:
        days = monthrange(now.year, now.month)[1]
        return float(days * 24)
    length = window_length(window)
    if length is not None:
        return length.total_seconds() / 3600.0
    return None


def window_start(
    window: str,
    resets_at: str | None,
    now: datetime,
) -> datetime | None:
    w = (window or "").lower()
    reset = parse_ts(resets_at)
    if reset is not None and reset.tzinfo is None:
        reset = reset.replace(tzinfo=timezone.utc)

    if w in {"month", "overage_credits"}:
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    length = window_length(window)
    if length is not None and reset is not None:
        return reset - length
    return None


def trend_total_pct_per_hour(
    used_percent: float,
    window: str,
    resets_at: str | None,
    now: datetime,
) -> float | None:
    start = window_start(window, resets_at, now)
    if start is None:
        return None
    hours = (now - start).total_seconds() / 3600.0
    if hours <= 0:
        return None
    return used_percent / hours


def trend_from_samples(
    samples: list[dict[str, Any]],
    provider: str,
    window: str,
    current: dict[str, Any],
    now: datetime,
    *,
    lookback: timedelta = TREND_24H_LOOKBACK,
) -> tuple[float | None, dict[str, Any]]:
    """Short-term %/h from the oldest sample in the same reset cycle."""
    cur_ts = parse_ts(current.get("ts")) or now
    cur_ts = cur_ts.replace(tzinfo=cur_ts.tzinfo or timezone.utc)
    cur_pct = float(current["used_percent"])
    cur_reset = parse_ts(current.get("resets_at"))
    if cur_reset is not None and cur_reset.tzinfo is None:
        cur_reset = cur_reset.replace(tzinfo=timezone.utc)
    cutoff = now - lookback

    empty_basis: dict[str, Any] = {
        "baseline_ts": None,
        "interval_hours": None,
        "quantized": False,
    }

    oldest: dict[str, Any] | None = None
    oldest_ts: datetime | None = None
    for row in samples:
        if row.get("provider") != provider or row.get("window") != window:
            continue
        if not ok_numeric(row):
            continue
        reset = parse_ts(row.get("resets_at"))
        if reset is not None and reset.tzinfo is None:
            reset = reset.replace(tzinfo=timezone.utc)
        # Keep legacy series with no reset metadata, but never mix known and
        # unknown cycles or subtract the previous allocation's usage.
        if (reset is None) != (cur_reset is None):
            continue
        if reset is not None and cur_reset is not None:
            if abs(reset - cur_reset) > RESET_TIMESTAMP_TOLERANCE:
                continue
        ts = parse_ts(row.get("ts"))
        if ts is None:
            continue
        ts = ts.replace(tzinfo=ts.tzinfo or timezone.utc)
        if ts < cutoff:
            continue
        if ts >= cur_ts:
            continue
        if oldest_ts is None or ts < oldest_ts:
            oldest = row
            oldest_ts = ts

    if oldest is None or oldest_ts is None:
        return None, empty_basis

    interval = cur_ts - oldest_ts
    hours = interval.total_seconds() / 3600.0
    baseline_ts = oldest.get("ts")
    if isinstance(baseline_ts, str):
        baseline_str: str | None = baseline_ts
    else:
        baseline_str = oldest_ts.isoformat(timespec="seconds")

    basis: dict[str, Any] = {
        "baseline_ts": baseline_str,
        "interval_hours": hours if hours > 0 else None,
        "quantized": False,
    }

    if interval < MIN_BURN_INTERVAL or hours <= 0:
        return None, basis

    base_pct = float(oldest["used_percent"])
    delta = cur_pct - base_pct

    if abs(delta) <= QUANTIZED_DELTA_MAX and interval < QUANTIZED_MIN_INTERVAL:
        basis["quantized"] = True
        return None, basis

    return delta / hours, basis


def burn_rate_per_hour(
    samples: list[dict[str, Any]],
    provider: str,
    window: str,
    current: dict[str, Any],
    now: datetime,
) -> tuple[float | None, dict[str, Any]]:
    return trend_from_samples(
        samples, provider, window, current, now, lookback=TREND_24H_LOOKBACK
    )


def runway_hours(used_percent: float, trend_pct_per_hour: float | None) -> float | None:
    if trend_pct_per_hour is None or trend_pct_per_hour <= 0:
        return None
    remaining = 100.0 - used_percent
    if remaining <= 0:
        return 0.0
    return remaining / trend_pct_per_hour


def pace_pct_of_quota(
    measured_burn_pct_per_hour: float | None,
    win_hours: float | None,
) -> float | None:
    if measured_burn_pct_per_hour is None or win_hours is None or win_hours <= 0:
        return None
    if measured_burn_pct_per_hour <= 0:
        return 0.0
    sustainable = 100.0 / win_hours
    return (measured_burn_pct_per_hour / sustainable) * 100.0


def pace_marker_from_pct(pace_pct: float | None) -> str:
    if pace_pct is None:
        return "—"
    if pace_pct > PACE_RED_ABOVE:
        return "🔴"
    if pace_pct >= PACE_YELLOW_AT:
        return "🟡"
    return "🟢"


def format_pace_label(pace_pct: float | None) -> str:
    if pace_pct is None:
        return "—"
    marker = pace_marker_from_pct(pace_pct)
    return f"{marker} {int(round(pace_pct))}% of quota pace"


def format_duration_hours(hours: float | None) -> str:
    if hours is None:
        return "—"
    if hours < 0:
        return "—"
    if hours == 0:
        return "0h"
    total_min = int(round(hours * 60))
    d, rem = divmod(total_min, 60 * 24)
    h, m = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m" if m else f"{h}h"
    return f"{m}m"


def rate_scale_unit(window_hours_val: float | None) -> tuple[float, str]:
    if window_hours_val is not None and float(window_hours_val) <= 12:
        return 1.0, "%/h"
    return 24.0, "%/d"


def fmt_rate_body(rate_per_hour: float | None, *, scale: float, unit: str) -> str:
    if rate_per_hour is None:
        return "—"
    v = max(0.0, float(rate_per_hour)) * scale
    if abs(v) >= 100:
        raw = f"{v:.0f}"
    elif abs(v) >= 10:
        raw = f"{v:.1f}".rstrip("0").rstrip(".")
    elif abs(v) >= 1:
        raw = f"{v:.1f}"
    else:
        raw = f"{v:.2f}".rstrip("0").rstrip(".")
    return f"{raw}{unit}"


def format_rate_cell(
    rate_per_hour: float | None,
    *,
    window_hours: float | None,
    width: int = _RATE_COL,
) -> str:
    scale, unit = rate_scale_unit(window_hours)
    body = fmt_rate_body(rate_per_hour, scale=scale, unit=unit)
    return f"{body:>{width}}"


def burn_need_from_metrics(w: dict[str, Any]) -> dict[str, float | None]:
    used = w.get("used_percent")
    hours_left = w.get("hours_to_reset")
    win_h = w.get("window_hours")
    burn_24h = w.get("trend_24h_pct_per_hour")
    if burn_24h is None:
        burn_24h = w.get("burn_per_hour")
    burn_tot = w.get("trend_total_pct_per_hour")

    need_avg: float | None = None
    if win_h is not None and float(win_h) > 0:
        need_avg = 100.0 / float(win_h)

    need_rem: float | None = None
    if used is not None and hours_left is not None and float(hours_left) > 0:
        need_rem = max(0.0, 100.0 - float(used)) / float(hours_left)

    def _floor0(v: float | None) -> float | None:
        if v is None:
            return None
        return max(0.0, float(v))

    return {
        "burn_24h": _floor0(float(burn_24h) if burn_24h is not None else None),
        "burn_tot": _floor0(float(burn_tot) if burn_tot is not None else None),
        "need_rem": need_rem,
        "need_avg": need_avg,
        "window_hours": float(win_h) if win_h is not None else None,
    }


def burn_metrics(row: dict[str, Any], m: dict[str, Any] | None) -> dict[str, Any]:
    """Rates as % of quota per hour (display: %/h short windows, %/d longer)."""
    used_pct = float(row["used_percent"])
    hours_left = m.get("hours_to_reset") if m else None
    win_h = m.get("window_hours") if m else None
    trend_24h = m.get("trend_24h_pct_per_hour") if m else None
    trend_tot = m.get("trend_total_pct_per_hour") if m else None

    def _floor0(v: float | None) -> float | None:
        if v is None:
            return None
        return max(0.0, float(v))

    burn_24h = _floor0(float(trend_24h) if trend_24h is not None else None)
    burn_tot = _floor0(float(trend_tot) if trend_tot is not None else None)
    need_avg = (100.0 / float(win_h)) if win_h and float(win_h) > 0 else None
    rem_pct = max(0.0, 100.0 - used_pct)
    need_rem = (
        rem_pct / float(hours_left)
        if hours_left is not None and float(hours_left) > 0
        else None
    )
    if win_h is not None and float(win_h) <= 12:
        scale = 1.0
        unit = "%/h"
    else:
        scale = 24.0
        unit = "%/d"

    return {
        "burn_24h": burn_24h,
        "burn_tot": burn_tot,
        "need_avg": need_avg,
        "need_rem": need_rem,
        "scale": scale,
        "unit": unit,
        "hours_to_reset": float(hours_left) if hours_left is not None else None,
        "window_hours": float(win_h) if win_h is not None else None,
    }


def pick_verdict_window(
    provider: str,
    by_pw: dict[tuple[str, str], dict[str, Any]],
) -> tuple[str | None, dict[str, Any] | None]:
    """Choose the window used for the provider-level verdict."""
    if provider == "openrouter":
        credits = by_pw.get((provider, "credits"))
        if credits is not None:
            return "credits", credits
        free = by_pw.get((provider, "free_daily"))
        if free is not None:
            return "free_daily", free

    week = by_pw.get((provider, "week"))
    if week is not None or provider == "claude":
        return "week", week

    weekish: list[tuple[str, dict[str, Any]]] = [
        (w, row)
        for (p, w), row in by_pw.items()
        if p == provider and (w == "week" or w.startswith("week"))
    ]
    if weekish:
        window, row = max(weekish, key=lambda item: float(item[1]["used_percent"]))
        return window, row

    any_rows = [(w, row) for (p, w), row in by_pw.items() if p == provider]
    if not any_rows:
        return None, None
    non_5h = [
        x
        for x in any_rows
        if not x[0].startswith("5h") and x[0] not in _NON_QUOTA_WINDOWS
    ]
    pool = non_5h or any_rows
    window, row = max(pool, key=lambda item: float(item[1]["used_percent"]))
    return window, row


def metrics_for_row(
    samples: list[dict[str, Any]],
    row: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    """Full trend/runway/pace metrics for one ok (provider, window) sample row."""
    provider = str(row.get("provider") or "")
    window = str(row.get("window") or "")
    used = float(row["used_percent"])
    resets_at = row.get("resets_at") if isinstance(row.get("resets_at"), str) else None
    hours_left = hours_until(resets_at, now)
    win_h = window_hours(window, now)

    trend_total = trend_total_pct_per_hour(used, window, resets_at, now)
    trend_24h, basis = trend_from_samples(
        samples, provider, window, row, now, lookback=TREND_24H_LOOKBACK
    )
    rwy_total = runway_hours(used, trend_total)
    rwy_24h = runway_hours(used, trend_24h)

    pace_total = pace_pct_of_quota(trend_total, win_h)
    pace_24h = pace_pct_of_quota(trend_24h, win_h)
    pace_headline = pace_24h if pace_24h is not None else pace_total

    # A rejection proves the cap, not a measured burn rate or weekly allocation.
    if row.get("individual_cap"):
        trend_total = trend_24h = rwy_total = rwy_24h = None
        pace_total = pace_24h = pace_headline = None
        basis = _empty_basis()
        deadline = parse_ts(resets_at)
        if deadline is None or deadline.replace(tzinfo=deadline.tzinfo or timezone.utc) <= now:
            used = None

    projected: float | None = None
    if trend_24h is not None and hours_left is not None:
        projected = used + trend_24h * hours_left
        if projected > PROJECTED_FINAL_CAP:
            projected = PROJECTED_FINAL_CAP
        elif projected < -PROJECTED_FINAL_CAP:
            projected = -PROJECTED_FINAL_CAP

    return {
        "provider": provider,
        "window": window,
        "used_percent": used,
        "resets_at": resets_at,
        "hours_to_reset": hours_left,
        "window_hours": win_h,
        "trend_total_pct_per_hour": trend_total,
        "trend_24h_pct_per_hour": trend_24h,
        "runway_hours_total": rwy_total,
        "runway_hours_24h": rwy_24h,
        "pace_pct_of_quota": {
            "total": pace_total,
            "24h": pace_24h,
        },
        "pace_pct_of_quota_total": pace_total,
        "pace_pct_of_quota_24h": pace_24h,
        "pace_pct": pace_headline,
        "pace": format_pace_label(pace_headline),
        "pace_marker": pace_marker_from_pct(pace_headline),
        "projected_final": projected,
        "burn_per_hour": trend_24h,
        "basis": basis,
    }


def _window_hour_thresholds(window_hours: float | None) -> tuple[float, float]:
    """Scale weekly STOP/WARN hour gates proportionally for short (e.g. 5h) windows."""
    if window_hours is not None and 0 < window_hours <= SHORT_WINDOW_MAX_HOURS:
        scale = window_hours / _WEEK_HOURS
        return min(STOP_HOURS, STOP_HOURS * scale), min(WARN_HOURS, WARN_HOURS * scale)
    return STOP_HOURS, WARN_HOURS


def verdict_for(
    used_percent: float | None,
    burn_per_hour: float | None,
    projected_final: float | None,
    hours_left: float | None,
    *,
    runway_hours_24h: float | None = None,
    window_hours: float | None = None,
) -> str:
    """STOP/WARN/OK/UNKNOWN. Null burn never produces a projection-based STOP."""
    if used_percent is None:
        return "UNKNOWN"
    if hours_left is not None and hours_left <= 0:
        return "OK"
    if used_percent >= EXHAUSTED_USED:
        return "STOP"

    stop_hours, warn_hours = _window_hour_thresholds(window_hours)

    if (
        burn_per_hour is not None
        and projected_final is not None
        and projected_final >= STOP_PROJECTED
    ):
        return "STOP"
    if used_percent >= STOP_USED and hours_left is not None and hours_left > stop_hours:
        return "STOP"
    if (
        runway_hours_24h is not None
        and hours_left is not None
        and runway_hours_24h < hours_left
    ):
        return "STOP"

    if (
        burn_per_hour is not None
        and projected_final is not None
        and projected_final >= WARN_PROJECTED
    ):
        return "WARN"
    if used_percent >= WARN_USED and hours_left is not None and hours_left > warn_hours:
        return "WARN"

    return "OK"


def _empty_basis() -> dict[str, Any]:
    return {"baseline_ts": None, "interval_hours": None, "quantized": False}


def evaluate(
    samples: list[dict[str, Any]],
    now: datetime | None = None,
    *,
    providers: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc).astimezone()
    samples = without_orca_antigravity([row for row in samples if not is_retired(row)])
    by_pw = latest_ok_by_provider_window(samples)

    # A partial Gemini RPC must invalidate its previous successful reading.
    missing_agy = {key: row for key, row in latest_by_key(samples).items()
                   if key[0] == "agy" and "gemini" in key[1] and not ok_numeric(row)}
    for key in missing_agy:
        by_pw.pop(key, None)

    def cap_verdict(row, verdict):
        if not row.get("individual_cap"):
            return verdict
        reset = parse_ts(row.get("resets_at"))
        return "STOP" if reset is not None and reset > now else "UNKNOWN"

    windows: list[dict[str, Any]] = []
    for (provider, window), row in sorted(by_pw.items()):
        m = metrics_for_row(samples, row, now)
        m["verdict"] = verdict_for(
            m["used_percent"],
            m["trend_24h_pct_per_hour"],
            m["projected_final"],
            m["hours_to_reset"],
            runway_hours_24h=m["runway_hours_24h"],
            window_hours=m["window_hours"],
        )
        m["verdict"] = cap_verdict(row, m["verdict"])
        if row.get("individual_cap"):
            m["individual_cap"] = True  # a rejection, not a pace verdict (pick --explicit)
        windows.append(m)
    windows.extend({"provider": p, "window": w, "used_percent": None,
                    "verdict": "UNKNOWN", "reason": row.get("reason")}
                   for (p, w), row in missing_agy.items())

    names = list(providers) if providers is not None else list(DEFAULT_VERDICT_PROVIDERS)
    # Include any providers seen in samples that aren't in the default list
    for p, _w in (*by_pw, *missing_agy):
        if p not in names:
            names.append(p)

    verdicts: dict[str, Any] = {}
    for provider in names:
        window, row = pick_verdict_window(provider, by_pw)
        if row is None:
            verdicts[provider] = {
                "verdict": "UNKNOWN",
                "used_percent": None,
                "burn_per_hour": None,
                "trend_total_pct_per_hour": None,
                "trend_24h_pct_per_hour": None,
                "runway_hours_total": None,
                "runway_hours_24h": None,
                "hours_to_reset": None,
                "window_hours": None,
                "pace_pct_of_quota": {"total": None, "24h": None},
                "pace_pct_of_quota_total": None,
                "pace_pct_of_quota_24h": None,
                "pace_pct": None,
                "projected_final": None,
                "resets_at": None,
                "window": window,
                "basis": _empty_basis(),
                "pace": "—",
                "pace_marker": "—",
            }
            continue

        m = metrics_for_row(samples, row, now)
        v = verdict_for(
            m["used_percent"],
            m["trend_24h_pct_per_hour"],
            m["projected_final"],
            m["hours_to_reset"],
            runway_hours_24h=m["runway_hours_24h"],
            window_hours=m["window_hours"],
        )
        v = cap_verdict(row, v)
        verdicts[provider] = {
            "verdict": v,
            "used_percent": m["used_percent"],
            "burn_per_hour": m["trend_24h_pct_per_hour"],
            "trend_total_pct_per_hour": m["trend_total_pct_per_hour"],
            "trend_24h_pct_per_hour": m["trend_24h_pct_per_hour"],
            "runway_hours_total": m["runway_hours_total"],
            "runway_hours_24h": m["runway_hours_24h"],
            "hours_to_reset": m["hours_to_reset"],
            "window_hours": m["window_hours"],
            "pace_pct_of_quota": m["pace_pct_of_quota"],
            "pace_pct_of_quota_total": m["pace_pct_of_quota_total"],
            "pace_pct_of_quota_24h": m["pace_pct_of_quota_24h"],
            "pace_pct": m["pace_pct"],
            "projected_final": m["projected_final"],
            "resets_at": m["resets_at"],
            "window": m["window"],
            "basis": m["basis"],
            "pace": m["pace"],
            "pace_marker": m["pace_marker"],
        }

    return {
        "ts": now.isoformat(timespec="seconds"),
        "verdicts": verdicts,
        "windows": windows,
    }


SPAWN_SKIP = frozenset({"STOP", "WARN"})
DEFAULT_PICK_CANDIDATES = ("grok", "claude", "codex")
_SPAWN_SKIP_WINDOWS = frozenset({
    "overage_credits", "credits_balance", "credit_grant", "unknown", "—",
})


def _spawn_windows(
    windows: list[dict[str, Any]],
    provider: str,
    allow: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Week/month (and week_*) rows only. A green 5h window must not hide a STOP week.

    ``allow`` further limits which of those windows count (gemini-flash vs argon,
    opus vs fable). It never re-admits a 5h window.
    """
    out: list[dict[str, Any]] = []
    for row in windows:
        if row.get("provider") != provider:
            continue
        name = str(row.get("window") or "")
        if name.startswith("5h") or name in _SPAWN_SKIP_WINDOWS:
            continue
        if allow is not None and name not in allow:
            continue
        out.append(row)
    return out


def _matching_5h_names(allow: tuple[str, ...] | None) -> frozenset[str] | None:
    if allow is None:
        return None
    names: set[str] = set()
    for name in allow:
        if name == "week":
            names.add("5h")
        elif name.startswith("week_"):
            names.add("5h_" + name[len("week_"):])
        elif name.startswith("5h"):
            names.add(name)
    return frozenset(names)


def _is_active_5h(row: dict[str, Any]) -> bool:
    if row.get("verdict") == "UNKNOWN":
        return False
    hrs = row.get("hours_to_reset")
    return not (hrs is not None and float(hrs) <= 0)


def _spawn_5h_windows(
    windows: list[dict[str, Any]],
    provider: str,
    allow: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Active, known 5h (and 5h_*) rows matching ``allow``."""
    allowed = _matching_5h_names(allow)
    out: list[dict[str, Any]] = []
    for row in windows:
        if row.get("provider") != provider:
            continue
        name = str(row.get("window") or "")
        if not name.startswith("5h"):
            continue
        if allowed is not None and name not in allowed:
            continue
        if _is_active_5h(row):
            out.append(row)
    return out


def _five_hour_summary(active_5h: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not active_5h:
        return None
    h5 = max(active_5h, key=lambda w: float(w.get("used_percent") or 0))
    return {
        "window": h5.get("window"),
        "used_percent": h5.get("used_percent"),
        "verdict": h5.get("verdict"),
        "hours_to_reset": h5.get("hours_to_reset"),
    }


def _skipped_row(name: str, worst: dict[str, Any]) -> dict[str, Any]:
    used = worst.get("used_percent")
    win = worst.get("window")
    verdict = worst.get("verdict")
    pct = f" {used}%" if used is not None else ""
    reason = f"{win} {verdict}{pct}"
    hrs = worst.get("hours_to_reset")
    if str(win or "").startswith("5h") and hrs is not None and float(hrs) > 0:
        reason += f" (resets in {format_duration_hours(float(hrs))})"
    row: dict[str, Any] = {
        "harness": name,
        "verdict": verdict,
        "window": win,
        "used_percent": used,
        "reason": reason,
    }
    if str(win or "").startswith("5h") and hrs is not None:
        row["hours_to_reset"] = hrs
    return row


def pick_harness(
    result: dict[str, Any],
    *,
    candidates: tuple[str, ...] | list[str] = DEFAULT_PICK_CANDIDATES,
    prefer: str | None = None,
    explicit: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """Choose a spawn harness that is not STOP/WARN on any week/month or active 5h window.

    Petr, 16 Sep 2026: "make baton to pick the agent who isn't at limit / close to it.
    Grok in this case." WARN counts as close. UNKNOWN is not OK. Prefer is used only
    when that candidate is still OK.

    ``explicit`` names harnesses Petr asked for; they win over the advice unless
    really over. A result of ``evaluate_accounts`` is judged login by login
    (see ``_pick_accounts``).
    """
    if explicit or result.get("accounts") is not None:
        return _pick_accounts(result, candidates=candidates, prefer=prefer, explicit=explicit)
    windows = list(result.get("windows") or [])
    skipped: list[dict[str, Any]] = []
    ok: list[dict[str, Any]] = []
    for name in candidates:
        provider, allow = HARNESS_SPEC.get(name, (name, None))
        rel = _spawn_windows(windows, provider, allow)
        if not rel or (allow and not set(allow).issubset(w["window"] for w in rel)):
            skipped.append({"harness": name, "verdict": "UNKNOWN", "reason": "no samples"})
            continue
        active_5h = _spawn_5h_windows(windows, provider, allow)
        bad = [w for w in (*rel, *active_5h) if w.get("verdict") != "OK"]
        if bad:
            worst = max(
                bad,
                key=lambda w: (_VERDICT_RANK.get(str(w.get("verdict")), 0), float(w.get("used_percent") or 0)),
            )
            skipped.append(_skipped_row(name, worst))
            continue
        head = max(rel, key=lambda w: float(w.get("used_percent") or 0))
        entry: dict[str, Any] = {
            "harness": name,
            "verdict": head.get("verdict") or "OK",
            "window": head.get("window"),
            "used_percent": head.get("used_percent"),
        }
        h5 = _five_hour_summary(active_5h)
        if h5 is not None:
            entry["five_hour"] = h5
        ok.append(entry)
    chosen: dict[str, Any] | None = None
    if prefer:
        chosen = next((row for row in ok if row["harness"] == prefer), None)
    if chosen is None and ok:
        chosen = min(ok, key=lambda row: (
            float(row.get("used_percent") or 0),
            float((row.get("five_hour") or {}).get("used_percent") or 0),
        ))
    return {
        "harness": None if chosen is None else chosen["harness"],
        "chosen": chosen,
        "ok": ok,
        "skipped": skipped,
        "prefer": prefer,
        "ts": result.get("ts"),
    }


# ---------------------------------------------------------------------------
# Every login, banked resets, explicit instructions (Petr, 29 Nov 2026):
# "TAKE MY EXPLICIT INSTRUCTIONS OVER THE 'ADVICE'" · "TAKE THE RESETS INTO
# ACCOUNT" · "MAKE SURE IT LOOKS AT ALL ACCOUNTS NOT JUST ONE".
# ---------------------------------------------------------------------------
ACCOUNT_FRESH = timedelta(hours=6)  # another login's older reading is no reading (advice.FRESH)


def _resets_text(count: int) -> str:
    return f"{count} reset{'s' if count != 1 else ''} banked"


def verdict_with_resets(
    verdict: str,
    used_percent: float | None,
    resets_banked: int,
    *,
    individual_cap: bool = False,
) -> tuple[str, str | None]:
    """(verdict, reason) once the banked resets of that login and window count.

    A usable reset turns a pace/projection STOP or WARN into OK ("3 resets banked").
    At 100% used the window stays closed, but the reason says "use a reset" instead
    of a plain STOP. An individual cap is a rejection, not a pace verdict: a reset
    does not lift it. No reset, OK or UNKNOWN: unchanged, reason None.
    """
    count = int(resets_banked or 0)
    if count <= 0 or individual_cap or verdict not in SPAWN_SKIP or used_percent is None:
        return verdict, None
    if float(used_percent) >= EXHAUSTED_USED:
        return "STOP", f"use a reset ({_resets_text(count)})"
    return "OK", _resets_text(count)


def _group_account_samples(
    samples: list[dict[str, Any]],
    account_of_fn: Any,
) -> dict[tuple[str, str | None], list[dict[str, Any]]]:
    named = {row.get("provider") for row in samples if account_of_fn(row)}
    groups: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for row in samples:
        provider = row.get("provider")
        if not isinstance(provider, str):
            continue
        account = account_of_fn(row)
        if account is None and provider in named:
            continue  # anonymous legacy rows are not a login (quick_table, advice)
        groups.setdefault((provider, account), []).append(row)
    return groups


def _annotate_account_windows(
    windows: list[dict[str, Any]],
    provider: str,
    account: str | None,
    label: str | None,
    *,
    primary: bool,
    latest: dict[tuple[str, str], dict[str, Any]],
    own_credits: list[dict[str, Any]],
    now: datetime,
    usable_credits_fn: Any,
) -> None:
    for w in windows:
        w["account"], w["account_label"] = account, label
        if w.get("verdict") == "UNKNOWN":
            continue
        seen = parse_ts((latest.get((provider, str(w.get("window")))) or {}).get("ts"))
        age = None if seen is None else _epoch(now) - _epoch(seen)
        if not primary and w.get("hours_to_reset") == 0:
            w["verdict"], w["reason"] = "UNKNOWN", "refresh due"
            continue
        if primary and w.get("hours_to_reset") == 0 and age is not None and age > 86400.0:
            w["verdict"], w["reason"] = "UNKNOWN", "refresh due"
            continue
        if not primary and age is not None and age > ACCOUNT_FRESH.total_seconds():
            w["verdict"] = "UNKNOWN"
            w["reason"] = f"reading {format_duration_hours(age / 3600.0)} old"
            continue
        banked = len(usable_credits_fn(own_credits, provider, str(w.get("window")), now=now)) if own_credits else 0
        if banked:
            w["resets_banked"] = banked
        verdict, reason = verdict_with_resets(
            str(w.get("verdict")), w.get("used_percent"), banked,
            individual_cap=bool(w.get("individual_cap")),
        )
        if reason:
            w["pace_verdict"], w["verdict"], w["reason"] = w.get("verdict"), verdict, reason


def _account_best_key(block: dict[str, Any]) -> tuple:
    active_5h = [
        w for w in block.get("windows") or ()
        if str(w.get("window") or "").startswith("5h") and _is_active_5h(w)
    ]
    five_rank = max((_VERDICT_RANK.get(str(w.get("verdict")), 0) for w in active_5h), default=0)
    eff_rank = max(_VERDICT_RANK.get(str(block.get("verdict")), 3), five_rank)
    five_used = max((float(w.get("used_percent") or 0) for w in active_5h), default=0.0)
    return (
        eff_rank,
        float(block.get("used_percent") or 0),
        five_used,
        -int(block.get("resets_banked") or 0),
        not block.get("primary"),
    )


def evaluate_accounts(
    samples: list[dict[str, Any]],
    credit_rows: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    *,
    labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    """``evaluate`` for every login, with its banked resets counted.

    ``samples`` hold every account (``load_samples(all_accounts=True)``),
    ``credit_rows`` come from ``storage.load_reset_credits``, ``labels`` map a
    login email to its short name. Adds ``accounts``: one block per
    (provider, login) with its own verdict and ``windows``. ``verdicts`` and
    ``windows`` keep the ``evaluate`` shape and describe each provider's best
    login, so a provider reads STOP only when every login does.

    Another login counts only with a reading newer than ACCOUNT_FRESH and a
    reset still ahead; otherwise it is UNKNOWN. The primary login keeps the
    ``evaluate`` judgement, as before.
    """
    from ai_quotas.accounts import account_of, primary_accounts
    from ai_quotas.reset_credits import usable_credits

    now = now or datetime.now(UTC).astimezone()
    samples = without_orca_antigravity([row for row in samples if not is_retired(row)])
    credit_rows = list(credit_rows or [])
    names = {str(k).lower(): str(v) for k, v in (labels or {}).items()}
    primaries = primary_accounts(samples)
    groups = _group_account_samples(samples, account_of)

    blocks: list[dict[str, Any]] = []
    for (provider, account), rows in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        if _is_cancelled(provider, account):
            continue
        one = evaluate(rows, now=now, providers=[provider])
        windows = [w for w in one["windows"] if w.get("provider") == provider]
        if not windows:
            continue  # no quota reading (a balance-only provider): as in ``evaluate``
        primary = account is None or account == primaries.get(provider)
        label = names.get(account or "") or account
        own_credits = [c for c in credit_rows
                       if c.get("provider") == provider and account_of(c) == account]
        _annotate_account_windows(
            windows, provider, account, label,
            primary=primary, latest=latest_ok_by_provider_window(rows),
            own_credits=own_credits, now=now, usable_credits_fn=usable_credits,
        )
        head = dict(one["verdicts"].get(provider) or {})
        match = next((w for w in windows if w.get("window") == head.get("window")), None)
        if match is not None:
            for key in ("verdict", "reason", "pace_verdict", "resets_banked", "individual_cap"):
                if key in match:
                    head[key] = match[key]
        blocks.append({
            **head, "provider": provider, "account": account, "label": label,
            "primary": primary, "windows": windows,
        })

    result = evaluate([], now=now)  # UNKNOWN rows for the built-in providers with no login
    for provider in dict.fromkeys(block["provider"] for block in blocks):
        best = min((b for b in blocks if b["provider"] == provider), key=_account_best_key)
        result["verdicts"][provider] = {
            k: v for k, v in best.items() if k not in {"windows", "provider", "primary"}
        }
        result["windows"].extend(best["windows"])
    result["accounts"] = blocks
    return result


def _really_over(
    windows: list[dict[str, Any]],
    active_5h: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> str | None:
    """Why a harness Petr named still cannot run, else None.

    Really over = an individual cap, 100% weekly used with no reset banked, or
    an active 5h window at 100% used / individual cap (banked weekly resets do
    not lift a 5h limit). A pace or projection verdict is advice and never
    blocks an explicit instruction.
    """
    for w in (*windows, *active_5h):
        is_5h = str(w.get("window") or "").startswith("5h")
        hrs = w.get("hours_to_reset")
        eta = f" (resets in {format_duration_hours(float(hrs))})" if is_5h and hrs is not None and float(hrs) > 0 else ""
        if w.get("individual_cap") and w.get("verdict") == "STOP":
            return f"{w.get('window')} individual cap{eta}"
        used = w.get("used_percent")
        if used is not None and float(used) >= EXHAUSTED_USED and (is_5h or not w.get("resets_banked")):
            suffix = "" if is_5h else ", no reset banked"
            return f"{w.get('window')} 100% used{suffix}{eta}"
    return None


def _is_cancelled(provider: str, account: str | None) -> bool:
    try:
        from ai_quotas.config import is_cancelled_account

        return is_cancelled_account(provider, account)
    except Exception:
        return False


def _pick_never() -> dict[str, dict[str, str]]:
    try:
        from ai_quotas.config import pick_never
        return pick_never()
    except Exception:
        return {}


def _judge_login(
    name: str,
    provider: str,
    allow: tuple[str, ...] | None,
    label: str | None,
    primary: bool,
    wins: list[dict[str, Any]],
    barred: str | None,
    is_named: bool,
) -> tuple[tuple, bool, dict[str, Any]]:
    one = pick_harness({"windows": wins}, candidates=(name,))
    usable = bool(one["ok"])
    row = dict((one["ok"] or one["skipped"])[0])
    row["account"] = label
    if barred:
        # Not his to spend, whatever its windows say; naming the harness does not open it.
        row.pop("five_hour", None)
        row.update(verdict="NEVER", reason=f"never picked: {barred}", pick_never=True)
        return (True, True, 9, 9, 0.0, 0.0, 0, True), False, row
    rel = _spawn_windows(wins, provider, allow)
    active_5h = _spawn_5h_windows(wins, provider, allow)
    head = next((w for w in (*rel, *active_5h) if w.get("window") == row.get("window")), {})
    banked = max((int(w.get("resets_banked") or 0) for w in rel), default=0)
    if banked:
        row["resets_banked"] = banked
    if usable:
        relaxed = [f"{w.get('window')} pace {w.get('pace_verdict')}, {w.get('reason')}"
                   for w in rel if w.get("pace_verdict") and w.get("reason")]
        if relaxed:
            row["note"] = " · ".join(relaxed)
    elif head.get("reason"):
        row["reason"] = f"{row.get('reason')} · {head['reason']}"
    overridden = False
    has_unknown_rel = not rel or any(w.get("verdict") == "UNKNOWN" for w in rel)
    if not usable and is_named and row.get("verdict") != "UNKNOWN" and not has_unknown_rel:
        over = _really_over(rel, active_5h)
        if over is None:
            usable = overridden = True
            row["explicit"] = True
            row["note"] = "explicit; advice says " + str(row.pop("reason", None) or row.get("verdict"))
        else:
            row["reason"] = f"{row.get('reason')} · really over: {over}"
    rank = 0 if overridden else _VERDICT_RANK.get(str(row.get("verdict")), 3)
    five_h_rank = max((_VERDICT_RANK.get(str(w.get("verdict")), 0) for w in active_5h), default=0)
    five_h_used = max((float(w.get("used_percent") or 0) for w in active_5h), default=0.0)
    order = (
        not usable, overridden, rank, five_h_rank,
        float(row.get("used_percent") or 0), five_h_used, -banked, not primary,
    )
    return order, usable, row


def _pick_accounts(
    result: dict[str, Any],
    *,
    candidates: tuple[str, ...] | list[str],
    prefer: str | None,
    explicit: tuple[str, ...] | list[str] | None,
) -> dict[str, Any]:
    """``pick_harness`` over every login, the harnesses Petr named first.

    One row per harness: its login with the most left; ``accounts`` on that row
    lists every login judged. ``account`` is the label when known, else the email.
    A named harness is returned unless really over; its pace verdict stays on the
    row (``verdict`` + ``note``) and the answer carries ``advice_overridden_by``.
    """
    named = [str(n) for n in (explicit or ()) if n]
    blocks = result.get("accounts")
    never_all = _pick_never()
    ok: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for name in dict.fromkeys([*named, *candidates]):
        provider, allow = HARNESS_SPEC.get(name, (name, None))
        never = never_all.get(provider, {})
        if blocks is None:
            logins = [(None, True, list(result.get("windows") or []), None)]
        else:
            logins = [
                (b.get("label") or b.get("account"), bool(b.get("primary")), list(b.get("windows") or []),
                 never.get(str(b.get("account") or "").lower()))
                for b in blocks if b.get("provider") == provider
            ] or [(None, True, [], None)]
        judged = [
            _judge_login(name, provider, allow, label, primary, wins, barred, name in named)
            for label, primary, wins, barred in logins
        ]
        _order, usable, best = min(judged, key=lambda item: item[0])
        best = dict(best)
        if blocks is not None:
            best["accounts"] = [{k: v for k, v in row.items() if k != "harness"} for _o, _u, row in judged]
        (ok if usable else skipped).append(best)

    chosen: dict[str, Any] | None = None
    for name in named:
        chosen = next((row for row in ok if row["harness"] == name), None)
        if chosen is not None:
            break
    if chosen is None and prefer:
        chosen = next((row for row in ok if row["harness"] == prefer), None)
    if chosen is None and ok:
        chosen = min(ok, key=lambda row: (
            float(row.get("used_percent") or 0),
            float((row.get("five_hour") or {}).get("used_percent") or 0),
        ))
    out: dict[str, Any] = {
        "harness": None if chosen is None else chosen["harness"],
        "chosen": chosen,
        "ok": ok,
        "skipped": skipped,
        "prefer": prefer,
        "ts": result.get("ts"),
    }
    if named:
        out["explicit"] = named
    if chosen is not None and chosen.get("explicit"):
        out["advice_overridden_by"] = "explicit"
    return out


def orca_antigravity_hidden(samples: list[dict[str, Any]]) -> bool:
    """True when a private agy sample is ok, so Orca's antigravity duplicate should hide.

    Public installs with no ok agy row keep that panel.
    """
    return any(
        row.get("provider") == "agy" and row.get("status") == "ok" for row in samples
    )


def without_orca_antigravity(
    rows: list[dict[str, Any]],
    samples: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Drop provider ``antigravity`` when ``samples`` (default: ``rows``) has an ok agy row."""
    source = rows if samples is None else samples
    if not orca_antigravity_hidden(source):
        return rows
    return [row for row in rows if row.get("provider") != "antigravity"]


def verdicts(
    samples: list[dict[str, Any]] | None = None,
    *,
    path: str | Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate STOP/WARN/OK for each provider (lib surface)."""
    if samples is None:
        samples = load_samples(path)
    return evaluate(samples, now=now)


def exit_code(result: dict[str, Any]) -> int:
    labels = [v.get("verdict") for v in result.get("verdicts", {}).values()]
    if any(x == "STOP" for x in labels):
        return 2
    if any(x == "WARN" for x in labels):
        return 1
    return 0


def _normalize_period_end(resets_at: str | None) -> str:
    if not resets_at:
        return "no_reset"
    dt = parse_ts(resets_at)
    if dt is None:
        return str(resets_at)
    return dt.replace(microsecond=0).isoformat()


def history_from_samples(
    samples: list[dict[str, Any]],
    *,
    sparse_below: int = HISTORY_SPARSE_BELOW,
) -> dict[str, Any]:
    """Group ok samples by (provider, window, resets_at) → peak used per period."""
    clusters: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in samples:
        if not ok_numeric(row):
            continue
        provider = row.get("provider")
        window = row.get("window")
        if not isinstance(provider, str) or not isinstance(window, str):
            continue
        if window in {"unknown", "worst"}:
            continue
        resets = row.get("resets_at")
        period_key = _normalize_period_end(
            resets if isinstance(resets, str) else None
        )
        key = (provider, window, period_key)
        try:
            pct = float(row["used_percent"])
        except (TypeError, ValueError):
            continue
        bucket = clusters.get(key)
        if bucket is None:
            clusters[key] = {
                "provider": provider,
                "window": window,
                "period_end": period_key if period_key != "no_reset" else None,
                "peak_used_percent": pct,
                "samples_n": 1,
                "first_ts": row.get("ts"),
                "last_ts": row.get("ts"),
            }
        else:
            bucket["peak_used_percent"] = max(bucket["peak_used_percent"], pct)
            bucket["samples_n"] += 1
            ts = row.get("ts")
            if isinstance(ts, str):
                if bucket["first_ts"] is None or ts < bucket["first_ts"]:
                    bucket["first_ts"] = ts
                if bucket["last_ts"] is None or ts > bucket["last_ts"]:
                    bucket["last_ts"] = ts

    periods: list[dict[str, Any]] = []
    for bucket in clusters.values():
        n = int(bucket["samples_n"])
        bucket["sparse"] = n < sparse_below
        periods.append(bucket)

    def sort_key(p: dict[str, Any]) -> tuple:
        return (
            p.get("provider") or "",
            p.get("window") or "",
            p.get("period_end") or "",
        )

    periods.sort(key=sort_key)

    avg_map: dict[tuple[str, str], list[float]] = {}
    for p in periods:
        key = (str(p["provider"]), str(p["window"]))
        avg_map.setdefault(key, []).append(float(p["peak_used_percent"]))

    averages: list[dict[str, Any]] = []
    for (provider, window), peaks in sorted(avg_map.items()):
        averages.append(
            {
                "provider": provider,
                "window": window,
                "avg_peak_used_percent": sum(peaks) / len(peaks),
                "periods_n": len(peaks),
            }
        )

    return {
        "periods": periods,
        "averages": averages,
        "sparse_below": sparse_below,
    }


def history(
    samples: list[dict[str, Any]] | None = None,
    *,
    path: str | Path | None = None,
) -> dict[str, Any]:
    if samples is None:
        samples = load_samples(path)
    return history_from_samples(samples)


def print_history(history_data: dict[str, Any]) -> None:
    periods = history_data.get("periods") or []
    averages = history_data.get("averages") or []
    sparse_below = history_data.get("sparse_below", HISTORY_SPARSE_BELOW)

    print("\n  QUOTA HISTORY — peak used % per reset period\n")
    print(
        f"  {'provider':<11} {'window':<18} {'period end':<28} "
        f"{'peak used':>9}  {'n':>4}  flag"
    )
    print(
        f"  {'─' * 11} {'─' * 18} {'─' * 28} "
        f"{'─' * 9}  {'─' * 4}  {'─' * 8}"
    )
    if not periods:
        print("  (no ok samples with usable windows yet)")
    for p in periods:
        pend = p.get("period_end") or "—"
        if isinstance(pend, str) and len(pend) > 28:
            pend = pend[:25] + "..."
        peak = p.get("peak_used_percent")
        peak_s = f"{float(peak):6.1f}%" if peak is not None else "     —"
        flag = "sparse" if p.get("sparse") else ""
        print(
            f"  {str(p.get('provider')):<11} {str(p.get('window')):<18} {pend:<28} "
            f"{peak_s:>9}  {int(p.get('samples_n') or 0):>4}  {flag}"
        )

    print()
    print("  Average peak utilization (mean of period peaks):")
    if not averages:
        print("  (none yet)")
    for a in averages:
        print(
            f"  · you use on average {a['avg_peak_used_percent']:.0f}% of your "
            f"{a['provider']} {a['window']}  ({a['periods_n']} period(s))"
        )
    print()
    print(
        f"  sparse = fewer than {sparse_below} samples in that period "
        "(history still thin; regular sampler cadence will fill this in)."
    )
    print()


def print_pretty(result: dict[str, Any]) -> None:
    """Human table: used + burn/need rates + verdict (same dialect as ai-quotas)."""
    ts = result.get("ts") or ""
    print(f"\n  QUOTA WATCHDOG — used + burn/need  (as of {ts})\n")
    print(
        f"  {'vendor':<8} {'window':<18} {'used':>6}  "
        f"{'resets':>10}  "
        f"{'burn 24h':>{_RATE_COL}}  {'need rem':>{_RATE_COL}}  "
        f"{'burn tot':>{_RATE_COL}}  {'need avg':>{_RATE_COL}}  verdict"
    )
    print(
        f"  {'─' * 8} {'─' * 18} {'─' * 6}  "
        f"{'─' * 10}  "
        f"{'─' * _RATE_COL}  {'─' * _RATE_COL}  "
        f"{'─' * _RATE_COL}  {'─' * _RATE_COL}  {'─' * 7}"
    )

    windows = list(result.get("windows") or [])
    windows = [
        w
        for w in windows
        if str(w.get("window") or "") not in _NON_QUOTA_WINDOWS
    ]
    seen_providers = {w.get("provider") for w in windows}
    provider_order = list(DEFAULT_VERDICT_PROVIDERS)
    for name in result.get("verdicts", {}):
        if name not in provider_order:
            provider_order.append(name)
    for name in provider_order:
        if name not in seen_providers:
            v = (result.get("verdicts") or {}).get(name) or {}
            windows.append(
                {
                    "provider": name,
                    "window": v.get("window") or "—",
                    "used_percent": None,
                    "hours_to_reset": None,
                    "window_hours": None,
                    "trend_24h_pct_per_hour": None,
                    "trend_total_pct_per_hour": None,
                    "verdict": v.get("verdict") or "UNKNOWN",
                }
            )

    order = {p: i for i, p in enumerate(provider_order)}
    windows.sort(
        key=lambda w: (order.get(str(w.get("provider")), 9), str(w.get("window") or ""))
    )

    last_provider = None
    for w in windows:
        provider = str(w.get("provider") or "?")
        window = str(w.get("window") or "?")
        label = provider if provider != last_provider else ""
        last_provider = provider

        used = w.get("used_percent")
        used_s = f"{float(used):5.1f}%" if used is not None else "     —"
        reset_s = format_duration_hours(w.get("hours_to_reset"))
        bn = burn_need_from_metrics(w)
        wh = bn["window_hours"]
        burn_24h_s = format_rate_cell(bn["burn_24h"], window_hours=wh)
        need_rem_s = format_rate_cell(bn["need_rem"], window_hours=wh)
        burn_tot_s = format_rate_cell(bn["burn_tot"], window_hours=wh)
        need_avg_s = format_rate_cell(bn["need_avg"], window_hours=wh)
        verdict = w.get("verdict") or "—"

        print(
            f"  {label:<8} {window:<18} {used_s}  "
            f"{reset_s:>10}  "
            f"{burn_24h_s}  {need_rem_s}  "
            f"{burn_tot_s}  {need_avg_s}  {verdict}"
        )

    print()
    print("  used = percent USED.  burn 24h ↔ need rem · burn tot ↔ need avg.")
    print(
        "  need rem = rate to spend remaining by reset; "
        "need avg = even-spend over full window."
    )
    print(
        "  units = %/h (≤12h windows) or %/d (week/month).  JSON still has pace/runway."
    )
    print("  Canonical table: ai-quotas.  This view is for verdict debugging.")
    print()


def print_pretty_accounts(result: dict[str, Any]) -> None:
    """``verdicts --pretty`` for ``evaluate_accounts``: one block per login."""
    ts = result.get("ts") or ""
    print(f"\n  QUOTA VERDICTS — every account, banked resets counted  (as of {ts})\n")
    blocks = list(result.get("accounts") or [])
    order = {p: i for i, p in enumerate(DEFAULT_VERDICT_PROVIDERS)}
    blocks.sort(key=lambda b: (order.get(str(b.get("provider")), 9), str(b.get("provider")),
                               not b.get("primary"), str(b.get("label") or "")))
    for block in blocks:
        provider = str(block.get("provider") or "?")
        label, account = block.get("label"), block.get("account")
        who = "login not reported" if not account else str(label) if label == account else f"{label} ({account})"
        head = f"  {provider} · {who}"
        if block.get("primary") and account:
            head += " · primary"
        barred = _pick_never().get(provider, {}).get(str(account or "").lower())
        if barred:
            head += f" · never picked: {barred}"
        windows = [w for w in block.get("windows") or []
                   if str(w.get("window") or "") not in _NON_QUOTA_WINDOWS]
        stale = {str(w.get("reason")) for w in windows
                 if w.get("verdict") == "UNKNOWN" and w.get("reason")}
        if windows and all(w.get("verdict") == "UNKNOWN" for w in windows):
            print(f"{head} — UNKNOWN{': ' + ', '.join(sorted(stale)) if stale else ''}")
            continue
        print(head)
        for w in sorted(windows, key=lambda w: str(w.get("window") or "")):
            used = w.get("used_percent")
            used_s = f"{float(used):5.1f}%" if used is not None else "     —"
            bn = burn_need_from_metrics(w) if w.get("verdict") != "UNKNOWN" else {}
            wh = bn.get("window_hours")
            burn_s = format_rate_cell(bn.get("burn_24h"), window_hours=wh)
            need_s = format_rate_cell(bn.get("need_rem"), window_hours=wh)
            verdict = str(w.get("verdict") or "—")
            reason = str(w.get("reason") or "")
            if reason.startswith("use a reset"):
                verdict, reason = reason, f"{verdict}: 100% used"
            elif w.get("pace_verdict"):
                reason = f"{reason} (pace {w['pace_verdict']})"
            print(
                f"    {str(w.get('window') or '?'):<18} {used_s}  "
                f"{format_duration_hours(w.get('hours_to_reset')):>10}  "
                f"{burn_s}  {need_s}  {verdict}{'  · ' + reason if reason else ''}"
            )
    judged = {b.get("provider") for b in blocks}
    for name, row in (result.get("verdicts") or {}).items():
        if name not in judged:
            print(f"  {name} — {row.get('verdict') or 'UNKNOWN'}: no samples")
    print()
    print("  columns: window · used · resets in · burn 24h · need rem · verdict.")
    print("  A banked reset turns a pace STOP/WARN into OK; at 100% used the row says use a reset.")
    print("  Another login's reading older than 6h, or past its reset, is UNKNOWN.  ai-quotas -r refreshes.")
    print()
