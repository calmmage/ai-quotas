"""Session spend harvest — grok/claude/codex parsers, incremental, summarize."""

from __future__ import annotations

import json
from pathlib import Path

from ai_quotas.spend import (
    GROK_TICKS_PER_USD,
    harvest,
    load_spend,
    parse_claude_transcript,
    parse_codex_rollout,
    parse_grok_updates,
    session_rollups,
    summarize,
    turn_key,
)


def _write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_grok_turn_completed_cost(tmp_path: Path):
    updates = tmp_path / "sess-a" / "updates.jsonl"
    ticks = 1_456_000_000  # 0.1456 USD at GROK_TICKS_PER_USD
    _write(
        updates,
        [
            {
                "timestamp": 1786819170,
                "params": {
                    "sessionId": "sess-a",
                    "update": {
                        "sessionUpdate": "agent_message",
                        "text": "ignore me",
                    },
                },
            },
            {
                "timestamp": 1786819170,
                "params": {
                    "sessionId": "sess-a",
                    "update": {
                        "sessionUpdate": "turn_completed",
                        "prompt_id": "p1",
                        "usage": {
                            "inputTokens": 1263971,
                            "cachedReadTokens": 1145344,
                            "outputTokens": 7790,
                            "reasoningTokens": 5766,
                            "totalTokens": 1271761,
                            "modelCalls": 15,
                            "apiDurationMs": 137000,
                            "costUsdTicks": ticks,
                            "modelUsage": {"grok-4.6-build": {}},
                        },
                    },
                },
            },
        ],
    )
    rows = parse_grok_updates(updates, "sess-a")
    assert len(rows) == 1
    r = rows[0]
    assert r["provider"] == "grok"
    assert r["session_id"] == "sess-a"
    assert r["turn_id"] == "p1"
    assert r["input_tokens"] == 1263971
    assert r["cached_tokens"] == 1145344
    assert r["output_tokens"] == 7790
    assert r["reasoning_tokens"] == 5766
    assert r["model_calls"] == 15
    assert r["cost_usd"] is not None
    assert abs(r["cost_usd"] - 0.1456) < 1e-9
    assert r["model"] == "grok-4.6-build"


def test_claude_dedupes_same_message_id(tmp_path: Path):
    transcript = tmp_path / "abc.jsonl"
    usage = {
        "input_tokens": 10,
        "cache_read_input_tokens": 100,
        "output_tokens": 20,
        "costUSD": 0,
    }
    _write(
        transcript,
        [
            {
                "timestamp": "2026-08-16T12:00:00Z",
                "message": {"id": "msg_1", "model": "claude-opus", "usage": usage},
            },
            {
                "timestamp": "2026-08-16T12:00:01Z",
                "message": {"id": "msg_1", "model": "claude-opus", "usage": usage},
            },
            {
                "timestamp": "2026-08-16T12:01:00Z",
                "message": {
                    "id": "msg_2",
                    "model": "claude-opus",
                    "usage": {
                        "input_tokens": 5,
                        "cache_read_input_tokens": 0,
                        "output_tokens": 7,
                    },
                },
            },
        ],
    )
    rows = parse_claude_transcript(transcript, "abc")
    assert {r["turn_id"] for r in rows} == {"msg_1", "msg_2"}
    msg1 = next(r for r in rows if r["turn_id"] == "msg_1")
    assert msg1["cached_tokens"] == 100
    assert msg1["total_tokens"] == 130
    assert msg1["cost_usd"] is None  # 0 on subscription → unknown


def test_codex_last_token_usage(tmp_path: Path):
    rollout = (
        tmp_path
        / "rollout-2026-08-13T10-34-02-019ffa0a-d9b8-7163-aa6d-c9238dd86b91.jsonl"
    )
    _write(
        rollout,
        [
            {
                "timestamp": "2026-08-13T07:34:10.686Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 67821,
                            "cached_input_tokens": 9728,
                            "output_tokens": 334,
                            "reasoning_output_tokens": 200,
                            "total_tokens": 68155,
                        },
                        "last_token_usage": {
                            "input_tokens": 20727,
                            "cached_input_tokens": 4864,
                            "output_tokens": 112,
                            "reasoning_output_tokens": 49,
                            "total_tokens": 20839,
                        },
                    },
                },
            }
        ],
    )
    rows = parse_codex_rollout(rollout, "ignored")
    assert len(rows) == 1
    assert rows[0]["input_tokens"] == 20727
    assert rows[0]["reasoning_tokens"] == 49
    assert rows[0]["cost_usd"] is None


def test_harvest_incremental(tmp_path: Path):
    grok = tmp_path / "grok" / "sess-a" / "updates.jsonl"
    _write(
        grok,
        [
            {
                "timestamp": 1786819170,
                "params": {
                    "sessionId": "sess-a",
                    "update": {
                        "sessionUpdate": "turn_completed",
                        "prompt_id": "p1",
                        "usage": {
                            "inputTokens": 10,
                            "outputTokens": 2,
                            "totalTokens": 12,
                            "cachedReadTokens": 0,
                            "reasoningTokens": 0,
                            "modelCalls": 1,
                            "apiDurationMs": 10,
                            "costUsdTicks": 100000000,
                        },
                    },
                },
            }
        ],
    )
    dest = tmp_path / "data" / "spend.jsonl"
    first = harvest(
        dest=dest,
        grok_root=tmp_path / "grok",
        claude_root=tmp_path / "claude-empty",
        codex_root=tmp_path / "codex-empty",
    )
    assert first["new"] == 1
    second = harvest(
        dest=dest,
        grok_root=tmp_path / "grok",
        claude_root=tmp_path / "claude-empty",
        codex_root=tmp_path / "codex-empty",
    )
    assert second["new"] == 0
    assert second["skipped_unchanged"] >= 1
    rows = load_spend(dest)
    assert len(rows) == 1
    assert turn_key(rows[0]).startswith("grok")


def test_summarize_windows():
    rows = [
        {
            "kind": "turn",
            "provider": "grok",
            "session_id": "s1",
            "turn_id": "a",
            "ts": "2026-08-17T10:00:00+00:00",
            "input_tokens": 100,
            "cached_tokens": 80,
            "output_tokens": 10,
            "reasoning_tokens": 5,
            "total_tokens": 110,
            "model_calls": 2,
            "cost_usd": 0.1,
        },
        {
            "kind": "turn",
            "provider": "claude",
            "session_id": "s2",
            "turn_id": "b",
            "ts": "2026-08-01T10:00:00+00:00",
            "input_tokens": 50,
            "cached_tokens": 0,
            "output_tokens": 5,
            "reasoning_tokens": None,
            "total_tokens": 55,
            "model_calls": 1,
            "cost_usd": None,
        },
    ]
    from datetime import datetime, timezone

    now = datetime(2026, 8, 17, 12, 0, tzinfo=timezone.utc)
    summary = summarize(rows, now=now)
    w24 = {r["provider"]: r for r in summary["windows"]["24h"]}
    assert "grok" in w24
    assert "claude" not in w24
    assert w24["grok"]["cost_usd"] == 0.1
    wall = {r["provider"]: r for r in summary["windows"]["all"]}
    assert wall["claude"]["cost_usd"] is None
    sessions = session_rollups(rows)
    assert len(sessions) == 2


def test_parse_claude_cache_creation_and_codex_uncached_and_agy(tmp_path: Path):
    from ai_quotas.spend_profiles import parse_agy_transcript

    claude_log = tmp_path / "c.jsonl"
    _write(
        claude_log,
        [
            {
                "type": "assistant",
                "timestamp": "2026-10-01T10:00:00Z",
                "message": {
                    "id": "m1",
                    "model": "claude-opus-4-6",
                    "usage": {
                        "input_tokens": 1000,
                        "cache_creation_input_tokens": 5000,
                        "cache_read_input_tokens": 20000,
                        "output_tokens": 500,
                    },
                },
            }
        ],
    )
    c_rows = parse_claude_transcript(claude_log, "s-c", account="alice@example.com")
    assert len(c_rows) == 1
    assert c_rows[0]["account"] == "alice@example.com"
    assert c_rows[0]["uncached_input_tokens"] == 1000
    assert c_rows[0]["cache_write_tokens"] == 5000
    assert c_rows[0]["cached_tokens"] == 20000
    assert c_rows[0]["api_equiv_usd"] > 0
    assert c_rows[0]["flagship_equiv_tokens"] > 0

    codex_log = tmp_path / "x.jsonl"
    _write(
        codex_log,
        [
            {"type": "turn_context", "payload": {"model": "gpt-5.4"}},
            {
                "timestamp": "2026-10-01T11:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"total_tokens": 1500},
                        "last_token_usage": {
                            "input_tokens": 1000,
                            "cached_input_tokens": 800,
                            "output_tokens": 500,
                            "total_tokens": 1500,
                        },
                    },
                },
            },
        ],
    )
    x_rows = parse_codex_rollout(codex_log, "s-x", account="alice@example.com")
    assert len(x_rows) == 1
    assert x_rows[0]["model"] == "gpt-5.4"
    assert x_rows[0]["uncached_input_tokens"] == 200
    assert x_rows[0]["cached_tokens"] == 800

    agy_log = tmp_path / "transcript.jsonl"
    _write(
        agy_log,
        [
            {
                "step_index": 1,
                "created_at": "2026-10-01T12:00:00Z",
                "model": "gemini-2.5-pro",
                "input_tokens": 4000,
                "cache_read_tokens": 6000,
                "output_tokens": 300,
            },
            {
                "step_index": 2,
                "created_at": "2026-10-01T12:01:00Z",
                "model": "claude-opus-5-5-high",
                "input_tokens": 5000,
                "cache_read_tokens": 1000,
                "output_tokens": 200,
            },
            {
                "step_index": 3,
                "created_at": "2026-10-01T12:02:00Z",
                "model": "gpt-oss-120b-medium",
                "input_tokens": 3000,
                "cache_read_tokens": 500,
                "output_tokens": 100,
            },
        ],
    )
    a_rows = parse_agy_transcript(agy_log, "conv-1", account="alice@example.com")
    assert len(a_rows) == 1
    assert a_rows[0]["model"] == "gemini-2.5-pro"
    assert a_rows[0]["provider"] == "agy"
    assert a_rows[0]["account"] == "alice@example.com"
    assert a_rows[0]["uncached_input_tokens"] == 4000
    assert a_rows[0]["cached_tokens"] == 6000
    assert a_rows[0]["api_equiv_usd"] > 0


def test_partial_reharvest_resumes_skipping_pv2_files(tmp_path: Path, monkeypatch) -> None:
    from ai_quotas import spend, storage

    db = tmp_path / "quotas.sqlite3"
    g_root = tmp_path / "grok"
    for idx in (1, 2):
        _write(
            g_root / f"s{idx}" / "updates.jsonl",
            [
                {
                    "timestamp": f"2026-10-0{idx}T12:00:00Z",
                    "params": {
                        "sessionId": f"s{idx}",
                        "update": {
                            "sessionUpdate": "turn_completed",
                            "prompt_id": f"p{idx}",
                            "usage": {
                                "inputTokens": 1000,
                                "cachedReadTokens": 800,
                                "outputTokens": 100,
                                "totalTokens": 1100,
                            },
                        },
                    },
                }
            ],
        )

    # Simulate timeout right after scanning the first file.
    calls = {"n": 0}
    real_monotonic = spend.time.monotonic

    def fake_monotonic():
        calls["n"] += 1
        return 0.0 if calls["n"] <= 2 else 10.0

    monkeypatch.setattr(spend.time, "monotonic", fake_monotonic)
    r1 = spend.harvest(dest=db, grok_root=g_root, max_seconds=1.0, providers=("grok",))
    assert r1["timed_out"] is True
    assert r1["scanned_files"] == 1

    # Second pass without timeout must skip the already-pv2 file and scan only the 2nd.
    monkeypatch.setattr(spend.time, "monotonic", real_monotonic)
    r2 = spend.harvest(dest=db, grok_root=g_root, providers=("grok",))
    assert r2["timed_out"] is False
    assert r2["skipped_unchanged"] == 1
    assert r2["scanned_files"] == 1
    assert storage.load_harvest_cursor(db)["parser_version"] == spend.HARVEST_PARSER_VERSION
