"""Generate multi-vendor plot dashboards (plotly + uplot).

HTML/JS templates live in ``ai_quotas/plots/static/`` and ship in the wheel.
Filled pages are runtime output only (not committed). Requires optional plot
deps: ``pip install 'ai-quotas[plot]'`` or ``uv sync --extra plot``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from ai_quotas.config import google_ai_billing as _google_ai_billing
from ai_quotas.accounts import primary_accounts, split_accounts
from ai_quotas.boosts import boost_badge, boost_states
from ai_quotas.paths import samples_path
from ai_quotas.storage import load_boosts
from ai_quotas.storage import load_reset_credits
from ai_quotas import config, subscriptions, api_tracking, billing_audit, cost_sanity, live_subscriptions, subscription_history
from ai_quotas.notify import env_or_dotenv
from ai_quotas.reset_credits import latest_probe, summarize, usable_credits, burn_relaxation
from ai_quotas.plots.utilization import usage_summary
from ai_quotas.plots.prep import (
    ACCOUNT_SERIES_BASE,
    LABELS,
    is_plan_change,
    Shared,
    SharedList,
    ACCOUNT_VENDOR_ACCOUNT,
    ACCOUNT_VENDOR_BASE,
    VENDORS,
    base_vendor,
    panel_vendors,
    provider_vendor,
    register_account_vendor,
    VENDOR_SETUP,
    PRIMARY_SERIES,
    CREDIT_MATCH_WINDOW,
    annotate_reset_tokens,
    annotates_reset,
    budget_line,
    calibrate_panel_tokens,
    inferred_history,
    color_map,
    cumulative_burn,
    SpendIndex,
    daily_spend_for_vendor,
    format_money_report,
    credit_badge,
    load_credit_events,
    fmt_delta,
    is_session_series,
    local_tz,
    money_series,
    money_summary,
    plot_series_for_vendor,
    prepare,
    series_order_for_vendor,
    subtitle_resets,
    title_vendor,
    tokens_per_percent,
    window_usd_value,
    deadline_is_sliding,
    plan_at,
    underutilised_events,
    WINDOW_HOURS,
    default_plots_dir,
)

if TYPE_CHECKING:
    from .spend_blocks import ColumnSpend

RESULTS: list[tuple[str, Path, str]] = []


def _static(name: str) -> str:
    return files("ai_quotas.plots.static").joinpath(name).read_text(encoding="utf-8")


_PLACEHOLDER = re.compile(r"__[A-Z][A-Z0-9_]+__")


def _fill(template: str, mapping: dict[str, str]) -> str:
    for key, value in mapping.items():
        template = template.replace(key, value)
    leftover = sorted(set(_PLACEHOLDER.findall(template)))
    if leftover:
        raise ValueError(f"unfilled plot template placeholders: {leftover}")
    return template


# Shared by plotly + uPlot. Loaded from static/ so `{` in the JS stays literal.
# Ticks follow the *visible* span, aligned to local midnights / Mondays.
TIME_AXIS_JS = _static("time_axis.js")
THEME_JS = _static("theme.js")
PANEL_HEADER_JS = _static("panel_header.js")
PANEL_HEADER_CSS = _static("panel_header.css")
LIVE_REFRESH_JS = _static("live_refresh.js")
RANGE_NAV_JS = _static("range_nav.js")
RANGE_NAV_CSS = _static("range_nav.css")
LAYOUT_JS = _static("layout.js")
LAYOUT_CSS = _static("layout.css")
VIEW_MODE_JS = _static("view_mode.js")
STACKED_JS = _static("stacked.js")
SCALED_JS = _static("scaled.js")
SMALL_PLANS_JS = _static("small_plans.js")
NAVIGATION_JS = _static("navigation.js")
HOME_TILES_JS = _static("home_tiles.js")
NAVIGATION_CSS = _static("navigation.css")
SANITY_ALERTS_JS = _static("sanity_alerts.js")
SANITY_ALERTS_CSS = _static("sanity_alerts.css")
SUBSCRIPTIONS_TAB_JS = _static("subscriptions_tab.js")
SUBSCRIPTIONS_TAB_CSS = _static("subscriptions_tab.css")

# The engine pages are static shells: byte-identical across regenerations so a
# browser keeps them (and the local chart libraries) cached and only re-fetches
# this data file, which both engines share.
PANELS_NAME = "panels.json"
SUBSCRIPTION_SNAPSHOT_NAME = "subscription-snapshot.json"
_SHELL_SOURCES = (
    "plotly.html", "uplot.html", "time_axis.js", "theme.js",
    "panel_header.js", "panel_header.css", "live_refresh.js",
    "range_nav.js", "range_nav.css", "layout.js", "layout.css", "view_mode.js",
    "stacked.js", "scaled.js", "small_plans.js", "navigation.js", "home_tiles.js", "navigation.css",
    "token_modes.js", "availability.js", "availability.css", "sanity_alerts.js", "sanity_alerts.css",
    "subscriptions_tab.js", "subscriptions_tab.css",
)


def _shell_version() -> str:
    """Short hash of the page sources. A running page reloads once when it changes."""
    h = hashlib.sha1()
    for name in _SHELL_SOURCES:
        h.update(_static(name).encode("utf-8"))
    return h.hexdigest()[:12]


SHELL_VERSION = _shell_version()


def _release_commit() -> str | None:
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                                capture_output=True, text=True, timeout=2, check=True)
        value = result.stdout.strip()
        return value if re.fullmatch(r"[a-f0-9]{40}", value) else None
    except (OSError, subprocess.SubprocessError):
        return None


def _write_cached(path: Path, text: str) -> None:
    """Atomic write plus a ``.gz`` sibling the dash serves to gzip-capable clients."""
    data = text.encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    gz = path.with_name(path.name + ".gz")
    tmp_gz = gz.with_name(gz.name + ".tmp")
    tmp_gz.write_bytes(gzip.compress(data, mtime=0))
    os.replace(tmp_gz, gz)
    # same mtime, so a stale .gz is never served next to a newer original
    st = path.stat()
    os.utime(gz, ns=(st.st_atime_ns, st.st_mtime_ns))


def _shell_mapping() -> dict[str, str]:
    return {
        "__VENDORS__": json.dumps(list(VENDORS)),
        "__PANELS_NAME__": PANELS_NAME,
        "__SUBSCRIPTION_SNAPSHOT_NAME__": SUBSCRIPTION_SNAPSHOT_NAME,
        "__SHELL_VERSION__": SHELL_VERSION,
        "__BURN_W__": str(BURN_TICK_WIDTH),
        "__BURN_A__": str(BURN_TICK_ALPHA),
        "__TIME_AXIS_JS__": TIME_AXIS_JS,
        "__THEME_JS__": THEME_JS,
        "__PANEL_HEADER_JS__": PANEL_HEADER_JS,
        "__PANEL_HEADER_CSS__": PANEL_HEADER_CSS,
        "__LIVE_REFRESH_JS__": LIVE_REFRESH_JS,
        "__RANGE_NAV_JS__": RANGE_NAV_JS,
        "__RANGE_NAV_CSS__": RANGE_NAV_CSS,
        "__LAYOUT_JS__": LAYOUT_JS,
        "__LAYOUT_CSS__": LAYOUT_CSS,
        "__VIEW_MODE_JS__": VIEW_MODE_JS,
        "__STACKED_JS__": STACKED_JS,
        "__SCALED_JS__": SCALED_JS,
        "__SMALL_PLANS_JS__": SMALL_PLANS_JS,
        "__NAVIGATION_JS__": NAVIGATION_JS,
        "__HOME_TILES_JS__": HOME_TILES_JS,
        "__AVAILABILITY_JS__": _static("token_modes.js") + "\n" + _static("availability.js"),
        "__AVAILABILITY_CSS__": _static("availability.css"),
        "__NAVIGATION_CSS__": NAVIGATION_CSS,
        "__SANITY_ALERTS_JS__": SANITY_ALERTS_JS,
        "__SANITY_ALERTS_CSS__": SANITY_ALERTS_CSS,
        "__SUBSCRIPTIONS_TAB_JS__": SUBSCRIPTIONS_TAB_JS,
        "__SUBSCRIPTIONS_TAB_CSS__": SUBSCRIPTIONS_TAB_CSS,
    }


def _local(ts: datetime) -> datetime:
    return ts.astimezone(local_tz())


def account_labels() -> dict[str, str]:
    """Short account names: the older env JSON, overridden per login by config ``[account_labels]``."""
    try:
        env = json.loads(env_or_dotenv("AI_QUOTAS_ACCOUNT_LABELS_JSON") or "{}")
    except (ValueError, TypeError):
        env = {}
    labels = {str(k).strip().lower(): v.strip() for k, v in env.items()
              if isinstance(v, str) and v.strip()} if isinstance(env, dict) else {}
    return {**labels, **config.account_labels()}


def _register(name: str, path: Path, note: str) -> None:
    RESULTS.append((name, path, note))
    print(f"  ok  {name:36} → {path}")


_AGY_WEEK_BUCKETS = ("Gemini week",)
# His words, 10 Oct 2026. Shown as the hover on the two separated rows.
DISTINGUISH_QUOTE = (
    "why is it all for antigravity? Is antigravity and Gemini different or the same quota? I'm confused."
)
_CREDIT_EVENT_KINDS = frozenset({"expired_reset", "unmatched_redemption"})


def _plan_utilisation_series(vendor: str, labels: list[str], primary: str) -> tuple[list[str], float]:
    """Series that feed plan utilisation, and the share of one window's value."""
    return ([primary] if primary else []), 1.0


def _allocation_usd(usd: float, split: float, *, free_plan: bool):
    if usd:
        return usd * split
    return 0.0 if free_plan else None


def _utilisation_events(resets, credits, vendor: str, series_list: list[str], split: float) -> list[dict]:
    """Loss events for the utilisation series. Credit rows are counted once."""
    events = []
    credit_events: list[dict] | None = None
    for series in series_list:
        batch = underutilised_events(resets, credits, vendor, series)
        if credit_events is None:
            credit_events = [event for event in batch if event["kind"] in _CREDIT_EVENT_KINDS]
        for event in batch:
            if event["kind"] in _CREDIT_EVENT_KINDS:
                continue
            if split != 1.0 and event["usd"] is not None:
                event = {**event, "usd": round(event["usd"] * split, 4)}
            events.append(event)
    events.extend(credit_events or [])
    events.sort(key=lambda event: event["t"])
    return events


def _vendor_resets(resets, vendor, series=None):
    """Resets for a vendor, optionally scoped to the series actually plotted.

    Without the series filter a single-series plot still receives resets from
    the vendor's other windows, and `colors[r.series]` then raises KeyError.
    """
    return [
        r
        for r in resets
        if r.vendor == vendor and (series is None or r.series in series)
    ]


def _pill_usd(usd: float) -> str:
    if abs(usd) < 0.05:
        return "$0"
    sign = "+" if usd > 0 else "-"
    return f"{sign}${abs(usd):.0f}"


def _dollar_pill(loss: float, *, bonus: bool, window_usd: float) -> str:
    """On-plot label. A rounded $0 reads as a free window, so it is not a dollar claim.

    No price, or a leftover that rounds to $0, stays a word. The percent leftover
    still goes in the tooltip.
    """
    if window_usd and abs(loss) >= 0.5:
        shown = f"{loss:.0f}"
        return f"+${shown} bonus" if bonus else f"${shown} unused"
    return "Bonus refill" if bonus else ("Fully used" if window_usd else "Quota reset")


def _marker_colors(kind: str, series_color: str) -> dict:
    if kind in {"burn", "credit_expired"}:
        return {
            "edge": "#B00020",
            "face": "rgba(253,236,234,0.95)",
            "edge_dark": "#ff5c72",
            "face_dark": "rgba(48,15,24,0.92)",
        }
    if kind in {"free", "credit_used"}:
        return {
            "edge": "#1B7A3D",
            "face": "rgba(232,248,238,0.95)",
            "edge_dark": "#3ddc84",
            "face_dark": "rgba(14,42,27,0.92)",
        }
    return {
        "edge": series_color,
        "face": "rgba(255,255,255,0.92)",
        "edge_dark": series_color,
        "face_dark": "rgba(28,32,42,0.92)",
    }


def _plot_marker(at, *, line_color: str, kind: str, pill: str, tooltip: str, series_color: str) -> dict:
    return {
        "t": int(_local(at).timestamp()),
        "kind": kind,
        "pill": pill,
        "tooltip": tooltip,
        "label": pill,
        "line_color": line_color,
        **_marker_colors(kind, series_color),
    }


def _token_bit(label: str) -> str | None:
    if "tok" not in label:
        return None
    tail = label.rsplit("·", 1)[-1].strip()
    return tail if "tok" in tail else None


def _reset_plot_markers(resets, credits, vendor, colors: dict, splits: dict[str, float] | None = None) -> list[dict]:
    """Concise on-plot pills; full copy lives in `tooltip` for hover.

    Nested scoped windows (Claude Fable) are not in RESET_ANNOTATE, so they
    never mint a second $ pill on the same reset (Petr 07 Sep 2026).
    `splits` is the same share the header uses, so a pill cannot say $2
    while the header says $1 for one Google plan.
    """
    splits = splits or {}

    def window_share(series: str, window_usd: float) -> float:
        return (window_usd or 0.0) * splits.get(series, 1.0)

    marked = [r for r in _vendor_resets(resets, vendor) if annotates_reset(r.series)]
    plan_changes = [r for r in marked if is_plan_change(r)]
    vendor_resets = [r for r in marked if not is_plan_change(r)]
    consumed = [e for e in credits if e.vendor == vendor and e.status == "consumed"]
    expired = [
        e for e in credits if e.vendor == vendor and e.status == "expired" and e.expires_at
    ]
    claimed: set[int] = set()
    out: list[dict] = []

    for e in consumed:
        when = e.ended_at or e.expires_at
        if when is None:
            continue
        near = [r for r in vendor_resets if abs(r.at - when) <= CREDIT_MATCH_WINDOW]
        matched = min(near, key=lambda r: abs(r.at - when)) if near else None
        if matched is not None:
            claimed.add(id(matched))
        bits = ["Quota reset used", e.title or "reset"]
        if matched is not None:
            bits.append(matched.series)
            bits.append(f"{matched.remaining_before:.0f}% left unused")
            shared = window_share(matched.series, matched.window_usd)
            shown = matched.remaining_before / 100 * shared
            if shared and abs(shown) >= 0.5:
                bits.append(f"estimated ${shown:.0f} underutilised")
                if splits.get(matched.series, 1.0) == 0.5:
                    bits.append("half of one plan")
            bits.append(fmt_delta(matched.period_before) if matched.period_before else "first")
            tok = _token_bit(matched.label)
            if tok:
                bits.append(tok + " raw")
        color = colors.get(matched.series, "#1B7A3D") if matched is not None else "#1B7A3D"
        out.append(
            _plot_marker(
                when,
                line_color=color,
                kind="credit_used",
                pill="Reset used",
                tooltip=" · ".join(bits),
                series_color=color,
            )
        )

        if matched is not None:
            out[-1].update(token_series=matched.series, token_pct=matched.remaining_before,
                           token_base=" · ".join(bits[:-1] if tok else bits))

    for r in vendor_resets:
        if id(r) in claimed:
            continue
        bonus = r.kind == "free"
        kind, title = ("free", "Inferred bonus refill") if bonus else ("burn", "Quota left unused")
        window = window_share(r.series, r.window_usd)
        loss = (max(0, r.used_before - r.used_after) if bonus else r.remaining_before) / 100 * window
        pill = _dollar_pill(loss, bonus=bonus, window_usd=window)
        bits = [title, r.series]
        if window and abs(loss) >= 0.5:
            bits.append(f"estimated ${loss:.0f} {'bonus used' if bonus else 'underutilised'}")
            if splits.get(r.series, 1.0) == 0.5:
                bits.append("half of one plan")
        bits.append(fmt_delta(r.period_before) if r.period_before is not None else "first")
        bits.append(f"{r.remaining_before:.0f}% leftover")
        tok = _token_bit(r.label)
        if tok:
            bits.append(tok + " raw")
        out.append(
            _plot_marker(
                r.at,
                line_color=colors[r.series],
                kind=kind,
                pill=pill,
                tooltip=" · ".join(bits),
                series_color=colors[r.series],
            )
        )

        out[-1].update(token_series=r.series, token_pct=r.used_before if bonus else r.remaining_before,
                       token_base=" · ".join(bits[:-1] if tok else bits))

    for r in plan_changes:
        # An upgrade/downgrade refill: labelled as such, never money.
        out.append(
            _plot_marker(
                r.at,
                line_color=colors[r.series],
                kind="plan_change",
                pill="Plan change" if r.plan_confirmed else "Plan reading",
                # One short line: merged pills stack these, one per line,
                # and a phone hover label has room for about 45 characters.
                tooltip=(
                    f"{_local(r.at).strftime('%d %b %H:%M')} · "
                    f"{r.label.removeprefix('Plan change: ')} · {r.remaining_before:.0f}% left before"
                    + ("" if r.plan_confirmed else " · unconfirmed")
                ),
                series_color=colors[r.series],
            )
        )

    for e in expired:
        bits = ["Quota reset expired unused", e.title or "reset"]
        if e.money_label:
            bits.append(e.money_label)
        out.append(
            _plot_marker(
                e.expires_at,
                line_color="#B00020",
                kind="credit_expired",
                pill="Reset expired",
                tooltip=" · ".join(bits),
                series_color="#B00020",
            )
        )

    out.sort(key=lambda m: m["t"])
    # One money pill per timestamp. Credits ("Reset used") already claim the
    # matching leftover marker; this catches week+scoped stacking.
    seen_t: set[int] = set()
    deduped: list[dict] = []
    for m in out:
        if m["kind"] in {"burn", "free", "reset"}:
            if m["t"] in seen_t:
                continue
            seen_t.add(m["t"])
        deduped.append(m)
    return deduped


_BURN_STEPS = (0.1, 0.25, 0.5, 1.0, 2.0, 5.0)


BURN_TICK_ALPHA = 0.55  # tune density visibility here


BURN_TICK_WIDTH = 1.1  # matplotlib lw / plotly line width


def _burn_density_ticks(g, target_ticks: int = 140):
    """(x, y_top) where cumulative used% crosses an adaptive step.

    Reset/gap semantics come from `cumulative_burn`, so ticks and the rate line
    always agree. Step size adapts within each reset/gap segment. Adapting to
    the entire archive progressively erased ticks from recent low-burn periods.

    y_top is read off the curve at the crossing — `used[i-1] + burn-into-this-step`
    — which is exact because remaining = 100 - used. Deriving it from the step
    level alone would assume used% starts at 0 and float the ticks far above the
    line for any series that starts mid-window (Codex week starts at 47%).
    """
    w = cumulative_burn(g)
    if len(w.ts) < 2:
        return []
    totals: dict[int, float] = {}
    for segment, increment in zip(w.seg, w.inc):
        totals[segment] = totals.get(segment, 0.0) + increment
    if not any(totals.values()):
        return []
    steps = {
        segment: next((s for s in _BURN_STEPS if s >= total / target_ticks), _BURN_STEPS[-1])
        for segment, total in totals.items()
    }

    ticks: list = []
    step = steps[w.seg[0]]
    next_level = step
    for i in range(1, len(w.ts)):
        if w.seg[i] != w.seg[i - 1]:
            step = steps[w.seg[i]]
            next_level = step  # reset or >12h hole → restart the tick phase
            continue
        d = w.inc[i]
        if d <= 0:
            continue
        local_start = w.cum[i] - d
        t0, t1 = w.ts[i - 1], w.ts[i]
        while next_level <= w.cum[i]:
            into = next_level - local_start
            ticks.append((t0 + (t1 - t0) * (into / d), 100.0 - (w.used[i - 1] + into)))
            next_level += step
    return ticks


def _load_spend_rows(samples: Path | None) -> SpendIndex | ColumnSpend:
    """Spend totals for the plots. Empty when there is no harvest.

    Modern stores reuse normalized spend blocks. Legacy tables retain their
    column/payload fallback, and explicit JSONL samples use their sibling ledger.
    """
    from ai_quotas.paths import spend_path
    from ai_quotas.spend import load_spend
    from ai_quotas.storage import is_database, load_spend_columns

    from .spend_blocks import from_database

    path = Path(samples) if samples is not None else spend_path()
    try:
        if is_database(path):
            indexed = from_database(path)
            if indexed is not None:
                return indexed
            columns = load_spend_columns(path)
            if columns is not None:
                return SpendIndex(columns)
        elif samples is not None:
            path = path.with_name("spend.jsonl")
        return SpendIndex(load_spend(path) if path.is_file() else [])
    except OSError:
        return SpendIndex([])


_VENDOR_PROVIDER = {
    "Claude": "claude",
    "Codex": "codex",
    "Grok": "grok",
    "Gemini": "agy",
    "OpenRouter": "openrouter",
    "Kimi": "kimi",
    "MiniMax": "minimax",
    "OpenCode": "opencode",
    "Antigravity": "antigravity",
    "Muse": "muse",
}


_CHECKOUT = str(Path(__file__).resolve().parents[2])


def _troubleshoot_bin() -> str:
    """Shell command the stale-data button copies. ``grok`` launches an agent."""
    raw = (os.environ.get("AI_QUOTAS_TROUBLESHOOT_BIN") or "grok").strip()
    return raw or "grok"


def _reset_unix(value) -> int | None:
    """Provider ``resets_at`` as unix seconds, or None when it is missing."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except TypeError:
        pass
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text or text.lower() in {"nat", "none", "nan"}:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _series_reset_unix(frame: pd.DataFrame) -> int | None:
    if "resets_at" not in frame.columns or frame.empty:
        return None
    return _reset_unix(frame["resets_at"].iloc[-1])


def _load_boost_states(samples: Path | None) -> list[dict]:
    try:
        rows = load_boosts(samples_path(samples))
    except Exception:
        rows = []
    return boost_states(rows)


def _google_product_title(blob: str, product: str) -> str:
    if "ultra" in blob:
        return f"{product} Ultra"
    if "pro" in blob:
        return f"{product} Pro"
    if "plus" in blob:
        return f"{product} Plus"
    if "starter" in blob or "free" in blob:
        return f"{product} Free"
    return product


def _agy_window_share(df, vendor: str) -> float:
    """Gemini receives 100% of its Google subscription allocation."""
    return 1.0


def panel_title(vendor: str, subscription: dict) -> str:
    base = base_vendor(vendor)
    provider = str(subscription.get("provider") or base).lower()
    label = str(subscription.get("label") or "")
    plan = str(subscription.get("plan") or "")
    monthly = subscription.get("monthly_usd")

    if provider == "claude" or base == "Claude":
        if "max_20x" in plan or "max_20x" in label:
            return "Claude Max 20x"
        if "max_5x" in plan or "max_5x" in label:
            return "Claude Max 5x"
        if "pro" in plan or "pro" in label:
            return "Claude Pro"
        return "Claude"

    if provider == "grok" or base == "Grok":
        if monthly == 300 or "ultra" in plan.lower() or "ultra" in label.lower() or "tier_5" in plan.lower():
            return "Grok Ultra"
        if monthly == 100 or "pro" in plan.lower():
            return "Grok Pro"
        return "Grok Ultra" if monthly else "Grok"

    blob = f"{plan} {label}".lower()
    if base == "Gemini":
        return _google_product_title(blob, "Gemini")
    if base == "Antigravity" or provider in ("agy", "gemini", "antigravity"):
        return _google_product_title(blob, "Antigravity")

    if provider == "codex" or base == "Codex":
        if "promax" in plan.lower() or "pro_max" in plan.lower() or "pro max" in label.lower():
            return "Codex Pro Max"
        if "prolite" in plan.lower() or "pro_lite" in plan.lower() or "pro lite" in label.lower():
            return "Codex Pro Lite"
        if "25x" in plan.lower() or "25x" in label.lower():
            return "Codex Pro 25x"
        if "20x" in plan.lower() or "20x" in label.lower():
            return "Codex Pro 20x"
        if "5x" in plan.lower() or "5x" in label.lower():
            return "Codex Pro 5x"
        if "plus" in plan.lower() or "plus" in label.lower():
            return "Codex Plus"
        if "pro" in plan.lower() or "pro" in label.lower():
            return "Codex Pro"
        return "Codex"

    if label and "plan not reported" not in label.lower() and "configured subscription" not in label.lower() and "@" not in label:
        if label.lower().startswith(base.lower()):
            return label
        return f"{base} {label}"
    return base or vendor


def _agy_panel_observations(df, vendor: str, *, caps: bool) -> list[dict]:
    if base_vendor(vendor) != "Gemini":
        return []
    from ai_quotas.core import latest_by_key, newest_by_key

    rows = df.attrs.get("agy_observations", [])
    account = ACCOUNT_VENDOR_ACCOUNT.get(vendor) or (df.attrs.get("primaries") or {}).get("agy")
    rows = [r for r in rows if r.get("account") == account]
    if caps:
        now = datetime.now(timezone.utc)
        caps = []
        for row in latest_by_key(rows).values():
            if not row.get("individual_cap"):
                continue
            cap = dict(row)
            deadline = pd.to_datetime(row.get("resets_at"), utc=True, errors="coerce")
            if not cap.get("availability") and (pd.isna(deadline) or deadline <= now):
                cap.update(used_percent=None, status="unavailable", expired=True)
            caps.append(cap)
        return caps
    # "Not reported" lists what the newest answer omits: no last-good fallback.
    return [r for r in newest_by_key(rows).values() if "gemini" in str(r.get("window", ""))
            and r.get("status") != "ok" and not r.get("individual_cap")]


def _agy_short_reading(df, vendor: str) -> dict | None:
    if base_vendor(vendor) != "Gemini":
        return None
    account = ACCOUNT_VENDOR_ACCOUNT.get(vendor) or (df.attrs.get("primaries") or {}).get("agy")
    rows = [r for r in df.attrs.get("agy_observations", [])
            if r.get("account") == account and r.get("status") == "ok"
            and r.get("window") == "5h_gemini_pro"]
    last = max(rows, key=lambda r: str(r.get("ts", "")), default=None)
    return {k: last.get(k) for k in ("ts", "used_percent", "resets_at")} if last else None


def _agy_argon_quota(df, vendor: str) -> dict | None:
    if base_vendor(vendor) != "Gemini":
        return None
    from ai_quotas.core import newest_by_key

    account = ACCOUNT_VENDOR_ACCOUNT.get(vendor) or (df.attrs.get("primaries") or {}).get("agy")
    rows = [r for r in df.attrs.get("agy_observations", [])
            if r.get("account") == account and r.get("window") == "week_gemini_argon"]
    row = newest_by_key(rows).get(("agy", "week_gemini_argon"))
    return row if row and not row.get("individual_cap") else None


def _declared_google_subscription(df, vendor: str, reported_plan: str | None) -> dict | None:
    """A paid subscription and provider quota eligibility are separate facts.

    This display metadata never rewrites quota samples, prices or routing.
    """
    if base_vendor(vendor) not in {"Gemini", "Antigravity"}:
        return None
    from ai_quotas.config import section

    source = (df.attrs.get("sources") or {}).get(vendor) or {}
    account = (ACCOUNT_VENDOR_ACCOUNT.get(vendor) or source.get("account")
               or (df.attrs.get("primaries") or {}).get("agy"))
    plans = section("subscription_plans").get("agy", {})
    plan = plans.get(account) if isinstance(plans, dict) else None
    if not isinstance(plan, str) or not plan.strip():
        return None
    plan = plan.strip()
    product = base_vendor(vendor)
    title = _google_product_title(plan.lower(), product)
    return dict(plan=plan, source="user", reported_plan=reported_plan, title=title,
                mismatch=title != _google_product_title((reported_plan or "").lower(), product))


def _vendor_panel_payload(
    df,
    resets,
    vendor,
    *,
    spend_rows: list | None = None,
    credits: list | None = None,
    boosts: list | None = None,
    acct_hints: dict | None = None,
) -> dict:
    """Shared JSON payload for one vendor panel (plotly / uplot dashboards).

    All of the vendor's series are drawn, but the burn visuals (density ticks
    and the scheduled-reset budget guide) are computed for the primary window only —
    stacking ticks from three series made them unreadable.
    """
    order = series_order_for_vendor(df, vendor)
    focus = plot_series_for_vendor(df, vendor)
    colors = color_map(order)
    sub = df[df["vendor"] == vendor]
    config = subscriptions.load_config()
    base = base_vendor(vendor)
    provider = _VENDOR_PROVIDER.get(base, base.lower())
    sources = df.attrs.get("sources") or {}
    source = sources.get(vendor)
    resolved_account = (source or {}).get("account") or ACCOUNT_VENDOR_ACCOUNT.get(vendor)
    g_billing = _google_ai_billing(resolved_account) if provider == "agy" else None
    live_sub = live_subscriptions.load_for_account(provider, resolved_account) if resolved_account else None
    effective_plan = (live_sub or {}).get("plan") or plan_at(df, vendor, datetime.now().astimezone())
    subscription = subscriptions.resolve_for_account(
        provider,
        effective_plan,
        account=resolved_account,
        google_billing=g_billing,
        config=config,
    )
    if isinstance(live_sub, dict):
        subscription = {
            **subscription,
            "live_plan": live_sub.get("plan"),
            "fable_included": live_sub.get("fable_included"),
            "fable_available": live_sub.get("fable_available"),
            "extra_credits_funded": live_sub.get("extra_credits_funded"),
            "refreshed_at": live_sub.get("refreshed_at"),
            "sanity_warnings": list(live_sub.get("sanity_warnings") or []),
        }
    declared = _declared_google_subscription(df, vendor, subscription.get("plan"))
    if declared:
        declared = {
            **declared,
            "monthly_usd": subscriptions.resolve_for_account(
                provider,
                declared.get("plan"),
                account=resolved_account,
                google_billing=g_billing,
                config=config,
            ).get("monthly_usd"),
        }
    spend_rows = spend_rows or []
    primaries = df.attrs.get("primaries") or {}
    hints = acct_hints if acct_hints is not None else subscription_history.load_account_hints()
    tier_start, group_plans = subscription_history.tier_calibration_start(provider, resolved_account, hints)
    is_shared = subscription_history.is_shared_account(provider, resolved_account, hints)
    cal = calibrate_panel_tokens(
        df, resets, spend_rows, vendor, PRIMARY_SERIES.get(vendor),
        primaries=primaries, tier_start=tier_start,
        group_epoch_plans=group_plans, is_shared=is_shared,
    )
    tpp = (
        cal["tokens_per_pct"]
        if cal is not None
        else (
            None
            if tier_start is not None
            else tokens_per_percent(df, resets, spend_rows, vendor, PRIMARY_SERIES.get(vendor))
        )
    )
    series_payload = []
    tick_payload = []
    rate_payload = []
    inferred_payload = []
    for s in order:
        # Keep explicit null rows (unexplained remaining jumps). Collection
        # outages are already filled as a static hold in prep.
        g = sub[sub["series"] == s].sort_values("ts_local")
        session = is_session_series(s)
        plan = g.iloc[-1].get("plan") if not g.empty else None
        win_usd = 0.0 if session else window_usd_value(s, vendor, plan=plan, config=config)[0]
        if session:
            point_usd = [0.0] * len(g)
        else:
            # One price per distinct plan. iterrows over every sample was a
            # large share of regenerating a production database.
            plans = g["plan"].tolist() if "plan" in g.columns else [None] * len(g)
            priced: dict[str | None, float] = {}
            point_usd = []
            for raw_plan in plans:
                key = raw_plan if isinstance(raw_plan, str) else None
                if key not in priced:
                    priced[key] = round(
                        window_usd_value(s, vendor, plan=key, config=config)[0], 2
                    )
                point_usd.append(priced[key])
        series_cal, series_rate = cal, tpp
        if ACCOUNT_SERIES_BASE.get(s, s) == "Claude Fable":
            series_cal = calibrate_panel_tokens(
                df, resets, spend_rows, vendor, s, primaries=primaries, tier_start=tier_start,
                group_epoch_plans=group_plans, is_shared=is_shared,
            )
            series_rate = series_cal["tokens_per_pct"] if series_cal else None
        series_payload.append(
            {
                "label": s,
                "window": next((key.split("/", 1)[1] for key, label in LABELS.items()
                                if label == ACCOUNT_SERIES_BASE.get(s, s)), None),
                "color": colors[s],
                "focus": s in focus,
                "dim": session,
                "window_usd": round(win_usd, 4),
                "point_usd": point_usd,
                "token_modes": None if session or not series_cal else series_cal["token_modes"],
                "tokens_per_pct": None if session or series_rate is None else round(series_rate, 4),
                "flagship_tokens_per_pct": None if session or series_cal is None else series_cal["flagship_tokens_per_pct"],
                "api_usd_per_pct": None if session or series_cal is None else series_cal["api_usd_per_pct"],
                "flagship_unit": None if session or series_cal is None else series_cal["flagship_unit"],
                "t": [int(ts.timestamp()) for ts in g["ts_local"]],
                "y": [None if pd.isna(v) else round(float(v), 2) for v in g["remaining_percent"]],
                "resets_at": _series_reset_unix(g),
            }
        )
        if s not in focus:
            continue
        tick_payload.append(
            {
                "color": colors[s],
                "pts": [[int(t.timestamp()), float(y)] for t, y in _burn_density_ticks(g)],
            }
        )
        # Budget guide reaches zero at the reported reset deadline.
        # An empty guide (no deadline, no observed reset) must not take a
        # legend row. uPlot lists every budget group; Plotly only draws segs.
        budget_segs = [
            [[int(t.timestamp()), round(y, 3)] for t, y in seg]
            for seg in budget_line(g, s)
        ]
        if budget_segs:
            rate_payload.append(
                {
                    "label": "Budget",
                    "tooltip": "Pace to reset\nOpen window: reported deadline\nHistory: may end at an observed refill\nAn observed refill is not a published schedule.",
                    "color": colors[s],
                    "segs": budget_segs,
                }
            )
        inf_segs = inferred_history(g, s)
        if inf_segs:
            inferred_payload.append(
                {
                    "label": "Estimated since last reset",
                    "color": colors[s],
                    "segs": [
                        [[int(t.timestamp()), round(y, 3)] for t, y in seg]
                        for seg in inf_segs
                    ],
                }
            )
    credits = credits or []
    primary = focus[0] if focus else PRIMARY_SERIES.get(vendor, "")
    util_series, alloc_split = _plan_utilisation_series(
        vendor, [s["label"] for s in series_payload], primary,
    )
    share = _agy_window_share(df, vendor)
    if share < 1.0 and alloc_split == 1.0:
        alloc_split = share
    splits = {label: alloc_split for label in util_series}
    for item in series_payload:
        if item["label"] in splits and splits[item["label"]] != 1.0:
            item["share"] = splits[item["label"]]
    rlist = _reset_plot_markers(resets, credits, vendor, colors, splits)
    badge = credit_badge(credits, vendor)
    value_events = _utilisation_events(resets, credits, vendor, util_series, alloc_split)
    # Quota periods ending in the view, plus each utilisation series' latest reading.
    # Keep usage separate from loss: still-spendable quota is never called lost.
    # Antigravity's two week buckets share one subscription with no published split.
    free_plan = subscription.get("monthly_usd") == 0
    util_set = set(util_series)
    sliding_labels = {
        label for label in util_series
        if deadline_is_sliding(sub[sub["series"] == label])
    }
    usage_periods = [
        {"t": int(r.at.timestamp()), "used_pct": max(0.0, min(100.0, r.used_before)),
         "allocation_usd": _allocation_usd(r.window_usd, alloc_split, free_plan=free_plan),
         "period_ok": True,
         "active": False}
        for r in resets if r.vendor == vendor and r.series in util_set and not is_plan_change(r)
    ]
    usage_periods.extend(
        {"t": int(c.expires_at.timestamp()), "used_pct": 0.0,
         "allocation_usd": c.window_usd if c.window_usd else (0.0 if free_plan else None),
         "period_ok": True,
         "active": False}
        for c in credits if c.vendor == vendor and c.status == "expired" and c.expires_at
    )
    for label in util_series:
        data = next((s for s in series_payload if s["label"] == label), None)
        if not data:
            continue
        latest = next((i for i in range(len(data["y"]) - 1, -1, -1)
                       if data["y"][i] is not None), None)
        if latest is None:
            continue
        price = data["point_usd"][latest]
        sliding = label in sliding_labels
        usage_periods.append({
            "t": data["t"][latest],
            "used_pct": max(0.0, min(100.0, 100.0 - data["y"][latest])),
            # A sliding deadline is not the catalog week. Its price stays unknown.
            "allocation_usd": None if sliding else _allocation_usd(price, alloc_split, free_plan=free_plan),
            "period_ok": not sliding,
            "active": True,
        })
    total_loss = max(0.0, sum(e["usd"] for e in value_events if e["usd"] is not None))
    if any(e["usd"] is None for e in value_events):
        subtitle = "Underutilised value unknown"
    elif total_loss >= 0.5:
        subtitle = f"${total_loss:.0f} underutilised · estimate"
    else:
        subtitle = "Nothing lost"
    boost_states_list = boosts or []
    b_badge = boost_badge(boost_states_list, provider)
    # Each login's own reset credits; never another account's.
    if vendor in ACCOUNT_VENDOR_BASE:
        credit_rows = (df.attrs.get("credit_rows_by_vendor") or {}).get(vendor, [])
    else:
        credit_rows = df.attrs.get("credit_rows", [])
    credit_rows = [r for r in credit_rows if r.get("provider") == provider]
    probe = latest_probe(credit_rows).get(provider, {})
    credit_block = summarize(credit_rows).get(provider, {})
    window = ACCOUNT_SERIES_BASE.get(primary, primary).split(" ")[-1].lower()
    usable = usable_credits(credit_rows, provider, window)
    account = ACCOUNT_VENDOR_ACCOUNT.get(vendor) or (source or {}).get("account")
    account_alias = account_labels().get((account or "").lower())
    account_label = account_alias or (
        "personal" if not ACCOUNT_VENDOR_ACCOUNT.get(vendor) else (account or "unknown").split("@")[0])
    reset_inventory = None
    if provider == "claude" and account:
        from ai_quotas.claude_reset_store import inventory_from_rows
        from ai_quotas.claude_reset_worker import is_configured

        reading = inventory_from_rows(account, credit_rows)
        if is_configured(account) or reading.get("attempted_at"):
            reset_inventory = reading
    elif provider == "codex" and account:
        reset_inventory = _codex_inventory(credit_rows, account)
    return {
        "vendor": vendor,
        "reset_inventory": reset_inventory,
        "account_label": account_label,
        # Set by the owner ([account_labels] / AI_QUOTAS_ACCOUNT_LABELS_JSON); the header shows it.
        "account_alias": account_alias,
        "provider": provider,
        "model_limits": _agy_panel_observations(df, vendor, caps=True),
        "argon_quota": _agy_argon_quota(df, vendor),
        "declared_subscription": declared,
        "google_ai_billing": _google_ai_billing(account) if provider == "agy" else None,
        "missing_windows": _agy_panel_observations(df, vendor, caps=False),
        "short_reading": _agy_short_reading(df, vendor),
        "account": ACCOUNT_VENDOR_ACCOUNT.get(vendor),
        # Where the latest reading came from: vendor login + sampling device.
        "source": source,
        "credits_balance": (df.attrs.get("credits_balance") or {}).get(vendor),
        "checkout": _CHECKOUT,
        "troubleshoot_bin": _troubleshoot_bin(),
        "sampled_at": max((s["t"][-1] for s in series_payload if s["focus"] and s["t"]), default=None),
        "title": declared["title"] if declared else panel_title(vendor, subscription),
        "distinguish": DISTINGUISH_QUOTE if base in ("Gemini", "Antigravity") else "",
        "subtitle": subtitle,
        "subscription": {**subscription, "provider": provider,
                         "window_hours": WINDOW_HOURS.get(primary, 168),
                         "settings_url": env_or_dotenv("AI_QUOTAS_SETTINGS_URL"),
                         "basis": subscriptions.describe(subscription, WINDOW_HOURS.get(primary, 168))},
        "underutilised": {"events": value_events,
                          "scope": "Observed quota renewals and expired reset credits; current spendable quota is excluded."},
        "usage_periods": usage_periods,
        "boosts": {
            "badge": b_badge,
            "items": [s for s in boost_states_list if s.get("provider") == provider],
        },
        "reset_credits": {
            "available": len(usable),
            "status": credit_block.get("status") or probe.get("status") or "unknown",
            "checked_at": probe.get("ts"),
            "relaxation": burn_relaxation(usable),
            "next_expiry": min((c["expires_at"] for c in usable if c.get("expires_at")), default=None),
            "badge": badge,
            "items": [
                {
                    "credit_id": e.credit_id,
                    "title": e.title,
                    "status": e.status,
                    "expires_at": e.expires_at.isoformat() if e.expires_at else None,
                    "money_usd": round(e.money_usd, 2),
                    "label": e.money_label,
                }
                for e in credits
                if e.vendor == vendor
            ],
        },
        "series": series_payload,
        "burn_ticks": tick_payload,
        "budget": [] if _agy_panel_observations(df, vendor, caps=False) else rate_payload,
        "inferred": inferred_payload,
        "configured": any(
            s["t"] and any(y is not None for y in s["y"]) for s in series_payload
        ),
        "setup": {**VENDOR_SETUP.get(vendor, {
            "provider": provider, "source": "cli",
            "need": "Not configured",
            "body": "Collect a sample after this vendor is signed in.",
            "command": "make sample",
        }), **((df.attrs.get("setups") or {}).get(vendor) or {})},
        "resets": rlist,
        "spend": daily_spend_for_vendor(spend_rows, vendor, primaries=primaries),
        "token_calibration": cal,
        "utilization": usage_summary(sub, spend_rows, vendor, primaries, cal, shared=is_shared),
        "sanity_alerts": [],
    }


def _attach_panel_sanity_alerts(panels: list[dict], alerts: list[dict]) -> None:
    """Attach each sanity alert to its matching panel(s) for per-card warning popovers."""
    for panel in panels:
        p_prov = str(panel.get("provider") or (panel.get("subscription") or {}).get("provider") or "").lower()
        p_acct = ((panel.get("source") or {}).get("account") or panel.get("account") or "").strip().lower() or None
        p_vendor = panel.get("vendor")
        matched = []
        for alert in alerts:
            a_prov = str(alert.get("provider") or "").lower()
            a_acct = (alert.get("account") or "").strip().lower() or None
            a_vendor = alert.get("vendor")
            if a_prov != p_prov:
                continue
            if a_acct and p_acct and a_acct == p_acct:
                matched.append(alert)
            elif not a_acct and a_vendor and a_vendor == p_vendor:
                matched.append(alert)
        panel["sanity_alerts"] = matched


def _estimate_tokens_per_pct(
    refs: list[tuple[float, float, float, int | None]],
    t_usd: float,
    t_mult: int | None,
) -> float | None:
    if t_mult and t_mult > 0:
        same = next((r_tpp for r_tpp, _, _, r_mult in refs if r_mult == t_mult), None)
        if same is not None:
            return same
        scaled = next(
            (r_tpp * (t_mult / r_mult) for r_tpp, _, _, r_mult in refs if r_mult and r_mult > 0),
            None,
        )
        if scaled is not None:
            return scaled
    return next(
        (r_tpp * (t_usd / r_usd) for r_tpp, _, r_usd, _ in refs if 0.9 <= (t_usd / r_usd) <= 1.1),
        None,
    )


def _calibrated_provider_refs(
    panels: list[dict],
) -> dict[str, list[tuple[float, float, float, int | None]]]:
    refs_by_provider: dict[str, list[tuple[float, float, float, int | None]]] = {}
    for p in panels:
        if not p.get("configured") or (p.get("google_ai_billing") or {}).get("cancelled"):
            continue
        sub = p.get("subscription") or {}
        r_usd = float(sub.get("monthly_usd") or 0.0)
        cal = p.get("token_calibration")
        if r_usd <= 0 or not isinstance(cal, dict):
            continue
        r_tpp = float(cal.get("tokens_per_pct") or 0.0)
        r_burn = float(cal.get("burn_pct_sampled") or 0.0)
        if r_tpp <= 0 or r_burn < 5.0:
            continue
        prov = str(p.get("provider") or sub.get("provider") or "").lower()
        r_mult = subscriptions._plan_multiplier(prov, sub.get("plan"))
        refs_by_provider.setdefault(prov, []).append((r_tpp, r_burn, r_usd, r_mult))
    for refs in refs_by_provider.values():
        refs.sort(key=lambda item: item[1], reverse=True)
    return refs_by_provider


def _fill_uncalibrated_series_tokens_per_pct(panels: list[dict]) -> None:
    """Estimate display tokens_per_pct on newly upgraded paid panels from calibrated siblings."""
    refs_by_provider = _calibrated_provider_refs(panels)
    for panel in panels:
        if not panel.get("configured") or (panel.get("google_ai_billing") or {}).get("cancelled"):
            continue
        if panel.get("token_calibration") is not None:
            continue
        sub = panel.get("subscription") or {}
        t_usd = float(sub.get("monthly_usd") or 0.0)
        if t_usd <= 0:
            continue
        non_dim = [s for s in (panel.get("series") or []) if not s.get("dim") and s.get("window") != "week_fable"]
        if not non_dim or any(s.get("tokens_per_pct") is not None for s in non_dim):
            continue
        prov = str(panel.get("provider") or sub.get("provider") or "").lower()
        t_mult = subscriptions._plan_multiplier(prov, sub.get("plan"))
        est_tpp = _estimate_tokens_per_pct(refs_by_provider.get(prov, []), t_usd, t_mult)
        if est_tpp and est_tpp > 0:
            rounded = round(est_tpp, 4)
            for s in non_dim:
                s["tokens_per_pct"] = rounded
                s["tokens_per_pct_estimated"] = True


def write_subscription_snapshot(out_root: Path, payload: dict) -> None:
    """Publish the same subscription controls and data without the chart series."""
    panel_fields = ("vendor", "provider", "account", "account_alias", "source", "subscription")
    snapshot = {
        "shell_version": payload["shell_version"],
        "release_commit": payload["release_commit"],
        "written_at": payload["written_at"],
        "sanity_check": payload["sanity_check"],
        "panels": [
            {key: panel[key] for key in panel_fields if key in panel}
            for panel in payload["panels"]
        ],
    }
    _write_cached(out_root / SUBSCRIPTION_SNAPSHOT_NAME, json.dumps(snapshot, separators=(",", ":")))


def write_panels(
    df,
    resets,
    cutoff,
    out_root: Path,
    spend_rows: list | None = None,
    credits: list | None = None,
    boosts: list | None = None,
) -> Path:
    """``panels.json``: the data both engine pages fetch and redraw in place.

    Written atomically with a ``.gz`` sibling. Carries ``shell_version`` so a
    page whose sources were redeployed reloads itself once.
    """
    vendors = panel_vendors(df)
    acct_hints = subscription_history.load_account_hints()
    panels = [
        _vendor_panel_payload(
            df, resets, v, spend_rows=spend_rows, credits=credits, boosts=boosts,
            acct_hints=acct_hints,
        )
        for v in vendors
    ]
    _fill_uncalibrated_series_tokens_per_pct(panels)
    proportions = cost_sanity.evaluate_cost_proportions(
        panels,
        shared_keys=acct_hints["shared_keys"],
        shared_notes=acct_hints["shared_notes"],
        employer_keys=acct_hints["employer_keys"],
    )
    billing = billing_audit.evaluate_billing(panels)
    timeline = subscription_history.build_subscription_timeline(
        df, resets, spend_rows, panels, proportions, billing, hints=acct_hints
    )
    all_alerts = [d for d in timeline["discrepancies"] if d.get("severity") == "warn"]
    _attach_panel_sanity_alerts(panels, all_alerts)
    print(
        f"{datetime.now().isoformat(timespec='seconds')} sanity-check: "
        f"{len(all_alerts)} alerts ({len(proportions['alerts'])} proportion, "
        f"{len(billing['alerts'])} billing) across {len(proportions['rows'])} plans"
        + (f" billing_error={billing['error']}" if billing.get("error") else ""),
        file=sys.stderr,
        flush=True,
    )
    payload = {
        "shell_version": SHELL_VERSION,
        "release_commit": _release_commit(),
        "written_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cutoff": cutoff.isoformat(),
        "vendors": vendors,
        "panels": panels,
        "api_tracking": api_tracking.snapshot(panels),
        "service_usage": df.attrs.get("service_usage", {}),
        "sanity_check": {
            "alerts": all_alerts,
            "proportions": proportions,
            "billing": billing,
            "timeline": timeline,
        },
    }
    path = out_root / PANELS_NAME
    _write_cached(path, json.dumps(payload, separators=(",", ":")))
    write_subscription_snapshot(out_root, payload)
    return path


def plot_plotly(out_root: Path, *_args, **_kwargs) -> None:
    """Static day shell: all 4 vendors, plots-per-row control, auto-scale on resize.

    Data comes from ``panels.json`` (see ``write_panels``); extra positional
    arguments are accepted for older callers and ignored.
    """
    d = out_root / "03_plotly"
    d.mkdir(parents=True, exist_ok=True)
    # drop stale per-vendor pages from the old layout
    for stale in d.glob("*.html"):
        if stale.name != "index.html":
            stale.unlink(missing_ok=True)
    path = d / "index.html"
    _write_cached(path, _fill(_static("plotly.html"), _shell_mapping()))
    _register("03 plotly", path, "day · light Plotly · 4 vendors")


def plot_uplot(out_root: Path, *_args, **_kwargs) -> None:
    """Static night shell: all 4 vendors, plots-per-row control, auto-scale on resize."""
    d = out_root / "10_uplot"
    d.mkdir(parents=True, exist_ok=True)
    # drop stale per-vendor pages from the old layout
    for stale in d.glob("*.html"):
        if stale.name != "index.html":
            stale.unlink(missing_ok=True)
    path = d / "index.html"
    _write_cached(path, _fill(_static("uplot.html"), _shell_mapping()))
    _register("10 uplot", path, "night · dark uPlot · 4 vendors")


def _spend_index_rows(strips: dict) -> str:
    """HTML rows: one per day, tokens (and $ when known) per vendor."""
    if not strips:
        return "<tr><td colspan='5'>no spend harvest</td></tr>"
    days = [d["date"] for d in next(iter(strips.values()), [])]
    if not days:
        return "<tr><td colspan='5'>no spend harvest</td></tr>"
    by_v = {v: {d["date"]: d for d in rows} for v, rows in strips.items()}
    out = []
    any_tok = False
    for date in days:
        label = next(
            (by_v[v][date]["day"] for v in VENDORS if date in by_v.get(v, {})),
            date,
        )
        cells = [f"<td>{label}</td>"]
        for v in ("Claude", "Codex", "Grok", "Gemini"):
            d = by_v.get(v, {}).get(date) or {}
            tok = int(d.get("tokens") or 0)
            if tok:
                any_tok = True
            cost = d.get("cost_usd")
            if tok == 0 and cost is None:
                cells.append("<td>—</td>")
            elif cost is None:
                cells.append(f"<td>{tok:,}</td>")
            else:
                cells.append(f"<td>{tok:,} · ${cost:.2f}</td>")
        out.append("<tr>" + "".join(cells) + "</tr>")
    if not any_tok:
        return "<tr><td colspan='5'>no spend harvest</td></tr>"
    return "".join(out)


def _credit_index_rows(credits: list) -> str:
    if not credits:
        return "<tr><td colspan='5'>none seen yet</td></tr>"
    out = []
    for e in credits:
        exp = _local(e.expires_at).strftime("%d %b %H:%M") if e.expires_at else "?"
        ended = _local(e.ended_at).strftime("%d %b %H:%M") if e.ended_at else ""
        cls = "free" if e.money_usd > 0 else ("burn" if e.money_usd < 0 else "")
        out.append(
            f"<tr><td>{e.vendor}</td><td>{e.title} <code>{e.credit_id}</code></td>"
            f"<td>{e.status}{(' · ' + ended) if ended else ''}</td><td>{exp}</td>"
            f"<td class='{cls}'>{e.money_label}</td></tr>"
        )
    return "".join(out)


def write_index(
    resets, cutoff, out_root: Path, strips: dict | None = None, credits: list | None = None
) -> Path:
    credits = credits or []
    rows = []
    for name, path, note in RESULTS:
        rel = path.relative_to(out_root).as_posix()
        rows.append(
            f"<tr><td><b>{name}</b></td><td><a href='{rel}'>{rel}</a></td><td>{note}</td></tr>"
        )
    reset_lines = "".join(
        f"<li><b>{r.vendor}</b> {r.series} @ {_local(r.at).strftime('%d %b %H:%M')} "
        f"rem {r.remaining_before:.0f}% · {r.label}</li>"
        for r in resets
    )
    money_rows = ""
    for vendor in VENDORS:
        series = money_series(vendor, resets)
        events = underutilised_events(resets, credits, vendor, series)
        if vendor == "Antigravity" and not events:
            continue
        missing = sum(e["usd"] is None for e in events)
        total = max(0, sum(e["usd"] for e in events if e["usd"] is not None))
        amount = "unknown" if missing else f"${total:.0f}"
        label = vendor
        if vendor == "Gemini":
            label = "Gemini"
        elif vendor == "Antigravity":
            label = "Antigravity"
        money_rows += f"<tr><td>{label}</td><td>{amount}</td><td>{len(events)}</td><td>{missing}</td></tr>"
    spend_rows_html = _spend_index_rows(strips or {})
    html = _fill(
        _static("index.html"),
        {
            "__CUTOFF__": cutoff.isoformat(),
            "__MONEY_ROWS__": money_rows,
            "__RESET_LINES__": reset_lines or "<li>none</li>",
            "__DASHBOARD_ROWS__": "".join(rows),
            "__SPEND_ROWS__": spend_rows_html,
            "__CREDIT_ROWS__": _credit_index_rows(credits),
        },
    )
    path = out_root / "00_INDEX.html"
    path.write_text(html, encoding="utf-8")
    (out_root / "money.txt").write_text(
        format_money_report(resets, credits) + "\n", encoding="utf-8"
    )
    return path


def _codex_inventory(rows: list[dict], account: str) -> dict | None:
    """Show the most recent complete listing for this login, including an explicit zero."""
    mine = [r for r in rows if r.get("provider") == "codex" and r.get("account") == account]
    attempt = latest_probe(mine).get("codex")
    if not attempt:
        return None
    answered = [r for r in mine if r.get("status") in {"available", "none"}]
    verified = latest_probe(answered).get("codex", {}).get("ts")
    tick = [r for r in answered if r["ts"] == verified]
    credits = summarize(tick).get("codex", {}).get("credits", [])
    groups = {}
    for credit in credits:
        key = (credit.get("title") or "Full reset", credit.get("expires_at"))
        groups[key] = groups.get(key, 0) + 1
    failed = attempt.get("status") not in {"available", "none"}
    return {
        "account": account, "checked_at": verified, "attempted_at": attempt["ts"],
        "status": "error" if failed else "ok",
        "error": (attempt.get("reason") or "Codex reset inventory unavailable") if failed else None,
        "groups": [{"title": title, "expires_at": expiry, "count": count}
                   for (title, expiry), count in sorted(groups.items(), key=lambda g: g[0][1] or "~")],
    }


def _split_credits(df, resets, rows: list[dict]) -> tuple[list[dict], list]:
    """Primary-login credit rows + credit events for every login's panel.

    Credit states are derived per login: an empty answer from one account is
    never read as another account's redemption, and counts never add up
    across accounts.
    """
    primaries = dict(df.attrs.get("primaries") or {})
    for provider, account in primary_accounts(rows).items():
        primaries.setdefault(provider, account)
        if primaries[provider] is None:
            primaries[provider] = account
    primary, others = split_accounts(rows, primaries)
    events = load_credit_events(None, resets=resets, df=df, rows=primary)
    by_vendor: dict[str, list[dict]] = {}
    for (provider, account), group in others.items():
        vendor = provider_vendor(provider)
        if not vendor:
            continue
        name = register_account_vendor(vendor, account)
        by_vendor[name] = group
        events += load_credit_events(None, resets=resets, df=df, rows=group, panel_vendor=name)
    df.attrs["credit_rows_by_vendor"] = Shared(by_vendor)
    extra = list(df.attrs.get("extra_vendors") or [])
    df.attrs["extra_vendors"] = SharedList(sorted(set(extra) | set(by_vendor)))
    return SharedList(primary), events


def _copy_chart_vendor(out_root: Path) -> None:
    """Copy the pinned Plotly and uPlot files, licenses included, next to the pages."""
    src = files("ai_quotas.plots.static").joinpath("vendor")
    dest = out_root / "vendor"
    dest.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        if not item.is_file():
            continue
        data = item.read_bytes()
        target = dest / item.name
        if target.is_file() and target.read_bytes() == data:
            continue
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)


def generate_plots(
    *,
    samples: Path | None = None,
    out_dir: Path | None = None,
    engines: tuple[str, ...] = ("plotly", "uplot"),
    write_index_page: bool = True,
    write_squares: bool = False,
) -> dict:
    """Prepare data and write dashboards. Returns paths dict.

    HTML shells load the pinned Plotly and uPlot files from ``vendor/`` next
    to the pages and fetch ``panels.json``. ``pandas`` is required
    (``ai-quotas[plot]``).
    """
    global RESULTS
    RESULTS = []
    out_root = Path(out_dir) if out_dir is not None else default_plots_dir()
    out_root.mkdir(parents=True, exist_ok=True)
    df, resets, cutoff = prepare(samples, out_dir=out_root)
    spend_rows = _load_spend_rows(samples)
    resets = annotate_reset_tokens(resets, df, spend_rows)
    all_credits = load_reset_credits(samples_path(samples))
    credit_rows, credits = _split_credits(df, resets, all_credits)
    df.attrs["credit_rows"] = credit_rows
    boosts = _load_boost_states(samples)
    views = {}
    now = datetime.now().astimezone()
    shown = df["vendor"].dropna().unique().tolist() if "vendor" in df else []
    hide_orca = bool(df.attrs.get("hide_orca_antigravity"))
    for vendor in VENDORS:
        if hide_orca and vendor == "Antigravity":
            continue
        provider = _VENDOR_PROVIDER.get(vendor, vendor.lower())
        plan = plan_at(df, vendor, now)
        # Every plan an account of this provider reports now: "Set cost" on an
        # extra account (a work Team seat) saves that account's plan.
        plans = [p for v in [vendor, *sorted(v for v in shown if v != vendor and base_vendor(v) == vendor)]
                 if (p := plan_at(df, v, now))]
        views[provider] = {**subscriptions.resolve(provider, plan),
                           "plans": list(dict.fromkeys(plans)),
                           "window_hours": WINDOW_HOURS.get(PRIMARY_SERIES.get(vendor), 168)}
    view_path = out_root / "subscriptions-view.json"
    view_temp = view_path.with_suffix(".tmp")
    view_temp.write_text(json.dumps(views), encoding="utf-8")
    view_temp.replace(view_path)
    strips = {v: daily_spend_for_vendor(spend_rows, v) for v in VENDORS}
    panels = write_panels(df, resets, cutoff, out_root, spend_rows, credits, boosts)
    if "plotly" in engines or "uplot" in engines:
        _copy_chart_vendor(out_root)
    if "plotly" in engines:
        plot_plotly(out_root)
    if "uplot" in engines:
        plot_uplot(out_root)
    # engines=() still used to reach write_index and wipe 00_INDEX.html. A panels-only
    # refresh (the morning report) must leave the dashboard index alone.
    index = write_index(resets, cutoff, out_root, strips, credits) if write_index_page else None
    if index is None and (out_root / "00_INDEX.html").is_file():
        index = out_root / "00_INDEX.html"
    if write_squares:
        from ai_quotas.squares_web import write_squares_static
        write_squares_static(out_root, samples_path(samples), credit_rows=all_credits)
    return {
        "out_dir": out_root,
        "index": index,
        "panels": panels,
        "money": out_root / "money.txt",
        "cutoff": cutoff,
        "n_resets": len(resets),
        "n_reset_credits": len(credits),
        "n_rows": len(df),
        "sampled_at": df["ts"].max().isoformat() if not df.empty else None,
        "dashboards": [p for _, p, _ in RESULTS],
    }
