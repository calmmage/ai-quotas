"""Launch gate and situation-change tracking for startup quota advice."""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ai_quotas import core
from ai_quotas.advice_pools import labels
from ai_quotas.advice_render import span

PAUSE = timedelta(hours=6)
DAY_STARTS = 5


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def changes(previous: dict[str, Any] | None, snapshot: dict[str, Any]) -> list[str]:
    """What happened since the advice was last shown: a weekly reset, a banked reset used."""
    if not previous:
        return []
    out: list[str] = []
    for key, reset in (snapshot.get("windows") or {}).items():
        old, new = core.parse_ts((previous.get("windows") or {}).get(key)), core.parse_ts(reset)
        if old and new and _aware(new) - _aware(old) > timedelta(days=1):
            _, _, _, label, title = key.split("|")
            out.append(f"{title} · {label} reset")
    for key, count in (previous.get("resets") or {}).items():
        now_count = (snapshot.get("resets") or {}).get(key, 0)
        if now_count < count:
            parts = key.split("|")
            provider, account = parts[0], parts[1]
            scope = parts[2] if len(parts) > 2 else "week"
            label = labels().get(account.lower()) or account.split("@")[0]
            suffix = f" ({scope})" if scope != "week" else ""
            out.append(f"banked reset used: {provider} · {label}{suffix}")
    return out


def state_path() -> Path:
    return Path(os.getenv("AI_QUOTAS_ADVICE_STATE") or Path.home() / ".local/share/ai-quotas/advice-state.json")


def _day(ts: datetime, tz: Any) -> str:
    return (ts.astimezone(tz) - timedelta(hours=DAY_STARTS)).date().isoformat()


def gate(advice: dict[str, Any], *, now: datetime | None = None, tz: Any = None, path: Path | None = None) -> str | None:
    """Why the advice is due at this AI launch, or None. Records the launch either way."""
    moment = _aware(now or datetime.now(UTC))
    if tz is None:
        from ai_quotas.alert_text import local_tz

        tz = local_tz()
    file = path or state_path()
    try:
        state = json.loads(file.read_text())
    except (OSError, ValueError):
        state = {}
    shown = core.parse_ts(state.get("shown"))
    launch = core.parse_ts(state.get("launch"))
    if shown is None or _day(_aware(shown), tz) != _day(moment, tz):
        reason = "first AI launch today"
    elif launch is not None and moment - _aware(launch) >= PAUSE:
        reason = f"first AI launch after a {span((moment - _aware(launch)).total_seconds() / 3600)} pause"
    else:
        changed = changes(state.get("snapshot"), advice["snapshot"])
        reason = "; ".join(changed[:3]) or None
    state["launch"] = moment.isoformat(timespec="seconds")
    if reason:
        state["shown"] = state["launch"]
        state["snapshot"] = advice["snapshot"]
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
        tmp.replace(file)
    except OSError:
        pass
    return reason
