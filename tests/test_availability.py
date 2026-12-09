"""Weekly availability: the web panel's rules, shared by the Telegram picture and the terminal."""
from __future__ import annotations

from ai_quotas import availability
from ai_quotas.availability_png import availability_png
from ai_quotas.availability_term import render

NOW = 1_800_000_000.0


def panel(provider, alias, price, pools, **extra):
    series = [{"window": w, "t": [NOW - age], "y": [left], "tokens_per_pct": rate} for w, left, rate, age in pools]
    return {"provider": provider, "vendor": provider.title(), "account_alias": alias, "configured": True,
            "subscription": {"monthly_usd": price, **extra.pop("sub", {})}, "series": series, **extra}


DOC = {"panels": [
    panel("claude", "main", 200, [("week", 16, 1e7, 60), ("week_fable", 28, 1e7, 60)], sub={"fable_included": True}),
    panel("codex", "work", 20, [("week", 99, 2e6, 60)]),
    panel("agy", "me", 0, [("week_gemini_pro", 100, None, 60)]),
    panel("agy", "old", 250, [("week_gemini_pro", 40, 1e7, 7 * 3600)]),  # stale reading
    panel("agy", "swiss", 250, [("week_gemini_pro", 90, 1e7, 60)], google_ai_billing={"cancelled": True}),
    {"provider": "kimi", "configured": False, "series": []},
]}


def test_accounts_follow_the_web_rules():
    rows = {a.name: a for a in availability.accounts(DOC, NOW)}
    assert set(rows) == {"Claude main", "Codex work", "Agy me", "Agy old"}  # cancelled + unconfigured out
    claude = rows["Claude main"]
    assert claude.big and [b.name for b in claude.bars] == ["Opus", "Fable"]
    assert [round(b.tokens or 0) for b in claude.bars] == [160_000_000, 280_000_000]
    assert not rows["Codex work"].big  # $20 plan: a small account
    assert rows["Agy me"].bars[0].pct == 100 and rows["Agy me"].bars[0].tokens is None  # no rate: «—»
    assert rows["Agy old"].bars[0].pct is None  # older than 6 h


def test_compact_numbers_match_intl():
    assert [availability.compact(v) for v in (459e6, 1.124e9, 803_400, None)] == ["459M", "1.12B", "803K", "—"]


def test_terminal_and_picture_show_every_account():
    accounts = availability.accounts(DOC, NOW)
    text = render(accounts, written=None, color=False, columns=100)
    for needle in ("Weekly availability", "Opus", "160M", "16%", "Small accounts", "Codex work", "Agy old"):
        assert needle in text
    png = availability_png(accounts, written=None)
    assert png is None or png.startswith(b"\x89PNG")  # None only without Pillow
    assert availability_png([], written=None) is None


def test_small_accounts_fit_one_row_in_tui_width():
    small = [
        availability.Account(f"Acc {i}", "codex", False, (availability.Bar("", 50, 1e8, "#568fc6"),))
        for i in range(8)
    ]
    lines = render(small, written=None, color=True, columns=88).splitlines()
    # All 8 small accounts land on a single row (Acc 0 and Acc 7 share the name line)
    assert "Acc 0" in lines[-1] and "Acc 7" in lines[-1]


def test_ui_log_writes_jsonl(tmp_path, monkeypatch):
    import json

    from ai_quotas.ui_log import log_ui_event

    log_file = tmp_path / "ui-events.jsonl"
    monkeypatch.setenv("AI_QUOTAS_UI_EVENTS", str(log_file))
    log_ui_event("availability_render", "term", "7 big · 8 small", ok=True)
    log_ui_event("availability_error", "panels.json", "stale", ok=False)
    rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2
    assert rows[0]["event"] == "availability_render" and rows[0]["ok"] is True
    assert rows[1]["event"] == "availability_error" and rows[1]["ok"] is False
