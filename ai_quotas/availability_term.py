"""Weekly availability in the terminal: the dashboard panel's squares, in coloured cells.

Shown at the AI-launch pause (``ai-quotas advice --gate``), on top of ``ai-quotas advice`` in a
terminal, atop the TUI's Table and Advice tabs, and by ``ai-quotas availability``.
Same model and colours as the Telegram picture (``availability_png``) and the web panel.
"""
from __future__ import annotations

import os
import shutil
from datetime import datetime
from typing import Any

from ai_quotas.availability import Account, Bar, compact, peak, percent

H, CW, GAP = 7, 15, 2  # big square: 7 rows x 15 columns ≈ square in terminal fonts
MH, MW, MGAP = 2, 12, 1  # small accounts: one 2-row strip
BLOCKS = " ▁▂▃▄▅▆▇█"
WELL, TEXT, MUTED, BORDER = (31, 34, 44), (232, 234, 239), (142, 148, 160), (66, 71, 84)
RESET, BOLD = "\033[0m", "\033[1m"


def _rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def _mix(color: tuple[int, int, int], alpha: float = 0.5) -> tuple[int, int, int]:
    r, g, b = (round(c * alpha + w * (1 - alpha)) for c, w in zip(color, WELL, strict=True))
    return r, g, b


def _fg(c: tuple[int, int, int]) -> str:
    return f"\033[38;2;{c[0]};{c[1]};{c[2]}m"


def _bg(c: tuple[int, int, int]) -> str:
    return f"\033[48;2;{c[0]};{c[1]};{c[2]}m"


def _labels(bar: Bar, rows: int, mini: bool) -> dict[int, tuple[str, bool]]:
    """{row from top: (text, bold)} centred in the column, as the web stacks them."""
    if mini:
        return {0: (percent(bar.pct), True), 1: (compact(bar.tokens), False)}
    lines = ([(bar.name, False)] if bar.name else []) + [(compact(bar.tokens), True), (percent(bar.pct), False)]
    first = (rows - len(lines)) // 2
    return {first + k: line for k, line in enumerate(lines)}


def _column(bar: Bar, top: float, rows: int, width: int, mini: bool, color: bool) -> list[str]:
    """One bar as ``rows`` strings of ``width`` cells, filled from the bottom by tokens / peak."""
    filled = rows * min(1.0, (bar.tokens or 0) / top) if top else 0.0
    fill = _mix(_rgb(bar.color))
    labels = _labels(bar, rows, mini)
    out = []
    for r in range(rows):
        cover = max(0.0, min(1.0, filled - (rows - 1 - r)))
        text, bold = labels.get(r, ("", False))
        text = text[:width].center(width) if text else ""
        if not color:
            glyph = BLOCKS[round(cover * 8)] if cover < 1 else "█"
            out.append(text if text.strip() else glyph * width)
            continue
        back = fill if cover >= (0.5 if text else 1.0) else WELL
        if text:
            out.append(_bg(back) + _fg(TEXT) + (BOLD if bold else "") + text + RESET)
        elif 0 < cover < 1:
            out.append(_bg(WELL) + _fg(fill) + BLOCKS[round(cover * 8)] * width + RESET)
        else:
            out.append(_bg(back) + " " * width + RESET)
    return out


def _card(account: Account, top: float, mini: bool, color: bool, width: int | None = None) -> list[str]:
    rows = MH if mini else H
    card_w = width if width is not None else (MW if mini else CW)
    n = len(account.bars)
    widths = [(card_w - (n - 1)) // n + (1 if k < (card_w - (n - 1)) % n else 0) for k in range(n)]
    cols = [_column(b, top, rows, w, mini, color) for b, w in zip(account.bars, widths, strict=True)]
    sep = (_bg(WELL) + _fg(BORDER) + "│" + RESET) if color else "│"
    lines = [sep.join(col[r] for col in cols) for r in range(rows)]
    if not color:  # no colour: a frame shows where the square is
        lines = ["┌" + "─" * card_w + "┐", *("│" + line + "│" for line in lines), "└" + "─" * card_w + "┘"]
    return lines


def _names(name: str, width: int, rows: int) -> list[str]:
    words, out, line = name.split(), [], ""
    for word in words:
        if line and len(line) + 1 + len(word) > width:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    out.append(line)
    return [x[:width].ljust(width) for x in (out + [""] * rows)[:rows]]


def _mini_width(count: int, columns: int, color: bool) -> int:
    """Keep a small-account strip on one row in ~88-col TUI panes without cramping wider terminals."""
    border = 0 if color else 2
    if count <= 0:
        return MW
    fit = (columns - 2 - (count - 1) * MGAP) // count - border
    return min(MW, fit) if 8 <= fit < MW else MW


def _grid(group: list[Account], mini: bool, color: bool, columns: int) -> list[str]:
    inner_w = _mini_width(len(group), columns, color) if mini else CW
    width = inner_w + (0 if color else 2)
    gap = " " * (MGAP if mini else GAP)
    per_row = max(1, (columns - 2 + len(gap)) // (width + len(gap)))
    top, out = peak(group), []
    for start in range(0, len(group), per_row):
        chunk = group[start:start + per_row]
        cards = [_card(a, top, mini, color, width=inner_w) for a in chunk]
        tall = 2 if mini and any(len(a.name) > width for a in chunk) else 1
        names = [_names(a.name, width, tall) for a in chunk]
        if out:
            out.append("")
        out += ["  " + gap.join(card[r] for card in cards) for r in range(len(cards[0]))]
        out += ["  " + gap.join(n[r] for n in names).rstrip() for r in range(tall)]
    return out


def _columns() -> int:
    """Terminal width even when stdout is captured (the launcher reads ``$(ai-quotas advice --gate)``)."""
    if os.getenv("COLUMNS", "").isdigit():
        return int(os.environ["COLUMNS"])
    for fd in (1, 2, 0):
        try:
            return os.get_terminal_size(fd).columns
        except OSError:
            continue
    return shutil.get_terminal_size((100, 40)).columns


def current(*, color: bool = True, columns: int | None = None) -> str:
    """The block from the latest dashboard data; empty when there is none."""
    from ai_quotas import availability

    accounts, written = availability.load()
    return render(accounts, written=written, color=color, columns=columns)


def render(accounts: list[Account], *, written: datetime | None, color: bool = True,
           columns: int | None = None, tz: Any = None) -> str:
    """The whole block; empty string when there is nothing current to show."""
    if not accounts:
        return ""
    cols = columns or _columns()
    dim = (_fg(MUTED), RESET) if color else ("", "")
    stamp = f" · data {written.astimezone(tz):%H:%M}" if written else ""
    head = [f"  {BOLD if color else ''}Weekly availability{RESET if color else ''}"
            f"  {dim[0]}estimated tokens left · % of weekly quota{stamp}{dim[1]}", ""]
    big, small = [a for a in accounts if a.big], [a for a in accounts if not a.big]
    body = _grid(big, False, color, cols) if big else []
    if small:
        body += ["", f"  {dim[0]}Small accounts{dim[1]}", *_grid(small, True, color, cols)]
    return "\n".join(head + body)
