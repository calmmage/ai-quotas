"""Verified Claude web inventories in the existing reset-credit history."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from ai_quotas.accounts import normalize_account, stamp
from ai_quotas.paths import samples_path
from ai_quotas.reset_credits import WEB_SOURCE, credit_row, none_row
from ai_quotas.storage import account_reset_rows, append_reset_credits


def _account(value: str) -> str:
    account = normalize_account(value)
    if account is None:
        raise ValueError("Claude reset observations require a verified account")
    return account


def record(account: str, groups: list[dict], *, path: str | Path | None = None,
           error: str | None = None, observed_at: datetime | None = None) -> dict:
    """Append a complete check atomically (including an explicit verified empty list)."""
    account = _account(account)
    now = datetime.now(UTC)
    if observed_at is not None:
        if observed_at.utcoffset() is None or observed_at > now:
            raise ValueError("An imported observation requires its original timestamp")
        now = observed_at.astimezone(UTC)
    ts = now.isoformat(timespec="microseconds")
    rows = []
    if error is not None:
        if groups or not isinstance(error, str) or not error.strip():
            raise ValueError("A failed check requires a reason and no grants")
        rows.append(credit_row(ts, "claude", credit_id=None, status="error",
                               scope=None, account=account, reason=error[:512]))
    else:
        if not isinstance(groups, list):
            raise ValueError("Expected a complete list of Claude reset groups")
        quantities: Counter[tuple[str, str]] = Counter()
        for group in groups:
            if not isinstance(group, dict):
                raise ValueError("Invalid Claude reset group")
            title, scope, count = (group.get(k) for k in ("title", "scope", "count"))
            if (not isinstance(title, str) or not title.strip() or len(title) > 128
                    or scope not in ("week", "week_fable") or type(count) is not int
                    or count < 1 or count > 1000):
                raise ValueError("Invalid Claude reset title, scope or quantity")
            expiry = datetime.fromisoformat(str(group.get("expires_at")).replace("Z", "+00:00"))
            if expiry.tzinfo is None or expiry <= now:
                raise ValueError("Expected an absolute future Claude reset expiry")
            expires_at = expiry.astimezone(UTC).isoformat()
            key = scope, expires_at
            for _ in range(count):
                # Claude can group indistinguishable credits without exposing IDs.
                # Keep the first N slots stable as quantity or display wording changes.
                quantities[key] += 1
                cid = f"claude-web:{account}:{scope}:{expires_at}:{quantities[key]}"
                rows.append(credit_row(ts, "claude", account=account, credit_id=cid,
                                       title=title.strip(), scope=scope, expires_at=expires_at))
        if not rows:
            rows.append(none_row(ts, "claude", account=account))
    target = samples_path(path)
    stamp(rows)
    append_reset_credits(target, [{**row, "source": WEB_SOURCE} for row in rows])
    return inventory(account, target)


def inventory(account: str, path: str | Path | None = None) -> dict:
    """Last complete listing and last check outcome for this account."""
    account = _account(account)
    history = account_reset_rows(samples_path(path), "claude", account, WEB_SOURCE)
    return inventory_from_rows(account, history)


def inventory_from_rows(account: str, rows: list[dict], *, now: datetime | None = None) -> dict:
    account = _account(account)
    history = [r for r in rows if r.get("source") == WEB_SOURCE and r.get("account") == account]
    result = {"account": account, "status": "unknown", "groups": [],
              "checked_at": None, "attempted_at": None}
    if not history:
        return result
    # record writes canonical UTC timestamps and a transaction per check.
    latest = max(history, key=lambda r: r["ts"])
    result.update(status="ok", attempted_at=latest["ts"])
    if latest["status"] == "error":
        result.update(status="error", error=latest["reason"].strip().splitlines()[-1])
    verified = [row for row in history if row["status"] in {"available", "none"}]
    checked_at = max((r["ts"] for r in verified), default=None)
    result["checked_at"] = checked_at
    counts: Counter[tuple[str, str, str]] = Counter()
    ref = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    for row in verified:
        if row["ts"] == checked_at and row["status"] == "available" and datetime.fromisoformat(row["expires_at"]) > ref:
            counts[row["title"], row["scope"], row["expires_at"]] += 1
    result["groups"] = [
        {"title": title, "scope": scope, "expires_at": expires_at, "count": count}
        for (title, scope, expires_at), count in sorted(counts.items(), key=lambda pair: pair[0][2])
    ]
    return result
