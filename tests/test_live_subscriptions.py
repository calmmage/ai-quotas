"""Tests for live subscription discovery, TTL refresh, and sanity-check triggers."""
from __future__ import annotations

import json
import time
from pathlib import Path

from ai_quotas import live_subscriptions, subscriptions


def _profile(org_type: str, tier: str, email: str, *, has_max: bool = False, has_pro: bool = False) -> dict:
    return {
        "account": {"email": email, "has_claude_max": has_max, "has_claude_pro": has_pro},
        "organization": {
            "organization_type": org_type,
            "rate_limit_tier": tier,
            "plan_display_name": "Pro" if org_type == "claude_pro" else "Ultra",
            "subscription_status": "active",
        },
    }


def _usage(*, include_fable: bool, extra_funded: bool = False) -> dict:
    limits = [
        {"kind": "session", "percent": 10},
        {"kind": "weekly_all", "percent": 20},
    ]
    if include_fable:
        limits.append({"kind": "weekly_scoped", "percent": 30, "scope": {"model": {"display_name": "Fable"}}})
    return {
        "limits": limits,
        "spend": {
            "enabled": extra_funded,
            "credits_can_pay": "yes" if extra_funded else "no",
            "disabled_reason": None if extra_funded else "no_credits",
        },
    }


def test_pro_20_without_credits_has_no_fable(tmp_path: Path) -> None:
    store_file = tmp_path / "live-subscriptions.json"
    rec = live_subscriptions.record_from_claude_probe(
        "msuorange@gmail.com",
        _profile("claude_pro", "default_claude_ai", "msuorange@gmail.com", has_pro=True),
        _usage(include_fable=False, extra_funded=False),
        oauth_plan="max+default_claude_max_20x",  # stale sign-in plan!
        path=store_file,
    )
    assert rec is not None
    assert rec["plan"] == "pro+default_claude_ai"
    assert rec["monthly_usd"] == 20.0
    assert rec["fable_included"] is False
    assert rec["fable_available"] is False
    assert rec["sanity_warnings"] == []
    # Verify persisted on disk
    persisted = json.loads(store_file.read_text(encoding="utf-8"))
    assert persisted["accounts"]["claude:msuorange@gmail.com"]["fable_available"] is False


def test_pro_20_with_funded_credits_enables_fable(tmp_path: Path) -> None:
    store_file = tmp_path / "live-subscriptions.json"
    rec = live_subscriptions.record_from_claude_probe(
        "swiss@example.com",
        _profile("claude_pro", "default_claude_ai", "swiss@example.com", has_pro=True),
        _usage(include_fable=False, extra_funded=True),
        path=store_file,
    )
    assert rec is not None
    assert rec["monthly_usd"] == 20.0
    assert rec["fable_included"] is False
    assert rec["extra_credits_funded"] is True
    assert rec["fable_available"] is True


def test_max_20x_and_team_5x_include_fable(tmp_path: Path) -> None:
    store_file = tmp_path / "live-subscriptions.json"
    max_rec = live_subscriptions.record_from_claude_probe(
        "main@example.com",
        _profile("claude_max", "default_claude_max_20x", "main@example.com", has_max=True),
        _usage(include_fable=True),
        path=store_file,
    )
    team_rec = live_subscriptions.record_from_claude_probe(
        "work@example.com",
        _profile("claude_team", "default_claude_max_5x", "work@example.com"),
        _usage(include_fable=True),
        path=store_file,
    )
    assert max_rec is not None and max_rec["monthly_usd"] == 200.0 and max_rec["fable_available"] is True
    assert team_rec is not None and team_rec["monthly_usd"] == 100.0 and team_rec["fable_available"] is True


def test_sanity_checks_and_ttl() -> None:
    pro_rec = {
        "monthly_usd": 20.0,
        "fable_available": False,
        "extra_credits_funded": False,
        "oauth_signin_plan": "pro+default_claude_ai",
        "refreshed_epoch": time.time() - 90_000,
    }
    assert live_subscriptions.is_stale(pro_rec, ttl=86_400) is True
    assert live_subscriptions.is_stale({**pro_rec, "refreshed_epoch": time.time() - 60}, ttl=86_400) is False

    # Window appears on cached no-fable plan -> triggers sanity warning
    assert "fable_window_present_on_no_fable_plan" in live_subscriptions.check_sanity(
        pro_rec, observed_windows={"week", "week_fable"}
    )
    # OAuth sign-in tier changed -> triggers sanity warning
    assert "oauth_signin_tier_changed" in live_subscriptions.check_sanity(
        pro_rec, oauth_plan="max+default_claude_max_20x"
    )
    # Panel price mismatch & empirical cost mismatch -> triggers sanity warnings
    w = live_subscriptions.check_sanity(pro_rec, panel_monthly_usd=200.0, cost_sanity_status="proportion_mismatch")
    assert "panel_price_mismatch" in w
    assert "empirical_cost_proportion_mismatch" in w

    # Fable plan suddenly missing week_fable -> triggers sanity warning
    fable_rec = {"monthly_usd": 200.0, "fable_available": True, "extra_credits_funded": False}
    assert "fable_window_missing_for_fable_plan" in live_subscriptions.check_sanity(
        fable_rec, observed_windows={"5h", "week"}
    )


def test_subscriptions_resolve_claude_pro_and_free() -> None:
    assert subscriptions.resolve("claude", "claude_pro", {})["monthly_usd"] == 20.0
    assert subscriptions.resolve("claude", "default_claude_ai", {})["monthly_usd"] == 20.0
    assert subscriptions.resolve("claude", "free", {})["monthly_usd"] == 0.0
