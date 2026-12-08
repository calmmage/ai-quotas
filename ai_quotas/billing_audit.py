"""Invoice & reimbursement (e.g. Rippling) billing audit for ai-quotas.

Compares configured subscription monthly costs against an optional local
private JSON ledger (``[billing_audit] ledger_path`` in ``config.toml``):
1. Configured ``monthly_usd`` vs net paid monthly USD (with configurable
   VAT/FX tolerance so e.g. 8.1% VAT annotates calmly without false alarms).
2. Missing reimbursement claims for reimbursable invoices or overdue renewals.
3. Active paid seats (``>= $20/mo``) missing from the invoice ledger, or
   expired cancelled subscriptions still priced in ``ai-quotas``.

Stdlib-only. Contains no personal paths, emails, prices, or claim IDs.
"""

from __future__ import annotations

import calendar
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import config
from .cost_sanity import _dedupe_panels, _panel_account

DEFAULT_TOLERANCE_PCT = 0.12
VAT_INFO_THRESHOLD = 0.04
UNVERIFIED_MIN_USD = 20.0
RENEWAL_GRACE_DAYS = 5
UNCLAIMED_STATUSES = frozenset({"", "unclaimed", "draft", "missing"})


def _resolve_ledger_path(explicit: Path | str | None = None) -> Path | None:
    if explicit is not None:
        return Path(explicit).expanduser()
    raw = config.section("billing_audit").get("ledger_path")
    return Path(raw.strip()).expanduser() if isinstance(raw, str) and raw.strip() else None


def load_ledger(explicit: Path | str | None = None) -> tuple[Path | None, dict[str, Any] | None]:
    """Load and parse the optional private JSON billing ledger."""
    path = _resolve_ledger_path(explicit)
    if path is None or not path.exists():
        return path, None
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return path, None
    return (path, ledger) if isinstance(ledger, dict) else (path, None)


def _parse_date(val: Any) -> date | None:
    if not isinstance(val, str) or len(val.strip()) < 10:
        return None
    try:
        return date.fromisoformat(val.strip()[:10])
    except ValueError:
        return None


def _to_usd(amount: float, currency: str, usd_rate: float | None, fx: dict[str, float]) -> float:
    cur = (currency or "USD").upper()
    if cur == "USD":
        return amount
    rate = usd_rate if isinstance(usd_rate, (int, float)) and usd_rate > 0 else fx.get(cur)
    return amount * float(rate) if isinstance(rate, (int, float)) and rate > 0 else amount


def _fmt_money(amount: float, currency: str) -> str:
    cur = (currency or "USD").upper()
    return f"${amount:.2f}" if cur == "USD" else f"{cur} {amount:.2f}"


def _invoice_summary(
    inv: dict[str, Any], fx: dict[str, float], cutoff: date | None, reimbursable_post: bool
) -> dict[str, Any]:
    amt = float(inv.get("amount") or 0.0)
    refund = float(inv.get("refund_amount") or 0.0)
    net = round(max(0.0, amt - refund), 2)
    cur = str(inv.get("currency") or "USD").upper()
    if isinstance(inv.get("net_usd"), (int, float)):
        net_usd = round(float(inv["net_usd"]), 2)
    elif isinstance(inv.get("usd_amount"), (int, float)) and refund <= 0:
        net_usd = round(float(inv["usd_amount"]), 2)
    else:
        net_usd = round(_to_usd(net, cur, inv.get("usd_rate"), fx), 2)
    inv_dt = _parse_date(inv.get("date"))
    if isinstance(inv.get("reimbursable"), bool):
        reimb = inv["reimbursable"]
    elif inv_dt is not None and cutoff is not None:
        reimb = inv_dt <= cutoff or reimbursable_post
    else:
        reimb = reimbursable_post
    status = str(inv.get("rippling_status") or "").strip().lower()
    return {
        "date": inv.get("date"), "date_obj": inv_dt, "amount": amt, "refund_amount": refund,
        "net_amount": net, "currency": cur, "net_usd": net_usd,
        "extra_usage": bool(inv.get("extra_usage")), "reimbursable": reimb,
        "rippling_status": status or ("excluded_post_cutoff" if not reimb else "unclaimed"),
        "invoice_id": inv.get("invoice_id"), "note": inv.get("note"),
    }


def _expected_monthly_usd(sub: dict[str, Any], invoices: list[dict[str, Any]], fx: dict[str, float]) -> float | None:
    if isinstance(sub.get("expected_monthly_usd"), (int, float)):
        return round(float(sub["expected_monthly_usd"]), 2)
    divisor = 12.0 if str(sub.get("period") or "month").lower() == "year" else 1.0
    if isinstance(sub.get("expected_amount"), (int, float)):
        cur = str(sub.get("currency") or "USD").upper()
        return round(_to_usd(float(sub["expected_amount"]), cur, sub.get("usd_rate"), fx) / divisor, 2)
    regular = [i for i in invoices if not i["extra_usage"] and i["net_usd"] > 0]
    if regular:
        return round(max(regular, key=lambda i: i["date"] or "")["net_usd"] / divisor, 2)
    return None


def _latest_expected_renewal(renewal_day: int, today: date) -> date:
    target = today - timedelta(days=RENEWAL_GRACE_DAYS)
    y, m = target.year, target.month
    cand = date(y, m, min(max(1, renewal_day), calendar.monthrange(y, m)[1]))
    if cand > target:
        m = m - 1 if m > 1 else 12
        y = y if m != 12 else y - 1
        cand = date(y, m, min(max(1, renewal_day), calendar.monthrange(y, m)[1]))
    return cand


def _alert(
    kind: str,
    severity: str,
    row: dict[str, Any],
    title: str,
    detail: str,
    *,
    dollar_impact_usd: float = 0.0,
    proposed_action: str = "Review subscription cost or billing ledger entry.",
) -> dict[str, Any]:
    return {
        "kind": kind, "severity": severity, "tab": "billing",
        "provider": row["provider"], "account": row["account"], "vendor": row["vendor"],
        "title": title, "detail": detail,
        "dollar_impact_usd": round(max(0.0, float(dollar_impact_usd)), 2),
        "proposed_action": proposed_action,
    }


def _check_price(
    row: dict[str, Any], sub: dict[str, Any], tolerance: float, today: date, alerts: list[dict[str, Any]]
) -> None:
    cfg_usd, exp_usd = row["configured_usd"], row["expected_monthly_usd"]
    if str(sub.get("payer") or "personal").lower() == "employer":
        row["price_status"] = "employer_paid"
        row["price_note"] = sub.get("note") or "Employer-paid seat (not personally reimbursed)"
        return
    ends_dt = _parse_date(sub.get("ends_at"))
    if sub.get("cancelled"):
        if cfg_usd is not None and cfg_usd > 0:
            if ends_dt is not None and ends_dt >= today:
                row["price_status"], row["price_note"] = "cancelling", f"Cancelled; active until {ends_dt.isoformat()}"
                return
            detail = f"Cancelled subscription is still priced at ${cfg_usd:g}/mo in ai-quotas."
            row["price_status"], row["price_note"] = "mismatch", detail
            alerts.append(_alert(
                "cancelled_still_priced", "warn", row,
                f"{row['label']}: cancelled plan still priced at ${cfg_usd:g}/mo", detail,
                dollar_impact_usd=cfg_usd,
                proposed_action="Set configured monthly price to $0 or remove cancelled subscription override.",
            ))
            return
        row["price_status"] = "cancelled"
        row["price_note"] = f"Cancelled (ends {ends_dt.isoformat()})" if ends_dt else "Cancelled"
        return
    if exp_usd is None:
        row["price_status"] = "unknown"
        return
    if exp_usd == 0:
        if cfg_usd is not None and cfg_usd > 0:
            detail = f"Configured at ${cfg_usd:g}/mo, but ledger marks this seat as $0/mo."
            row["price_status"], row["price_note"] = "mismatch", detail
            alerts.append(_alert(
                "invoice_price_mismatch", "warn", row,
                f"{row['label']}: priced ${cfg_usd:g}/mo vs $0 in ledger", detail,
                dollar_impact_usd=cfg_usd,
                proposed_action="Update configured monthly price to $0 or add invoice to billing ledger.",
            ))
        return
    if cfg_usd is None or cfg_usd <= 0:
        detail = f"Ledger shows ~${exp_usd:.2f}/mo paid, but ai-quotas has no configured price."
        row["price_status"], row["price_note"] = "missing", detail
        alerts.append(_alert(
            "missing_configured_price", "warn", row,
            f"{row['label']}: paid ~${exp_usd:.2f}/mo, unpriced in ai-quotas", detail,
            dollar_impact_usd=exp_usd,
            proposed_action=f"Set configured monthly price to ${exp_usd:.2f}/mo.",
        ))
        return
    delta_pct = (cfg_usd - exp_usd) / exp_usd
    row["delta_pct"] = round(delta_pct * 100.0, 1)
    if abs(delta_pct) > tolerance:
        paid_str = row["paid_display"] or f"${exp_usd:.2f}/mo"
        detail = f"Configured ${cfg_usd:g}/mo vs paid {paid_str} (~${exp_usd:.2f}/mo; {delta_pct:+.0%})."
        row["price_status"], row["price_note"] = "mismatch", detail
        alerts.append(_alert(
            "invoice_price_mismatch", "warn", row,
            f"{row['label']}: configured ${cfg_usd:g}/mo vs paid {paid_str}", detail,
            dollar_impact_usd=abs(cfg_usd - exp_usd),
            proposed_action=f"Update configured monthly price from ${cfg_usd:g} to ${exp_usd:.2f}/mo.",
        ))
    elif abs(delta_pct) >= VAT_INFO_THRESHOLD:
        row["price_status"] = "ok_vat"
        row["price_note"] = f"Within {tolerance:.0%} VAT/FX tolerance ({delta_pct:+.1%})"


def _check_claims(
    row: dict[str, Any], sub: dict[str, Any], invoices: list[dict[str, Any]], today: date, alerts: list[dict[str, Any]]
) -> None:
    if str(sub.get("payer") or "personal").lower() == "employer":
        row["rippling_status"] = "employer_paid"
        return
    unclaimed = [i for i in invoices if i["reimbursable"] and i["net_amount"] > 0 and i["rippling_status"] in UNCLAIMED_STATUSES]
    for inv in unclaimed:
        amt = _fmt_money(inv["net_amount"], inv["currency"])
        detail = f"Reimbursable invoice on {inv['date']} ({amt}) is {inv['rippling_status'] or 'unclaimed'} in Rippling."
        alerts.append(_alert(
            "missing_rippling_claim", "warn", row,
            f"{row['label']}: unclaimed Rippling invoice ({inv['date']}, {amt})", detail,
            dollar_impact_usd=inv["net_usd"],
            proposed_action=f"Submit {inv['date']} invoice ({amt}) for reimbursement.",
        ))
    renewal_day = sub.get("renewal_day")
    if (
        not sub.get("cancelled")
        and bool(sub.get("reimbursable_post_cutoff"))
        and str(sub.get("period") or "month").lower() == "month"
        and isinstance(renewal_day, int)
    ):
        expected_dt = _latest_expected_renewal(renewal_day, today)
        dated = [i["date_obj"] for i in invoices if not i["extra_usage"] and i["date_obj"] is not None]
        latest_dt = max(dated) if dated else None
        if latest_dt is None or latest_dt < expected_dt - timedelta(days=2):
            detail = f"Reimbursable renewal expected around {expected_dt.isoformat()} has no logged invoice/claim (latest: {latest_dt.isoformat() if latest_dt else 'none'})."
            row["claim_note"] = detail
            alerts.append(_alert(
                "overdue_renewal_claim", "warn", row,
                f"{row['label']}: renewal {expected_dt.isoformat()} not yet claimed", detail,
                dollar_impact_usd=float(row.get("expected_monthly_usd") or 0.0),
                proposed_action=f"Download {expected_dt.isoformat()} renewal invoice and submit reimbursement claim.",
            ))
    if unclaimed:
        row["rippling_status"] = "unclaimed"
    elif any(i["rippling_status"] in ("pending_approval", "submitted") for i in invoices):
        row["rippling_status"] = "pending_approval"
    elif any(i["rippling_status"] in ("approved", "paid") for i in invoices):
        row["rippling_status"] = "paid"
    elif invoices and all(i["rippling_status"] == "excluded_post_cutoff" for i in invoices):
        row["rippling_status"] = "excluded_post_cutoff"
    else:
        row["rippling_status"] = "not_reimbursable" if not sub.get("reimbursable_post_cutoff") else "none"


def _base_row(
    prov: str, acct: str | None, acct_lbl: str, title: str, vendor: str | None, **extra: Any
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "provider": prov, "account": acct, "account_label": acct_lbl, "vendor": vendor,
        "title": title, "label": f"{title} ({acct_lbl})", "plan": None, "payer": "personal",
        "in_ledger": True, "cancelled": False, "ends_at": None, "reimbursable_post_cutoff": False,
        "configured_usd": None, "expected_monthly_usd": None, "paid_display": None, "delta_pct": None,
        "price_status": "ok", "price_note": None, "rippling_status": "none", "claim_note": None,
        "latest_invoice": None, "invoice_count": 0, "pending_usd": 0.0, "unclaimed_usd": 0.0,
        "shared_usage": False, "shared_note": None, "scheduled_change": None,
        "renewal_day": None, "epochs": [],
    }
    row.update(extra)
    return row


def _build_ledger_row(
    sub: dict[str, Any], panel: dict[str, Any] | None, fx: dict[str, float],
    cutoff: date | None, tolerance: float, today_dt: date, alerts: list[dict[str, Any]],
) -> dict[str, Any]:
    prov = str(sub.get("provider") or "").strip().lower()
    acct = str(sub.get("account") or "").strip().lower() or None
    invs = [_invoice_summary(i, fx, cutoff, bool(sub.get("reimbursable_post_cutoff"))) for i in (sub.get("invoices") or []) if isinstance(i, dict)]
    invs.sort(key=lambda i: i["date"] or "", reverse=True)
    sub_cfg = (panel.get("subscription") or {}) if panel else {}
    cfg_usd = sub_cfg.get("monthly_usd")
    cfg_f = float(cfg_usd) if isinstance(cfg_usd, (int, float)) and not isinstance(cfg_usd, bool) else None
    amt_raw, period = sub.get("expected_amount"), str(sub.get("period") or "month").lower()
    paid_display = (
        f"{_fmt_money(float(amt_raw), str(sub.get('currency') or 'USD'))}/{'yr' if period == 'year' else 'mo'}"
        if isinstance(amt_raw, (int, float)) and amt_raw > 0 else None
    )
    acct_lbl = str((panel.get("account_alias") or panel.get("account_label")) if panel else (sub.get("account_label") or (acct.split("@")[0] if acct else "default")))
    title = str((panel.get("title") if panel else None) or sub.get("plan") or prov.title())
    row = _base_row(
        prov, acct, acct_lbl, title, panel.get("vendor") if panel else None,
        plan=sub.get("plan") or sub_cfg.get("plan"), payer=str(sub.get("payer") or "personal").lower(),
        cancelled=bool(sub.get("cancelled")), ends_at=sub.get("ends_at"),
        reimbursable_post_cutoff=bool(sub.get("reimbursable_post_cutoff")),
        configured_usd=cfg_f, expected_monthly_usd=_expected_monthly_usd(sub, invs, fx),
        paid_display=paid_display,
        latest_invoice={k: v for k, v in invs[0].items() if k != "date_obj"} if invs else None,
        invoice_count=len(invs),
        pending_usd=round(sum(i["net_usd"] for i in invs if i["rippling_status"] in ("pending_approval", "submitted")), 2),
        unclaimed_usd=round(sum(i["net_usd"] for i in invs if i["reimbursable"] and i["rippling_status"] in UNCLAIMED_STATUSES), 2),
        shared_usage=bool(sub.get("shared_usage")),
        shared_note=sub.get("shared_note") if isinstance(sub.get("shared_note"), str) else None,
        scheduled_change=dict(sub["scheduled_change"]) if isinstance(sub.get("scheduled_change"), dict) else None,
        renewal_day=sub.get("renewal_day") if isinstance(sub.get("renewal_day"), int) else None,
        epochs=[e for e in (sub.get("epochs") or []) if isinstance(e, dict)],
    )
    _check_price(row, sub, tolerance, today_dt, alerts)
    _check_claims(row, sub, invs, today_dt, alerts)
    return row


def _build_unverified_row(prov: str, panel: dict[str, Any], cfg_f: float, alerts: list[dict[str, Any]]) -> dict[str, Any]:
    sub_cfg = panel.get("subscription") or {}
    acct = _panel_account(panel)
    acct_lbl = panel.get("account_alias") or panel.get("account_label") or (acct.split("@")[0] if acct else "default")
    title = panel.get("title") or panel.get("vendor") or prov.title()
    row = _base_row(
        prov, acct, acct_lbl, title, panel.get("vendor"),
        plan=sub_cfg.get("plan"), payer="unknown", in_ledger=False, configured_usd=cfg_f,
        price_status="unverified", price_note="No invoice or reimbursement record in ledger", rippling_status="unverified",
    )
    detail = f"Active ${cfg_f:g}/mo seat ({sub_cfg.get('plan') or 'paid'}) has no invoice or Rippling record in the ledger."
    alerts.append(_alert(
        "unverified_active_seat", "warn", row,
        f"{row['label']}: unverified ${cfg_f:g}/mo seat (no invoice)", detail,
        dollar_impact_usd=cfg_f,
        proposed_action="Record this active subscription and its invoice in the billing ledger, or cancel it.",
    ))
    return row


def _match_panel(by_key: dict[tuple[str, str | None], dict[str, Any]], prov: str, acct: str | None) -> dict[str, Any] | None:
    if (prov, acct) in by_key:
        return by_key[(prov, acct)]
    if (prov, None) in by_key:
        return by_key[(prov, None)]
    prov_matches = [p for (p_prov, _), p in by_key.items() if p_prov == prov]
    return prov_matches[0] if len(prov_matches) == 1 else None


def evaluate_billing(
    panels: list[dict[str, Any]], *, ledger_path: Path | str | None = None, today: date | None = None
) -> dict[str, Any]:
    """Compare active panel costs against the configured billing & Rippling ledger."""
    path, ledger = load_ledger(ledger_path)
    empty = {"configured": False, "ledger_path": str(path) if path else None, "as_of": None, "cutoff_date": None, "report": None, "rows": [], "alerts": []}
    if ledger is None:
        return empty
    today_dt, cutoff = today or date.today(), _parse_date(ledger.get("cutoff_date"))
    fx = {k.upper(): float(v) for k, v in (ledger.get("default_fx_to_usd") or {}).items() if isinstance(v, (int, float))}
    tolerance = float(ledger.get("price_tolerance_pct") or DEFAULT_TOLERANCE_PCT)
    by_key = {
        (str(p.get("provider") or (p.get("subscription") or {}).get("provider") or "").lower(), _panel_account(p)): p
        for p in _dedupe_panels(panels)
    }
    matched: set[tuple[str, str | None]] = set()
    rows, alerts = [], []
    for sub in ledger.get("subscriptions") or []:
        if not isinstance(sub, dict):
            continue
        prov = str(sub.get("provider") or "").strip().lower()
        acct = str(sub.get("account") or "").strip().lower() or None
        panel = _match_panel(by_key, prov, acct)
        if panel is not None:
            matched.add((prov, _panel_account(panel)))
        rows.append(_build_ledger_row(sub, panel, fx, cutoff, tolerance, today_dt, alerts))
    for key, panel in by_key.items():
        if key in matched:
            continue
        cfg_usd = (panel.get("subscription") or {}).get("monthly_usd")
        cfg_f = float(cfg_usd) if isinstance(cfg_usd, (int, float)) and not isinstance(cfg_usd, bool) else None
        if cfg_f is not None and cfg_f >= UNVERIFIED_MIN_USD:
            rows.append(_build_unverified_row(key[0], panel, cfg_f, alerts))
    rows.sort(key=lambda r: (r["provider"], -(r["configured_usd"] or r["expected_monthly_usd"] or -1.0), r["account_label"]))
    return {"configured": True, "ledger_path": str(path), "as_of": ledger.get("as_of"), "cutoff_date": ledger.get("cutoff_date"), "report": ledger.get("report"), "rows": rows, "alerts": alerts}
