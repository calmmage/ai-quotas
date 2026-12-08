"""Orca rate-limit adapter.

Orca is not a quota vendor of its own. `orca account list --json` already
reads weekly (and sometimes session/monthly) rate limits for the CLIs it
manages. Native adapters still own Claude / Codex / Grok / Gemini. This
adapter only publishes the extras Orca can see that we do not sample
ourselves: Kimi, MiniMax, OpenCode Go, Antigravity.

stdlib only. snapshot(ts) never raises.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from typing import Any

from ai_quotas.accounts import normalize_account

PROVIDER_MAP = {
    "kimi": "kimi",
    "minimax": "minimax",
    "opencodeGo": "opencode",
    "antigravity": "antigravity",
}


def _row(
    ts: str,
    *,
    provider: str,
    window: str,
    used_percent: float | None,
    resets_at: str | None = None,
    plan: str | None = None,
    status: str = "ok",
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "ts": ts,
        "provider": provider,
        "window": window,
        "used_percent": used_percent,
        "resets_at": resets_at,
        "plan": plan,
        "status": status,
        "reason": reason,
        "limit": None,
        "used": None,
    }


def _ms_to_iso(ms: Any) -> str | None:
    try:
        value = float(ms)
    except (TypeError, ValueError):
        return None
    if value > 1e12:
        value /= 1000.0
    if value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def _window_name(minutes: Any) -> str:
    try:
        m = float(minutes)
    except (TypeError, ValueError):
        return "week"
    if m >= 20000:
        return "month"
    if m >= 1440:
        return "week"
    return "session"


def _orca_payload() -> dict[str, Any]:
    binary = shutil.which("orca")
    if not binary:
        raise FileNotFoundError("orca CLI not on PATH")
    proc = subprocess.run(
        [binary, "account", "list", "--json"],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "orca account list failed").strip()
        raise RuntimeError(err[:200])
    data = json.loads(proc.stdout)
    if not isinstance(data, dict):
        raise RuntimeError("orca account list did not return an object")
    return data.get("result", data) if isinstance(data.get("result"), dict) else data


def _antigravity_weekly_bucket(block: dict) -> dict | None:
    buckets = block.get("buckets")
    if not isinstance(buckets, list) or not buckets:
        weekly = block.get("weekly")
        return weekly if isinstance(weekly, dict) else None
    for b in buckets:
        if not isinstance(b, dict):
            continue
        blob = f"{b.get('group') or ''} {b.get('name') or ''}".lower()
        if "gemini" not in blob:
            continue
        try:
            mins = int(b.get("windowMinutes") or 0)
        except (TypeError, ValueError):
            mins = 0
        if mins >= 1440 or "week" in blob:
            return b
    return None


def snapshot(ts: str) -> list[dict]:
    """Return quota rows for Orca-tracked extras. Never raises."""
    try:
        payload = _orca_payload()
    except FileNotFoundError:
        return []
    except Exception as exc:
        return [
            _row(
                ts,
                provider=name,
                window="week",
                used_percent=None,
                status="unavailable",
                reason=f"orca: {exc}",
            )
            for name in ("kimi", "minimax", "opencode", "antigravity")
        ]
    limits = payload.get("rateLimits")
    if not isinstance(limits, dict):
        return []
    rows: list[dict] = []
    for orca_key, provider in PROVIDER_MAP.items():
        block = limits.get(orca_key)
        if not isinstance(block, dict):
            continue
        if orca_key == "antigravity":
            weekly = _antigravity_weekly_bucket(block)
        else:
            weekly = block.get("weekly") if isinstance(block.get("weekly"), dict) else None
        status = str(block.get("status") or "")
        if weekly and weekly.get("usedPercent") is not None and status == "ok":
            try:
                used = float(weekly["usedPercent"])
            except (TypeError, ValueError):
                used = None
            if used is None:
                continue
            row = _row(
                    ts,
                    provider=provider,
                    window=_window_name(weekly.get("windowMinutes")),
                    used_percent=used,
                    resets_at=_ms_to_iso(weekly.get("resetsAt")),
                    plan=None,
                    status="ok",
                )
            metadata = block.get("usageMetadata") or {}
            row["account"] = (normalize_account(block.get("account"))
                              or normalize_account(metadata.get("authProvenance")))
            row["observed_at"] = _ms_to_iso(block.get("updatedAt"))
            row["quota_source"] = "orca_cache"
            if not row["account"]:
                # Orca's current Antigravity aggregate omits its login. Keep
                # the measurement, but never guess from the dashboard selection.
                row["identity_status"] = "not_reported"
            rows.append(row)
            continue
        # Do not emit unavailable rows — the dash still shows a setup card
        # from the vendor catalog without polluting the sample log.
    return rows


if __name__ == "__main__":
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    for row in snapshot(now):
        print(json.dumps(row, ensure_ascii=False))
