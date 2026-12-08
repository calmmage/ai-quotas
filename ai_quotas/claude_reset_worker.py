"""Read configured Claude accounts' reset inventories from Chrome."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from ai_quotas import config
from ai_quotas.chrome_cleanup import build_chrome_reset_prompt, close_marked_tabs
from ai_quotas.claude_reset_store import inventory, record
from ai_quotas.paths import samples_path

PROJECT = Path(__file__).resolve().parents[1]
READER = PROJECT / "scripts" / "claude-reset-reader"
# Four bounded Accessibility reads and five Apple Events, including tab cleanup.
READER_TIMEOUT = 4 * 45 + 5 * 35 + 15
CHROME_EXT_TIMEOUT = 90
OK_INTERVAL_S = 4 * 60 * 60
ERROR_RETRY_S = 30 * 60


def profiles() -> dict[str, str]:
    return {
        email.lower(): profile for email, profile in config.section("claude_reset_profiles").items()
        if re.fullmatch(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+", email)
        and isinstance(profile, str) and re.fullmatch(r"Default|Profile [0-9]+", profile)
    }


def is_configured(account: str) -> bool:
    return isinstance(account, str) and account.lower() in profiles()


def _chrome_identity(account: str) -> tuple[str, Path]:
    """Find the Claude Code OAuth home and organization for this account."""
    homes = [Path.home() / ".claude.json", *sorted(Path.home().glob(".claude-profiles/*/.claude.json"))]
    for path in homes:
        try:
            info = json.loads(path.read_text()).get("oauthAccount") or {}
            email = str(info.get("emailAddress") or "").strip().lower()
            if email == account:
                return str(UUID(str(info.get("organizationUuid") or ""))), path.parent
        except (OSError, KeyError, ValueError, TypeError):
            continue
    raise ValueError(f"No Claude Code OAuth profile configured for {account}.")


def _parse_grant_item(item: object, seen_ids: set[str]) -> tuple[str, str, str, int] | None:
    if not isinstance(item, dict):
        raise ValueError("Invalid Claude grant entry.")
    grant_id = item.get("id")
    if not isinstance(grant_id, str) or not grant_id or grant_id in seen_ids:
        raise ValueError("Invalid or duplicate Claude grant.")
    seen_ids.add(grant_id)
    left = item.get("resets_left")
    if type(left) is not int or left < 0:
        raise ValueError("Unknown Claude grant balance.")
    if left == 0:
        return None
    if item.get("paused") is not False or item.get("usable_now") is not True:
        raise ValueError(f"Claude has {left} remaining on a grant currently unavailable to redeem.")
    clears = item.get("clears")
    if item.get("type") == "weekly" and isinstance(clears, list) and "seven_day" in clears:
        title, scope = "Weekly reset", "week"
    elif clears == ["seven_day_overage_included"] and "fable" in str(item.get("label", "")).casefold():
        title, scope = "Fable reset", "week_fable"
    else:
        raise ValueError("Claude reported an unrecognized reset scope.")
    expires = datetime.fromisoformat(str(item["ends_at"]).replace("Z", "+00:00"))
    if expires.utcoffset() is None:
        raise ValueError("Claude reported a deadline without a time zone.")
    return title, scope, expires.isoformat(), left


def parse_cedar_ember(account: str, listing: dict) -> dict:
    """Strictly validate a cedar_ember payload into reset inventory groups."""
    if not isinstance(listing, dict) or not isinstance(listing.get("eligible"), bool):
        raise ValueError("Claude returned a partial reset inventory (eligibility missing).")
    grants = listing.get("grants")
    if not isinstance(grants, list):
        raise ValueError("Claude returned an invalid reset grant list.")
    counts: Counter[tuple[str, str, str]] = Counter()
    seen_ids: set[str] = set()
    for item in grants:
        parsed = _parse_grant_item(item, seen_ids)
        if parsed is not None:
            title, scope, expires_iso, left = parsed
            counts[title, scope, expires_iso] += left
    total = sum(counts.values())
    if total and not listing["eligible"]:
        raise ValueError("Claude displays remaining grants but marks the organization ineligible.")
    groups = [
        dict(title=title, scope=scope, expires_at=expires, count=count)
        for (title, scope, expires), count in sorted(counts.items())
    ]
    return {
        "account": account,
        "groups": groups,
        "total": total,
        "observed_at": datetime.now(UTC).isoformat(),
    }


def _extract_inventory(text: str, org: str) -> dict | None:
    decoder = json.JSONDecoder()
    inventory = None
    for match in re.finditer(r"\{", text):
        try:
            candidate, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if candidate.get("organization") == org and ("usage" in candidate or "visible" in candidate):
            inventory = candidate
    return inventory


def _claude_bin() -> str | None:
    return shutil.which("claude") or (
        str(Path.home() / ".local" / "bin" / "claude")
        if (Path.home() / ".local" / "bin" / "claude").exists()
        else None
    )


def _visible_inventory(account: str, listing: dict) -> dict:
    total, groups = listing.get("total"), listing.get("groups")
    if type(total) is not int or total < 0 or not isinstance(groups, list):
        raise ValueError("Claude did not display a verified total for limit resets.")
    scopes = {"Weekly reset": "week", "Fable reset": "week_fable"}
    verified = []
    for group in groups:
        if not isinstance(group, dict) or group.get("title") not in scopes:
            raise ValueError("Claude displayed an unrecognized reset group.")
        title, count, expires = (group.get(key) for key in ("title", "count", "expires_at"))
        if type(count) is not int or count < 1 or not isinstance(expires, str):
            raise ValueError("Claude did not display the quantity and expiry for each reset group.")
        verified.append(dict(title=title, scope=scopes[title], count=count, expires_at=expires))
    if sum(group["count"] for group in verified) != total:
        raise ValueError("Claude's reset groups do not add up to its displayed total.")
    return dict(account=account, groups=verified, total=total, observed_at=datetime.now(UTC).isoformat())


def chrome_extension_read(account: str) -> dict:
    """Read resets using the Claude in Chrome connection for this OAuth account."""
    claude_bin = _claude_bin()
    if not claude_bin:
        raise ValueError("Claude CLI is not installed for Chrome extension reads.")
    org, cli_home = _chrome_identity(account)
    marker = f"ai-quotas-reset-{uuid4()}"
    prompt = build_chrome_reset_prompt(org, marker)
    calm = Path.home() / "calm"
    env = {
        key: os.environ[key]
        for key in ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "AI_QUOTAS_CONFIG")
        if key in os.environ
    }
    if cli_home != Path.home():
        env["CLAUDE_CONFIG_DIR"] = str(cli_home)
    env["PATH"] = f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/local/bin:{os.defpath}"
    try:
        proc = subprocess.run(
            [
                claude_bin, "--chrome", "--model", "haiku",
                "-p", prompt,
                "--allowedTools", "mcp__claude-in-chrome__*",
                "--no-session-persistence", "--output-format", "text", "--max-turns", "15",
            ],
            cwd=calm if calm.is_dir() else PROJECT,
            env=env,
            capture_output=True,
            text=True,
            timeout=CHROME_EXT_TIMEOUT,
            check=False,
        )
    finally:
        close_marked_tabs(marker)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip().splitlines()
        raise ValueError(err[-1][:300] if err else f"claude --chrome exited ({proc.returncode})")
    payload = _extract_inventory(proc.stdout, org)
    if payload is None:
        raise ValueError(f"Claude in Chrome could not verify the browser account for {account}.")
    if isinstance(payload.get("visible"), dict):
        return _visible_inventory(account, payload["visible"])
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        raise ValueError(f"Claude in Chrome could not verify the reset inventory for {account}.")
    return parse_cedar_ember(account, usage)


def read_page(account: str) -> dict:
    """Fallback reader using Apple Events + macOS Accessibility helper script."""
    profile = profiles()[account]
    command = [str(READER), account, profile]
    profile_name = config.section("claude_reset_profile_names").get(profile)
    if profile_name:
        command.extend(["--profile-name", profile_name])
    result = subprocess.run(command, capture_output=True,
                            text=True, timeout=READER_TIMEOUT, check=False)
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        raise ValueError(lines[-1][:400] if lines else "Chrome did not return a reset inventory")
    listing = json.loads(result.stdout)
    if not isinstance(listing, dict) or listing.get("account") != account:
        raise ValueError("The Chrome reader could not verify the requested Claude account")
    groups = listing.get("groups")
    if not isinstance(groups, list) or not all(
        isinstance(g, dict) and type(g.get("count")) is int and g["count"] > 0 for g in groups
    ):
        raise ValueError("The Chrome reset listing is incomplete")
    if type(listing.get("total")) is not int or sum(g["count"] for g in groups) != listing["total"]:
        raise ValueError("The reset quantities differ from Claude's displayed total")
    listing["observed_at"] = datetime.now(UTC).isoformat()
    return listing


def agent_read(account: str) -> dict:
    """Read resets via Claude-in-Chrome first, falling back to the Accessibility reader."""
    ext_err = ""
    try:
        return chrome_extension_read(account)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        ext_err = str(exc)
    try:
        return read_page(account)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        raise ValueError(f"{ext_err} ({exc})" if ext_err else str(exc) or "Chrome reset check failed") from None


def _is_due(last: dict, now: datetime) -> bool:
    if not last.get("attempted_at"):
        return True
    age = (now - datetime.fromisoformat(last["attempted_at"])).total_seconds()
    if age <= 0:
        return False
    interval = OK_INTERVAL_S if last.get("status") == "ok" else ERROR_RETRY_S
    return age >= interval


def _record_result(account: str, data: dict, target: Path) -> dict:
    observed_at = datetime.fromisoformat(data["observed_at"]) if "observed_at" in data else None
    return record(account, data["groups"], path=target, observed_at=observed_at)


def check(account: str, *, scheduled: bool = False, force: bool = False, path: Path | None = None) -> dict:
    if not is_configured(account):
        raise ValueError("No Chrome profile configured for this account")
    import fcntl  # macOS browser worker; static dashboards also build on Windows

    account = account.lower()
    target = samples_path(path)
    started = datetime.now(UTC)
    # Serialize Chrome across the dashboard and the sampler, including different
    # profiles. A concurrent check of this account reuses the committed result.
    with target.with_name(target.name + ".chrome.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        last = inventory(account, target)
        if last.get("attempted_at"):
            age = (started - datetime.fromisoformat(last["attempted_at"])).total_seconds()
            if not force and age <= 0:
                return last
            if scheduled and not force and not _is_due(last, started):
                return last
        try:
            data = read_page(account) if (scheduled and force) else agent_read(account)
            return _record_result(account, data, target)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
            return record(account, [], error=str(exc) or "Chrome reset check failed", path=target)


def check_all(*, scheduled: bool = False, force: bool = True, path: Path | None = None) -> dict[str, dict]:
    """Refresh all configured Claude accounts in one coordinated pass."""
    import fcntl

    target = samples_path(path)
    configured = list(profiles())
    if not configured:
        return {}
    started = datetime.now(UTC)
    out: dict[str, dict] = {}
    with target.with_name(target.name + ".chrome.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        due = []
        for account in configured:
            last = inventory(account, target)
            if not force and scheduled and not _is_due(last, started):
                out[account] = last
            else:
                due.append(account)
        for account in due:
            try:
                out[account] = _record_result(account, agent_read(account), target)
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
                out[account] = record(account, [], error=str(exc) or "Chrome reset check failed", path=target)
    return out


def check_due(path: Path) -> None:
    try:
        results = check_all(scheduled=True, force=False, path=path)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"  Claude reset check failed: {exc}", file=sys.stderr)
        return
    for account, result in results.items():
        print(
            f"  Claude resets {account}: {result['status']} "
            f"{result.get('error') or result['checked_at']}",
            file=sys.stderr,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account", help="Claude email or 'all'")
    parser.add_argument("--capture", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if args.account.lower() == "all":
        results = check_all(force=True)
        print(json.dumps(results))
        return int(all(bool(r.get("error")) for r in results.values()) and bool(results))
    if not is_configured(args.account):
        parser.error("account has no configured Chrome profile")
    if args.capture:
        try:
            result = read_page(args.account)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            result = {"error": str(exc)}
        tmp = args.capture.with_suffix(".tmp")
        tmp.write_text(json.dumps(result))
        tmp.replace(args.capture)
    else:
        result = check(args.account, force=args.force)
    print(json.dumps(result))
    return int(bool(result.get("error")))


if __name__ == "__main__":
    sys.exit(main())
