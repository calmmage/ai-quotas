"""Tests for next-day event bundling, multi-account coverage, and urgent fast-burn-no-reset."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_quotas import alerts, morning, urgent_burn
from ai_quotas.reset_credits import WEB_SOURCE, credit_row, none_row
from ai_quotas.storage import append_reset_credits, append_samples

NOW = datetime(2026, 12, 12, 6, 0, tzinfo=UTC)  # 09:00 Moscow
CHECK = next(
    (
        p for p in (
            Path.home() / ".agy-profiles/main/.agents/skills/write:telegram-formatting/check.py",
            Path.home() / ".claude/skills/write:telegram-formatting/check.py",
            Path.home() / ".agents/skills/write:telegram-formatting/check.py",
        )
        if p.is_file()
    ),
    None,
)


def _sample(provider: str, account: str, used: float, ts: datetime, reset: datetime, window: str = "week", **extra):
    return {
        "provider": provider, "account": account, "window": window,
        "ts": ts.isoformat(), "observed_at": ts.isoformat(),
        "resets_at": reset.isoformat(), "status": "ok", "used_percent": used,
        **extra,
    }


def _fast_burn_series(
    provider: str, account: str, *, used_start: float = 20.0, used_now: float = 56.0,
    hours_ago: float = 3.0, hours_to_reset: float = 96.0, window: str = "week",
    now: datetime = NOW, **extra,
) -> list[dict]:
    reset = now + timedelta(hours=hours_to_reset)
    return [
        _sample(provider, account, used_start, now - timedelta(hours=hours_ago), reset, window, **extra),
        _sample(provider, account, used_now, now, reset, window, **extra),
    ]


@pytest.fixture(autouse=True)
def _isolated_config(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_QUOTAS_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setenv("AI_QUOTAS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AI_QUOTAS_ALERTS", "on")


def test_multi_account_bundling_excludes_barred_and_dedupes_agy_gemini(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[cancelled_accounts.claude]\n'
        '"off@x.com" = true\n'
        '[pick_never.codex]\n'
        '"barred@x.com" = "do not use"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("AI_QUOTAS_CONFIG", str(cfg))
    db, state = tmp_path / "q.sqlite3", tmp_path / "state.json"
    soon = NOW + timedelta(hours=18)
    far = NOW + timedelta(hours=100)
    append_samples(db, [
        # Non-primary active Codex account gets bundled
        _sample("codex", "main@x.com", 50.0, NOW, far),
        _sample("codex", "shared@x.com", 10.0, NOW, soon),
        # Barred Codex & cancelled Claude are ignored
        _sample("codex", "barred@x.com", 10.0, NOW, soon),
        _sample("claude", "off@x.com", 10.0, NOW, soon),
        # AGY with both week_gemini_flash and week_gemini_pro burning emits 1 burn event, not 2
        _sample("agy", "ultra@x.com", 78.0, NOW - timedelta(hours=1), far, "week_gemini_flash"),
        _sample("agy", "ultra@x.com", 82.0, NOW, far, "week_gemini_flash"),
        _sample("agy", "ultra@x.com", 78.0, NOW - timedelta(hours=1), far, "week_gemini_pro"),
        _sample("agy", "ultra@x.com", 82.0, NOW, far, "week_gemini_pro"),
    ])
    monkeypatch.setattr(alerts, "dispatch_urgent_burn", lambda *a, **k: {"telegram_urgent": "skip", "calm_notify": "skip", "notch_banner": "skip"})
    rep = alerts.run_alerts(path=db, state_file=state, now=NOW, include_reset_soon=True)
    assert rep["delivery"] == "bundled"
    log = [json.loads(line) for line in (tmp_path / "alert-log.jsonl").read_text().splitlines()]
    routine_log = [e for e in log if e["kind"] != "urgent_burn"]
    assert any(e["account"] == "shared@x.com" and e["kind"] == "spare" for e in routine_log)
    assert not any(e["account"] in {"barred@x.com", "off@x.com"} for e in routine_log)
    agy_burns = [e for e in routine_log if e["provider"] == "agy" and e["kind"] == "burn"]
    assert len(agy_burns) == 1


def test_urgent_burn_fires_on_fast_trend_with_no_banked_or_upcoming_reset():
    # 20% -> 56% in 3h = 12%/h (2016% pace), 44% left -> 3.67h runway, 96h to reset, 0 banked
    samples = _fast_burn_series("claude", "shared@x.com", used_start=20.0, used_now=56.0, hours_ago=3.0, hours_to_reset=96.0)
    items = urgent_burn.urgent_burn_items(samples, [], now=NOW)
    assert len(items) == 1
    assert items[0]["kind"] == "urgent_burn"
    assert items[0]["runway_hours"] == pytest.approx(44.0 / 12.0, rel=1e-2)
    assert items[0]["pace_pct"] >= 500.0


def test_urgent_burn_suppressed_by_reset_credits_and_claude_web_resets():
    samples = _fast_burn_series("codex", "main@x.com")
    credits = [credit_row(NOW.isoformat(), "codex", credit_id="c1", title="Weekly Reset",
                          expires_at=(NOW + timedelta(days=20)).isoformat(), account="main@x.com")]
    assert urgent_burn.urgent_burn_items(samples, credits, now=NOW) == []

    # Claude web-scraped reset credit (from claude_reset_store) also suppresses urgent burn
    claude_samples = _fast_burn_series("claude", "work@x.com")
    web_credit = {
        "ts": NOW.isoformat(),
        "provider": "claude",
        "account": "work@x.com",
        "status": "available",
        "source": WEB_SOURCE,
        "credit_id": "claude-web-1",
        "title": "Claude Reset",
        "scope": "week",
        "expires_at": (NOW + timedelta(days=14)).isoformat(),
    }
    assert urgent_burn.urgent_burn_items(claude_samples, [web_credit], now=NOW) == []


@pytest.mark.parametrize("kwargs", [
    {"hours_to_reset": 20.0},                            # upcoming reset within 24h
    {"used_start": 40.0, "used_now": 43.0, "hours_ago": 3.0},  # mild pace (<500%, long runway)
    {"used_start": 0.0, "used_now": 20.0, "hours_ago": 2.0},   # below 30% used threshold
    {"window": "5h", "hours_to_reset": 4.0},             # 5h session window
    {"individual_cap": True},                            # individual cap
])
def test_urgent_burn_suppressed_by_non_urgent_conditions(kwargs):
    samples = _fast_burn_series("claude", "main@x.com", **kwargs)
    assert urgent_burn.urgent_burn_items(samples, [], now=NOW) == []


def test_urgent_burn_dispatches_all_three_surfaces_and_respects_dry_run_and_off(tmp_path, monkeypatch):
    db, state = tmp_path / "q.sqlite3", tmp_path / "state.json"
    append_samples(db, _fast_burn_series("codex", "main@x.com"))
    tg_calls, sub_calls = [], []
    monkeypatch.setattr(alerts, "send_urgent", lambda text: tg_calls.append(text) or "sent")
    monkeypatch.setattr(urgent_burn.subprocess, "run", lambda argv, **kw: sub_calls.append(argv) or SimpleNamespace(returncode=0, stdout="ok", stderr=""))
    fake_notify = tmp_path / "notify.py"
    fake_peek = tmp_path / "peek.py"
    fake_notify.write_text("#!/usr/bin/env python3\n")
    fake_peek.write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr(urgent_burn, "CALM_NOTIFY_PY", fake_notify)
    monkeypatch.setattr(urgent_burn, "WIDGET_PEEK_PY", fake_peek)

    # Dry-run and send=False never dispatch
    dry = alerts.run_alerts(path=db, state_file=state, now=NOW, dry_run=True)
    assert dry["urgent"] == "dry-run" and tg_calls == [] and sub_calls == []
    nosend = alerts.run_alerts(path=db, state_file=state, now=NOW, send=False)
    assert nosend["urgent"] == "not-sent" and tg_calls == [] and sub_calls == []

    # AI_QUOTAS_ALERTS=off never dispatches
    monkeypatch.setenv("AI_QUOTAS_ALERTS", "off")
    off_rep = alerts.run_alerts(path=db, state_file=tmp_path / "off.json", now=NOW)
    assert off_rep["urgent"] == "skip" and tg_calls == [] and sub_calls == []

    # Live run dispatches all 3 surfaces once per cycle, and dedupes on rerun
    monkeypatch.setenv("AI_QUOTAS_ALERTS", "on")
    live = alerts.run_alerts(path=db, state_file=state, now=NOW)
    assert live["urgent"] == "sent" and live["delivery"] == "sent"
    assert len(tg_calls) == 1 and "fast quota burn" in tg_calls[0]
    assert len(sub_calls) == 2
    assert any(str(fake_notify) in cmd and "--urgency" in cmd and "now" in cmd for cmd in sub_calls)
    assert any(str(fake_peek) in cmd and "--actionable" in cmd for cmd in sub_calls)

    again = alerts.run_alerts(path=db, state_file=state, now=NOW + timedelta(minutes=30))
    assert again["new"] == 0 and len(tg_calls) == 1 and len(sub_calls) == 2


def test_comprehensive_next_day_report_passes_telegram_check_and_advances_cursor(tmp_path, monkeypatch):
    db, state = tmp_path / "q.sqlite3", tmp_path / "state.json"
    day1 = datetime(2026, 12, 11, 14, 0, tzinfo=UTC)
    # Mix of events on Day 1: manual refresh, scheduled refresh, unused quota before reset, expiring credit
    append_samples(db, [
        _sample("codex", "main@x.com", 82.0, day1 - timedelta(hours=1), day1 + timedelta(days=3)),
        _sample("codex", "main@x.com", 0.0, day1 - timedelta(minutes=25), day1 + timedelta(days=7)),
        _sample("codex", "main@x.com", 2.0, day1, day1 + timedelta(days=7)),
        _sample("claude", "shared@x.com", 64.0, day1 - timedelta(hours=1), day1 - timedelta(minutes=20)),
        _sample("claude", "shared@x.com", 0.0, day1, day1 + timedelta(days=7)),
        _sample("grok", "main@x.com", 15.0, day1, day1 + timedelta(hours=20)),
    ])
    append_reset_credits(db, [
        credit_row((day1 - timedelta(hours=1)).isoformat(), "codex", credit_id="c1",
                   title="Weekly reset $20", expires_at=(day1 + timedelta(days=4)).isoformat(), account="main@x.com"),
        none_row((day1 - timedelta(minutes=25)).isoformat(), "codex", account="main@x.com"),
        credit_row(day1.isoformat(), "grok", credit_id="0123456789abcdef0123456789abcdef",
                   title="Bonus reset $10", expires_at=(day1 + timedelta(days=3)).isoformat(), account="main@x.com"),
    ])
    alerts.run_alerts(path=db, state_file=state, now=day1, include_reset_soon=True, reset_checker=lambda *a: {"status": "ok"})

    # Next morning (Dec 12 09:00 Moscow = 06:00 UTC)
    day2_morning = datetime(2026, 12, 12, 6, 0, tzinfo=UTC)
    albums, cards = [], []
    m1 = morning.run_morning(
        path=db, state_file=state, now=day2_morning,
        sender=lambda cap, pics: albums.append((cap, pics)) or "sent",
        card_sender=lambda card, fb: cards.append((card, fb)) or "sent",
    )
    assert m1["delivery"] == "sent" and m1["events_delivery"] == "sent"
    assert m1["alerts"] >= 4
    card_html, fallback_html = cards[0]
    assert "manual quota refresh" in card_html
    assert "scheduled quota refresh" in card_html
    assert "use it before reset" in card_html
    assert "banked reset expires" in card_html
    assert r"\$10" in card_html  # $ before digit escaped for Telegram Rich HTML
    assert "0123456789abcdef0123456789abcdef" not in card_html
    if CHECK is not None:
        spec = importlib.util.spec_from_file_location("tg_check", CHECK)
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        assert check.rich_problems(card_html, lines=5) == [], card_html
        assert check.problems(fallback_html) == [], fallback_html

    # Day 3 morning with no new events: bundle_cursor prevents re-reporting Day 1 events
    day3_morning = day2_morning + timedelta(days=1)
    cards.clear()
    m2 = morning.run_morning(
        path=db, state_file=state, now=day3_morning,
        sender=lambda cap, pics: albums.append((cap, pics)) or "sent",
        card_sender=lambda card, fb: cards.append((card, fb)) or "sent",
    )
    assert m2["delivery"] == "sent" and m2["alerts"] == 0 and m2["events_delivery"] == "skip"
    assert cards == []
