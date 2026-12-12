"""Remaining/burn + reset-soon alerts: items, dedupe, CLI dry-run. Offline."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ai_quotas import alerts, core, reset_check
from ai_quotas.alerts import (
    apply_dedupe,
    burn_severity,
    format_message,
    items_from_evaluate,
    remaining_percent,
    run_alerts,
)
from ai_quotas.notify import heartbeat_due, ping_healthchecks
from ai_quotas.reset_credits import credit_row, none_row
from ai_quotas.storage import load_reset_credits


NOW = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)


def _verdict(
    provider: str,
    *,
    window: str = "week",
    used: float = 20.0,
    verdict: str = "OK",
    hours_left: float = 72.0,
    resets_at: str | None = None,
    pace: str = "—",
    pace_pct: float | None = None,
    projected: float | None = None,
) -> dict:
    return {
        "verdict": verdict,
        "used_percent": used,
        "hours_to_reset": hours_left,
        "window_hours": core.window_hours(window, NOW),
        "window": window,
        "resets_at": resets_at or (NOW + timedelta(hours=hours_left)).isoformat(),
        "pace": pace,
        "pace_pct": pace_pct,
        "projected_final": projected,
    }


def test_remaining_percent():
    assert remaining_percent(25.0) == 75.0
    assert remaining_percent(None) is None


def test_burn_severity_is_independent_of_dashboard_verdict():
    result = {
        "verdicts": {
            "claude": _verdict("claude", used=80.0, verdict="STOP", hours_left=80.0, pace_pct=300.0),
        }
    }
    items = items_from_evaluate(result)
    kinds = {i["kind"] for i in items}
    assert "burn" in kinds
    burn = next(i for i in items if i["kind"] == "burn")
    assert burn["provider"] == "claude"
    assert burn["severity"] == "WARN"
    assert burn["remaining"] == 20.0


def test_claude_pools_share_one_burn_alert_and_dedupe_cycle():
    week = _verdict("claude", used=80.0, hours_left=80.0, pace_pct=300.0)
    fable = {"provider": "claude", **_verdict(
        "claude", window="week_fable", used=95.0, hours_left=80.0, pace_pct=500.0,
    )}
    items = items_from_evaluate({"verdicts": {"claude": week}, "windows": [fable]})
    assert [(item["window"], item["severity"]) for item in items] == [("week_fable", "STOP")]
    _, _, sent = apply_dedupe(items, {"sent": {}}, now=NOW)
    main_only = items_from_evaluate({"verdicts": {"claude": {**week, "pace_pct": 500.0}}})
    assert apply_dedupe(main_only, sent, now=NOW)[0] == []


@pytest.mark.parametrize("used,hours_left,pace", [
    (21.0, 146.0, 148.0),
    (21.0, 141.0, 77.0),
    (27.0, 139.0, 91.0),
    (21.0, 81.0, 115.0),
])
def test_reported_spam_is_silent(used, hours_left, pace):
    row = _verdict("codex", used=used, hours_left=hours_left, pace_pct=pace, verdict="STOP")
    assert items_from_evaluate({"verdicts": {"codex": row}}) == []


@pytest.mark.parametrize("used,hours_left,pace,expected", [
    (49.0, 168.0, 1000.0, None),  # plenty of quota, even at extreme burn
    (50.0, 168.0, 300.0, "WARN"),
    (49.0, 200.0, 1000.0, None),  # reserve threshold is capped at 50%
    (80.0, 80.0, 299.9, None),
    (80.0, 80.0, 300.0, "WARN"),
    (80.0, 80.0, 499.9, "WARN"),
    (80.0, 80.0, 500.0, "STOP"),
    (74.9, 84.0, 1000.0, None),  # half a week left: 25% remaining gate
    (75.0, 84.0, 300.0, "WARN"),
    (92.85, 24.0, 1000.0, None),  # one day left: gate is 1/14 of quota
    (92.86, 24.0, 300.0, "WARN"),
    (100.0, 24.0, None, "STOP"),  # exhausted, even without measurable burn
    (100.0, 24.0, 0.0, "STOP"),
    (100.0, 0.0, 500.0, None),  # already reset
    (99.0, -1.0, 500.0, None),
    (80.0, 80.0, None, None),
    (80.0, 80.0, float("nan"), None),
    (80.0, 80.0, float("inf"), None),
])
def test_burn_gate_and_thresholds(used, hours_left, pace, expected):
    assert burn_severity(_verdict("codex", used=used, hours_left=hours_left, pace_pct=pace)) == expected


@pytest.mark.parametrize("key,value", [
    ("used_percent", None), ("used_percent", float("nan")),
    ("hours_to_reset", None), ("hours_to_reset", float("inf")),
    ("window_hours", None), ("window_hours", 0),
    ("resets_at", None), ("resets_at", "invalid"),
])
def test_burn_missing_or_invalid_metrics_are_silent(key, value):
    row = _verdict("codex", used=95.0, hours_left=80.0, pace_pct=500.0)
    row[key] = value
    assert burn_severity(row) is None


@pytest.mark.parametrize("window,used,hours_left,expected", [
    ("month", 98.0, 24.0, None),  # September: 1/60 remaining threshold
    ("month", 99.0, 24.0, "WARN"),
    ("7d", 93.0, 24.0, "WARN"),
    ("5h", 99.0, 4.0, None),
    ("overage_credits", 99.0, 24.0, None),
    ("unknown", 99.0, 24.0, None),
])
def test_burn_uses_window_length_and_skips_non_primary(window, used, hours_left, expected):
    row = _verdict("codex", window=window, used=used, hours_left=hours_left, pace_pct=300.0)
    assert burn_severity(row) == expected


def test_agy_claude_gpt_bucket_is_excluded_from_alerts():
    gemini = _verdict("agy", window="week_gemini_pro", used=95.0, hours_left=20.0, pace_pct=500.0)
    opus = _verdict("agy", window="week_opus", used=95.0, hours_left=20.0, pace_pct=500.0)
    items = items_from_evaluate({
        "verdicts": {"agy": gemini},
        "windows": [
            {**gemini, "provider": "agy"},
            {**opus, "provider": "agy"},
        ],
    })
    burns = [item for item in items if item["kind"] == "burn"]
    assert [(item["provider"], item["window"]) for item in burns] == [("agy", "week_gemini_pro")]


def test_reset_soon_high_remaining():
    result = {
        "verdicts": {
            "grok": _verdict("grok", used=20.0, verdict="OK", hours_left=12.0),
        }
    }
    assert items_from_evaluate(result) == []
    items = items_from_evaluate(result, include_reset_soon=True)
    kinds = {i["kind"] for i in items}
    assert kinds == {"spare"}
    assert items[0]["remaining"] == 80.0


def test_reset_soon_skips_5h_and_low_remaining():
    result = {
        "verdicts": {
            "claude": _verdict("claude", window="5h", used=10.0, verdict="OK", hours_left=2.0),
            "codex": _verdict("codex", used=90.0, verdict="OK", hours_left=10.0),
        }
    }
    items = items_from_evaluate(result, include_reset_soon=True)
    assert items == []


@pytest.mark.parametrize("remaining,hours,expect", [
    (50, 48, set()),                 # "more than half", not half exactly
    (50.1, 48, {"2d"}),
    (50.1, 48.1, set()),
    (50.1, 24.01, {"2d"}),           # still the two-day window
    (50.1, 24, {"1d"}),              # last day: bundled into next-day report, never urgent
    (25.1, 20, {"1d"}),
    (25, 20, set()),                 # "more than a quarter"
    (80, 36, {"2d"}),
    (80, 12, {"1d"}),
    (10, 10, set()),
    (90, 0, set()),
    (90, -1, set()),
    (float("nan"), 12, set()),
    (101, 12, set()),
])
def test_reset_warning_exact_boundaries(remaining, hours, expect):
    row = _verdict("codex", used=100 - remaining, hours_left=hours)
    items = items_from_evaluate({"verdicts": {"codex": row}}, include_reset_soon=True)
    got = set()
    for item in items:
        if item["kind"] == "spare_urgent":
            got.add("urgent")
        elif item["kind"] == "spare":
            got.add(item["lead"])
    assert got == expect


@pytest.mark.parametrize("reset", [None, "invalid"])
def test_reset_warning_requires_actual_deadline(reset):
    row = _verdict("codex", used=50, hours_left=12)
    row["resets_at"] = reset
    assert items_from_evaluate({"verdicts": {"codex": row}}, include_reset_soon=True) == []


def test_reset_warning_survives_condition_clearing_until_reset():
    row = _verdict("codex", used=50, hours_left=12)
    items = items_from_evaluate({"verdicts": {"codex": row}}, include_reset_soon=True)
    _, _, state = apply_dedupe(items, {"sent": {}}, now=NOW)
    _, _, quiet = apply_dedupe([], state, now=NOW + timedelta(hours=1))
    fresh, _, _ = apply_dedupe(items, quiet, now=NOW + timedelta(hours=2))
    assert fresh == []


def test_dedupe_sends_once_then_upgrades_stop():
    reset = (NOW + timedelta(hours=80)).isoformat()
    warn = {
        "kind": "burn",
        "provider": "claude",
        "window": "week",
        "severity": "WARN",
        "resets_at": reset,
        "fingerprint": f"burn:claude:week:{reset}",
    }
    stop = {**warn, "severity": "STOP"}
    fresh, pruned, merged = apply_dedupe([warn], {"sent": {}}, now=NOW)
    assert len(fresh) == 1
    fresh2, _, _ = apply_dedupe([warn], merged, now=NOW)
    assert fresh2 == []
    fresh3, _, stopped = apply_dedupe([stop], merged, now=NOW)
    assert len(fresh3) == 1
    assert fresh3[0]["severity"] == "STOP"
    # Quiet runs and downgrades retain the highest delivered severity.
    fresh4, pruned4, _ = apply_dedupe([], stopped, now=NOW)
    assert fresh4 == []
    assert pruned4 == stopped
    for item in (warn, stop):
        assert apply_dedupe([item], pruned4, now=NOW)[0] == []
    # A new quota period is eligible even if the condition never cleared.
    reset2 = (NOW + timedelta(hours=248)).isoformat()
    next_warn = {**warn, "resets_at": reset2, "fingerprint": f"burn:claude:week:{reset2}"}
    fresh5, pruned5, _ = apply_dedupe([next_warn], stopped, now=NOW + timedelta(hours=81))
    assert fresh5 == [next_warn]
    assert pruned5["sent"] == {}


def test_spare_dedupe_survives_reset_jitter():
    # Claude reports the same reset as 07:59:59.65 then 08:00:00.21.
    reset = NOW + timedelta(hours=40)
    first = _verdict("claude", used=24.0, hours_left=40.0,
                     resets_at=(reset - timedelta(seconds=0.35)).isoformat())
    second = {**first, "hours_to_reset": 39.5,
              "resets_at": (reset + timedelta(seconds=0.21)).isoformat()}
    items = items_from_evaluate({"verdicts": {"claude": first}}, include_reset_soon=True)
    fresh, _, state = apply_dedupe(items, {"sent": {}}, now=NOW)
    assert len(fresh) == 1
    again = items_from_evaluate({"verdicts": {"claude": second}}, include_reset_soon=True)
    assert apply_dedupe(again, state, now=NOW + timedelta(minutes=30))[0] == []


def test_dedupe_warn_does_not_rearm_after_quiet_run():
    row = _verdict("codex", used=80.0, hours_left=80.0, pace_pct=300.0)
    items = items_from_evaluate({"verdicts": {"codex": row}})
    _, _, state = apply_dedupe(items, {"sent": {}}, now=NOW)
    _, quiet, _ = apply_dedupe([], state, now=NOW + timedelta(hours=1))
    assert apply_dedupe(items, quiet, now=NOW + timedelta(hours=2))[0] == []


def test_legacy_state_is_pruned_and_reset_offsets_are_normalized():
    row = _verdict("codex", used=80.0, hours_left=80.0, pace_pct=300.0)
    items = items_from_evaluate({"verdicts": {"codex": row}})
    row["resets_at"] = datetime.fromisoformat(row["resets_at"]).astimezone(timezone(timedelta(hours=3))).isoformat()
    assert items_from_evaluate({"verdicts": {"codex": row}}) == items
    legacy = {"sent": {"burn:codex:week:STOP": {"ts": NOW.isoformat(), "kind": "burn"}}}
    fresh, pruned, _ = apply_dedupe(items, legacy, now=NOW)
    assert fresh == items
    assert pruned["sent"] == {}


def test_format_message_contains_both_kinds():
    items = [
        {
            "kind": "burn",
            "provider": "claude",
            "window": "week",
            "severity": "WARN",
            "remaining": 20.0,
            "hours_to_reset": 80.0,
            "pace": "🔴 300% of quota pace",
            "projected_final": 110.0,
        },
        {
            "kind": "reset_soon",
            "provider": "grok",
            "window": "week",
            "remaining": 64.0,
            "hours_to_reset": 20.0,
        },
    ]
    msg = format_message(items)
    burn, spare = msg.split("\n\n")
    assert burn.startswith("<b>burn warning · Claude</b>\n20% left · refresh in 3d 8h\n<blockquote expandable>")
    assert "300% of quota pace" in burn.split("<blockquote")[1]
    assert spare.startswith("<b>use it before reset · Grok</b>\n64% left · refresh in 20h")


def test_run_alerts_dry_run_does_not_persist(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AI_QUOTAS_DATA_DIR", str(tmp_path))
    samples = [
        {
            "ts": NOW.isoformat(),
            "provider": "claude",
            "window": "week",
            "used_percent": 20.0,
            "resets_at": (NOW + timedelta(hours=10)).isoformat(),
            "status": "ok",
            "plan": None,
            "reason": None,
            "limit": None,
            "used": None,
        }
    ]
    monkeypatch.setattr("ai_quotas.core.load_samples", lambda *a, **k: samples)
    sent: list[str] = []
    state = tmp_path / "alert-state.json"
    report = run_alerts(
        path=tmp_path / "unused.jsonl",
        state_file=state,
        send=True,
        dry_run=True,
        include_reset_soon=True,
        now=NOW,
        sender=lambda text: sent.append(text) or "sent",
    )
    assert sent == []
    assert report["new"] >= 1
    assert report["delivery"] == "dry-run"
    stored = json.loads(state.read_text()) if state.exists() else {"sent": {}}
    assert stored.get("sent") == {}


def test_run_alerts_sender_persists(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AI_QUOTAS_DATA_DIR", str(tmp_path))
    result_samples = [
        {
            "ts": NOW.isoformat(),
            "provider": "claude",
            "window": "week",
            "used_percent": 20.0,
            "resets_at": (NOW + timedelta(hours=10)).isoformat(),
            "status": "ok",
            "plan": None,
            "reason": None,
            "limit": None,
            "used": None,
        }
    ]
    monkeypatch.setattr("ai_quotas.core.load_samples", lambda *a, **k: result_samples)
    sent: list[str] = []
    state = tmp_path / "alert-state.json"
    report = run_alerts(
        path=tmp_path / "unused.jsonl",
        state_file=state,
        send=True,
        include_reset_soon=True,
        now=NOW,
        sender=lambda text: sent.append(text) or "sent",
    )
    assert report["new"] >= 1
    assert report["delivery"] == "bundled"
    assert sent == []  # routine alerts bundle for the next day instead of sending immediately
    log_rows = [json.loads(line) for line in (tmp_path / "alert-log.jsonl").read_text().splitlines()]
    assert [r["head"] for r in log_rows] == ["use it before reset · Claude"]
    stored = json.loads(state.read_text())
    assert stored["sent"]
    report2 = run_alerts(
        path=tmp_path / "unused.jsonl",
        state_file=state,
        send=True,
        include_reset_soon=True,
        now=NOW,
        sender=lambda text: sent.append(text) or "sent",
    )
    assert report2["new"] == 0
    assert sent == []
    assert len((tmp_path / "alert-log.jsonl").read_text().splitlines()) == 1


@pytest.mark.parametrize("mode", [{"dry_run": True}, {"send": False}])
def test_preview_never_changes_existing_state(tmp_path: Path, monkeypatch, mode):
    monkeypatch.setattr("ai_quotas.core.load_samples", lambda *a, **k: [])
    state = tmp_path / "alert-state.json"
    original = '{"sent":{"old":{"kind":"burn","ts":"old"}}}\n'
    state.write_text(original)
    run_alerts(path=tmp_path / "unused.jsonl", state_file=state, now=NOW, **mode)
    assert state.read_text() == original


def test_burn_delivery_retries_and_persists_escalation(tmp_path: Path, monkeypatch):
    reset = NOW + timedelta(hours=80)
    samples = [
        {"ts": (NOW - timedelta(hours=1)).isoformat(), "provider": "claude", "window": "week",
         "used_percent": 78.0, "resets_at": reset.isoformat(), "status": "ok"},
        {"ts": NOW.isoformat(), "provider": "claude", "window": "week",
         "used_percent": 80.0, "resets_at": reset.isoformat(), "status": "ok"},
    ]
    monkeypatch.setattr("ai_quotas.core.load_samples", lambda *a, **k: samples)
    monkeypatch.setattr("ai_quotas.alerts.dispatch_urgent_burn", lambda *a, **k: {"telegram_urgent": "skip", "calm_notify": "skip", "notch_banner": "skip"})
    state = tmp_path / "alert-state.json"
    real_append = alerts.append_log
    fail_log = {"fail": True}
    monkeypatch.setattr(alerts, "append_log", lambda entries, sf=None: False if fail_log["fail"] else real_append(entries, sf))

    def run():
        return run_alerts(path=tmp_path / "unused.jsonl", state_file=state, now=NOW)

    # Actual sample math: 2%/h = 336% of weekly pace, remaining 20%.
    assert run()["delivery"] == "error:log-write"
    assert json.loads(state.read_text())["sent"] == {}
    fail_log["fail"] = False
    rep = run()
    assert rep["delivery"] == "bundled"
    assert rep["items"][0]["severity"] == "WARN"
    assert run()["new"] == 0
    # Missing provider and a quiet reading do not forget the logged warning.
    current = list(samples)
    samples.clear()
    assert run()["new"] == 0
    samples.extend(current)
    samples[0]["used_percent"] = 80.0
    assert run()["new"] == 0
    samples[0]["used_percent"] = 78.0
    assert run()["new"] == 0
    # 3%/h = 504%; a failed log write retries without forgetting WARN.
    samples[0]["used_percent"] = 77.0
    fail_log["fail"] = True
    failed = run()
    assert failed["delivery"] == "error:log-write"
    assert any(it["kind"] == "burn" and it["severity"] == "STOP" for it in failed["items"])
    burn_meta = next(v for v in json.loads(state.read_text())["sent"].values() if v["kind"] == "burn")
    assert burn_meta["severity"] == "WARN"
    fail_log["fail"] = False
    upgraded = run()
    assert any(it["kind"] == "burn" and it["severity"] == "STOP" for it in upgraded["items"])
    samples[0]["used_percent"] = 78.0
    assert run()["new"] == 0
    samples[0]["used_percent"] = 77.0
    assert run()["new"] == 0
    log_heads = [json.loads(line)["head"] for line in (tmp_path / "alert-log.jsonl").read_text().splitlines()]
    assert "burn warning · Claude" in log_heads and "burn stop · Claude" in log_heads


def test_heartbeat_due():
    assert heartbeat_due(0.0, 10.0, 5.0) is True
    assert heartbeat_due(8.0, 10.0, 5.0) is False
    assert heartbeat_due(1.0, 10.0, 5.0) is True
    assert heartbeat_due(0.0, 1.0, 0.0) is False


def test_ping_healthchecks_skip_empty():
    assert ping_healthchecks("") == "skip"


@pytest.mark.parametrize("extra", [[], ["--reset-soon"]])
def test_cli_alert_dry_run(multi_path: Path, tmp_path: Path, monkeypatch, extra):
    import os
    import subprocess
    import sys

    env = {
        **os.environ,
        "AI_QUOTAS_SAMPLES": str(multi_path),
        "AI_QUOTAS_DATA_DIR": str(tmp_path),
    }
    proc = subprocess.run(
        [sys.executable, "-m", "ai_quotas", "--samples", str(multi_path), "alert", "--dry-run", *extra],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(Path(__file__).resolve().parents[1]),
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "alerts firing=" in proc.stdout
    assert "delivery=" in proc.stdout


def _reset_series(provider: str, account: str, window: str, *, scheduled: bool) -> list[dict]:
    old_reset = (NOW - timedelta(minutes=20)) if scheduled else (NOW + timedelta(days=4))
    new_reset = NOW + timedelta(days=7)
    return [
        {
            "ts": (NOW - timedelta(hours=1)).isoformat(),
            "observed_at": (NOW - timedelta(hours=1)).isoformat(),
            "provider": provider,
            "account": account,
            "window": window,
            "status": "ok",
            "used_percent": 95.0,
            "resets_at": old_reset.isoformat(),
        },
        {
            "ts": (NOW - timedelta(minutes=15)).isoformat(),
            "observed_at": (NOW - timedelta(minutes=15)).isoformat(),
            "provider": provider,
            "account": account,
            "window": window,
            "status": "ok",
            "used_percent": 1.0,
            "resets_at": new_reset.isoformat(),
        },
        {
            "ts": NOW.isoformat(),
            "observed_at": NOW.isoformat(),
            "provider": provider,
            "account": account,
            "window": window,
            "status": "ok",
            "used_percent": 4.0,
            "resets_at": new_reset.isoformat(),
        },
    ]


def test_run_alerts_triggers_reset_checker_on_manual_and_unexpected(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AI_QUOTAS_DATA_DIR", str(tmp_path))
    samples = [
        *_reset_series("claude", "main@x.com", "week", scheduled=False),
        *_reset_series("claude", "main@x.com", "week_fable", scheduled=False),
        *_reset_series("codex", "work@x.com", "week", scheduled=False),
        *_reset_series("grok", "sched@x.com", "week", scheduled=True),
    ]
    credits = [
        credit_row(
            (NOW - timedelta(hours=1)).isoformat(),
            "claude",
            credit_id="c1",
            title="Manual Reset",
            expires_at=(NOW + timedelta(days=30)).isoformat(),
            scope="week",
            account="main@x.com",
        ),
        none_row((NOW - timedelta(minutes=15)).isoformat(), "claude", account="main@x.com"),
    ]
    monkeypatch.setattr("ai_quotas.core.load_samples", lambda *a, **k: samples)
    monkeypatch.setattr("ai_quotas.alerts.load_reset_credits", lambda *a, **k: credits)

    checks: list[tuple[str, str | None, Path | None]] = []

    def spy_checker(prov: str, acct: str | None, db: Path | None) -> dict:
        checks.append((prov, acct, db))
        return {"provider": prov, "account": acct, "status": "ok"}

    # dry_run, send=False, and failed log write never trigger reset checks.
    assert run_alerts(
        path=tmp_path / "db.sqlite3",
        state_file=tmp_path / "s1.json",
        dry_run=True,
        now=NOW,
        reset_checker=spy_checker,
    )["reset_checks"] == []
    assert run_alerts(
        path=tmp_path / "db.sqlite3",
        state_file=tmp_path / "s2.json",
        send=False,
        now=NOW,
        reset_checker=spy_checker,
    )["reset_checks"] == []
    real_append = alerts.append_log
    monkeypatch.setattr(alerts, "append_log", lambda *a, **k: False)
    assert run_alerts(
        path=tmp_path / "db.sqlite3",
        state_file=tmp_path / "s3.json",
        now=NOW,
        reset_checker=spy_checker,
    )["reset_checks"] == []
    monkeypatch.setattr(alerts, "append_log", real_append)
    assert checks == []

    # Successful bundling triggers once per (provider, account) for manual + unexpected, never scheduled.
    db_path = tmp_path / "db.sqlite3"
    rep = run_alerts(
        path=db_path,
        state_file=tmp_path / "s4.json",
        now=NOW,
        reset_checker=spy_checker,
    )
    assert rep["reset_delivery"] == "bundled"
    assert [(p, a) for p, a, _ in checks] == [("claude", "main@x.com"), ("codex", "work@x.com")]
    assert all(db == db_path for _, _, db in checks)
    assert len(rep["reset_checks"]) == 2

    # Checker raising must stay fail-open after bundling.
    rep_err = run_alerts(
        path=db_path,
        state_file=tmp_path / "s5.json",
        now=NOW,
        reset_checker=lambda *_: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert len(rep_err["reset_checks"]) == 2
    assert all(item["status"] == "error" and "boom" in item["error"] for item in rep_err["reset_checks"])


def test_trigger_reset_count_check_providers_and_fail_open(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    db = tmp_path / "quota.sqlite3"

    # Claude configured vs unconfigured / missing account
    monkeypatch.setattr("ai_quotas.claude_reset_worker.is_configured", lambda acct: acct == "main@x.com")
    seen_claude: list[tuple[str, bool, bool, Path]] = []

    def fake_claude_check(acct: str, *, scheduled: bool = False, force: bool = False, path: Path | None = None):
        seen_claude.append((acct, scheduled, force, path))
        return {"status": "ok", "total": 2, "error": None}

    monkeypatch.setattr("ai_quotas.claude_reset_worker.check", fake_claude_check)
    res_c = reset_check.trigger_reset_count_check("claude", "MAIN@x.com", path=db)
    assert res_c == {"provider": "claude", "account": "main@x.com", "status": "ok", "remaining": 2, "error": None}
    assert seen_claude == [("main@x.com", True, True, db)]
    assert reset_check.trigger_reset_count_check("claude", "other@x.com", path=db)["reason"] == "no_chrome_profile"
    assert reset_check.trigger_reset_count_check("claude", None, path=db)["reason"] == "no_chrome_profile"

    # Owned Codex + Grok persistence
    owned_codex = SimpleNamespace(provider="codex", id="codex-work", account="work@x.com", default=False)
    owned_grok = SimpleNamespace(provider="grok", id="grok-main", account="grok@x.com", default=True)
    monkeypatch.setattr("ai_quotas.owned.discover", lambda: ([owned_codex, owned_grok], []))
    monkeypatch.setattr(
        "ai_quotas.adapters.codex.snapshot_owned",
        lambda ts, login: [
            {"provider": "codex", "window": "week", "status": "ok", "used_percent": 1.0},
            credit_row(ts, "codex", credit_id="cx-1", title="Codex Reset", account=login.account),
        ],
    )
    monkeypatch.setattr(
        "ai_quotas.adapters.grok.snapshot_owned",
        lambda ts, login: [credit_row(ts, "grok", credit_id="gx-1", title="Grok Reset", account=login.account)],
    )
    res_cx = reset_check.trigger_reset_count_check("codex", "work@x.com", path=db)
    res_gx = reset_check.trigger_reset_count_check("grok", "grok@x.com", path=db)
    assert res_cx == {"provider": "codex", "account": "work@x.com", "status": "ok", "source": "owned", "written": 1}
    assert res_gx == {"provider": "grok", "account": "grok@x.com", "status": "ok", "source": "owned", "written": 1}
    stored_ids = {r.get("credit_id") for r in load_reset_credits(db)}
    assert {"cx-1", "gx-1"}.issubset(stored_ids)

    # Borrowed Codex fallback: account mismatch skips, match persists
    monkeypatch.setattr("ai_quotas.owned.discover", lambda: ([], []))
    monkeypatch.setattr(
        "ai_quotas.collector.sample_all_split",
        lambda ts, providers=None, progress=False: (
            [],
            [credit_row(ts, "codex", credit_id="cx-local", title="Local", account="local@x.com")],
            [],
        ),
    )
    assert reset_check.trigger_reset_count_check("codex", "other@x.com", path=db)["reason"] == "account_not_local"
    res_b = reset_check.trigger_reset_count_check("codex", "local@x.com", path=db)
    assert res_b == {"provider": "codex", "account": "local@x.com", "status": "ok", "source": "borrowed", "written": 1}
    assert any(r.get("credit_id") == "cx-local" for r in load_reset_credits(db))

    # Unsupported provider skips & exceptions fail-open
    assert reset_check.trigger_reset_count_check("agy", "main@x.com", path=db)["reason"] == "unsupported_provider"
    monkeypatch.setattr("ai_quotas.owned.discover", lambda: (_ for _ in ()).throw(RuntimeError("probe boom")))
    err = reset_check.trigger_reset_count_check("codex", "work@x.com", path=db)
    assert err["status"] == "error" and "probe boom" in err["error"]
