"""Urgent fast-burn-no-reset detection and multi-surface dispatch.

Petr, 12 Dec 2026: «Only thing you can report urgently (to petrlavrovurgent /
calm notifications / notch banner etc) is that we have a strong trend and will
burn through quota very quickly and there's no reset bundled / upcoming».
"""

from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from ai_quotas import advice_pools, core, notify
from ai_quotas.accounts import account_of, normalize_account
from ai_quotas.alert_text import head, pct, when
from ai_quotas.quota_pressure import BURN_STOP_PACE, finite
from ai_quotas.reset_credits import usable_credits

URGENT_MIN_PACE_PCT = BURN_STOP_PACE
URGENT_MAX_RUNWAY_HOURS = 18.0
URGENT_MIN_USED_PCT = 30.0
URGENT_MIN_HOURS_TO_RESET = 24.0
URGENT_MIN_SHORTFALL_HOURS = 12.0
SHORT_LOOKBACK = timedelta(hours=4)
SHORT_MIN_HOURS = 1.0
SHORT_MIN_DELTA = 15.0
EXHAUSTED_SHORT_BURN = 5.0

_SKIP_WINDOWS = frozenset({
    "overage_credits", "credits_balance", "credit_grant", "unknown", "credits", "free_daily", "—",
})

QUOTAS_URL = "https://home.tail845ace.ts.net/quotas/"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
CALM_NOTIFY_PY = Path.home() / "calm/framework/tools/calm-notifications/notify.py"
WIDGET_PEEK_PY = Path.home() / "calm/raw/widget/peek.py"
RAW_QUOTE = (
    "Only thing you can report urgently (to petrlavrovurgent / calm notifications / "
    "notch banner etc) is that we have a strong trend and will burn through quota "
    "very quickly and there's no reset bundled / upcoming"
)
RAW_QUOTE_SOURCE = "agy:822c24fb-7705-4334-8a4d-aad3178bdc07"


def _is_primary_window(window: str) -> bool:
    return bool(window) and window not in _SKIP_WINDOWS and not window.startswith("5h")


def _is_barred(provider: str, account: str | None) -> bool:
    if core._is_cancelled(provider, account):
        return True
    norm = normalize_account(account)
    if not norm:
        return False
    barred = core._pick_never().get(provider) or {}
    return norm in {k.lower() for k in barred}


def _reset_iso(value: Any) -> str | None:
    dt = core.parse_ts(value) if isinstance(value, str) else None
    if dt is None:
        return None
    dt = dt.replace(tzinfo=dt.tzinfo or UTC).astimezone(UTC)
    return datetime.fromtimestamp(round(dt.timestamp() / 60) * 60, UTC).isoformat()


def _family(provider: str, window: str) -> str:
    if provider == "claude" and window in {"week", "week_fable"}:
        return "week"
    if provider == "agy" and window.startswith("week_gemini"):
        return "week_gemini"
    return window


def banked_resets_for_pool(
    provider: str,
    account: str | None,
    window: str,
    credit_rows: list[dict[str, Any]],
    now: datetime,
    banked_map: dict[tuple[str, str | None, str], list[datetime | None]] | None = None,
) -> int:
    """Count unexpired banked resets covering ``(provider, account, window)``."""
    norm = normalize_account(account)
    bmap = banked_map if banked_map is not None else advice_pools.banked(credit_rows, now)
    scopes = (window, "week") if window != "week" else ("week",)
    map_count = sum(len(bmap.get((provider, norm, scope)) or ()) for scope in scopes)
    acct_credits = [
        row for row in credit_rows
        if row.get("provider") == provider and (norm is None or account_of(row) == norm)
    ]
    usable = usable_credits(acct_credits, provider, window, now=now)
    return max(map_count, len(usable))


def effective_burn_metrics(
    acct_samples: list[dict[str, Any]],
    row: dict[str, Any],
    now: datetime,
) -> dict[str, float | None]:
    """Combine 24h trend and sustained 4h burst rate for one evaluated window."""
    provider = str(row.get("provider") or "")
    window = str(row.get("window") or "")
    used = row.get("used_percent")
    win_h = row.get("window_hours")
    burn_24h = row.get("trend_24h_pct_per_hour")
    latest = core.latest_ok_by_provider_window(acct_samples).get((provider, window))
    burn_4h: float | None = None
    if latest is not None:
        rate, basis = core.trend_from_samples(
            acct_samples, provider, window, latest, now, lookback=SHORT_LOOKBACK,
        )
        interval = basis.get("interval_hours")
        if (
            finite(rate) and rate > 0
            and finite(interval) and interval >= SHORT_MIN_HOURS
            and rate * interval >= SHORT_MIN_DELTA
        ):
            burn_4h = float(rate)
    rates = [float(x) for x in (burn_24h, burn_4h) if finite(x) and float(x) > 0]
    burn = max(rates) if rates else None
    pace = core.pace_pct_of_quota(burn, win_h)
    runway = core.runway_hours(float(used), burn) if finite(used) else None
    return {"burn_per_hour": burn, "burn_4h": burn_4h, "pace_pct": pace, "runway_hours": runway}


def _urgent_item_payload(
    row: dict[str, Any], *, account: str | None, metrics: dict[str, float | None], reset_iso: str,
) -> dict[str, Any]:
    provider = str(row.get("provider") or "")
    window = str(row.get("window") or "")
    used = float(row["used_percent"])
    pace = float(metrics["pace_pct"] or 0.0)
    runway = float(metrics["runway_hours"] or 0.0)
    family = _family(provider, window)
    acct_key = normalize_account(account) or "primary"
    return {
        "kind": "urgent_burn",
        "provider": provider,
        "account": account,
        "window": window,
        "severity": "STOP",
        "used_percent": used,
        "remaining": max(0.0, 100.0 - used),
        "hours_to_reset": float(row["hours_to_reset"]),
        "burn_per_hour": metrics["burn_per_hour"],
        "pace_pct": pace,
        "pace": core.format_pace_label(pace),
        "runway_hours": runway,
        "projected_final": row.get("projected_final"),
        "resets_at": reset_iso,
        "resets_available": 0,
        "fingerprint": f"urgent_burn:{provider}:{acct_key}:{family}:{reset_iso}",
    }


def _evaluate_urgent_row(
    acct_samples: list[dict[str, Any]],
    row: dict[str, Any],
    *,
    account: str | None,
    credit_rows: list[dict[str, Any]],
    banked_map: dict[tuple[str, str | None, str], list[datetime | None]],
    now: datetime,
) -> dict[str, Any] | None:
    provider, window = str(row.get("provider") or ""), str(row.get("window") or "")
    if row.get("individual_cap") or core.is_retired(row) or not _is_primary_window(window):
        return None
    used, hours_left, reset_iso = row.get("used_percent"), row.get("hours_to_reset"), _reset_iso(row.get("resets_at"))
    if not (finite(used) and finite(hours_left) and reset_iso):
        return None
    metrics = effective_burn_metrics(acct_samples, row, now)
    burn_4h, pace, runway = metrics["burn_4h"], metrics["pace_pct"], metrics["runway_hours"]
    if float(used) < URGENT_MIN_USED_PCT:
        return None
    if float(used) >= 100.0 and not (finite(burn_4h) and float(burn_4h) >= EXHAUSTED_SHORT_BURN):
        return None
    if not (finite(pace) and float(pace) >= URGENT_MIN_PACE_PCT):
        return None
    if not (finite(runway) and float(runway) <= URGENT_MAX_RUNWAY_HOURS):
        return None
    if float(hours_left) <= URGENT_MIN_HOURS_TO_RESET or float(hours_left) - float(runway) < URGENT_MIN_SHORTFALL_HOURS:
        return None
    if banked_resets_for_pool(provider, account, window, credit_rows, now, banked_map) > 0:
        return None
    return _urgent_item_payload(row, account=account, metrics=metrics, reset_iso=reset_iso)


def urgent_burn_items(
    all_samples: list[dict[str, Any]],
    credit_rows: list[dict[str, Any]] | None = None,
    *,
    now: datetime,
) -> list[dict[str, Any]]:
    """Return urgent fast-burn-no-reset items across all active, eligible accounts."""
    moment = now.replace(tzinfo=now.tzinfo or UTC)
    cleaned = core.without_orca_antigravity([r for r in all_samples if not core.is_retired(r)])
    credits = list(credit_rows or [])
    banked_map = advice_pools.banked(credits, moment)
    groups = core._group_account_samples(cleaned, account_of)
    best: dict[tuple[str, str | None, str], dict[str, Any]] = {}
    for (provider, account), rows in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        if _is_barred(provider, account):
            continue
        evaluated = core.evaluate(rows, now=moment, providers=[provider])
        for wrow in evaluated.get("windows") or []:
            item = _evaluate_urgent_row(
                rows, wrow, account=account, credit_rows=credits, banked_map=banked_map, now=moment,
            )
            if item is None:
                continue
            key = (provider, account, _family(provider, item["window"]))
            prev = best.get(key)
            if prev is None or (item["runway_hours"], -item["pace_pct"]) < (prev["runway_hours"], -prev["pace_pct"]):
                best[key] = item
    return list(best.values())


def format_urgent_burn(
    item: dict[str, Any], *, logins: dict[str, set[str]], tz: tzinfo,
) -> tuple[str, str, list[str]]:
    """(title, visible line, fold details) for one urgent fast-burn item."""
    title = head("fast quota burn", str(item.get("provider") or ""), item.get("account"), logins)
    runway = core.format_duration_hours(item.get("runway_hours"))
    rate = float(item.get("burn_per_hour") or 0.0)
    pace_pct = float(item.get("pace_pct") or 0.0)
    visible = f"{pct(item.get('remaining'))} left · empty in ~{runway} ({rate:.1f}%/h, {pace_pct:.0f}% pace)"
    refresh_in = core.format_duration_hours(item.get("hours_to_reset"))
    fold = [
        f"no banked reset · next refresh in {refresh_in}",
        f"refresh {when(item.get('resets_at'), tz)}" if item.get("resets_at") else "",
    ]
    return title, visible, [line for line in fold if line]


def urgent_plain_text(item: dict[str, Any], *, logins: dict[str, set[str]], tz: tzinfo) -> str:
    title, visible, fold = format_urgent_burn(item, logins=logins, tz=tz)
    lines = [title, visible]
    if fold:
        lines.append(fold[0])
    return "\n".join(lines)


def _run_tool(argv: list[str], *, script: Path, timeout: int) -> str:
    if not script.is_file():
        return "skip"
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"error:{exc}"
    if proc.returncode == 0:
        return "sent"
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()
    return f"error:{tail[-1][:200]}" if tail else f"error:exit {proc.returncode}"


def _calm_notify_argv(item: dict[str, Any], *, title: str, detail: str, left: str) -> list[str]:
    return [
        sys.executable, str(CALM_NOTIFY_PY), "event",
        "--source", "ai-quotas", "--key", "urgent-burn",
        "--occurrence", str(item.get("fingerprint") or ""),
        "--title", f"{title} ({left} left)", "--detail", detail,
        "--action", f"Open Quotas|{QUOTAS_URL}", "--preview-url", QUOTAS_URL,
        "--preview-title", "AI Quotas Dashboard", "--project", "p-ai-quotas",
        "--code-path", str(PROJECT_ROOT), "--raw-quote", RAW_QUOTE,
        "--raw-quote-source", RAW_QUOTE_SOURCE, "--urgency", "now",
    ]


def dispatch_urgent_burn(
    item: dict[str, Any], *, text: str, title: str, detail: str, urgent_sender: Any = None,
) -> dict[str, str]:
    """Dispatch an urgent burn alert to @petrlavrovurgent, Calm Notifications, and notch banner."""
    if not notify.alerts_enabled():
        return {"telegram_urgent": "skip", "calm_notify": "skip", "notch_banner": "skip"}
    left = pct(item.get("remaining"))
    tg_sender = urgent_sender if urgent_sender is not None else notify.send_urgent
    notch_argv = [
        sys.executable, str(WIDGET_PEEK_PY), f"{title} · {left} left", "Open Quotas",
        "--icon", "flame.fill", "--actionable", "--open", QUOTAS_URL, "--seconds", "60",
    ]
    return {
        "telegram_urgent": tg_sender(text),
        "calm_notify": _run_tool(_calm_notify_argv(item, title=title, detail=detail, left=left), script=CALM_NOTIFY_PY, timeout=15),
        "notch_banner": _run_tool(notch_argv, script=WIDGET_PEEK_PY, timeout=10),
    }


def urgent_overall_status(results: dict[str, str]) -> str:
    values = list(results.values())
    if any(v == "sent" for v in values):
        return "sent"
    if all(v == "skip" for v in values):
        return "skip"
    return next((v for v in values if v != "skip"), "skip")
