"""The normal command must stay offline, fast, attributable and honest."""
from datetime import datetime, timedelta, timezone

from ai_quotas import cli, core, storage


def test_default_never_collects_and_shows_each_account(tmp_path, monkeypatch, capsys):
    path = tmp_path / "quota.sqlite3"
    now = datetime.now(timezone.utc)
    rows = []
    for account, used in (("one@example.com", 10), ("two@example.com", 85)):
        for window in ("week", "5h"):
            rows.append(dict(provider="codex", account=account, window=window,
                             status="ok", used_percent=used,
                             ts=(now - timedelta(hours=2)).isoformat(),
                             resets_at=(now + timedelta(days=2)).isoformat()))
    storage.append_samples(path, rows)
    def forbidden(**kwargs):
        raise AssertionError("default blocked on collection")
    monkeypatch.setattr(cli, "sample_now", forbidden)
    original_load = storage._load_table
    def no_full_history(path, table):
        assert table != "quota_samples", "default parsed the full history"
        return original_load(path, table)
    monkeypatch.setattr(storage, "_load_table", no_full_history)
    assert cli.main(["--database", str(path)]) == 0
    out = capsys.readouterr().out
    assert "one@example.com" in out and "two@example.com" in out
    assert "10%" in out and "85%" in out
    assert "5h" not in out
    assert "stale" in out.lower()


def test_explicit_refresh_collects_once(tmp_path, monkeypatch, capsys):
    path = tmp_path / "quota.sqlite3"
    calls = []
    def collect(**kwargs):
        calls.append(kwargs)
        storage.append_samples(path, [dict(provider="grok", window="week", status="ok",
            ts=datetime.now(timezone.utc).isoformat(), used_percent=57)])
    monkeypatch.setattr(cli, "sample_now", collect)
    assert cli.main(["--database", str(path), "-r"]) == 0
    assert len(calls) == 1
    assert "57%" in capsys.readouterr().out


def test_snapshot_matches_source_and_observation_selection(tmp_path):
    path = tmp_path / "quota.sqlite3"
    now = datetime.now(timezone.utc)
    base = dict(provider="codex", account="one@example.com", window="week", status="ok")
    rows = [
        dict(base, ts=(now - timedelta(minutes=10)).isoformat(), used_percent=30, source="owned"),
        dict(base, ts=now.isoformat(), used_percent=40, source="borrowed"),
        dict(base, ts=now.isoformat(), used_percent=80, source="borrowed",
             quota_source="codex_rollout", observed_at=(now - timedelta(days=1)).isoformat()),
    ]
    storage.append_samples(path, rows)
    full = core.latest_by_key(core.load_samples(path, all_accounts=True))
    quick = core.latest_by_key(core.load_samples(path, all_accounts=True, latest_only=True))
    assert quick == full


def test_existing_store_gets_snapshot_index_without_schema_change(tmp_path):
    import sqlite3
    path = tmp_path / "quota.sqlite3"
    storage.append_samples(path, [dict(provider="grok", window="week", status="ok",
        ts=datetime.now(timezone.utc).isoformat(), used_percent=50)])
    with sqlite3.connect(path) as conn:
        conn.execute("DROP INDEX quota_samples_snapshot")
    assert storage.load_samples(path, latest_only=True)[0]["used_percent"] == 50
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'quota_samples_snapshot'").fetchone()


def test_unknown_and_expired_readings_are_not_current(tmp_path, capsys):
    from ai_quotas.quick_table import print_quick_table
    now = datetime.now(timezone.utc)
    rows = [dict(provider="agy", account="one@example.com", window="week_gemini_pro",
                 ts=(now - timedelta(days=2)).isoformat(), used_percent=0, status="ok",
                 resets_at=(now - timedelta(days=1)).isoformat()),
            dict(provider="agy", account="one@example.com", window="unknown",
                 ts=now.isoformat(), status="error", reason="fetch failed"),
            dict(provider="claude", account="never-answered@example.com", window="unknown",
                 ts=now.isoformat(), status="unavailable", reason="no reading")]
    print_quick_table(rows, path=tmp_path / "empty.jsonl")
    out = capsys.readouterr().out
    assert "unavailable" in out
    assert "due" not in out
    assert "0%" not in out
    assert "never-answered@example.com" in out


def test_default_shows_one_main_quota_and_full_keeps_secondary(tmp_path, capsys):
    path = tmp_path / "quota.sqlite3"
    now = datetime.now(timezone.utc)
    rows = [dict(provider=provider, account="one@example.com", window=window,
                 status="ok", used_percent=used, ts=now.isoformat(),
                 resets_at=(now + timedelta(days=2)).isoformat())
            for provider, window, used in (
                ("claude", "week", 20), ("claude", "week_fable", 70),
                ("codex", "week", 30), ("codex", "5h", 80),
                ("grok", "week", 40),
                ("agy", "week_gemini_pro", 50), ("agy", "week_opus", 90),
                ("agy", "week_gemini_argon", 100))]
    # A Fable reading alone must not become an apparently healthy main quota.
    rows.append(dict(rows[1], account="missing-main@example.com"))
    rows.extend(dict(row, account="tight-fable@example.com", used_percent=95 if row["window"] == "week_fable" else 20)
                for row in rows[:2])
    rows.extend(dict(row, account="empty-fable@example.com", used_percent=100 if row["window"] == "week_fable" else 89)
                for row in rows[:2])
    storage.append_samples(path, rows)
    assert cli.main(["--database", str(path)]) == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if "one@example.com" in line]
    assert len(lines) == 4
    assert all(title in out for title in ("Claude Opus", "Codex week", "Grok week", "Gemini week"))
    assert all(title not in out for title in ("Claude+GPT", "Argon", "5h"))
    tight = [line for line in out.splitlines() if "tight-fable@example.com" in line]
    assert len(tight) == 1 and "Claude Opus" in tight[0] and "80%" in tight[0] and "Fable 5%" in tight[0]
    empty = next(line for line in out.splitlines() if "empty-fable@example.com" in line)
    assert "Claude Opus" in empty and "11%" in empty and "Fable 0%" in empty
    missing = next(line for line in out.splitlines() if "missing-main@example.com" in line)
    assert "Claude week" in missing and "unavailable" in missing and "%" not in missing
    assert out.index("remains") < out.index("spent")
    assert "\033[" not in out  # redirected output stays readable

    assert cli.main(["--database", str(path), "--full"]) == 0
    full = capsys.readouterr().out
    assert all(title in full for title in ("Fable", "Argon", "5h"))
    assert "Claude+GPT" not in full and "GPT week" not in full


def test_terminal_emphasizes_remaining_and_every_petr_line(tmp_path, monkeypatch, capsys):
    import sys
    from ai_quotas.quick_table import print_quick_table

    now = datetime.now(timezone.utc)
    account = "petr.b.lavrov@gmail.com"
    rows = [dict(provider="grok", account=account, window="week", status="ok",
                 used_percent=22, ts=now.isoformat()),
            dict(provider="grok", account=account, window="credits_balance", status="ok",
                 remaining=10, unit="usd", ts=now.isoformat()),
            dict(provider="codex", account="other@example.com", window="week", status="ok",
                 used_percent=40, ts=now.isoformat())]
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert print_quick_table(rows, path=tmp_path / "empty.jsonl") == 0
    out = capsys.readouterr().out
    petr_lines = [line for line in out.splitlines() if account in line]
    assert len(petr_lines) == 2  # quota row and credit footer
    assert all(line.startswith("\033[1m") and line.endswith("\033[0m") for line in petr_lines)
    background = "\033[48;2;48;56;68m"
    assert all(background in line for line in petr_lines)
    assert petr_lines[0].count(background) == 4  # restored after each colored cell
    assert "\033[1m\033[36m    78%\033[0m\033[1m" in petr_lines[0]
    assert "\033[2m  22%\033[0m\033[1m" in petr_lines[0]
    other = next(line for line in out.splitlines() if "other@example.com" in line)
    assert not other.startswith("\033[1m")
    assert background not in other
