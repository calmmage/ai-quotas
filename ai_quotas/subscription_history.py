"""Temporal subscription history, calibration outlier filtering, and weekly rollups.

Tracks subscription epochs over time, filters unsynced coverage holes and rate
outliers from empirical 1% token calibration, computes shared-account usage
splits, and ranks prominent discrepancies with proposed actions.

Stdlib-only at import time (lazy-imports plot prep helpers when building
timelines). Contains zero personal accounts, paths, prices, or claim IDs.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any

from . import config
from .cost_sanity import _dedupe_panels, _panel_account

MIN_COVERAGE_TOKENS_PER_PCT = 50_000.0
OUTLIER_MIN_SEGMENTS = 5
OUTLIER_LOW_FACTOR = 0.20
OUTLIER_HIGH_FACTOR = 4.0
PROVIDER_ORDER = {"claude": 0, "codex": 1, "grok": 2, "agy": 3}
DAYS_PER_MONTH = 30.4375


def _parse_date(val: Any) -> date | None:
    if not isinstance(val, str) or len(val.strip()) < 10:
        return None
    try:
        return date.fromisoformat(val.strip()[:10])
    except ValueError:
        return None


def _norm_acct(acct: Any) -> str | None:
    return acct.strip().lower() if isinstance(acct, str) and acct.strip() else None


def filter_calibration_segments(
    segments: list[dict[str, Any]],
    *,
    is_shared: bool = False,
    first_spend_ts: float | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Two-stage outlier filter for burn segments used in 1% token calibration."""
    stage1_kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for seg in segments:
        delta, raw, api_usd = float(seg.get("delta_pct") or 0), float(seg.get("raw") or 0), float(seg.get("api_usd") or 0)
        if delta <= 0 or raw <= 0:
            dropped.append({**seg, "reason": "no_local_spend"})
            continue
        tpp, rate = raw / delta, api_usd / delta
        enriched = {**seg, "tokens_per_pct": round(tpp, 1), "api_usd_per_pct": round(rate, 4)}
        before_sync = first_spend_ts is not None and float(seg.get("t1") or 0.0) < first_spend_ts
        if not is_shared and (before_sync or tpp < MIN_COVERAGE_TOKENS_PER_PCT):
            dropped.append({**enriched, "reason": "unsynced_coverage_hole"})
            continue
        stage1_kept.append(enriched)
    if is_shared or len(stage1_kept) < OUTLIER_MIN_SEGMENTS:
        return stage1_kept, dropped
    rates = [s["api_usd_per_pct"] for s in stage1_kept if s["api_usd_per_pct"] > 0]
    med = median(rates) if rates else 0.0
    if med <= 0:
        return stage1_kept, dropped
    kept, trimmed = [], []
    for seg in stage1_kept:
        r = seg["api_usd_per_pct"]
        (trimmed if (r < med * OUTLIER_LOW_FACTOR or r > med * OUTLIER_HIGH_FACTOR) else kept).append(
            {**seg, "reason": "rate_outlier"} if (r < med * OUTLIER_LOW_FACTOR or r > med * OUTLIER_HIGH_FACTOR) else seg
        )
    return (kept, dropped + trimmed) if kept else (stage1_kept, dropped)


def load_account_hints(ledger_path: Any = None) -> dict[str, Any]:
    """Merge ``[shared_accounts]`` from config.toml with optional ledger hints."""
    from . import billing_audit

    shared_keys: set[tuple[str, str | None]] = set()
    shared_notes: dict[tuple[str, str | None], str] = {}
    employer_keys: set[tuple[str, str | None]] = set()
    epochs_by_key: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    scheduled_by_key: dict[tuple[str, str | None], dict[str, Any]] = {}
    for prov, accts in (config.section("shared_accounts") or {}).items():
        p = str(prov).strip().lower()
        for a in (accts if isinstance(accts, list) else [accts]):
            if p and (norm := _norm_acct(a)):
                shared_keys.add((p, norm))
    _, ledger = billing_audit.load_ledger(ledger_path)
    for sub in (ledger or {}).get("subscriptions") or []:
        if not isinstance(sub, dict) or not (prov := str(sub.get("provider") or "").strip().lower()):
            continue
        key = (prov, _norm_acct(sub.get("account")))
        if sub.get("shared_usage"):
            shared_keys.add(key)
            if isinstance(sub.get("shared_note"), str) and sub["shared_note"].strip():
                shared_notes[key] = sub["shared_note"].strip()
        if str(sub.get("payer") or "").strip().lower() == "employer":
            employer_keys.add(key)
        if isinstance(sub.get("epochs"), list) and sub["epochs"]:
            epochs_by_key[key] = [e for e in sub["epochs"] if isinstance(e, dict)]
        if isinstance(sub.get("scheduled_change"), dict):
            scheduled_by_key[key] = dict(sub["scheduled_change"])
    return {
        "shared_keys": shared_keys, "shared_notes": shared_notes, "employer_keys": employer_keys,
        "epochs_by_key": epochs_by_key, "scheduled_by_key": scheduled_by_key,
    }


def _match_hint_key(mapping: dict[tuple[str, str | None], Any], provider: str, account: str | None) -> Any:
    prov, acct = provider.strip().lower(), _norm_acct(account)
    if (prov, acct) in mapping:
        return mapping[(prov, acct)]
    if acct is None:
        hits = [v for (p, _), v in mapping.items() if p == prov]
        return hits[0] if len(hits) == 1 else None
    return mapping.get((prov, None))


def is_shared_account(provider: str, account: str | None, hints: dict[str, Any]) -> bool:
    prov, acct = provider.strip().lower(), _norm_acct(account)
    shared = hints.get("shared_keys") or set()
    return (prov, acct) in shared or (prov, None) in shared or (acct is None and any(p == prov for p, _ in shared))


def tier_calibration_start(
    provider: str, account: str | None, hints: dict[str, Any], now_dt: date | None = None
) -> tuple[date | None, bool]:
    """Start date of the current subscription tier (ignoring policy-only flips)."""
    epochs = _match_hint_key(hints.get("epochs_by_key") or {}, provider, account)
    if not epochs:
        return None, False
    today = now_dt or date.today()
    dated = sorted(
        [(s, _parse_date(ep.get("end")), ep) for ep in epochs if (s := _parse_date(ep.get("start"))) is not None],
        key=lambda x: x[0],
    )
    if not dated:
        return None, False
    idx = next((i for i in range(len(dated) - 1, -1, -1) if dated[i][0] <= today and (dated[i][1] is None or today <= dated[i][1])), len(dated) - 1)
    cur_plan = str(dated[idx][2].get("plan") or "").strip().lower()
    cur_usd = round(float(dated[idx][2].get("monthly_usd") or 0.0), 2)
    start_dt = dated[idx][0]
    for j in range(idx - 1, -1, -1):
        p_plan, p_usd = str(dated[j][2].get("plan") or "").strip().lower(), round(float(dated[j][2].get("monthly_usd") or 0.0), 2)
        if p_plan == cur_plan and abs(p_usd - cur_usd) <= 0.05:
            start_dt = dated[j][0]
        else:
            break
    return start_dt, True


def _weekly_api_totals(spend_idx: Any, tz: Any, start_monday: date, weeks: int, now_dt: datetime) -> tuple[dict[date, float], float, float]:
    from .token_pricing import score_turn

    by_week = {start_monday + timedelta(days=7 * i): 0.0 for i in range(weeks)}
    cut_7d, cut_30d = (now_dt - timedelta(days=7)).timestamp(), (now_dt - timedelta(days=30)).timestamp()
    if hasattr(spend_idx, "weekly_scope"):
        scope = spend_idx.weekly_scope()
        for day in by_week:
            start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
            by_week[day] = scope.weekly(start.timestamp(), (start + timedelta(days=7)).timestamp())
        return by_week, round(scope.weekly(cut_7d, float("inf")), 2), round(scope.weekly(cut_30d, float("inf")), 2)
    api_7d = api_30d = 0.0
    for prov, entries in spend_idx._by.items():
        for e in entries:
            if (e[2] or 0) <= 0:
                continue
            usd = float(e[8]) if e[8] is not None else score_turn(
                prov, e[10], uncached_in=e[3], cache_write_5m=e[4], cached_in=e[5], output=e[6], native_cost_usd=e[7],
            ).api_equiv_usd
            if usd <= 0:
                continue
            api_7d += usd if e[0] >= cut_7d else 0.0
            api_30d += usd if e[0] >= cut_30d else 0.0
            d = datetime.fromtimestamp(e[0], tz).date()
            wk = d - timedelta(days=d.weekday())
            if wk in by_week:
                by_week[wk] += usd
    return by_week, round(api_7d, 2), round(api_30d, 2)


def _account_weekly_rates(
    df: Any, resets: list[Any], spend_idx: Any, panel: dict[str, Any], *, is_shared: bool, weeks: int = 8
) -> list[dict[str, Any]]:
    from .plots import prep

    vendor = panel.get("vendor")
    series = prep.PRIMARY_SERIES.get(vendor) if vendor else None
    providers = prep._spend_providers_for(vendor) if vendor else ()
    if df is None or not vendor or not series or not providers or df.empty:
        return []
    g = prep.real_quota_rows(df[(df["vendor"] == vendor) & (df["series"] == series)]).dropna(subset=["remaining_percent"]).sort_values("ts_local")
    tz = prep.local_tz()
    today = datetime.now(tz).date()
    start_mon = today - timedelta(days=today.weekday() + 7 * (weeks - 1))
    g = g[g["ts_local"] >= datetime(start_mon.year, start_mon.month, start_mon.day, tzinfo=tz)]
    segs = prep._burn_segments(g, resets, vendor, series) if len(g) >= 2 else []
    acct, is_primary = prep._vendor_account_scope(vendor, df.attrs.get("primaries"))
    entries = spend_idx.for_vendor(vendor, account=acct, is_primary=is_primary) if segs else []
    if not entries:
        return []
    raw_segs = [{
        "t0": t0, "t1": t1, "delta_pct": d, **prep._sum_spend_window(entries, t0, t1, providers[0]),
        "dominant_model": prep._dominant_spend_model(entries, t0, t1)[0],
    } for t0, t1, d in segs]
    kept, _ = filter_calibration_segments(raw_segs, is_shared=is_shared, first_spend_ts=entries.first_epoch if hasattr(entries, "first_epoch") else min(e[0] for e in entries))
    buckets: dict[date, dict[str, Any]] = {}
    for seg in kept:
        wk = datetime.fromtimestamp(seg["t1"], tz).date()
        wk = wk - timedelta(days=wk.weekday())
        b = buckets.setdefault(wk, {"burn": 0.0, "api": 0.0, "models": {}})
        b["burn"] += seg["delta_pct"]
        b["api"] += seg["api_usd"]
        if seg.get("dominant_model"):
            b["models"][seg["dominant_model"]] = b["models"].get(seg["dominant_model"], 0.0) + seg["raw"]
    return [{
        "week_start": (wk := start_mon + timedelta(days=7 * i)).isoformat(), "week_label": wk.strftime("%d %b"),
        "burn_pct": round(b["burn"], 1) if (b := buckets.get(wk)) else 0.0,
        "api_usd": round(b["api"], 2) if b else 0.0,
        "api_usd_per_pct": round(b["api"] / b["burn"], 2) if b and b["burn"] > 0 else None,
        "dominant_model": max(b["models"], key=b["models"].get) if b and b["models"] else None,
    } for i in range(weeks)]


def _epoch_cost_on(epochs: list[dict[str, Any]], day: date) -> tuple[float, bool] | None:
    for ep in epochs:
        s, e = _parse_date(ep.get("start")), _parse_date(ep.get("end"))
        if s is not None and s <= day and (e is None or day <= e):
            return float(ep.get("monthly_usd") or 0.0), bool(ep.get("reimbursable"))
    return None


def _build_weekly_series(accounts: list[dict[str, Any]], weekly_api: dict[date, float], start_monday: date, weeks: int) -> list[dict[str, Any]]:
    out = []
    for i in range(weeks):
        wk = start_monday + timedelta(days=7 * i)
        active = reimb = pers = 0.0
        count = 0
        for a in accounts:
            if (hit := _epoch_cost_on(a.get("epochs") or [], wk + timedelta(days=3))) is None:
                continue
            cost, is_reimb = hit
            count += int(cost > 0 or a.get("payer") == "employer")
            active += cost
            reimb += cost if is_reimb else 0.0
            pers += cost if (not is_reimb and a.get("payer") != "employer") else 0.0
        sub_wk, api_wk = round(active * 7.0 / DAYS_PER_MONTH, 2), round(weekly_api.get(wk, 0.0), 2)
        out.append({
            "week_start": wk.isoformat(), "week_label": wk.strftime("%d %b"), "active_count": count,
            "monthly_run_rate_usd": round(active, 2), "reimbursable_monthly_usd": round(reimb, 2),
            "personal_monthly_usd": round(pers, 2), "weekly_sub_cost_usd": sub_wk, "weekly_api_equiv_usd": api_wk,
            "weekly_yield": round(api_wk / sub_wk, 2) if sub_wk > 0 and api_wk > 0 else None,
        })
    return out


def _build_shared_splits(prop_rows: list[dict[str, Any]], hints: dict[str, Any]) -> list[dict[str, Any]]:
    notes = hints.get("shared_notes") or {}
    return [{
        "provider": r["provider"], "account": r.get("account"), "account_label": r["account_label"],
        "title": r["title"], "monthly_usd": r.get("monthly_usd"),
        "local_api_usd_per_pct": (r.get("calibration") or {}).get("api_usd_per_pct"),
        "personal_share": r.get("personal_share"), "others_share": r.get("others_share"),
        "yield_per_usd": r.get("yield_per_usd"), "lower_bound": bool(r.get("yield_is_lower_bound")),
        "note": notes.get((r["provider"], r.get("account"))) or r.get("note") or "Shared multi-user account",
    } for r in prop_rows if r.get("shared_usage")]


def _collect_outliers(prop_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = [
        {"provider": r["provider"], "account_label": r["account_label"], "title": r["title"],
         **{k: seg.get(k) for k in ("start", "end", "delta_pct", "raw_api_usd_per_pct", "tokens_per_pct", "reason")}}
        for r in prop_rows for seg in ((r.get("calibration") or {}).get("dropped_segments") or [])
        if seg.get("reason") != "no_local_spend"
    ]
    return sorted(out, key=lambda x: x.get("end") or "", reverse=True)


def _next_renewal_within(renewal_day: int, today: date, days: int = 10) -> date | None:
    y, m = today.year, today.month
    cand = date(y, m, min(max(1, renewal_day), calendar.monthrange(y, m)[1]))
    if cand < today:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        cand = date(y, m, min(max(1, renewal_day), calendar.monthrange(y, m)[1]))
    return cand if 0 <= (cand - today).days <= days else None


def _latest_remaining(panel: dict[str, Any] | None) -> float | None:
    for s in (panel or {}).get("series") or []:
        if s.get("focus") and (vals := [v for v in (s.get("y") or []) if v is not None]):
            return float(vals[-1])
    return None


def _is_pick_never_account(
    provider: str,
    account: str | None,
    account_label: str | None,
    never: dict[str, dict[str, str]],
) -> bool:
    bucket = never.get(provider) or {}
    if not bucket:
        return False
    lowered = {str(k).strip().lower() for k, v in bucket.items() if v}
    probes = {p for p in (_norm_acct(account), _norm_acct(account_label)) if p}
    return bool(probes & lowered)


def _idle_employer_discrepancies(
    panels: list[dict[str, Any]],
    accounts: list[dict[str, Any]],
    *,
    never: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    by_key = {(p.get("provider"), _panel_account(p)): p for p in _dedupe_panels(panels)}
    pick_never = config.pick_never() if never is None else never
    personal_burn: dict[str, float] = {}
    for a in accounts:
        if (
            a.get("payer") != "employer" and not a.get("cancelled") and (a.get("current_monthly_usd") or 0) > 0
            and (rem := _latest_remaining(by_key.get((a["provider"], a.get("account"))))) is not None
        ):
            personal_burn[a["provider"]] = max(personal_burn.get(a["provider"], 0.0), 100.0 - rem)
    out = []
    for a in accounts:
        if _is_pick_never_account(a["provider"], a.get("account"), a.get("account_label"), pick_never):
            continue
        rem = _latest_remaining(by_key.get((a["provider"], a.get("account")))) if a.get("payer") == "employer" and a.get("calibration") else None
        if rem is not None and rem >= 40.0 and personal_burn.get(a["provider"], 0.0) >= 25.0:
            out.append({
                "kind": "idle_employer_seat", "severity": "warn", "tab": "subscriptions",
                "provider": a["provider"], "account": a.get("account"), "vendor": a.get("vendor"),
                "title": f"{a['title']} ({a['account_label']}): employer-paid capacity at {rem:.0f}% left",
                "detail": f"Employer-paid seat has {rem:.0f}% remaining while personal paid {a['provider']} quota burned {personal_burn[a['provider']]:.0f}%.",
                "dollar_impact_usd": float((a.get("epochs") or [{}])[-1].get("list_monthly_usd") or 100.0),
                "proposed_action": "Auto-route eligible tasks and automations to this employer-paid seat before burning personal quota.",
            })
    return out


def _build_discrepancies(
    panels: list[dict[str, Any]], proportions: dict[str, Any], billing: dict[str, Any],
    accounts: list[dict[str, Any]], today: date,
) -> list[dict[str, Any]]:
    items = [{**a, "dollar_impact_usd": float(a.get("dollar_impact_usd") or 0.0),
              "proposed_action": a.get("proposed_action") or "Review subscription pricing or invoice record."}
             for a in [*proportions.get("alerts", []), *billing.get("alerts", [])]]
    seen_low = {(str(a.get("provider") or ""), _norm_acct(a.get("account"))) for a in items if a.get("kind") == "cross_provider_yield"}
    for r in proportions.get("rows") or []:
        if r.get("shared_usage"):
            continue
        cal, key = r.get("calibration") or {}, (r["provider"], r.get("account"))
        if r.get("status") == "high_yield":
            items.append({"kind": "high_yield_tier", "severity": "info", "tab": "subscriptions",
                          "provider": r["provider"], "account": r.get("account"), "vendor": r.get("vendor"),
                          "title": f"{r['title']} ({r['account_label']}): high-efficiency overflow ({r.get('yield_per_usd') or 0:.0f}× yield)",
                          "detail": r.get("note") or "Delivers above-average API-$ value per $1 paid.",
                          "dollar_impact_usd": float(r.get("monthly_usd") or 0.0),
                          "proposed_action": "Keep as low-cost overflow capacity."})
        elif key not in seen_low and (r.get("monthly_usd") or 0) >= 100.0 and r.get("yield_per_usd") is not None and float(r["yield_per_usd"]) < 8.0:
            items.append({"kind": "low_personal_yield", "severity": "warn", "tab": "subscriptions",
                          "provider": r["provider"], "account": r.get("account"), "vendor": r.get("vendor"),
                          "title": f"{r['title']} ({r['account_label']}): low yield ({r['yield_per_usd']:.1f}× on ${r['monthly_usd']:.0f}/mo)",
                          "detail": f"Blended 1% value is ${cal.get('api_usd_per_pct', 0):.2f} (dominant model: {cal.get('dominant_model') or 'mixed'}).",
                          "dollar_impact_usd": float(r["monthly_usd"]),
                          "proposed_action": "Downgrade tier at renewal or route low-cost model sweeps to higher-yield seats."})
    items.extend(_idle_employer_discrepancies(panels, accounts))
    for b in billing.get("rows") or []:
        if (
            not b.get("cancelled") and b.get("reimbursable_post_cutoff")
            and isinstance(b.get("renewal_day"), int)
            and (nxt := _next_renewal_within(b["renewal_day"], today)) is not None
        ):
            items.append({"kind": "upcoming_reimbursable_renewal", "severity": "info", "tab": "billing",
                          "provider": b["provider"], "account": b.get("account"), "vendor": b.get("vendor"),
                          "title": f"{b['label']}: reimbursable renewal on {nxt.isoformat()}",
                          "detail": f"Expected {b.get('paid_display') or ''} (~${b.get('expected_monthly_usd') or 0:.2f}/mo) renews in {(nxt - today).days}d.",
                          "dollar_impact_usd": float(b.get("expected_monthly_usd") or 0.0),
                          "proposed_action": "Capture renewal invoice for reimbursement claim."})
    return sorted(items, key=lambda x: (0 if x.get("severity") == "warn" else 1, -float(x.get("dollar_impact_usd") or 0.0)))


def _build_account_row(
    key: tuple[str, str | None], b: dict | None, pr: dict | None, pnl: dict | None,
    df: Any, resets: list[Any], spend_idx: Any, h: dict[str, Any],
) -> dict[str, Any]:
    prov, acct = key
    shared = bool((pr and pr.get("shared_usage")) or (b and b.get("shared_usage")) or is_shared_account(prov, acct, h))
    cur_usd = b.get("expected_monthly_usd") if (b and not b.get("cancelled")) else None
    if cur_usd is None:
        cur_usd = 0.0 if (b and b.get("cancelled")) else ((pr or {}).get("monthly_usd") or 0.0)
    cal = (pr or {}).get("calibration")
    cal_out = {
        **{k: cal.get(k) for k in ("api_usd_per_pct", "raw_api_usd_per_pct", "flagship_tokens_per_pct", "flagship_unit",
                                   "tokens_per_pct", "burn_pct_sampled", "segments", "dominant_model", "dominant_model_share")},
        "outliers_filtered": cal.get("outliers_filtered", 0),
        "yield_per_usd": (pr or {}).get("yield_per_usd"), "yield_is_lower_bound": bool((pr or {}).get("yield_is_lower_bound")),
    } if cal else None
    return {
        "provider": prov, "account": acct, "account_label": (b or pr or {}).get("account_label") or "default",
        "title": (pr or b or {}).get("title") or prov.title(), "vendor": (pr or b or {}).get("vendor"),
        "payer": (b or {}).get("payer") or ("employer" if key in (h.get("employer_keys") or set()) else "personal"),
        "shared_usage": shared, "shared_note": (b or {}).get("shared_note") or (h.get("shared_notes") or {}).get(key),
        "cancelled": bool((b or {}).get("cancelled")), "ends_at": (b or {}).get("ends_at"),
        "reimbursable_post_cutoff": bool((b or {}).get("reimbursable_post_cutoff")),
        "current_monthly_usd": round(float(cur_usd or 0.0), 2),
        "scheduled_change": (b or {}).get("scheduled_change") or _match_hint_key(h.get("scheduled_by_key") or {}, prov, acct),
        "epochs": (b or {}).get("epochs") or _match_hint_key(h.get("epochs_by_key") or {}, prov, acct) or [],
        "calibration": cal_out,
        "status": (pr or {}).get("status") or ("cancelled" if (b or {}).get("cancelled") else "uncalibrated"),
        "weekly_rates": _account_weekly_rates(df, resets, spend_idx, pnl, is_shared=shared) if pnl else [],
    }


def build_subscription_timeline(
    df: Any, resets: list[Any], spend_rows: Any, panels: list[dict[str, Any]],
    proportions: dict[str, Any], billing: dict[str, Any], *,
    weeks: int = 14, hints: dict[str, Any] | None = None, today: date | None = None,
) -> dict[str, Any]:
    """Assemble temporal subscription epochs, 14-week rollups, outliers & actions."""
    from .plots.prep import _as_spend_index, local_tz

    h = hints if hints is not None else load_account_hints()
    tz = local_tz()
    now_dt = datetime.now(tz)
    today_dt = today or now_dt.date()
    start_monday = today_dt - timedelta(days=today_dt.weekday() + 7 * (weeks - 1))
    spend_idx = _as_spend_index(spend_rows or [])
    weekly_api, api_7d, api_30d = _weekly_api_totals(spend_idx, tz, start_monday, weeks, now_dt)
    prop_by_key = {(r["provider"], r.get("account")): r for r in proportions.get("rows") or []}
    bill_by_key = {(r["provider"], r.get("account")): r for r in billing.get("rows") or []}
    panel_by_key = {(p.get("provider"), _panel_account(p)): p for p in _dedupe_panels(panels)}
    matched_props: set[tuple[str, str | None]] = set()
    accounts = []
    for k, b in bill_by_key.items():
        pr = _match_hint_key(prop_by_key, k[0], k[1]) or prop_by_key.get((k[0], None))
        if pr is not None:
            matched_props.add((pr["provider"], pr.get("account")))
        pnl = _match_hint_key(panel_by_key, k[0], k[1]) or panel_by_key.get((k[0], None))
        accounts.append(_build_account_row(k, b, pr, pnl, df, resets, spend_idx, h))
    for k, pr in prop_by_key.items():
        if k not in matched_props:
            accounts.append(_build_account_row(k, None, pr, panel_by_key.get(k), df, resets, spend_idx, h))
    accounts.sort(key=lambda a: (PROVIDER_ORDER.get(a["provider"], 9), -a["current_monthly_usd"], a["account_label"]))
    active = [a for a in accounts if not a["cancelled"] and (a["current_monthly_usd"] > 0 or a["payer"] == "employer")]
    run_rate = round(sum(a["current_monthly_usd"] for a in active), 2)
    reimb_mo = round(sum(a["current_monthly_usd"] for a in active if a["reimbursable_post_cutoff"]), 2)
    pers_mo = round(sum(a["current_monthly_usd"] for a in active if not a["reimbursable_post_cutoff"] and a["payer"] != "employer"), 2)
    sched = [a["scheduled_change"] for a in accounts if isinstance(a.get("scheduled_change"), dict)]
    sub_7d, outliers = round(run_rate * 7.0 / DAYS_PER_MONTH, 2), _collect_outliers(proportions.get("rows") or [])
    return {
        "as_of": today_dt.isoformat(),
        "summary": {
            "active_paid_count": len(active), "monthly_run_rate_usd": run_rate,
            "reimbursable_monthly_usd": reimb_mo, "personal_monthly_usd": pers_mo,
            "scheduled_savings_monthly_usd": round(sum(float(s.get("savings_monthly_usd") or 0.0) for s in sched), 2),
            "next_scheduled_date": min((s.get("date") for s in sched if s.get("date")), default=None),
            "api_equiv_30d_usd": api_30d, "sub_cost_30d_usd": run_rate,
            "blended_yield_30d": round(api_30d / run_rate, 2) if run_rate > 0 else None,
            "api_equiv_7d_usd": api_7d, "sub_cost_7d_usd": sub_7d,
            "blended_yield_7d": round(api_7d / sub_7d, 2) if sub_7d > 0 else None,
            "outliers_filtered_count": len(outliers),
        },
        "accounts": accounts, "weekly": _build_weekly_series(accounts, weekly_api, start_monday, weeks),
        "shared_splits": _build_shared_splits(proportions.get("rows") or [], h),
        "outliers": outliers, "discrepancies": _build_discrepancies(panels, proportions, billing, accounts, today_dt),
    }
