"""Lightweight append-only event log shared by CLI, TUI, and web dashboard.

Writes to ``~/.local/share/ai-quotas/ui-events.jsonl`` (same schema as
``dash.py``'s ``POST /api/ui-event``), so CLI/TUI/gate actions and failures
appear in the dashboard's ``/api/ui-events`` feed and ``#subscriptions`` Event log.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path


def events_path() -> Path:
    override = os.environ.get("AI_QUOTAS_UI_EVENTS", "").strip()
    if override:
        return Path(override).expanduser()
    from ai_quotas import paths

    return paths.data_dir() / "ui-events.jsonl"


def log_ui_event(
    event: str,
    target: str = "",
    detail: str = "",
    *,
    ok: bool = True,
    path: Path | None = None,
) -> None:
    """Append one JSONL event row; never raises so UI/CLI paths stay resilient."""
    if os.environ.get("AI_QUOTAS_NO_UI_LOG") == "1":
        return
    dest = path or events_path()
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "event": str(event)[:80],
        "target": str(target)[:120],
        "detail": str(detail)[:240],
        "ok": bool(ok),
    }
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass
