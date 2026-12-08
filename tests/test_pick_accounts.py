"""Pick and verdicts: every login, banked resets, explicit instructions.

Petr, 29 Nov 2026: "TAKE MY EXPLICIT INSTRUCTIONS OVER THE 'ADVICE'" · "TAKE THE
RESETS INTO ACCOUNT!! WE HAVE THREE FULL CODEX RESETS!! HOW IS IT AT STOP?!" ·
"CLAUDE WORK HAS A LOT OF STEAM … MAKE SURE IT LOOKS AT ALL ACCOUNTS NOT JUST ONE".

The numbers are that night's table: Claude week used main 89 / shared 93 / work 34,
Codex week used shared 88 / main 41 (3 resets) / work 0 (5 resets).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ai_quotas import core
from ai_quotas.reset_credits import credit_row

NOW = datetime(2026, 11, 29, 4, 0, tzinfo=timezone.utc)
MAIN, SHARED, WORK = "petr.b.lavrov@gmail.com", "calmmage.shared@gmail.com", "petr@superlinear.com"
LABELS = {MAIN: "personal", SHARED: "shared", WORK: "work"}


def _series(provider, account, used, before, hours_left, *, window="week", **extra):
    """The reading 18 minutes ago and its baseline 12 hours earlier, same cycle."""
    reset = (NOW + timedelta(hours=hours_left)).isoformat()
    seen = NOW - timedelta(minutes=18)
    row = {"provider": provider, "window": window, "status": "ok", "account": account,
           "resets_at": reset, "account_default": account == MAIN, **extra}
    return [
        {**row, "ts": (seen - timedelta(hours=12)).isoformat(), "used_percent": before},
        {**row, "ts": seen.isoformat(), "used_percent": used},
    ]


def _resets(provider, account, count):
    ts = (NOW - timedelta(minutes=18)).isoformat()
    expires = (NOW + timedelta(days=30)).isoformat()
    return [credit_row(ts, provider, credit_id=f"{account}-{i}", expires_at=expires, account=account)
            for i in range(count)]


def _tonight(*, codex_main=(41.0, 22.3)):
    samples = [
        *_series("claude", MAIN, 89.0, 82.0, 99.7),
        *_series("claude", SHARED, 93.0, 91.5, 20.7),
        *_series("claude", WORK, 34.0, 26.9, 90.7),
        *_series("codex", SHARED, 88.0, 85.4, 71.7),
        *_series("codex", MAIN, *codex_main, 140.9),
        *_series("codex", WORK, 0.0, 0.0, 167.6),
    ]
    credits = [*_resets("codex", SHARED, 3), *_resets("codex", MAIN, 3), *_resets("codex", WORK, 5)]
    return samples, credits


def _login(result, provider, account):
    return next(b for b in result["accounts"] if b["provider"] == provider and b["account"] == account)


def _row(picked, harness):
    return next(r for r in picked["ok"] + picked["skipped"] if r["harness"] == harness)


def test_every_account_is_judged_not_only_the_primary():
    samples, credits = _tonight()
    result = core.evaluate_accounts(samples, credits, now=NOW, labels=LABELS)

    # What the primary-only pick answered that night: Claude STOP 89%, Codex STOP 41%.
    primary_only = core.evaluate([r for r in samples if r["account"] == MAIN], now=NOW)
    assert {p: primary_only["verdicts"][p]["verdict"] for p in ("claude", "codex")} == {
        "claude": "STOP", "codex": "STOP"}

    assert {(b["provider"], b["label"]) for b in result["accounts"]} == {
        (p, label) for p in ("claude", "codex") for label in ("personal", "shared", "work")}
    assert _login(result, "claude", MAIN)["verdict"] == "STOP"
    assert _login(result, "claude", WORK)["used_percent"] == 34.0
    # The provider reads as its best login: Claude is not at STOP while work has 66% left.
    assert result["verdicts"]["claude"]["account"] == WORK
    assert result["verdicts"]["claude"]["verdict"] != "STOP"

    picked = core.pick_harness(result, candidates=("claude-opus", "codex"))
    assert {"harness", "chosen", "ok", "skipped", "prefer", "ts"} <= set(picked)
    claude = _row(picked, "claude-opus")
    assert (claude["account"], claude["used_percent"]) == ("work", 34.0)
    assert {a["account"] for a in claude["accounts"]} == {"personal", "shared", "work"}
    # One harness, several logins: the one with the most left.
    assert picked["harness"] == "codex"
    assert (picked["chosen"]["account"], picked["chosen"]["used_percent"]) == ("work", 0.0)

    # No label known: the email.
    unlabeled = core.pick_harness(core.evaluate_accounts(samples, credits, now=NOW), candidates=("codex",))
    assert unlabeled["chosen"]["account"] == WORK


def test_banked_resets_turn_a_pace_stop_into_ok_and_100_percent_into_use_a_reset():
    assert core.verdict_with_resets("STOP", 41.0, 3) == ("OK", "3 resets banked")
    assert core.verdict_with_resets("WARN", 88.0, 1) == ("OK", "1 reset banked")
    assert core.verdict_with_resets("STOP", 100.0, 3) == ("STOP", "use a reset (3 resets banked)")
    assert core.verdict_with_resets("STOP", 41.0, 0) == ("STOP", None)
    assert core.verdict_with_resets("STOP", 41.0, 3, individual_cap=True) == ("STOP", None)

    samples, credits = _tonight()
    main = _login(core.evaluate_accounts(samples, credits, now=NOW, labels=LABELS), "codex", MAIN)
    week = main["windows"][0]
    assert (week["verdict"], week["pace_verdict"], week["reason"]) == ("OK", "STOP", "3 resets banked")
    assert (main["verdict"], main["resets_banked"]) == ("OK", 3)

    # The same reading without its resets is the STOP he saw.
    bare = _login(core.evaluate_accounts(samples, [], now=NOW, labels=LABELS), "codex", MAIN)
    assert (bare["verdict"], bare["used_percent"]) == ("STOP", 41.0)

    # A reset of another login does not count for this one.
    others = [c for c in credits if c["account"] != MAIN]
    assert _login(core.evaluate_accounts(samples, others, now=NOW), "codex", MAIN)["verdict"] == "STOP"

    # 100% used with a reset banked: still closed, but the row says what to do.
    samples, credits = _tonight(codex_main=(100.0, 100.0))
    full = core.evaluate_accounts(samples, credits, now=NOW, labels=LABELS)
    week = _login(full, "codex", MAIN)["windows"][0]
    assert (week["verdict"], week["reason"]) == ("STOP", "use a reset (3 resets banked)")
    only_main = {**full, "accounts": [b for b in full["accounts"] if b["account"] == MAIN]}
    skipped = core.pick_harness(only_main, candidates=("codex",))["skipped"][0]
    assert "use a reset (3 resets banked)" in skipped["reason"]


def test_explicit_instruction_beats_the_advice_unless_really_over():
    samples, credits = _tonight()
    result = core.evaluate_accounts(samples, credits, now=NOW, labels=LABELS)

    advice = core.pick_harness(result, candidates=("claude-opus", "codex"))
    assert advice["harness"] == "codex" and "advice_overridden_by" not in advice
    assert _row(advice, "claude-opus") in advice["skipped"]  # WARN counts as close (16 Sep 2026)

    picked = core.pick_harness(result, candidates=("claude-opus", "codex"), explicit=("claude-opus",))
    assert picked["harness"] == "claude-opus"
    assert picked["advice_overridden_by"] == "explicit"
    chosen = picked["chosen"]
    assert (chosen["account"], chosen["verdict"], chosen["explicit"]) == ("work", "WARN", True)
    assert chosen["note"] == "explicit; advice says week WARN 34.0%"

    # Named and fine by the advice anyway: nothing was overridden.
    named_ok = core.pick_harness(result, candidates=("claude-opus",), explicit=("codex",))
    assert named_ok["harness"] == "codex" and "advice_overridden_by" not in named_ok

    # Really over: 100% used and no reset banked. The next name is taken.
    samples, _credits = _tonight(codex_main=(100.0, 100.0))
    main_only = [r for r in samples if r["account"] == MAIN]
    over = core.pick_harness(core.evaluate_accounts(main_only, [], now=NOW, labels=LABELS),
                             candidates=("grok",), explicit=("codex", "claude-opus"))
    assert over["harness"] == "claude-opus"  # pace STOP 89% is advice, not a limit
    assert "really over: week 100% used, no reset banked" in _row(over, "codex")["reason"]

    # 100% used with a reset banked is his call: returned, the row says to use the reset.
    banked = core.pick_harness(
        core.evaluate_accounts(main_only, _resets("codex", MAIN, 3), now=NOW, labels=LABELS),
        candidates=("grok",), explicit=("codex",))
    assert banked["harness"] == "codex" and "use a reset" in banked["chosen"]["note"]

    # Really over: an individual cap, with or without resets.
    capped = _series("codex", MAIN, 60.0, 60.0, 50.0, individual_cap=True)
    cap = core.pick_harness(core.evaluate_accounts(capped, _resets("codex", MAIN, 3), now=NOW),
                            candidates=(), explicit=("codex",))
    assert cap["harness"] is None
    assert "really over: week individual cap" in cap["skipped"][0]["reason"]

    # A plain ``evaluate`` result (one login, no resets) takes explicit too.
    legacy = {"windows": [{"provider": "codex", "window": "week", "verdict": "STOP", "used_percent": 41.0}]}
    assert core.pick_harness(legacy)["harness"] is None
    assert core.pick_harness(legacy, explicit=("codex",))["harness"] == "codex"


def test_another_login_counts_only_with_a_fresh_reading():
    stale_ts = (NOW - timedelta(days=32)).isoformat()
    samples = [
        *_series("codex", MAIN, 41.0, 41.0, 140.9),
        {"provider": "codex", "window": "week", "status": "ok", "account": SHARED, "ts": stale_ts,
         "used_percent": 0.0, "resets_at": (NOW - timedelta(days=30)).isoformat()},
    ]
    result = core.evaluate_accounts(samples, [], now=NOW, labels=LABELS)
    shared = _login(result, "codex", SHARED)
    assert (shared["verdict"], shared["reason"]) == ("UNKNOWN", "refresh due")
    assert core.pick_harness(result, candidates=("codex",))["chosen"]["account"] == "personal"


def test_a_named_harness_takes_the_login_with_the_most_left_whatever_its_pace_verdict():
    # 07:32 that morning: Claude work had moved to pace STOP at 37% while shared sat at WARN 93%.
    # The named pick answered shared, the nearly spent one.
    samples = [
        *_series("claude", MAIN, 89.0, 82.0, 99.7),
        *_series("claude", SHARED, 93.0, 91.5, 20.7),
        *_series("claude", WORK, 37.0, 20.0, 90.0),
    ]
    result = core.evaluate_accounts(samples, [], now=NOW, labels=LABELS)
    assert _login(result, "claude", WORK)["verdict"] == "STOP"
    picked = core.pick_harness(result, candidates=("claude-opus",), explicit=("claude-opus",))
    assert (picked["harness"], picked["chosen"]["account"]) == ("claude-opus", "work")


def test_a_login_he_does_not_pay_for_is_never_picked_whatever_its_windows_say(tmp_path, monkeypatch):
    """Petr, 29 Nov 2026: "WHY THE FUCK DID CODEX RAN ON WORK ACCOUNT? i literally have no
    chatgpt subscription on work account". Codex work reported 0% used with 5 resets: a team seat."""
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[pick_never.codex]\n"{WORK}" = "no ChatGPT subscription of his"\n', encoding="utf-8")
    monkeypatch.setenv("AI_QUOTAS_CONFIG", str(cfg))
    samples, credits = _tonight()
    result = core.evaluate_accounts(samples, credits, now=NOW, labels=LABELS)

    picked = core.pick_harness(result, candidates=("claude-opus", "codex"))
    assert (picked["harness"], picked["chosen"]["account"]) == ("codex", "personal")
    barred = next(a for a in _row(picked, "codex")["accounts"] if a["account"] == "work")
    assert barred["reason"] == "never picked: no ChatGPT subscription of his"

    # Naming Codex does not open it either, and Claude work is untouched.
    named = core.pick_harness(result, candidates=("codex",), explicit=("codex",))
    assert named["chosen"]["account"] == "personal"
    assert _row(core.pick_harness(result, candidates=("claude-opus",), explicit=("claude-opus",)),
                "claude-opus")["account"] == "work"

    # Only that login left: nothing to pick.
    alone = {**result, "accounts": [b for b in result["accounts"] if b["account"] == WORK]}
    assert core.pick_harness(alone, candidates=("codex",), explicit=("codex",))["harness"] is None


def test_five_hour_exhaustion_blocks_autopick_and_explicit_across_logins():
    # Exact 30 Nov failure mode: claude work has 57% week, 100% 5h (single sample, null burn);
    # claude main has 6% week and 0% 5h; codex main is OK.
    five_reset = (NOW + timedelta(hours=1, minutes=45)).isoformat()
    seen = (NOW - timedelta(minutes=5)).isoformat()
    samples = [
        *_series("claude", WORK, 57.0, 50.0, 70.0),
        {"provider": "claude", "window": "5h", "status": "ok", "account": WORK,
         "ts": seen, "used_percent": 100.0, "resets_at": five_reset},
        *_series("claude", MAIN, 6.0, 5.0, 120.0),
        {"provider": "claude", "window": "5h", "status": "ok", "account": MAIN,
         "ts": seen, "used_percent": 0.0, "resets_at": five_reset, "account_default": True},
        *_series("codex", MAIN, 5.0, 3.0, 140.0),
    ]
    result = core.evaluate_accounts(samples, _resets("claude", WORK, 2), now=NOW, labels=LABELS)

    # evaluate_accounts picks MAIN over WORK because WORK's active 5h is STOP even if week were OK.
    assert result["verdicts"]["claude"]["account"] == MAIN

    # Even explicit claude-opus skips claude work (5h 100% used, weekly resets don't lift 5h) -> picks personal
    explicit = core.pick_harness(result, candidates=("codex",), explicit=("claude-opus",))
    assert (explicit["harness"], explicit["chosen"]["account"]) == ("claude-opus", "personal")
    work_entry = next(a for a in explicit["chosen"]["accounts"] if a["account"] == "work")
    assert "really over: 5h 100% used" in work_entry["reason"]

    # When only the 5h-exhausted login exists (even with low week + banked weekly resets), explicit still refuses it
    only_work_samples = [
        *_series("claude", WORK, 20.0, 20.0, 70.0),
        {"provider": "claude", "window": "5h", "status": "ok", "account": WORK,
         "ts": seen, "used_percent": 100.0, "resets_at": five_reset},
    ]
    only_work_res = core.evaluate_accounts(only_work_samples, _resets("claude", WORK, 2), now=NOW, labels=LABELS)
    blocked = core.pick_harness(only_work_res, candidates=(), explicit=("claude-opus",))
    assert blocked["harness"] is None
    assert "really over: 5h 100% used" in blocked["skipped"][0]["reason"]


def test_five_hour_warn_or_pace_stop_demotes_login_and_skips_autopick():
    five_reset = (NOW + timedelta(hours=3)).isoformat()
    seen = (NOW - timedelta(minutes=5)).isoformat()
    samples = [
        *_series("claude", WORK, 10.0, 10.0, 90.0),
        {"provider": "claude", "window": "5h", "status": "ok", "account": WORK,
         "ts": seen, "used_percent": 90.0, "resets_at": five_reset},
        *_series("claude", SHARED, 20.0, 20.0, 90.0),
        {"provider": "claude", "window": "5h", "status": "ok", "account": SHARED,
         "ts": seen, "used_percent": 0.0, "resets_at": five_reset},
    ]
    result = core.evaluate_accounts(samples, [], now=NOW, labels=LABELS)
    assert result["verdicts"]["claude"]["account"] == SHARED
    picked = core.pick_harness(result, candidates=("claude-opus",))
    assert (picked["harness"], picked["chosen"]["account"]) == ("claude-opus", "shared")


def test_explicit_refuses_unknown_or_stale_login_and_keeps_never_clean(monkeypatch):
    # No samples -> explicit must not invent a usable login.
    empty = core.pick_harness({"accounts": [], "windows": []}, candidates=(), explicit=("claude-opus",))
    assert empty["harness"] is None
    assert empty["skipped"][0]["verdict"] == "UNKNOWN"

    # Secondary login with expired reset ("refresh due") or stale reading cannot override with explicit.
    seen = (NOW - timedelta(minutes=5)).isoformat()
    five_reset = (NOW + timedelta(hours=2)).isoformat()
    stale_samples = [
        {"provider": "claude", "window": "week", "status": "ok", "account": MAIN,
         "ts": seen, "used_percent": 100.0, "resets_at": (NOW + timedelta(days=5)).isoformat(),
         "individual_cap": True, "account_default": True},
        {"provider": "claude", "window": "week", "status": "ok", "account": WORK,
         "ts": seen, "used_percent": 5.0, "resets_at": NOW.isoformat()},
        {"provider": "claude", "window": "5h", "status": "ok", "account": WORK,
         "ts": seen, "used_percent": 10.0, "resets_at": five_reset},
    ]
    res_stale = core.evaluate_accounts(stale_samples, [], now=NOW, labels=LABELS)
    refused = core.pick_harness(res_stale, candidates=(), explicit=("claude-opus",))
    assert refused["harness"] is None
    work_acc = next(a for a in refused["skipped"][0]["accounts"] if a["account"] == "work")
    assert work_acc["verdict"] == "UNKNOWN"

    # pick_never row does not carry a stale five_hour dict.
    monkeypatch.setattr(core, "_pick_never", lambda: {"claude": {MAIN: "never main"}})
    never_samples = [
        *_series("claude", MAIN, 10.0, 10.0, 120.0),
        {"provider": "claude", "window": "5h", "status": "ok", "account": MAIN,
         "ts": seen, "used_percent": 0.0, "resets_at": five_reset, "account_default": True},
        *_series("claude", WORK, 20.0, 20.0, 120.0),
    ]
    res_never = core.evaluate_accounts(never_samples, [], now=NOW, labels=LABELS)
    picked = core.pick_harness(res_never, candidates=("claude-opus",))
    main_acc = next(a for a in picked["chosen"]["accounts"] if a["account"] == "personal")
    assert main_acc["verdict"] == "NEVER"
    assert "five_hour" not in main_acc
