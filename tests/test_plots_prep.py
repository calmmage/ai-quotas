"""Unit tests for plot prep: reset detection + money classification (shipped code)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

# pandas is a plot optional dep — skip whole module if missing
pd = pytest.importorskip("pandas")

from ai_quotas.plots.prep import (  # noqa: E402
    RESET_ANNOTATE,
    annotates_reset,
    classify_money,
    daily_spend_for_vendor,
    fmt_tokens,
    glitch_reset_indices,
    is_deadline_rollover,
    is_priced_series,
    is_reset,
    is_session_series,
    is_snapback,
    money_summary,
    prepare,
    tokens_per_percent,
    underutilised_events,
    ResetEvent,
)
from ai_quotas.paths import samples_path  # noqa: E402


def test_is_reset_to_zero_from_real_use():
    assert is_reset(40.0, 0.5) is True


def test_is_reset_significant_absolute_drop():
    assert is_reset(50.0, 40.0) is True  # 10pp >= SIG_ABS 5


def test_is_reset_ignores_1pp_noise():
    assert is_reset(10.0, 9.0) is False


def test_is_reset_ignores_quantization_to_zero_from_tiny():
    # prior < TO_ZERO_MIN_PRIOR (3) and small drop
    assert is_reset(1.0, 0.0) is False
    assert is_reset(2.0, 0.0) is False


def test_is_reset_counts_tiny_refill_on_a_deadline_rollover():
    """2% → 0% is noise unless the published window actually ended."""
    assert is_reset(2.0, 0.0, rollover=True) is True
    assert is_reset(0.0, 0.0, rollover=True) is True
    assert is_reset(2.0, 1.5, rollover=True) is False


def test_deadline_rollover_requires_the_published_date():
    from datetime import datetime, timezone

    deadline = datetime(2026, 10, 8, 2, 23, 40, tzinfo=timezone.utc)
    opened = deadline + timedelta(days=7)
    at_deadline = deadline + timedelta(minutes=21)
    assert is_deadline_rollover(deadline, opened, at_deadline) is True
    # Same deadline, or a sliding rewrite of a few minutes, is not a new window.
    assert is_deadline_rollover(deadline, deadline, at_deadline) is False
    assert is_deadline_rollover(deadline, deadline + timedelta(minutes=30), at_deadline) is False
    # Next deadline already published, but this sample is still days early.
    assert is_deadline_rollover(deadline, opened, deadline - timedelta(days=2)) is False
    assert is_deadline_rollover(None, opened, at_deadline) is False
    # Null deadlines parse as pandas NaT. NaT is a datetime whose
    # comparisons are all False, so it must not count as a new window.
    assert is_deadline_rollover(pd.NaT, pd.NaT, at_deadline) is False
    assert is_deadline_rollover(float("nan"), float("nan"), at_deadline) is False


def test_is_reset_relative_drop():
    # 20% relative drop from 20 → 15 is 25% relative, prior >= 3
    assert is_reset(20.0, 15.0) is True


def test_classify_money_first_reset_is_burn():
    kind, usd, win, hours, label = classify_money(
        "Codex week", "Codex", remaining_before=50.0,
        period_since_last_burn=None, is_first_reset=True,
        plan="pro_200",
    )
    assert kind == "burn"
    assert usd < 0
    assert label.startswith("−$") or label == "$0"
    assert hours == 7 * 24
    assert win > 0


def test_classify_money_early_reset_is_free():
    kind, usd, win, hours, label = classify_money(
        "Codex week", "Codex", remaining_before=90.0,
        period_since_last_burn=timedelta(hours=12), is_first_reset=False,
        plan="pro_200",
    )
    assert kind == "free"
    assert usd > 0
    assert label.startswith("+$")
    # +$ is the used% refilled (10%), not leftover remaining (90%)
    assert abs(usd - 0.10 * win) < 0.01


def test_classify_money_free_is_burnt_not_leftover():
    """80% left → only the 20% already used is free (Petr 07 Sep 2026)."""
    kind, usd, win, hours, label = classify_money(
        "Codex week", "Codex", remaining_before=80.0,
        period_since_last_burn=timedelta(hours=12), is_first_reset=False,
        plan="pro_200",
    )
    assert kind == "free"
    assert abs(usd - 0.20 * win) < 0.01
    leftover = 0.80 * win
    assert usd < leftover / 2


def test_classify_money_weekly_reset_a_few_hours_short_is_lost():
    """6d 19h is the periodic week, not a bonus of the used quarter."""
    kind, usd, win, *_ = classify_money(
        "Claude week", "Claude", remaining_before=70.0,
        period_since_last_burn=timedelta(days=6, hours=19), is_first_reset=False,
        plan="max_20x",
    )
    assert kind == "burn"
    assert usd < 0
    assert abs(usd - (-0.70 * win)) < 0.02


def test_classify_money_deadline_overrides_a_short_gap():
    kind, usd, win, *_ = classify_money(
        "Codex week", "Codex", remaining_before=70.0,
        period_since_last_burn=timedelta(days=2), is_first_reset=False,
        plan="pro_200", scheduled=True,
    )
    assert kind == "burn"
    assert abs(usd - (-0.70 * win)) < 0.02


def test_classify_money_blank_plan_uses_configured_price(monkeypatch, tmp_path):
    monkeypatch.delenv("AI_QUOTAS_SUBSCRIPTIONS_JSON", raising=False)
    path = tmp_path / "subscriptions.json"
    path.write_text(
        '{"providers":{"grok":{"plan":"","monthly_usd":300,'
        '"regular_allocations":4.285714285714286,"included_resets":0}}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("AI_QUOTAS_SUBSCRIPTIONS", str(path))
    kind, usd, win, *_ = classify_money(
        "Grok week", "Grok", remaining_before=74.0,
        period_since_last_burn=timedelta(days=7, hours=6), is_first_reset=False,
        plan=float("nan"),
    )
    assert win == pytest.approx(70.0, abs=0.05)
    assert kind == "burn"
    assert usd < 0
    assert abs(usd - (-0.74 * win)) < 0.05


def test_classify_money_after_full_window_is_burn():
    kind, usd, *_ = classify_money(
        "Codex week", "Codex", remaining_before=10.0,
        period_since_last_burn=timedelta(days=8), is_first_reset=False,
        plan="pro_200",
    )
    assert kind == "burn"
    assert usd < 0


def test_annotates_reset_skips_5h_session_windows():
    from ai_quotas.plots import prep
    assert annotates_reset("Claude 5h") is False
    assert annotates_reset("Gemini 5h") is False
    assert "agy/week_opus" not in prep.LABELS
    assert "agy/5h_opus" not in prep.LABELS
    assert annotates_reset("Gemini week") is True
    assert annotates_reset("Claude week") is True
    assert annotates_reset("Claude Fable") is False
    assert annotates_reset("Codex week") is True
    assert "Claude 5h" not in RESET_ANNOTATE
    assert "Claude week" in RESET_ANNOTATE
    assert "Claude Fable" not in RESET_ANNOTATE


def test_priced_series_skips_scoped_fable():
    """Claude Fable is weekly_scoped inside weekly_all — not a second $ (Petr 07 Sep 2026)."""
    assert is_priced_series("Claude week") is True
    assert is_priced_series("Claude Fable") is False
    assert is_priced_series("Claude 5h") is False
    kind, usd, *_ = classify_money(
        "Claude Fable", "Claude", remaining_before=50.0,
        period_since_last_burn=None, is_first_reset=True,
    )
    assert kind == "reset"
    assert usd == 0.0


def test_prepare_does_not_annotate_5h_resets(tmp_path):
    import json

    def row(ts: str, window: str, used: float) -> str:
        return json.dumps(
            {
                "ts": ts,
                "provider": "claude",
                "window": window,
                "used_percent": used,
                "resets_at": None,
                "plan": None,
                "status": "ok",
                "reason": None,
                "limit": None,
                "used": None,
            }
        )

    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            [
                row("2026-08-10T10:00:00+03:00", "5h", 40.0),
                row("2026-08-10T10:30:00+03:00", "5h", 0.5),
                row("2026-08-10T10:00:00+03:00", "week", 40.0),
                row("2026-08-10T10:30:00+03:00", "week", 0.5),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _df, resets, _cutoff = prepare(samples)
    series = {r.series for r in resets}
    assert "Claude 5h" not in series
    assert "Claude week" in series


def test_prepare_prices_grok_week_that_ended_at_two_percent(tmp_path):
    """Grok week 8 Oct 2026: used 2% → 0% on the published deadline is lost quota.

    The used% floor alone ignores 2 → 0. The deadline moved forward seven days
    on that sample, so the leftover 98% of the $70 week is a burn.
    """
    from datetime import datetime, timezone

    deadline = datetime(2026, 10, 8, 2, 23, 40, tzinfo=timezone.utc)
    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            [
                _grok_week(deadline - timedelta(minutes=30), 2.0, deadline),
                _grok_week(deadline + timedelta(minutes=21), 0.0, deadline + timedelta(days=7)),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _df, resets, _cutoff = prepare(samples)
    grok = [r for r in resets if r.series == "Grok week"]
    assert len(grok) == 1
    assert grok[0].kind == "burn"
    assert grok[0].used_before == 2.0
    assert grok[0].used_after == 0.0
    assert grok[0].remaining_before == 98.0
    assert grok[0].window_usd == pytest.approx(70.0)
    assert grok[0].money_usd == pytest.approx(-68.6)
    lost = underutilised_events(resets, [], "Grok", "Grok week")
    assert len(lost) == 1
    assert lost[0]["kind"] == "quota_reset"
    assert lost[0]["usd"] == pytest.approx(68.6)


def test_prepare_ignores_two_percent_dip_before_the_deadline(tmp_path):
    """A 2% → 0% wiggle days before resets_at is not a lost week."""
    from datetime import datetime, timezone

    deadline = datetime(2026, 10, 8, 2, 23, 40, tzinfo=timezone.utc)
    early = deadline - timedelta(days=3)
    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            [
                _grok_week(early, 2.0, deadline),
                _grok_week(early + timedelta(minutes=30), 0.0, deadline),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _df, resets, _cutoff = prepare(samples)
    assert [r for r in resets if r.series == "Grok week"] == []


def _grok_week(ts, used: float, resets_at) -> str:
    import json

    return json.dumps(
        {
            "ts": ts.isoformat(),
            "provider": "grok",
            "window": "week",
            "used_percent": used,
            "resets_at": resets_at.isoformat(),
            "plan": "ultra",
            "status": "ok",
            "reason": None,
            "limit": None,
            "used": None,
        }
    )


def test_prepare_does_not_price_claude_fable(tmp_path):
    """Week + Fable reset together → one $ pill on weekly_all, not two."""
    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            [
                _quota_row("2026-08-10T10:00:00+03:00", "claude", "week", 40.0),
                _quota_row("2026-08-10T10:00:00+03:00", "claude", "week_fable", 80.0),
                _quota_row("2026-08-10T10:30:00+03:00", "claude", "week", 0.5),
                _quota_row("2026-08-10T10:30:00+03:00", "claude", "week_fable", 0.5),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _df, resets, _cutoff = prepare(samples)
    series = {r.series for r in resets}
    assert series == {"Claude week"}
    assert all(r.money_label for r in resets)


def _quota_row(ts: str, provider: str, window: str, used: float) -> str:
    import json

    return json.dumps(
        {
            "ts": ts,
            "provider": provider,
            "window": window,
            "used_percent": used,
            "resets_at": None,
            "plan": "max+default_claude_max_20x" if provider == "claude" else "pro_200",
            "status": "ok",
            "reason": None,
            "limit": None,
            "used": None,
        }
    )


def test_is_snapback_returns_to_prior_used():
    assert is_snapback(44.0, 0.0, 44.0) is True
    assert is_snapback(44.0, 0.0, 40.0) is True
    assert is_snapback(100.0, 0.0, 4.0) is False
    assert is_snapback(10.0, 1.0, 3.0) is False


def test_glitch_reset_indices_drops_single_sample_spike():
    from datetime import datetime, timezone

    t0 = datetime(2026, 9, 3, 17, 40, tzinfo=timezone.utc)
    ts = [t0, t0 + timedelta(minutes=30), t0 + timedelta(minutes=60)]
    used = [44.0, 0.0, 44.0]
    assert glitch_reset_indices(ts, used) == [1]


def test_glitch_reset_indices_drops_two_sample_island():
    from datetime import datetime, timezone

    t0 = datetime(2026, 9, 3, 17, 40, tzinfo=timezone.utc)
    ts = [t0 + timedelta(minutes=30 * i) for i in range(4)]
    used = [44.0, 0.0, 0.0, 44.0]
    assert glitch_reset_indices(ts, used) == [1, 2]


def test_glitch_reset_indices_keeps_real_reset_then_burn():
    from datetime import datetime, timezone

    t0 = datetime(2026, 9, 5, 13, 0, tzinfo=timezone.utc)
    ts = [t0 + timedelta(minutes=30 * i) for i in range(7)]
    used = [100.0, 0.0, 0.0, 0.0, 4.0, 5.0, 7.0]
    assert glitch_reset_indices(ts, used) == []


def test_glitch_reset_indices_keeps_unconfirmed_last_sample():
    from datetime import datetime, timezone

    t0 = datetime(2026, 9, 3, 17, 40, tzinfo=timezone.utc)
    ts = [t0, t0 + timedelta(minutes=30)]
    used = [44.0, 0.0]
    assert glitch_reset_indices(ts, used) == []


def test_prepare_drops_codex_glitch_keeps_real_reset(tmp_path):
    """Live 03 Sep Codex blip (44→0→44) is dropped; 05 Sep 100→0 burn is kept."""
    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            [
                _quota_row("2026-09-03T17:40:07+03:00", "codex", "week", 44.0),
                _quota_row("2026-09-03T18:10:13+03:00", "codex", "week", 0.0),
                _quota_row("2026-09-03T18:40:18+03:00", "codex", "week", 44.0),
                _quota_row("2026-09-03T19:10:24+03:00", "codex", "week", 44.0),
                _quota_row("2026-09-03T21:06:34+03:00", "codex", "week", 100.0),
                _quota_row("2026-09-03T21:36:40+03:00", "codex", "week", 0.0),
                _quota_row("2026-09-03T22:06:46+03:00", "codex", "week", 0.0),
                _quota_row("2026-09-03T22:37:07+03:00", "codex", "week", 4.0),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    df, resets, _cutoff = prepare(samples)
    series = df[df["series"] == "Codex week"].dropna(subset=["used_percent"])
    used = [float(x) for x in series["used_percent"]]
    assert 0.0 not in used[:4]
    assert used[0] == 44.0
    assert min(used) == 0.0
    assert len(resets) == 1
    assert resets[0].series == "Codex week"
    assert resets[0].used_before == 100.0
    assert resets[0].used_after == 0.0


def test_prepare_detects_weekly_reset_across_overnight_gap(tmp_path):
    """Remaining 63%→100% after a 9h hole is still a weekly reset.

    A sampling gap can hide extra burn; it cannot invent leftover quota.
    The live Claude week / Grok week refills on 13 Aug were dropped by
    the old MAX_SAMPLE_GAP skip.
    """
    import json

    def row(ts: str, provider: str, window: str, used: float) -> str:
        return json.dumps(
            {
                "ts": ts,
                "provider": provider,
                "window": window,
                "used_percent": used,
                "resets_at": None,
                "plan": None,
                "status": "ok",
                "reason": None,
                "limit": None,
                "used": None,
            }
        )

    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            [
                row("2026-08-13T08:34:00+03:00", "claude", "week", 37.0),
                row("2026-08-13T18:15:00+03:00", "claude", "week", 0.0),
                row("2026-08-13T05:03:00+03:00", "grok", "week", 35.0),
                row("2026-08-13T20:46:00+03:00", "grok", "week", 2.0),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _df, resets, _cutoff = prepare(samples)
    by_series = {r.series: r for r in resets}
    assert "Claude week" in by_series
    assert by_series["Claude week"].remaining_before == 63.0
    assert by_series["Claude week"].remaining_after == 100.0
    assert "Grok week" in by_series
    assert by_series["Grok week"].remaining_before == 65.0
    assert by_series["Grok week"].remaining_after == 98.0


def test_classify_money_5h_unpriced():
    kind, usd, win, hours, label = classify_money(
        "Claude 5h", "Claude", remaining_before=50.0,
        period_since_last_burn=None, is_first_reset=True,
    )
    assert kind == "reset"
    assert usd == 0.0
    assert label == ""
    assert hours == 5


def test_money_summary_excludes_unpriced():
    events = [
        ResetEvent(
            series="Claude 5h", vendor="Claude",
            at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
            used_before=50, used_after=0, remaining_before=50, remaining_after=100,
            period_before=None, label="reset · first", kind="reset",
            money_usd=0.0, window_usd=1.0, expected_hours=5.0, money_label="",
        ),
        ResetEvent(
            series="Codex week", vendor="Codex",
            at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
            used_before=50, used_after=0, remaining_before=50, remaining_after=100,
            period_before=None, label="−$20 · first", kind="burn",
            money_usd=-20.0, window_usd=46.0, expected_hours=168.0, money_label="−$20",
        ),
    ]
    s = money_summary(events)
    assert s["Claude"]["events"] == 0
    assert s["Codex"]["burn"] == 20.0
    assert s["TOTAL"]["events"] == 1


def test_prepare_fixture_samples():
    fixture = Path(__file__).resolve().parent / "fixtures" / "multi.jsonl"
    assert fixture.is_file()
    df, resets, cutoff = prepare(fixture)
    assert len(df) > 0
    assert "remaining_percent" in df.columns
    assert cutoff is not None
    # remaining = 100 - used when not nan
    sample = df.dropna(subset=["used_percent"]).iloc[0]
    assert abs(sample["remaining_percent"] + sample["used_percent"] - 100.0) < 1e-6


def test_session_series_and_fmt_tokens():
    assert is_session_series("Claude 5h") is True
    assert is_session_series("Claude week") is False
    assert fmt_tokens(None) == ""
    assert fmt_tokens(0) == ""
    assert "k tok" in fmt_tokens(12_000)
    assert "M tok" in fmt_tokens(2_400_000)


def test_daily_spend_for_vendor_buckets_local_days():
    from datetime import datetime, timezone

    rows = [
        {
            "provider": "claude",
            "ts": "2026-08-18T10:00:00+00:00",
            "total_tokens": 1000,
            "cost_usd": None,
        },
        {
            "provider": "claude",
            "ts": "2026-08-18T22:00:00+00:00",
            "total_tokens": 500,
            "cost_usd": None,
        },
        {
            "provider": "grok",
            "ts": "2026-08-18T10:00:00+00:00",
            "total_tokens": 99,
            "cost_usd": 0.5,
        },
    ]
    now = datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc)
    claude = daily_spend_for_vendor(rows, "Claude", days=3, now=now)
    assert len(claude) == 3
    by_date = {d["date"]: d for d in claude}
    # 18 Aug 10:00 UTC and 22:00 UTC may split across local days; both
    # tokens still land in the 3-day window.
    assert sum(d["tokens"] for d in claude) == 1500
    grok = daily_spend_for_vendor(rows, "Grok", days=3, now=now)
    grok_tok = sum(d["tokens"] for d in grok)
    grok_usd = sum(d["cost_usd"] or 0 for d in grok)
    assert grok_tok == 99
    assert abs(grok_usd - 0.5) < 1e-6


def test_tokens_per_percent_needs_delta_and_spend():
    samples = Path(__file__).resolve().parent / "fixtures" / "multi.jsonl"
    df, resets, _ = prepare(samples)
    assert tokens_per_percent(df, resets, [], "Claude") is None
    # plenty of tokens but if they fall outside the current period, still None
    old = [
        {
            "provider": "claude",
            "ts": "2020-01-01T00:00:00+00:00",
            "total_tokens": 1_000_000,
        }
    ]
    assert tokens_per_percent(df, resets, old, "Claude") is None


def test_samples_path_override_used_by_prepare(tmp_path, monkeypatch):
    fixture = Path(__file__).resolve().parent / "fixtures" / "multi.jsonl"
    # ensure env does not steal resolution when override is passed
    monkeypatch.delenv("AI_QUOTAS_SAMPLES", raising=False)
    df, resets, cutoff = prepare(fixture)
    assert len(df) > 0
    # path resolution itself
    assert samples_path(fixture) == fixture.expanduser()


def test_calibrate_panel_tokens_trims_pre_upgrade_samples_on_tier_start_day():
    from datetime import date, datetime, timezone
    import pandas as pd
    from ai_quotas.plots.prep import calibrate_panel_tokens

    tz = timezone.utc
    rows = [
        {"vendor": "Gemini · petr.b.lavrov@gmail.com", "series": "Gemini Pro (week)",
         "ts_local": pd.Timestamp(datetime(2026, 12, 9, 0, 30, tzinfo=tz)), "remaining_percent": 40.0, "plan": "Google AI Pro"},
        {"vendor": "Gemini · petr.b.lavrov@gmail.com", "series": "Gemini Pro (week)",
         "ts_local": pd.Timestamp(datetime(2026, 12, 9, 2, 0, tzinfo=tz)), "remaining_percent": 20.0, "plan": "Google AI Pro"},
        {"vendor": "Gemini · petr.b.lavrov@gmail.com", "series": "Gemini Pro (week)",
         "ts_local": pd.Timestamp(datetime(2026, 12, 9, 3, 30, tzinfo=tz)), "remaining_percent": 99.5, "plan": "Google AI Ultra"},
    ]
    df = pd.DataFrame(rows)
    spend = [{
        "provider": "agy",
        "account": "petr.b.lavrov@gmail.com",
        "ts": "2026-12-09T01:00:00+00:00",
        "total_tokens": 10_000_000,
    }]
    cal = calibrate_panel_tokens(
        df, [], spend, "Gemini · petr.b.lavrov@gmail.com", "Gemini Pro (week)",
        tier_start=date(2026, 12, 9), group_epoch_plans=True,
    )
    assert cal is None
