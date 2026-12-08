"""Parallel live recheck across all quota providers for the squares web view."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ai_quotas import core
from ai_quotas.accounts import account_of
from ai_quotas.collector import sample_all_split
from ai_quotas.squares import _short_warning, load_squares_payload
from ai_quotas.storage import (
    append_reset_credits,
    append_samples,
    upsert_boosts,
)

RECHECK_PROVIDERS: tuple[str, ...] = ("claude", "codex", "grok", "agy")
PROVIDER_TIMEOUT_S = 25.0

ProbeFn = Callable[[str], tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]]


def _default_probe(provider: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    return sample_all_split(providers=(provider,))


def _probe_providers(
    providers: tuple[str, ...],
    probe_fn: ProbeFn,
    timeout_s: float = PROVIDER_TIMEOUT_S,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """Run provider probes in parallel; return (rows, credits, boosts, provider_errors)."""
    all_rows: list[dict[str, Any]] = []
    all_credits: list[dict[str, Any]] = []
    all_boosts: list[dict[str, Any]] = []
    provider_errors: dict[str, str] = {}

    with ThreadPoolExecutor(max_workers=max(1, len(providers))) as pool:
        futures = {pool.submit(probe_fn, prov): prov for prov in providers}
        for fut, prov in futures.items():
            try:
                rows, credits, boosts = fut.result(timeout=timeout_s)
                all_rows.extend(rows)
                all_credits.extend(credits)
                all_boosts.extend(boosts)
            except FuturesTimeout:
                provider_errors[prov] = f"Timed out after {int(timeout_s)}s"
            except Exception as exc:
                provider_errors[prov] = _short_warning(f"{type(exc).__name__}: {exc}")

    return all_rows, all_credits, all_boosts, provider_errors


def _classify_probe_rows(
    rows: list[dict[str, Any]],
) -> tuple[set[tuple[str, str]], dict[tuple[str, str], str], dict[str, str]]:
    """Return (ok_accounts, account_errors, provider_level_errors) from a probe."""
    ok_accounts: set[tuple[str, str]] = set()
    account_errors: dict[tuple[str, str], str] = {}
    provider_errors: dict[str, str] = {}

    for row in rows:
        prov = str(row.get("provider") or "")
        acc = (account_of(row) or "").lower()
        win = str(row.get("window") or "")
        if core.ok_numeric(row) and win not in {"unknown", "overage_credits", "credits_balance"}:
            if acc:
                ok_accounts.add((prov, acc))
            else:
                ok_accounts.add((prov, "default"))
        elif row.get("status") in {"error", "unavailable"}:
            reason = _short_warning(str(row.get("reason") or row.get("status") or "check failed"))
            if acc:
                account_errors.setdefault((prov, acc), reason)
            else:
                provider_errors.setdefault(prov, reason)

    return ok_accounts, account_errors, provider_errors


class SquaresRefreshState:
    """Thread-safe coordinator for on-demand rechecks and sticky warning badges."""

    def __init__(
        self,
        *,
        providers: tuple[str, ...] = RECHECK_PROVIDERS,
        probe_fn: ProbeFn | None = None,
        timeout_s: float = PROVIDER_TIMEOUT_S,
    ) -> None:
        self._lock = threading.Lock()
        self._providers = providers
        self._probe_fn = probe_fn or _default_probe
        self._timeout_s = timeout_s
        # (provider, account_lower) -> (rechecked_at_iso, warning_reason)
        self._warnings: dict[tuple[str, str], tuple[str, str]] = {}
        self._rechecked_at: str | None = None

    def apply_warnings(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Overlay active recheck warnings onto a squares payload."""
        with self._lock:
            warnings = dict(self._warnings)
            rechecked_at = self._rechecked_at

        failed = 0
        for sq in payload.get("squares", []):
            key = (str(sq.get("provider") or ""), str(sq.get("account") or "").lower())
            existing = sq.get("recheck_warning")
            if not existing and key in warnings:
                warn_ts_iso, warn_msg = warnings[key]
                warn_ts = core.parse_ts(warn_ts_iso)
                ok_ts = core.parse_ts(sq.get("newest_ok_ts"))
                if warn_ts is not None and (ok_ts is None or warn_ts >= ok_ts):
                    sq["recheck_warning"] = warn_msg
            if sq.get("recheck_warning"):
                failed += 1

        if rechecked_at:
            payload["rechecked_at"] = rechecked_at
        payload["recheck_failed"] = failed
        return payload

    def recheck(self, path: Path, *, include_all: bool = False) -> dict[str, Any]:
        """Recheck all providers right now, persist rows, and mark failures."""
        if not self._lock.acquire(blocking=False):
            raise BlockingIOError("Recheck already in progress")
        try:
            rows, credits, boosts, exc_errors = _probe_providers(
                self._providers, self._probe_fn, self._timeout_s,
            )
            if rows:
                append_samples(path, rows)
            if credits:
                append_reset_credits(path, credits)
            if boosts:
                upsert_boosts(path, boosts)

            now = datetime.now(UTC)
            now_iso = now.isoformat()
            payload = load_squares_payload(path, include_all=include_all, now=now)
            ok_accounts, acc_errors, row_prov_errors = _classify_probe_rows(rows)
            prov_errors = {**row_prov_errors, **exc_errors}

            new_warnings: dict[tuple[str, str], tuple[str, str]] = {}
            for sq in payload.get("squares", []):
                prov = str(sq.get("provider") or "")
                acc = str(sq.get("account") or "").lower()
                key = (prov, acc)
                if key in ok_accounts:
                    sq["recheck_warning"] = None
                    continue
                reason = (
                    acc_errors.get(key)
                    or prov_errors.get(prov)
                    or sq.get("recheck_warning")
                    or "Could not recheck right now"
                )
                sq["recheck_warning"] = reason
                new_warnings[key] = (now_iso, reason)

            self._warnings = new_warnings
            self._rechecked_at = now.astimezone().isoformat(timespec="seconds")
            payload["rechecked_at"] = self._rechecked_at
            payload["recheck_failed"] = sum(
                1 for sq in payload.get("squares", []) if sq.get("recheck_warning")
            )
            return payload
        finally:
            self._lock.release()
