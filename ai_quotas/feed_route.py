"""Telegram reports go to the quiet «AI quotas» channel instead of Calmmage bot, when it is set up.

Petr, 8 Dec 2026: «instead of sending the reports through Calmmage bot … create a new channel. To the
channel, send only one post a week, and then everything else, notifications and stuff, are comments to
that post» · «make sure to not overwhelm me». The channel's one post a week is the Weekly availability
squares (his «Monday morning snapshot» choice); every report that week is a silent comment under it.
Feed mechanics: ``tg_kit.feeds`` (~/calm/framework/tools/tg-kit). No feed configured, no tg_kit or no
token → ``route()`` is None and notify keeps the old Calmmage bot route.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

FEED = "ai-quotas"


def weekly_post(start: datetime) -> tuple[str, bytes | None, bool]:
    """(caption, squares PNG, notify): the one channel post of the week."""
    from ai_quotas import availability
    from ai_quotas.availability_png import availability_png

    accounts, written = availability.load()
    lines = [f"<b>AI quotas · week of {start:%-d %b}</b>"]
    for a in accounts:
        if a.big:
            bars = " · ".join(f"{b.name + ' ' if b.name else ''}{availability.compact(b.tokens)} "
                              f"{availability.percent(b.pct)}" for b in a.bars)
            lines.append(f"{a.name}: {bars}")
    small = [f"{a.name} {availability.percent(a.bars[0].pct)}" for a in accounts if not a.big]
    if small:
        lines.append("Small: " + " · ".join(small))
    lines.append("Daily reports and alerts: comments.")
    return "\n".join(lines), availability_png(accounts, written=written), True


def route() -> Any:
    """tg_kit.feeds.Target for this report, or None (→ the old route)."""
    try:
        from tg_kit import feeds
    except ImportError:
        return None
    conf = feeds.feed(FEED)
    if not conf:
        return None
    from ai_quotas.notify import _calmmage_key, env_or_dotenv

    key = conf.get("token_key") or "CALM_FEEDS_BOT_TOKEN"
    token = env_or_dotenv(key) or _calmmage_key(key) or feeds.token_for(FEED)
    try:
        return feeds.target(FEED, token, anchor=weekly_post)
    except Exception:  # fail-open like the rest of notify: a broken feed falls back to the old route
        return None
