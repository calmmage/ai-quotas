"""Reset credits: lifecycle derivation, adapters' parsers, storage, CLI surface."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ai_quotas.storage import SCHEMA_VERSION
from ai_quotas import reset_credits as rc
from ai_quotas.adapters import codex, grok
from ai_quotas.adapters import claude as claude_adapter
from ai_quotas.collector import sample_all_split
from ai_quotas.storage import append_reset_credits, load_reset_credits, row_counts, schema_version

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 9, 4, 12, 0, tzinfo=timezone.utc)


def _ts(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _avail(dt: datetime, cid: str = "c1", exp: datetime | None = None) -> dict:
    return rc.credit_row(
        _ts(dt),
        "codex",
        credit_id=cid,
        title="Full reset",
        granted_at=_ts(dt - timedelta(days=10)),
        expires_at=_ts(exp or (dt + timedelta(days=10))),
    )


# ---------------------------------------------------------------- lifecycle


def test_available_state_and_remaining_total():
    rows = [_avail(NOW - timedelta(hours=2)), _avail(NOW - timedelta(hours=1))]
    states = rc.credit_states(rows, now=NOW)
    assert [s["status"] for s in states] == ["available"]
    summary = rc.summarize(rows, now=NOW)
    assert summary["codex"]["available"] == 1
    assert summary["codex"]["credits"][0]["expires_in_hours"] == pytest.approx(239.0, abs=0.1)
    assert rc.remaining_total(46.0, 1) == 154.0
    assert rc.remaining_total(None, 1) is None


def test_brief_empty_probe_does_not_consume_a_listed_credit():
    """Codexbar can answer 'no credits' for a minute and then list them again."""
    listed = NOW - timedelta(minutes=20)
    empty = NOW - timedelta(minutes=6)
    rows = [_avail(listed, cid="live", exp=NOW + timedelta(days=8)), rc.none_row(_ts(empty), "codex", "codexbar lists no available reset credit")]
    states = rc.credit_states(rows, now=NOW)
    assert states[0]["status"] == "available"
    assert states[0]["ended_at"] is None
    summary = rc.summarize(rows, now=NOW)["codex"]
    assert summary["status"] == "available"
    assert summary["available"] == 1
    assert summary["consumed"] == 0
    assert rc.usable_credits(rows, "codex", "week", now=NOW)[0]["credit_id"] == "live"


def test_other_account_empty_probe_does_not_consume():
    """An empty listing from a different login is not a redemption."""
    mine = _avail(NOW - timedelta(hours=5), cid="live", exp=NOW + timedelta(days=8))
    mine["account"] = "petr@example.com"
    other = rc.none_row(
        _ts(NOW - timedelta(minutes=5)),
        "codex",
        "codexbar lists no available reset credit",
        account="shared@example.com",
    )
    states = rc.credit_states([mine, other], now=NOW)
    assert states[0]["status"] == "available"
    assert states[0]["ended_at"] is None
    summary = rc.summarize([mine, other], now=NOW)["codex"]
    assert summary["available"] == 1
    assert summary["consumed"] == 0
    assert rc.usable_credits([mine, other], "codex", "week", now=NOW)[0]["credit_id"] == "live"


def test_credit_returning_after_empty_probe_stays_available():
    empty = NOW - timedelta(minutes=10)
    rows = [
        _avail(NOW - timedelta(hours=1), cid="live"),
        rc.none_row(_ts(empty), "codex"),
        _avail(NOW - timedelta(minutes=4), cid="live"),
    ]
    states = rc.credit_states(rows, now=NOW)
    assert states[0]["status"] == "available"
    assert rc.summarize(rows, now=NOW)["codex"]["consumed"] == 0


def test_consumed_when_id_disappears_before_expiry():
    t0 = NOW - timedelta(hours=3)
    rows = [_avail(t0), _avail(t0 + timedelta(minutes=30)), rc.none_row(_ts(t0 + timedelta(hours=1)), "codex")]
    states = rc.credit_states(rows, now=NOW)
    assert states[0]["status"] == "consumed"
    assert states[0]["ended_at"] == _ts(t0 + timedelta(hours=1))
    assert rc.summarize(rows, now=NOW)["codex"]["consumed"] == 1


def test_expired_when_still_listed_past_expiry():
    exp = NOW - timedelta(hours=1)
    rows = [_avail(NOW - timedelta(days=1), exp=exp)]
    states = rc.credit_states(rows, now=NOW)
    assert states[0]["status"] == "expired"
    assert states[0]["ended_at"] == _ts(exp)


def test_outage_ticks_do_not_fake_redemption():
    t0 = NOW - timedelta(hours=3)
    rows = [
        _avail(t0),
        rc.error_row(_ts(t0 + timedelta(minutes=30)), "codex", "codexbar timed out"),
        rc.unavailable_row(_ts(t0 + timedelta(hours=1)), "codex", "offline"),
    ]
    states = rc.credit_states(rows, now=NOW)
    assert states[0]["status"] == "available"
    latest = rc.latest_probe(rows)["codex"]
    assert latest["status"] == "unavailable"


# ---------------------------------------------------------------- adapters


CODEXBAR_PAYLOAD = [
    {
        "source": "oauth",
        "provider": "codex",
        "usage": {
            "loginMethod": "pro",
            "secondary": {"usedPercent": 54, "windowMinutes": 10080, "resetsAt": "2026-09-07T02:29:10Z"},
            "codexResetCredits": {
                "credits": [
                    {
                        "id": "codex-reset-credit-v1-abc",
                        "title": "Full reset",
                        "reset_type": "codex_rate_limits",
                        "status": "available",
                        "granted_at": "2026-08-22T00:24:05Z",
                        "expires_at": "2026-09-21T00:24:05Z",
                    }
                ],
                "availableCount": 1,
            },
        },
    }
]


def test_codex_parses_codexbar_reset_credits():
    rows = codex.snapshot("2026-09-04T00:00:00+00:00", codexbar_json=json.dumps(CODEXBAR_PAYLOAD))
    quota = [r for r in rows if not rc.is_reset_credit_row(r)]
    credits = [r for r in rows if rc.is_reset_credit_row(r)]
    assert quota and quota[0]["window"] == "week"
    assert len(credits) == 1
    assert credits[0]["credit_id"] == "codex-reset-credit-v1-abc"
    assert credits[0]["expires_at"] == "2026-09-21T00:24:05+00:00"
    assert credits[0]["status"] == "available"


def test_codex_no_credits_is_none_not_unavailable():
    payload = json.loads(json.dumps(CODEXBAR_PAYLOAD))
    payload[0]["usage"]["codexResetCredits"]["credits"] = []
    rows = codex.snapshot("2026-09-04T00:00:00+00:00", codexbar_json=json.dumps(payload))
    credits = [r for r in rows if rc.is_reset_credit_row(r)]
    assert credits[0]["status"] == "none"


# Live grok.com GetRemainingResets body captured 04 Sep 2026 (one token).
GROK_BODY = bytes.fromhex(
    "00000000235221520d726573746f6b5f76705944716fa20106089c80f3d306f20106089cbd96d506"
    "800000000f677270632d7374617475733a300d0a"
)


def test_grok_grpc_web_decode():
    tokens, status = grok.parse_remaining_resets(GROK_BODY)
    assert status == "0"
    assert len(tokens) == 1
    assert tokens[0]["id"] == "restok_vpYDqo"
    assert tokens[0]["granted_at"] == "2026-08-12T18:49:00+00:00"
    assert tokens[0]["expires_at"] == "2026-09-12T18:49:00+00:00"


def test_grok_empty_response_means_none():
    tokens, status = grok.parse_remaining_resets(b"\x00\x00\x00\x00\x00" + b"\x80\x00\x00\x00\x0fgrpc-status:0\r\n")
    assert tokens == [] and status == "0"


def test_claude_known_opus_reset_is_reemitted_until_it_expires():
    rows = claude_adapter._reset_credit_rows("2026-09-24T12:00:00+00:00", {"limits": []})
    assert len(rows) == 1
    assert rows[0]["status"] == "available"
    assert rows[0]["credit_id"] == "claude-opus-5-5-free-reset-2026-10-22"
    assert rows[0]["title"] == "Reset for free · Opus 5.5"
    assert rows[0]["expires_at"].startswith("2026-10-22")


def test_claude_marks_reset_credit_unavailable_after_known_grant():
    rows = claude_adapter._reset_credit_rows("2026-10-23T00:00:00+00:00", {"limits": []})
    assert rows[0]["status"] == "unavailable"
    assert "oauth/usage does not list" in rows[0]["reason"]


def test_claude_api_reset_field_is_not_merged_with_the_banner_grant():
    rows = claude_adapter._reset_credit_rows(
        "2026-09-24T12:00:00+00:00", {"reset_credits": [{"id": "from-api"}]}
    )
    assert len(rows) == 1
    assert rows[0]["status"] == "error"


# ---------------------------------------------------------------- collector + storage


def test_collector_splits_reset_rows_and_stores_them(tmp_path: Path):
    def fake(ts: str) -> list[dict]:
        return [
            {"provider": "fake", "window": "week", "used_percent": 10.0, "status": "ok"},
            rc.credit_row(ts, "fake", credit_id="x1", expires_at="2026-10-01T00:00:00+00:00"),
        ]

    quota, credits, boosts = sample_all_split("2026-09-04T00:00:00+00:00", adapters={"fake": fake})
    assert len(quota) == 1 and len(credits) == 1 and boosts == []
    db = tmp_path / "q.sqlite3"
    append_reset_credits(db, credits)
    assert schema_version(db) == SCHEMA_VERSION
    stored = load_reset_credits(db)
    assert stored[0]["credit_id"] == "x1"
    assert row_counts(db)["reset_credits"] == 1


def test_jsonl_fallback_uses_sibling_file(tmp_path: Path):
    samples = tmp_path / "samples.jsonl"
    samples.write_text("")
    append_reset_credits(samples, [rc.none_row("2026-09-04T00:00:00+00:00", "codex")])
    assert (tmp_path / "samples.reset-credits.jsonl").is_file()
    assert load_reset_credits(samples)[0]["status"] == "none"


def test_cli_json_exposes_reset_credits(tmp_path: Path):
    from ai_quotas.storage import append_samples

    # The subprocess uses wall time; a fixed fixture eventually expires.
    now = datetime.now(timezone.utc)
    db = tmp_path / "q.sqlite3"
    ts = _ts(now - timedelta(minutes=5))
    append_samples(
        db,
        [
            {"ts": ts, "provider": "codex", "window": "week", "used_percent": 40.0,
             "resets_at": _ts(now + timedelta(days=3)), "status": "ok", "reason": None},
            {"ts": ts, "provider": "codex", "window": "5h", "used_percent": 10.0,
             "resets_at": _ts(now + timedelta(hours=2)), "status": "ok", "reason": None},
        ],
    )
    append_reset_credits(db, [rc.credit_row(ts, "codex", credit_id="c1", expires_at=_ts(now + timedelta(days=5)))])
    env = {**os.environ, "AI_QUOTAS_DATABASE": str(db)}
    proc = subprocess.run(
        [sys.executable, "-m", "ai_quotas", "--json", "--full", "--no-refresh"],
        capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["reset_credits"]["codex"]["available"] == 1
    week = next(r for r in data["rows"] if r["window"] == "week")
    five = next(r for r in data["rows"] if r["window"] == "5h")
    assert week["remaining_percent"] == 60.0
    assert week["reset_credits_available"] == 1
    assert week["remaining_percent_total"] == 160.0
    assert five["reset_credits_available"] is None


def test_grok_reset_probe_request_is_defined(monkeypatch):
    """The 29 Sep cleanup dropped RESETS_URL: every probe became an error row."""
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return GROK_BODY

    def fake_urlopen(req, timeout=0):
        seen["url"], seen["data"] = req.full_url, req.data
        return Resp()

    monkeypatch.setattr(grok.urllib.request, "urlopen", fake_urlopen)
    rows = grok._reset_credit_rows("2026-09-04T00:00:00+00:00", "token")
    assert seen["url"].endswith("/GetRemainingResets")
    assert seen["data"] == b"\x00" * 5
    assert rows[0]["status"] == "available"


# ---------------------------------------------------------------- banner grants


def _banner(dt: datetime, account: str | None = "main") -> dict:
    row = rc.credit_row(_ts(dt), "claude", credit_id="banner-1", title="Reset for free",
                        expires_at=_ts(NOW + timedelta(days=30)),
                        reason="client banner; not in oauth/usage")
    return {**row, "assumed": True, "account": account}


def _week(dt: datetime, used: float, deadline: datetime, account: str = "main") -> dict:
    return {"ts": _ts(dt), "provider": "claude", "window": "week", "status": "ok",
            "used_percent": used, "resets_at": _ts(deadline), "account": account}


def test_banner_grant_retires_after_unscheduled_refill():
    """Petr, 19 Oct 2026: "The reset on main account was already used, why does
    the ai-quotas still showing it?" A banner grant never leaves the API, so a
    week that refills to 0 days before its deadline is the redemption."""
    deadline = NOW + timedelta(days=4)
    quota = [_week(NOW - timedelta(hours=2), 97, deadline),
             _week(NOW - timedelta(hours=1), 0, deadline + timedelta(days=3)),
             _week(NOW + timedelta(hours=1), 2, deadline + timedelta(days=3))]
    credits = [_banner(NOW - timedelta(hours=3)), _banner(NOW + timedelta(hours=2))]
    rows = rc.retire_redeemed(credits, quota)
    assert rows[0]["status"] == "available"
    assert rows[1]["status"] == "none" and "redeemed" in rows[1]["reason"]
    states = rc.credit_states(rows, now=NOW + rc.DISAPPEAR_GRACE + timedelta(hours=3))
    assert [s["status"] for s in states] == ["consumed"]


def test_banner_grant_survives_scheduled_reset_and_other_account_refill():
    deadline = NOW - timedelta(hours=1)
    quota = [_week(NOW - timedelta(hours=2), 80, deadline),
             _week(NOW, 0, deadline + timedelta(days=7)),
             _week(NOW - timedelta(hours=2), 90, NOW + timedelta(days=4), account="other"),
             _week(NOW, 0, NOW + timedelta(days=7), account="other")]
    credits = [_banner(NOW - timedelta(hours=3)), _banner(NOW + timedelta(hours=2))]
    rows = rc.retire_redeemed(credits, quota)
    assert [r["status"] for r in rows] == ["available", "available"]
