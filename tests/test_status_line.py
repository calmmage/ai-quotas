from datetime import datetime, timedelta, timezone

from ai_quotas import core, storage
from ai_quotas.active_agents import count_working
from ai_quotas.status_line import render


NOW = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
ACCOUNT = "main@example.com"
RESET = NOW + timedelta(hours=20)


def sample(used, *, ts=NOW, reset=RESET, account=ACCOUNT, window="week"):
    return {"provider": "claude", "window": window, "status": "ok", "used_percent": used,
            "ts": ts.isoformat(), "resets_at": reset.isoformat(), "account": account}


def test_fast_burn_uses_the_current_account_and_reset():
    history = [
        sample(10, ts=NOW - timedelta(hours=4), account="work@example.com"),
        sample(95, ts=NOW - timedelta(hours=3), reset=NOW - timedelta(hours=1)),
        sample(60, ts=NOW - timedelta(hours=2)),
        sample(62, ts=NOW - timedelta(minutes=20)),
    ]
    payload = {"rate_limits": {
        "seven_day": {"used_percentage": 70, "resets_at": RESET.timestamp()},
        "five_hour": {"used_percentage": 10, "resets_at": (NOW + timedelta(hours=3)).timestamp()},
    }}

    assert render("claude", ACCOUNT, history, NOW, payload=payload, color=True, agents=8) == (
        "\033[90mquota left 30% reset 20h · 5.0pp/h · 8 active\033[0m"
    )
    assert render("claude", ACCOUNT, history, NOW, payload=payload, width=22, agents=8) == "30% left · 8 active"


def test_quiet_quota_and_one_critical_fable_pool():
    healthy = [sample(20), sample(19, window="week_fable"), sample(99, window="5h")]
    assert render("claude", ACCOUNT, healthy, NOW, agents=8, color=True) == "\033[90m8 active\033[0m"

    low = [sample(75), sample(85, window="week_fable")]
    assert render("claude", ACCOUNT, low, NOW) == "Fable 15% reset 20h"
    critical = [sample(80), sample(95, window="week_fable"),
                sample(85, window="week_fable", ts=NOW-timedelta(hours=2))]
    assert render("claude", ACCOUNT, critical, NOW, agents=8, color=True) == (
        "\033[90mFable 5% reset 20h · \033[31m5.0pp/h\033[90m · 8 active\033[0m"
    )


def test_fable_out_shows_the_opus_pool():
    fable_out = [sample(74), sample(100, window="week_fable")]
    assert render("claude", ACCOUNT, fable_out, NOW, agents=2) == "only Opus 26% reset 20h · 2 active"
    assert render("claude", ACCOUNT, fable_out, NOW, width=19, agents=2) == "Opus 26% · 2 active"
    all_out = [sample(100), sample(100, window="week_fable")]
    assert render("claude", ACCOUNT, all_out, NOW) == "quota left 0% reset 20h"


def test_cache_uses_only_recent_unexpired_observations(tmp_path):
    path = tmp_path / "quotas.sqlite3"
    stale = sample(30, ts=NOW - timedelta(hours=2))
    expired = sample(90, reset=NOW - timedelta(minutes=1))
    rolled_out = {**sample(20), "quota_source": "codex_rollout", "observed_at": "2026-11-16T18:00:00Z"}
    storage.append_samples(path, [stale, expired, rolled_out])

    history = core.load_samples(path, all_accounts=True, since=NOW - timedelta(days=1))
    assert rolled_out not in history
    assert len(history) == 2
    assert render("claude", ACCOUNT, history, NOW, agents=0) == "0 active"
    assert render("claude", None, [sample(99)], NOW) == ""


def test_counts_working_roots_and_subagents_once():
    worker = {"id": "child", "state": "working"}
    terminal = {"paneKey": "one", "state": "working", "mainAgent": {"state": "waiting"},
                "subagents": [worker, {"id": "blocked", "state": "blocked"}]}
    chat = {"paneKey": "two", "state": "working", "subagents": [worker], "children": [
        {**worker, "kind": "agent", "membership": "live"},
        {"id": "command", "kind": "command", "membership": "live", "state": "working"},
    ]}
    stale = {"paneKey": "three", "state": "done", "subagentObservation": "unverifiable", "subagents": [worker]}
    result = {"worktrees": [{"agents": [terminal, chat, stale]}, {"agents": [terminal]}]}
    assert count_working({"result": result}) == 3
    assert count_working({"result": {**result, "truncated": True}}) is None
