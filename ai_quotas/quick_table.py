"""Immediate per-account view of stored provider observations; no collection."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys

from ai_quotas import core
from ai_quotas.accounts import account_of
from ai_quotas.claude_reset_store import inventory_from_rows
from ai_quotas.reset_credits import summarize
from ai_quotas.storage import load_reset_credits


# Keep one account row. Claude’s model-specific allowance is listed alongside the weekly total.
MAIN_WINDOWS = {"claude": "week", "codex": "week", "grok": "week", "agy": "week_gemini_pro"}
_BOLD = "\033[1m"
_ACCOUNT_STYLE = _BOLD + "\033[48;2;48;56;68m"  # soft slate background


def _emphasize_account(account: str) -> bool:
    return account.partition("@")[0] == "petr.b.lavrov"


def reading_age(ts: str | None, now: datetime) -> tuple[str, float]:
    parsed = core.parse_ts(ts)
    if parsed is None:
        return "?", float("inf")
    seconds = max(0, (now - parsed.replace(tzinfo=parsed.tzinfo or timezone.utc)).total_seconds())
    if seconds < 60:
        return "now", seconds
    if seconds < 3600:
        return f"{int(seconds // 60)}m", seconds
    if seconds < 86400:
        return f"{int(seconds // 3600)}h", seconds
    return f"{int(seconds // 86400)}d", seconds


def print_quick_table(
    samples: list[dict], *, path: Path, sort_by: str = "period", color: bool | None = None,
) -> int:
    # Import presentation helpers only here: cli imports this module on demand.
    from ai_quotas.cli import (
        ORDER, VENDOR_COLOR, _ANSI_CYAN, _ANSI_DIM, _ANSI_RESET,
        format_credit_balance_line, human_delta, row_title, sort_rows,
    )

    now = datetime.now(timezone.utc)
    named = {r.get("provider") for r in samples if account_of(r)}
    groups: dict[tuple[str, str | None], list[dict]] = {}
    for row in samples:
        provider = str(row.get("provider") or "?")
        account = account_of(row)
        if account is None and provider in named:
            continue  # anonymous legacy rows must not become a third login
        groups.setdefault((provider, account), []).append(row)

    display = []
    for (provider, account), history in sorted(
        groups.items(), key=lambda item: (ORDER.get(item[0][0], 9), item[0][0], item[0][1] or "")
    ):
        shown_before = len(display)
        latest = core.latest_by_key(history)
        main_window = MAIN_WINDOWS.get(provider)
        if main_window is None:
            continue
        rows = [r for r in latest.values() if r.get("window") == main_window]
        newest = max(history, key=lambda r: -reading_age(r.get("ts"), now)[1])
        # A missing retired short window is not an account-wide fetch failure.
        failures = [r for r in history if r.get("window") == "unknown"]
        last_failure = max(failures, key=lambda r: -reading_age(r.get("ts"), now)[1]) if failures else None
        for row in sort_rows(rows, by=sort_by):
            window = str(row.get("window") or "")
            if window in {"unknown", "overage_credits", "credits_balance"}:
                continue
            age, seconds = reading_age(row.get("ts"), now)
            failed = last_failure is not None and reading_age(last_failure.get("ts"), now)[1] < seconds
            reset = core.parse_ts(row.get("resets_at"))
            expired = reset is not None and reset.replace(tzinfo=reset.tzinfo or timezone.utc) <= now
            answered = core.ok_numeric(row)
            state = ("unavailable" if not answered or failed and seconds > core.FALLBACK_OK.total_seconds()
                     else "refresh due" if expired
                     else "stale" if seconds > 45 * 60
                     else "cached/error" if failed else "ok")
            valid = answered and not expired and state != "unavailable"
            used = f"{float(row['used_percent']):.0f}%" if valid else "—"
            left = f"{max(0, 100 - float(row['used_percent'])):.0f}%" if valid else "—"
            reset_text = human_delta(row.get("resets_at")) if valid and reset else "—"
            if reset_text == "0h":
                reset_text = "<1h"
            if provider == "claude":
                scoped = latest.get((provider, "week_fable"))
                scoped_left = "—"
                if valid and scoped and core.ok_numeric(scoped):
                    _, scoped_age = reading_age(scoped.get("ts"), now)
                    if (scoped_age <= core.FALLBACK_OK.total_seconds()
                            and core.hours_until(scoped.get("resets_at"), now) != 0
                            and (not last_failure or reading_age(last_failure.get("ts"), now)[1] >= scoped_age)):
                        scoped_used = max(float(row["used_percent"]), float(scoped["used_percent"]))
                        scoped_left = f"{max(0, 100 - scoped_used):.0f}%"
                state += f" · Fable {scoped_left}"
            title = "Claude Opus" if provider == "claude" else row_title(provider, window)
            display.append((provider, account or "login not reported", title,
                            used, left, reset_text, age, state))
        # A secondary bucket cannot stand in for a missing main quota.
        if len(display) == shown_before:
            age, _ = reading_age(newest.get("ts"), now)
            display.append((provider, account or "login not reported", row_title(provider, main_window),
                            "—", "—", "—", age, "unavailable"))

    if not display:
        print("no quota readings yet — run ai-quotas -r", file=sys.stderr)
        return 1

    account_width = max(7, max(len(r[1]) for r in display))
    title_width = max(5, max(len(r[2]) for r in display))
    state_width = max(12, max(len(r[7]) for r in display))
    color = sys.stdout.isatty() if color is None else color

    def styled(text: str, style: str, *, restore: str = "") -> str:
        return style + text + _ANSI_RESET + restore if color else text

    print("\n  AI SUBSCRIPTION QUOTA · saved readings by account\n")
    remains_header = styled(f"{'remains':>7}", _BOLD + _ANSI_CYAN)
    spent_header = styled(f"{'spent':>5}", _ANSI_DIM)
    print(f"  {'account':<{account_width}}  {'quota':<{title_width}}  {remains_header}  {spent_header}  {'reset in':>8}  {'age':>4}  state")
    print(f"  {'─' * account_width}  {'─' * title_width}  {'─' * 7}  {'─' * 5}  {'─' * 8}  {'─' * 4}  {'─' * 12}")
    for provider, account, title, used, left, reset, age, state in display:
        emphasis = _ACCOUNT_STYLE if color and _emphasize_account(account) else ""
        text = styled(f"{title:<{title_width}}", VENDOR_COLOR.get(provider, ""), restore=emphasis)
        remains = styled(f"{left:>7}", _BOLD + _ANSI_CYAN if left != "—" else _ANSI_DIM, restore=emphasis)
        spent = styled(f"{used:>5}", _ANSI_DIM, restore=emphasis)
        end = _ANSI_RESET if color else ""
        print(f"{emphasis}  {account:<{account_width}}  {text}  {remains}  {spent}  {reset:>8}  {age:>4}  {state:<{state_width}}{end}")

    credits = load_reset_credits(path)
    footers = []
    for (provider, account), history in groups.items():
        if not any(r[0] == provider and r[1] == (account or "login not reported") for r in display):
            continue
        rows = [r for r in credits if r.get("provider") == provider and account_of(r) == account]
        block = summarize(rows).get(provider, {})
        bits = []
        observed = inventory_from_rows(account, rows) if provider == "claude" and account else {}
        if observed.get("attempted_at"):
            if observed["checked_at"]:
                for group in observed["groups"]:
                    expiry = datetime.fromisoformat(group["expires_at"]).astimezone()
                    bits.append(f"{group['count']} × {group['title']} exp {expiry:%d %b %Y %H:%M %Z}")
                if not observed["groups"]:
                    bits.append("0 resets")
                age, _ = reading_age(observed["checked_at"], now)
                bits.append(f"checked {age}" if age == "now" else f"checked {age} ago")
            if observed.get("error"):
                bits.append("check failed: " + observed["error"])
        elif block.get("status") in {"available", "none"}:
            bits.append(f"{int(block.get('available') or 0)} resets")
        balance = format_credit_balance_line(history)
        if balance:
            bits.append(balance.removeprefix("credits: ").removeprefix(provider + " "))
        if bits:
            text = f"  {provider} · {account or 'login not reported'}: {' · '.join(bits)}"
            footers.append(styled(text, _ACCOUNT_STYLE) if _emphasize_account(account or "") else text)
    if footers:
        print()
        print("\n".join(footers))
    print("\n  -r fetch now · --full secondary quotas + burn rates · age = provider observation\n")
    return 0
