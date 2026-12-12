"""Bundled routine quota alerts + urgent fast-burn-no-reset alerts.

Routine events (burn warnings/stops, spare quota before reset, expiring credits,
quota refreshes) are recorded as structured entries in ``<data_dir>/alert-log.jsonl``
for comprehensive next-day delivery in ``morning.py``. Only fast-burn-no-reset
emergencies dispatch immediately via ``urgent_burn.py``. State lives in
``<data_dir>/alert-state.json``. Fail-open.
"""

from __future__ import annotations

import json
import math
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ai_quotas import advice_pools, core
from ai_quotas.accounts import account_of, normalize_account, primary_accounts
from ai_quotas.alert_report import build_log_entry
from ai_quotas.alert_text import (
    alert_card,
    alert_parts,
    format_alert,
    format_refresh,
    local_tz,
    logins_by_app,
    plain,
    refresh_card,
    refresh_parts,
)
from ai_quotas.notify import (
    CAPTION_LIMIT,
    ping_role,
    send_card,
    send_telegram,
    send_telegram_photo,
    send_urgent,
)
from ai_quotas.notify import (
    send_email as send_email,
)
from ai_quotas.paths import data_dir, samples_path
from ai_quotas.quota_pressure import burn_notification_severity, is_weekly_pool, limiting_weekly_pool
from ai_quotas.reset_check import trigger_for_sent_resets, trigger_reset_count_check
from ai_quotas.reset_credits import (
    EXPIRING_SOON,
    burn_relaxation,
    usable_credits,
)
from ai_quotas.reset_credits import (
    parse_ts as parse_credit_ts,
)
from ai_quotas.reset_notifications import reset_items, reset_marker
from ai_quotas.storage import load_reset_credits
from ai_quotas.urgent_burn import (
    _is_barred,
    banked_resets_for_pool,
    dispatch_urgent_burn,
    format_urgent_burn,
    urgent_burn_items,
    urgent_overall_status,
    urgent_plain_text,
)

SPARE_2D_HOURS = 48.0
SPARE_1D_HOURS = 24.0
SPARE_HALF = 50.0
SPARE_QUARTER = 25.0
STATE_NAME = "alert-state.json"
LOG_NAME = "alert-log.jsonl"
_SESSION_WINDOWS = ("5h",)
_SKIP_WINDOWS = frozenset({
    "overage_credits", "credits_balance", "credit_grant", "unknown", "credits", "free_daily", "—",
})
_AGY_BUCKET_WINDOWS = frozenset({"week_gemini_pro"})
_NESTED = {("claude", "week_fable"): "week"}
_STATE_STR_KEYS = ("morning", "morning_album", "bundle_cursor", "weekly_sanity")


def state_path(override: str | Path | None = None) -> Path:
    return Path(override).expanduser() if override is not None else data_dir() / STATE_NAME


def load_state(path: str | Path | None = None) -> dict[str, Any]:
    p = state_path(path)
    if not p.is_file():
        return {"sent": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"sent": {}}
    if not isinstance(data, dict):
        return {"sent": {}}
    out: dict[str, Any] = {"sent": data["sent"] if isinstance(data.get("sent"), dict) else {}}
    for key in _STATE_STR_KEYS:
        if isinstance(data.get(key), str):
            out[key] = data[key]
    return out


def save_state(state: dict[str, Any], path: str | Path | None = None) -> None:
    p = state_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"sent": dict(state.get("sent") or {})}
    for key in _STATE_STR_KEYS:
        if isinstance(state.get(key), str):
            payload[key] = state[key]
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(p)


def remaining_percent(used: float | None) -> float | None:
    return None if used is None else 100.0 - float(used)


def _is_primary_window(window: str) -> bool:
    return window not in _SKIP_WINDOWS and window not in _SESSION_WINDOWS and not window.startswith("5h")


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)


def _reset_time(value: Any) -> datetime | None:
    reset = core.parse_ts(value) if isinstance(value, str) else None
    if reset is None:
        return None
    reset = reset.replace(tzinfo=reset.tzinfo or UTC).astimezone(UTC)
    return datetime.fromtimestamp(round(reset.timestamp() / 60) * 60, UTC)


def burn_severity(row: dict[str, Any]) -> str | None:
    return burn_notification_severity(row) if _is_primary_window(str(row.get("window") or "")) else None


def _as_utc(now: datetime | None) -> datetime:
    now_dt = now or datetime.now(UTC)
    return now_dt.replace(tzinfo=UTC) if now_dt.tzinfo is None else now_dt.astimezone(UTC)


def _expiring_item(
    *, provider: str, credit_id: str, title: str | None, expires_at: str,
    hours: float, window: str = "week", account: str | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "kind": "credit_expiring", "provider": provider, "window": window, "severity": "WARN",
        "credit_id": credit_id, "title": title, "expires_at": expires_at,
        "resets_at": expires_at, "hours_to_reset": hours,
        "fingerprint": f"credit_expiring:{provider}:{credit_id}:{expires_at}",
    }
    if account:
        item["account"] = account
    return item


def _expiring_credit_items(
    credit_rows: list[dict[str, Any]] | None, now: datetime | None, now_dt: datetime, seen: set[str],
) -> list[dict[str, Any]]:
    by_pa: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for row in credit_rows or []:
        prov = row.get("provider")
        if isinstance(prov, str) and not core._is_cancelled(prov, account_of(row)):
            by_pa.setdefault((prov, account_of(row)), []).append(row)
    items: list[dict[str, Any]] = []
    for (provider, acct), rows in sorted(by_pa.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        for credit in usable_credits(rows, provider, "week", now=now):
            exp = parse_credit_ts(credit.get("expires_at"))
            if exp is None or not (timedelta(0) < (delta := exp - now_dt) <= EXPIRING_SOON):
                continue
            item = _expiring_item(
                provider=provider, credit_id=str(credit.get("credit_id") or "credit"),
                title=credit.get("title"), expires_at=str(credit["expires_at"]),
                hours=delta.total_seconds() / 3600.0, window=str(credit.get("scope") or "week"),
                account=acct,
            )
            if item["fingerprint"] not in seen:
                seen.add(item["fingerprint"])
                items.append(item)
    return items


def _expiring_grant_items(
    grant_rows: list[dict[str, Any]] | None, now_dt: datetime, seen: set[str],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for grant in grant_rows or []:
        if grant.get("window") != "credit_grant" or grant.get("status") != "ok":
            continue
        rem = grant.get("remaining")
        if isinstance(rem, (int, float)) and not rem > 0:
            continue
        exp = parse_credit_ts(grant.get("expires_at")) if isinstance(grant.get("expires_at"), str) else None
        if exp is None or not (timedelta(0) < (delta := exp - now_dt) <= EXPIRING_SOON):
            continue
        provider, acct = str(grant.get("provider") or ""), account_of(grant)
        if core._is_cancelled(provider, acct):
            continue
        item = _expiring_item(
            provider=provider, credit_id=str(grant.get("credit_id") or grant.get("title") or "grant"),
            title=str(grant.get("title") or "") or None, expires_at=str(grant["expires_at"]),
            hours=delta.total_seconds() / 3600.0, window="credit_grant", account=acct,
        )
        if item["fingerprint"] not in seen:
            seen.add(item["fingerprint"])
            items.append(item)
    return items


def _credit_expiring_items(
    credit_rows: list[dict[str, Any]] | None,
    grant_rows: list[dict[str, Any]] | None,
    now: datetime | None,
) -> list[dict[str, Any]]:
    now_dt, seen = _as_utc(now), set()
    return _expiring_credit_items(credit_rows, now, now_dt, seen) + _expiring_grant_items(grant_rows, now_dt, seen)


def _alert_rows(result: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    verdicts = result.get("verdicts") or {}
    rows: list[tuple[str, dict[str, Any]]] = []
    seen: set[tuple[str, str]] = set()
    for provider, row in verdicts.items():
        if not isinstance(row, dict) or core.is_retired({"provider": str(provider), "window": row.get("window")}):
            continue
        key = (str(provider), str(row.get("window") or ""))
        rows.append((str(provider), row))
        seen.add(key)
    agy_has_gemini = any(p == "agy" and w.startswith("week_gemini") for p, w in seen)
    for row in result.get("windows") or []:
        if not isinstance(row, dict):
            continue
        provider, window = str(row.get("provider") or ""), str(row.get("window") or "")
        if core.is_retired({"provider": provider, "window": window}):
            continue
        if provider != "agy" or window not in _AGY_BUCKET_WINDOWS or agy_has_gemini or (provider, window) in seen:
            continue
        rows.append((provider, row))
        seen.add((provider, window))
    return rows


def _fp_part(account: str | None, include_account: bool) -> str:
    norm = normalize_account(account) if include_account else None
    return f"{norm}:" if norm else ""


def _burn_candidates(provider: str, primary: dict[str, Any], windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates = [primary]
    pwin = str(primary.get("window") or "")
    if provider == "claude":
        candidates.extend(
            r for r in windows if isinstance(r, dict) and r.get("provider") == provider
            and r.get("window") != pwin and is_weekly_pool(provider, r.get("window"))
        )
    elif provider == "agy" and pwin.startswith("week_gemini"):
        candidates.extend(
            r for r in windows if isinstance(r, dict) and r.get("provider") == provider
            and r.get("window") != pwin and str(r.get("window") or "").startswith("week_gemini")
        )
    return candidates


def _burn_alert(
    provider: str, primary: dict[str, Any], windows: list[dict[str, Any]],
    credits: list[dict[str, Any]], now: datetime | None, *,
    account: str | None = None, include_account_in_fp: bool = False,
    banked_count_fn: Callable[[str, str], int] | None = None,
) -> dict[str, Any] | None:
    candidates = _burn_candidates(provider, primary, windows)
    eligible = []
    for row in candidates:
        severity = burn_severity(row)
        if severity is None:
            continue
        rwin = str(row.get("window") or "")
        available = usable_credits(credits, provider, rwin, now=now)
        banked_n = max(len(available), banked_count_fn(provider, rwin) if banked_count_fn else 0)
        left = remaining_percent(row["used_percent"])
        if left > 0 and (burn_relaxation(available, now=now) or (banked_n > 0 and not available)):
            continue
        eligible.append({**row, "severity": severity, "resets_available": banked_n})
    selected = limiting_weekly_pool(eligible)
    if selected is None:
        return None
    window = str(selected.get("window") or "")
    end = _reset_time(selected["resets_at"]).isoformat()
    if provider == "claude" and is_weekly_pool(provider, window):
        family = "week"
    elif provider == "agy" and window.startswith("week_gemini") and len(candidates) > 1:
        family = "week_gemini"
    else:
        family = window
    acct_part = _fp_part(account, include_account_in_fp)
    return {
        "kind": "burn", "provider": provider, "window": window or "week",
        "severity": selected["severity"], "remaining": remaining_percent(selected["used_percent"]),
        "used_percent": selected["used_percent"], "hours_to_reset": selected.get("hours_to_reset"),
        "pace": selected.get("pace"), "projected_final": selected.get("projected_final"),
        "resets_at": end, "resets_available": selected["resets_available"],
        "fingerprint": f"burn:{provider}:{acct_part}{family}:{end}",
        **({"account": account} if account else {}),
    }


def _spare_items(
    provider: str, row: dict[str, Any], *, reset: datetime, window: str,
    account: str | None, include_account_in_fp: bool,
) -> list[dict[str, Any]]:
    used = row.get("used_percent")
    remaining = remaining_percent(used if isinstance(used, (int, float)) else None)
    hours_left = row.get("hours_to_reset")
    if not (_finite(remaining) and 0 < remaining <= 100.0 and _finite(hours_left) and _is_primary_window(window)):
        return []
    hours = float(hours_left)
    resets_at = reset.isoformat()
    acct_part = _fp_part(account, include_account_in_fp)
    base = {
        "provider": provider, "window": window, "remaining": remaining, "used_percent": used,
        "hours_to_reset": hours_left, "pace": row.get("pace"),
        "projected_final": row.get("projected_final"), "resets_at": resets_at,
        **({"account": account} if account else {}),
    }
    out: list[dict[str, Any]] = []
    if SPARE_1D_HOURS < hours <= SPARE_2D_HOURS and remaining > SPARE_HALF:
        out.append({**base, "kind": "spare", "lead": "2d", "severity": "WARN",
                    "fingerprint": f"spare:2d:{provider}:{acct_part}{window}:{resets_at}"})
    if 0 < hours <= SPARE_1D_HOURS and remaining > SPARE_QUARTER:
        out.append({**base, "kind": "spare", "lead": "1d", "severity": "WARN",
                    "fingerprint": f"spare:1d:{provider}:{acct_part}{window}:{resets_at}"})
    return out


def items_from_evaluate(
    result: dict[str, Any], *, include_reset_soon: bool = False,
    credit_rows: list[dict[str, Any]] | None = None,
    grant_rows: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    account: str | None = None,
    include_account_in_fp: bool = False,
    include_expiring: bool = True,
    banked_count_fn: Callable[[str, str], int] | None = None,
) -> list[dict[str, Any]]:
    """Build routine alert items from ``core.evaluate`` output."""
    items: list[dict[str, Any]] = []
    for provider, row in _alert_rows(result):
        window = str(row.get("window") or "") or "week"
        burn = _burn_alert(
            provider, row, result.get("windows") or [], credit_rows or [], now,
            account=account, include_account_in_fp=include_account_in_fp, banked_count_fn=banked_count_fn,
        )
        if burn is not None:
            items.append(burn)
        reset = _reset_time(row.get("resets_at"))
        if include_reset_soon and reset is not None:
            items.extend(_spare_items(
                provider, row, reset=reset, window=window,
                account=account, include_account_in_fp=include_account_in_fp,
            ))
    if include_expiring:
        items.extend(_credit_expiring_items(credit_rows, grant_rows, now))
    return items


def _same_warning(item: dict[str, Any], sent: dict[str, Any]) -> str | None:
    end = _reset_time(item.get("resets_at"))
    raw, fp = str(item.get("resets_at") or ""), str(item["fingerprint"])
    if item.get("kind") == "reset" or end is None or not raw or not fp.endswith(raw):
        return None
    prefixes = [fp[: -len(raw)]]
    if prefixes[0] == "burn:agy:week_gemini:":
        prefixes.extend(["burn:agy:week_gemini_pro:", "burn:agy:week_gemini_flash:"])
    for key, meta in sent.items():
        if any(key.startswith(pref) for pref in prefixes) and isinstance(meta, dict):
            prior = _reset_time(meta.get("resets_at"))
            if prior is not None and abs(prior - end) <= core.RESET_TIMESTAMP_TOLERANCE:
                return key
    return None


def apply_dedupe(
    items: list[dict[str, Any]], state: dict[str, Any], *, now: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    now = now or datetime.now(UTC).astimezone()
    now = now.replace(tzinfo=now.tzinfo or UTC)
    ts = now.isoformat(timespec="seconds")
    previous: dict[str, Any] = dict(state.get("sent") or {})
    current = {str(it["fingerprint"]) for it in items}
    pruned = {
        key: meta for key, meta in previous.items()
        if isinstance(meta, dict) and (
            ((reset := _reset_time(meta.get("dedupe_until") or meta.get("resets_at"))) is not None and reset > now)
            or (reset is None and key in current)
        )
    }
    fresh, merged = [], dict(pruned)
    ranks = {"INFO": 0, "WARN": 1, "STOP": 2}
    for item in items:
        fp = str(item["fingerprint"])
        if item["kind"] == "reset":
            prefix = f"reset:{item['provider']}:{item['account']}:{item['window']}:"
            end = _reset_time(item.get("resets_at"))
            if end and any(
                key.startswith(prefix) and (prior_end := _reset_time(meta.get("resets_at")))
                and abs(end - prior_end) <= core.RESET_TIMESTAMP_TOLERANCE
                for key, meta in merged.items()
            ):
                continue
        prior = fp if fp in merged else _same_warning(item, merged)
        if prior is not None and (
            item["kind"] != "burn"
            or ranks.get(item.get("severity"), 0) <= ranks.get(merged[prior].get("severity"), 0)
        ):
            continue
        merged[fp] = {
            "ts": ts, "kind": item["kind"], "severity": item.get("severity"),
            "resets_at": item.get("resets_at"), "dedupe_until": item.get("dedupe_until"),
        }
        fresh.append(item)
    return fresh, {"sent": pruned}, {"sent": merged}


def format_message(items: list[dict[str, Any]], *, logins: dict[str, set[str]] | None = None,
                   tz: Any = None) -> str:
    zone = tz or local_tz()
    return "\n\n".join(format_alert(it, logins=logins or {}, tz=zone) for it in items)


def _drop_old_cycle(items: list[dict[str, Any]], resets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    newest: dict[tuple[str, str | None, str], datetime] = {}
    newest_pw: dict[tuple[str, str], datetime] = {}
    for it in resets:
        end = _reset_time(it.get("resets_at"))
        if end is None:
            continue
        prov, acct, win = str(it.get("provider")), normalize_account(it.get("account")), str(it.get("window"))
        if (prov, acct, win) not in newest or end > newest[(prov, acct, win)]:
            newest[(prov, acct, win)] = end
        if (prov, win) not in newest_pw or end > newest_pw[(prov, win)]:
            newest_pw[(prov, win)] = end
    out = []
    for it in items:
        if it.get("kind") in {"burn", "spare", "spare_urgent", "urgent_burn"}:
            end = _reset_time(it.get("resets_at"))
            prov, acct, win = str(it.get("provider")), normalize_account(it.get("account")), str(it.get("window"))
            later = newest.get((prov, acct, win)) if acct is not None else newest_pw.get((prov, win))
            if end is not None and later is not None and end < later - core.RESET_TIMESTAMP_TOLERANCE:
                continue
        out.append(it)
    return out


def _reset_messages(
    fresh: list[dict[str, Any]], *, logins: dict[str, set[str]], tz: Any, sent_state: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    messages: list[dict[str, Any]] = []
    silent: list[dict[str, Any]] = []
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for it in fresh:
        if it.get("kind") == "reset":
            groups.setdefault((str(it["provider"]), str(it.get("account"))), []).append(it)
    for (provider, account), group in groups.items():
        windows = {str(it.get("window")) for it in group}
        if all((provider, w) in _NESTED for w in windows):
            prefixes = tuple(f"reset:{provider}:{account}:{_NESTED[(provider, w)]}:" for w in windows)
            if any(key.startswith(prefixes) for key in sent_state):
                silent.extend(group)
                continue
        main = sorted(group, key=lambda it: (it.get("window") != "week", str(it.get("window"))))[0]
        marker = reset_marker(float(main.get("used_before_reset") or 0))
        title, visible, fold = refresh_parts(group, logins, tz)
        messages.append({
            "kind": "reset", "items": group, "provider": provider, "account": main.get("account"),
            "title": title, "visible": visible, "fold": [x for x in fold if x],
            "text": format_refresh(group, logins=logins, tz=tz, marker=marker),
            "card": refresh_card(group, logins=logins, tz=tz, marker=marker),
        })
    return messages, silent


def _messages(fresh: list[dict[str, Any]], *, logins: dict[str, set[str]], tz: Any,
              sent_state: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    messages, silent = _reset_messages(fresh, logins=logins, tz=tz, sent_state=sent_state)
    for it in fresh:
        kind = it.get("kind")
        if kind == "reset":
            continue
        if kind == "urgent_burn":
            title, visible, fold = format_urgent_burn(it, logins=logins, tz=tz)
            text = urgent_plain_text(it, logins=logins, tz=tz)
            messages.append({
                "kind": "urgent_burn", "items": [it], "provider": str(it.get("provider")),
                "account": it.get("account"), "title": title, "visible": visible,
                "fold": fold, "text": text, "plain_text": text, "card": "",
            })
            continue
        title, visible, fold = alert_parts(it, logins, tz)
        messages.append({
            "kind": kind, "items": [it], "provider": str(it.get("provider")),
            "account": it.get("account"), "title": title, "visible": visible,
            "fold": [x for x in fold if x],
            "text": format_alert(it, logins=logins, tz=tz),
            "card": alert_card(it, logins=logins, tz=tz),
        })
    return messages, silent


def log_path(state_file: str | Path | None = None) -> Path:
    return state_path(state_file).with_name(LOG_NAME)


def append_log(entries: list[dict[str, Any]], state_file: str | Path | None = None) -> bool:
    if not entries:
        return True
    p = log_path(state_file)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            for entry in entries:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"alert log error: {exc}", file=sys.stderr)
        return False
    return True


def read_log(state_file: str | Path | None = None, *, since: datetime) -> list[dict[str, Any]]:
    p = log_path(state_file)
    if not p.is_file():
        return []
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-2000:]:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = core.parse_ts(entry.get("ts")) if isinstance(entry, dict) else None
        if ts is not None and ts.replace(tzinfo=ts.tzinfo or UTC) >= since:
            out.append(entry)
    return out


def deliver_message(text: str, photo: bytes | None, card: str = "") -> str:
    if photo is not None and len(plain(text)) <= CAPTION_LIMIT:
        status = send_telegram_photo(photo, caption=text, parse_mode="HTML")
        if status in {"sent", "skip"}:
            return status
        print(f"alert photo {status}; sending text", file=sys.stderr)
    if card:
        return send_card(card, fallback=text)
    return send_telegram(text, parse_mode="HTML")


def _collect_routine_items(
    all_samples: list[dict[str, Any]], all_credits: list[dict[str, Any]],
    moment: datetime, *, include_reset_soon: bool,
) -> list[dict[str, Any]]:
    cleaned = core.without_orca_antigravity([r for r in all_samples if not core.is_retired(r)])
    primaries = primary_accounts(cleaned)
    groups = core._group_account_samples(cleaned, account_of)
    banked_map = advice_pools.banked(all_credits, moment)
    items: list[dict[str, Any]] = []
    for (provider, account), rows in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        if _is_barred(provider, account):
            continue
        result = core.evaluate(rows, now=moment, providers=[provider])
        norm = normalize_account(account)
        acct_credits = [c for c in all_credits if c.get("provider") == provider and (norm is None or account_of(c) == norm)]
        acct_grants = [r for r in rows if r.get("window") == "credit_grant"]
        is_non_primary = norm is not None and norm != primaries.get(provider)
        items.extend(items_from_evaluate(
            result, include_reset_soon=include_reset_soon, credit_rows=acct_credits,
            grant_rows=acct_grants, now=moment, account=account,
            include_account_in_fp=is_non_primary, include_expiring=False,
            banked_count_fn=lambda p, w, a=account: banked_resets_for_pool(p, a, w, all_credits, moment, banked_map),
        ))
    all_grants = [r for r in cleaned if r.get("window") == "credit_grant"]
    items.extend(_credit_expiring_items(all_credits, all_grants, moment))
    return items


def _mark_items(marked: dict[str, Any], items: list[dict[str, Any]], stamp: str) -> None:
    for item in items:
        marked[str(item["fingerprint"])] = {
            "ts": stamp, "kind": item["kind"], "severity": item.get("severity"),
            "resets_at": item.get("resets_at"), "dedupe_until": item.get("dedupe_until"),
        }


def _dispatch_all_urgent(
    urgent: list[dict[str, Any]], marked: dict[str, Any], log: list[dict[str, Any]], stamp: str,
) -> tuple[str, list[dict[str, str]]]:
    status, surfaces = "skip", []
    for msg in urgent:
        item = msg["items"][0]
        detail = f"{msg['visible']}. {'; '.join(msg['fold'])}." if msg["fold"] else msg["visible"]
        res = dispatch_urgent_burn(
            item, text=msg["plain_text"], title=msg["title"], detail=detail, urgent_sender=send_urgent,
        )
        surfaces.append(res)
        status = urgent_overall_status(res)
        if status in {"sent", "skip"}:
            _mark_items(marked, msg["items"], stamp)
            log.append(build_log_entry(msg, ts=stamp, urgent=True))
    return status, surfaces


def _build_report(
    moment: datetime, items: list[dict[str, Any]], fresh: list[dict[str, Any]],
    chat: list[dict[str, Any]], urgent: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "ts": moment.isoformat(timespec="seconds"), "firing": len(items), "new": len(fresh),
        "items": fresh, "messages": [m["text"] for m in chat],
        "message": "\n\n".join(m["text"] for m in chat if m["kind"] != "reset"),
        "urgent_message": "\n\n".join(m["plain_text"] for m in urgent),
        "reset_message": "\n\n".join(m["text"] for m in chat if m["kind"] == "reset"),
        "reset_delivery": "skip", "reset_checks": [], "delivery": "skip",
        "email": "skip", "urgent": "skip", "urgent_surfaces": [],
    }


def _persist_and_dispatch(
    report: dict[str, Any], *, chat: list[dict[str, Any]], urgent: list[dict[str, Any]],
    silent: list[dict[str, Any]], pruned_state: dict[str, Any], stamp: str,
    state_file: str | Path | None, path: str | Path | None,
    sender: Callable[[str], str] | None,
    reset_checker: Callable[[str, str | None, Path | None], dict[str, Any]] | None,
) -> None:
    marked = dict(pruned_state.get("sent") or {})
    log = [build_log_entry(msg, ts=stamp) for msg in chat]
    if urgent:
        report["urgent"], report["urgent_surfaces"] = _dispatch_all_urgent(urgent, marked, log, stamp)
    bundled_resets: list[dict[str, Any]] = []
    if append_log(log, state_file):
        _mark_items(marked, silent, stamp)
        for msg in chat:
            _mark_items(marked, msg["items"], stamp)
            if msg["kind"] == "reset":
                report["reset_delivery"] = "bundled"
                bundled_resets.extend(msg["items"])
        report["delivery"] = "sent" if report["urgent"] == "sent" else ("bundled" if chat else report["urgent"])
    else:
        report["delivery"] = "error:log-write"
    if marked != (pruned_state.get("sent") or {}):
        save_state({**load_state(state_file), "sent": marked}, state_file)
    if bundled_resets:
        checker = reset_checker if reset_checker is not None else (trigger_reset_count_check if sender is None else None)
        if checker is not None:
            report["reset_checks"] = trigger_for_sent_resets(bundled_resets, path=path, checker=checker)


def _load_inputs(src: str | Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    all_samples = core.load_samples(src, all_accounts=True)
    try:
        all_credits = load_reset_credits(src)
    except (OSError, ValueError, sqlite3.Error):
        all_credits = []
    return all_samples, all_credits


def run_alerts(
    *, path: str | Path | None = None, state_file: str | Path | None = None,
    send: bool = True, dry_run: bool = False, include_reset_soon: bool = False,
    now: datetime | None = None, sender: Callable[[str], str] | None = None,
    photos: bool = True,
    reset_checker: Callable[[str, str | None, Path | None], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    del photos
    all_samples, all_credits = _load_inputs(path if path is not None else samples_path())
    moment = (now or datetime.now(UTC).astimezone())
    moment = moment.replace(tzinfo=moment.tzinfo or UTC)
    routine = _collect_routine_items(all_samples, all_credits, moment, include_reset_soon=include_reset_soon)
    urgents = urgent_burn_items(all_samples, all_credits, now=moment)
    resets = [r for r in reset_items(all_samples, now=moment, credit_rows=all_credits)
              if not core._is_cancelled(str(r.get("provider") or ""), r.get("account"))]
    items = _drop_old_cycle(routine + urgents, resets) + resets
    state = load_state(state_file)
    fresh, pruned_state, _merged = apply_dedupe(items, state, now=moment)
    messages, silent = _messages(fresh, logins=logins_by_app(all_samples, moment), tz=local_tz(),
                                 sent_state=state.get("sent") or {})
    chat = [m for m in messages if m["kind"] != "urgent_burn"]
    urgent = [m for m in messages if m["kind"] == "urgent_burn"]
    report = _build_report(moment, items, fresh, chat, urgent)
    if not dry_run and send:
        save_state({**state, **pruned_state}, state_file)
    if not fresh:
        return report
    if dry_run or not send:
        report["delivery"] = "dry-run" if dry_run else "not-sent"
        if urgent:
            report["urgent"] = report["delivery"]
        return report
    _persist_and_dispatch(
        report, chat=chat, urgent=urgent, silent=silent, pruned_state=pruned_state,
        stamp=moment.isoformat(timespec="seconds"), state_file=state_file, path=path,
        sender=sender, reset_checker=reset_checker,
    )
    return report


def run_after_sample(*, path: str | Path | None = None, send: bool = True) -> dict[str, Any]:
    """Best-effort: alerts, morning report, weekly summary, then Healthchecks ping."""
    report: dict[str, Any] = {"alerts": None, "morning": None, "healthchecks": "skip"}
    try:
        report["alerts"] = run_alerts(path=path, send=send, include_reset_soon=True)
    except Exception as exc:
        report["alerts"] = {"error": str(exc)}
        print(f"alert error: {exc}", file=sys.stderr)
    if send:
        _run_scheduled_reports(report, path=path)
    try:
        report["healthchecks"] = ping_role("sample")
    except Exception as exc:
        report["healthchecks"] = f"error:{exc}"
        print(f"healthchecks error: {exc}", file=sys.stderr)
    return report


def _run_scheduled_reports(report: dict[str, Any], *, path: str | Path | None) -> None:
    try:
        from ai_quotas.morning import run_morning

        morning = run_morning(path=path)
        report["morning"] = {k: v for k, v in morning.items() if k != "photos"}
    except Exception as exc:
        report["morning"] = {"error": str(exc)}
        print(f"morning report error: {exc}", file=sys.stderr)
    try:
        from ai_quotas.weekly_sanity import run_weekly_sanity

        report["weekly_sanity"] = run_weekly_sanity(path=path)
    except Exception as exc:
        report["weekly_sanity"] = {"error": str(exc)}
        print(f"weekly summary error: {exc}", file=sys.stderr)
    from ai_quotas.config import section
    from ai_quotas.paths import database_path

    command = section("telegram").get("private_review_command")
    if command and (path is None or Path(path).resolve() == database_path().resolve()):
        try:
            subprocess.run(command, check=True, timeout=100)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            report["private_review"] = {"error": type(exc).__name__}
            print(f"private quota review failed: {type(exc).__name__}", file=sys.stderr)
