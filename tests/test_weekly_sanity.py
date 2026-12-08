"""Offline unit tests for weekly subscriptions auto-refresh and Lev's card summary."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from ai_quotas.weekly_sanity import (
    format_weekly_card,
    is_weekly_due,
    iso_week_key,
    run_weekly_sanity,
)


def _sample_sanity() -> dict:
    return {
        "timeline": {
            "as_of": "2026-12-07",
            "summary": {
                "active_paid_count": 7,
                "monthly_run_rate_usd": 1249.49,
                "reimbursable_monthly_usd": 414.50,
                "personal_monthly_usd": 834.99,
                "scheduled_savings_monthly_usd": 300.0,
                "next_scheduled_date": "2026-12-30",
                "api_equiv_7d_usd": 2400.0,
                "sub_cost_7d_usd": 287.3,
                "blended_yield_7d": 8.35,
                "api_equiv_30d_usd": 9800.0,
                "sub_cost_30d_usd": 1249.49,
                "blended_yield_30d": 7.84,
                "outliers_filtered_count": 3,
            },
            "accounts": [
                {
                    "title": "Claude Max 20x",
                    "account_label": "solo",
                    "shared_usage": False,
                    "calibration": {
                        "api_usd_per_pct": 21.5,
                        "yield_per_usd": 45.0,
                        "dominant_model": "claude-opus-4-6",
                    },
                }
            ],
            "shared_splits": [
                {
                    "title": "Claude Max 5x",
                    "account_label": "shared",
                    "personal_share": 0.41,
                    "others_share": 0.59,
                },
                {
                    "title": "Grok Ultra",
                    "account_label": "main",
                    "local_api_usd_per_pct": 1.85,
                    "yield_per_usd": 3.7,
                    "lower_bound": True,
                },
            ],
            "outliers": [
                {"provider": "claude", "account_label": "solo", "reason": "unsynced_coverage_hole"},
            ],
            "discrepancies": [
                {
                    "severity": "warn",
                    "title": "Codex Pro Max (solo): low yield (6.2× on $500/mo)",
                    "proposed_action": "Downgrade to $200/mo on 2026-12-30.",
                    "dollar_impact_usd": 500.0,
                }
            ],
        }
    }


def test_is_weekly_due_respects_enabled_schedule_dedupe_and_catchup():
    cfg_off = {"enabled": False}
    mon_0930 = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
    mon_0900 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
    tue_0800 = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
    wed_1000 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    next_mon = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
    cfg = {"enabled": True, "weekday": 0, "hour_local": 9, "minute_local": 30}

    assert is_weekly_due({}, mon_0930, cfg_off) is False
    assert is_weekly_due({}, mon_0900, cfg) is False
    assert is_weekly_due({}, mon_0930, cfg) is True
    assert is_weekly_due({"weekly_sanity": iso_week_key(mon_0930)}, mon_0930, cfg) is False
    # Catch-up on Tuesday if Monday was missed, but not Wednesday.
    assert is_weekly_due({}, tue_0800, cfg) is True
    assert is_weekly_due({}, wed_1000, cfg) is False
    # Next ISO week becomes due again.
    assert is_weekly_due({"weekly_sanity": iso_week_key(mon_0930)}, next_mon, cfg) is True


def test_format_weekly_card_structure_and_optional_tg_kit_lint():
    card, fallback = format_weekly_card(
        _sample_sanity(),
        week_key="2026-W50",
        dashboard_url="https://example.ts.net/quotas/#subscriptions",
        quotas_url="https://example.ts.net/quotas/#quotas",
    )
    assert "{chart}" in card
    assert "{bulb}" in card
    assert "<details><summary>1% values, shared splits &amp; filtered outliers</summary>" in card
    assert "Downgrade to $200/mo" in card
    assert "~41% you / ~59% others" in card
    assert "≥$1.85/1%" in card
    assert "https://example.ts.net/quotas/#subscriptions" in card
    assert "Weekly AI Subscriptions" in fallback

    try:
        import tg_kit

        issues = tg_kit.lint_rich_html(card)
        assert issues == [], f"tg_kit lint issues: {issues}"
    except ImportError:
        pass


def test_run_weekly_sanity_sends_once_and_persists_state(tmp_path: Path, monkeypatch):
    panels_file = tmp_path / "panels.json"
    panels_file.write_text(json.dumps({"sanity_check": _sample_sanity()}), encoding="utf-8")
    state_file = tmp_path / "state.json"

    monkeypatch.setattr(
        "ai_quotas.config.section",
        lambda name: {
            "enabled": True,
            "weekday": 0,
            "hour_local": 9,
            "minute_local": 30,
            "dashboard_url": "https://example.ts.net/quotas/#subscriptions",
        }
        if name == "weekly_summary"
        else {},
    )
    sent: list[tuple[str, str]] = []

    def _mock_sender(card: str, fb: str) -> str:
        sent.append((card, fb))
        return "sent"

    mon = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    res1 = run_weekly_sanity(
        panels_file=panels_file,
        state_file=state_file,
        now=mon,
        send=True,
        force=False,
        refresh=False,
        sender=_mock_sender,
    )
    assert res1["delivery"] == "sent"
    assert len(sent) == 1
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["weekly_sanity"] == iso_week_key(mon)

    # Second call in the same ISO week skips.
    res2 = run_weekly_sanity(
        panels_file=panels_file,
        state_file=state_file,
        now=mon,
        send=True,
        force=False,
        refresh=False,
        sender=_mock_sender,
    )
    assert res2["delivery"] == "not-due"
    assert len(sent) == 1
