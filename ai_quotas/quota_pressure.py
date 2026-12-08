"""Priority and burn thresholds for quota summaries and notifications."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from ai_quotas import core

LOW_QUOTA_LEFT = 25.0
BURN_WARN_PACE = 300.0
BURN_STOP_PACE = 500.0
BURN_RESERVE_FACTOR = 0.5


def is_weekly_pool(provider: str, window: Any) -> bool:
    return window == "week" or provider == "claude" and window == "week_fable"


def finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)


def fast_burn(row: dict) -> bool:
    pace = row.get("pace_pct_of_quota_24h")
    return finite(pace) and pace >= BURN_WARN_PACE


def needs_attention(row: dict) -> bool:
    return 100 - row["used_percent"] <= LOW_QUOTA_LEFT or fast_burn(row) or burn_notification_severity(row) is not None


def burn_notification_severity(row: dict) -> str | None:
    used, hours, window_hours = (row.get(key) for key in ("used_percent", "hours_to_reset", "window_hours"))
    if not all(finite(v) for v in (used, hours, window_hours)) or hours <= 0 or window_hours <= 0:
        return None
    if core.parse_ts(row.get("resets_at")) is None:
        return None
    remaining = 100.0 - used
    threshold = 100.0 * BURN_RESERVE_FACTOR * min(1.0, hours / window_hours)
    if remaining > threshold:
        return None
    if remaining <= 0:
        return "STOP"
    pace = row.get("pace_pct")
    if finite(pace):
        if pace >= BURN_STOP_PACE:
            return "STOP"
        if pace >= BURN_WARN_PACE:
            return "WARN"
    return None


def limiting_weekly_pool(rows: Iterable[dict]) -> dict | None:
    def priority(row: dict) -> tuple:
        severity = {"STOP": 2, "WARN": 1}.get(burn_notification_severity(row), 0)
        used = row["used_percent"]
        pace = row.get("pace_pct_of_quota_24h")
        projected = row.get("projected_final")
        runs_out = finite(projected) and projected >= 100
        return severity, used >= 100, needs_attention(row), runs_out, used, pace if finite(pace) else 0

    return max((row for row in rows if finite(row.get("used_percent"))), key=priority, default=None)
