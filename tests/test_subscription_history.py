"""Offline unit tests for temporal subscription history & calibration outlier filtering."""

from __future__ import annotations

from datetime import UTC, date, datetime

from ai_quotas.billing_audit import evaluate_billing
from ai_quotas.cost_sanity import evaluate_cost_proportions
from ai_quotas.subscription_history import (
    build_subscription_timeline,
    filter_calibration_segments,
    is_shared_account,
    tier_calibration_start,
)


def _seg(t0: float, t1: float, delta: float, raw: float, api_usd: float) -> dict:
    return {"t0": t0, "t1": t1, "delta_pct": delta, "raw": raw, "api_usd": api_usd}


def test_filter_stage1_drops_unsynced_holes_on_solo_but_keeps_shared():
    segs = [
        _seg(100, 200, 10.0, 20_000, 0.2),   # 2k tok/1% (< 50k floor) -> hole on solo
        _seg(200, 300, 10.0, 2_000_000, 40.0),  # 200k tok/1%, $4/1%
        _seg(300, 400, 10.0, 2_500_000, 50.0),  # 250k tok/1%, $5/1%
    ]
    kept_solo, dropped_solo = filter_calibration_segments(segs, is_shared=False, first_spend_ts=150)
    assert len(kept_solo) == 2
    assert len(dropped_solo) == 1
    assert dropped_solo[0]["reason"] == "unsynced_coverage_hole"

    # Shared accounts legitimately show low local tok/1% when other users burn quota.
    kept_shared, dropped_shared = filter_calibration_segments(segs, is_shared=True, first_spend_ts=150)
    assert len(kept_shared) == 3
    assert dropped_shared == []


def test_filter_stage2_trims_extreme_rate_outliers_when_n_ge_5():
    segs = [
        _seg(100, 200, 5.0, 2_000_000, 20.0),   # $4.0/1%
        _seg(200, 300, 5.0, 2_000_000, 22.0),   # $4.4/1%
        _seg(300, 400, 5.0, 2_000_000, 24.0),   # $4.8/1%
        _seg(400, 500, 5.0, 2_000_000, 25.0),   # $5.0/1%
        _seg(500, 600, 5.0, 2_000_000, 1.5),    # $0.3/1% (< 0.20x median ~4.8) -> outlier
        _seg(600, 700, 5.0, 2_000_000, 150.0),  # $30.0/1% (> 4.0x median ~4.8) -> outlier
    ]
    kept, dropped = filter_calibration_segments(segs, is_shared=False)
    assert len(kept) == 4
    reasons = [d["reason"] for d in dropped]
    assert reasons == ["rate_outlier", "rate_outlier"]


def test_tier_calibration_start_crosses_policy_flip_but_clips_price_upgrade():
    hints = {
        "epochs_by_key": {
            ("codex", "alice@example.com"): [
                {"start": "2026-09-01", "end": "2026-11-15", "plan": "Codex Pro", "monthly_usd": 200.0, "reimbursable": True},
                {"start": "2026-11-16", "end": "2026-11-29", "plan": "Codex Pro", "monthly_usd": 200.0, "reimbursable": False},
                {"start": "2026-11-30", "end": None, "plan": "Codex Pro Max", "monthly_usd": 500.0, "reimbursable": False},
            ],
            ("claude", "alice@example.com"): [
                {"start": "2026-09-23", "end": "2026-11-15", "plan": "Claude Max 20x", "monthly_usd": 200.0, "reimbursable": True},
                {"start": "2026-11-16", "end": None, "plan": "Claude Max 20x", "monthly_usd": 200.0, "reimbursable": False},
            ],
        }
    }
    # Upgraded tier on Nov 30 -> clipped to Nov 30.
    start_codex, has_ep = tier_calibration_start("codex", "alice@example.com", hints, now_dt=date(2026, 12, 7))
    assert has_ep is True
    assert start_codex == date(2026, 11, 30)

    # Same tier across Nov 15 reimbursement flip -> walks back to Sep 23.
    start_claude, has_ep2 = tier_calibration_start("claude", "alice@example.com", hints, now_dt=date(2026, 12, 7))
    assert has_ep2 is True
    assert start_claude == date(2026, 9, 23)


def test_is_shared_account_handles_none_for_single_account_provider():
    hints = {"shared_keys": {("grok", "alice@example.com"), ("claude", "team@example.com")}}
    assert is_shared_account("grok", None, hints) is True
    assert is_shared_account("grok", "alice@example.com", hints) is True
    assert is_shared_account("claude", "team@example.com", hints) is True
    assert is_shared_account("claude", "solo@example.com", hints) is False


def test_build_subscription_timeline_rollups_splits_and_discrepancies(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text(
        """{
            "schema_version": 2,
            "as_of": "2026-12-07",
            "cutoff_date": "2026-11-15",
            "price_tolerance_pct": 0.12,
            "default_fx_to_usd": {"USD": 1.0},
            "subscriptions": [
                {
                    "provider": "claude",
                    "account": "solo@example.com",
                    "plan": "Claude Max 20x",
                    "expected_amount": 200.0,
                    "currency": "USD",
                    "period": "month",
                    "reimbursable_post_cutoff": false,
                    "epochs": [
                        {"start": "2026-10-01", "end": "2026-11-15", "plan": "Claude Max 20x", "monthly_usd": 200.0, "reimbursable": true},
                        {"start": "2026-11-16", "end": null, "plan": "Claude Max 20x", "monthly_usd": 200.0, "reimbursable": false}
                    ],
                    "invoices": []
                },
                {
                    "provider": "claude",
                    "account": "shared@example.com",
                    "plan": "Claude Max 5x",
                    "expected_amount": 100.0,
                    "currency": "USD",
                    "period": "month",
                    "shared_usage": true,
                    "shared_note": "Used by 2 teammates",
                    "reimbursable_post_cutoff": false,
                    "epochs": [
                        {"start": "2026-11-01", "end": null, "plan": "Claude Max 5x", "monthly_usd": 100.0, "reimbursable": false}
                    ],
                    "invoices": []
                },
                {
                    "provider": "codex",
                    "account": "solo@example.com",
                    "plan": "Codex Pro Max",
                    "expected_amount": 500.0,
                    "currency": "USD",
                    "period": "month",
                    "reimbursable_post_cutoff": false,
                    "scheduled_change": {
                        "date": "2026-12-30",
                        "to_plan": "Codex Pro",
                        "to_monthly_usd": 200.0,
                        "savings_monthly_usd": 300.0
                    },
                    "epochs": [
                        {"start": "2026-11-30", "end": null, "plan": "Codex Pro Max", "monthly_usd": 500.0, "reimbursable": false}
                    ],
                    "invoices": []
                }
            ]
        }""",
        encoding="utf-8",
    )

    def _pnl(prov: str, acct: str, usd: float, api_pct: float, dropped: list | None = None) -> dict:
        return {
            "provider": prov,
            "vendor": prov.title(),
            "title": prov.title(),
            "account": acct,
            "account_label": acct.split("@")[0],
            "configured": True,
            "subscription": {"provider": prov, "plan": "test", "monthly_usd": usd, "window_hours": 168},
            "token_calibration": {
                "tokens_per_pct": 1_000_000.0,
                "flagship_tokens_per_pct": api_pct * 200_000.0,
                "api_usd_per_pct": api_pct,
                "raw_api_usd_per_pct": api_pct,
                "flagship_unit": "Opus-eq",
                "burn_pct_sampled": 50.0,
                "segments": 5,
                "cache_share": 0.8,
                "outliers_filtered": len(dropped or []),
                "dropped_segments": dropped or [],
                "dominant_model": "claude-opus-4-6",
                "dominant_model_share": 0.9,
            },
        }

    dropped = [{"start": "2026-11-20T10:00", "end": "2026-11-20T11:00", "delta_pct": 4.0, "raw_api_usd_per_pct": 0.1, "tokens_per_pct": 8000, "reason": "unsynced_coverage_hole"}]
    panels = [
        _pnl("claude", "solo@example.com", 200.0, 20.0, dropped=dropped),
        _pnl("claude", "shared@example.com", 100.0, 4.0),  # 40% personal share on shared seat
        _pnl("codex", "solo@example.com", 500.0, 3.0),     # low yield: 300/500 = 0.6x (< 8x)
    ]
    hints = {
        "shared_keys": {("claude", "shared@example.com")},
        "shared_notes": {("claude", "shared@example.com"): "Used by 2 teammates"},
        "employer_keys": set(),
        "epochs_by_key": {},
        "scheduled_by_key": {},
    }
    props = evaluate_cost_proportions(panels, shared_keys=hints["shared_keys"], shared_notes=hints["shared_notes"])
    bill = evaluate_billing(panels, ledger_path=ledger_path, today=date(2026, 12, 7))
    ts = datetime(2026, 12, 6, 12, 0, tzinfo=UTC).isoformat()
    spend_rows = [{
        "ts": ts, "provider": "claude", "account": "solo@example.com", "model": "claude-opus-4-6",
        "tokens": 1_000_000, "input_tokens": 100_000, "cache_creation_tokens": 0, "cache_read_tokens": 800_000,
        "output_tokens": 100_000, "cost_usd": 0.0, "api_equiv_usd": 45.0, "flagship_equiv_tokens": 9_000_000.0,
    }]
    tl = build_subscription_timeline(
        None, [], spend_rows, panels, props, bill, weeks=6, hints=hints, today=date(2026, 12, 7),
    )
    assert tl["summary"]["active_paid_count"] == 3
    assert tl["summary"]["monthly_run_rate_usd"] == 800.0
    assert tl["summary"]["scheduled_savings_monthly_usd"] == 300.0
    assert tl["summary"]["next_scheduled_date"] == "2026-12-30"
    assert tl["summary"]["outliers_filtered_count"] == 1
    assert len(tl["weekly"]) == 6
    assert len(tl["shared_splits"]) == 1
    assert tl["shared_splits"][0]["personal_share"] == 0.4
    # Shared account must NOT produce a proportion_mismatch discrepancy.
    warn_accts = {(d.get("provider"), d.get("account"), d.get("kind")) for d in tl["discrepancies"] if d.get("severity") == "warn"}
    assert ("claude", "shared@example.com", "proportion_mismatch") not in warn_accts
    assert any(d.get("provider") == "codex" and d.get("severity") == "warn" for d in tl["discrepancies"])


def test_idle_employer_discrepancies_skips_pick_never_accounts() -> None:
    from ai_quotas.subscription_history import _idle_employer_discrepancies

    def _p(prov: str, acct: str, rem: float) -> dict:
        return {
            "provider": prov,
            "account": acct,
            "configured": True,
            "series": [{"window": "week", "focus": True, "y": [rem]}],
        }

    panels = [
        _p("codex", "solo@example.com", 10.0),
        _p("codex", "team@example.com", 99.0),
        _p("claude", "solo@example.com", 15.0),
        _p("claude", "active-work@example.com", 99.0),
    ]
    accounts = [
        {"provider": "codex", "account": "solo@example.com", "account_label": "solo", "title": "Codex", "payer": "personal", "cancelled": False, "current_monthly_usd": 200.0},
        {"provider": "codex", "account": "team@example.com", "account_label": "work", "title": "Codex", "payer": "employer", "cancelled": False, "current_monthly_usd": 0.0, "calibration": {"api_usd_per_pct": 1.0}},
        {"provider": "claude", "account": "solo@example.com", "account_label": "solo", "title": "Claude", "payer": "personal", "cancelled": False, "current_monthly_usd": 200.0},
        {"provider": "claude", "account": "active-work@example.com", "account_label": "work", "title": "Claude", "payer": "employer", "cancelled": False, "current_monthly_usd": 0.0, "calibration": {"api_usd_per_pct": 5.0}},
    ]
    never = {"codex": {"team@example.com": "team seat cap"}}
    found = _idle_employer_discrepancies(panels, accounts, never=never)
    assert [(d["provider"], d["account"]) for d in found] == [("claude", "active-work@example.com")]
