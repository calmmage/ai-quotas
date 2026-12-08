"""Data model for filled-square AI quota visualizations (terminal & web)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ai_quotas import core
from ai_quotas.accounts import account_of
from ai_quotas.advice_pools import banked, is_cancelled, labels, pick_never_map
from ai_quotas.storage import load_reset_credits, load_samples

PROVIDER_ORDER = {"claude": 0, "codex": 1, "grok": 2, "agy": 3}
PROVIDER_TITLES = {"claude": "Claude", "codex": "Codex", "grok": "Grok", "agy": "Gemini"}
LABEL_ORDER = {"main": 0, "shared": 1, "work": 2, "old": 3, "me": 4}
FRESH_MAX_AGE = timedelta(hours=6)

# Distinct, high-contrast colors on dark backgrounds (RGB hex).
SEGMENT_COLORS: dict[tuple[str, str], str] = {
    ("claude", "week"): "#E07A5F",        # warm terracotta — Opus / all models
    ("claude", "week_fable"): "#F4B942",  # warm amber/gold — Fable
    ("codex", "week"): "#10B981",         # emerald green
    ("grok", "week"): "#A78BFA",          # vivid violet
    ("agy", "week_gemini_pro"): "#3B82F6",  # Google blue
}


@dataclass(frozen=True)
class QuotaSegment:
    """One vertical column inside a quota square (full square or half square)."""

    key: str
    name: str
    short: str
    left: float | None
    used: float | None
    resets_at: str | None
    resets_in: str
    banked: int
    color: str
    age_minutes: float | None


@dataclass(frozen=True)
class QuotaSquare:
    """One account square containing 1 (full) or 2 (left/right split) segments."""

    provider: str
    provider_name: str
    account: str
    label: str
    plan: str | None
    segments: tuple[QuotaSegment, ...]
    resets_in: str
    banked_text: str
    excluded: bool = False
    missing: bool = False
    recheck_warning: str | None = None
    newest_ok_ts: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "provider_name": self.provider_name,
            "account": self.account,
            "label": self.label,
            "plan": self.plan,
            "segments": [asdict(s) for s in self.segments],
            "resets_in": self.resets_in,
            "banked_text": self.banked_text,
            "excluded": self.excluded,
            "missing": self.missing,
            "recheck_warning": self.recheck_warning,
            "newest_ok_ts": self.newest_ok_ts,
        }


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def format_reset_eta(hours: float | None) -> str:
    """Compact reset countdown like '4d 17h', '14h', '<1h', or '—'."""
    if hours is None or hours <= 0:
        return "—"
    if hours < 1:
        return "<1h"
    total_h = round(hours)
    days, rem_h = divmod(total_h, 24)
    if days > 0:
        return f"{days}d {rem_h}h" if rem_h else f"{days}d"
    return f"{rem_h}h"


def _read_segment(
    latest: dict[tuple[str, str], dict[str, Any]],
    provider: str,
    window: str,
    name: str,
    short: str,
    banked_count: int,
    now: datetime,
) -> QuotaSegment:
    row = latest.get((provider, window))
    ts = core.parse_ts(row.get("ts")) if row else None
    age = (now - _aware(ts)) if ts else None
    hours = core.hours_until(row.get("resets_at"), now) if row else None
    fresh = bool(row and core.ok_numeric(row) and age is not None and age <= FRESH_MAX_AGE and hours)
    used = round(float(row["used_percent"]), 1) if fresh and row is not None else None
    left = round(max(0.0, 100.0 - used), 1) if used is not None else None
    return QuotaSegment(
        key=window,
        name=name,
        short=short,
        left=left,
        used=used,
        resets_at=row.get("resets_at") if fresh and row else None,
        resets_in=format_reset_eta(hours) if fresh else "—",
        banked=banked_count,
        color=SEGMENT_COLORS.get((provider, window), "#60A5FA"),
        age_minutes=round(age.total_seconds() / 60.0, 1) if age is not None else None,
    )


def _format_banked(provider: str, segments: tuple[QuotaSegment, ...]) -> str:
    if provider == "claude":
        bits = []
        for seg in segments:
            if seg.banked > 0:
                suffix = "w" if seg.key == "week" else "F"
                bits.append(f"+{seg.banked}{suffix}")
        return " ".join(bits)
    total = sum(seg.banked for seg in segments)
    if total <= 0:
        return ""
    return f"+{total}r"


def _build_segments(
    provider: str,
    account: str | None,
    latest: dict[tuple[str, str], dict[str, Any]],
    banked_map: dict[tuple[str, str | None, str], list[datetime | None]],
    now: datetime,
) -> tuple[QuotaSegment, ...]:
    if provider == "claude":
        opus = _read_segment(
            latest, "claude", "week", "Opus", "O",
            len(banked_map.get(("claude", account, "week"), ())), now,
        )
        fable = _read_segment(
            latest, "claude", "week_fable", "Fable", "F",
            len(banked_map.get(("claude", account, "week_fable"), ())), now,
        )
        return (opus, fable)
    if provider == "codex":
        return (
            _read_segment(
                latest, "codex", "week", "Codex", "C",
                len(banked_map.get(("codex", account, "week"), ())), now,
            ),
        )
    if provider == "grok":
        return (
            _read_segment(
                latest, "grok", "week", "Grok", "G",
                len(banked_map.get(("grok", account, "week"), ())), now,
            ),
        )
    if provider == "agy":
        gem = _read_segment(
            latest, "agy", "week_gemini_pro", "Gemini", "Gem",
            len(banked_map.get(("agy", account, "week_gemini_pro"), ())), now,
        )
        return (gem,)
    return ()


def _newest_ok_and_failure(
    history: list[dict[str, Any]],
    segment_keys: set[str],
) -> tuple[str | None, str | None]:
    """Return (newest_ok_ts_iso, warning_if_newer_failure)."""
    newest_ok: datetime | None = None
    newest_ok_iso: str | None = None
    newest_fail: datetime | None = None
    newest_fail_reason: str | None = None
    for row in history:
        win = str(row.get("window") or "")
        ts = core.parse_ts(row.get("ts"))
        if ts is None:
            continue
        ts_aw = _aware(ts)
        if win in segment_keys and core.ok_numeric(row) and (newest_ok is None or ts_aw > newest_ok):
            newest_ok = ts_aw
            newest_ok_iso = ts_aw.isoformat()
        elif (win == "unknown" or (win in segment_keys and row.get("status") != "ok")) and (
            newest_fail is None or ts_aw > newest_fail
        ):
            newest_fail = ts_aw
            newest_fail_reason = str(row.get("reason") or row.get("status") or "check failed")
    if newest_fail is not None and (newest_ok is None or newest_fail > newest_ok):
        return newest_ok_iso, _short_warning(newest_fail_reason)
    return newest_ok_iso, None


def _short_warning(reason: str | None) -> str:
    text = " ".join((reason or "").split()).strip()
    if not text:
        return "Could not recheck"
    if len(text) > 110:
        return text[:107] + "…"
    return text


def _account_sort_key(sq: QuotaSquare) -> tuple[int, int, int, str]:
    return (
        1 if (sq.excluded or sq.missing) else 0,
        PROVIDER_ORDER.get(sq.provider, 9),
        LABEL_ORDER.get(sq.label.lower(), 9),
        sq.label.lower(),
    )


def build_squares(
    samples: list[dict[str, Any]],
    credit_rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    include_all: bool = False,
) -> list[QuotaSquare]:
    """Project stored samples into active account squares."""
    now = _aware(now or datetime.now(UTC))
    named = {r.get("provider") for r in samples if account_of(r)}
    groups: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for row in samples:
        if core.is_retired(row):
            continue
        provider = str(row.get("provider") or "")
        if provider not in PROVIDER_ORDER:
            continue
        account = account_of(row)
        if account is None and provider in named:
            continue
        if is_cancelled(provider, account) and not include_all:
            continue
        groups.setdefault((provider, account), []).append(row)

    label_map = labels()
    never_map = pick_never_map()
    banked_map = banked(credit_rows, now)

    squares: list[QuotaSquare] = []
    for (provider, account), history in groups.items():
        acc_str = account or "default"
        acc_lower = acc_str.lower()
        excluded = (
            is_cancelled(provider, account)
            or acc_lower in never_map.get(provider, {})
        )
        if excluded and not include_all:
            continue

        latest = core.latest_by_key(history)
        segments = _build_segments(provider, account, latest, banked_map, now)
        if not segments:
            continue
        missing = all(seg.left is None for seg in segments)
        if missing and not include_all:
            continue

        label = label_map.get(acc_lower) or acc_str.split("@")[0]
        plan = next((str(r["plan"]) for r in latest.values() if r.get("plan")), None)
        resets_in = next((s.resets_in for s in segments if s.resets_in != "—"), "—")
        ok_ts, warn = _newest_ok_and_failure(history, {s.key for s in segments})
        squares.append(
            QuotaSquare(
                provider=provider,
                provider_name=PROVIDER_TITLES.get(provider, provider.title()),
                account=acc_str,
                label=label,
                plan=plan,
                segments=segments,
                resets_in=resets_in,
                banked_text=_format_banked(provider, segments),
                excluded=excluded,
                missing=missing,
                recheck_warning=warn,
                newest_ok_ts=ok_ts,
            )
        )

    squares.sort(key=_account_sort_key)
    return squares


def _squares_document(now: datetime, squares: list, all_count: int) -> dict[str, Any]:
    newest_age_m = min(
        (
            seg.age_minutes
            for sq in squares
            for seg in sq.segments
            if seg.age_minutes is not None
        ),
        default=None,
    )
    return {
        "kind": "ai-quotas-squares",
        "ts": now.astimezone().isoformat(timespec="seconds"),
        "newest_age_minutes": newest_age_m,
        "hidden_count": max(0, all_count - len(squares)),
        "squares": [sq.to_dict() for sq in squares],
    }


def load_squares_payloads(
    path: Path,
    *,
    now: datetime | None = None,
    credit_rows: list[dict] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Shown squares and the include-all view, from one database read."""
    moment = _aware(now or datetime.now(UTC))
    samples = load_samples(path, latest_only=True)
    credits = load_reset_credits(path) if credit_rows is None else credit_rows
    every = build_squares(samples, credits, now=moment, include_all=True)
    shown = [sq for sq in every if not sq.excluded and not sq.missing]
    return _squares_document(moment, shown, len(every)), _squares_document(moment, every, len(every))


def load_squares_payload(
    path: Path,
    *,
    include_all: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Load current squares snapshot from SQLite/JSONL for CLI or Web API."""
    shown, full = load_squares_payloads(path, now=now)
    return full if include_all else shown
