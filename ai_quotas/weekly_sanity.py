"""Weekly subscriptions & 1% value auto-refresh and summary delivery.

Runs automatically via ``alerts.run_after_sample`` (or manually via
``ai-quotas weekly-summary``) once per ISO week when ``[weekly_summary]`` is
enabled in ``config.toml``. Refreshes spend + plots, delivers Lev's card via
``notify.send_card``, and optionally runs a configured digest command.

Stdlib-only (optional ``tg_kit`` for compact button rows). Zero personal data.
"""

from __future__ import annotations

import html
import json
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ai_quotas import config
from ai_quotas.alert_text import local_tz
from ai_quotas.alerts import load_state, save_state
from ai_quotas.notify import env_or_dotenv, send_card
from ai_quotas.paths import ENV_AFTER_REGEN, database_path

DEFAULT_WEEKDAY = 0  # Monday
DEFAULT_HOUR = 9
DEFAULT_MINUTE = 30


def iso_week_key(dt: datetime) -> str:
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def is_weekly_due(
    state: dict[str, Any],
    now_local: datetime,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Return True once per ISO week at/after the configured weekday & time."""
    conf = config.section("weekly_summary") if cfg is None else cfg
    if not conf.get("enabled"):
        return False
    if state.get("weekly_sanity") == iso_week_key(now_local):
        return False
    weekday = int(conf.get("weekday", DEFAULT_WEEKDAY)) % 7
    hour = int(conf.get("hour_local", DEFAULT_HOUR))
    minute = int(conf.get("minute_local", DEFAULT_MINUTE))
    cur_wd = now_local.weekday()
    if cur_wd == weekday:
        return (now_local.hour, now_local.minute) >= (hour, minute)
    # Catch-up on the next day if the machine slept through the scheduled day.
    return cur_wd == (weekday + 1) % 7


def refresh_weekly_dashboard(
    *, path: Path | None = None, out_dir: Path | None = None
) -> dict[str, Any]:
    """Incrementally harvest spend, regenerate plots, and run mirror hook if set."""
    result: dict[str, Any] = {"spend_harvest": "skip", "plots": None, "after_regen": "skip"}
    db = Path(path) if path is not None else database_path()
    try:
        from ai_quotas import spend

        harvested = spend.harvest(dest=db, max_seconds=30.0)
        result["spend_harvest"] = {"added": harvested.get("new", 0)} if isinstance(harvested, dict) else "ok"
    except Exception as exc:
        result["spend_harvest"] = f"error:{type(exc).__name__}"
        print(f"weekly spend harvest error: {exc}", file=sys.stderr)
    from ai_quotas.plots.generate import generate_plots

    generated = generate_plots(samples=path, out_dir=out_dir)
    result["plots"] = str(generated.get("panels") or "")
    after_cmd = env_or_dotenv(ENV_AFTER_REGEN) or str(config.section("weekly_summary").get("after_regen") or "").strip()
    if after_cmd:
        try:
            proc = subprocess.run(after_cmd, shell=True, timeout=90, check=False)
            result["after_regen"] = "ok" if proc.returncode == 0 else f"exit:{proc.returncode}"
        except (OSError, subprocess.SubprocessError) as exc:
            result["after_regen"] = f"error:{type(exc).__name__}"
    return result


def _fmt_usd(val: Any) -> str:
    return f"${float(val):,.0f}" if isinstance(val, (int, float)) else "—"


def _button_row_html(dashboard_url: str, quotas_url: str) -> str:
    if not dashboard_url:
        return ""
    try:
        from tg_kit import buttons as btn

        specs = [btn.spec("Subscriptions", url=dashboard_url, icon="chart")]
        if quotas_url:
            specs.append(btn.spec("Quotas", url=quotas_url, icon="bolt"))
        return btn.row_html(btn.row(specs))
    except Exception:
        return (
            f'<tg-button-row align="left">'
            f'<tg-button type="url" url="{html.escape(dashboard_url)}" style="success">Subscriptions</tg-button>'
            f"</tg-button-row>"
        )


def _fold_lines(timeline: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for a in timeline.get("accounts") or []:
        cal = a.get("calibration")
        if not cal or a.get("shared_usage"):
            continue
        yld = f"{cal['yield_per_usd']:.1f}×" if isinstance(cal.get("yield_per_usd"), (int, float)) else "—"
        dom = f" ({cal['dominant_model']})" if cal.get("dominant_model") else ""
        lines.append(f"{a['title']} ({a['account_label']}): ${cal.get('api_usd_per_pct', 0):.2f}/1% · {yld}{dom}")
    for s in timeline.get("shared_splits") or []:
        if isinstance(s.get("personal_share"), (int, float)):
            lines.append(f"Shared · {s['title']} ({s['account_label']}): ~{s['personal_share']:.0%} you / ~{s.get('others_share', 0):.0%} others")
        else:
            lines.append(f"Shared · {s['title']} ({s['account_label']}): ≥${s.get('local_api_usd_per_pct', 0):.2f}/1% (≥{s.get('yield_per_usd', 0):.1f}× lower bound)")
    n_out = len(timeline.get("outliers") or [])
    lines.append(f"Outlier filter: {n_out} segment{'s' if n_out != 1 else ''} excluded from 1% stats")
    return lines


def format_weekly_card(
    sanity_check: dict[str, Any],
    *,
    week_key: str,
    dashboard_url: str = "",
    quotas_url: str = "",
) -> tuple[str, str]:
    """Return ``(lev_card_html, plain_html_fallback)`` for Telegram delivery."""
    tl = sanity_check.get("timeline") or {}
    s = tl.get("summary") or {}
    sched = (
        f" · -{_fmt_usd(s['scheduled_savings_monthly_usd'])}/mo on {s['next_scheduled_date']}"
        if (s.get("scheduled_savings_monthly_usd") or 0) > 0 and s.get("next_scheduled_date")
        else ""
    )
    y7 = f"{s['blended_yield_7d']:.1f}×" if isinstance(s.get("blended_yield_7d"), (int, float)) else "—"
    y30 = f"{s['blended_yield_30d']:.1f}×" if isinstance(s.get("blended_yield_30d"), (int, float)) else "—"
    bullets = [
        f"<b>{_fmt_usd(s.get('monthly_run_rate_usd'))}/mo</b> ({s.get('active_paid_count', 0)} active · {_fmt_usd(s.get('reimbursable_monthly_usd'))} reimb · {_fmt_usd(s.get('personal_monthly_usd'))} self){html.escape(sched)}",
        f"Harvested: <b>{_fmt_usd(s.get('api_equiv_7d_usd'))}</b>/7d ({y7}) · <b>{_fmt_usd(s.get('api_equiv_30d_usd'))}</b>/30d ({y30})",
    ]
    warns = [d for d in (tl.get("discrepancies") or []) if d.get("severity") == "warn"]
    disc_items = []
    for d in warns[:3]:
        act = str(d.get("proposed_action") or "").split(".")[0].strip()
        if len(act) > 78:
            act = act[:75].rstrip() + "…"
        disc_items.append(f"<b>{html.escape(str(d.get('title') or ''))}</b> → {html.escape(act)}")
    disc_block = (
        "<ul>" + "".join(f"<li>{item}</li>" for item in disc_items) + "</ul>"
        if disc_items
        else "<p>All solo plans match $/mo proportions &amp; ledger.</p>"
    )
    fold = _fold_lines(tl)
    details_html = (
        f"<details><summary>1% values, shared splits &amp; filtered outliers</summary>"
        f"<p>{'<br>'.join(html.escape(line) for line in fold)}</p></details>"
        if fold
        else ""
    )
    card = (
        f"<p><b>{{chart}} Weekly AI Subscriptions · {html.escape(week_key)}</b></p>"
        f"<ul>{''.join(f'<li>{b}</li>' for b in bullets)}</ul>"
        f"<p><b>{{bulb}} Top actions</b></p>"
        f"{disc_block}"
        f"{details_html}"
        f"{_button_row_html(dashboard_url, quotas_url)}"
    )
    fb_lines = [
        f"<b>Weekly AI Subscriptions · {html.escape(week_key)}</b>",
        *[f"• {b}" for b in bullets],
        "",
        "<b>Prominent discrepancies &amp; actions</b>",
        *([f"• {i}" for i in disc_items] if disc_items else ["All solo plans match $/mo proportions &amp; billing ledger."]),
    ]
    if fold:
        fb_lines.append(f"<blockquote expandable>{'<br>'.join(html.escape(line) for line in fold)}</blockquote>")
    if dashboard_url:
        fb_lines.append(f'<a href="{html.escape(dashboard_url)}">Open Subscriptions dashboard</a>')
    return card, "\n".join(fb_lines)


def deliver_digest(sanity_check: dict[str, Any], cfg: dict[str, Any], week_key: str) -> str:
    """Invoke optional configured ``[weekly_summary] digest_command``."""
    cmd = cfg.get("digest_command")
    if not isinstance(cmd, list) or not cmd:
        return "skip"
    tl = sanity_check.get("timeline") or {}
    s = tl.get("summary") or {}
    warns = [d for d in (tl.get("discrepancies") or []) if d.get("severity") == "warn"]
    title = f"Weekly AI Subscriptions ({week_key}): {_fmt_usd(s.get('monthly_run_rate_usd'))}/mo · {len(warns)} action(s)"
    top = "; ".join(f"{d.get('title')} -> {d.get('proposed_action')}" for d in warns[:2])
    detail = (
        f"7d API-eq {_fmt_usd(s.get('api_equiv_7d_usd'))} ({s.get('blended_yield_7d') or '—'}x), "
        f"30d {_fmt_usd(s.get('api_equiv_30d_usd'))} ({s.get('blended_yield_30d') or '—'}x), "
        f"{s.get('outliers_filtered_count', 0)} outliers filtered."
        + (f" Actions: {top}" if top else "")
    )
    args = [str(c) for c in cmd] + ["--title", title, "--detail", detail]
    if isinstance(cfg.get("dashboard_url"), str) and cfg["dashboard_url"].strip():
        args.extend(["--link", cfg["dashboard_url"].strip()])
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=30, check=False)
        return "sent" if proc.returncode == 0 else f"error:exit-{proc.returncode}"
    except (OSError, subprocess.SubprocessError) as exc:
        return f"error:{type(exc).__name__}"


def _load_panels_json(panels_file: str | Path | None, out_dir: Path | None) -> dict[str, Any]:
    if panels_file is not None:
        target = Path(panels_file)
    else:
        from ai_quotas.plots.prep import default_plots_dir

        target = (Path(out_dir) if out_dir is not None else default_plots_dir()) / "panels.json"
    return json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}


def run_weekly_sanity(
    *,
    path: str | Path | None = None,
    out_dir: str | Path | None = None,
    state_file: str | Path | None = None,
    panels_file: str | Path | None = None,
    now: datetime | None = None,
    send: bool = True,
    force: bool = False,
    refresh: bool = True,
    record: bool = True,
    sender: Callable[[str, str], str] | None = None,
) -> dict[str, Any]:
    """Run the weekly dashboard refresh and summary delivery once per ISO week."""
    moment = (now or datetime.now(UTC)).astimezone(local_tz())
    cfg = config.section("weekly_summary")
    state = load_state(state_file)
    week_key = iso_week_key(moment)
    if not force and not is_weekly_due(state, moment, cfg):
        return {"delivery": "not-due", "week": week_key}
    out_p = Path(out_dir) if out_dir is not None else None
    ref_info = refresh_weekly_dashboard(path=Path(path) if path else None, out_dir=out_p) if refresh else {"skipped": True}
    doc = _load_panels_json(panels_file, out_p)
    sc = doc.get("sanity_check") if isinstance(doc, dict) else {}
    if not isinstance(sc, dict) or not sc.get("timeline"):
        return {"delivery": "error:no-timeline", "week": week_key, "refresh": ref_info}
    dash_url = str(cfg.get("dashboard_url") or "")
    quotas_url = str(cfg.get("quotas_url") or "")
    card, fallback = format_weekly_card(sc, week_key=week_key, dashboard_url=dash_url, quotas_url=quotas_url)
    if not send:
        return {"delivery": "not-sent", "digest": "skip", "week": week_key, "refresh": ref_info,
                "card": card, "fallback": fallback, "summary": sc["timeline"].get("summary"),
                "discrepancies": sc["timeline"].get("discrepancies")}
    deliver = sender or (lambda c, fb: send_card(c, fallback=fb))
    status = deliver(card, fallback)
    digest_status = deliver_digest(sc, cfg, week_key) if sender is None else "skip"
    if record and status in {"sent", "skip"}:
        save_state({**load_state(state_file), "weekly_sanity": week_key}, state_file)
    return {
        "delivery": status, "digest": digest_status, "week": week_key, "refresh": ref_info,
        "summary": sc["timeline"].get("summary"),
        "discrepancies": sc["timeline"].get("discrepancies"),
        "outliers_count": len(sc["timeline"].get("outliers") or []),
    }
