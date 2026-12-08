"""Which models need more usage: short advice over every account, pool and banked reset.

The soft rules this follows and the reference advice it must agree with:
``~/calm/skills/library/workflow/quota-advice/`` (SKILL.md, examples.md).
Reads stored readings only; never samples.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from ai_quotas.advice_capacity import format_usd, pool_capacity, portfolio_capacity
from ai_quotas.advice_gate import (  # noqa: F401 — re-exported for callers/tests
    DAY_STARTS,
    PAUSE,
    changes,
    gate,
    state_path,
)
from ai_quotas.advice_pools import (  # noqa: F401 — re-exported for callers/tests
    EXHAUST_MARGIN,
    FIVE_HOUR_TIGHT_LEFT,
    FRESH,
    IDLE_USED,
    MAIN,
    POOLS,
    _aware,
    banked,
    is_cancelled,
    labels,
    pick_never_map,
    read_pools,
)
from ai_quotas.advice_render import (  # noqa: F401 — re-exported for callers/tests
    _ANSI,
    BAR,
    NOTE,
    OUT_LEFT,
    SECTIONS,
    VENDOR,
    paint,
    render,
    span,
    terminal_width,
)

ORDER = ("claude", "codex", "grok", "agy")
SEND = {"grok": "basic tasks", "codex": "builds, basic tasks", "claude": "advanced work", "agy": "advanced work"}
ROUTE = {"work": "Superlinear work", "shared": "146 work"}
SHORT = {"Claude Fable": "Fable"}

EVEN_PER_DAY = 100.0 / 7
MORE_NEED = 1.5 * EVEN_PER_DAY
MORE_LEFT = 20.0
NEAR_HOURS = 48.0
OUT_HOURS = 6.0
SWITCH_LEFT = 50.0
RESET_SOON = timedelta(days=14)
FIVE_HOUR_NOTE_USED = 50.0


def _is_never(never_map: dict[str, dict[str, str]], provider: str, account: str | None) -> bool:
    return bool(account and account.lower() in never_map.get(provider, {}))


def _date(ts: datetime, tz: Any) -> str:
    local = ts.astimezone(tz)
    return f"{local.day} {local:%b}"


def _resets_note(expiries: list[datetime | None], now: datetime, tz: Any, *, short: bool = False) -> tuple[str, str]:
    count = len(expiries)
    note = f"{count} banked" if short else f"{count} banked reset{'s' if count != 1 else ''}"
    first = expiries[0] if expiries else None
    kind = "banked"
    if first is not None and first - now <= RESET_SOON:
        note += f" · exp {_date(first, tz)}" if short else f", first expires {_date(first, tz)}"
        if first - now <= timedelta(hours=NEAR_HOURS):
            kind = "banked_urgent"
        elif first - now <= timedelta(days=7):
            kind = "banked_soon"
    return kind, note


def _five_hour_tight(pool: dict[str, Any]) -> bool:
    fh = pool.get("five_hour")
    return bool(fh and (fh.get("blocked") or fh.get("tight")))


def _switch_target(pool: dict[str, Any], pools: list[dict[str, Any]], never_map: dict[str, dict[str, str]]) -> str:
    others = [
        p for p in pools
        if p["provider"] == pool["provider"]
        and p["window"] == pool["window"]
        and p["account"] != pool["account"]
        and p["left"] >= SWITCH_LEFT
        and not _is_never(never_map, p["provider"], p["account"])
        and not _five_hour_tight(p)
    ]
    if not others:
        return ""
    best = min(others, key=lambda p: ((p.get("capacity") or {}).get("price_kind") == "free", -p["left"]))
    return f"{best['label']} has {best['left']:.0f}%"


def _pool_less_parts(
    pool: dict[str, Any],
    resets: dict[tuple[str, str | None, str], list[datetime | None]],
) -> tuple[float | None, list[list[str]], list[str], bool]:
    notes: list[list[str]] = []
    facts: list[str] = []
    urgencies: list[float] = []
    weekly_hit = False

    fh = pool.get("five_hour") if pool["window"] == MAIN[pool["provider"]] else None
    if fh and fh.get("blocked"):
        urgencies.append(-1.0)
        msg = f"5h hit ({fh['used']:.0f}% used), resets in {span(fh['hours'])}"
        notes.append(["five_hour", msg, f"5h hit ↻ {span(fh['hours'])}"])
        facts.append(msg)
    elif fh and fh.get("tight"):
        urgencies.append(fh["gone_hours"] if fh.get("gone_hours") is not None else fh["hours"])
        msg = f"5h {fh['used']:.0f}%/{fh['left']:.0f}% left, resets in {span(fh['hours'])}"
        notes.append(["five_hour", msg, f"5h {fh['left']:.0f}% ↻ {span(fh['hours'])}"])
        facts.append(msg)

    n_banked = len(resets.get((pool["provider"], pool["account"], pool["window"]), []))
    effective_left = pool["left"] + 100.0 * n_banked
    burn = pool["burn_per_day"]
    gone_eff = effective_left / burn * 24 if burn else None

    if pool["left"] <= OUT_LEFT and pool["hours"] > OUT_HOURS:
        weekly_hit = True
        if n_banked > 0:
            urgencies.append(0.5)
            msg = f"use a banked reset ({n_banked} banked)"
            notes.append(["banked", msg, f"use reset ({n_banked}r)"])
            facts.append(f"{pool['used']:.0f}% used / {pool['left']:.0f}% left — {msg}")
        else:
            urgencies.append(0.0)
            facts.append(f"{pool['used']:.0f}% used / {pool['left']:.0f}% left for {span(pool['hours'])}")
    elif gone_eff is not None and gone_eff < pool["hours"] * EXHAUST_MARGIN:
        weekly_hit = True
        urgencies.append(gone_eff)
        incl = f" (incl. {n_banked} reset{'s' if n_banked != 1 else ''})" if n_banked else ""
        incl_s = f" (+{n_banked}r)" if n_banked else ""
        msg = f"burns {burn:.0f}%/d, gone in {span(gone_eff)}{incl}"
        notes.append(["burn", msg, f"{burn:.0f}%/d, {span(gone_eff)}{incl_s}"])
        facts.append(f"burns {burn:.0f}% a day, gone in {span(gone_eff)}{incl}, resets in {span(pool['hours'])}")

    return (min(urgencies) if urgencies else None), notes, facts, weekly_hit


def _build_less(
    pools: list[dict[str, Any]],
    resets: dict[tuple[str, str | None, str], list[datetime | None]],
    never_map: dict[str, dict[str, str]],
    rank: Any,
) -> tuple[list[dict[str, Any]], set[tuple[str, str | None, str]]]:
    less_by_login: dict[tuple[str, str | None], dict[str, Any]] = {}
    less_windows: set[tuple[str, str | None, str]] = set()
    for pool in pools:
        if _is_never(never_map, pool["provider"], pool["account"]):
            continue
        urgency, notes, facts, weekly_hit = _pool_less_parts(pool, resets)
        if urgency is None:
            continue
        if weekly_hit:
            less_windows.add((pool["provider"], pool["account"], pool["window"]))
        switch = _switch_target(pool, pools, never_map)
        cap_inline = (pool.get("capacity") or {}).get("text_inline") or ""
        cap_txt = f" ({cap_inline})" if cap_inline else ""
        text = f"{pool['title']} · {pool['label']} — {' · '.join(facts)}{cap_txt}" + (f" → {switch}" if switch else "")
        login = (pool["provider"], pool["account"])
        if login not in less_by_login or urgency < less_by_login[login]["urgency"]:
            less_by_login[login] = {**pool, "urgency": urgency, "text": text, "notes": notes, "arrow": switch}
    return sorted(less_by_login.values(), key=lambda p: (p["urgency"], *rank(p))), less_windows


def _expiring(expiries: list[datetime | None], moment: datetime) -> list[datetime]:
    return [e for e in expiries if e is not None and e - moment <= RESET_SOON]


def _format_more_row(
    pool: dict[str, Any],
    group: list[dict[str, Any]],
    resets: dict[tuple[str, str | None, str], list[datetime | None]],
    moment: datetime,
    tz: Any,
    noted: set[tuple[str, str | None, str]],
) -> dict[str, Any]:
    login = (pool["provider"], pool["account"])
    extra = ", ".join(
        f"{SHORT.get(p['title'], p['title'])} {p['used']:.0f}/{p['left']:.0f}%"
        for p in group
        if p is not pool
    )
    cap_inline = (pool.get("capacity") or {}).get("text_inline") or ""
    cap_txt = f" ({cap_inline})" if cap_inline else ""
    text = (
        f"{pool['title']} · {pool['label']} — {pool['used']:.0f}% used / {pool['left']:.0f}% left"
        f"{cap_txt}{f' ({extra})' if extra else ''}, resets in {span(pool['hours'])}"
    )
    notes: list[list[str]] = []
    reset_pool = (*login, pool["window"])
    if reset_pool in resets:
        noted.add(reset_pool)
        kind, note_long = _resets_note(resets[reset_pool], moment, tz)
        _, note_short = _resets_note(resets[reset_pool], moment, tz, short=True)
        notes.append([kind, note_long, note_short])
        text += f" · {note_long}"
    if extra:
        notes.append(["second", extra, extra])
    fh = pool.get("five_hour")
    if fh and fh.get("used", 0) >= FIVE_HOUR_NOTE_USED and not fh.get("tight"):
        msg5 = f"5h {fh['left']:.0f}% left ↻ {span(fh['hours'])}"
        notes.append(["five_hour_info", msg5, f"5h {fh['left']:.0f}% ↻ {span(fh['hours'])}"])
        text += f" · {msg5}"
    send = ROUTE.get(pool["label"]) or SEND[pool["provider"]]
    return {**pool, "text": f"{text} → {send}", "notes": notes, "arrow": send}


def _banked_only_entries(
    resets: dict[tuple[str, str | None, str], list[datetime | None]],
    noted: set[tuple[str, str | None, str]],
    less_windows: set[tuple[str, str | None, str]],
    tight_claude: set[tuple[str, str | None]],
    never_map: dict[str, dict[str, str]],
    moment: datetime,
    tz: Any,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    label_map = labels()
    for login, expiries in sorted(resets.items(), key=lambda item: str(item[0])):
        first = expiries[0]
        if login in noted or login in less_windows or first is None or first - moment > RESET_SOON:
            continue
        if _is_never(never_map, login[0], login[1]) or (login[0], login[1]) in tight_claude:
            continue
        if (login[0], login[1], MAIN.get(login[0], "")) in less_windows:
            continue
        label = label_map.get((login[1] or "").lower()) or (login[1] or "?").split("@")[0]
        title = POOLS.get((login[0], login[2]), login[0])
        kind, note_long = _resets_note(expiries, moment, tz)
        _, note_short = _resets_note(expiries, moment, tz, short=True)
        send = ROUTE.get(label) or SEND.get(login[0], "")
        entries.append({
            "provider": login[0], "account": login[1], "label": label, "window": "banked", "title": title,
            "text": f"{title} · {label} — {note_long}" + (f" → {send}" if send else ""),
            "notes": [[kind, note_long, note_short]], "arrow": send,
        })
    return entries


def _build_more(
    pools: list[dict[str, Any]],
    resets: dict[tuple[str, str | None, str], list[datetime | None]],
    never_map: dict[str, dict[str, str]],
    less_windows: set[tuple[str, str | None, str]],
    moment: datetime,
    tz: Any,
) -> tuple[list[dict[str, Any]], set[tuple[str, str | None]]]:
    spare: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    tight_claude = {(p["provider"], p["account"]) for p in pools if _five_hour_tight(p)}
    for pool in pools:
        login = (pool["provider"], pool["account"])
        if _is_never(never_map, *login) or _five_hour_tight(pool) or (*login, pool["window"]) in less_windows:
            continue
        regular = not pool["idle"] and pool["left"] >= MORE_LEFT and pool["need_per_day"] >= MORE_NEED
        exp_soon = pool["window"] == MAIN[pool["provider"]] and bool(_expiring(resets.get((*login, pool["window"]), []), moment))
        if regular or exp_soon:
            spare.setdefault(login, []).append(pool)

    noted: set[tuple[str, str | None, str]] = set()
    heads = [min(group, key=lambda p: p["window"] != MAIN[p["provider"]]) for group in spare.values()]

    def _head_key(p: dict[str, Any]) -> tuple[bool, float, float]:
        expiries = resets.get((p["provider"], p["account"], p["window"]), [])
        exp_h = (expiries[0] - moment).total_seconds() / 3600.0 if expiries and expiries[0] else None
        imminent = p["hours"] <= NEAR_HOURS or (exp_h is not None and exp_h <= NEAR_HOURS)
        soonest = min(p["hours"], exp_h) if exp_h is not None else p["hours"]
        return (not imminent, -p["lost"], soonest)

    more = [_format_more_row(pool, spare[(pool["provider"], pool["account"])], resets, moment, tz, noted)
            for pool in sorted(heads, key=_head_key)]
    more.extend(_banked_only_entries(resets, noted, less_windows, tight_claude, never_map, moment, tz))
    return more, set(spare.keys())


def _build_idle(
    pools: list[dict[str, Any]],
    never_map: dict[str, dict[str, str]],
    used_in_more: set[tuple[str, str | None]],
    rank: Any,
) -> list[dict[str, Any]]:
    idle: list[dict[str, Any]] = []
    for provider in ORDER:
        unused = sorted(
            (p for p in pools
             if p["provider"] == provider and p["idle"] and p["window"] == MAIN[provider]
             and not _is_never(never_map, p["provider"], p["account"])
             and (p["provider"], p["account"]) not in used_in_more),
            key=rank,
        )
        if not unused:
            continue
        title = POOLS[(provider, MAIN[provider])]
        count = len(unused)
        kinds = {(p.get("capacity") or {}).get("price_kind") for p in unused}
        paid_usd = sum(float((p.get("capacity") or {}).get("total_usd") or 0.0)
                       for p in unused if (p.get("capacity") or {}).get("price_kind") == "paid")
        if kinds == {"free"}:
            cap, cap_txt = {"price_kind": "free", "label_full": "free", "label_total": "free", "label_usd": "free"}, " (free)"
        elif paid_usd > 0:
            lbl = f"~{format_usd(paid_usd)}"
            cap, cap_txt = {"price_kind": "paid", "label_full": lbl, "label_total": lbl, "label_usd": lbl}, f" ({lbl})"
        else:
            cap, cap_txt = {"price_kind": "unpriced", "label_full": "", "label_total": "", "label_usd": ""}, ""
        idle.append({
            "provider": provider, "accounts": [p["account"] for p in unused], "title": title,
            "label": ", ".join(p["label"] for p in unused), "used": 0.0, "left": 100.0,
            "capacity": cap, "notes": [["idle", "unused for a week", "unused for a week"]], "arrow": "",
            "text": f"{title} — {count} account{'s' if count != 1 else ''} at 0% used / 100% left{cap_txt}, "
                    f"unused for a week: {', '.join(p['label'] for p in unused)}",
        })
    return idle


def build(
    samples: list[dict[str, Any]],
    credit_rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    tz: Any = None,
    sub_config: dict | None = None,
) -> dict[str, Any]:
    """The advice as data: ``more``, ``idle``, ``less``, ``missing``, and ``capacity``."""
    moment = _aware(now or datetime.now(UTC))
    if tz is None:
        from ai_quotas.alert_text import local_tz

        tz = local_tz()
    today = moment.astimezone(tz).date().isoformat()
    pools, missing = read_pools(samples, moment)
    resets = banked(credit_rows, moment)
    never_map = pick_never_map()
    for pool in pools:
        n_banked = len(resets.get((pool["provider"], pool["account"], pool["window"]), []))
        pool["capacity"] = pool_capacity(pool, banked_count=n_banked, today=today, sub_config=sub_config)
    summary_cap = portfolio_capacity(pools, resets, pick_never_map=never_map, main_windows=MAIN)

    def rank(p: dict[str, Any]) -> tuple[int, str]:
        return (ORDER.index(p["provider"]), p["label"])

    less, less_windows = _build_less(pools, resets, never_map, rank)
    more, used_in_more = _build_more(pools, resets, never_map, less_windows, moment, tz)
    idle = _build_idle(pools, never_map, used_in_more, rank)

    gaps = []
    for provider in ORDER:
        rows = sorted((m for m in missing if m["provider"] == provider), key=lambda m: m["label"])
        if rows:
            ages = [f"{m['label']} ({span(m['age_hours']) if m['age_hours'] is not None else 'over a week'})" for m in rows]
            gaps.append({
                "provider": provider, "accounts": [m["account"] for m in rows], "title": rows[0]["title"],
                "ages": [[m["label"], span(m["age_hours"]) if m["age_hours"] is not None else "over a week"] for m in rows],
                "text": f"{rows[0]['title']} — {', '.join(ages)}",
            })

    return {
        "ts": moment.astimezone(tz).isoformat(timespec="seconds"),
        "capacity": summary_cap,
        "more": more, "idle": idle, "less": less, "missing": gaps,
        "snapshot": {
            "windows": {f"{p['provider']}|{p['account']}|{p['window']}|{p['label']}|{p['title']}": p["resets_at"]
                        for p in pools if not p["idle"]},
            "resets": {f"{prov}|{acc}" + ("" if scope == "week" else f"|{scope}"): len(exp)
                       for (prov, acc, scope), exp in resets.items()},
        },
    }
