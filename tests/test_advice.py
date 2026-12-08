"""Quota advice: the reference situation of 23 Nov 2026 and the launch gate."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ai_quotas import advice

NOW = datetime(2026, 11, 23, 15, 15, tzinfo=UTC)


def reading(provider, account, window, used, reset_hours, *, age_hours=0.0, plan=None):
    row = {"provider": provider, "account": account, "window": window, "status": "ok",
           "used_percent": used, "resets_at": (NOW + timedelta(hours=reset_hours)).isoformat(),
           "ts": (NOW - timedelta(hours=age_hours)).isoformat()}
    if plan is not None:
        row["plan"] = plan
    return row


def week(provider, account, window, used, reset_hours, *, per_day=0.0, plan=None):
    """A pool read hourly for two days, burning ``per_day`` percent a day."""
    return [reading(provider, account, window, used - per_day * h / 24, reset_hours + h, age_hours=h, plan=plan)
            | {"resets_at": (NOW + timedelta(hours=reset_hours)).isoformat()} for h in range(48, -1, -1)]


def credit(provider, account, credit_id, expires_days):
    return {"kind": "reset_credit", "provider": provider, "account": account, "credit_id": credit_id,
            "status": "available", "granted_at": (NOW - timedelta(days=20)).isoformat(),
            "expires_at": (NOW + timedelta(days=expires_days)).isoformat(), "ts": NOW.isoformat()}


def situation():
    samples = [
        *week("grok", "main@x.com", "week", 3, 28),
        *week("codex", "work@x.com", "week", 16, 19),
        *week("codex", "main@x.com", "week", 36, 27, per_day=8),
        *week("claude", "work@x.com", "week", 25, 55),
        *week("claude", "work@x.com", "week_fable", 44, 55),
        *week("claude", "main@x.com", "week", 68, 64, per_day=7),
        *week("claude", "main@x.com", "week_fable", 99, 64, per_day=9),
        *week("claude", "shared@x.com", "week", 1, 153, per_day=1),
        *week("claude", "shared@x.com", "week_fable", 0, 153),
        *week("agy", "busy@x.com", "week_gemini_pro", 30, 119, per_day=5),
        *week("agy", "busy@x.com", "week_gpt", 41, 145, per_day=25),
        *week("agy", "spare@x.com", "week_gemini_pro", 0, 167),
        *week("agy", "spare@x.com", "week_gpt", 0, 167),
        reading("agy", "old@x.com", "week_gemini_pro", 0, 100, age_hours=66),
    ]
    credits = [credit("codex", "work@x.com", "w1", 7), credit("codex", "work@x.com", "w2", 19)]
    return samples, credits


def texts(report, key):
    return [row["text"] for row in report[key]]


def test_reference_situation():
    samples, credits = situation()
    report = advice.build(samples, credits, now=NOW, tz=UTC, sub_config={})

    # Near resets first, the most unused on top; one line per login; pools on pace are not named.
    assert texts(report, "more") == [
        "Grok · main — 3% used / 97% left, resets in 1d 4h → basic tasks",
        "Codex · work — 16% used / 84% left, resets in 19h · 2 banked resets, first expires 30 Nov → Superlinear work",
        "Codex · main — 36% used / 64% left (~8.0d), resets in 1d 3h → builds, basic tasks",
        "Claude · work — 25% used / 75% left (Fable 44/56%), resets in 2d 7h → Superlinear work",
    ]
    assert texts(report, "idle") == ["Gemini — 1 account at 0% used / 100% left, unused for a week: spare"]
    assert texts(report, "less") == [
        "Claude Fable · main — 99% used / 1% left for 2d 16h (~3h) → shared has 100%",
    ]
    assert not any("Claude+GPT" in t for t in texts(report, "less") + texts(report, "more"))
    # An old reading is no reading, never 100%.
    assert texts(report, "missing") == ["Gemini — old (2d 18h)"]


def test_view_is_columns_with_colour_only_when_asked():
    samples, credits = situation()
    report = advice.build(samples, credits, now=NOW, tz=UTC, sub_config={})

    plain = advice.render(report, width=120)
    assert "\033" not in plain
    assert "▲ USE MORE" in plain and "▼ USE LESS" in plain and "○ UNUSED" in plain and "? NO READING" in plain
    assert all(len(line) <= 120 for line in plain.splitlines())
    rows = [line for line in plain.splitlines() if "→" in line and "send there" not in line and "switch to" not in line]
    more = rows[:4]
    assert len({line.index("→") for line in more}) == 1      # the «send there» column is aligned
    assert "███████░  16/84%         ↻ 19h" in more[1]

    coloured = advice.render(report, color=True, width=120)
    assert "\033[1;32m▲ USE MORE\033[0m" in coloured
    assert advice._ANSI.sub("", coloured) == plain

    # A narrow terminal shortens the notes, loses the bars, then the columns; never a wrapped table.
    narrow = advice.render(report, width=80)             # an 80-column pane still gets columns
    assert "  Codex  work 16/84%       ↻ 19h   2 banked 30 Nov → Superlinear work" in narrow
    assert all(len(line) <= 80 for line in narrow.splitlines())
    assert "Grok · main — 3% used / 97% left" in advice.render(report, width=50)


def test_gate_first_launch_pause_and_resets(tmp_path):
    samples, credits = situation()
    state = tmp_path / "state.json"
    report = advice.build(samples, credits, now=NOW, tz=UTC, sub_config={})

    def at(hours: float, rep: dict = report) -> str | None:
        return advice.gate(rep, now=NOW + timedelta(hours=hours), tz=UTC, path=state)

    assert at(0) == "first AI launch today"
    assert at(0.5) is None
    assert at(5) is None                       # 4.5h since the last launch
    assert at(11.5) == "first AI launch after a 6h pause"
    assert at(12) is None

    # A banked reset used and a weekly reset both count as «situation changed».
    later = NOW + timedelta(hours=12.5)
    moved = [r | {"resets_at": (NOW + timedelta(days=8)).isoformat()} if r["provider"] == "grok" else r
             for r in samples]
    changed = advice.build(moved, credits[1:], now=NOW, tz=UTC, sub_config={})
    assert advice.gate(changed, now=later, tz=UTC, path=state) == "Grok · main reset; banked reset used: codex · work"
    assert advice.gate(changed, now=later + timedelta(minutes=5), tz=UTC, path=state) is None

    assert at(24) == "first AI launch today"   # the next day (day starts at 05:00)


def test_claude_five_hour_limits_and_gate_isolation(tmp_path):
    samples = [
        *week("claude", "work@x.com", "week", 20, 48),
        *week("claude", "work@x.com", "5h", 98, 2, per_day=240),       # 5h blocked (2% left <= 5%)
        *week("claude", "tight@x.com", "week", 10, 48),
        *week("claude", "tight@x.com", "5h", 85, 3),                    # 5h tight (15% left <= 20%)
        *week("claude", "shared@x.com", "week", 15, 48),
        *week("claude", "shared@x.com", "5h", 60, 4),                   # >= 50% used note only
        *week("claude", "busy@x.com", "week", 98, 120),                 # switch target must skip blocked/tight
    ]
    report = advice.build(samples, [], now=NOW, tz=UTC, sub_config={})

    more_accounts = {r["account"] for r in report["more"]}
    assert more_accounts == {"shared@x.com"}
    assert "5h 40% left" in report["more"][0]["text"]

    # Blocked 5h login goes first in USE LESS (urgency -1.0); switch target skips tight/blocked logins.
    assert report["less"][0]["account"] == "work@x.com"
    assert {r["account"] for r in report["less"]} == {"work@x.com", "busy@x.com", "tight@x.com"}
    assert "5h hit (98% used)" in report["less"][0]["text"]
    for row in report["less"]:
        assert "→ work" not in row["text"] and "→ tight" not in row["text"]
    assert any("→ shared has 85%" in r["text"] for r in report["less"])

    # A 5h reset does not re-trigger the startup gate; a weekly reset still does.
    state = tmp_path / "gate.json"
    assert advice.gate(report, now=NOW, tz=UTC, path=state) == "first AI launch today"
    only_5h_reset = [
        r | {"resets_at": (NOW + timedelta(hours=7)).isoformat()}
        if r["provider"] == "claude" and r["window"] == "5h" else r
        for r in samples
    ]
    rep_5h = advice.build(only_5h_reset, [], now=NOW, tz=UTC, sub_config={})
    assert advice.gate(rep_5h, now=NOW + timedelta(minutes=10), tz=UTC, path=state) is None


def test_cancelled_account_excluded_from_advice(monkeypatch):
    samples = [
        *week("agy", "swiss@x.com", "week_gemini_pro", 10, 30, plan="google_ai_pro"),
        reading("agy", "swiss@x.com", "week_gemini_pro", 0, 100, age_hours=80),
        *week("agy", "main@x.com", "week_gemini_pro", 0, 160, plan="starter"),
    ]
    credits = [credit("agy", "swiss@x.com", "c1", 5)]
    monkeypatch.setattr(
        "ai_quotas.advice_pools.is_cancelled",
        lambda prov, acc: prov == "agy" and acc == "swiss@x.com",
    )
    report = advice.build(samples, credits, now=NOW, tz=UTC, sub_config={})
    for key in ("more", "idle", "less", "missing"):
        assert all("swiss" not in row.get("text", "") for row in report[key])
    assert report["capacity"]["free_accounts"] == 1
    assert report["capacity"]["priced_accounts"] == 0


def test_absolute_work_capacity_summary_and_all_on_pace_color():
    samples = [
        *week("claude", "main@x.com", "week", 20, 30, per_day=10, plan="max_20x"),
        *week("codex", "main@x.com", "week", 50, 120, per_day=5, plan="promax"),
        *week("agy", "free@x.com", "week_gemini_pro", 0, 150, plan="starter"),
    ]
    credits = [credit("codex", "main@x.com", "c1", 10)]
    report = advice.build(samples, credits, now=NOW, tz=UTC, sub_config={})
    cap = report["capacity"]
    assert cap["priced_accounts"] == 2
    assert cap["free_accounts"] == 1
    assert cap["current_usd"] > 0 and cap["banked_usd"] > 0 and cap["total_usd"] > cap["current_usd"]
    assert cap["work_days_total"] is not None

    rendered = advice.render(report, width=120)
    assert "  capacity  ~$" in rendered and "banked = ~$" in rendered and "30d pace" in rendered
    assert "free" in rendered and "banked" in rendered
    coloured = advice.render(report, color=True, width=120)
    assert advice._ANSI.sub("", coloured) == rendered

    # All-on-pace report with colored capacity banner must still show "✓ nothing to change".
    quiet = advice.build(
        [*week("codex", "main@x.com", "week", 50, 150, per_day=5, plan="promax")],
        [],
        now=NOW,
        tz=UTC,
        sub_config={},
    )
    plain_quiet = advice.render(quiet, width=120)
    color_quiet = advice.render(quiet, color=True, width=120)
    assert "✓ nothing to change: every pool is on pace" in plain_quiet
    assert "✓ nothing to change: every pool is on pace" in color_quiet
    assert advice._ANSI.sub("", color_quiet) == plain_quiet


def test_claude_web_source_expiring_banked_pace_and_pick_never(tmp_path, monkeypatch):
    from ai_quotas import claude_reset_store
    from ai_quotas.storage import load_reset_credits

    db = tmp_path / "quota.sqlite3"
    exp_10d = (NOW + timedelta(days=10)).isoformat()
    exp_90d = (NOW + timedelta(days=90)).isoformat()
    claude_reset_store.record(
        "main@x.com",
        [
            {"title": "Weekly reset", "scope": "week", "count": 1, "expires_at": exp_10d},
            {"title": "Fable reset", "scope": "week_fable", "count": 2, "expires_at": exp_90d},
        ],
        path=db,
        observed_at=NOW - timedelta(hours=3),
    )
    # Later failed Chrome check leaves status="error" on latest attempt, yet valid resets persist.
    claude_reset_store.record("main@x.com", [], error="chrome busy", path=db, observed_at=NOW - timedelta(minutes=10))
    credits = [
        *load_reset_credits(db),
        credit("codex", "pace@x.com", "p1", 20),
        credit("codex", "pace@x.com", "p2", 25),
        credit("codex", "never@x.com", "n1", 3),
    ]
    monkeypatch.setattr(
        "ai_quotas.config.pick_never",
        lambda: {"codex": {"never@x.com": "excluded seat"}},
    )
    samples = [
        # Claude main has 95% left but resets far off; expiring 10d WEB_SOURCE reset must still put it in USE MORE.
        *week("claude", "main@x.com", "week", 5, 160),
        *week("claude", "main@x.com", "week_fable", 10, 160),
        # pace@x.com: 30% left (70 used), burning 35%/d, 5d to reset -> gone in <1d without banked,
        # but 2 banked resets give (30 + 200)/35 = 6.57d >= 5d*0.8 -> relaxed out of USE LESS!
        *week("codex", "pace@x.com", "week", 70, 120, per_day=35),
        # hit_banked@x.com: 98% used / 2% left with 1 banked reset -> suggests "use a banked reset" & stays out of USE MORE.
        *week("codex", "hit@x.com", "week", 98, 120),
        # [pick_never] account excluded everywhere.
        *week("codex", "never@x.com", "week", 5, 15),
    ]
    credits.append(credit("codex", "hit@x.com", "h1", 12))

    report = advice.build(samples, credits, now=NOW, tz=UTC, sub_config={})
    more_by_acc = {r["account"]: r for r in report["more"]}
    assert "main@x.com" in more_by_acc
    assert "1 banked reset, first expires 3 Dec" in more_by_acc["main@x.com"]["text"]
    assert "pace@x.com" not in {r["account"] for r in report["less"]}
    assert "hit@x.com" not in more_by_acc
    assert any(r["account"] == "hit@x.com" and "use a banked reset" in r["text"] for r in report["less"])
    for key in ("more", "idle", "less", "missing"):
        assert all(row.get("account") != "never@x.com" and "→ never" not in row.get("text", "") for row in report[key])

    # 3-part reset keys (claude|main@x.com|week_fable) must not crash changes().
    prev = report["snapshot"]
    fewer = {
        "windows": prev["windows"],
        "resets": {k: (v - 1 if k.endswith("|week_fable") else v) for k, v in prev["resets"].items()},
    }
    assert "banked reset used: claude · main (week_fable)" in advice.changes(prev, fewer)
