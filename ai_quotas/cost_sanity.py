"""Subscription cost-proportion sanity checks from empirical 1% token capacity.

Compares each calibrated account's measured 1% API-$ / flagship-token value
against its configured monthly subscription price:
1. Within-provider check: flags when ``(1% value_i / 1% value_ref)`` falls
   below ``(monthly_usd_i / monthly_usd_ref)`` on solo accounts (excluding
   multi-user shared accounts and employer-paid seats).
2. Cross-provider yield check: compares monthly API-$ delivered per $1 paid
   across providers, flagging extreme low-yield solo outliers and unpriced seats.

Stdlib-only. No personal paths, accounts, or prices live here.
"""

from __future__ import annotations

from statistics import median
from typing import Any

from .subscriptions import _plan_multiplier

MIN_ALERT_BURN_PCT = 10.0
MIN_CROSS_BURN_PCT = 15.0
PROPORTION_LOW = 0.65
PROPORTION_HIGH = 1.50
CROSS_YIELD_LOW = 0.30
CROSS_YIELD_HIGH = 3.30


def _panel_account(panel: dict[str, Any]) -> str | None:
    acct = (panel.get("source") or {}).get("account") or panel.get("account")
    return acct.strip().lower() if isinstance(acct, str) and acct.strip() else None


def _allocations_per_month(sub: dict[str, Any]) -> float:
    hours = float(sub.get("window_hours") or 168.0)
    regular = sub.get("regular_allocations")
    base = float(regular) if isinstance(regular, (int, float)) and regular > 0 else (720.0 / hours)
    extra = sub.get("included_resets")
    return base + (float(extra) if isinstance(extra, (int, float)) and extra > 0 else 0.0)


def _dedupe_panels(panels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep one primary row per ``(provider, account)`` (prefer Gemini over Antigravity)."""
    picked: dict[tuple[str, str | None], dict[str, Any]] = {}
    for p in panels:
        if not p.get("configured"):
            continue
        prov = str(p.get("provider") or (p.get("subscription") or {}).get("provider") or "").lower()
        if not prov or prov == "muse":
            continue
        sub = p.get("subscription") or {}
        if float(sub.get("window_hours") or 168.0) < 24:
            continue
        key = (prov, _panel_account(p))
        prev = picked.get(key)
        if prev is None:
            picked[key] = p
            continue
        cur_pref = (bool(p.get("token_calibration")), str(p.get("vendor") or "").startswith("Gemini"))
        prev_pref = (bool(prev.get("token_calibration")), str(prev.get("vendor") or "").startswith("Gemini"))
        if cur_pref > prev_pref:
            picked[key] = p
    return list(picked.values())


def _fmt_tok(n: float | None, unit: str) -> str:
    if n is None or n <= 0:
        return "—"
    if n >= 1_000_000:
        return f"~{n / 1_000_000:.2f}M {unit}"
    if n >= 1_000:
        return f"~{n / 1_000:.0f}k {unit}"
    return f"~{round(n)} {unit}"


def _is_in_keys(prov: str, acct: str | None, keys: set[tuple[str, str | None]]) -> bool:
    if (prov, acct) in keys or (prov, None) in keys:
        return True
    return acct is None and any(p == prov for p, _ in keys)


def _build_row(panel: dict[str, Any]) -> dict[str, Any]:
    sub = panel.get("subscription") or {}
    prov = str(panel.get("provider") or sub.get("provider") or "").lower()
    acct = _panel_account(panel)
    monthly = sub.get("monthly_usd")
    monthly_f = float(monthly) if isinstance(monthly, (int, float)) and not isinstance(monthly, bool) else None
    allocs = _allocations_per_month(sub)
    cal = panel.get("token_calibration") if isinstance(panel.get("token_calibration"), dict) else None
    api_per_pct = float(cal["api_usd_per_pct"]) if cal and cal.get("api_usd_per_pct") is not None else None
    window_api = round(100.0 * api_per_pct, 2) if api_per_pct is not None else None
    monthly_api = round(window_api * allocs, 2) if window_api is not None else None
    yield_per_usd = round(monthly_api / monthly_f, 2) if monthly_api and monthly_f and monthly_f > 0 else None
    return {
        "provider": prov, "vendor": panel.get("vendor"), "account": acct,
        "account_label": panel.get("account_alias") or panel.get("account_label") or (acct.split("@")[0] if acct else "default"),
        "title": panel.get("title") or panel.get("vendor"), "plan": sub.get("plan"),
        "monthly_usd": monthly_f, "price_source": sub.get("source") or "unknown",
        "allocations_per_month": round(allocs, 2),
        "allocation_usd": round(monthly_f / allocs, 2) if monthly_f is not None and allocs > 0 else None,
        "calibration": cal, "window_api_usd": window_api, "monthly_api_usd": monthly_api,
        "yield_per_usd": yield_per_usd, "yield_is_lower_bound": False,
        "shared_usage": False, "personal_share": None, "others_share": None,
        "ref_vendor": None, "capacity_ratio": None, "price_ratio": None,
        "proportion_ratio": None, "implied_monthly_usd": None,
        "status": "uncalibrated" if cal is None else "ok", "note": None,
    }


def _pick_reference(
    rows: list[dict[str, Any]], shared_keys: set[tuple[str, str | None]]
) -> dict[str, Any] | None:
    candidates = [
        r for r in rows
        if r["calibration"]
        and float(r["calibration"].get("burn_pct_sampled") or 0) >= MIN_ALERT_BURN_PCT
        and (r["calibration"].get("api_usd_per_pct") or 0) > 0
        and r["monthly_usd"] is not None and r["monthly_usd"] > 0
    ]
    if not candidates:
        return None
    solo = [r for r in candidates if not _is_in_keys(r["provider"], r["account"], shared_keys)]
    pool = solo or candidates
    return max(pool, key=lambda r: (r["monthly_usd"], float(r["calibration"].get("burn_pct_sampled") or 0)))


def _apply_shared_row(
    row: dict[str, Any], ref: dict[str, Any], cap_ratio: float, ref_price: float,
    shared_notes: dict[tuple[str, str | None], str],
) -> None:
    row["shared_usage"] = True
    row["status"] = "shared"
    if row is not ref and row["monthly_usd"] and ref_price > 0:
        price_ratio = row["monthly_usd"] / ref_price
        prop_ratio = cap_ratio / price_ratio if price_ratio > 0 else 0.0
        row["price_ratio"] = round(price_ratio, 3)
        row["proportion_ratio"] = round(prop_ratio, 3)
        ps = round(min(1.0, max(0.0, prop_ratio)), 3)
        row["personal_share"] = ps
        row["others_share"] = round(max(0.0, 1.0 - ps), 3)
        row["note"] = (
            f"Shared multi-user account: your local usage is ~{ps:.0%} of expected tier capacity "
            f"(~{row['others_share']:.0%} other users). Excluded from mismatch alerts."
        )
    else:
        row["yield_is_lower_bound"] = True
        note = shared_notes.get((row["provider"], row["account"]))
        row["note"] = note or "Shared account: local 1% value & yield are a lower bound (other users not in local logs)."


def _fmt_usd(val: float) -> str:
    return f"${val:.0f}" if abs(val - round(val)) < 0.005 else f"${val:.2f}"


def _check_unpriced_row(
    row: dict[str, Any], ref: dict[str, Any], cap_ratio: float, ref_price: float,
    burn: float, employer_keys: set[tuple[str, str | None]], alerts: list[dict[str, Any]],
) -> None:
    if _is_in_keys(row["provider"], row["account"], employer_keys):
        row["status"] = "employer_paid"
        row["note"] = f"Employer-paid seat (~${row['implied_monthly_usd']:.0f}/mo implied capacity; $0 personal cost)."
        return
    if burn < MIN_ALERT_BURN_PCT:
        return
    cal = row["calibration"]
    row["status"] = "unpriced"
    tok_txt = _fmt_tok(cal.get("flagship_tokens_per_pct"), cal.get("flagship_unit", "tok"))
    detail = (
        f"1% delivers {tok_txt} (~${cal['api_usd_per_pct']:.2f} API-eq) = "
        f"{cap_ratio:.2f}× of {ref['title']} ({_fmt_usd(ref_price)}/mo), implying ~${row['implied_monthly_usd']:.0f}/mo."
    )
    row["note"] = detail
    alerts.append({
        "kind": "unpriced_calibrated", "severity": "warn", "tab": "proportions",
        "provider": row["provider"], "account": row["account"], "vendor": row["vendor"],
        "title": f"{row['title']} ({row['account_label']}): unpriced plan (~${row['implied_monthly_usd']:.0f}/mo implied)",
        "detail": detail,
        "dollar_impact_usd": float(row["implied_monthly_usd"] or 0.0),
        "proposed_action": f"Set configured monthly price (~${row['implied_monthly_usd']:.0f}/mo) or mark as employer-paid.",
    })


def _check_priced_row(
    row: dict[str, Any], ref: dict[str, Any], cap_ratio: float, ref_price: float,
    ref_mult: float | None, burn: float, alerts: list[dict[str, Any]],
) -> None:
    price_ratio = row["monthly_usd"] / ref_price
    prop_ratio = cap_ratio / price_ratio if price_ratio > 0 else 0.0
    row["price_ratio"] = round(price_ratio, 3)
    row["proportion_ratio"] = round(prop_ratio, 3)
    if burn < MIN_ALERT_BURN_PCT:
        return
    row_mult = _plan_multiplier(row["provider"], row.get("plan"))
    if ref_mult and row_mult:
        mult_ratio = row_mult / ref_mult
        if mult_ratio > 0 and PROPORTION_LOW <= (cap_ratio / mult_ratio) <= PROPORTION_HIGH:
            return
    cal = row["calibration"]
    tok_txt = _fmt_tok(cal.get("flagship_tokens_per_pct"), cal.get("flagship_unit", "tok"))
    if prop_ratio > PROPORTION_HIGH:
        row["status"] = "high_yield"
        row["note"] = (
            f"High-efficiency tier: 1% delivers {tok_txt} (~${cal['api_usd_per_pct']:.2f} API-eq) = "
            f"{prop_ratio:.2f}× capacity per $ vs {ref['title']}."
        )
        return
    if prop_ratio >= PROPORTION_LOW:
        return
    row["status"] = "mismatch"
    factor = 1.0 / prop_ratio if prop_ratio > 0 else 0.0
    detail = (
        f"1% delivers {tok_txt} (~${cal['api_usd_per_pct']:.2f} API-eq) = {cap_ratio:.2f}× of "
        f"{ref['title']}, vs {_fmt_usd(row['monthly_usd'])}/{_fmt_usd(ref_price)} = {price_ratio:.2f}× price ratio "
        f"({prop_ratio:.2f}× proportion — implied ~${row['implied_monthly_usd']:.0f}/mo; price overstates capacity {factor:.1f}×)."
    )
    row["note"] = detail
    impact = round(max(0.0, row["monthly_usd"] - float(row["implied_monthly_usd"] or 0.0)), 1)
    alerts.append({
        "kind": "proportion_mismatch", "severity": "warn", "tab": "proportions",
        "provider": row["provider"], "account": row["account"], "vendor": row["vendor"],
        "title": f"{row['title']} ({row['account_label']}): 1% capacity {prop_ratio:.2f}× vs $/mo proportion",
        "detail": detail,
        "dollar_impact_usd": impact,
        "proposed_action": f"Verify tier pricing ({_fmt_usd(row['monthly_usd'])}/mo vs ~${row['implied_monthly_usd']:.0f}/mo implied) or check whether usage is shared.",
    })


def _check_provider_group(
    rows: list[dict[str, Any]], alerts: list[dict[str, Any]],
    shared_keys: set[tuple[str, str | None]], shared_notes: dict[tuple[str, str | None], str],
    employer_keys: set[tuple[str, str | None]],
) -> dict[str, Any] | None:
    ref = _pick_reference(rows, shared_keys)
    if ref is None:
        return None
    ref_val, ref_price = float(ref["calibration"]["api_usd_per_pct"]), float(ref["monthly_usd"])
    ref_mult = _plan_multiplier(ref["provider"], ref.get("plan"))
    for row in rows:
        cal = row["calibration"]
        if not cal or (cal.get("api_usd_per_pct") or 0) <= 0:
            if _is_in_keys(row["provider"], row["account"], shared_keys):
                row["shared_usage"] = True
            continue
        burn = float(cal.get("burn_pct_sampled") or 0)
        cap_ratio = float(cal["api_usd_per_pct"]) / ref_val
        row["ref_vendor"] = ref["title"]
        row["capacity_ratio"] = round(cap_ratio, 3)
        row["implied_monthly_usd"] = round(ref_price * cap_ratio, 1)
        if _is_in_keys(row["provider"], row["account"], shared_keys):
            _apply_shared_row(row, ref, cap_ratio, ref_price, shared_notes)
        elif row is ref:
            row["price_ratio"] = 1.0
            row["proportion_ratio"] = 1.0
        elif row["monthly_usd"] is None or row["monthly_usd"] <= 0:
            _check_unpriced_row(row, ref, cap_ratio, ref_price, burn, employer_keys, alerts)
        else:
            _check_priced_row(row, ref, cap_ratio, ref_price, ref_mult, burn, alerts)
    return ref


def _check_cross_provider(refs: list[dict[str, Any]], alerts: list[dict[str, Any]]) -> None:
    eligible = [
        r for r in refs
        if r["yield_per_usd"] is not None and r["yield_per_usd"] > 0
        and float((r["calibration"] or {}).get("burn_pct_sampled") or 0) >= MIN_CROSS_BURN_PCT
    ]
    if len(eligible) < 2:
        return
    med = median(r["yield_per_usd"] for r in eligible)
    if med <= 0:
        return
    for r in eligible:
        if r.get("yield_is_lower_bound") or r.get("shared_usage"):
            continue
        rel = r["yield_per_usd"] / med
        low_high_cost = (r["monthly_usd"] or 0) >= 100.0 and r["yield_per_usd"] < 8.0 and med >= 20.0
        if rel < CROSS_YIELD_LOW or low_high_cost or rel > CROSS_YIELD_HIGH:
            sev = "warn" if (rel < 0.25 or low_high_cost) else "info"
            dom = (r.get("calibration") or {}).get("dominant_model")
            mix_txt = f" (dominant model: {dom})" if dom else ""
            detail = (
                f"Empirical API-$ yield is {r['yield_per_usd']:.1f}× per $1 paid "
                f"(~${r['monthly_api_usd']:.0f}/mo API-eq on {_fmt_usd(r['monthly_usd'])}/mo){mix_txt} vs "
                f"{med:.1f}× cross-provider median ({rel:.2f}×)."
            )
            if not r["note"]:
                r["note"] = detail
            if sev == "warn":
                r["status"] = "yield_outlier"
                alerts.append({
                    "kind": "cross_provider_yield", "severity": sev, "tab": "proportions",
                    "provider": r["provider"], "account": r["account"], "vendor": r["vendor"],
                    "title": f"{r['title']} ({r['account_label']}): low API-$ yield ({r['yield_per_usd']:.1f}× vs {med:.1f}× median)",
                    "detail": detail,
                    "dollar_impact_usd": float(r["monthly_usd"] or 0.0),
                    "proposed_action": "Downgrade tier at next renewal or route high-volume low-cost model sweeps to higher-yield seats.",
                })


def evaluate_cost_proportions(
    panels: list[dict[str, Any]],
    *,
    shared_keys: set[tuple[str, str | None]] | None = None,
    shared_notes: dict[tuple[str, str | None], str] | None = None,
    employer_keys: set[tuple[str, str | None]] | None = None,
) -> dict[str, Any]:
    """Evaluate 1% token/API-$ capacity proportions across all active panels."""
    if shared_keys is None or employer_keys is None or shared_notes is None:
        from .subscription_history import load_account_hints

        hints = load_account_hints()
        shared_keys = hints["shared_keys"] if shared_keys is None else shared_keys
        shared_notes = hints["shared_notes"] if shared_notes is None else shared_notes
        employer_keys = hints["employer_keys"] if employer_keys is None else employer_keys
    rows = [_build_row(p) for p in _dedupe_panels(panels)]
    rows.sort(key=lambda r: (r["provider"], -(r["monthly_usd"] or -1.0), r["account_label"]))
    by_provider: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_provider.setdefault(row["provider"], []).append(row)
    alerts: list[dict[str, Any]] = []
    refs: list[dict[str, Any]] = []
    for prov_rows in by_provider.values():
        ref = _check_provider_group(prov_rows, alerts, shared_keys, shared_notes, employer_keys)
        if ref is not None:
            refs.append(ref)
    _check_cross_provider(refs, alerts)
    alerts.sort(key=lambda a: -float(a.get("dollar_impact_usd") or 0.0))
    return {"rows": rows, "alerts": alerts}
