import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("pandas")
from ai_quotas.plots import prep, spend_blocks
from ai_quotas.storage import append_spend, load_spend_enriched
from ai_quotas.subscription_history import _weekly_api_totals


def _check(db, now):
    index = spend_blocks.from_database(db)
    legacy = prep.SpendIndex(load_spend_enriched(db))
    for account, primary in [(None, True), ("team", True), ("missing", True), ("team", False)]:
        scope = {"account": account, "is_primary": primary}
        fast = index.for_vendor("Gemini", **scope)
        old = legacy.for_vendor("Gemini", **scope)
        assert fast.first_epoch == min((e[0] for e in old), default=None)
        for lo, hi in [(0, 1000), (16, 512), (128, 128)]:
            start = (now + timedelta(seconds=lo)).timestamp()
            end = (now + timedelta(seconds=hi)).timestamp()
            totals, model = fast.window(start, end)
            assert totals == pytest.approx(prep._sum_spend_window(old, start, end, "agy"))
            assert model == prep._dominant_spend_model(old, start, end)
    assert prep.daily_spend_for_vendor(index, "Gemini", now=now) == prep.daily_spend_for_vendor(legacy, "Gemini", now=now)
    monday = now.date() - timedelta(days=now.weekday())
    actual, *rolling = _weekly_api_totals(index, UTC, monday, 1, now)
    expected, *old_rolling = _weekly_api_totals(legacy, UTC, monday, 1, now)
    assert actual == pytest.approx(expected)
    assert rolling == old_rolling


def test_exact_ranges_and_cache_invalidation(tmp_path, monkeypatch):
    db = tmp_path / "spend.sqlite3"
    now = datetime(2026, 12, 7, tzinfo=UTC)
    rows = [
        {"session_id": "s", "turn_id": str(i), "ts": (now + timedelta(seconds=i)).isoformat(),
         "provider": "gemini" if i % 4 == 2 else "agy", "model": "gemini-pro" if i % 4 else "gemini-flash",
         "account": " TEAM " if i % 2 else None, "total_tokens": 1000 if i % 19 else 0,
         "input_tokens": 985, "output_tokens": 15, "cached_tokens": 800,
         "cost_usd": None if i % 3 else 0.005}
        for i in range(700)
    ]
    rows.append({**rows[-1], "turn_id": "excluded", "model": "claude-opus"})
    append_spend(db, rows)
    _check(db, now)
    with monkeypatch.context() as patch:
        def unexpected(*args):
            pytest.fail("a warm read rebuilt a block")
        patch.setattr(spend_blocks, "_build", unexpected)
        _check(db, now)
    # Reharvest enriches an existing row without advancing the max id.
    append_spend(db, [{**rows[7], "api_equiv_usd": 8.0, "flagship_equiv_tokens": 77}])
    _check(db, now)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE spend_turns SET id=900001 WHERE id=1")
        conn.execute("DELETE FROM spend_turns WHERE id=3")
    _check(db, now)
    append_spend(db, [{**rows[2], "turn_id": "late-backfill", "cost_usd": 500}])
    _check(db, now)
    monkeypatch.setenv("AI_QUOTAS_CONFIG", str(tmp_path / "prices.toml"))
    (tmp_path / "prices.toml").write_text("[token_pricing.gemini]\noutput = 1234\n")
    _check(db, now)
