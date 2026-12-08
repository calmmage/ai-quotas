"""Offline unit tests for invoice & Rippling reimbursement billing audit."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ai_quotas.billing_audit import evaluate_billing


def _panel(provider: str, vendor: str, account: str, monthly_usd: float | None) -> dict:
    return {
        "provider": provider,
        "vendor": vendor,
        "title": vendor,
        "account": account,
        "account_label": account.split("@")[0],
        "configured": True,
        "subscription": {
            "provider": provider,
            "plan": "test",
            "monthly_usd": monthly_usd,
            "window_hours": 168,
        },
    }


def test_unconfigured_ledger_returns_empty():
    res = evaluate_billing([_panel("claude", "Claude", "alice@example.com", 200.0)])
    assert res["configured"] is False
    assert res["alerts"] == []


def test_vat_tolerance_mismatch_employer_cancellation_and_claims(tmp_path: Path):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(
        json.dumps({
            "as_of": "2026-12-03",
            "cutoff_date": "2026-11-15",
            "price_tolerance_pct": 0.12,
            "default_fx_to_usd": {"USD": 1.0, "CHF": 1.1916},
            "subscriptions": [
                {
                    "provider": "claude",
                    "account": "alice@example.com",
                    "plan": "Claude Max 20x",
                    "expected_amount": 216.20,
                    "currency": "USD",
                    "period": "month",
                    "reimbursable_post_cutoff": False,
                    "invoices": [
                        {"date": "2026-10-23", "amount": 216.20, "currency": "USD", "rippling_status": "pending_approval"},
                        {"date": "2026-11-23", "amount": 216.20, "currency": "USD", "rippling_status": "excluded_post_cutoff", "reimbursable": False},
                    ],
                },
                {
                    "provider": "claude",
                    "account": "work@example.com",
                    "plan": "Claude Team",
                    "payer": "employer",
                    "expected_amount": 0,
                    "currency": "USD",
                    "invoices": [],
                },
                {
                    "provider": "grok",
                    "account": "alice@example.com",
                    "plan": "Grok Ultra",
                    "expected_amount": 180.0,
                    "currency": "CHF",
                    "period": "month",
                    "renewal_day": 13,
                    "reimbursable_post_cutoff": True,
                    "invoices": [
                        {"date": "2026-11-13", "amount": 180.0, "currency": "CHF", "rippling_status": "unclaimed"},
                    ],
                },
                {
                    "provider": "agy",
                    "account": "future-cancel@example.com",
                    "plan": "AI Plus",
                    "expected_amount": 4.99,
                    "currency": "USD",
                    "cancelled": True,
                    "ends_at": "2026-12-11",
                    "invoices": [],
                },
                {
                    "provider": "agy",
                    "account": "expired-cancel@example.com",
                    "plan": "AI Pro",
                    "expected_amount": 20.0,
                    "currency": "USD",
                    "cancelled": True,
                    "ends_at": "2026-11-30",
                    "invoices": [],
                },
                {
                    "provider": "agy",
                    "account": "overdue@example.com",
                    "plan": "AI Ultra",
                    "expected_amount": 200.0,
                    "currency": "USD",
                    "period": "month",
                    "renewal_day": 1,
                    "reimbursable_post_cutoff": True,
                    "invoices": [
                        {"date": "2026-11-01", "amount": 200.0, "currency": "USD", "rippling_status": "paid"},
                    ],
                },
            ],
        }),
        encoding="utf-8",
    )
    panels = [
        _panel("claude", "Claude", "alice@example.com", 200.0),
        _panel("claude", "Claude · work@example.com", "work@example.com", 100.0),
        _panel("claude", "Claude · unverified@example.com", "unverified@example.com", 20.0),
        _panel("grok", "Grok", "alice@example.com", 300.0),
        _panel("agy", "Gemini · future-cancel@example.com", "future-cancel@example.com", 4.99),
        _panel("agy", "Gemini · expired-cancel@example.com", "expired-cancel@example.com", 20.0),
        _panel("agy", "Gemini · overdue@example.com", "overdue@example.com", 200.0),
    ]
    res = evaluate_billing(panels, ledger_path=ledger, today=date(2026, 12, 7))
    assert res["configured"] is True
    by_key = {(r["provider"], r["account"]): r for r in res["rows"]}
    assert by_key[("claude", "alice@example.com")]["price_status"] == "ok_vat"
    assert by_key[("claude", "work@example.com")]["price_status"] == "employer_paid"
    assert by_key[("agy", "future-cancel@example.com")]["price_status"] == "cancelling"
    assert by_key[("grok", "alice@example.com")]["price_status"] == "mismatch"

    kinds = {a["kind"] for a in res["alerts"]}
    assert kinds == {
        "invoice_price_mismatch",
        "missing_rippling_claim",
        "cancelled_still_priced",
        "overdue_renewal_claim",
        "unverified_active_seat",
    }
    assert all(a.get("proposed_action") for a in res["alerts"])
    assert all(isinstance(a.get("dollar_impact_usd"), (int, float)) for a in res["alerts"])


def test_schema_v2_fields_pass_through_to_rows(tmp_path: Path):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(
        json.dumps({
            "schema_version": 2,
            "as_of": "2026-12-07",
            "subscriptions": [
                {
                    "provider": "codex",
                    "account": "alice@example.com",
                    "plan": "Codex Pro Max",
                    "expected_amount": 500.0,
                    "currency": "USD",
                    "period": "month",
                    "renewal_day": 30,
                    "shared_usage": False,
                    "scheduled_change": {"date": "2026-12-30", "to_plan": "Codex Pro", "to_monthly_usd": 200.0},
                    "epochs": [{"start": "2026-11-30", "end": None, "plan": "Codex Pro Max", "monthly_usd": 500.0}],
                    "invoices": [],
                }
            ],
        }),
        encoding="utf-8",
    )
    res = evaluate_billing([_panel("codex", "Codex", "alice@example.com", 500.0)], ledger_path=ledger, today=date(2026, 12, 7))
    row = res["rows"][0]
    assert row["renewal_day"] == 30
    assert row["scheduled_change"]["to_monthly_usd"] == 200.0
    assert len(row["epochs"]) == 1
