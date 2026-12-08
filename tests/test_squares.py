"""Offline tests for the filled-squares quota visualization (data, terminal, web)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ai_quotas import cli
from ai_quotas.plots.dash import write_live_page
from ai_quotas.squares import build_squares
from ai_quotas.squares_term import render_squares_terminal, render_web_frame
from ai_quotas.squares_web import make_squares_server, write_squares_static


def _fixture_rows(now: datetime) -> list[dict]:
    ts = (now - timedelta(minutes=5)).isoformat()
    reset = (now + timedelta(days=3, hours=4)).isoformat()
    return [
        {
            "ts": ts,
            "provider": "claude",
            "account": "petr.b.lavrov@gmail.com",
            "window": "week",
            "status": "ok",
            "used_percent": 46.0,
            "resets_at": reset,
            "plan": "max_20x",
        },
        {
            "ts": ts,
            "provider": "claude",
            "account": "petr.b.lavrov@gmail.com",
            "window": "week_fable",
            "status": "ok",
            "used_percent": 36.0,
            "resets_at": reset,
            "plan": "max_20x",
        },
        {
            "ts": ts,
            "provider": "codex",
            "account": "petr.b.lavrov@gmail.com",
            "window": "week",
            "status": "ok",
            "used_percent": 52.0,
            "resets_at": reset,
            "plan": "promax",
        },
        {
            "ts": ts,
            "provider": "grok",
            "account": "petr.b.lavrov@gmail.com",
            "window": "week",
            "status": "ok",
            "used_percent": 20.0,
            "resets_at": reset,
        },
    ]


def test_claude_splits_into_opus_and_fable_halves(monkeypatch):
    monkeypatch.setattr("ai_quotas.squares.pick_never_map", lambda: {})
    monkeypatch.setattr("ai_quotas.squares.is_cancelled", lambda *_a: False)
    monkeypatch.setattr("ai_quotas.squares.labels", lambda: {"petr.b.lavrov@gmail.com": "main"})

    now = datetime(2026, 12, 5, 14, 0, tzinfo=UTC)
    squares = build_squares(_fixture_rows(now), [], now=now)
    by_prov = {sq.provider: sq for sq in squares}

    claude = by_prov["claude"]
    assert len(claude.segments) == 2
    assert claude.segments[0].name == "Opus"
    assert claude.segments[0].left == 54.0
    assert claude.segments[1].name == "Fable"
    assert claude.segments[1].left == 64.0

    codex = by_prov["codex"]
    assert len(codex.segments) == 1
    assert codex.segments[0].left == 48.0


def test_terminal_renders_split_square_and_web_frame(monkeypatch):
    monkeypatch.setattr("ai_quotas.squares.pick_never_map", lambda: {})
    monkeypatch.setattr("ai_quotas.squares.is_cancelled", lambda *_a: False)
    monkeypatch.setattr("ai_quotas.squares.labels", lambda: {"petr.b.lavrov@gmail.com": "main"})

    now = datetime(2026, 12, 5, 14, 0, tzinfo=UTC)
    squares = build_squares(_fixture_rows(now), [], now=now)
    out = render_squares_terminal(squares, color=False, width=100)
    assert "Claude · main" in out
    assert "O 54%" in out
    assert "F 64%" in out
    assert "48% left" in out
    assert "80% left" in out

    frame = render_web_frame(command="ai-quotas squares --web", url="http://127.0.0.1:8877", color=False)
    assert "ai-quotas squares --web" in frame
    assert "http://127.0.0.1:8877" in frame
    assert "╔" in frame and "╚" in frame


def test_squares_web_server_serves_html_and_api(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("ai_quotas.squares.pick_never_map", lambda: {})
    monkeypatch.setattr("ai_quotas.squares.is_cancelled", lambda *_a: False)
    monkeypatch.setattr("ai_quotas.squares.labels", lambda: {"petr.b.lavrov@gmail.com": "main"})

    now = datetime.now(UTC)
    jsonl = tmp_path / "samples.jsonl"
    jsonl.write_text("\n".join(json.dumps(r) for r in _fixture_rows(now)) + "\n", encoding="utf-8")

    srv = make_squares_server(jsonl, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2.0) as resp:
            assert resp.status == 200
            html_text = resp.read().decode("utf-8")
            assert "AI Quotas" in html_text
            assert "/api/squares" in html_text

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/squares", timeout=2.0) as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["kind"] == "ai-quotas-squares"
            claude = next(s for s in payload["squares"] if s["provider"] == "claude")
            assert [seg["name"] for seg in claude["segments"]] == ["Opus", "Fable"]
            assert [seg["left"] for seg in claude["segments"]] == [54.0, 64.0]
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2.0)


def test_cli_squares_json(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setattr("ai_quotas.squares.pick_never_map", lambda: {})
    monkeypatch.setattr("ai_quotas.squares.is_cancelled", lambda *_a: False)
    monkeypatch.setattr("ai_quotas.squares.labels", lambda: {"petr.b.lavrov@gmail.com": "main"})

    now = datetime.now(UTC)
    jsonl = tmp_path / "samples.jsonl"
    jsonl.write_text("\n".join(json.dumps(r) for r in _fixture_rows(now)) + "\n", encoding="utf-8")

    rc = cli.main(["--samples", str(jsonl), "squares", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "ai-quotas-squares"
    assert len(data["squares"]) == 3


def test_squares_refresh_marks_failed_accounts_with_warning(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("ai_quotas.squares.pick_never_map", lambda: {})
    monkeypatch.setattr("ai_quotas.squares.is_cancelled", lambda *_a: False)
    monkeypatch.setattr("ai_quotas.squares.labels", lambda: {"petr.b.lavrov@gmail.com": "main"})

    now = datetime.now(UTC)
    jsonl = tmp_path / "samples.jsonl"
    jsonl.write_text("\n".join(json.dumps(r) for r in _fixture_rows(now)) + "\n", encoding="utf-8")

    def fake_probe(provider: str):
        ts = datetime.now(UTC).isoformat()
        reset = (datetime.now(UTC) + timedelta(days=3)).isoformat()
        if provider == "claude":
            return (
                [
                    {"ts": ts, "provider": "claude", "account": "petr.b.lavrov@gmail.com",
                     "window": "week", "status": "ok", "used_percent": 40.0, "resets_at": reset},
                    {"ts": ts, "provider": "claude", "account": "petr.b.lavrov@gmail.com",
                     "window": "week_fable", "status": "ok", "used_percent": 30.0, "resets_at": reset},
                ],
                [],
                [],
            )
        if provider == "codex":
            return (
                [{"ts": ts, "provider": "codex", "account": "petr.b.lavrov@gmail.com",
                  "window": "unknown", "status": "error", "reason": "HTTP 429 rate limited"}],
                [],
                [],
            )
        if provider == "grok":
            raise RuntimeError("auth expired")
        return ([], [], [])

    srv = make_squares_server(jsonl, port=0, probe_fn=fake_probe)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    t.start()
    try:
        # Unauthenticated POST rejected
        bad_req = urllib.request.Request(f"http://127.0.0.1:{port}/api/squares/refresh", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad_req, timeout=2.0)
        assert exc.value.code == 403

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/squares", timeout=2.0) as r:
            initial = json.loads(r.read().decode("utf-8"))
        token = initial["refresh_token"]
        assert initial["can_refresh"] is True

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/squares/refresh",
            method="POST",
            headers={"X-Quota-Token": token},
        )
        with urllib.request.urlopen(req, timeout=4.0) as r:
            refreshed = json.loads(r.read().decode("utf-8"))

        by_prov = {sq["provider"]: sq for sq in refreshed["squares"]}
        assert by_prov["claude"]["recheck_warning"] is None
        assert by_prov["claude"]["segments"][0]["left"] == 60.0
        assert "429" in (by_prov["codex"]["recheck_warning"] or "")
        assert "auth expired" in (by_prov["grok"]["recheck_warning"] or "")
        assert refreshed["recheck_failed"] == 2

        # Sticky warnings remain visible on subsequent GET /api/squares
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/squares", timeout=2.0) as r:
            after = json.loads(r.read().decode("utf-8"))
        after_by_prov = {sq["provider"]: sq for sq in after["squares"]}
        assert after_by_prov["claude"]["recheck_warning"] is None
        assert "429" in (after_by_prov["codex"]["recheck_warning"] or "")
        assert "auth expired" in (after_by_prov["grok"]["recheck_warning"] or "")
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2.0)


def test_mobile_default_view_and_static_bundle(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("ai_quotas.squares.pick_never_map", lambda: {})
    monkeypatch.setattr("ai_quotas.squares.is_cancelled", lambda *_a: False)
    monkeypatch.setattr("ai_quotas.squares.labels", lambda: {"petr.b.lavrov@gmail.com": "main"})

    now = datetime.now(UTC)
    jsonl = tmp_path / "samples.jsonl"
    jsonl.write_text("\n".join(json.dumps(r) for r in _fixture_rows(now)) + "\n", encoding="utf-8")

    out = tmp_path / "plots"
    live_path = write_live_page(out, interval=30)
    live_html = live_path.read_text(encoding="utf-8")
    assert 'dataset.view === "phone"' in live_html
    assert '"squares/index.html"' in live_html

    sq_html = write_squares_static(out, jsonl)
    html_text = sq_html.read_text(encoding="utf-8")
    assert "function quotaApplyView" in html_text
    assert "__VIEW_MODE_JS__" not in html_text
    assert "data-view-toggle" in html_text
    assert "warn-above" in html_text

    data_json = json.loads((out / "squares" / "data.json").read_text(encoding="utf-8"))
    assert data_json["kind"] == "ai-quotas-squares"
    assert len(data_json["squares"]) == 3
    assert "document.hidden" in html_text
    all_json = json.loads((out / "squares" / "data-all.json").read_text(encoding="utf-8"))
    assert all_json["kind"] == "ai-quotas-squares"
    assert len(all_json["squares"]) >= len(data_json["squares"])
