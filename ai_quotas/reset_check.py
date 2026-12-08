"""Trigger a targeted reset-count check after delivering a manual/unexpected reset alert."""
from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from ai_quotas import accounts, claude_reset_worker, collector, core, owned, storage
from ai_quotas.paths import samples_path
from ai_quotas.reset_credits import is_reset_credit_row

TRIGGER_REFRESHES = frozenset({"manual", "unexpected"})
_ADAPTER_PROVIDERS = frozenset({"codex", "grok"})


def should_trigger_reset_check(item: dict[str, Any]) -> bool:
    """Return True when ``item`` is a manual or unexpected reset notification."""
    return item.get("kind") == "reset" and item.get("refresh") in TRIGGER_REFRESHES


def _check_claude(account: str | None, target: Path) -> dict[str, Any]:
    if not account or not claude_reset_worker.is_configured(account):
        return {"provider": "claude", "account": account, "status": "skip", "reason": "no_chrome_profile"}
    res = claude_reset_worker.check(account, scheduled=True, force=True, path=target)
    return {
        "provider": "claude",
        "account": account,
        "status": "error" if res.get("error") else "ok",
        "remaining": res.get("total"),
        "error": res.get("error"),
    }


def _find_owned_login(provider: str, account: str | None) -> owned.Login | None:
    logins, _ = owned.discover()
    for login in logins:
        if login.provider != provider:
            continue
        if account is None or accounts.normalize_account(login.account) == account:
            return login
    return None


def _check_adapter_credits(provider: str, account: str | None, target: Path) -> dict[str, Any]:
    login = _find_owned_login(provider, account)
    ts = core.now_iso()
    if login is not None:
        adapter = importlib.import_module(f"ai_quotas.adapters.{provider}")
        rows = adapter.snapshot_owned(ts, login)
        credits = [dict(r) for r in rows if isinstance(r, dict) and is_reset_credit_row(r)]
        for row in credits:
            row["ts"] = ts
            row.setdefault("provider", provider)
            row["source"] = "owned"
            row["login"] = login.id
            if not row.get("account") and login.account:
                row["account"] = login.account
        accounts.stamp(credits, device=accounts.device_id())
        written = storage.append_reset_credits(target, credits) if credits else 0
        return {"provider": provider, "account": account, "status": "ok", "source": "owned", "written": written}

    _, credits, _ = collector.sample_all_split(ts, providers=[provider], progress=False)
    if account is not None:
        matched = [r for r in credits if accounts.account_of(r) in {account, None}]
        if not matched:
            return {"provider": provider, "account": account, "status": "skip", "reason": "account_not_local"}
    else:
        matched = list(credits)
    written = storage.append_reset_credits(target, matched) if matched else 0
    return {"provider": provider, "account": account, "status": "ok", "source": "borrowed", "written": written}


def trigger_reset_count_check(
    provider: str,
    account: str | None,
    *,
    path: str | Path | None = None,
) -> dict[str, Any]:
    """Run an immediate reset-count check for ``(provider, account)``. Fail-open: never raises."""
    prov = str(provider or "").strip().lower()
    acct = accounts.normalize_account(account)
    target = samples_path(path)
    try:
        if prov == "claude":
            return _check_claude(acct, target)
        if prov in _ADAPTER_PROVIDERS:
            return _check_adapter_credits(prov, acct, target)
        return {"provider": prov, "account": acct, "status": "skip", "reason": "unsupported_provider"}
    except Exception as exc:
        print(f"reset check error ({prov} {acct or '?'}): {exc}", file=sys.stderr)
        return {"provider": prov, "account": acct, "status": "error", "error": str(exc)}


def trigger_for_sent_resets(
    sent_items: Iterable[dict[str, Any]],
    *,
    path: str | Path | None = None,
    checker: Callable[[str, str | None, Path | None], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Run deduplicated reset-count checks for delivered manual/unexpected reset items."""
    fn = checker or (lambda prov, acct, p: trigger_reset_count_check(prov, acct, path=p))
    target = samples_path(path) if path is not None else None
    seen: set[tuple[str, str | None]] = set()
    results: list[dict[str, Any]] = []
    for item in sent_items:
        if not isinstance(item, dict) or not should_trigger_reset_check(item):
            continue
        prov = str(item.get("provider") or "").strip().lower()
        acct = accounts.normalize_account(item.get("account"))
        key = (prov, acct)
        if not prov or key in seen:
            continue
        seen.add(key)
        try:
            res = fn(prov, acct, target)
        except Exception as exc:
            res = {"provider": prov, "account": acct, "status": "error", "error": str(exc)}
        print(
            f"reset check ({prov} {acct or '?'}): {res.get('status')}",
            file=sys.stderr,
        )
        results.append(res)
    return results
