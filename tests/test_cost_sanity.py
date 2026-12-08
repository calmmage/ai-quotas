"""Offline unit tests for 1% token-capacity vs subscription-$ proportion checks."""

from __future__ import annotations

from ai_quotas.cost_sanity import evaluate_cost_proportions


def _panel(
    provider: str,
    vendor: str,
    account: str,
    monthly_usd: float | None,
    *,
    api_usd_per_pct: float | None = None,
    flagship_per_pct: float | None = None,
    burn_pct: float = 40.0,
    unit: str = "Opus-eq",
) -> dict:
    cal = (
        {
            "tokens_per_pct": 1_000_000.0,
            "flagship_tokens_per_pct": flagship_per_pct or (api_usd_per_pct * 200_000.0),
            "api_usd_per_pct": api_usd_per_pct,
            "flagship_unit": unit,
            "burn_pct_sampled": burn_pct,
            "segments": 4,
            "cache_share": 0.85,
        }
        if api_usd_per_pct is not None
        else None
    )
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
            "source": "catalog",
        },
        "token_calibration": cal,
    }


def test_matching_within_provider_proportions_produce_no_alerts():
    panels = [
        _panel("claude", "Claude", "alice@example.com", 200.0, api_usd_per_pct=2.0),
        _panel("claude", "Claude · bob@example.com", "bob@example.com", 100.0, api_usd_per_pct=1.0),
    ]
    res = evaluate_cost_proportions(panels)
    assert res["alerts"] == []
    by_acct = {r["account"]: r for r in res["rows"]}
    assert by_acct["bob@example.com"]["proportion_ratio"] == 1.0
    assert by_acct["bob@example.com"]["status"] == "ok"


def test_non_linear_tier_mismatch_flags_proportion_alert():
    panels = [
        _panel("claude", "Claude", "alice@example.com", 200.0, api_usd_per_pct=4.0),
        # $100 tier delivers only 1/4 the capacity of $200 tier -> 0.50x proportion.
        _panel("claude", "Claude · bob@example.com", "bob@example.com", 100.0, api_usd_per_pct=1.0),
    ]
    res = evaluate_cost_proportions(panels)
    assert len(res["alerts"]) == 1
    alert = res["alerts"][0]
    assert alert["kind"] == "proportion_mismatch"
    assert alert["account"] == "bob@example.com"
    by_acct = {r["account"]: r for r in res["rows"]}
    assert by_acct["bob@example.com"]["proportion_ratio"] == 0.5
    assert by_acct["bob@example.com"]["implied_monthly_usd"] == 50.0


def test_unpriced_calibrated_plan_estimates_implied_cost():
    panels = [
        _panel("codex", "Codex", "alice@example.com", 200.0, api_usd_per_pct=2.0, unit="Sol-eq"),
        _panel("codex", "Codex · work@example.com", "work@example.com", None, api_usd_per_pct=1.0, unit="Sol-eq"),
    ]
    res = evaluate_cost_proportions(panels)
    assert any(a["kind"] == "unpriced_calibrated" for a in res["alerts"])
    by_acct = {r["account"]: r for r in res["rows"]}
    assert by_acct["work@example.com"]["implied_monthly_usd"] == 100.0


def test_low_burn_and_uncalibrated_panels_stay_silent():
    panels = [
        _panel("claude", "Claude", "alice@example.com", 200.0, api_usd_per_pct=4.0, burn_pct=30.0),
        _panel("claude", "Claude · tiny@example.com", "tiny@example.com", 100.0, api_usd_per_pct=0.5, burn_pct=6.0),
        _panel("claude", "Claude · idle@example.com", "idle@example.com", 20.0, api_usd_per_pct=None),
    ]
    res = evaluate_cost_proportions(panels)
    assert res["alerts"] == []


def test_shared_accounts_excluded_from_mismatch_and_compute_share_or_lower_bound():
    panels = [
        _panel("claude", "Claude", "solo@example.com", 200.0, api_usd_per_pct=20.0),
        # Shared seat shows 40% of expected solo rate -> must NOT alert, reports personal_share=0.4
        _panel("claude", "Claude · team@example.com", "team@example.com", 100.0, api_usd_per_pct=4.0),
        # Grok has no solo reference -> marks yield_is_lower_bound=True and stays silent
        _panel("grok", "Grok", "solo@example.com", 214.5, api_usd_per_pct=1.8, unit="Grok-eq"),
    ]
    shared_keys = {("claude", "team@example.com"), ("grok", "solo@example.com")}
    res = evaluate_cost_proportions(panels, shared_keys=shared_keys)
    assert res["alerts"] == []
    by_key = {(r["provider"], r["account"]): r for r in res["rows"]}
    team = by_key[("claude", "team@example.com")]
    assert team["status"] == "shared"
    assert team["shared_usage"] is True
    assert team["personal_share"] == 0.4
    assert team["others_share"] == 0.6
    grok = by_key[("grok", "solo@example.com")]
    assert grok["status"] == "shared"
    assert grok["yield_is_lower_bound"] is True


def test_employer_seat_and_high_yield_overflow_do_not_warn():
    panels = [
        _panel("claude", "Claude", "solo@example.com", 200.0, api_usd_per_pct=20.0),
        # $20 tier delivering $4/1% vs $200 delivering $20/1% -> prop_ratio=2.0 -> calm high_yield
        _panel("claude", "Claude · overflow@example.com", "overflow@example.com", 20.0, api_usd_per_pct=4.0),
        # Employer-paid unpriced seat -> employer_paid, no unpriced_calibrated warn
        _panel("claude", "Claude · work@example.com", "work@example.com", None, api_usd_per_pct=8.0),
    ]
    res = evaluate_cost_proportions(panels, employer_keys={("claude", "work@example.com")})
    assert res["alerts"] == []
    by_acct = {r["account"]: r for r in res["rows"]}
    assert by_acct["overflow@example.com"]["status"] == "high_yield"
    assert by_acct["work@example.com"]["status"] == "employer_paid"
