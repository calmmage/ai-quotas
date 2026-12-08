"""Render one account's subscription headroom and recent burn for a CLI footer."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

from ai_quotas import core
from ai_quotas.accounts import account_of, normalize_account
from ai_quotas.active_agents import active_agent_count
from ai_quotas.quota_pressure import (
    burn_notification_severity, fast_burn, is_weekly_pool, limiting_weekly_pool, needs_attention,
)


def local_login(provider: str) -> str | None:
    """Read the active CLI's local identity, without probing or changing its login."""
    home = Path.home()
    if provider == "claude":
        from ai_quotas.adapters.claude import home_email

        config = os.getenv("CLAUDE_CONFIG_DIR")
        if config:
            return home_email(Path(config).expanduser())
        return home_email(home / ".claude") or home_email(home)
    if provider == "codex":
        from ai_quotas.adapters.codex import home_email

        return home_email(Path(os.getenv("CODEX_HOME") or home / ".codex").expanduser())

    from ai_quotas.adapters.grok import _auth_account

    config = Path(os.getenv("GROK_HOME") or home / ".grok").expanduser()
    return _auth_account(config / "auth.json")


def _live_claude_week(payload: dict, now: datetime) -> dict | None:
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return None
    limit = limits.get("seven_day")
    if not isinstance(limit, dict):
        return None
    used, reset = limit.get("used_percentage"), limit.get("resets_at")
    if type(used) not in (int, float) or not 0 <= used <= 100:
        return None
    if type(reset) not in (int, float) or not now.timestamp() < reset < 4_102_444_800:
        return None
    return {
        "provider": "claude", "window": "week", "status": "ok", "used_percent": used,
        "resets_at": datetime.fromtimestamp(reset, timezone.utc).isoformat(), "ts": now.isoformat(),
    }


def _cached_window(row: dict | None, now: datetime) -> dict | None:
    if row is None or not core.ok_numeric(row):
        return None
    used = float(row["used_percent"])
    if used < 0 or not math.isfinite(used):
        return None
    observed = core.parse_ts(row.get("ts"))
    if observed is None or not 0 <= now.timestamp() - core._epoch(observed) <= core.FALLBACK_OK.total_seconds():
        return None
    hours_left = core.hours_until(row.get("resets_at"), now)
    return row if hours_left is None or hours_left > 0 else None


def render(
    provider: str, account: str | None, samples: list[dict], now: datetime,
    *, payload: dict | None = None, width: int = 80, color: bool = False, agents: int | None = None,
) -> str:
    history = [
        {**row, "ts": datetime.fromtimestamp(core._epoch(ts), timezone.utc).isoformat()}
        for row in samples
        if account and row.get("provider") == provider and account_of(row) == account
        and is_weekly_pool(provider, row.get("window"))
        and (ts := core.parse_ts(row.get("ts"))) is not None and core._epoch(ts) <= now.timestamp()
    ]
    latest = {key: _cached_window(row, now) for key, row in core.latest_by_key(history).items()}
    if provider == "claude" and (live := _live_claude_week(payload or {}, now)):
        latest[(provider, "week")] = live
    pools = [core.metrics_for_row(history, row, now) for row in latest.values() if row]
    quota = limiting_weekly_pool(pools)
    # Petr, 24 Nov 2026: «если осталось 0 по фейблу, пиши "only Opus столько-то"».
    # Fable out, the all-models week pool still open: show that pool as Opus headroom.
    only_opus = False
    if provider == "claude" and quota and quota["window"] == "week_fable" and quota["used_percent"] >= 100:
        rest = limiting_weekly_pool(row for row in pools if row["window"] != "week_fable")
        if rest is not None and rest["used_percent"] < 100:
            quota, only_opus = rest, True

    count = f"{agents} active" if agents is not None else ""
    if quota is None or not (only_opus or needs_attention(quota)):
        out = count if len(count) <= width else ""
    else:
        remaining = f"{max(0, 100 - quota['used_percent']):.0f}%"
        scoped = provider == "claude" and quota["window"] == "week_fable"
        prefix = "only Opus" if only_opus else "Fable" if scoped else "quota left"
        base = f"{prefix} {remaining}"
        rate = quota["trend_24h_pct_per_hour"]
        rate_text = f"{rate:.1f}pp/h" if rate is not None and rate >= 0.05 else ""
        hours = quota["hours_to_reset"]
        reset = ""
        if hours:
            duration = math.ceil(hours) if hours >= 1 else max(hours, 1 / 60)
            reset = f"reset {core.format_duration_hours(duration)}"

        combined = len(base) + (3 + len(count) if count else 0)
        if combined > width:
            base = f"Opus {remaining}" if only_opus else f"Fable {remaining}" if scoped else f"{remaining} left"
        if len(base) > width:
            return count if len(count) <= width else ""
        available = width - len(base)
        if count and len(count) + 3 <= available:
            available -= len(count) + 3
        else:
            count = ""
        if rate_text and len(rate_text) + 3 <= available:
            available -= len(rate_text) + 3
            if color and fast_burn(quota) and burn_notification_severity(quota) == "STOP":
                rate_text = f"\033[31m{rate_text}\033[90m"
        else:
            rate_text = ""
        if reset and len(reset) + 1 <= available:
            base += f" {reset}"
        out = " · ".join(part for part in (base, rate_text, count) if part)
    return f"\033[90m{out}\033[0m" if color and out else out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=("claude", "codex", "grok"))
    parser.add_argument("--account", help="Use this sampled login email")
    parser.add_argument("--native", action="store_true", help="Read the CLI footer payload from stdin")
    parser.add_argument("--width", type=int, default=80)
    parser.add_argument("--color", action="store_true")
    args = parser.parse_args()
    account_override = normalize_account(args.account)
    if args.account is not None and account_override is None:
        parser.error("--account requires a login email")
    now = datetime.now(timezone.utc)
    payload: Any = {}
    if args.native:
        try:
            payload = json.load(sys.stdin)
        except ValueError:
            pass
    try:
        account = account_override or local_login(args.provider)
    except (OSError, ValueError, AttributeError):
        account = None
    try:
        samples = core.load_samples(all_accounts=True, since=now - core.TREND_24H_LOOKBACK) if account else []
    except (OSError, sqlite3.Error, ValueError):
        samples = []
    print(render(args.provider, account, samples, now,
                 payload=payload if isinstance(payload, dict) else {},
                 width=args.width, color=args.color or sys.stdout.isatty(), agents=active_agent_count()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
