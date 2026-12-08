from datetime import datetime, timedelta, timezone

import pytest

from ai_quotas import reset_credits as rc
from ai_quotas.claude_reset_store import inventory, record
from ai_quotas.storage import append_reset_credits, load_reset_credits


def group(scope="week_fable", count=3):
    deadline = (datetime.now(timezone.utc) + timedelta(days=60)).replace(second=0, microsecond=0)
    return {"scope": scope, "count": count, "title": "Fable reset" if scope == "week_fable" else "Weekly reset",
            "expires_at": deadline.isoformat()}


def test_account_inventory_survives_failed_browser_and_oauth_checks(tmp_path):
    db = tmp_path / "q.sqlite3"
    grants = [group(), group("week", 1)]
    observed = record("Shared@example.com", grants, path=db)
    record("main@example.com", [], path=db)
    assert sum(g["count"] for g in observed["groups"]) == 4
    assert inventory("MAIN@example.com", db)["groups"] == []
    failed = record("shared@example.com", [], error="Wrong Claude account", path=db)
    assert failed["status"] == "error"
    assert failed["checked_at"] == observed["checked_at"]
    assert failed["groups"] == observed["groups"]
    assert failed["error"] == "Wrong Claude account"

    record("shared@example.com", grants, path=db)
    now = datetime.now(timezone.utc)
    later = now + timedelta(minutes=30)
    oauth = rc.none_row(later.isoformat(), "claude", account="shared@example.com")
    append_reset_credits(db, [oauth])
    rows = [r for r in load_reset_credits(db) if r["account"] == "shared@example.com"]
    assert len(rc.usable_credits(rows, "claude", "week", now=later)) == 1
    assert len(rc.usable_credits(rows, "claude", "week_fable", now=later)) == 3
    stale = later + timedelta(hours=3)
    assert rc.summarize(rows, now=stale)["claude"]["status"] == "stale"
    assert rc.usable_credits(rows, "claude", "week", now=stale) == []
    assert all(s["status"] == "available" for s in rc.credit_states(rows, now=stale))


def test_complete_verified_listing_reconciles_one_group_and_zero_immediately(tmp_path):
    db = tmp_path / "q.sqlite3"
    grant = group()
    record("shared@example.com", [grant], path=db)
    record("shared@example.com", [{**grant, "count": 2}], path=db)
    states = rc.credit_states(load_reset_credits(db))
    assert sorted(s["status"] for s in states) == ["available", "available", "consumed"]
    result = record("shared@example.com", [], path=db)
    assert result["status"] == "ok" and result["groups"] == []
    assert rc.summarize(load_reset_credits(db))["claude"]["available"] == 0


@pytest.mark.parametrize("bad", [{"count": 0}, {"count": True}, {"scope": "5h"},
                                 {"expires_at": "2035-01-01T12:00"}, {"expires_at": "yesterday"}])
def test_malformed_batch_does_not_replace_verified_inventory(tmp_path, bad):
    db = tmp_path / "q.sqlite3"
    grant = group()
    verified = record("main@example.com", [grant], path=db)
    with pytest.raises(ValueError):
        record("main@example.com", [group("week", 1), {**grant, **bad}], path=db)
    assert inventory("main@example.com", db) == verified


def test_command_outputs_per_window_counts_and_group_deadlines(tmp_path, capsys, monkeypatch):
    from ai_quotas.cli import table_rows
    from ai_quotas.quick_table import print_quick_table
    from ai_quotas.storage import append_samples

    db = tmp_path / "q.sqlite3"
    now = datetime.now(timezone.utc)
    deadline = (now + timedelta(days=5)).isoformat()
    monkeypatch.setenv("AI_QUOTAS_ACCOUNT_CLAUDE", "main@example.com")
    samples = [{"provider": "claude", "window": scope, "used_percent": 20, "status": "ok",
                "ts": now.isoformat(), "resets_at": deadline, "account": "main@example.com", "account_default": True}
               for scope in ["week", "week_fable"]]
    append_samples(db, samples)
    record("main@example.com", [group(), group("week", 1)], path=db)
    record("other@example.com", [group("week", 7)], path=db)
    lines = {r.window: r for r in table_rows(path=db, samples=samples, full=True)}
    assert lines["week"].remaining_percent_total == 180
    assert lines["week_fable"].remaining_percent_total == 380
    assert print_quick_table(samples, path=db) == 0
    out = capsys.readouterr().out
    assert "3 × Fable reset exp" in out and "1 × Weekly reset exp" in out
    assert "7 ×" not in out


def test_prior_verified_receipt_preserves_newer_failure(tmp_path):
    from datetime import datetime, timedelta, timezone
    import pytest
    from ai_quotas.claude_reset_store import record

    now = datetime.now(timezone.utc)
    path = tmp_path / "receipt.sqlite3"
    account = "shared@example.com"
    failure = record(account, [], path=path, error="Mac is locked")
    earlier = now - timedelta(minutes=3)
    result = record(account, [{"title": "Weekly", "count": 1, "scope": "week",
                               "expires_at": (now + timedelta(days=2)).isoformat()}],
                    path=path, observed_at=earlier)
    assert result["attempted_at"] == failure["attempted_at"] and result["status"] == "error"
    assert result["checked_at"] == earlier.isoformat() and result["groups"][0]["count"] == 1
    with pytest.raises(ValueError):
        record(account, [], path=path, observed_at=now + timedelta(hours=1))
