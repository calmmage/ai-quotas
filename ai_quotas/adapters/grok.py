"""Grok (xAI Build CLI) quota adapter.

Source:
  GET https://cli-chat-proxy.grok.com/v1/billing?format=credits  → weekly %
  (format=full still returns monthlyLimit, but Grok no longer enforces it — not collected.)

Auth: AI_QUOTAS_GROK_AUTH_FILE, AI_QUOTAS_GROK_HOME/auth.json, or ~/.grok/auth.json.
The caller's GROK_HOME is never inherited (a terminal may point it at another
login); name a different home explicitly with AI_QUOTAS_GROK_HOME.
Rows carry ``account``: the email stored with the OIDC entry that was used.
Uses the OIDC entry `key` (Bearer). If expired, refresh via
https://auth.x.ai/oauth2/token with the stored refresh_token + oidc_client_id.
A successful refresh is written back to the same auth file (refresh tokens
rotate). If refresh fails, a stale same-account copy is healed from the live
CLI file ~/.grok/auth.json. Different accounts are never mixed.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from ai_quotas.accounts import normalize_account
from ai_quotas.notify import env_or_dotenv
from ai_quotas.reset_credits import credit_row, error_row, none_row

AUTH_PATH = Path.home() / ".grok" / "auth.json"
BILLING_URL = "https://cli-chat-proxy.grok.com/v1/billing"
TOKEN_URL = "https://auth.x.ai/oauth2/token"
PROVIDER = "grok"
UA = "ai-quotas/grok"
# Live Grok CLI login. `grok login` writes here even when the sampler is
# pointed at a copied AI_QUOTAS_GROK_HOME / AI_QUOTAS_GROK_AUTH_FILE.
LIVE_CLI_AUTH = Path.home() / ".grok" / "auth.json"
HEAL_TIP = (
    "Grok auth is stale. In a terminal run: grok login   "
    "then: uv run ai-quotas grok-fix   "
    "(login refreshes ~/.grok/auth.json; grok-fix copies that login into "
    "AI_QUOTAS_GROK_AUTH_FILE when it is a same-account stale copy)"
)


def _row(
    ts: str,
    *,
    window: str,
    used_percent: float | None,
    resets_at: str | None = None,
    plan: str | None = None,
    status: str = "ok",
    reason: str | None = None,
    limit: int | None = None,
    used: int | None = None,
) -> dict[str, Any]:
    return {
        "ts": ts,
        "provider": PROVIDER,
        "window": window,
        "used_percent": used_percent,
        "resets_at": resets_at,
        "plan": plan,
        "status": status,
        "reason": reason,
        "limit": limit,
        "used": used,
    }


def _fail(ts: str, status: str, reason: str) -> list[dict[str, Any]]:
    return [
        _row(
            ts,
            window="unknown",
            used_percent=None,
            status=status,
            reason=reason,
        )
    ]


def _parse_expires_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def auth_path() -> Path:
    """Honor an explicit auth file or the CLI's configured home; never copy keys."""
    override = env_or_dotenv("AI_QUOTAS_GROK_AUTH_FILE")
    if override:
        return Path(override).expanduser()
    home = env_or_dotenv("AI_QUOTAS_GROK_HOME")
    return Path(home).expanduser() / "auth.json" if home else AUTH_PATH


def _missing_reason(path: Path) -> str:
    """Name the setting that points at a missing file; a moved override is the usual cause."""
    for name in ("AI_QUOTAS_GROK_AUTH_FILE", "AI_QUOTAS_GROK_HOME"):
        if env_or_dotenv(name):
            return f"missing auth file: {path} (set by {name}; unset it to use {AUTH_PATH})"
    return f"missing auth file: {path} (run grok login)"


def _refresh_access_token(entry: dict[str, Any]) -> dict[str, Any]:
    refresh = entry.get("refresh_token")
    client_id = entry.get("oidc_client_id")
    if not refresh or not client_id:
        raise RuntimeError("missing refresh_token or oidc_client_id for grok OIDC refresh")
    body = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": client_id,
        }
    ).encode()
    req = urllib.request.Request(
        TOKEN_URL,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": UA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read(200).decode("utf-8", "replace")
        raise RuntimeError(f"OIDC refresh HTTP {exc.code}: {detail[:160]}") from exc
    if not isinstance(data, dict) or not data.get("access_token"):
        raise RuntimeError("OIDC refresh returned no access_token")
    return data


def _auth_identity(entry: dict[str, Any]) -> tuple[Any, Any, Any]:
    return entry.get("user_id"), entry.get("principal_id"), entry.get("email")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    # Write through symlinks (kit homes link auth.json to ~/.grok). Replacing the
    # link would fork a private copy that goes stale on the next rotation.
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _load_auth_file(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text())
    if not isinstance(raw, dict) or not raw:
        raise RuntimeError(f"empty or invalid auth file: {path}")
    return raw


def _entry_key_and_value(raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    key, entry = next(iter(raw.items()))
    if not isinstance(entry, dict):
        raise RuntimeError("auth entry is not an object")
    return str(key), entry


def refreshed_auth(raw: dict[str, Any], entry_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    """auth.json content after an OIDC refresh (rotated tokens + new expiry)."""
    entry = dict(raw[entry_key])
    entry["key"] = payload["access_token"]
    if payload.get("refresh_token"):
        entry["refresh_token"] = payload["refresh_token"]
    expires_in = payload.get("expires_in")
    if expires_in is not None:
        try:
            seconds = int(expires_in)
        except (TypeError, ValueError):
            seconds = None
        if seconds and seconds > 0:
            entry["expires_at"] = (
                datetime.now(timezone.utc) + timedelta(seconds=seconds)
            ).isoformat().replace("+00:00", "Z")
    raw = dict(raw)
    raw[entry_key] = entry
    return raw


def _persist_refresh(path: Path, raw: dict[str, Any], entry_key: str, payload: dict[str, Any]) -> None:
    """Write rotated OIDC tokens back. Not doing this burns the grok CLI login."""
    raw = refreshed_auth(raw, entry_key, payload)
    _atomic_write_bytes(path, (json.dumps(raw, indent=2) + "\n").encode())


def _maybe_heal_from_live_cli(configured: Path) -> str | None:
    """Copy ~/.grok/auth.json onto a stale same-account copy. Never mix accounts.

    Returns a short reason when a copy happened, else None.
    """
    live = LIVE_CLI_AUTH
    try:
        if configured.resolve() == live.resolve():
            return None
    except OSError:
        return None
    if not live.is_file():
        return None
    try:
        configured_raw = _load_auth_file(configured)
        _, configured_entry = _entry_key_and_value(configured_raw)
        live_raw = _load_auth_file(live)
        _, live_entry = _entry_key_and_value(live_raw)
    except Exception:
        return None
    if _auth_identity(configured_entry) != _auth_identity(live_entry):
        return None
    if not all(_auth_identity(configured_entry)):
        return None
    live_exp = _parse_expires_at(live_entry.get("expires_at"))
    configured_exp = _parse_expires_at(configured_entry.get("expires_at"))
    now = datetime.now(timezone.utc)
    live_fresh = live_exp is None or live_exp > now
    configured_stale = configured_exp is not None and configured_exp <= now
    live_newer = (
        live_exp is not None
        and configured_exp is not None
        and live_exp > configured_exp
    )
    if not (live_fresh and (configured_stale or live_newer)):
        return None
    _atomic_write_bytes(configured, live.read_bytes())
    return f"copied live CLI auth ({live}) onto stale same-account copy ({configured})"


def _load_auth_entry(path: Path | None = None) -> dict[str, Any]:
    raw = _load_auth_file(path or auth_path())
    _, entry = _entry_key_and_value(raw)
    return entry


def _auth_account(path: Path | None = None) -> str | None:
    """Email stored with the OIDC entry in the configured auth file."""
    try:
        return normalize_account(_load_auth_entry(path).get("email"))
    except Exception:
        return None


def _get_access_token(*, _healed: bool = False) -> str:
    path = auth_path()
    raw = _load_auth_file(path)
    entry_key, entry = _entry_key_and_value(raw)
    token = entry.get("key")
    if not token:
        raise RuntimeError("no access token (`key`) in configured Grok auth file")
    exp = _parse_expires_at(entry.get("expires_at"))
    now = datetime.now(timezone.utc)
    # Refresh ~2 minutes early
    if exp is None or exp > now + timedelta(minutes=2):
        return str(token)
    try:
        payload = _refresh_access_token(entry)
        _persist_refresh(path, raw, entry_key, payload)
        return str(payload["access_token"])
    except Exception as refresh_exc:
        if not _healed:
            copied = _maybe_heal_from_live_cli(path)
            if copied:
                return _get_access_token(_healed=True)
        raise RuntimeError(f"{refresh_exc}. {HEAL_TIP}") from refresh_exc


def auth_status() -> dict[str, Any]:
    """Offline diagnosis. Never prints tokens."""
    path = auth_path()
    info: dict[str, Any] = {
        "auth_file": str(path),
        "exists": path.is_file(),
        "live_cli_auth": str(LIVE_CLI_AUTH),
        "live_cli_exists": LIVE_CLI_AUTH.is_file(),
        "expired": None,
        "expires_at": None,
        "heal_tip": HEAL_TIP,
        "ok": False,
        "reason": None,
    }
    if not path.is_file():
        info["reason"] = _missing_reason(path)
        return info
    try:
        raw = _load_auth_file(path)
        _, entry = _entry_key_and_value(raw)
    except Exception as exc:
        info["reason"] = str(exc)
        return info
    exp = _parse_expires_at(entry.get("expires_at"))
    info["expires_at"] = entry.get("expires_at")
    info["expired"] = exp is not None and exp <= datetime.now(timezone.utc)
    info["has_key"] = bool(entry.get("key"))
    info["has_refresh"] = bool(entry.get("refresh_token"))
    if not entry.get("key"):
        info["reason"] = "no access token (`key`)"
        return info
    if info["expired"]:
        info["reason"] = "access token expired"
        return info
    info["ok"] = True
    return info


def diagnose_and_heal() -> dict[str, Any]:
    """Heal if possible, then report. Network only for OIDC refresh / billing."""
    report = auth_status()
    path = auth_path()
    heals: list[str] = []
    if path.is_file():
        copied = _maybe_heal_from_live_cli(path)
        if copied:
            heals.append(copied)
            report = auth_status()
    report["heals"] = heals
    if report.get("expired") and path.is_file():
        try:
            raw = _load_auth_file(path)
            entry_key, entry = _entry_key_and_value(raw)
            payload = _refresh_access_token(entry)
            _persist_refresh(path, raw, entry_key, payload)
            heals.append("persisted OIDC refresh into configured auth file")
            report = auth_status()
            report["heals"] = heals
        except Exception as exc:
            report["ok"] = False
            report["reason"] = str(exc)
            report["heals"] = heals
            report["heal_tip"] = HEAL_TIP
            return report
    if report.get("ok"):
        ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        rows = snapshot(ts)
        report["sample"] = [
            {k: r.get(k) for k in ("window", "status", "reason", "used_percent")}
            for r in rows
        ]
        report["ok"] = any(r.get("status") == "ok" for r in rows)
        if not report["ok"]:
            reasons = [r.get("reason") for r in rows if r.get("reason")]
            report["reason"] = "; ".join(str(x) for x in reasons if x) or "sample produced no ok rows"
            report["heal_tip"] = HEAL_TIP
    return report


def _http_get_json(url: str, token: str) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": UA,
            "x-grok-client-mode": "cli",
            "x-grok-client-version": "ai-quotas",
            "x-grok-client-identifier": "ai-quotas",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode())


def _force_refresh_token() -> str:
    path = auth_path()
    raw = _load_auth_file(path)
    entry_key, entry = _entry_key_and_value(raw)
    payload = _refresh_access_token(entry)
    _persist_refresh(path, raw, entry_key, payload)
    return str(payload["access_token"])


def _http_get_json_retry(
    url: str, token: str, force_refresh: Callable[[], str] | None = None
) -> tuple[str, dict[str, Any]]:
    try:
        return token, _http_get_json(url, token)
    except urllib.error.HTTPError as exc:
        if exc.code not in (401, 403):
            raise
        token = (force_refresh or _force_refresh_token)()
        return token, _http_get_json(url, token)


def _to_local_iso(value: str | None) -> str | None:
    """Pass through server ISO timestamps; leave null if unparsable."""
    if not value:
        return None
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value
    except ValueError:
        return value


def _week_row(ts: str, config: dict[str, Any]) -> dict[str, Any]:
    # Prefer product-specific GrokBuild %, fall back to top-level creditUsagePercent.
    percent = config.get("creditUsagePercent")
    for product in config.get("productUsage") or []:
        if isinstance(product, dict) and product.get("product") == "GrokBuild":
            if product.get("usagePercent") is not None:
                percent = product["usagePercent"]
            break
    period = config.get("currentPeriod") or {}
    if percent is None and period.get("end"):
        # proto3 JSON omits zero values: after each weekly reset the field is
        # absent until usage reaches 1% (seen at the 24 Sep and 1 Oct resets).
        percent = 0
    if percent is None:
        return _row(
            ts,
            window="week",
            used_percent=None,
            status="unavailable",
            reason="billing credits response missing creditUsagePercent",
        )
    resets_at = _to_local_iso(period.get("end") or config.get("billingPeriodEnd"))
    return _row(
        ts,
        window="week",
        used_percent=float(percent),
        resets_at=resets_at,
        plan=None,
        status="ok",
        reason=None,
    )


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated varint")
        byte = buf[i]
        i += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, i


def _proto_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    """Flat wire-format walk: [(field, wire_type, value)]; bytes stay bytes."""
    out: list[tuple[int, int, Any]] = []
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        field, wt = key >> 3, key & 7
        if wt == 0:
            val, i = _varint(buf, i)
        elif wt == 1:
            val, i = buf[i : i + 8], i + 8
        elif wt == 2:
            ln, i = _varint(buf, i)
            val, i = buf[i : i + ln], i + ln
        elif wt == 5:
            val, i = buf[i : i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        out.append((field, wt, val))
    return out


def _timestamp_seconds(blob: bytes) -> int | None:
    for field, wt, val in _proto_fields(blob):
        if field == 1 and wt == 0:
            return int(val)
    return None


def _grpc_web_frames(body: bytes) -> list[tuple[int, bytes]]:
    frames: list[tuple[int, bytes]] = []
    i = 0
    while i + 5 <= len(body):
        flag = body[i]
        ln = int.from_bytes(body[i + 1 : i + 5], "big")
        frames.append((flag, body[i + 5 : i + 5 + ln]))
        i += 5 + ln
    return frames


def parse_remaining_resets(body: bytes) -> tuple[list[dict[str, Any]], str | None]:
    """grpc-web body → ([{id, granted_at, expires_at, extra}], grpc_status)."""
    tokens: list[dict[str, Any]] = []
    grpc_status: str | None = None
    for flag, payload in _grpc_web_frames(body):
        if flag & 0x80:  # trailers
            text = payload.decode("utf-8", "replace")
            for line in text.splitlines():
                if line.lower().startswith("grpc-status:"):
                    grpc_status = line.split(":", 1)[1].strip()
            continue
        for field, wt, val in _proto_fields(payload):
            if field != 10 or wt != 2:
                continue
            tok: dict[str, Any] = {"id": None, "granted_at": None, "expires_at": None, "extra": {}}
            for f2, wt2, v2 in _proto_fields(val):
                if f2 == 10 and wt2 == 2:
                    tok["id"] = v2.decode("utf-8", "replace")
                elif f2 == 20 and wt2 == 2:
                    tok["granted_at"] = _iso_from_seconds(_timestamp_seconds(v2))
                elif f2 == 30 and wt2 == 2:
                    tok["expires_at"] = _iso_from_seconds(_timestamp_seconds(v2))
                else:
                    tok["extra"][str(f2)] = v2.hex() if isinstance(v2, bytes) else v2
            tokens.append(tok)
    return tokens, grpc_status


def _iso_from_seconds(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).isoformat(timespec="seconds")


RESETS_URL = "https://grok.com/prod_mc_billing.ConsumerUiSvc/GetRemainingResets"
GRPC_WEB_EMPTY = b"\x00\x00\x00\x00\x00"


def _fetch_remaining_resets(token: str) -> bytes:
    req = urllib.request.Request(
        RESETS_URL,
        data=GRPC_WEB_EMPTY,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/grpc-web+proto",
            "x-grpc-web": "1",
            "User-Agent": UA,
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


GRANT_KEYS = ("creditGrants", "prepaidGrants", "grants")


def _money_cents(value: Any) -> float | None:
    """Cents from a number or a ``{val}`` object.

    A dict with no ``val`` is a confirmed zero (empty Cent object).
    Anything else unreadable is None — the caller must not invent $0.
    """
    if isinstance(value, dict):
        if "val" not in value:
            return 0.0
        try:
            return float(value["val"])
        except (TypeError, ValueError):
            return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _prepaid_balance_row(ts: str, config: dict[str, Any]) -> dict[str, Any] | None:
    """``config.prepaidBalance`` → one ``credits_balance`` row.

    The key's absence is unknown, not zero. The vendor publishes no expiry
    for this total, so none is invented. Grant lists are separate rows.
    """
    if "prepaidBalance" not in config:
        return None
    cents = _money_cents(config.get("prepaidBalance"))
    if cents is None:
        return _row(
            ts,
            window="credits_balance",
            used_percent=None,
            status="unavailable",
            reason="prepaidBalance present but unreadable",
        )
    row = _row(
        ts,
        window="credits_balance",
        used_percent=None,
        status="ok",
        reason="prepaid credits; vendor publishes no expiry",
    )
    row["remaining"] = cents / 100.0
    row["unit"] = "usd"
    row["expiry"] = "unknown"
    return row


def _grant_cents(item: dict[str, Any]) -> float | None:
    for key in ("remaining", "amount"):
        if key in item:
            return _money_cents(item.get(key))
    if "val" in item:
        return _money_cents(item)
    return None


def _credit_grant_rows(ts: str, config: dict[str, Any]) -> list[dict[str, Any]]:
    """One ``credit_grant`` row per listed grant. No list → nothing.

    An empty list is not a zero balance (the prepaid total covers that).
    ``expires_at`` is copied only when the vendor sent it.
    """
    block = None
    for key in GRANT_KEYS:
        if key in config:
            block = config.get(key)
            break
    if not isinstance(block, list) or not block:
        return []
    rows: list[dict[str, Any]] = []
    for item in block:
        if not isinstance(item, dict):
            continue
        expires = item.get("expires_at") or item.get("expiresAt")
        granted = item.get("granted_at") or item.get("grantedAt")
        expires_at = expires if isinstance(expires, str) and expires else None
        row = _row(
            ts,
            window="credit_grant",
            used_percent=None,
            resets_at=_to_local_iso(expires_at),
            status="ok",
            reason="prepaid grant",
        )
        credit_id = item.get("id") or item.get("credit_id")
        if credit_id:
            row["credit_id"] = str(credit_id)
        cents = _grant_cents(item)
        if cents is not None:
            row["remaining"] = cents / 100.0
            row["unit"] = "usd"
        if isinstance(granted, str) and granted:
            row["granted_at"] = granted
        if expires_at:
            row["expires_at"] = expires_at
        title = item.get("title")
        if title:
            row["title"] = str(title)
        rows.append(row)
    return rows


def _reset_credit_rows(ts: str, token: str) -> list[dict[str, Any]]:
    """Never raises."""
    try:
        body = _fetch_remaining_resets(token)
    except urllib.error.HTTPError as exc:
        detail = exc.read(200).decode("utf-8", "replace")
        return [error_row(ts, PROVIDER, f"GetRemainingResets HTTP {exc.code}: {detail[:160]}")]
    except Exception as exc:
        return [error_row(ts, PROVIDER, f"GetRemainingResets: {exc}")]
    try:
        tokens, grpc_status = parse_remaining_resets(body)
    except Exception as exc:
        return [error_row(ts, PROVIDER, f"GetRemainingResets decode: {exc}")]
    if grpc_status not in (None, "0"):
        return [error_row(ts, PROVIDER, f"GetRemainingResets grpc-status {grpc_status}")]
    rows: list[dict[str, Any]] = []
    for tok in tokens:
        if not tok.get("id"):
            continue
        rows.append(
            credit_row(
                ts,
                PROVIDER,
                credit_id=str(tok["id"]),
                title="Usage limit reset",
                granted_at=tok.get("granted_at"),
                expires_at=tok.get("expires_at"),
                status="available",
                reason="grok.com ConsumerUiSvc/GetRemainingResets",
                scope="week",
            )
        )
    return rows or [none_row(ts, PROVIDER, "GetRemainingResets lists no reset token")]


def _billing_snapshot(
    ts: str, token: str, force_refresh: Callable[[], str] | None = None
) -> list[dict[str, Any]]:
    """Week %, prepaid balance, grants and reset tokens for one access token."""
    rows: list[dict[str, Any]] = []
    try:
        url = f"{BILLING_URL}?format=credits"
        if force_refresh is None:  # keeps the borrowed call shape tests stub
            token, credits = _http_get_json_retry(url, token)
        else:
            token, credits = _http_get_json_retry(url, token, force_refresh)
        cfg = credits.get("config") if isinstance(credits, dict) else None
        if not isinstance(cfg, dict):
            rows.append(
                _row(
                    ts,
                    window="week",
                    used_percent=None,
                    status="unavailable",
                    reason="billing credits response missing config",
                )
            )
        else:
            rows.append(_week_row(ts, cfg))
            prepaid = _prepaid_balance_row(ts, cfg)
            if prepaid is not None:
                rows.append(prepaid)
            rows.extend(_credit_grant_rows(ts, cfg))
    except urllib.error.HTTPError as exc:
        body = exc.read(200).decode("utf-8", "replace")
        rows.append(
            _row(
                ts,
                window="week",
                used_percent=None,
                status="error",
                reason=f"billing credits HTTP {exc.code}: {body[:160]}",
            )
        )
    except Exception as exc:
        rows.append(
            _row(
                ts,
                window="week",
                used_percent=None,
                status="error",
                reason=f"billing credits: {exc}",
            )
        )

    if not rows:
        return _fail(ts, "unavailable", "no billing rows produced")
    rows.extend(_reset_credit_rows(ts, token))
    return rows


def snapshot(ts: str) -> list[dict]:
    """Return grok quota rows. Never raises."""
    try:
        path = auth_path()
        if not path.exists():
            return _fail(ts, "unavailable", _missing_reason(path))
        try:
            token = _get_access_token()
        except Exception as exc:
            return _fail(ts, "error", f"auth/token: {exc}")

        rows = _billing_snapshot(ts, token)
        account = _auth_account()
        for row in rows:
            row["account"] = account
        return rows
    except Exception as exc:
        return _fail(ts, "error", f"unexpected: {exc}")


def snapshot_owned(ts: str, login: Any) -> list[dict[str, Any]]:
    """Rows for an owned login (ai_quotas.owned). Refresh goes through owned.

    Raises owned.NeedsRelogin / OwnedError; owned.snapshot turns them into rows.
    """
    from ai_quotas import owned

    creds = owned.fresh_credentials(login)
    token = owned.access_token(login, creds)
    if not token:
        raise owned.NeedsRelogin(login, "no access token stored")

    def force() -> str:
        fresh = owned.fresh_credentials(login, force=True)
        return owned.access_token(login, fresh) or ""

    rows = _billing_snapshot(ts, token, force)
    account = owned.creds_account(login, creds) or login.account
    for row in rows:
        row["account"] = account
    return rows


if __name__ == "__main__":
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    for row in snapshot(now):
        # Never print tokens; rows are safe.
        print(json.dumps(row, ensure_ascii=False))
