"""Stale morning panels refresh the live dashboard without wiping 00_INDEX.html."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ai_quotas import morning


def test_stale_panels_refresh_only_the_live_database(tmp_path, monkeypatch):
    calls: list[dict] = []
    live = tmp_path / "live.sqlite3"
    live.write_bytes(b"not-empty")
    monkeypatch.setattr(morning, "samples_path", lambda: live)
    monkeypatch.setattr(morning, "load_panels", lambda *_a, **_k: None)

    def fake_generate(**kwargs):
        calls.append(kwargs)

    import ai_quotas.paths as paths
    import ai_quotas.plots.generate as generate

    monkeypatch.setattr(generate, "generate_plots", fake_generate)
    monkeypatch.setattr(paths, "plots_dir", lambda: tmp_path / "plots")
    moment = datetime(2026, 12, 8, tzinfo=UTC)

    morning._refresh_panels_if_stale(path=tmp_path / "other.sqlite3", panels_file=None, moment=moment)
    morning._refresh_panels_if_stale(path=live, panels_file=tmp_path / "given.json", moment=moment)
    assert calls == []

    morning._refresh_panels_if_stale(path=live, panels_file=None, moment=moment)
    assert len(calls) == 1
    assert calls[0]["engines"] == ()
    assert calls[0]["write_index_page"] is False
    assert calls[0]["samples"] == live
    assert calls[0]["out_dir"] == tmp_path / "plots"


def test_fresh_panels_are_not_regenerated(tmp_path, monkeypatch):
    live = tmp_path / "live.sqlite3"
    live.write_bytes(b"x")
    monkeypatch.setattr(morning, "samples_path", lambda: live)
    monkeypatch.setattr(morning, "load_panels", lambda *_a, **_k: {"panels": [1]})
    moment = datetime(2026, 12, 8, tzinfo=UTC)
    assert morning._refresh_panels_if_stale(path=live, panels_file=None, moment=moment) == {"panels": [1]}


def test_panels_only_generate_keeps_the_index(tmp_path):
    pytest.importorskip("pandas")
    from ai_quotas.plots.generate import generate_plots

    fixture = Path(__file__).resolve().parent / "fixtures" / "multi.jsonl"
    out = tmp_path / "plots"
    out.mkdir()
    index = out / "00_INDEX.html"
    index.write_text("<table>keep</table>", encoding="utf-8")
    generate_plots(samples=fixture, out_dir=out, engines=(), write_index_page=False)
    assert index.read_text(encoding="utf-8") == "<table>keep</table>"
    assert (out / "panels.json").is_file()
    wiped = tmp_path / "wiped"
    generate_plots(samples=fixture, out_dir=wiped, engines=(), write_index_page=True)
    text = (wiped / "00_INDEX.html").read_text(encoding="utf-8")
    assert "<table>keep</table>" not in text
    assert "variant" in text
