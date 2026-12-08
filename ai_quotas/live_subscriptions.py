"""Live per-account subscription discovery, caching, TTL refresh & sanity checks.

Queries vendor profile/usage endpoints (never hardcoded account assumptions) and caches
normalized subscription records under ``<data_dir>/live-subscriptions.json``. Refreshes
automatically once per day (configurable up to 7 days) or immediately whenever a sanity
check flags a mismatch (plan vs observed quota windows, sign-in tier change, empirical
cost mismatch, or a runtime CLI "Fable requires usage credits" rejection).
"""
from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ai_quotas import subscriptions
from ai_quotas.accounts import normalize_account
from ai_quotas.paths import data_dir

ENV_PATH = "AI_QUOTAS_LIVE_SUBSCRIPTIONS"
ENV_TTL = "AI_QUOTAS_SUBSCRIPTION_TTL_SECONDS"
REFRESH_TTL_SECONDS = 86_400
MAX_TTL_SECONDS = 7 * 86_400


def store_path() -> Path:
    raw = os.environ.get(ENV_PATH)
    return Path(raw).expanduser() if raw else data_dir() / "live-subscriptions.json"


def refresh_ttl_seconds() -> int:
    raw = os.environ.get(ENV_TTL)
    if not raw:
        return REFRESH_TTL_SECONDS
    try:
        return max(300, min(MAX_TTL_SECONDS, int(raw)))
    except ValueError:
        return REFRESH_TTL_SECONDS


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _entry_key(provider: str, account: str) -> str:
    return f"{provider.strip().lower()}:{account.strip().lower()}"


def load_store(path: Path | None = None) -> dict[str, Any]:
    target = path or store_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("accounts"), dict):
            return raw
    except (OSError, ValueError):
        pass
    return {"version": 1, "accounts": {}}


def save_store(store: dict[str, Any], path: Path | None = None) -> Path:
    target = path or store_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target


def derive_claude_plan(profile: dict[str, Any] | None, oauth_fallback: str | None = None) -> str | None:
    """Derive live Claude plan label from GET /api/oauth/profile (fallback to OAuth sign-in)."""
    if not isinstance(profile, dict):
        return oauth_fallback
    org = profile.get("organization") if isinstance(profile.get("organization"), dict) else {}
    acct = profile.get("account") if isinstance(profile.get("account"), dict) else {}
    org_type = str(org.get("organization_type") or "").strip().lower()
    tier = str(org.get("rate_limit_tier") or "").strip()
    sub = ""
    if org_type == "claude_max" or acct.get("has_claude_max"):
        sub = "max"
    elif org_type == "claude_team":
        sub = "team"
    elif org_type == "claude_enterprise":
        sub = "enterprise"
    elif org_type == "claude_pro" or acct.get("has_claude_pro"):
        sub = "pro"
    elif org_type == "claude_free":
        sub = "free"
    elif org_type:
        sub = org_type.removeprefix("claude_")
    parts = [p for p in (sub, tier) if p]
    return "+".join(parts) if parts else oauth_fallback


def _usage_windows(usage_data: dict[str, Any] | None) -> list[str]:
    if not isinstance(usage_data, dict):
        return []
    wins: list[str] = []
    for entry in usage_data.get("limits") or ():
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "").lower()
        if kind == "session":
            wins.append("5h")
        elif kind == "weekly_all":
            wins.append("week")
        elif kind == "weekly_scoped":
            scope = entry.get("scope") if isinstance(entry.get("scope"), dict) else {}
            model = scope.get("model") if isinstance(scope.get("model"), dict) else {}
            name = str(model.get("display_name") or model.get("id") or "scoped").strip().lower()
            slug = "".join(c if c.isalnum() else "_" for c in name).strip("_") or "scoped"
            wins.append(f"week_{slug}")
    for key, win in (("five_hour", "5h"), ("seven_day", "week"), ("seven_day_fable", "week_fable")):
        if isinstance(usage_data.get(key), dict) and win not in wins:
            wins.append(win)
    return sorted(set(wins))


def _extra_credits_status(usage_data: dict[str, Any] | None) -> tuple[bool, str | None, bool]:
    """Return (extra_enabled, credits_can_pay, extra_credits_funded)."""
    if not isinstance(usage_data, dict):
        return False, None, False
    spend = usage_data.get("spend") if isinstance(usage_data.get("spend"), dict) else None
    extra = usage_data.get("extra_usage") if isinstance(usage_data.get("extra_usage"), dict) else None
    block = spend or extra
    if not isinstance(block, dict):
        return False, None, False
    enabled = bool(block.get("enabled") if "enabled" in block else block.get("is_enabled"))
    can_pay = str(block.get("credits_can_pay") or "").strip().lower() or None
    disabled = block.get("disabled_reason")
    funded = bool(enabled and not disabled and can_pay == "yes")
    if not funded and enabled and not disabled and can_pay != "no":
        limit = block.get("monthly_limit") or (block.get("limit") or {}).get("amount_minor")
        used = block.get("used_credits") or (block.get("used") or {}).get("amount_minor") or 0
        try:
            funded = limit is not None and float(limit) > float(used)
        except (TypeError, ValueError):
            funded = False
    return enabled, can_pay, funded


def derive_claude_fable_status(
    profile: dict[str, Any] | None,
    usage_data: dict[str, Any] | None,
    monthly_usd: float | None,
) -> dict[str, Any]:
    """Determine live Fable eligibility from usage limits, credits, and subscription price."""
    windows = _usage_windows(usage_data)
    has_week_fable = "week_fable" in windows
    extra_enabled, can_pay, funded = _extra_credits_status(usage_data)
    is_low_tier = monthly_usd is not None and monthly_usd <= 20.0
    fable_included = bool(has_week_fable and not is_low_tier)
    fable_available = bool(has_week_fable or funded)
    return {
        "windows_present": windows,
        "fable_included": fable_included,
        "fable_available": fable_available,
        "extra_usage_enabled": extra_enabled,
        "credits_can_pay": can_pay,
        "extra_credits_funded": funded,
    }


def check_sanity(
    record: dict[str, Any] | None,
    *,
    observed_windows: set[str] | list[str] | None = None,
    oauth_plan: str | None = None,
    panel_monthly_usd: float | None = None,
    cost_sanity_status: str | None = None,
) -> list[str]:
    """Return non-empty sanity warning codes whenever cached subscription data looks stale."""
    if not isinstance(record, dict):
        return ["missing_record"]
    warnings: list[str] = []
    wins = set(observed_windows or ())
    if wins:
        has_week = "week" in wins
        has_fable = "week_fable" in wins
        if (
            record.get("fable_available") is True
            and not record.get("extra_credits_funded")
            and has_week
            and not has_fable
        ):
            warnings.append("fable_window_missing_for_fable_plan")
        if record.get("fable_available") is False and has_fable:
            warnings.append("fable_window_present_on_no_fable_plan")
    if (
        oauth_plan
        and record.get("oauth_signin_plan")
        and subscriptions.normalize_plan(oauth_plan) != subscriptions.normalize_plan(record["oauth_signin_plan"])
    ):
        warnings.append("oauth_signin_tier_changed")
    rec_usd = record.get("monthly_usd")
    if panel_monthly_usd is not None and rec_usd is not None and abs(float(panel_monthly_usd) - float(rec_usd)) > 1.0:
        warnings.append("panel_price_mismatch")
    if cost_sanity_status == "proportion_mismatch":
        warnings.append("empirical_cost_proportion_mismatch")
    return warnings


def is_stale(record: dict[str, Any] | None, *, now_epoch: float | None = None, ttl: int | None = None) -> bool:
    if not isinstance(record, dict):
        return True
    refreshed = record.get("refreshed_epoch")
    if not isinstance(refreshed, (int, float)):
        return True
    now = time.time() if now_epoch is None else now_epoch
    return (now - float(refreshed)) >= (refresh_ttl_seconds() if ttl is None else ttl)


def record_from_claude_probe(
    email: str | None,
    profile: dict[str, Any] | None,
    usage_data: dict[str, Any] | None,
    *,
    oauth_plan: str | None = None,
    ts: str | None = None,
    refresh_reason: str = "sampler",
    path: Path | None = None,
) -> dict[str, Any] | None:
    """Persist one live Claude profile + usage snapshot to ``live-subscriptions.json``."""
    acct = normalize_account(email)
    if not acct:
        return None
    live_plan = derive_claude_plan(profile, oauth_plan)
    resolved = subscriptions.resolve("claude", live_plan)
    monthly_usd = resolved.get("monthly_usd")
    fable = derive_claude_fable_status(profile, usage_data, monthly_usd)
    org = profile.get("organization") if isinstance(profile, dict) and isinstance(profile.get("organization"), dict) else {}
    rec: dict[str, Any] = {
        "provider": "claude",
        "account": acct,
        "plan": live_plan,
        "label": resolved.get("label") or live_plan or "Unknown",
        "organization_type": org.get("organization_type"),
        "rate_limit_tier": org.get("rate_limit_tier"),
        "plan_display_name": org.get("plan_display_name"),
        "subscription_status": org.get("subscription_status"),
        "monthly_usd": monthly_usd,
        "oauth_signin_plan": oauth_plan,
        "refreshed_at": ts or _now_iso(),
        "refreshed_epoch": round(time.time(), 3),
        "refresh_reason": refresh_reason,
        **fable,
    }
    rec["sanity_warnings"] = check_sanity(rec, observed_windows=fable["windows_present"])
    store = load_store(path)
    store["accounts"][_entry_key("claude", acct)] = rec
    save_store(store, path)
    return rec


def load_for_account(provider: str, account: str | None, *, path: Path | None = None) -> dict[str, Any] | None:
    acct = normalize_account(account)
    if not acct:
        return None
    rec = load_store(path).get("accounts", {}).get(_entry_key(provider, acct))
    return rec if isinstance(rec, dict) else None


def _collect_claude_tokens() -> list[tuple[str, str | None, str | None, str | None]]:
    """Return [(token, email_hint, oauth_plan, source)] read-only without rotating CLI tokens."""
    from ai_quotas import owned
    from ai_quotas.adapters import claude as claude_adapter

    found: list[tuple[str, str | None, str | None, str | None]] = []
    seen_tokens: set[str] = set()
    logins, _ = owned.discover()
    for login in logins:
        if login.provider != "claude":
            continue
        try:
            creds = owned.fresh_credentials(login)
            token = owned.access_token(login, creds)
            oauth = creds.get("claudeAiOauth") if isinstance(creds.get("claudeAiOauth"), dict) else {}
            if token and token not in seen_tokens:
                seen_tokens.add(token)
                found.append((token, login.account, claude_adapter._plan_label(oauth), f"owned:{login.name}"))
        except Exception:
            continue
    try:
        oauth = claude_adapter._load_oauth()
        tok = oauth.get("accessToken")
        if tok and not claude_adapter._token_expired(oauth) and str(tok) not in seen_tokens:
            seen_tokens.add(str(tok))
            found.append((str(tok), None, claude_adapter._plan_label(oauth), "default"))
    except Exception:
        pass
    for home in claude_adapter.claude_homes():
        oauth = claude_adapter._home_oauth(home)
        tok = oauth.get("accessToken") if isinstance(oauth, dict) else None
        if tok and not claude_adapter._token_expired(oauth) and str(tok) not in seen_tokens:
            seen_tokens.add(str(tok))
            found.append((str(tok), claude_adapter.home_email(home), claude_adapter._plan_label(oauth), f"home:{home.name}"))
    return found


def refresh_claude_subscriptions(
    *,
    force: bool = False,
    reason: str = "ttl",
    path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Refresh Claude live subscription records for all locally authenticated accounts."""
    from ai_quotas.adapters import claude as claude_adapter

    store = load_store(path)
    updated: dict[str, dict[str, Any]] = {}
    seen_accounts: set[str] = set()
    for token, hint_email, oauth_plan, _source in _collect_claude_tokens():
        acct_hint = normalize_account(hint_email)
        existing = store["accounts"].get(_entry_key("claude", acct_hint)) if acct_hint else None
        if (
            not force
            and acct_hint
            and existing
            and not is_stale(existing)
            and not check_sanity(existing, oauth_plan=oauth_plan)
        ):
            seen_accounts.add(acct_hint)
            updated[acct_hint] = existing
            continue
        if acct_hint and acct_hint in seen_accounts:
            continue
        try:
            profile_email, profile = claude_adapter._fetch_profile(token)
            usage_data = claude_adapter._fetch_usage(token)
        except Exception:
            continue
        email = profile_email or acct_hint
        if not email or email in seen_accounts:
            continue
        rec = record_from_claude_probe(
            email, profile, usage_data, oauth_plan=oauth_plan, refresh_reason=reason, path=path
        )
        if rec:
            seen_accounts.add(email)
            updated[email] = rec
    return updated
