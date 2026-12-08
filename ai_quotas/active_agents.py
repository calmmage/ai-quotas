"""Count working agents from the local Orca host's status projection."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from ai_quotas.paths import data_dir


def count_working(response: dict) -> int | None:
    result = response.get("result")
    if not isinstance(result, dict) or result.get("truncated"):
        return None
    worktrees = result.get("worktrees")
    if not isinstance(worktrees, list):
        return None

    working = set()
    for workspace in worktrees:
        for pane in workspace.get("agents", []):
            key = pane.get("paneKey")
            if not key or pane.get("restoredUnconfirmed"):
                continue
            main = pane.get("mainAgent") or pane
            if main.get("state") == "working":
                working.add((key, None))
            children = pane.get("children")
            if isinstance(children, list):
                active = (child for child in children if child.get("kind") == "agent" and child.get("membership") == "live")
            elif pane.get("subagentObservation") != "unverifiable":
                active = iter(pane.get("subagents") or [])
            else:
                continue
            working.update((key, child["id"]) for child in active if child.get("state") == "working" and child.get("id"))
    return len(working)


def _cached(path: Path, max_age: float) -> tuple[bool, int | None]:
    try:
        if 0 <= time.time() - path.stat().st_mtime <= max_age:
            value = path.read_text().strip()
            return True, int(value) if value else None
    except (OSError, ValueError):
        pass
    return False, None


def active_agent_count() -> int | None:
    path = data_dir() / "footer-active-agents"
    fresh, count = _cached(path, 10)
    if fresh:
        return count
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fresh, count = _cached(path, 10)
            if fresh:
                return count
            orca = shutil.which("orca") or str(Path.home() / ".local/bin/orca")
            try:
                snapshot = subprocess.check_output(
                    [orca, "worktree", "ps", "--environment", "local", "--limit", "1000", "--json"],
                    stderr=subprocess.DEVNULL, timeout=0.8,
                )
                count = count_working(json.loads(snapshot))
            except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
                count = None
            tmp = path.with_suffix(".tmp")
            tmp.write_text(str(count) if count is not None else "")
            os.replace(tmp, path)
            return count
    except OSError:
        return _cached(path, 30)[1]
