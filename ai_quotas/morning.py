"""Morning report: every app's plot plus the alerts since yesterday, once a day.

Petr, 3 Nov 2026: «And i guess send daily a full report - snapshots of all
plots (as well as night/yesterday alerts digest?) in the morning?»
Petr, 13 Nov 2026: «update the daily Telegram notifications to send stacked
plots instead of the single plots and include a meaningful API cost summary and
maybe some API alerts (unused quota, etc.)» — an app with 2+ logins is one
stacked photo (the dashboard's «Stack accounts» view, ``stacked_plot``); a single
login keeps its original plot; the money lines come from ``morning_money``. No
fresh dashboard data → the per-login plots as before, without money lines.

Runs on the job that already sends alerts (``ai-quotas sample`` →
``run_after_sample``), at the first sample after MORNING_HOUR local time and
before MORNING_LAST_HOUR. One album: plots, caption on the first photo.
"""
from __future__ import annotations

import html
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ai_quotas import availability, core
from ai_quotas.accounts import primary_accounts, primary_only
from ai_quotas.alert_plot import PLOT_WINDOWS, plot_png
from ai_quotas.alert_report import format_events_card, read_bundled_events
from ai_quotas.alert_text import app_name, local_tz, login_tag, logins_by_app
from ai_quotas.alerts import load_state, log_path, save_state
from ai_quotas.availability_png import availability_png
from ai_quotas.morning_money import money_section
from ai_quotas.notify import CAPTION_LIMIT, send_card, send_telegram_album
from ai_quotas.paths import samples_path
from ai_quotas.stacked_plot import build_stacks, left_percent, load_panels, stack_png

MORNING_HOUR = 8
MORNING_LAST_HOUR = 13
ORDER = ("claude", "codex", "grok", "agy", "muse")
MAX_PHOTOS = 10


def _hour(name: str, default: int) -> int:
    from ai_quotas.config import section

    value = section("telegram").get(name)
    return value if isinstance(value, int) and 0 <= value <= 23 else default


def _panels(all_samples: list[dict[str, Any]], now: datetime) -> list[tuple[str, str | None]]:
    """(app, login) for every login with a recent reading, primary first."""
    logins = logins_by_app(all_samples, now)
    primaries = primary_accounts(all_samples)
    out: list[tuple[str, str | None]] = []
    for provider in ORDER:
        if provider not in PLOT_WINDOWS:
            continue
        accounts = sorted(logins.get(provider, ()), key=lambda a: (a != primaries.get(provider), a))
        if not accounts and any(r.get("provider") == provider for r in all_samples):
            accounts = [primaries.get(provider)]  # type: ignore[list-item]
        out.extend((provider, account) for account in accounts)
    return out


def _panel_names(all_samples: list[dict[str, Any]], stacks: dict[str, dict[str, Any]],
                 now: datetime) -> list[str]:
    """Names of panels that would render as photos, without drawing PNGs."""
    shown: list[str] = []
    seen_stack: set[str] = set()
    for provider, account in _panels(all_samples, now):
        if provider in seen_stack:
            continue
        if provider in stacks:
            seen_stack.add(provider)
            shown.append(f"{stacks[provider]['title']} stack")
        else:
            shown.append(f"{app_name(provider)} {login_tag(account)}".strip())
    return shown[:MAX_PHOTOS]


def _photos(all_samples: list[dict[str, Any]], stacks: dict[str, dict[str, Any]], now: datetime,
            tz: Any) -> tuple[list[bytes], list[str]]:
    """One stacked photo per multi-login app, the original plot per login otherwise."""
    photos: list[bytes] = []
    shown: list[str] = []
    stacked: set[str] = set()
    for provider, account in _panels(all_samples, now):
        if provider in stacked:
            continue
        if provider in stacks:
            png = stack_png(stacks[provider], now=now, tz=tz)
            if png:
                stacked.add(provider)
                photos.append(png)
                shown.append(f"{stacks[provider]['title']} stack")
                continue
        png = plot_png(all_samples, provider, account, now=now, tz=tz)
        if png:
            photos.append(png)
            shown.append(f"{app_name(provider)} {login_tag(account)}".strip())
    return photos[:MAX_PHOTOS], shown[:MAX_PHOTOS]


def _fresh_apps(all_samples: list[dict[str, Any]], now: datetime, hours: float = 24) -> set[str]:
    """Apps with an ok reading in the last day."""
    out: set[str] = set()
    for row in all_samples:
        if row.get("status") != "ok" or not isinstance(row.get("provider"), str):
            continue
        ts = core.parse_ts(row.get("observed_at") or row.get("ts"))
        if ts is not None and now - ts.replace(tzinfo=ts.tzinfo or UTC) <= timedelta(hours=hours):
            out.add(row["provider"])
    return out


def _left_line(result: dict[str, Any], stacks: dict[str, dict[str, Any]] | None = None,
               recent: set[str] | None = None) -> str:
    """``Claude 75% · Codex 63% · Grok 86%``: all logins (weighted) where stacked, else the primary.

    ``recent``: apps with a current reading; an app silent for days is left out,
    not shown with its last old percentage.
    """
    verdicts = result.get("verdicts") or {}
    bits = []
    for provider in ORDER:
        stack = (stacks or {}).get(provider)
        left = left_percent(stack) if stack else None
        if stack and left is not None:
            bits.append(f"{stack['title']} {max(0, min(100, left))}%")  # the photo's own title
            continue
        if recent is not None and provider not in recent:
            continue
        row = verdicts.get(provider)
        used = row.get("used_percent") if isinstance(row, dict) else None
        if isinstance(used, (int, float)):
            bits.append(f"{app_name(provider)} {max(0, min(100, int(100 - used)))}%")
    return " · ".join(bits)


def _fold_block(rows: list[str]) -> str:
    return "\n<blockquote expandable>" + html.escape("\n".join(rows)) + "</blockquote>"


def format_caption(*, today: datetime, left: str, alerts: list[dict[str, Any]], tz: Any,
                   money: dict[str, list[str]] | None = None) -> str:
    """Telegram HTML under the caption limit.

    Visible: the bold date title (Lev's card), remaining per app, the money lines worth
    attention, the alert count. An album caption stays standard HTML: a rich card cannot carry uploads.
    Folded: the money details, then the alert lines (trimmed to fit, «+N more»).
    """
    head = f"morning quotas · {today:%a} {today.day} {today:%b}"
    count = len(alerts)
    second = left or ""
    money_shown = [x for x in (money or {}).get("visible") or [] if x]
    money_fold = [x for x in (money or {}).get("fold") or [] if x]
    lines = []
    for entry in alerts:
        ts = core.parse_ts(entry.get("ts"))
        stamp = ts.replace(tzinfo=ts.tzinfo or UTC).astimezone(tz) if ts else None
        prefix = f"{stamp:%a %H:%M} " if stamp else ""
        lines.append(prefix + str(entry.get("head") or entry.get("kind") or ""))
    summary = (f"{count} alert since yesterday" if count == 1
               else f"{count} alerts since yesterday" if count else "no alerts since yesterday")
    out = "\n".join([f"<b>{html.escape(head)}</b>", *(html.escape(x) for x in (second, *money_shown) if x)])
    used = len(head) + len(second) + sum(len(x) + 1 for x in money_shown) + 2
    if money_fold:
        # The money details keep their own fold; drop its last lines if it alone would not fit.
        while money_fold and used + len("\n".join(money_fold)) + 2 > CAPTION_LIMIT - len(summary) - 40:
            money_fold.pop()
        if money_fold:
            out += _fold_block(money_fold)
            used += len("\n".join(money_fold)) + 2
    out += "\n" + html.escape(summary)
    used += len(summary) + 1
    if not lines:
        return out
    budget = CAPTION_LIMIT - used - 4
    kept = list(lines)
    while kept and len("\n".join([*kept, f"+{count} more"])) > budget:
        kept.pop()
    if len(kept) < count:
        kept.append(f"+{count - len(kept)} more")
    return out + _fold_block(kept)


def _is_live_samples(path: str | Path | None) -> bool:
    """True when this report reads the dashboard database, not a fixture copy."""
    if path is None:
        return True
    try:
        return Path(path).expanduser().resolve() == samples_path().resolve()
    except OSError:
        return False


def _refresh_panels_if_stale(
    *,
    path: str | Path | None,
    panels_file: str | Path | None,
    moment: datetime,
) -> dict[str, Any] | None:
    doc = load_panels(panels_file, now=moment)
    # An explicit panels file, or any database that is not the live store, must not
    # rewrite the dashboard. Production callers pass the live database path.
    if doc is not None or panels_file is not None or not _is_live_samples(path):
        return doc
    src = Path(path).expanduser() if path is not None else samples_path()
    if not src.is_file():
        return None
    try:
        from ai_quotas.paths import plots_dir
        from ai_quotas.plots.generate import generate_plots

        # Panels only. engines=() plus write_index used to blank 00_INDEX.html.
        generate_plots(samples=src, out_dir=plots_dir(), engines=(), write_index_page=False)
    except Exception as exc:
        print(f"morning panels refresh failed: {exc}", file=sys.stderr)
        return None
    return load_panels(None, now=moment)


def build(*, path: str | Path | None = None, state_file: str | Path | None = None,
          now: datetime | None = None, panels_file: str | Path | None = None,
          include_photos: bool = True, since: datetime | None = None) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    moment = moment.replace(tzinfo=moment.tzinfo or UTC)
    tz = local_tz()
    local = moment.astimezone(tz)
    all_samples = core.load_samples(
        path if path is not None else samples_path(), all_accounts=True, since=since,
    )
    result = core.evaluate(primary_only(all_samples, all_samples), now=moment)
    state = load_state(state_file)
    alerts = read_bundled_events(log_path(state_file), state=state, now=moment, tz=tz)
    events_card, events_fallback = format_events_card(alerts, today=local, tz=tz)
    doc = _refresh_panels_if_stale(path=path, panels_file=panels_file, moment=moment)
    stacks = build_stacks(doc)
    if include_photos:
        photos, shown = _photos(all_samples, stacks, moment, tz)
    else:
        photos, shown = [], _panel_names(all_samples, stacks, moment)
    # Petr, 8 Dec 2026: «I want that section to be the new. So first of all, it should be part of
    # our daily Telegram AI quotas report» — the Weekly availability squares open the album.
    squares = availability.accounts(doc, moment.timestamp()) if doc else []
    picture = availability_png(squares, written=_written(doc), tz=tz) if include_photos else None
    if picture or (squares and not include_photos):
        photos = ([picture] if picture else []) + photos[:MAX_PHOTOS - 1]
        shown = ["Weekly availability", *shown[:MAX_PHOTOS - 1]]
    recent = _fresh_apps(all_samples, moment)
    # Plan value used, unused value, banked resets, API credits (panels.json; spend per day is in it).
    money = money_section(doc, spend_rows=None, now=moment, tz=tz)
    caption = format_caption(today=local, left=_left_line(result, stacks, recent), alerts=alerts, tz=tz,
                             money=money)
    return {"date": local.date().isoformat(), "caption": caption, "photos": photos,
            "panels": shown, "alerts": len(alerts),
            "events_card": events_card, "events_fallback": events_fallback}


def _written(doc: dict[str, Any] | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str((doc or {}).get("written_at")).replace("Z", "+00:00"))
    except ValueError:
        return None


def due(state: dict[str, Any], now: datetime) -> bool:
    local = now.astimezone(local_tz())
    first, last = _hour("morning_hour", MORNING_HOUR), _hour("morning_last_hour", MORNING_LAST_HOUR)
    return first <= local.hour < last and state.get("morning") != local.date().isoformat()


def run_morning(*, path: str | Path | None = None, state_file: str | Path | None = None,
                now: datetime | None = None, send: bool = True, force: bool = False,
                record: bool = True, sender: Callable[[str, list[bytes]], str] | None = None,
                card_sender: Callable[[str, str], str] | None = None,
                panels_file: str | Path | None = None) -> dict[str, Any]:
    """Send the morning plots album + comprehensive bundled events card once per day."""
    moment = now or datetime.now(UTC)
    moment = moment.replace(tzinfo=moment.tzinfo or UTC)
    state = load_state(state_file)
    if not force and not due(state, moment):
        return {"delivery": "not-due", "events_delivery": "not-due"}
    report = build(path=path, state_file=state_file, now=moment, panels_file=panels_file)
    if not send:
        return {**report, "delivery": "not-sent", "events_delivery": "not-sent"}
    deliver = sender or (lambda caption, photos: send_telegram_album(photos, caption=caption, parse_mode="HTML"))
    album_already_sent = record and state.get("morning_album") == report["date"]
    status = "sent" if album_already_sent else deliver(report["caption"], report["photos"])
    if record and status in {"sent", "skip"} and not album_already_sent:
        save_state({**load_state(state_file), "morning_album": report["date"]}, state_file)
    events_status = "skip"
    need_events_card = bool(report["alerts"]) and (card_sender is not None or sender is None)
    if need_events_card and status in {"sent", "skip"}:
        send_events = card_sender or (lambda card, fb: send_card(card, fallback=fb))
        events_status = send_events(report["events_card"], report["events_fallback"])
    events_ok = (not need_events_card) or events_status in {"sent", "skip"}
    if record and status in {"sent", "skip"} and events_ok:
        save_state({
            **load_state(state_file),
            "morning": report["date"],
            "morning_album": report["date"],
            "bundle_cursor": moment.isoformat(timespec="seconds"),
        }, state_file)
    return {**report, "delivery": status, "events_delivery": events_status}
