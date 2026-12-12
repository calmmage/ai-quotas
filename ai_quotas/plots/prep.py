"""Quota samples for plotting: % remaining, family colors, reset from used drops.

Rules (Petr 11 Aug 2026):
- Drop samples before the long collection gap (~20d hole after Jul 28).
- One plot per vendor always (Claude / Codex / Grok / Gemini).
  Grok Bot is not a separate entity: its pool is the Grok quota (Petr,
  19 Oct 2026), so it is neither sampled nor drawn.
  Gemini week/5h is the Gemini row. Antigravity's Claude+GPT bucket is excluded.
- Reset = a used% drop that clears the noise floor, or a published deadline
  this sample crossed when the next deadline opened. A 1–2 point wiggle that
  is not on that date stays noise.
- False refill: remaining jumps up then snaps back to the previous used%
  within 3h — drop those samples (Petr 07 Sep 2026).
- Y axis for plots = % remaining = 100 - used.
- Colors match ai-quotas family: Claude orange, Codex blue, Grok green, Gemini purple.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from ai_quotas.accounts import (
    account_key, account_of, latest_source, primary_accounts, relogin_command, split_accounts,
)
from ai_quotas.core import load_samples, orca_antigravity_hidden
from ai_quotas.paths import data_dir, database_path, samples_path
from ai_quotas.reset_credits import credit_states, parse_ts as parse_credit_ts, summarize as summarize_credits
from ai_quotas.spend_profiles import is_agy_excluded_model
from ai_quotas.storage import load_reset_credits
from ai_quotas import subscriptions

# Default runtime output (gitignored): ~/.local/share/ai-quotas/plots
# Samples resolve through the shared SQLite/legacy-JSONL storage layer.

# After the Jul28→Aug7 black hole; anything earlier is dropped entirely.
MIN_TS_LOCAL_DEFAULT = datetime(2026, 8, 7, 0, 0, 0)  # filled with local tz in load

KEEP_WINDOWS = {
    "claude": {"week", "week_fable", "5h"},
    "codex": {"week", "5h"},
    "grok": {"week", "month"},
    "agy": {
        "week_gemini_pro",
        "5h_gemini_pro",
        "week_gemini_argon",
        "5h_gemini_argon",
    },
    "openrouter": {"credits", "free_daily"},
    "kimi": {"week"},
    "minimax": {"week"},
    "opencode": {"week"},
    "antigravity": {"week"},
    "muse": {"week", "5h"},
}

LABELS = {
    "claude/week_fable": "Claude Fable",
    "claude/week": "Claude week",
    "claude/5h": "Claude 5h",
    "codex/week": "Codex week",
    "codex/5h": "Codex 5h",
    "grok/week": "Grok week",
    "grok/month": "Grok month",
    "agy/week_gemini_pro": "Gemini week",
    "agy/5h_gemini_pro": "Gemini 5h",
    "agy/week_gemini_argon": "Argon week",
    "agy/5h_gemini_argon": "Argon 5h",
    "openrouter/credits": "OpenRouter",
    "openrouter/free_daily": "OpenRouter free",
    "kimi/week": "Kimi week",
    "minimax/week": "MiniMax week",
    "opencode/week": "OpenCode week",
    "antigravity/week": "Antigravity week",
    "muse/week": "Muse week",
    "muse/5h": "Muse 5h",
}

VENDOR_OF = {
    "Claude Fable": "Claude",
    "Claude week": "Claude",
    "Claude 5h": "Claude",
    "Codex week": "Codex",
    "Codex 5h": "Codex",
    "Grok week": "Grok",
    "Grok month": "Grok",
    "Gemini week": "Gemini",
    "Gemini 5h": "Gemini",
    "Argon week": "Gemini",
    "Argon 5h": "Gemini",
    "OpenRouter": "OpenRouter",
    "OpenRouter free": "OpenRouter",
    "Kimi week": "Kimi",
    "MiniMax week": "MiniMax",
    "OpenCode week": "OpenCode",
    "Antigravity week": "Antigravity",
    "Muse week": "Muse",
    "Muse 5h": "Muse",
}

VENDORS = [
    "Claude", "Codex", "Grok", "Gemini",
    "OpenRouter", "Kimi", "MiniMax", "OpenCode", "Antigravity", "Muse",
]

# Family colors — same family = same hue; intensity = window
COLORS = {
    "Claude Fable": "#E67E22",
    "Claude week": "#C49A6C",
    "Claude 5h": "#E8B84A",
    "Codex week": "#5B9BD5",
    "Codex 5h": "#61BFAA",
    "Grok week": "#7CB87C",
    "Grok month": "#2E7D4F",
    "Gemini week": "#6B3F8A",
    "Gemini 5h": "#C9A0DC",
    "Argon week": "#D6336C",
    "Argon 5h": "#D67999",
    "OpenRouter": "#8B8F98",
    "OpenRouter free": "#A8ABB3",
    "Kimi week": "#C45C26",
    "MiniMax week": "#3D8B8B",
    "OpenCode week": "#6B7C3D",
    "Antigravity week": "#5C6BC0",
    "Muse week": "#1877F2",
    "Muse 5h": "#5B9FEA",
}

# How an unconfigured vendor becomes a plot. Orca extras are sampled from
# `orca account list --json` rateLimits (Kimi, MiniMax, OpenCode, Antigravity).
# Muse Code is a native CLI (`muse serve` MSP usage/read), not an Orca extra.
VENDOR_SETUP = {
    "Claude": {
        "provider": "claude", "source": "cli",
        "need": "Claude CLI signed in",
        "body": "Log into the Claude CLI on this machine, then collect a sample.",
        "command": "make sample",
    },
    "Codex": {
        "provider": "codex", "source": "cli",
        "need": "Codex CLI or CodexBar",
        "body": "Sign into the Codex CLI (and/or CodexBar), then collect a sample.",
        "command": "make sample",
    },
    "Grok": {
        "provider": "grok", "source": "cli",
        "need": "Grok CLI signed in",
        "body": "Run grok login, then collect a sample. If sampling still fails: make grok-fix.",
        "command": "make sample",
    },
    "Gemini": {
        "provider": "agy", "source": "cli",
        "need": "Gemini CLI or extra adapter",
        "body": "Connect Gemini CLI, then collect a sample.",
        "command": "make sample",
    },
    "OpenRouter": {
        "provider": "openrouter", "source": "env",
        "need": "OPENROUTER_API_KEY",
        "body": "Set OPENROUTER_API_KEY, then collect a sample.",
        "command": "make sample",
    },
    "Kimi": {
        "provider": "kimi", "source": "orca",
        "need": "Kimi Code signed in through Orca",
        "body": "Sign in to Kimi Code in Orca, then collect a sample.",
        "command": "make sample",
    },
    "MiniMax": {
        "provider": "minimax", "source": "orca",
        "need": "MiniMax session in Orca",
        "body": "Add the MiniMax session in Orca, then collect a sample.",
        "command": "make sample",
    },
    "OpenCode": {
        "provider": "opencode", "source": "orca",
        "need": "OpenCode Go session in Orca",
        "body": "Set the OpenCode session in Orca, then collect a sample.",
        "command": "make sample",
    },
    "Antigravity": {
        "provider": "antigravity", "source": "orca",
        "need": "Gemini CLI connected in Orca",
        "body": "Connect Gemini CLI in Orca to show Code Assist quota.",
        "command": "make sample",
    },
    "Muse": {
        "provider": "muse", "source": "cli",
        "need": "Muse Code signed in",
        "body": "Run muse login with a Meta account, then collect a sample.",
        "command": "muse login",
    },
}

# Reset detection (on used%):
#   - goes to ~0 from meaningful use  → always reset
#   - absolute drop ≥ SIG_ABS         → reset
#   - relative drop ≥ SIG_REL of prior → reset
# Noise guard: 1%→0% or 2%→0% is not a reset by itself (need prior ≥
# TO_ZERO_MIN_PRIOR). A published deadline this sample crossed, with the next
# deadline opened, is the periodic reset even from 0–2% used.
TO_ZERO = 1.0
TO_ZERO_MIN_PRIOR = 3.0
SIG_ABS = 5.0
SIG_REL = 0.25
MAX_SAMPLE_GAP = timedelta(hours=3)
# Visual line-break only. Small holes (a few missed 30m samples, even overnight)
# stay connected — assume continuity. Longer collection outages hold the last
# remaining % (no invented burn). If a reported reset falls in the hole and
# remaining jumped up, the line jumps to 100% at that reset then holds until
# samples resume. Unexplained remaining jumps still insert NaN (Petr 14 Sep 2026).
LINE_BREAK_GAP = timedelta(hours=12)
# Series sampled only while a model cap is observed (agy "Individual quota
# reached"). Petr, 19 Oct 2026: "Gemini doesn't show argon / pro quota ... that's
# the most important one" — drawn on the Gemini panel, never gap-held.
OBSERVED_CAP_SERIES = {"Argon week"}
GAP_FILL_EPS = timedelta(seconds=1)
# False refill: remaining jumps up (used drops) then snaps back to the
# pre-jump used% within MAX_SAMPLE_GAP. Real resets stay high and burn down.
SNAP_ABS = 8.0
# Used% that spikes for one sample and comes back. The pace line does not
# open a segment on the recovery. Money detection still marks it.
# Codex week, 16 Oct 2026: ~1% → 16% → 1% inside a few hours.
SPIKE_SPAN = timedelta(hours=6)
# A later slide of resets_at may run this far past one catalog window and
# the pace line still starts at the reset we observed. Past that, the
# one-window cap applies. Petr, 19 Oct 2026: the dotted line starts where
# the reset happened and ends at the estimated next reset.
KNOWN_RESET_SLACK = timedelta(days=6)


# ─── money valuation ─────────────────────────────────────────────────────────
HOURS_PER_MONTH = 30.0 * 24.0  # pro-rate base

# Expected full-window length, used to judge "before/after full window since last burn"
WINDOW_HOURS = {
    "Claude Fable": 7 * 24,
    "Claude week": 7 * 24,
    "Claude 5h": 5,
    "Codex week": 7 * 24,
    "Codex 5h": 5,
    "Grok week": 7 * 24,
    "Grok month": HOURS_PER_MONTH,
    "Gemini week": 7 * 24,
    "Gemini 5h": 5,
    "Argon week": 7 * 24,
    "Argon 5h": 5,
    "OpenRouter": HOURS_PER_MONTH,
    "OpenRouter free": 24,
    "Kimi week": 7 * 24,
    "MiniMax week": 7 * 24,
    "OpenCode week": 7 * 24,
    "Antigravity week": 7 * 24,
    "Muse week": 7 * 24,
    "Muse 5h": 5,
}

# Rolling session/rate-limit windows (5h) aren't purchased subscription blocks —
# they recycle many times a day regardless of usage, so pricing their leftover
# as lost/free $ is meaningless. Only price real subscription-cycle windows
# (week/month). Threshold in hours; 5h windows fall well under it.
MONEY_MIN_WINDOW_HOURS = 24.0

# Nested scoped windows sit inside the vendor's billed total (Claude
# weekly_scoped / Fable inside weekly_all). Pricing them independently
# double-counts the same subscription dollar (Petr 07 Sep 2026).
SCOPED_SERIES = {"Claude Fable"}


def is_priced_series(series: str) -> bool:
    """Whether leftover/used% of this series is valued as lost/gained $."""
    if series in SCOPED_SERIES:
        return False
    return float(WINDOW_HOURS.get(series, 0)) >= MONEY_MIN_WINDOW_HOURS


def annotates_reset(series: str) -> bool:
    """Whether this series gets vertical reset marks and $ pills on the plot.

    5h session windows refresh many times a day; drawing every refresh
    buries the week/month curves (Petr 17 Aug 2026). Scoped slices of a
    billed total (Claude Fable) are drawn as curves but not marked — the
    total window (Claude week / weekly_all) carries the $ (Petr 07 Sep 2026).
    """
    return is_priced_series(series)


# Subscription windows only — not rolling 5h session limits.
RESET_ANNOTATE = {s for s in LABELS.values() if annotates_reset(s)}


PLAN_CHANGE = "plan_change"


def is_plan_change(event) -> bool:
    return getattr(event, "kind", None) == PLAN_CHANGE


@dataclass(frozen=True)
class ResetEvent:
    series: str
    vendor: str
    at: datetime
    used_before: float
    used_after: float
    remaining_before: float
    remaining_after: float
    period_before: timedelta | None  # time since last BURN (None on first reset)
    label: str
    # money
    kind: str  # "burn" | "free" | "plan_change"
    money_usd: float  # + free money, − burn
    window_usd: float  # full-window $ value for this series
    expected_hours: float
    money_label: str  # e.g. "FREE +$12" / "BURN −$8"
    plan_confirmed: bool = True  # display only; raw plan edges always remain


def parse_ts(raw: str) -> datetime:
    text = raw.replace("Z", "+00:00")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def local_tz():
    return datetime.now().astimezone().tzinfo or timezone.utc


def fmt_delta(td: timedelta | None) -> str:
    if td is None:
        return "n/a"
    secs = max(0, int(td.total_seconds()))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def is_reset(used_before: float, used_after: float, *, rollover: bool = False) -> bool:
    """A used% change is a reset.

    Heuristic, with no deadline: to ~0 from used% ≥ 3, an absolute drop ≥ 5,
    or a relative drop ≥ 25% of a prior ≥ 3. A 1-point wiggle, including
    2% → 0%, is not a reset by itself.

    ``rollover`` is :func:`is_deadline_rollover`: this pair crossed the
    provider's published deadline and the next deadline opened. A refill to
    ~0 is then the periodic reset even when almost nothing was used
    (2% → 0%, or a flat 0%). A dip that is not on that date stays on the
    heuristic, so an unexpected wiggle is not priced as a lost week.
    """
    if rollover and used_after <= TO_ZERO and used_after <= used_before:
        return True
    if used_after >= used_before:
        return False
    drop = used_before - used_after
    if drop < 2.0:
        return False  # 1pp noise
    # to zero from real use
    if used_after <= TO_ZERO and used_before >= TO_ZERO_MIN_PRIOR:
        return True
    if drop >= SIG_ABS:
        return True
    if used_before >= TO_ZERO_MIN_PRIOR and (drop / used_before) >= SIG_REL:
        return True
    return False


def is_snapback(prior_used: float, trough_used: float, later_used: float) -> bool:
    """Later used% returned near the pre-reset level, not a gradual burn from the trough."""
    if later_used + SNAP_ABS < prior_used:
        return False
    if later_used - trough_used < SIG_ABS:
        return False
    return True


def glitch_reset_indices(ts: list[datetime], used: list[float]) -> list[int]:
    """Indices of false-refill samples: used% drops, then snaps back within MAX_SAMPLE_GAP.

    A real reset stays near the trough and then burns up gradually. A glitch
    (Codex week 44%→0%→44% in 30m on 03 Sep 2026) is dropped so it does not
    draw a 100% remaining spike or mint a FREE leftover-$ marker.
    """
    n = len(used)
    if n < 3:
        return []
    drop: set[int] = set()
    last_kept = 0
    i = 1
    while i < n:
        if not is_reset(used[last_kept], used[i]):
            last_kept = i
            i += 1
            continue
        prior = used[last_kept]
        trough = used[i]
        j = i
        snapped = False
        while j + 1 < n and (ts[j + 1] - ts[i]) <= MAX_SAMPLE_GAP:
            nxt = used[j + 1]
            if is_snapback(prior, trough, nxt):
                drop.update(range(i, j + 1))
                i = j + 1
                last_kept = i
                i += 1
                snapped = True
                break
            if nxt <= trough + SNAP_ABS:
                j += 1
                continue
            break
        if snapped:
            continue
        last_kept = i
        i += 1
    return sorted(drop)


def _as_dt(raw) -> datetime | None:
    """Parse a sample deadline / timestamp. None when missing or unparseable."""
    if raw is None:
        return None
    if isinstance(raw, float) and pd.isna(raw):
        return None
    if isinstance(raw, datetime):
        dt = raw
    else:
        try:
            dt = parse_ts(str(raw))
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def real_quota_rows(g: pd.DataFrame) -> pd.DataFrame:
    """Observed samples only — drop NaN line-breaks and collection-gap holds."""
    out = g.dropna(subset=["used_percent"])
    if "gap_fill" in out.columns:
        out = out.loc[~out["gap_fill"].astype(bool)]
    return out


def collection_gap_fill(prev, curr, series: str) -> list[dict]:
    """Synthetic points between two real samples across a large collection hole.

    Hold last remaining. If a reported reset falls in the hole and remaining
    jumped up, jump to 100% at that instant then hold 100 until collection
    resumes. Unexplained remaining jumps still get a NaN break.
    """
    if (curr.ts - prev.ts) <= LINE_BREAK_GAP:
        return []
    if ACCOUNT_SERIES_BASE.get(series, series) in OBSERVED_CAP_SERIES:
        # Argon rows exist only while a cap is observed: past the hole the
        # value is unknown, never a held 0%.
        return [{"ts": prev.ts + GAP_FILL_EPS, "series": series, "vendor": curr.vendor,
                 "used_percent": float("nan"), "remaining_percent": float("nan"),
                 "plan": None, "resets_at": None, "gap_fill": False}]

    def point(ts, used, remaining, *, resets_at=None, nan=False):
        return {
            "ts": ts,
            "series": series,
            "vendor": curr.vendor,
            "used_percent": float("nan") if nan else used,
            "remaining_percent": float("nan") if nan else remaining,
            "plan": None if nan else prev.plan,
            "resets_at": None if nan else resets_at,
            "gap_fill": not nan,
        }

    deadline = _as_dt(getattr(prev, "resets_at", None))
    jumped = is_reset(
        float(prev.used_percent),
        float(curr.used_percent),
        rollover=is_deadline_rollover(
            getattr(prev, "resets_at", None),
            getattr(curr, "resets_at", None),
            curr.ts,
        ),
    )
    in_gap = deadline is not None and prev.ts < deadline < curr.ts
    if jumped and not in_gap:
        return [point(prev.ts + GAP_FILL_EPS, 0.0, 0.0, nan=True)]
    out: list[dict] = []
    if jumped and in_gap:
        pre = deadline - GAP_FILL_EPS
        if pre > prev.ts:
            out.append(
                point(
                    pre,
                    float(prev.used_percent),
                    float(prev.remaining_percent),
                    resets_at=getattr(prev, "resets_at", None),
                )
            )
        out.append(point(deadline, 0.0, 100.0, resets_at=getattr(curr, "resets_at", None)))
        post = curr.ts - GAP_FILL_EPS
        if post > deadline:
            out.append(
                point(post, 0.0, 100.0, resets_at=getattr(curr, "resets_at", None))
            )
        return out
    hold_at = curr.ts - GAP_FILL_EPS
    if hold_at > prev.ts:
        out.append(
            point(
                hold_at,
                float(prev.used_percent),
                float(prev.remaining_percent),
                resets_at=getattr(prev, "resets_at", None),
            )
        )
    return out


def drop_glitch_reset_samples(df: pd.DataFrame) -> pd.DataFrame:
    """Remove false-refill rows per series. Call before large-gap NaN insertion."""
    if df.empty or "series" not in df.columns:
        return df
    pieces: list[pd.DataFrame] = []
    for _, g in df.groupby("series", sort=False):
        g = g.sort_values("ts")
        if len(g) < 3:
            pieces.append(g)
            continue
        ts = g["ts"].tolist()
        used = [float(x) for x in g["used_percent"]]
        drop = set(glitch_reset_indices(ts, used))
        if not drop:
            pieces.append(g)
            continue
        keep = [idx for pos, idx in enumerate(g.index) if pos not in drop]
        pieces.append(g.loc[keep])
    return pd.concat(pieces, ignore_index=True) if pieces else df


# ─── burn walk (shared by density ticks + rate line) ─────────────────────────


@dataclass(frozen=True)
class BurnWalk:
    """Reset- and gap-aware walk over one series' used% samples.

    Single owner of the "what counts as burn" semantics, so the density ticks
    and the %/h rate line can never disagree about resets, noise, or gaps.
    """

    ts: list[datetime]  # ts_local, NaN rows dropped, sorted
    used: list[float]
    cum: list[float]  # counted burn since the start of this segment
    seg: list[int]  # segment id; increments on a real reset OR a sampling gap
    inc: list[float]  # counted burn on (i-1 → i]; 0.0 at segment starts


def cumulative_burn(g: pd.DataFrame) -> BurnWalk:
    """Walk samples, accumulating burn within reset/gap-delimited segments.

    A real reset (per `is_reset`, including a published-deadline rollover) or a
    hole bigger than LINE_BREAK_GAP starts a new segment. Smaller holes stay in
    the same segment so burn ticks interpolate across them the same way the
    usage line stays connected. Sub-threshold downward jitter is clamped to
    zero burn but does NOT restart the segment — otherwise every noisy sample
    would look like a reset and pile ticks up against the top of the plot.
    """
    g = real_quota_rows(g).dropna(subset=["ts_local"]).sort_values("ts_local")
    ts = g["ts_local"].tolist()
    used = [float(x) for x in g["used_percent"]]
    if not ts:
        return BurnWalk([], [], [], [], [])
    deadlines = g["resets_at"].tolist() if "resets_at" in g.columns else [None] * len(ts)
    cum, seg, inc = [0.0], [0], [0.0]
    for i in range(1, len(used)):
        rollover = is_deadline_rollover(deadlines[i - 1], deadlines[i], ts[i])
        if (ts[i] - ts[i - 1]) > LINE_BREAK_GAP or is_reset(
            used[i - 1], used[i], rollover=rollover
        ):
            seg.append(seg[-1] + 1)
            cum.append(0.0)
            inc.append(0.0)
            continue
        d = max(used[i] - used[i - 1], 0.0)
        seg.append(seg[-1])
        inc.append(d)
        cum.append(cum[-1] + d)
    return BurnWalk(ts, used, cum, seg, inc)


def sustainable_rate(series: str) -> float:
    """Pace (%/h) that exactly consumes the window. Above it → early exhaustion."""
    return 100.0 / float(WINDOW_HOURS.get(series, 7 * 24))


def _budget_window(series: str) -> timedelta:
    """One quota window. Extra-login series use the base label's hours."""
    base = ACCOUNT_SERIES_BASE.get(series, series)
    hours = WINDOW_HOURS.get(series)
    if hours is None:
        hours = WINDOW_HOURS.get(base, 7 * 24)
    return timedelta(hours=float(hours))


def _budget_cap_start(ts, used, i: int, stop: int, anchor, window: timedelta):
    """First sample at or after ``anchor − window``, with that sample's remaining.

    Returns None when the segment has no sample inside the window.
    Deadlines jitter by a second between samples, so a window that opened
    exactly at the previous deadline (a gap filled at the known reset) still
    starts there, not at the first sample after the gap (Petr, 19 Oct 2026).
    """
    earliest = anchor - window - ROLLOVER_SKEW
    if ts[i] >= earliest:
        return ts[i], 100.0 - used[i]
    for j in range(i, stop):
        if ts[j] >= earliest:
            return ts[j], 100.0 - used[j]
    return None


def _recovers_from_one_sample_spike(ts, used, i: int) -> bool:
    """Sample ``i`` only undoes a one-sample used% spike.

    The middle reading is at least ``SIG_ABS`` above the one before it, the
    reading returns to within ``SNAP_ABS`` of that earlier level, and the
    three samples sit inside ``SPIKE_SPAN``. A refill such as (80, 80, 0)
    stays a segment start: the new used% is far from two samples ago.
    """
    if i < 2:
        return False
    if ts[i] - ts[i - 2] > SPIKE_SPAN:
        return False
    if used[i - 1] - used[i - 2] < SIG_ABS:
        return False
    if abs(used[i] - used[i - 2]) > SNAP_ABS:
        return False
    return True


def _opened_on_reset(ts, used, deadlines, i: int) -> bool:
    if i <= 0:
        return False
    rollover = is_deadline_rollover(deadlines[i - 1], deadlines[i], ts[i])
    return is_reset(used[i - 1], used[i], rollover=bool(rollover))


def _keep_observed_reset_start(ts, used, deadlines, i: int, anchor, window: timedelta) -> bool:
    """Keep ``ts[i]`` when this segment opened on a reset and ``anchor`` is near it.

    ``anchor`` is the latest resets_at on an open segment, or the closing
    instant on a segment that ended in another reset. A slide past one
    catalog window plus ``KNOWN_RESET_SLACK`` falls back to the cap.
    """
    if not _opened_on_reset(ts, used, deadlines, i):
        return False
    return anchor - ts[i] <= window + KNOWN_RESET_SLACK


def budget_line(g: pd.DataFrame, series: str) -> list[list[tuple[datetime, float]]]:
    """Budget guide: burn remaining to 0 by the window's actual end.

    Anchor each observed window at its first balance. An open window aims at
    0 at the latest provider-reported deadline. A window that ended in an
    observed reset aims at 0 at that reset (retroactive: if we had known the
    Friday refill, the guide would already have pointed there). Crossed
    deadlines without a used% refill still aim at 0 at the deadline. Gaps do
    not restart the budget.

    A segment that opened on a reset we saw keeps that instant as its start
    while the deadline stays within one catalog window plus six days. A later
    slide of resets_at moves the end. A segment that did not open on a reset
    still starts at most one window before its end, so a deadline that only
    slides forward cannot draw one slope across every later week.

    Recovery from a one-sample used% spike does not open a segment. The money
    marker for that dip is unchanged.
    """
    gg = g.dropna(subset=["used_percent", "ts_local"]).sort_values("ts_local")
    if gg.empty or "resets_at" not in gg:
        return []
    ts = gg["ts_local"].tolist()
    used = [float(x) for x in gg["used_percent"]]
    deadlines = pd.to_datetime(gg["resets_at"], utc=True, errors="coerce", format="mixed").tolist()
    starts = [0]
    previous_deadline = None
    for i, deadline in enumerate(deadlines):
        rollover = bool(i) and is_deadline_rollover(deadlines[i - 1], deadlines[i], ts[i])
        reset_here = bool(i) and is_reset(used[i - 1], used[i], rollover=rollover)
        crossed = previous_deadline is not None and ts[i] >= previous_deadline
        if reset_here and not crossed and _recovers_from_one_sample_spike(ts, used, i):
            reset_here = False
        if reset_here or crossed:
            starts.append(i)
            previous_deadline = None
        if not pd.isna(deadline) and deadline > ts[i]:
            previous_deadline = deadline
    out = []
    for k, i in enumerate(starts):
        stop = starts[k + 1] if k + 1 < len(starts) else len(ts)
        valid = [deadlines[j] for j in range(i, stop)
                 if not pd.isna(deadlines[j]) and deadlines[j] > ts[j]]
        closed_by_reset = stop < len(ts) and is_reset(
            used[stop - 1],
            used[stop],
            rollover=is_deadline_rollover(deadlines[stop - 1], deadlines[stop], ts[stop]),
        )
        if not valid and not closed_by_reset:
            continue
        t0, y0 = ts[i], 100.0 - used[i]
        if y0 <= 0:
            continue
        window = _budget_window(series)
        if closed_by_reset:
            end = ts[stop]
            due = [d for d in valid if d <= ts[stop]]
            if due:
                end = due[-1]
            y1 = 0.0
            if not _keep_observed_reset_start(ts, used, deadlines, i, end, window):
                capped = _budget_cap_start(ts, used, i, stop, end, window)
                if capped is None:
                    continue
                t0, y0 = capped
            if y0 <= 0 or end <= t0:
                continue
        else:
            deadline = valid[-1]
            if deadline <= t0:
                continue
            end = min(deadline, ts[stop]) if stop < len(ts) else deadline
            if not _keep_observed_reset_start(ts, used, deadlines, i, deadline, window):
                capped = _budget_cap_start(ts, used, i, stop, deadline, window)
                if capped is None:
                    continue
                t0, y0 = capped
            if y0 <= 0 or deadline <= t0 or end <= t0:
                continue
            fraction = (end - t0).total_seconds() / (deadline - t0).total_seconds()
            y1 = max(0.0, y0 * (1.0 - fraction))
        out.append([(t0, y0), (end, y1)])
    return out


def inferred_history(g: pd.DataFrame, series: str) -> list[list[tuple[datetime, float]]]:
    """Dotted 100% → first-sample guide when collection started mid-window.

    Uses the current *open* window only: last sample's reported deadline minus
    the series length (weekly → 1 week before the next reset). If the provider
    does not report a deadline, fall back to ``last sample − window``. Not a
    measurement — a straight-line stand-in so a first sample has something to
    look at. Observed resets and samples that already cover the window start
    suppress it.
    """
    gg = real_quota_rows(g).dropna(subset=["ts_local"]).sort_values("ts_local")
    if gg.empty:
        return []
    hours = float(WINDOW_HOURS.get(series, 7 * 24))
    window = timedelta(hours=hours)
    ts = gg["ts_local"].tolist()
    used = [float(x) for x in gg["used_percent"]]
    last_ts = ts[-1]
    tz = last_ts.tzinfo
    deadline = None
    if "resets_at" in gg:
        for raw in reversed(pd.to_datetime(gg["resets_at"], utc=True, errors="coerce", format="mixed").tolist()):
            if pd.isna(raw):
                continue
            d = raw.to_pydatetime() if hasattr(raw, "to_pydatetime") else raw
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            deadline = d.astimezone(tz) if tz is not None else d
            break
    if deadline is None:
        start = last_ts - window
    elif deadline > last_ts:
        start = deadline - window
    else:
        # Deadline already passed with no refill in the samples — don't invent 100%.
        return []
    first_i = 0
    for i, t in enumerate(ts):
        if t >= start:
            first_i = i
            break
    t0 = ts[first_i]
    y0 = 100.0 - used[first_i]
    if t0 - start <= timedelta(hours=1):
        return []
    for i in range(1, len(used)):
        if ts[i] < start:
            continue
        rollover = (
            "resets_at" in gg.columns
            and is_deadline_rollover(gg["resets_at"].iloc[i - 1], gg["resets_at"].iloc[i], ts[i])
        )
        if is_reset(used[i - 1], used[i], rollover=rollover):
            return []
    if y0 < 0:
        return []
    # Still at the ceiling: the guide is a flat line, and the vertical marker
    # at its start reads as a reset. Muse week (0% used, no deadline) is this
    # case. A first sample that is already partly used still gets 100% → y0.
    if y0 >= 100.0:
        return []
    def _dt(t):
        if hasattr(t, "to_pydatetime"):
            t = t.to_pydatetime()
        return t
    return [[(_dt(start), 100.0), (_dt(t0), y0)]]


# A refill this close to a full window, or to the provider's own deadline,
# is the periodic reset. Sample time is not that clock: Claude's 24 Sep
# refill was 6d 19h after the previous burn and still landed on resets_at.
SCHEDULED_SLACK_HOURS = 12.0
# Sub-threshold refills (2% → 0%) count only this close to the published
# deadline. The 12h slack still classifies a heuristic reset near the
# deadline as the periodic burn; it does not promote a wiggle into a reset.
ROLLOVER_SKEW = timedelta(hours=1)


def reported_plan(plan) -> str | None:
    """Plan string from a sample. Null and pandas NaN mean the provider sent none.

    ``str(float('nan'))`` is ``"nan"``, which would miss a subscription saved
    against a blank plan and leave the reset unpriced.
    """
    if isinstance(plan, str):
        text = plan.strip()
        return text or None
    return None


def _coerce_deadline(raw) -> datetime | None:
    """Provider ``resets_at`` as an aware datetime, or None when it is missing.

    pandas ``NaT`` is a ``datetime`` subclass, and every comparison with it is
    False. Left as a datetime, a pair of null deadlines looks like a rollover:
    Muse week (used 0%, ``resets_at`` null on every sample) then draws a
    100%→0% budget drop between each pair. Missing stays missing.
    """
    if raw is None:
        return None
    try:
        if bool(pd.isna(raw)):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            return parse_ts(text)
        except ValueError:
            return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    to_py = getattr(raw, "to_pydatetime", None)
    if not callable(to_py):
        return None
    try:
        if bool(pd.isna(raw)):
            return None
    except (TypeError, ValueError):
        return None
    converted = to_py()
    if not isinstance(converted, datetime):
        return None
    return converted if converted.tzinfo else converted.replace(tzinfo=timezone.utc)


def _as_aware(ts) -> datetime:
    if isinstance(ts, datetime):
        dt = ts
    else:
        to_py = getattr(ts, "to_pydatetime", None)
        dt = to_py() if callable(to_py) else ts
    if not isinstance(dt, datetime):
        raise TypeError(f"expected a datetime, got {type(ts).__name__}")
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_deadline_rollover(deadline_before, deadline_after, observed) -> bool:
    """This sample is the published window ending and the next one opening.

    True only when the previous sample named a deadline, this sample is at
    that deadline (up to ``ROLLOVER_SKEW`` early), and the new deadline jumped
    forward by more than ``SCHEDULED_SLACK_HOURS``. A sliding "7 days from now",
    a mid-window rewrite, or a missing deadline (null / pandas ``NaT``) is not
    a rollover, so a 1–2 point wiggle away from the date stays noise.
    """
    before = _coerce_deadline(deadline_before)
    after = _coerce_deadline(deadline_after)
    if before is None or after is None:
        return False
    try:
        when = _as_aware(observed)
    except TypeError:
        return False
    if when < before - ROLLOVER_SKEW:
        return False
    if after <= before + timedelta(hours=SCHEDULED_SLACK_HOURS):
        return False
    return True


def deadline_is_sliding(frame: pd.DataFrame) -> bool:
    """The open window republishes a deadline that walks with the sample clock.

    A fixed weekly reset stays put, then jumps by about a week. Antigravity
    Starter (and a Pro window after the provider switches to now+7d) moves
    the deadline by about the same amount as the gap between samples. That
    period is not the catalog week, so its dollar value stays unknown.
    """
    if frame is None or len(frame) == 0 or "resets_at" not in frame.columns:
        return False
    ts_col = "ts" if "ts" in frame.columns else "ts_local" if "ts_local" in frame.columns else None
    if ts_col is None:
        return False
    pairs: list[tuple[datetime, datetime]] = []
    for row in frame.sort_values(ts_col).itertuples(index=False):
        deadline = _coerce_deadline(getattr(row, "resets_at", None))
        if deadline is None:
            continue
        try:
            when = _as_aware(getattr(row, ts_col))
        except TypeError:
            continue
        pairs.append((when, deadline))
    sliding = 0
    for (t0, d0), (t1, d1) in zip(pairs, pairs[1:], strict=False):
        gap = (t1 - t0).total_seconds()
        moved = (d1 - d0).total_seconds()
        if gap < 30:
            continue
        # Deadline tracks the clock, within half the sample gap.
        if moved > 60 and abs(moved - gap) <= max(60.0, 0.5 * gap):
            sliding += 1
    return sliding >= 4


def window_usd_value(
    series: str, vendor: str, *, plan: str | None = None, config: dict | None = None,
) -> tuple[float, float]:
    """Return (full_window_usd, expected_hours); unpriced windows return zero."""
    hours = float(WINDOW_HOURS.get(series, 7 * 24))
    base = base_vendor(vendor)
    provider_key = PROVIDER_VENDOR.get(base, base.lower())
    subscription = subscriptions.resolve(provider_key, reported_plan(plan), config)
    usd = subscriptions.allocation_value(subscription, hours) if is_priced_series(series) else None
    return usd or 0.0, hours


def value_remaining_usd(remaining_pct: float, window_usd: float) -> float:
    """Dollar value of leftover remaining% of one full window."""
    return (max(0.0, remaining_pct) / 100.0) * window_usd


def classify_money(
    series: str,
    vendor: str,
    remaining_before: float,
    period_since_last_burn: timedelta | None,
    is_first_reset: bool,
    *, plan: str | None = None, config: dict | None = None,
    scheduled: bool = False,
) -> tuple[str, float, float, float, str]:
    """Return (kind, money_usd, window_usd, expected_hours, money_label).

    Per series:
      1. First reset, a refill on the provider deadline, or a refill within
         SCHEDULED_SLACK_HOURS of a full window → BURN: leftover remaining
         is lost (−$). That is the periodic reset.
      2. Reset substantially before a full window since the last BURN → FREE (+$):
         the used% that got refilled, not the leftover remaining (Petr 07 Sep 2026:
         80% left → +20% of window, not +80%).
    money_label is a plain "+$N" / "−$N" tooltip (fmt_money).

    Windows shorter than MONEY_MIN_WINDOW_HOURS (rolling session limits like
    Claude/Gemini 5h) and scoped nested windows (Claude Fable) are not priced
    at all — see MONEY_MIN_WINDOW_HOURS / SCOPED_SERIES.
    """
    window_usd, expected_h = window_usd_value(series, vendor, plan=plan, config=config)
    leftover_usd = value_remaining_usd(remaining_before, window_usd)
    used_usd = value_remaining_usd(max(0.0, 100.0 - remaining_before), window_usd)

    if not is_priced_series(series):
        return "reset", 0.0, window_usd, expected_h, ""
    if not window_usd:
        return "burn", 0.0, window_usd, expected_h, ""

    period_h = (
        period_since_last_burn.total_seconds() / 3600.0
        if period_since_last_burn is not None
        else 0.0
    )
    early = (
        not is_first_reset
        and not scheduled
        and expected_h > 0
        and period_h + SCHEDULED_SLACK_HOURS < expected_h
    )
    if early:
        money_usd = +used_usd
        return "free", money_usd, window_usd, expected_h, fmt_money(money_usd)

    money_usd = -leftover_usd
    return "burn", money_usd, window_usd, expected_h, fmt_money(money_usd)


def fmt_money(usd: float) -> str:
    if abs(usd) < 0.05:
        return "$0"
    sign = "+" if usd > 0 else "−"
    return f"{sign}${abs(usd):.0f}"


def load_long(samples: Path | None = None) -> tuple:
    """Long df after gap cutoff. remaining_percent = 100 - used.

    Small holes stay connected. Longer collection outages hold last remaining
    (and jump to 100% at a reported reset when remaining actually refilled).
    Unexplained remaining jumps still insert a NaN line break.

    ``samples`` overrides path resolution (CLI ``--samples`` / library callers).
    """
    path = samples_path(samples)
    from ai_quotas.service_dashboard import summarize_usage
    rows, service_usage = [], {}
    attrs = account_attrs([])
    agy, hide_orca = SharedList(), False
    for raw in _sample_histories(path):
        service_usage.update(summarize_usage(raw))
        hide_orca = hide_orca or orca_antigravity_hidden(raw)
        if hide_orca:
            raw = [r for r in raw if r.get("provider") != "antigravity"]
        group = account_attrs(raw)
        for key, values in group.items():
            if key == "extra_vendors":
                attrs[key].extend(values)
            else:
                attrs[key].update(values)
        rows.extend(_chart_points(raw, group["primaries"]))
        agy.extend(r for r in raw if r.get("provider") == "agy")
        del raw
    attrs["extra_vendors"].sort()
    if path == database_path():
        from ai_quotas.service_activity import muse_session_days
        local_sessions = muse_session_days()
        if local_sessions:
            service_usage.setdefault("muse", {"metrics": {}})["activity"] = local_sessions
    df, cutoff = _long_frame(rows)
    df.attrs.update(attrs)
    df.attrs["service_usage"] = Shared(service_usage)
    # Keep model caps and missing Gemini windows separate from priced history.
    # These observations must never create another paid allocation or refill.
    df.attrs["agy_observations"] = agy
    df.attrs["hide_orca_antigravity"] = hide_orca
    return df, cutoff


def _sample_histories(path):
    from ai_quotas.core import normalize_sample_history
    from ai_quotas.storage import is_database, sample_provider_histories

    if path.is_file():
        if is_database(path):
            for raw in sample_provider_histories(path):
                yield normalize_sample_history(raw)
                del raw
        else:
            yield load_samples(path, all_accounts=True)


def _chart_points(raw, primaries):
    for o in raw:
        if o.get("individual_cap"):
            # Log failures are events, not measured remaining percentages.
            continue
        if o.get("status") != "ok" or o.get("used_percent") is None:
            continue
        prov = o.get("provider")
        win = o.get("window")
        if not isinstance(prov, str) or not isinstance(win, str):
            continue
        if win not in KEEP_WINDOWS.get(prov, set()):
            continue
        key = f"{prov}/{win}"
        label = LABELS.get(key)
        if not label:
            continue
        # Another login of this provider is its own series (never one line).
        other = account_key(o, primaries)
        if other:
            label = register_account_series(label, other)
        used = float(o["used_percent"])
        yield (parse_ts(o["ts"]), label, VENDOR_OF[label], used, 100.0 - used,
               o.get("plan"), o.get("resets_at"))


class Shared(dict):
    """A ``df.attrs`` value pandas must not deep-copy.

    pandas deep-copies ``attrs`` on every derived frame/Series (each
    ``iterrows`` row). Row lists stored there made one regeneration take
    minutes; these values are read-only side data, so share them.
    """

    def __deepcopy__(self, memo):
        return self


class SharedList(list):
    def __deepcopy__(self, memo):
        return self


def _soonest_grant_expiry(rows: list[dict], *, now: datetime | None = None) -> str | None:
    """Soonest still-future ``credit_grant`` expiry, or None."""
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    best: tuple[datetime, str] | None = None
    for row in rows:
        if row.get("window") != "credit_grant" or row.get("status") != "ok":
            continue
        raw = row.get("expires_at")
        if not isinstance(raw, str) or not raw:
            continue
        exp = parse_credit_ts(raw)
        if exp is None or exp <= ref:
            continue
        if best is None or exp < best[0]:
            best = (exp, raw)
    return best[1] if best else None


def _owned_setup(rows: list[dict]) -> dict | None:
    """Setup card for an owned sampler login that has not read yet: say which
    login on which host failed, not "sign in on this machine"."""
    owned_rows = [r for r in rows if r.get("source") == "owned" and r.get("login")]
    if not owned_rows:
        return None
    last = max(owned_rows, key=lambda r: str(r.get("ts") or ""))
    where = f"{last['login']} on {last['device']}" if last.get("device") else str(last["login"])
    body = f"{where}: {last.get('reason') or 'no reading yet'}"
    relogin = relogin_command(last)
    if relogin:
        return {"status": "Signed out", "need": "Sign in again", "body": body,
                "command": f"uv run {relogin}"}
    return {"status": "No reading yet", "need": "Sampler failing", "body": body,
            "command": "uv run ai-quotas logins"}


def account_attrs(raw: list[dict]) -> dict:
    """Per-panel source (account · device), extra logins, credits balance."""
    primaries = primary_accounts(raw)
    primary, others = split_accounts(raw, primaries)
    groups: dict[str, list[dict]] = {}
    for row in primary:
        vendor = provider_vendor(str(row.get("provider")))
        if vendor:
            groups.setdefault(vendor, []).append(row)
    extra: list[str] = []
    for (prov, acct), rows in others.items():
        vendor = provider_vendor(prov)
        if not vendor:
            continue
        name = register_account_vendor(vendor, acct)
        extra.append(name)
        groups.setdefault(name, []).extend(rows)
    sources: dict[str, dict] = {}
    balances: dict[str, dict] = {}
    notes: dict[str, str] = {}
    setups: dict[str, dict] = {}
    for vendor, rows in groups.items():
        quota = [r for r in rows if r.get("window") != "credits_balance"
                 and not r.get("individual_cap")]
        src = latest_source(quota)
        if src and (src.get("account") or src.get("device")):
            sources[vendor] = src
        bal = [r for r in rows if r.get("window") == "credits_balance" and r.get("status") == "ok"
               and isinstance(r.get("remaining"), (int, float))]
        if bal:
            last = max(bal, key=lambda r: str(r.get("ts") or ""))
            entry: dict = {
                "remaining": float(last["remaining"]),
                "unit": last.get("unit") or "credits",
                "ts": last.get("ts"),
            }
            if isinstance(last.get("expires_at"), str) and last.get("expires_at"):
                entry["expires_at"] = last["expires_at"]
            elif last.get("expiry"):
                entry["expiry"] = last["expiry"]
            grant_exp = _soonest_grant_expiry(rows)
            if grant_exp and "expires_at" not in entry:
                entry["expires_at"] = grant_exp
            balances[vendor] = entry
        owned_setup = _owned_setup(quota) if not any(r.get("status") == "ok" for r in quota) else None
        if owned_setup:
            setups[vendor] = owned_setup
        elif vendor in ACCOUNT_VENDOR_BASE and not any(r.get("status") == "ok" for r in quota):
            last = max(quota, key=lambda r: str(r.get("ts") or ""), default=None)
            if last and last.get("reason"):
                notes[vendor] = str(last["reason"])
                VENDOR_SETUP[vendor] = {**VENDOR_SETUP.get(vendor, {}),
                                        "need": "No reading for this login",
                                        "body": str(last["reason"])}
    return {"primaries": Shared(primaries), "extra_vendors": SharedList(sorted(extra)),
            "sources": Shared(sources), "credits_balance": Shared(balances),
            "account_notes": Shared(notes), "setups": Shared(setups)}


def _long_frame(rows: list[tuple]) -> tuple:
    tz = local_tz()
    if not rows:
        cutoff = MIN_TS_LOCAL_DEFAULT.replace(tzinfo=tz)
        df = pd.DataFrame(
            {
                "ts": pd.Series(dtype="datetime64[ns, UTC]"),
                "series": pd.Series(dtype="object"),
                "vendor": pd.Series(dtype="object"),
                "used_percent": pd.Series(dtype="float64"),
                "remaining_percent": pd.Series(dtype="float64"),
                "plan": pd.Series(dtype="object"),
                "resets_at": pd.Series(dtype="object"),
                "ts_local": pd.Series(dtype="object"),
                "gap_fill": pd.Series(dtype="bool"),
            }
        )
        return df, cutoff

    columns = ["ts", "series", "vendor", "used_percent", "remaining_percent", "plan", "resets_at"]
    df = pd.DataFrame.from_records(rows, columns=columns)
    rows.clear()
    df = df.sort_values(["series", "ts"]).reset_index(drop=True)
    df["ts_local"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(tz)

    # Drop pre-gap island: keep only samples on/after continuous era.
    # Prefer auto: after the largest inter-batch gap; floor at MIN if no big gap.
    batch_ts = sorted(df["ts_local"].unique())
    cutoff = MIN_TS_LOCAL_DEFAULT.replace(tzinfo=tz)
    if len(batch_ts) >= 2:
        biggest = None
        for a, b in zip(batch_ts, batch_ts[1:], strict=False):
            gap = b - a
            if biggest is None or gap > biggest[0]:
                biggest = (gap, b)
        # Only treat as the collection hole if gap ≥ 24h
        if biggest is not None and biggest[0] >= timedelta(hours=24):
            cutoff = biggest[1]
    kept = df[df["ts_local"] >= cutoff].copy()
    if kept.empty:
        # Fixtures / short histories that predate the default floor: keep all.
        cutoff = df["ts_local"].min()
        kept = df
    df = kept
    if df.empty:
        raise RuntimeError(f"no samples after cutoff {cutoff}")

    df = drop_glitch_reset_samples(df)
    if df.empty:
        raise RuntimeError(f"no samples after cutoff {cutoff}")

    # Large collection holes: hold last remaining; jump to 100% at a known
    # reset. Unexplained remaining jumps still get a NaN break.
    pieces = []
    for series, g in df.groupby("series", sort=False):
        g = g.sort_values("ts").assign(gap_fill=False)
        gaps = (g["ts_local"].diff() > LINE_BREAK_GAP).to_numpy().nonzero()[0]
        start = 0
        for end in gaps:
            pieces.append(g.iloc[start:end])
            fill = collection_gap_fill(g.iloc[end - 1], g.iloc[end], series)
            if fill:
                pieces.append(pd.DataFrame(fill))
            start = end
        pieces.append(g.iloc[start:])
    df = pd.concat(pieces, ignore_index=True)
    df["ts_local"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(tz)
    return df, cutoff


_PLAN_NAME_PREFIXES = ("ChatGPT ", "Claude ", "Codex ", "Grok ", "Antigravity ", "Gemini ")


def plan_name(vendor: str, plan: str, config: dict | None = None) -> str:
    """Readable plan for a label: "Max 20x", not "max+default_claude_max_20x".

    The panel already names the vendor, so its prefix is dropped. A plan the
    catalog does not know stays as reported.
    """
    base = base_vendor(vendor)
    provider = {"Gemini": "agy"}.get(base, base.lower())
    label = str(subscriptions.resolve(provider, plan, config or {}).get("label") or plan)
    if label == plan:
        return plan
    for prefix in _PLAN_NAME_PREFIXES:
        if label.startswith(prefix) and len(label) > len(prefix):
            return label[len(prefix):]
    return label


def plan_change_names(vendor: str, before: str, after: str, config: dict | None = None) -> str:
    """ "Max 20x → Max 5x"; the raw plans when both read the same."""
    a, b = plan_name(vendor, before, config), plan_name(vendor, after, config)
    return f"{a} → {b}" if a != b else f"{before} → {after}"


def detect_resets(df: pd.DataFrame) -> list[ResetEvent]:
    events: list[ResetEvent] = []
    config = subscriptions.load_config()
    for series, g in df.groupby("series", sort=False):
        if series not in RESET_ANNOTATE:
            continue
        g = g.dropna(subset=["used_percent"]).sort_values("ts")
        if g.empty:
            continue
        vendor = str(g["vendor"].iloc[0])
        last_burn_at: datetime | None = None  # money-eligible series only
        prev_reset_at: datetime | None = None  # any series, for display only
        plans = g["plan"].tolist() if "plan" in g else [None] * len(g)
        deadlines = g["resets_at"].tolist() if "resets_at" in g else [None] * len(g)
        pts = list(zip(g["ts"], g["used_percent"], plans, deadlines, strict=True))
        # Confirm runs for display, without filtering the observations used by
        # reset/deadline detection or pricing. Returning from one isolated reading
        # to the already-confirmed plan is not another confirmed change.
        keys = [subscriptions.normalize_plan(p) if reported_plan(p) else None for p in plans]
        confirmed_edges = set()
        held = keys[0]
        start = 0
        while start < len(keys):
            end = start + 1
            while end < len(keys) and keys[end] == keys[start]:
                end += 1
            if keys[start] and len(set(g["ts"].iloc[start:end])) >= 2:
                if start and keys[start] != held:
                    confirmed_edges.add(start)
                held = keys[start]
            start = end
        for index, ((t0, y0, plan0, deadline0), (t1, y1, plan1, deadline1)) in enumerate(zip(pts, pts[1:], strict=False), 1):
            # Plan change (e.g. an upgrade pro → promax) on the same login:
            # the vendor refills and starts a new window. It is not a reset,
            # not a redeemed credit and not lost value (Petr 30 Sep 2026).
            # One sample of another plan is still that change. A published
            # deadline this same pair crossed is the window opening, so that
            # reset is recorded too; the plan observation stays either way.
            before, after = reported_plan(plan0), reported_plan(plan1)
            if before and after and subscriptions.normalize_plan(before) != subscriptions.normalize_plan(after):
                events.append(
                    ResetEvent(
                        series=str(series),
                        vendor=vendor,
                        at=t1,
                        used_before=float(y0),
                        used_after=float(y1),
                        remaining_before=100.0 - float(y0),
                        remaining_after=100.0 - float(y1),
                        period_before=None,
                        label=f"Plan change: {plan_change_names(vendor, before, after, config)}",
                        kind=PLAN_CHANGE,
                        money_usd=0.0,
                        window_usd=0.0,
                        expected_hours=float(WINDOW_HOURS.get(str(series), 7 * 24)),
                        money_label="",
                        plan_confirmed=index in confirmed_edges,
                    )
                )
                rollover = is_deadline_rollover(deadline0, deadline1, t1)
                if not (rollover and is_reset(float(y0), float(y1), rollover=True)):
                    if float(y1) < float(y0):
                        last_burn_at = t1  # the new plan's window starts here
                        prev_reset_at = t1
                    continue
            # Remaining going *up* cannot be a sampling hole — a gap can
            # only hide extra burn, never invent leftover quota. Collection-gap
            # holds (same used%) never fire; a jump-to-100 fill at a reported
            # reset does, so the marker sits on the known reset rather than
            # the first sample after the outage. Overnight holes without a
            # fill still detect here (Claude week 63%→100% / Grok week
            # 65%→98% on 13 Aug). A published deadline that this sample crossed
            # counts too, even when used% only fell 2 → 0 (Grok week, 8 Oct 2026).
            rollover = is_deadline_rollover(deadline0, deadline1, t1)
            if not is_reset(float(y0), float(y1), rollover=rollover):
                continue
            is_first_reset = last_burn_at is None
            period = None if is_first_reset else (t1 - last_burn_at)
            rem_before = 100.0 - float(y0)
            rem_after = 100.0 - float(y1)
            deadline = _coerce_deadline(deadline0)
            observed = _as_aware(t1)
            scheduled = rollover or (
                deadline is not None
                and observed >= deadline - timedelta(hours=SCHEDULED_SLACK_HOURS)
            )
            kind, money_usd, window_usd, expected_h, money_label = classify_money(
                str(series), vendor, rem_before, period, is_first_reset,
                plan=plan0, config=config, scheduled=scheduled,
            )
            if money_label:
                label = f"{money_label} · {fmt_delta(period) if period is not None else 'first'}"
            else:
                # not priced (e.g. rolling session window) — just show elapsed time
                label = f"reset · {fmt_delta(t1 - prev_reset_at) if prev_reset_at is not None else 'first'}"
            events.append(
                ResetEvent(
                    series=str(series),
                    vendor=vendor,
                    at=t1,
                    used_before=float(y0),
                    used_after=float(y1),
                    remaining_before=rem_before,
                    remaining_after=rem_after,
                    period_before=period,
                    label=label,
                    kind=kind,
                    money_usd=money_usd,
                    window_usd=window_usd,
                    expected_hours=expected_h,
                    money_label=money_label,
                )
            )
            if kind == "burn":
                last_burn_at = t1
            prev_reset_at = t1
    return events


# ─── reset credits (vendor "reset your weekly limit" tokens) ─────────────────
PROVIDER_VENDOR = {
    "claude": "Claude", "codex": "Codex", "grok": "Grok",
    "agy": "Gemini", "muse": "Muse",
}
CREDIT_MATCH_WINDOW = timedelta(hours=3)


@dataclass(frozen=True)
class CreditEvent:
    """One reset credit and what happened to it (see reset_credits.credit_states)."""

    vendor: str
    provider: str
    credit_id: str
    title: str
    status: str  # available | consumed | expired
    granted_at: datetime | None
    expires_at: datetime | None
    ended_at: datetime | None
    window_usd: float  # value of one full primary window
    money_usd: float  # + consumed (used% refilled) · − expired unused · 0 available
    money_label: str
    used_before: float | None  # used% refilled by a consumed credit, when matched


def load_credit_events(
    samples: Path | None = None,
    *,
    resets: list[ResetEvent] | None = None,
    now: datetime | None = None,
    rows: list[dict] | None = None,
    df: pd.DataFrame | None = None,
    panel_vendor: str | None = None,
) -> list[CreditEvent]:
    """Reset credits priced against the vendor's primary window.

    expired unused → −(full window $) — the reset would have refilled a whole
                     window and was never used
    consumed       → +(used% at redemption × window $), matched to the used%
                     drop detected on the quota series within ±3h; unmatched
                     → +0 with label "consumed (value unknown)"
    available      → 0 (shown as a badge, not money yet)
    """
    if rows is None:
        try:
            rows = load_reset_credits(samples_path(samples))
            path = samples_path(samples)
            rows = split_accounts(rows, primary_accounts([*load_samples(path), *rows]))[0]
        except Exception:
            rows = []
    events: list[CreditEvent] = []
    config = subscriptions.load_config()
    for st in credit_states(rows, now=now):
        # A model-only refill has no known value as a full weekly allocation.
        # These grants remain visible in the account's browser inventory.
        if st["provider"] == "claude" and st.get("scope") == "week_fable":
            continue
        vendor = panel_vendor or PROVIDER_VENDOR.get(st["provider"], st["provider"].title())
        series = PRIMARY_SERIES.get(vendor)
        ended = parse_credit_ts(st.get("ended_at"))
        plan = plan_at(df, vendor, ended or now or datetime.now(timezone.utc))
        window_usd = window_usd_value(series, vendor, plan=plan, config=config)[0] if series else 0.0
        used_before: float | None = None
        money = 0.0
        label = "reset available"
        if st["status"] == "expired":
            money = -window_usd
            label = f"reset expired unused {fmt_money(money)}"
        elif st["status"] == "consumed":
            if ended is not None and resets:
                near = [
                    r
                    for r in resets
                    if r.vendor == vendor
                    and r.series == series
                    and not is_plan_change(r)
                    and abs(r.at - ended) <= CREDIT_MATCH_WINDOW
                ]
                if near:
                    best = min(near, key=lambda r: abs(r.at - ended))
                    used_before = float(best.used_before)
                    money = (used_before / 100.0) * window_usd
            label = (
                f"reset redeemed {fmt_money(money)}"
                if used_before is not None
                else "reset redeemed (value unknown)"
            )
        events.append(
            CreditEvent(
                vendor=vendor,
                provider=st["provider"],
                credit_id=st["credit_id"],
                title=str(st.get("title") or "reset"),
                status=st["status"],
                granted_at=parse_credit_ts(st.get("granted_at")),
                expires_at=parse_credit_ts(st.get("expires_at")),
                ended_at=ended,
                window_usd=window_usd,
                money_usd=money,
                money_label=label,
                used_before=used_before,
            )
        )
    return events


def plan_at(df: pd.DataFrame | None, vendor: str, at: datetime) -> str | None:
    if df is None or "plan" not in df:
        return None
    rows = df[df["vendor"] == vendor]
    times = rows["ts_local"] if "ts_local" in rows else rows["ts"]
    rows = rows[times <= at].dropna(subset=["used_percent"]).sort_values("ts")
    if rows.empty:
        return None
    plan = rows.iloc[-1]["plan"]
    return plan if isinstance(plan, str) else None


def underutilised_events(resets: list[ResetEvent], credits: list[CreditEvent], vendor: str, series: str) -> list[dict]:
    """Value that became unspendable, counted once on the primary quota.

    A redeemed reset refills used quota, but any unused part of that included
    allocation is lost opportunity. Extra early refills without a redeemed
    credit offset loss by their used/refilled fraction (the legacy timing
    classifier's inferred bonus resets). They are not extra paid allocations.
    Current quota and still-available credits are spendable, so excluded.
    Only observed events are counted; gaps can hide additional usage/resets.
    """
    events = []
    resets = [r for r in resets if not is_plan_change(r)]
    for r in resets:
        if r.vendor == vendor and r.series == series:
            included = any(c.vendor == vendor and c.status == "consumed" and c.ended_at
                           and abs(r.at - c.ended_at) <= CREDIT_MATCH_WINDOW for c in credits)
            bonus = r.kind == "free" and not included
            fraction = -max(0.0, r.used_before - r.used_after) if bonus else r.remaining_before
            events.append({"t": int(r.at.timestamp()), "kind": "bonus_refill" if bonus else "quota_reset",
                           "usd": round(fraction / 100.0 * r.window_usd, 4) if r.window_usd else None})
    for c in credits:
        if c.vendor != vendor:
            continue
        if c.status == "expired" and c.expires_at:
            events.append({"t": int(c.expires_at.timestamp()), "kind": "expired_reset",
                           "usd": c.window_usd or None})
        elif c.status == "consumed" and c.ended_at:
            matched = any(r.vendor == vendor and r.series == series
                          and abs(r.at - c.ended_at) <= CREDIT_MATCH_WINDOW for r in resets)
            if not matched:
                events.append({"t": int(c.ended_at.timestamp()), "kind": "unmatched_redemption", "usd": None})
    return sorted(events, key=lambda e: e["t"])


def credit_summary(events: list[CreditEvent]) -> dict[str, dict[str, float]]:
    """Per-vendor + TOTAL: available / consumed / expired counts, gain / loss $."""
    out: dict[str, dict[str, float]] = {
        v: {"available": 0.0, "consumed": 0.0, "expired": 0.0, "gain": 0.0, "loss": 0.0}
        for v in [*VENDORS, "TOTAL"]
    }
    for e in events:
        for key in (e.vendor, "TOTAL"):
            b = out.setdefault(
                key, {"available": 0.0, "consumed": 0.0, "expired": 0.0, "gain": 0.0, "loss": 0.0}
            )
            b[e.status] += 1
            if e.money_usd > 0:
                b["gain"] += e.money_usd
            elif e.money_usd < 0:
                b["loss"] += -e.money_usd
    return out


def credit_badge(events: list[CreditEvent], vendor: str, now: datetime | None = None) -> str:
    """Short subtitle fragment: `1 reset · exp 12 Sep (8d)` / `` when none."""
    now = now or datetime.now(timezone.utc)
    avail = [e for e in events if e.vendor == vendor and e.status == "available"]
    if not avail:
        return ""
    nxt = min(avail, key=lambda e: e.expires_at or datetime.max.replace(tzinfo=timezone.utc))
    if nxt.expires_at is None:
        return f"{len(avail)} reset"
    left = nxt.expires_at - now
    days = left.total_seconds() / 86400.0
    left_txt = f"{days:.0f}d" if days >= 2 else f"{left.total_seconds() / 3600:.0f}h"
    return (
        f"{len(avail)} reset · exp {nxt.expires_at.astimezone(local_tz()).strftime('%d %b')} "
        f"({left_txt})"
    )


def money_summary(resets: list[ResetEvent]) -> dict[str, dict[str, float]]:
    """Per-vendor and total free / burn / net USD."""
    out: dict[str, dict[str, float]] = {
        v: {"free": 0.0, "burn": 0.0, "net": 0.0, "events": 0.0} for v in VENDORS
    }
    out["TOTAL"] = {"free": 0.0, "burn": 0.0, "net": 0.0, "events": 0.0}
    for r in resets:
        if not r.money_label:
            continue  # not priced (e.g. rolling session window) — excluded from $ summary
        bucket = out.setdefault(r.vendor, {"free": 0.0, "burn": 0.0, "net": 0.0, "events": 0.0})
        if r.money_usd > 0:
            bucket["free"] += r.money_usd
            out["TOTAL"]["free"] += r.money_usd
        elif r.money_usd < 0:
            bucket["burn"] += -r.money_usd
            out["TOTAL"]["burn"] += -r.money_usd
        bucket["net"] += r.money_usd
        bucket["events"] += 1
        out["TOTAL"]["net"] += r.money_usd
        out["TOTAL"]["events"] += 1
    return out


def format_money_report(
    resets: list[ResetEvent], credits: list[CreditEvent] | None = None
) -> str:
    lines = ["UNDERUTILISED SUBSCRIPTION VALUE (ESTIMATE)",
             "Unused quota at observed renewals + expired reset credits, counted once.",
             "Current spendable quota is excluded. Unknown prices are not guessed.", ""]
    for vendor in VENDORS:
        events = underutilised_events(resets, credits or [], vendor, money_series(vendor, resets))
        if vendor == "Antigravity" and not events:
            continue
        known = max(0.0, sum(e["usd"] for e in events if e["usd"] is not None))
        missing = sum(e["usd"] is None for e in events)
        lines.append(f"{vendor}: ${known:.2f} underutilised; {missing} events unpriced")
    return "\n".join(lines)


def series_order_for_vendor(df: pd.DataFrame, vendor: str) -> list[str]:
    present = set(df.loc[df["vendor"] == vendor, "series"].unique())
    order = [s for s in LABELS.values() if s in present and VENDOR_OF[s] == vendor]
    # Other logins' series ("Gemini week · <email>") follow their base label's
    # catalog position, so every panel of a vendor lists series the same way.
    rank = {label: i for i, label in enumerate(LABELS.values())}
    rest = present.difference(order)
    order.extend(sorted(rest, key=lambda s: (rank.get(ACCOUNT_SERIES_BASE.get(s, s), len(rank)), s)))
    return order


# The series whose burn marks and $ a vendor follows. Explicit rather than
# derived: "longest window" would pick Grok month over Grok week. Gemini's
# primary stays the Gemini week bucket. Antigravity's primary is the Orca week.
def money_series(vendor: str, resets: list[ResetEvent]) -> str:
    """Primary priced series for ``vendor``."""
    pref = PRIMARY_SERIES.get(vendor, "")
    names = {r.series for r in resets if r.vendor == vendor}
    if pref in names:
        return pref
    if vendor == "Antigravity" and "Antigravity week" in names:
        return "Antigravity week"
    return pref


PRIMARY_SERIES = {
    "Claude": "Claude week",
    "Codex": "Codex week",
    "Grok": "Grok week",
    "Gemini": "Gemini week",
    "OpenRouter": "OpenRouter",
    "Kimi": "Kimi week",
    "MiniMax": "MiniMax week",
    "OpenCode": "OpenCode week",
    "Antigravity": "Antigravity week",
    "Muse": "Muse week",
}


# ─── accounts: one plot per (vendor, login) ──────────────────────────────────
# A provider's non-primary login (ai_quotas.accounts) becomes its own vendor
# panel "Codex · <email>" with series "Codex week · <email>". Registered on
# load; the catalog dicts above are extended, never rewritten.
ACCOUNT_VENDOR_BASE: dict[str, str] = {}  # "Codex · <email>" → "Codex"
ACCOUNT_SERIES_BASE: dict[str, str] = {}  # "Codex week · <email>" → "Codex week"
ACCOUNT_VENDOR_ACCOUNT: dict[str, str] = {}  # "Codex · <email>" → "<email>"


def base_vendor(vendor: str) -> str:
    return ACCOUNT_VENDOR_BASE.get(vendor, vendor)


def provider_vendor(provider: str) -> str | None:
    """Catalog vendor of a provider (claude → Claude, agy → Gemini)."""
    for key, label in LABELS.items():
        if key.split("/", 1)[0] == provider:
            return VENDOR_OF.get(label)
    return PROVIDER_VENDOR.get(provider)


def register_account_vendor(vendor: str, account: str) -> str:
    """Panel name for another login of ``vendor``."""
    name = f"{vendor} · {account}"
    if name not in ACCOUNT_VENDOR_BASE:
        ACCOUNT_VENDOR_BASE[name] = vendor
        ACCOUNT_VENDOR_ACCOUNT[name] = account
        setup = dict(VENDOR_SETUP.get(vendor, {}))
        setup.update(need="No reading for this login yet",
                     body="Collect a sample while this login is signed in.")
        VENDOR_SETUP[name] = setup
    return name


def register_account_series(label: str, account: str) -> str:
    """Series label for ``label`` measured on another login."""
    vendor = VENDOR_OF[label]
    name = f"{label} · {account}"
    if name not in ACCOUNT_SERIES_BASE:
        other = register_account_vendor(vendor, account)
        ACCOUNT_SERIES_BASE[name] = label
        VENDOR_OF[name] = other
        COLORS[name] = COLORS.get(label, "#888888")
        WINDOW_HOURS[name] = WINDOW_HOURS.get(label, 7 * 24)
        if label in SCOPED_SERIES:
            SCOPED_SERIES.add(name)
        if annotates_reset(name):
            RESET_ANNOTATE.add(name)
        if PRIMARY_SERIES.get(vendor) == label:
            PRIMARY_SERIES[other] = name
    return name


def reset_account_registry() -> None:
    """Forget registered logins (tests; a long-lived dash keeps them)."""
    for name in ACCOUNT_SERIES_BASE:
        for table in (VENDOR_OF, COLORS, WINDOW_HOURS):
            table.pop(name, None)
        SCOPED_SERIES.discard(name)
        RESET_ANNOTATE.discard(name)
    for name in ACCOUNT_VENDOR_BASE:
        PRIMARY_SERIES.pop(name, None)
        VENDOR_SETUP.pop(name, None)
    ACCOUNT_SERIES_BASE.clear()
    ACCOUNT_VENDOR_BASE.clear()
    ACCOUNT_VENDOR_ACCOUNT.clear()


def panel_vendors(df: pd.DataFrame | None = None) -> list[str]:
    """Catalog vendors, each followed by its other logins seen in ``df``.

    The Orca Antigravity card (plot or setup) is omitted once agy has an ok
    sample. That flag is set in :func:`load_long`.
    """
    extra = list((df.attrs.get("extra_vendors") if df is not None else None) or [])
    hide_orca = bool(df is not None and df.attrs.get("hide_orca_antigravity"))
    present = set()
    if df is not None and "vendor" in getattr(df, "columns", []):
        present = set(str(v) for v in df["vendor"].unique())
    out: list[str] = []
    for vendor in VENDORS:
        extras_for = [v for v in extra if ACCOUNT_VENDOR_BASE.get(v) == vendor]
        # A second login's Claude+GPT series registers Antigravity · email
        # while extra_vendors only lists the provider's first label (Gemini).
        for name in sorted(present):
            if ACCOUNT_VENDOR_BASE.get(name) == vendor and name not in extras_for:
                extras_for.append(name)
        # Hide the empty Orca duplicate. Keep Antigravity when the Claude+GPT
        # bucket (or a real Orca sample) is actually in the frame.
        if hide_orca and vendor == "Antigravity" and not (present & set([vendor, *extras_for])):
            continue
        out.append(vendor)
        out.extend(extras_for)
    return out


def primary_series_for_vendor(df: pd.DataFrame, vendor: str) -> str | None:
    """The single series to plot for this vendor, or None if it has no data."""
    order = series_order_for_vendor(df, vendor)
    if not order:
        return None
    pref = PRIMARY_SERIES.get(vendor)
    if pref in order:
        return pref
    if base_vendor(vendor) == "Claude":
        return None  # A scoped model curve cannot stand in for the account week.
    # Fallback: longest real subscription window, LABELS order breaking ties.
    subs = [s for s in order if WINDOW_HOURS.get(s, 0) >= MONEY_MIN_WINDOW_HOURS]
    pool = subs or order
    return max(pool, key=lambda s: (WINDOW_HOURS.get(s, 0), -pool.index(s)))


def plot_series_for_vendor(df: pd.DataFrame, vendor: str) -> list[str]:
    """Single-element series list for the live renderers.

    Returned as a list so callers keep their `for s in order:` shape; the
    archived multi-series renderers keep using `series_order_for_vendor`.
    """
    s = primary_series_for_vendor(df, vendor)
    return [s] if s else []


def is_session_series(series: str) -> bool:
    """Rolling 5h (etc.) session windows — dim on the plot, never priced."""
    return float(WINDOW_HOURS.get(series, 0)) < MONEY_MIN_WINDOW_HOURS


def fmt_tokens(n: float | None) -> str:
    """Short leftover-token label. Empty when uncalibrated."""
    if n is None or n <= 0:
        return ""
    if n >= 1_000_000:
        return f"~{n / 1_000_000:.1f}M tok"
    if n >= 1000:
        return f"~{n / 1000:.0f}k tok"
    return f"~{n:.0f} tok"


VENDOR_SPEND_PROVIDER = {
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


def _spend_epoch(row: dict) -> float | None:
    """UTC unix seconds for a spend row, or None when ``ts`` is unusable."""
    raw = row.get("ts")
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            datetime.fromtimestamp(float(raw), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        return float(raw)
    try:
        return parse_ts(str(raw)).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


_SpendEntry = tuple[
    float,
    str | None,
    int | None,
    int,
    int,
    int,
    int,
    float | None,
    float | None,
    int | None,
    str | None,
]


def _opt_int(val) -> int | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return int(val)
    return None


def _opt_float(val) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return None


def _spend_providers_for(vendor: str) -> tuple[str, ...]:
    base = base_vendor(vendor)
    if base in ("Gemini", "Antigravity"):
        return ("agy", "gemini")
    single = VENDOR_SPEND_PROVIDER.get(base)
    return (single,) if single else ()


class SpendIndex:
    """Spend totals grouped by provider and account, parsed once per regeneration.

    ``daily_spend_for_vendor`` and ``calibrate_panel_tokens`` index turns by
    ``(provider, account)`` so secondary accounts never collide with primary
    spend while legacy null-account turns still map to the primary account.
    """

    def __init__(self, rows: list[dict]):
        grouped: dict[str, list[_SpendEntry]] = {}
        by_acct: dict[tuple[str, str | None], list[_SpendEntry]] = {}
        for row in rows:
            provider = row.get("provider")
            if not isinstance(provider, str):
                continue
            if provider in ("agy", "gemini") and is_agy_excluded_model(row.get("model")):
                continue
            epoch = _spend_epoch(row)
            if epoch is None:
                continue
            raw_acct = row.get("account")
            acct = raw_acct.strip().lower() if isinstance(raw_acct, str) and raw_acct.strip() else None
            tok = _opt_int(row.get("total_tokens"))
            uncached = _opt_int(row.get("uncached_input_tokens"))
            cached = _opt_int(row.get("cached_tokens")) or 0
            cw = _opt_int(row.get("cache_write_tokens")) or 0
            out_tok = _opt_int(row.get("output_tokens")) or 0
            if uncached is None:
                inp = _opt_int(row.get("input_tokens"))
                if inp is not None:
                    if provider == "claude":
                        uncached = max(0, inp)
                        if row.get("cache_write_tokens") is None and tok is not None:
                            cw = max(0, tok - uncached - cached - out_tok)
                    else:
                        uncached = max(0, inp - cached)
                else:
                    uncached = max(0, (tok or 0) - cached - cw - out_tok)
            entry: _SpendEntry = (
                epoch,
                acct,
                tok,
                uncached,
                cw,
                cached,
                out_tok,
                _opt_float(row.get("cost_usd")),
                _opt_float(row.get("api_equiv_usd")),
                _opt_int(row.get("flagship_equiv_tokens")),
                row.get("model") if isinstance(row.get("model"), str) else None,
            )
            grouped.setdefault(provider, []).append(entry)
            by_acct.setdefault((provider, acct), []).append(entry)
        self._by = grouped
        self._by_acct = by_acct

    def for_provider(self, provider: str) -> list[tuple[float, int | None, float | None]]:
        return [(e[0], e[2], e[7]) for e in self._by.get(provider, [])]

    def for_vendor(
        self,
        vendor: str,
        *,
        account: str | None = None,
        is_primary: bool = True,
    ) -> list[_SpendEntry]:
        providers = _spend_providers_for(vendor)
        if not providers:
            return []
        norm_acct = account.strip().lower() if isinstance(account, str) and account.strip() else None
        out: list[_SpendEntry] = []
        for prov in providers:
            if norm_acct is None:
                out.extend(self._by.get(prov, []))
            elif is_primary:
                attributed = self._by_acct.get((prov, norm_acct), [])
                if attributed:
                    out.extend(attributed)
                else:
                    out.extend(self._by_acct.get((prov, None), []))
            else:
                out.extend(self._by_acct.get((prov, norm_acct), []))
        return out


def _as_spend_index(spend_rows: list[dict] | SpendIndex) -> SpendIndex:
    from .spend_blocks import ColumnSpend

    if isinstance(spend_rows, (SpendIndex, ColumnSpend)):
        return spend_rows
    return SpendIndex(list(spend_rows))


def _vendor_account_scope(vendor: str, primaries: dict[str, str | None] | None) -> tuple[str | None, bool]:
    explicit = ACCOUNT_VENDOR_ACCOUNT.get(vendor)
    if explicit:
        return explicit, False
    providers = _spend_providers_for(vendor)
    if primaries:
        for prov in providers:
            if primaries.get(prov):
                return primaries[prov], True
    return None, True


def daily_spend_for_vendor(
    spend_rows: list[dict] | SpendIndex,
    vendor: str,
    *,
    days: int = 14,
    now: datetime | None = None,
    primaries: dict[str, str | None] | None = None,
) -> list[dict]:
    """Last ``days`` local-day token/$ totals. Separate grain from the % chart."""
    from .utilization import token_counts

    tz = local_tz()
    now_local = (now or datetime.now(tz)).astimezone(tz)
    today = now_local.date()
    start = today - timedelta(days=days - 1)
    buckets = {
        start + timedelta(days=i): {"tokens": 0, "cost_usd": 0.0, "cost_n": 0, "cached": 0, "output": 0}
        for i in range(days)
    }
    if _spend_providers_for(vendor):
        index = _as_spend_index(spend_rows)
        acct, is_primary = _vendor_account_scope(vendor, primaries)
        entries = index.for_vendor(vendor, account=acct, is_primary=is_primary)
        if hasattr(entries, "daily"):
            for day in buckets:
                midnight = datetime.combine(day, datetime.min.time(), tzinfo=tz)
                buckets[day] = entries.daily(midnight.timestamp(), (midnight + timedelta(days=1)).timestamp())
        else:
            for entry in entries:
                day = datetime.fromtimestamp(entry[0], tz).date()
                if day not in buckets:
                    continue
                if entry[2] is not None:
                    buckets[day]["tokens"] += entry[2]
                    if entry[2] > 0:
                        buckets[day]["cached"] += entry[5]
                        buckets[day]["output"] += entry[6]
                if entry[7] is not None:
                    buckets[day]["cost_usd"] += entry[7]
                    buckets[day]["cost_n"] += 1
    out: list[dict] = []
    for day in sorted(buckets):
        b = buckets[day]
        out.append(
            {
                "day": day.strftime("%d %b"),
                "date": day.isoformat(),
                "tokens": b["tokens"],
                "counts": token_counts(b["tokens"], b["cached"], b["output"]),
                "cost_usd": None if b["cost_n"] == 0 else round(b["cost_usd"], 4),
            }
        )
    return out


def _burn_segments(g: pd.DataFrame, resets: list[ResetEvent], vendor: str, series: str) -> list[tuple[float, float, float]]:
    """Split recent same-plan samples into ``(t0_epoch, t1_epoch, delta_used_pct)``."""
    if len(g) < 2:
        return []
    tz = g["ts_local"].iloc[0].tzinfo
    reset_epochs = sorted(
        (r.at.astimezone(tz) if r.at.tzinfo else r.at.replace(tzinfo=tz)).timestamp()
        for r in resets
        if r.vendor == vendor and r.series == series
    )
    epochs = [ts.timestamp() for ts in g["ts_local"]]
    used = [100.0 - float(v) for v in g["remaining_percent"]]
    segs: list[tuple[float, float, float]] = []
    seg_start = 0
    for i in range(1, len(epochs)):
        crossed_reset = any(epochs[i - 1] < rt <= epochs[i] for rt in reset_epochs)
        big_drop = (used[i - 1] - used[i]) >= 5.0
        gap = (epochs[i] - epochs[i - 1]) > 12 * 3600
        if crossed_reset or big_drop or gap:
            delta = used[i - 1] - used[seg_start]
            if delta >= 5.0:
                segs.append((epochs[seg_start], epochs[i - 1], delta))
            seg_start = i
    delta = used[-1] - used[seg_start]
    if delta >= 5.0:
        segs.append((epochs[seg_start], epochs[-1], delta))
    return segs


def _sum_spend_window(entries: list[_SpendEntry], t0: float, t1: float, provider: str) -> dict[str, float]:
    from ai_quotas.token_pricing import score_turn

    if hasattr(entries, "window"):
        return entries.window(t0, t1)[0]
    raw_tok = uncached = cw = cached = out_tok = flagship = 0
    api_usd = 0.0
    for e in entries:
        if e[0] < t0 or e[0] > t1:
            continue
        tok = e[2] or 0
        if tok <= 0:
            continue
        raw_tok += tok
        uncached += e[3]
        cw += e[4]
        cached += e[5]
        out_tok += e[6]
        if e[8] is not None and e[9] is not None:
            api_usd += e[8]
            flagship += e[9]
        else:
            val = score_turn(
                provider,
                e[10],
                uncached_in=e[3],
                cache_write_5m=e[4],
                cached_in=e[5],
                output=e[6],
                native_cost_usd=e[7],
            )
            api_usd += val.api_equiv_usd
            flagship += val.flagship_equiv_tokens
    return {
        "raw": float(raw_tok),
        "uncached": float(uncached),
        "cw": float(cw),
        "cached": float(cached),
        "out": float(out_tok),
        "api_usd": api_usd,
        "flagship": float(flagship),
    }


def _dominant_spend_model(entries: list[_SpendEntry], t0: float, t1: float) -> tuple[str | None, float]:
    """Return ``(top_model_name, share_of_tokens)`` in ``[t0, t1]``."""
    if hasattr(entries, "window"):
        return entries.window(t0, t1)[1]
    by_model: dict[str, float] = {}
    total = 0.0
    for e in entries:
        if e[0] < t0 or e[0] > t1:
            continue
        tok = float(e[2] or 0)
        if tok <= 0:
            continue
        total += tok
        if e[10]:
            by_model[e[10]] = by_model.get(e[10], 0.0) + tok
    if not by_model or total <= 0:
        return None, 0.0
    top = max(by_model, key=by_model.get)
    return top, by_model[top] / total


def _fmt_seg_iso(ts: float, tz) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M")


def calibrate_panel_tokens(
    df: pd.DataFrame,
    resets: list[ResetEvent],
    spend_rows: list[dict] | SpendIndex,
    vendor: str,
    series: str | None = None,
    *,
    primaries: dict[str, str | None] | None = None,
    tier_start: date | None = None,
    group_epoch_plans: bool = False,
    is_shared: bool = False,
) -> dict | None:
    """Empirical per-1% token, flagship-token, and API-$ calibration for one panel."""
    from ai_quotas.subscription_history import filter_calibration_segments
    from ai_quotas.token_pricing import flagship_unit_for

    series = series or PRIMARY_SERIES.get(vendor)
    if not series or is_session_series(series):
        return None
    providers = _spend_providers_for(vendor)
    if not providers:
        return None
    g = real_quota_rows(
        df[(df["vendor"] == vendor) & (df["series"] == series)]
    ).dropna(subset=["remaining_percent"]).sort_values("ts_local")
    if len(g) < 2:
        return None
    tz = g["ts_local"].iloc[-1].tzinfo
    cutoff = g["ts_local"].iloc[-1] - timedelta(days=30)
    if tier_start is not None:
        epoch_dt = datetime(tier_start.year, tier_start.month, tier_start.day, tzinfo=tz)
        if epoch_dt > cutoff:
            cutoff = epoch_dt
    g = g[g["ts_local"] >= cutoff]
    if "plan" in g.columns:
        plans = g["plan"].dropna()
        if not plans.empty:
            current_plan = plans.iloc[-1]
            if not group_epoch_plans:
                g = g[(g["plan"] == current_plan) | g["plan"].isna()]
            elif tier_start is not None:
                on_start_day = g["ts_local"].dt.date == tier_start
                first_new = g[on_start_day & (g["plan"] == current_plan)]
                if not first_new.empty:
                    t_new = first_new["ts_local"].iloc[0]
                    prev_other = g[
                        on_start_day & (g["ts_local"] < t_new) & g["plan"].notna() & (g["plan"] != current_plan)
                    ]
                    if not prev_other.empty:
                        g = g[g["ts_local"] >= t_new]
    from .utilization import calibration_modes, calibration_rows, fable_entries

    eff_primaries = primaries if primaries is not None else df.attrs.get("primaries")
    acct, is_primary = _vendor_account_scope(vendor, eff_primaries)
    g = calibration_rows(g, providers[0], acct)
    segs = _burn_segments(g, resets, vendor, series)
    if not segs:
        return None
    entries = _as_spend_index(spend_rows).for_vendor(vendor, account=acct, is_primary=is_primary)
    if ACCOUNT_SERIES_BASE.get(series, series) == "Claude Fable":
        entries = fable_entries(entries)
    if not entries:
        return None
    first_spend_ts = entries.first_epoch if hasattr(entries, "first_epoch") else min(e[0] for e in entries)
    seg_dicts = [
        {"t0": t0, "t1": t1, "delta_pct": delta, **_sum_spend_window(entries, t0, t1, providers[0])}
        for t0, t1, delta in segs
    ]
    raw_burn = sum(s["delta_pct"] for s in seg_dicts if s["raw"] > 0)
    raw_api_sum = sum(s["api_usd"] for s in seg_dicts if s["raw"] > 0)
    raw_rate = round(raw_api_sum / raw_burn, 4) if raw_burn > 0 else None
    kept, dropped = filter_calibration_segments(
        seg_dicts, is_shared=is_shared, first_spend_ts=first_spend_ts
    )
    totals = {"raw": 0.0, "uncached": 0.0, "cw": 0.0, "cached": 0.0, "out": 0.0, "api_usd": 0.0, "flagship": 0.0}
    burn_pct = 0.0
    model_weights: dict[str, float] = {}
    for seg in kept:
        burn_pct += seg["delta_pct"]
        for k in totals:
            totals[k] += seg[k]
        dom, share = _dominant_spend_model(entries, seg["t0"], seg["t1"])
        if dom and share > 0:
            model_weights[dom] = model_weights.get(dom, 0.0) + seg["raw"] * share
    if burn_pct < 5.0 or totals["raw"] <= 0:
        return None
    raw_total = totals["raw"]
    modes = calibration_modes(kept, is_shared)
    dom_model = max(model_weights, key=model_weights.get) if model_weights else None
    dom_share = round(model_weights[dom_model] / raw_total, 3) if dom_model and raw_total > 0 else 0.0
    dropped_out = [
        {
            "start": _fmt_seg_iso(s["t0"], tz),
            "end": _fmt_seg_iso(s["t1"], tz),
            "delta_pct": round(s["delta_pct"], 1),
            "raw_api_usd_per_pct": s.get("api_usd_per_pct"),
            "tokens_per_pct": s.get("tokens_per_pct"),
            "reason": s.get("reason"),
        }
        for s in dropped
        if s.get("reason") != "no_local_spend"
    ]
    return {
        "tokens_per_pct": round(raw_total / burn_pct, 1),
        "flagship_tokens_per_pct": round(totals["flagship"] / burn_pct, 1),
        "api_usd_per_pct": round(totals["api_usd"] / burn_pct, 4),
        "raw_api_usd_per_pct": raw_rate,
        "flagship_unit": flagship_unit_for(providers[0]),
        "burn_pct_sampled": round(burn_pct, 1),
        "segments": len(kept),
        "token_rate_spread": modes["raw"]["spread"],
        "token_modes": modes,
        "sample_start": int(kept[0]["t0"]),
        "outliers_filtered": len(dropped_out),
        "dropped_segments": dropped_out,
        "dominant_model": dom_model,
        "dominant_model_share": dom_share,
        "cache_share": round(totals["cached"] / raw_total, 4),
        "breakdown": {
            "uncached_in": int(totals["uncached"]),
            "cache_write": int(totals["cw"]),
            "cached_in": int(totals["cached"]),
            "output": int(totals["out"]),
        },
    }


def tokens_per_percent(
    df: pd.DataFrame,
    resets: list[ResetEvent],
    spend_rows: list[dict] | SpendIndex,
    vendor: str,
    series: str | None = None,
) -> float | None:
    """TOKEN-GAUGE: tokens observed ÷ Δused% over recent same-plan burn."""
    cal = calibrate_panel_tokens(df, resets, spend_rows, vendor, series)
    return None if cal is None else float(cal["tokens_per_pct"])


def annotate_reset_tokens(
    resets: list[ResetEvent],
    df: pd.DataFrame,
    spend_rows: list[dict] | SpendIndex,
) -> list[ResetEvent]:
    """Append leftover-token estimates to reset labels. $ labels stay as-is."""
    spend = _as_spend_index(spend_rows)
    gauges: dict[tuple[str, str], float | None] = {}
    out: list[ResetEvent] = []
    for r in resets:
        if is_plan_change(r):
            out.append(r)
            continue
        key = (r.vendor, r.series)
        if key not in gauges:
            gauges[key] = tokens_per_percent(df, resets, spend, r.vendor, r.series)
        tpp = gauges[key]
        qty = r.used_before if r.kind == "free" else r.remaining_before
        extra = fmt_tokens(None if tpp is None else qty * tpp)
        if extra:
            out.append(replace(r, label=f"{r.label} · {extra}"))
        else:
            out.append(r)
    return out


def color_map(order: list[str]) -> dict[str, str]:
    return {s: COLORS.get(s, "#888888") for s in order}


def default_plots_dir() -> Path:
    """Runtime plot output directory (not committed)."""
    from ai_quotas.paths import plots_dir

    return plots_dir()


def prepare(
    samples: Path | None = None,
    *,
    out_dir: Path | None = None,
) -> tuple:
    """Load samples, detect resets. Optionally ensure ``out_dir`` exists."""
    df, cutoff = load_long(samples)
    resets = detect_resets(df)
    if out_dir is not None:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
    return df, resets, cutoff


def title_vendor(vendor: str, df: pd.DataFrame) -> str:
    return vendor


def subtitle_resets(
    resets: list[ResetEvent],
    vendor: str | None = None,
    series: list[str] | None = None,
) -> str:
    """Summary line. Pass `series` to scope it to what the plot actually draws.

    Without it a Claude plot showing only the week series would still claim the
    4 resets that belong to Claude 5h.
    """
    rs = [
        r
        for r in resets
        if (vendor is None or r.vendor == vendor) and (series is None or r.series in series)
    ]
    loss = sum(r.remaining_before / 100.0 * r.window_usd for r in rs)
    if any(not r.window_usd for r in rs):
        return f"At least ${loss:.0f} underutilised · some prices unknown" if loss else "Subscription price unknown"
    return f"${loss:.0f} underutilised · estimate"


if __name__ == "__main__":
    df, resets, cutoff = prepare()
    print("cutoff:", cutoff.isoformat())
    print("rows:", len(df), "span:", df["ts_local"].min(), "→", df["ts_local"].max())
    for v in VENDORS:
        order = series_order_for_vendor(df, v)
        print(f"\n{v}: {order}")
    print()
    print(format_money_report(resets))
