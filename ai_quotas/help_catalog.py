"""Grouped command catalog and static help formatter for ai-quotas."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from typing import Literal

ItemKind = Literal["view", "web", "action"]


@dataclass(frozen=True)
class CommandItem:
    id: str
    title: str
    command: str
    summary: str
    kind: ItemKind
    subparser: str | None = None
    action_argv: tuple[str, ...] | None = None
    confirm: bool = False
    hint_only: bool = False


@dataclass(frozen=True)
class Swimlane:
    id: str
    title: str
    items: tuple[CommandItem, ...]
    collapsed_by_default: bool = False


_WEEKLY_REVIEW = CommandItem(
    "weekly-review", "Weekly", "private review",
    "Latest periodic portfolio digest & waste notes", "view",
)

_DIGEST_ITEMS = (
    CommandItem(
        "table", "Table", "ai-quotas --plain",
        "Availability squares, remaining, spent, reset ETA", "view",
    ),
    CommandItem(
        "advice", "Advice", "ai-quotas advice",
        "Availability squares, use more / use less, capacity", "view", subparser="advice",
    ),
    CommandItem(
        "morning", "Morning", "ai-quotas morning",
        "Daily digest: quotas, yesterday $, waste, alerts", "view", subparser="morning",
    ),
    CommandItem(
        "dashboard", "Dashboard", "ai-quotas open",
        "Live charts, account stacks & 90d API activity", "web", subparser="dash",
    ),
)

_DETAILS_ITEMS = (
    CommandItem(
        "full", "Full burn", "ai-quotas --full",
        "Every window (5h, Fable, Argon, GPT) + 24h/total pace", "view",
    ),
    CommandItem(
        "spend", "Spend", "ai-quotas spend --no-harvest",
        "Local session tokens & $ (24h, 7d, all)", "view", subparser="spend",
    ),
    CommandItem(
        "money", "Money", "ai-quotas money",
        "Unused $ at renewals, claimable API credits", "view", subparser="money",
    ),
    CommandItem(
        "history", "History", "ai-quotas history",
        "Peak used% per reset period & averages", "view", subparser="history",
    ),
    CommandItem(
        "legend", "Legend", "ai-quotas legend",
        "Columns, pace colors & reset thresholds", "view", subparser="legend",
    ),
)

_AGENTS_ITEMS = (
    CommandItem(
        "verdicts", "Verdicts", "ai-quotas verdicts --pretty",
        "STOP / WARN / OK across every login & resets", "view", subparser="verdicts",
    ),
    CommandItem(
        "pick", "Pick", "ai-quotas pick",
        "Chosen harness & account for spawning an agent", "view", subparser="pick",
    ),
    CommandItem(
        "alerts", "Alerts", "ai-quotas alert --dry-run",
        "Firing burn & reset-soon alerts (dry-run)", "view", subparser="alert",
    ),
    CommandItem(
        "burn", "Burn plan", "ai-quotas burn",
        "Proposed dry-run tasks for spare quota", "view", subparser="burn",
    ),
)

_ACTIONS_ITEMS = (
    CommandItem(
        "sample", "Sample", "ai-quotas sample",
        "Probe vendor logins now & append samples", "action",
        subparser="sample", action_argv=("sample",), confirm=True,
    ),
    CommandItem(
        "plot", "Plot", "ai-quotas plot",
        "Regenerate Plotly / uPlot HTML dashboards", "action",
        subparser="plot", action_argv=("plot",),
    ),
    CommandItem(
        "dash", "Dash server", "ai-quotas dash --open",
        "Local server on 127.0.0.1:8765, live regen", "action",
        subparser="dash", action_argv=("dash", "--open"),
    ),
    CommandItem(
        "squares", "Squares", "ai-quotas squares",
        "Filled squares of remaining quota (Opus | Fable split; --web for browser)", "view",
        subparser="squares",
    ),
    CommandItem(
        "ingest", "Ingest", "ai-quotas ingest",
        "Pull & import remote sampler spool files", "action",
        subparser="ingest", action_argv=("ingest",), confirm=True,
    ),
)

_ACCOUNTS_ITEMS = (
    CommandItem(
        "logins", "Logins", "ai-quotas logins",
        "Owned sampler logins health (ok / needs-relogin)", "view", subparser="logins",
    ),
    CommandItem(
        "subscription", "Plans", "ai-quotas subscription --detect",
        "Plan prices & 5x / 20x / Pro detection", "view", subparser="subscription",
    ),
    CommandItem(
        "grok-fix", "Grok fix", "ai-quotas grok-fix",
        "Heal Grok auth & copy live CLI login", "action",
        subparser="grok-fix", action_argv=("grok-fix",), confirm=True,
    ),
    CommandItem(
        "login", "Add login", "ai-quotas login <provider> --name <id>",
        "Create a dedicated owned sampler login", "action",
        subparser="login", hint_only=True,
    ),
)

_PLUMBING_ITEMS = (
    CommandItem(
        "sampler", "Sampler", "ai-quotas sampler --all --once",
        "Tick owned logins (--once or loop)", "action",
        subparser="sampler", action_argv=("sampler", "--all", "--once"), confirm=True,
    ),
    CommandItem(
        "agentic-step-check", "Step check", "ai-quotas agentic-step-check",
        "JSON burn verdict for agentic_step jobs", "view", subparser="agentic-step-check",
    ),
    CommandItem(
        "migrate-storage", "Migrate", "ai-quotas migrate-storage",
        "Import legacy JSONL data into SQLite", "action",
        subparser="migrate-storage", hint_only=True,
    ),
)

_ROOT_OPTION_LINES = (
    ("-r, --refresh", "fetch current quotas before displaying"),
    ("--no-refresh", "never collect; use cached samples only"),
    ("--full", "detailed burn rates, all windows and source notes"),
    ("--sort {period,vendor}", "row order: period (default) or vendor"),
    ("--json", "machine-readable display model"),
    ("--plain, --no-tui", "plain text output; do not launch interactive TUI"),
    ("--history", "peak used% per reset period (shorthand for history)"),
    ("--legend", "print column/color legend after the table"),
    ("--database PATH", "SQLite store override"),
    ("--samples PATH", "legacy JSONL source/target"),
)


def has_private_review() -> bool:
    """True when a local periodic portfolio review is configured or cached."""
    from ai_quotas import config, paths

    try:
        if config.section("telegram").get("private_review_command"):
            return True
    except Exception:
        pass
    try:
        return (paths.data_dir() / "private-review.json").is_file()
    except Exception:
        return False


def build_catalog() -> tuple[Swimlane, ...]:
    """Build grouped command swimlanes in display order."""
    digests = list(_DIGEST_ITEMS[:3])
    if has_private_review():
        digests.append(_WEEKLY_REVIEW)
    digests.append(_DIGEST_ITEMS[3])
    return (
        Swimlane(id="digests", title="Digests", items=tuple(digests)),
        Swimlane(id="details", title="Details", items=_DETAILS_ITEMS),
        Swimlane(id="agents", title="Agents", items=_AGENTS_ITEMS),
        Swimlane(id="actions", title="Actions", items=_ACTIONS_ITEMS),
        Swimlane(id="accounts", title="Accounts", items=_ACCOUNTS_ITEMS),
        Swimlane(id="plumbing", title="Plumbing", items=_PLUMBING_ITEMS, collapsed_by_default=True),
    )


def find_item(item_id: str, catalog: tuple[Swimlane, ...] | None = None) -> CommandItem | None:
    """Find a catalog item by its id (exact match)."""
    lanes = catalog if catalog is not None else build_catalog()
    for lane in lanes:
        for item in lane.items:
            if item.id == item_id:
                return item
    return None


def _subparser_choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    if not parser._subparsers:
        return {}
    for action in parser._subparsers._group_actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def _format_action_label(action: argparse.Action) -> str:
    if not action.option_strings:
        return str(action.metavar or action.dest)
    flags = ", ".join(action.option_strings)
    if action.nargs == 0:
        return flags
    if action.choices:
        return f"{flags} {{{','.join(str(c) for c in action.choices)}}}"
    meta = action.metavar or action.dest.upper()
    return f"{flags} {meta}"


def extract_subparser_options(
    parser: argparse.ArgumentParser, subcommand: str | None,
) -> list[tuple[str, str]]:
    """Extract (flags, help_text) pairs directly from an argparse subparser."""
    if not subcommand:
        return []
    sub = _subparser_choices(parser).get(subcommand)
    if sub is None:
        return []
    rows: list[tuple[str, str]] = []
    for action in sub._actions:
        if "-h" in action.option_strings or action.help == argparse.SUPPRESS:
            continue
        label = _format_action_label(action)
        if not label:
            continue
        desc = (action.help or "").replace("%%", "%").strip()
        rows.append((label, desc))
    return rows


def _paint(text: str, code: str, color: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if color else text


def format_grouped_help(parser: argparse.ArgumentParser, *, color: bool = False) -> str:
    """Render clean grouped static help with 1-word swimlanes."""
    del parser  # kept for parser-backed extensibility
    lanes = build_catalog()
    all_cmds = [it.command for lane in lanes for it in lane.items]
    col_w = max(max(len(c) for c in all_cmds), max(len(f) for f, _ in _ROOT_OPTION_LINES)) + 2

    lines = [
        _paint("ai-quotas", "1", color) + " — subscription quota table, digests & agent routing",
        "",
        "usage: ai-quotas [options] [command] [args]",
    ]
    for lane in lanes:
        lines.extend(["", _paint(f"── {lane.title} ──", "1;36", color)])
        for item in lane.items:
            lines.append(f"  {_paint(f'{item.command:<{col_w}}', '36', color)}{item.summary}")

    lines.extend(["", _paint("── Options ──", "1;36", color)])
    for flag, desc in _ROOT_OPTION_LINES:
        lines.append(f"  {flag:<{col_w}}{desc}")

    lines.extend([
        "",
        "interactive TUI: ai-quotas (or ai-quotas tui / ai-quotas help)",
        "live viewer:     ai-quotas dash --open  (local 127.0.0.1 server + live regen)",
    ])
    return "\n".join(lines)
