"""Offline tests for grouped help, TUI previews, Textual layout/keys, and CLI routing."""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text
from textual.containers import Container
from textual.widgets import Input, OptionList, Static

from ai_quotas import cli, config, paths, storage
from ai_quotas.help_catalog import (
    build_catalog,
    find_item,
    format_grouped_help,
    has_private_review,
)
from ai_quotas.help_preview_ops import capture_stdout
from ai_quotas.help_previews import PreviewResult, render_preview
from ai_quotas.tui import ExitAction, QuotasTuiApp, is_wide_terminal


def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "ai-quotas.sqlite3"
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[account_labels]\n"main@example.test" = "main"\n"shared@example.test" = "shared"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(data_dir))
    monkeypatch.setenv(paths.ENV_DATABASE, str(db_path))
    monkeypatch.setenv(paths.ENV_AGENTIC_STEP_JOBS, str(tmp_path / "missing_jobs.jsonl"))
    monkeypatch.setenv(config.ENV_CONFIG, str(cfg_path))
    monkeypatch.setenv("AI_QUOTAS_MONITOR_URL", "https://example.test/quotas/")
    return db_path


def _seed_store(db_path: Path) -> Path:
    now = datetime.now(UTC)
    storage.ensure_database(db_path)
    rows: list[dict[str, Any]] = []
    for hour in (6, 2, 0):
        ts = (now - timedelta(hours=hour)).isoformat()
        rows.extend([
            {
                "provider": "claude",
                "account": "main@example.test",
                "window": "week",
                "status": "ok",
                "used_percent": 40.0 - hour,
                "resets_at": (now + timedelta(days=3)).isoformat(),
                "plan": "max+default_claude_max_20x",
                "ts": ts,
            },
            {
                "provider": "claude",
                "account": "shared@example.test",
                "window": "week",
                "status": "ok",
                "used_percent": 5.0,
                "resets_at": (now + timedelta(hours=24)).isoformat(),
                "plan": "max+default_claude_max_20x",
                "ts": ts,
            },
            {
                "provider": "codex",
                "account": "main@example.test",
                "window": "week",
                "status": "ok",
                "used_percent": 25.0,
                "resets_at": (now + timedelta(days=4)).isoformat(),
                "plan": "pro",
                "ts": ts,
            },
            {
                "provider": "grok",
                "account": "main@example.test",
                "window": "week",
                "status": "ok",
                "used_percent": 10.0,
                "resets_at": (now + timedelta(hours=12)).isoformat(),
                "ts": ts,
            },
        ])
    storage.append_samples(db_path, rows)
    storage.append_reset_credits(
        db_path,
        [
            {
                "kind": "reset_credit",
                "provider": "codex",
                "account": "main@example.test",
                "credit_id": "c1",
                "status": "available",
                "granted_at": (now - timedelta(days=5)).isoformat(),
                "expires_at": (now + timedelta(days=5)).isoformat(),
                "ts": now.isoformat(),
            }
        ],
    )
    return db_path


def test_catalog_swimlanes_and_sizes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _isolated_env(monkeypatch, tmp_path)
    for include_weekly in (False, True):
        if include_weekly:
            (Path(tmp_path / "data") / "private-review.json").write_text('{"date": "2026-12-01"}', encoding="utf-8")
        catalog = build_catalog()
        assert len(catalog) == 6
        for lane in catalog:
            assert " " not in lane.title
            assert 3 <= len(lane.items) <= 5
        assert [it.id for it in catalog[0].items[:3]] == ["table", "advice", "morning"]
        assert catalog[0].items[-1].id == "dashboard"
        assert catalog[-1].id == "plumbing"
        assert catalog[-1].collapsed_by_default is True
        assert (find_item("weekly-review", catalog) is not None) is include_weekly


def test_dynamic_weekly_review_toggle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _isolated_env(monkeypatch, tmp_path)
    assert has_private_review() is False
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[telegram]\nprivate_review_command = "echo ok"\n', encoding="utf-8")
    assert has_private_review() is True


def test_grouped_static_help_and_subcommand_help(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    ap = cli.build_parser()
    text = format_grouped_help(ap, color=False)
    for hdr in ("── Digests ──", "── Details ──", "── Agents ──", "── Actions ──", "── Accounts ──", "── Plumbing ──"):
        assert hdr in text
    assert "dash" in text
    assert "ai-quotas dash --open" in text

    monkeypatch.setattr(cli, "_tui_available", lambda: False)
    assert cli.main(["--help"]) == 0
    out_help = capsys.readouterr().out
    assert "── Digests ──" in out_help
    assert cli.main(["help", "--plain"]) == 0
    assert "── Agents ──" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc:
        cli.main(["dash", "--help"])
    assert exc.value.code == 0
    dash_help = capsys.readouterr().out
    assert "--port" in dash_help and "--interval" in dash_help

    with pytest.raises(SystemExit) as exc2:
        cli.main(["pick", "--help"])
    assert exc2.value.code == 0
    assert "prefer" in capsys.readouterr().out.lower()


def test_cli_tty_routing_and_bypass_flags(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = _seed_store(_isolated_env(monkeypatch, tmp_path))
    calls: list[str] = []
    monkeypatch.setattr("ai_quotas.tui.run_tui", lambda *, path, initial_id="table", parser=None: calls.append(initial_id) or 0)
    monkeypatch.setattr(cli, "_tui_available", lambda: True)

    assert cli.main(["--database", str(db)]) == 0
    assert cli.main(["--database", str(db), "--help"]) == 0
    assert cli.main(["--database", str(db), "help"]) == 0
    assert cli.main(["--database", str(db), "tui", "--item", "morning"]) == 0
    assert calls == ["table", "table", "table", "morning"]

    calls.clear()
    for bypass_argv in (
        ["--database", str(db), "--plain"],
        ["--database", str(db), "--no-tui"],
        ["--database", str(db), "--no-refresh"],
        ["--database", str(db), "--full"],
        ["--database", str(db), "--json"],
        ["--database", str(db), "--legend"],
        ["--database", str(db), "--sort", "vendor"],
        ["--database", str(db), "--no-advisory"],
        ["--database", str(db), "help", "--plain"],
    ):
        assert cli.main(bypass_argv) == 0
    assert calls == []


def test_morning_and_money_cli_offline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    db = _seed_store(_isolated_env(monkeypatch, tmp_path))
    assert cli.main(["--database", str(db), "morning"]) == 0
    m_out = capsys.readouterr().out
    assert "morning quotas" in m_out
    assert "<blockquote" not in m_out

    assert cli.main(["--database", str(db), "morning", "--json"]) == 0
    m_json = json.loads(capsys.readouterr().out)
    assert "caption" in m_json and isinstance(m_json["photos"], int)

    assert cli.main(["--database", str(db), "money"]) == 0
    assert "MONEY & SUBSCRIPTION VALUE" in capsys.readouterr().out


def test_render_preview_all_items_and_bracket_safety(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = _seed_store(_isolated_env(monkeypatch, tmp_path))
    review = {
        "date": "2026-12-01",
        "personal_md": {"title": "Personal [review]", "body": "[!] **Codex** spare\n[plan-label] check"},
    }
    (tmp_path / "data" / "private-review.json").write_text(json.dumps(review), encoding="utf-8")
    ap = cli.build_parser()
    for lane in build_catalog():
        for it in lane.items:
            res = render_preview(it, path=db, width=90, parser=ap)
            assert not res.status.startswith("error"), f"{it.id} failed: {res.body}"
            parsed = Text.from_ansi(res.body)
            assert parsed.plain
            if it.id == "table":
                assert "main@example.test" in parsed.plain
                assert "shared@example.test" in parsed.plain
            if it.id == "advice":
                assert "shared" in parsed.plain
            if it.id == "weekly-review":
                assert "[!]" in parsed.plain
                assert "[plan-label]" in parsed.plain
            if it.id == "dashboard":
                assert res.open_url == "https://example.test/quotas/"
            if it.id == "history":
                assert "AVERAGES" in res.body and "LATEST RESET PERIODS" in res.body
                assert res.body.index("AVERAGES") < res.body.index("LATEST RESET PERIODS")


def test_capture_stdout_thread_isolation(capsys: pytest.CaptureFixture[str]) -> None:
    barrier = threading.Barrier(2)
    results: dict[str, str] = {}

    def worker(tag: str) -> None:
        def emit() -> None:
            print(f"{tag}-first")
            barrier.wait(timeout=2)
            print(f"{tag}-second")

        results[tag] = capture_stdout(emit)

    t1 = threading.Thread(target=worker, args=("alpha",))
    t2 = threading.Thread(target=worker, args=("beta",))
    t1.start()
    t2.start()
    t1.join(timeout=3)
    t2.join(timeout=3)
    print("main-line")
    assert results["alpha"] == "alpha-first\nalpha-second"
    assert results["beta"] == "beta-first\nbeta-second"
    assert capsys.readouterr().out == "main-line\n"


def test_is_wide_terminal_thresholds() -> None:
    assert is_wide_terminal(140, 38) is True
    assert is_wide_terminal(100, 38) is True
    assert is_wide_terminal(99, 20) is False
    assert is_wide_terminal(88, 38) is False
    assert is_wide_terminal(120, 60) is False


def _patch_pilot_deps(monkeypatch: pytest.MonkeyPatch, opened: list[str] | None = None) -> None:
    if opened is not None:
        monkeypatch.setattr("ai_quotas.tui.open_browser", lambda url: opened.append(url))

    def fake_render(item: Any, **_: Any) -> PreviewResult:
        return PreviewResult(
            item=item,
            body=f"preview:{item.id} [bracket-safe]",
            status=f"ok:{item.id}",
            open_url="https://example.test/quotas/" if item.kind == "web" else None,
        )

    monkeypatch.setattr("ai_quotas.tui.render_preview", fake_render)


def _highlight_option(app: QuotasTuiApp, option_id: str) -> None:
    ol = app.query_one("#items", OptionList)
    for idx, opt in enumerate(ol.options):
        if opt.id == option_id:
            ol.highlighted = idx
            app._handle_focus_id(opt.id)
            return
    raise AssertionError(f"missing option {option_id}")


def test_tui_pilot_wide_nav_zoom_and_filter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = _seed_store(_isolated_env(monkeypatch, tmp_path))
    opened: list[str] = []
    _patch_pilot_deps(monkeypatch, opened)
    ap = cli.build_parser()

    async def _run() -> ExitAction | None:
        app = QuotasTuiApp(path=db, parser=ap)
        async with app.run_test(size=(140, 38)) as pilot:
            await pilot.pause(0.1)
            main = app.query_one("#main", Container)
            assert main.has_class("wide") and not main.has_class("tall")
            assert app._active_id == "table"

            await pilot.press("j")
            await pilot.pause(0.05)
            assert app._active_id == "advice"
            assert "preview:advice [bracket-safe]" in app.query_one("#preview-body", Static).render().plain

            await pilot.press("bracketright")
            await pilot.pause(0.05)
            assert app._active_id == "full"

            await pilot.press("enter")
            await pilot.pause(0.05)
            assert main.has_class("zoomed")
            await pilot.press("escape")
            await pilot.pause(0.05)
            assert not main.has_class("zoomed")

            _highlight_option(app, "__toggle:plumbing")
            await pilot.press("enter")
            await pilot.pause(0.05)
            assert any(opt.id == "item:agentic-step-check" for opt in app.query_one("#items", OptionList).options)

            await pilot.press("slash")
            await pilot.pause(0.05)
            assert app.query_one("#filter-input", Input).has_class("visible")
            for ch in "step":
                await pilot.press(ch)
            await pilot.pause(0.05)
            assert app._active_id == "agentic-step-check"
            await pilot.press("escape")
            await pilot.pause(0.05)
            assert not app.query_one("#filter-input", Input).has_class("visible")

            _highlight_option(app, "item:dashboard")
            await pilot.press("enter")
            await pilot.pause(0.05)
            assert opened == ["https://example.test/quotas/"]
            await pilot.press("p")
        return app.return_value

    result = asyncio.run(_run())
    assert isinstance(result, ExitAction) and result.kind == "print" and "preview:dashboard" in result.text


def test_tui_pilot_tall_resize_and_confirm_modal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = _seed_store(_isolated_env(monkeypatch, tmp_path))
    _patch_pilot_deps(monkeypatch)
    ap = cli.build_parser()

    async def _run() -> ExitAction | None:
        app = QuotasTuiApp(path=db, parser=ap)
        async with app.run_test(size=(88, 38)) as pilot:
            await pilot.pause(0.05)
            assert app.query_one("#main", Container).has_class("tall")
            _highlight_option(app, "item:sample")
            await pilot.press("enter")
            await pilot.pause(0.05)
            assert len(app.screen_stack) == 2
            await pilot.press("y")
        return app.return_value

    assert asyncio.run(_run()) == ExitAction(kind="exec", argv=("sample",))
