from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from ai_quotas import claude_reset_worker as worker


def test_chrome_response_uses_only_the_requested_organization():
    text = (
        'Other browser data: {"organization":"other","visible":{"total":4}}\n'
        '```json\n{"organization":"shared","visible":{"total":3,"groups":[]}}\n```\n'
        'Other details: {"status":"complete"}'
    )
    assert worker._extract_inventory(text, "shared")["visible"]["total"] == 3
    assert worker._extract_inventory(text, "main") is None


def test_manual_and_hourly_join_and_keep_last_success(tmp_path, monkeypatch):
    account = "main@example.com"
    monkeypatch.setattr(worker, "profiles", lambda: {account: "Default"})
    entered, release = Event(), Event()
    calls = []
    group = dict(title="Weekly reset", scope="week", count=1,
                 expires_at=(datetime.now(UTC) + timedelta(days=30)).isoformat())

    def read(email):
        calls.append(email)
        entered.set()
        assert release.wait(3)
        return {"groups": [group]}

    monkeypatch.setattr(worker, "agent_read", read)
    monkeypatch.setattr(worker, "read_page", lambda *_: pytest.fail("duplicate check"))
    path = tmp_path / "quota.sqlite3"
    with ThreadPoolExecutor() as pool:
        first = pool.submit(worker.check, account, path=path)
        assert entered.wait(3)
        second = pool.submit(worker.check, account, scheduled=True, path=path)
        release.set()
        assert first.result()["groups"] == second.result()["groups"]
    assert calls == [account]

    def denied(email):
        raise ValueError("Chrome needs sign-in")

    monkeypatch.setattr(worker, "agent_read", denied)
    failed = worker.check(account, path=path)
    assert failed["status"] == "error" and failed["groups"][0]["count"] == 1
    assert failed["checked_at"] == first.result()["checked_at"]
    with pytest.raises(ValueError, match="No Chrome profile"):
        worker.check("different@example.com", path=path)


@pytest.mark.parametrize("listing", [
    {"account": "other@example.com", "total": 0, "groups": []},
    {"account": "a@example.com", "total": 4, "groups": []},
    {"account": "a@example.com", "groups": []},
])
def test_incomplete_chrome_receipt_is_rejected(monkeypatch, listing):
    import json
    import subprocess
    monkeypatch.setattr(worker, "profiles", lambda: {"a@example.com": "Default"})
    monkeypatch.setattr(worker.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess([], 0, json.dumps(listing), ""))
    with pytest.raises(ValueError):
        worker.read_page("a@example.com")


@pytest.mark.parametrize(
    ("previous_status", "wait_seconds"),
    [("ok", worker.OK_INTERVAL_S), ("error", worker.ERROR_RETRY_S)],
)
def test_scheduled_interval_retries_errors_faster(monkeypatch, tmp_path, previous_status, wait_seconds):
    account = "main@example.com"
    path = tmp_path / "quota.sqlite3"
    monkeypatch.setattr(worker, "profiles", lambda: {account: "Default"})
    observed_now = datetime.now(UTC)
    age = timedelta(seconds=wait_seconds - 60)
    monkeypatch.setattr(worker, "inventory", lambda *_: {
        "status": previous_status, "attempted_at": (observed_now - age).isoformat(),
    })
    calls = []
    monkeypatch.setattr(worker, "agent_read", lambda email: calls.append(email) or {"groups": []})
    monkeypatch.setattr(worker, "record", lambda *args, **kwargs: {"status": "ok"})
    worker.check(account, scheduled=True, path=path)
    assert calls == []
    age = timedelta(seconds=wait_seconds + 5)
    worker.check(account, scheduled=True, path=path)
    assert calls == [account]


def test_parse_cedar_ember_and_check_all(monkeypatch, tmp_path):
    listing = {
        "eligible": True,
        "grants": [
            {
                "id": "g1", "label": "Weekly", "type": "weekly", "resets_left": 1,
                "clears": ["seven_day"], "paused": False, "usable_now": True,
                "ends_at": "2026-12-10T22:00:00+00:00",
            },
            {
                "id": "g2", "label": "Fable reset", "type": "full", "resets_left": 2,
                "clears": ["seven_day_overage_included"], "paused": False, "usable_now": True,
                "ends_at": "2027-03-09T07:59:00+00:00",
            },
        ],
    }
    parsed = worker.parse_cedar_ember("shared@example.com", listing)
    assert parsed["total"] == 3
    assert len(parsed["groups"]) == 2
    path = tmp_path / "quota.sqlite3"
    monkeypatch.setattr(worker, "profiles", lambda: {
        "shared@example.com": "Profile 4", "main@example.com": "Default",
    })
    def chrome_read(account):
        if account == "shared@example.com":
            return parsed
        raise ValueError(f"Chrome cannot verify {account}")

    monkeypatch.setattr(worker, "chrome_extension_read", chrome_read)
    monkeypatch.setattr(worker, "read_page", lambda acct: (_ for _ in ()).throw(ValueError("no window")))
    res = worker.check_all(force=True, path=path)
    assert res["shared@example.com"]["status"] == "ok"
    assert sum(g["count"] for g in res["shared@example.com"]["groups"]) == 3
    assert res["main@example.com"]["status"] == "error"
    assert "Chrome cannot verify main@example.com" in res["main@example.com"]["error"]


def test_scheduled_force_bypasses_24h_throttle_without_agent(monkeypatch, tmp_path):
    account = "main@example.com"
    path = tmp_path / "quota.sqlite3"
    monkeypatch.setattr(worker, "profiles", lambda: {account: "Default"})
    monkeypatch.setattr(worker, "inventory", lambda *_: {
        "status": "ok",
        "attempted_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
    })
    read_calls: list[str] = []
    monkeypatch.setattr(worker, "read_page", lambda email: read_calls.append(email) or {"groups": []})
    monkeypatch.setattr(worker, "agent_read", lambda *_: pytest.fail("should not spawn agent_read"))
    monkeypatch.setattr(
        worker,
        "record",
        lambda acct, groups, **kw: {"account": acct, "status": "ok", "total": len(groups)},
    )
    res = worker.check(account, scheduled=True, force=True, path=path)
    assert read_calls == [account]
    assert res["status"] == "ok"


def test_parse_real_chrome_pid_skips_sidecar_and_helpers():
    from ai_quotas.chrome_cleanup import parse_real_chrome_pid

    ps_out = "\n".join([
        "  123 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/tmp/github",
        "  456 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --type=renderer",
        "  588 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "  999 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --type=gpu-process",
    ])
    assert parse_real_chrome_pid(ps_out) == 588
    assert parse_real_chrome_pid("123 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/x") is None


def test_chrome_extension_read_prompt_and_finally_cleanup(monkeypatch, tmp_path):
    import json
    import subprocess

    org = "11111111-2222-3333-4444-555555555555"
    monkeypatch.setattr(worker, "_claude_bin", lambda: "/usr/local/bin/claude")
    monkeypatch.setattr(worker, "_chrome_identity", lambda acct: (org, tmp_path))
    closed_markers: list[str] = []
    prompts: list[str] = []
    monkeypatch.setattr(worker, "close_marked_tabs", lambda m: closed_markers.append(m) or 1)

    ok_stdout = json.dumps({"organization": org, "usage": {"eligible": True, "grants": []}})

    def fake_ok(cmd, **kw):
        prompts.append(cmd[cmd.index("-p") + 1])
        return subprocess.CompletedProcess(cmd, 0, ok_stdout, "")

    monkeypatch.setattr(worker.subprocess, "run", fake_ok)
    res = worker.chrome_extension_read("main@example.com")
    assert res["total"] == 0
    assert len(closed_markers) == 1
    marker = closed_markers[0]
    assert marker.startswith("ai-quotas-reset-")
    prompt = prompts[0]
    assert f"https://claude.ai/api/organizations#{marker}" in prompt
    assert f"https://claude.ai/api/organizations/{org}/usage?cedar_ember=1&skip_spend=1#{marker}" in prompt
    assert f"https://claude.ai/settings/usage#{marker}" in prompt
    assert "tabs_close_mcp" in prompt
    assert "list_connected_browsers" in prompt
    assert "select_browser" in prompt
    assert "NEVER call switch_browser" in prompt

    def fake_timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 90)

    monkeypatch.setattr(worker.subprocess, "run", fake_timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        worker.chrome_extension_read("main@example.com")
    assert len(closed_markers) == 2
    assert closed_markers[1].startswith("ai-quotas-reset-") and closed_markers[1] != marker
