"""Read stored quota pools, Claude 5h windows, and unexpired banked reset credits."""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any

from ai_quotas import claude_reset_store, core
from ai_quotas.accounts import account_of
from ai_quotas.advice_capacity import history_burn_per_day
from ai_quotas.advice_render import OUT_LEFT
from ai_quotas.reset_credits import summarize

POOLS = {
    ("claude", "week"): "Claude",
    ("claude", "week_fable"): "Claude Fable",
    ("codex", "week"): "Codex",
    ("grok", "week"): "Grok",
    ("agy", "week_gemini_pro"): "Gemini",
}
ADVICE_WINDOWS: tuple[tuple[str, str], ...] = (*POOLS.keys(), ("claude", "5h"))
MAIN = {"claude": "week", "codex": "week", "grok": "week", "agy": "week_gemini_pro"}
FRESH = timedelta(hours=6)
EXHAUST_MARGIN = 0.8
IDLE_USED = 1.0
FIVE_HOUR_TIGHT_LEFT = 20.0


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def labels() -> dict[str, str]:
    """Short account names: env JSON, overridden by config ``[account_labels]``."""
    out: dict[str, str] = {}
    try:
        raw = json.loads(os.getenv("AI_QUOTAS_ACCOUNT_LABELS_JSON") or "{}")
        out.update({str(k).lower(): str(v) for k, v in raw.items()})
    except (ValueError, AttributeError):
        pass
    try:
        from ai_quotas.config import account_labels

        out.update(account_labels())
    except Exception:
        pass
    return out


def pick_never_map() -> dict[str, dict[str, str]]:
    try:
        from ai_quotas.config import pick_never

        return pick_never()
    except Exception:
        return {}


def is_cancelled(provider: str, account: str | None) -> bool:
    try:
        from ai_quotas.config import is_cancelled_account

        return is_cancelled_account(provider, account)
    except Exception:
        return False


def _read_five_hour(
    latest: dict[tuple[str, str], dict[str, Any]],
    history: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any] | None:
    row = latest.get(("claude", "5h"))
    ts = core.parse_ts(row.get("ts")) if row else None
    age = (now - _aware(ts)) if ts else None
    hours = core.hours_until(row.get("resets_at"), now) if row else None
    if not (row and core.ok_numeric(row) and age is not None and age <= FRESH and hours):
        return None
    used = float(row["used_percent"])
    left = max(0.0, 100.0 - used)
    metrics = core.metrics_for_row(history, row, now)
    raw_burn = metrics.get("trend_24h_pct_per_hour")
    if not isinstance(raw_burn, (int, float)):
        raw_burn = metrics.get("trend_total_pct_per_hour")
    burn_h = max(0.0, float(raw_burn)) if isinstance(raw_burn, (int, float)) else None
    gone = (left / burn_h) if (burn_h is not None and burn_h > 0) else None
    blocked = left <= OUT_LEFT
    tight = (
        blocked
        or left <= FIVE_HOUR_TIGHT_LEFT
        or (gone is not None and gone < float(hours) * EXHAUST_MARGIN and left < 50.0)
    )
    return {
        "used": used,
        "left": left,
        "hours": float(hours),
        "resets_at": row.get("resets_at"),
        "burn_per_hour": burn_h,
        "gone_hours": gone,
        "blocked": blocked,
        "tight": tight,
    }


def read_pools(samples: list[dict[str, Any]], now: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(pools with a fresh reading, accounts whose main pool has none)."""
    named = {r.get("provider") for r in samples if account_of(r)}
    cancelled: dict[tuple[str, str | None], bool] = {}
    groups: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for row in samples:
        provider = row.get("provider")
        if provider not in MAIN:
            continue
        account = account_of(row)
        if account is None and provider in named:
            continue
        key = (provider, account)
        is_off = cancelled.get(key)
        if is_off is None:
            is_off = is_cancelled(provider, account)
            cancelled[key] = is_off
        if is_off:
            continue
        groups.setdefault(key, []).append(row)

    names = labels()
    pools: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    week_ago = now - timedelta(days=7)
    for (provider, account), history in groups.items():
        latest = core.latest_by_key(history)
        label = names.get((account or "").lower()) or (account or "?").split("@")[0]
        five_hour = _read_five_hour(latest, history, now) if provider == "claude" else None
        for (prov, window), title in POOLS.items():
            if prov != provider:
                continue
            row = latest.get((provider, window))
            ts = core.parse_ts(row.get("ts")) if row else None
            age = (now - _aware(ts)) if ts else None
            hours = core.hours_until(row.get("resets_at"), now) if row else None
            if not (row and core.ok_numeric(row) and age is not None and age <= FRESH and hours):
                if MAIN[provider] == window:
                    missing.append({
                        "provider": provider, "account": account, "label": label,
                        "title": title, "age_hours": age.total_seconds() / 3600 if age else None,
                    })
                continue
            used = float(row["used_percent"])
            metrics = core.metrics_for_row(history, row, now)
            burn = metrics.get("trend_24h_pct_per_hour")
            burn = max(0.0, float(burn)) if isinstance(burn, (int, float)) else None
            peak = max(
                (float(r["used_percent"]) for r in history
                 if r.get("window") == window and core.ok_numeric(r)
                 and (t := core.parse_ts(r.get("ts"))) and _aware(t) >= week_ago),
                default=used,
            )
            left = max(0.0, 100.0 - used)
            hist_burn, _, _ = history_burn_per_day(history, window, now)
            pools.append({
                "provider": provider, "account": account, "label": label, "window": window, "title": title,
                "plan": row.get("plan"), "used": used, "left": left, "hours": hours,
                "burn_per_day": burn * 24 if burn is not None else None,
                "hist_burn_per_day": hist_burn,
                "need_per_day": left / hours * 24,
                "lost": max(0.0, left - (burn or 0.0) * hours),
                "idle": peak < IDLE_USED,
                "resets_at": row.get("resets_at"),
                "five_hour": five_hour,
            })
    return pools, missing


def _append_claude_web_resets(
    account: str,
    rows: list[dict[str, Any]],
    now: datetime,
    out: dict[tuple[str, str | None, str], list[datetime | None]],
) -> bool:
    inv = claude_reset_store.inventory_from_rows(account, rows, now=now)
    if not inv.get("checked_at"):
        return False
    for group in inv.get("groups") or []:
        scope = str(group.get("scope") or "week")
        exp = core.parse_ts(group.get("expires_at"))
        exp_aw = _aware(exp) if exp else None
        if exp_aw is not None and exp_aw <= now:
            continue
        for _ in range(int(group.get("count") or 0)):
            out.setdefault(("claude", account, scope), []).append(exp_aw)
    return True


def banked(credit_rows: list[dict[str, Any]], now: datetime) -> dict[tuple[str, str | None, str], list[datetime | None]]:
    """Per login and quota window, expiry of each unexpired banked reset, soonest first."""
    cancelled: dict[tuple[str, str | None], bool] = {}
    by_login: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for row in credit_rows:
        prov, acc = str(row.get("provider")), account_of(row)
        key = (prov, acc)
        is_off = cancelled.get(key)
        if is_off is None:
            is_off = is_cancelled(prov, acc)
            cancelled[key] = is_off
        if not is_off:
            by_login.setdefault(key, []).append(row)

    out: dict[tuple[str, str | None, str], list[datetime | None]] = {}
    for (provider, account), rows in by_login.items():
        if is_cancelled(provider, account):
            continue
        if provider == "claude" and account and _append_claude_web_resets(account, rows, now, out):
            continue
        block = summarize(rows, now=now).get(provider) or {}
        if not block.get("available") or block.get("status") not in {"available", "stale", "error"}:
            continue
        for credit in block.get("credits") or []:
            scope = str(credit.get("scope") or "week")
            exp = core.parse_ts(credit.get("expires_at"))
            exp_aw = _aware(exp) if exp else None
            if exp_aw is None or exp_aw > now:
                out.setdefault((provider, account, scope), []).append(exp_aw)

    for expiries in out.values():
        expiries.sort(key=lambda e: e or datetime.max.replace(tzinfo=UTC))
    return out
