"""Where a row came from: vendor ``account`` (login email) and ``device``.

Every quota sample and reset-credit row carries both (docs/CONTRACT.md →
"Source"). ``account`` is the lower-cased email the vendor reported for the
login that was probed, or null when the vendor does not expose it — never
guessed. ``device`` is the machine that sampled: ``AI_QUOTAS_DEVICE``, ``[node] device``
in the config, else the short hostname.

One provider can have several logins (a second subscription). Each
(provider, account) is its own series: rows of different accounts are never
drawn on one line or counted into one reset-credit total.

The *primary* account of a provider is, in order:

1. the pin ``AI_QUOTAS_ACCOUNT_<PROVIDER>`` (e.g. ``AI_QUOTAS_ACCOUNT_CODEX``),
   else ``[accounts] <provider>`` in the config file;
2. the account of the newest ok row flagged ``account_default`` (the vendor
   CLI's own default login on this device, e.g. ``~/.codex``);
3. the account of the newest ok row that has one.

Rows with a null account (legacy rows written before accounts were recorded)
belong to the primary account.
"""

from __future__ import annotations

import os
import re
import socket
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Iterable

DEVICE_ENV = "AI_QUOTAS_DEVICE"
PIN_ENV_PREFIX = "AI_QUOTAS_ACCOUNT_"


def device_id() -> str:
    """Stable id of this machine: ``AI_QUOTAS_DEVICE`` or the short hostname."""
    override = (os.environ.get(DEVICE_ENV) or "").strip()
    if override:
        return override
    from ai_quotas import config

    configured = config.device()
    if configured:
        return configured
    try:
        host = socket.gethostname() or ""
    except OSError:
        host = ""
    host = host.strip()
    if host.lower().endswith(".local"):
        host = host[: -len(".local")]
    host = host.split(".")[0].strip().lower()
    return host or "unknown"


@lru_cache(maxsize=512)
def _normalize_account_str(value: str) -> str | None:
    text = value.strip().lower()
    if not text or " " in text or "@" not in text:
        return None
    local, _, domain = text.partition("@")
    if not local or not domain:
        return None
    return text


def normalize_account(value: Any) -> str | None:
    """Lower-cased email, or None when ``value`` is not an email."""
    return _normalize_account_str(value) if isinstance(value, str) else None


def account_of(row: dict[str, Any]) -> str | None:
    return normalize_account(row.get("account"))


def pin_env_name(provider: str) -> str:
    return PIN_ENV_PREFIX + re.sub(r"[^A-Z0-9]", "_", str(provider).upper())


def pinned_account(provider: str) -> str | None:
    """``AI_QUOTAS_ACCOUNT_<PROVIDER>`` (env / .env), else ``[accounts]`` in the config."""
    from ai_quotas import config
    from ai_quotas.notify import env_or_dotenv

    return normalize_account(env_or_dotenv(pin_env_name(provider)) or config.account_pin(str(provider)))


def _ts(row: dict[str, Any]) -> datetime | None:
    raw = row.get("ts")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _answered(row: dict[str, Any]) -> bool:
    """A row where the vendor actually answered for this login."""
    status = row.get("status")
    if row.get("kind") == "reset_credit":
        return status in {"available", "none"}
    return status == "ok"


def primary_accounts(rows: Iterable[dict[str, Any]]) -> dict[str, str | None]:
    """provider → primary account (see module docstring). None when unknown."""
    flagged: dict[str, tuple[datetime, str]] = {}
    newest: dict[str, tuple[datetime, str]] = {}
    providers: set[str] = set()
    for row in rows:
        provider = row.get("provider")
        if not isinstance(provider, str):
            continue
        providers.add(provider)
        acct = account_of(row)
        if acct is None or not _answered(row):
            continue
        ts = _ts(row)
        if ts is None:
            continue
        if row.get("account_default") is True:
            prev = flagged.get(provider)
            if prev is None or ts >= prev[0]:
                flagged[provider] = (ts, acct)
        prev = newest.get(provider)
        if prev is None or ts >= prev[0]:
            newest[provider] = (ts, acct)
    out: dict[str, str | None] = {}
    for provider in providers:
        pin = pinned_account(provider)
        if pin:
            out[provider] = pin
        elif provider in flagged:
            out[provider] = flagged[provider][1]
        elif provider in newest:
            out[provider] = newest[provider][1]
        else:
            out[provider] = None
    return out


def account_key(row: dict[str, Any], primaries: dict[str, str | None]) -> str | None:
    """None for the primary account (including legacy null rows), else the email."""
    acct = account_of(row)
    if acct is None:
        return None
    primary = primaries.get(str(row.get("provider")))
    if primary is None and pinned_account(str(row.get("provider"))) is None:
        # No answered row names an account: nothing to split against.
        return None
    return None if acct == primary else acct


def split_accounts(
    rows: Iterable[dict[str, Any]],
    primaries: dict[str, str | None] | None = None,
) -> tuple[list[dict[str, Any]], dict[tuple[str, str], list[dict[str, Any]]]]:
    """(primary rows, {(provider, other account): rows})."""
    materialized = list(rows)
    if primaries is None:
        primaries = primary_accounts(materialized)
    primary: list[dict[str, Any]] = []
    others: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in materialized:
        key = account_key(row, primaries)
        if key is None:
            primary.append(row)
        else:
            others.setdefault((str(row.get("provider")), key), []).append(row)
    return primary, others


def stamp(rows: Iterable[dict[str, Any]], *, device: str | None = None) -> None:
    """Set ``device`` on every row and normalise ``account`` in place."""
    dev = device or device_id()
    for row in rows:
        if not isinstance(row, dict):
            continue
        row["account"] = account_of(row)
        if not row.get("device"):
            row["device"] = dev


def latest_source(rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """{account, device, ts} of the newest answered row, else of the newest row.

    Adds ``login`` for an owned sampler's row, and ``relogin`` (the command)
    while the newest owned row says its login needs a new sign-in.
    """
    best: tuple[datetime, dict[str, Any]] | None = None
    best_any: tuple[datetime, dict[str, Any]] | None = None
    best_owned: tuple[datetime, dict[str, Any]] | None = None
    for row in rows:
        ts = _ts(row)
        if ts is None:
            continue
        if best_any is None or ts >= best_any[0]:
            best_any = (ts, row)
        if row.get("source") == "owned" and (best_owned is None or ts >= best_owned[0]):
            best_owned = (ts, row)
        if _answered(row) and (best is None or ts >= best[0]):
            best = (ts, row)
    pick = best or best_any
    if pick is None:
        return None
    row = pick[1]
    out = {"account": account_of(row), "device": row.get("device"), "ts": row.get("ts")}
    if row.get("login"):
        out["login"] = row["login"]
    relogin = relogin_command(best_owned[1]) if best_owned else None
    if relogin:
        out["relogin"] = relogin
    # Why the panel went stale: the newest row failed after the last answer.
    # A borrowed failure within 90 minutes of a healthy owned reading must not
    # poison the panel (docs/SAMPLERS.md: owned and borrowed fallback rule).
    if best_any is not None and not _answered(best_any[1]) and (best is None or best_any[0] > best[0]):
        shadowed_by_owned = (
            best_any[1].get("source") != "owned"
            and best is not None
            and best[1].get("source") == "owned"
            and best_owned is not None
            and _answered(best_owned[1])
            and (best_any[0] - best[0]).total_seconds() <= 90 * 60
        )
        if not shadowed_by_owned:
            reason = str(best_any[1].get("reason") or "").strip()
            if reason:
                out["failing"] = reason[:240]
    return out


_RELOGIN = re.compile(r"needs re-login: `(ai-quotas login [^`]+)`")


def relogin_command(row: dict[str, Any]) -> str | None:
    """The ``ai-quotas login …`` fix an owned sampler wrote into its last row."""
    if row.get("status") == "ok" or row.get("source") != "owned":
        return None
    match = _RELOGIN.search(str(row.get("reason") or ""))
    return match.group(1) if match else None


def source_text(source: dict[str, Any] | None) -> str:
    """``alice@example.com · example-mac``; missing parts are left out."""
    if not source:
        return ""
    parts = [p for p in (source.get("account"), source.get("device")) if p]
    return " · ".join(str(p) for p in parts)


def primary_only(
    rows: Iterable[dict[str, Any]], reference: Iterable[dict[str, Any]] = ()
) -> list[dict[str, Any]]:
    """Rows of each provider's primary account; ``reference`` (e.g. the quota
    samples) helps pick the primary for reset-credit rows."""
    materialized = list(rows)
    primaries = primary_accounts([*reference, *materialized])
    return split_accounts(materialized, primaries)[0]
