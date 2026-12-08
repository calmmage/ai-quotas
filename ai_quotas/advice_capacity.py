"""Absolute work-capacity estimates for quota advice from subscription costs and usage stats."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ai_quotas import core, subscriptions

WEEKS_PER_MONTH = 720.0 / 168.0
MIN_BURN_FOR_DAYS = 1.0  # %/day floor below which "~days left" is noise


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _google_billing(account: str | None) -> dict[str, Any] | None:
    if not account:
        return None
    try:
        from ai_quotas.config import google_ai_billing

        return google_ai_billing(account)
    except Exception:
        return None


def resolve_subscription_usd(
    provider: str,
    account: str | None,
    plan: str | None,
    *,
    today: str,
    sub_config: dict | None = None,
) -> tuple[float | None, float | None, str]:
    """Return ``(monthly_usd, weekly_usd, price_kind)`` where ``price_kind`` is paid|free|unpriced."""
    monthly: float | None = None
    weekly: float | None = None
    if provider == "agy":
        billing = _google_billing(account)
        if billing:
            if billing.get("cancelled") is True:
                return 0.0, 0.0, "free"
            valid_before = billing.get("valid_before")
            expired = isinstance(valid_before, str) and bool(valid_before) and today >= valid_before
            price = billing.get("monthly_usd")
            if not expired and isinstance(price, (int, float)) and not isinstance(price, bool):
                monthly = float(price)
        if monthly is None:
            sub = subscriptions.resolve("agy", plan, sub_config)
            raw = sub.get("monthly_usd")
            monthly = float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None
        if monthly is None:
            return None, None, "unpriced"
        if monthly <= 0:
            return 0.0, 0.0, "free"
        return monthly, monthly / WEEKS_PER_MONTH, "paid"

    sub = subscriptions.resolve(provider, plan, sub_config)
    raw = sub.get("monthly_usd")
    if raw is None or isinstance(raw, bool):
        return None, None, "unpriced"
    monthly = float(raw)
    if monthly <= 0:
        return 0.0, 0.0, "free"
    weekly = subscriptions.allocation_value(sub, 168.0)
    if weekly is None:
        weekly = monthly / WEEKS_PER_MONTH
    return monthly, float(weekly), "paid"


def history_burn_per_day(
    history: list[dict[str, Any]],
    window: str,
    now: datetime,
) -> tuple[float | None, float, float]:
    """Return ``(avg_pct_per_day, total_burn_pct, span_days)`` from positive deltas in ``history``."""
    del now  # kept in signature for windowing alignment with callers
    pts: list[tuple[datetime, float]] = []
    for row in history:
        if row.get("window") != window or not core.ok_numeric(row):
            continue
        ts = core.parse_ts(row.get("ts"))
        if ts is None:
            continue
        pts.append((_aware(ts), float(row["used_percent"])))
    if len(pts) < 2:
        return None, 0.0, 0.0
    pts.sort(key=lambda item: item[0])
    total_delta = 0.0
    prev = pts[0][1]
    for _, used in pts[1:]:
        if used > prev:
            total_delta += used - prev
        prev = used
    span_days = max(1.0, (pts[-1][0] - pts[0][0]).total_seconds() / 86400.0)
    if total_delta < MIN_BURN_FOR_DAYS:
        return None, total_delta, span_days
    return total_delta / span_days, total_delta, span_days


def format_days(days: float) -> str:
    if days < 1.0:
        return f"~{max(1, round(days * 24))}h"
    if days < 10.0:
        return f"~{days:.1f}d"
    if days < 100.0:
        return f"~{days:.0f}d"
    return "~99+d"


def format_usd(amount: float) -> str:
    if amount <= 0:
        return "$0"
    if amount < 1.0:
        return "<$1"
    return f"${round(amount)}"


def pool_capacity(
    pool: dict[str, Any],
    *,
    banked_count: int,
    today: str,
    sub_config: dict | None = None,
) -> dict[str, Any]:
    """Estimate current & banked USD value and work-days left at Petr's historical pace."""
    monthly_usd, weekly_usd, price_kind = resolve_subscription_usd(
        str(pool["provider"]), pool.get("account"), pool.get("plan"),
        today=today, sub_config=sub_config,
    )
    left = float(pool["left"])
    current_usd = (left / 100.0) * weekly_usd if weekly_usd is not None else None
    banked_usd = banked_count * weekly_usd if weekly_usd is not None else None
    total_usd = (
        current_usd + banked_usd
        if current_usd is not None and banked_usd is not None
        else None
    )

    hist_burn = pool.get("hist_burn_per_day")
    if isinstance(hist_burn, (int, float)) and hist_burn >= MIN_BURN_FOR_DAYS:
        work_days_current: float | None = left / float(hist_burn)
        work_days_total: float | None = (left + 100.0 * banked_count) / float(hist_burn)
        daily_usd: float | None = (float(hist_burn) / 100.0) * weekly_usd if weekly_usd is not None else None
    else:
        work_days_current = work_days_total = daily_usd = None

    days_str = format_days(work_days_total) if work_days_total is not None else ""
    if price_kind == "paid" and current_usd is not None and banked_usd is not None and total_usd is not None:
        cur_s = f"~{format_usd(current_usd)}"
        tot_s = f"~{format_usd(total_usd)}"
        usd_split = f"{cur_s}+{format_usd(banked_usd)}" if banked_count > 0 else cur_s
        label_full = f"{usd_split} {days_str}".strip()
        label_total = f"{tot_s} {days_str}".strip()
        label_usd = tot_s
        text_inline = ", ".join(part for part in (usd_split, days_str) if part)
    elif price_kind == "free":
        label_full = label_total = label_usd = text_inline = "free"
    elif days_str:
        label_full = label_total = label_usd = text_inline = days_str
    else:
        label_full = label_total = label_usd = text_inline = ""

    return {
        "monthly_usd": monthly_usd,
        "weekly_usd": weekly_usd,
        "price_kind": price_kind,
        "current_usd": round(current_usd, 2) if current_usd is not None else None,
        "banked_usd": round(banked_usd, 2) if banked_usd is not None else None,
        "total_usd": round(total_usd, 2) if total_usd is not None else None,
        "daily_usd": round(daily_usd, 2) if daily_usd is not None else None,
        "hist_burn_per_day": round(float(hist_burn), 2) if hist_burn is not None else None,
        "work_days_current": round(work_days_current, 2) if work_days_current is not None else None,
        "work_days_total": round(work_days_total, 2) if work_days_total is not None else None,
        "label_full": label_full,
        "label_total": label_total,
        "label_usd": label_usd,
        "text_inline": text_inline,
    }


def portfolio_capacity(
    pools: list[dict[str, Any]],
    resets: dict[tuple[str, str | None, str], list[Any]],
    *,
    pick_never_map: dict[str, dict[str, str]],
    main_windows: dict[str, str],
) -> dict[str, Any]:
    """Aggregate absolute capacity across non-barred main pools without double-counting secondary pools."""
    del resets  # already reflected in each pool["capacity"]
    current_usd = 0.0
    banked_usd = 0.0
    total_usd = 0.0
    avg_daily_usd = 0.0
    priced_accounts = 0
    free_accounts = 0
    unpriced_accounts = 0

    for pool in pools:
        prov = str(pool["provider"])
        if pool.get("window") != main_windows.get(prov):
            continue
        acc = (pool.get("account") or "").lower()
        if acc and acc in pick_never_map.get(prov, {}):
            continue
        cap = pool.get("capacity") or {}
        kind = cap.get("price_kind")
        if kind == "paid":
            priced_accounts += 1
            current_usd += float(cap.get("current_usd") or 0.0)
            banked_usd += float(cap.get("banked_usd") or 0.0)
            total_usd += float(cap.get("total_usd") or 0.0)
            avg_daily_usd += float(cap.get("daily_usd") or 0.0)
        elif kind == "free":
            free_accounts += 1
        else:
            unpriced_accounts += 1

    work_days_current = current_usd / avg_daily_usd if avg_daily_usd > 0 else None
    work_days_total = total_usd / avg_daily_usd if avg_daily_usd > 0 else None
    return {
        "current_usd": round(current_usd, 2),
        "banked_usd": round(banked_usd, 2),
        "total_usd": round(total_usd, 2),
        "avg_daily_usd": round(avg_daily_usd, 2),
        "work_days_current": round(work_days_current, 2) if work_days_current is not None else None,
        "work_days_total": round(work_days_total, 2) if work_days_total is not None else None,
        "priced_accounts": priced_accounts,
        "free_accounts": free_accounts,
        "unpriced_accounts": unpriced_accounts,
    }


def format_portfolio_summary(cap: dict[str, Any], *, short: bool = False) -> str:
    """Format top-level absolute capacity summary for full (120+) or compact (80) view."""
    if not cap or not cap.get("priced_accounts"):
        return ""
    cur = format_usd(float(cap.get("current_usd") or 0.0))
    banked = float(cap.get("banked_usd") or 0.0)
    tot = format_usd(float(cap.get("total_usd") or 0.0))
    days = cap.get("work_days_total")
    daily = float(cap.get("avg_daily_usd") or 0.0)

    if short:
        head = f"~{cur} + {format_usd(banked)} banked = ~{tot}" if banked >= 1 else f"~{tot}"
        return f"{head} ({format_days(float(days))})" if days is not None else head

    head = (
        f"~{cur} now + ~{format_usd(banked)} banked = ~{tot} total"
        if banked >= 1
        else f"~{cur} left"
    )
    if days is not None and daily > 0:
        return f"{head} · {format_days(float(days))} at your ~{format_usd(daily)}/d 30d pace"
    return head
