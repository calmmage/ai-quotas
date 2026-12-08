"""Terminal filled-squares renderer for AI quotas."""

from __future__ import annotations

import shutil
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from ai_quotas.squares import QuotaSquare, build_squares
from ai_quotas.storage import load_reset_credits, load_samples

_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"

# Vertical eighth-blocks from empty to full (0..8).
_BLOCKS = (" ", "▁", "▂", "▃", "▄", "▅", "▆", "▇", "█")

# Inner cell dimensions: 17 chars wide x 8 rows tall ≈ 1:1 visual square in terminal fonts.
_SQUARE_ROWS = 8
_SINGLE_W = 17
_HALF_W = 8  # 8 + 1 divider + 8 = 17
_CARD_W = _SINGLE_W + 2  # +2 for left/right box borders = 19
_GAP = "   "

_EMPTY_BG = (24, 28, 38)
_BORDER_RGB = (78, 88, 108)
_DIVIDER_RGB = (64, 73, 92)


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return (120, 160, 240)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _fg(rgb: tuple[int, int, int]) -> str:
    return f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def _bg(rgb: tuple[int, int, int]) -> str:
    return f"\033[48;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def _clip(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: max(1, width - 1)] + "…"


def _fill_cell_row(
    pct: float | None,
    row_from_bottom: int,
    width: int,
    rgb: tuple[int, int, int],
    *,
    color: bool,
) -> str:
    """Render one horizontal slice of a single vertical meter column."""
    if pct is None:
        ch = "·" if row_from_bottom == _SQUARE_ROWS // 2 else " "
        txt = (" " * (width // 2) + "—" + " " * (width - width // 2 - 1)) if ch == "·" else " " * width
        if not color:
            return txt
        return f"{_bg(_EMPTY_BG)}{_fg(_BORDER_RGB)}{txt}{_RESET}"

    clamped = max(0.0, min(100.0, pct))
    total_units = round((clamped / 100.0) * (_SQUARE_ROWS * 8))
    row_units = max(0, min(8, total_units - row_from_bottom * 8))
    glyph = _BLOCKS[row_units] * width
    if not color:
        return glyph.replace(" ", "·") if row_units == 0 else glyph
    return f"{_bg(_EMPTY_BG)}{_fg(rgb)}{glyph}{_RESET}"


def _format_pct(val: float | None) -> str:
    return "—" if val is None else f"{val:.0f}%"


def _render_metric_line(sq: QuotaSquare, *, color: bool) -> str:
    if len(sq.segments) >= 2:
        l_seg, r_seg = sq.segments[0], sq.segments[1]
        l_cell = f"{f'{l_seg.short} {_format_pct(l_seg.left)}':^{_HALF_W}}"
        r_cell = f"{f'{r_seg.short} {_format_pct(r_seg.left)}':^{_HALF_W}}"
        if not color:
            return f" {l_cell}│{r_cell} "
        l_styled = f"{_BOLD}{_fg(_hex_to_rgb(l_seg.color))}{l_cell}{_RESET}"
        r_styled = f"{_BOLD}{_fg(_hex_to_rgb(r_seg.color))}{r_cell}{_RESET}"
        return f" {l_styled}{_fg(_BORDER_RGB)}│{_RESET}{r_styled} "

    seg = sq.segments[0]
    label = f"{_format_pct(seg.left)} left" if seg.left is not None else "no reading"
    padded = f"{label:^{_CARD_W}}"
    return f"{_BOLD}{_fg(_hex_to_rgb(seg.color))}{padded}{_RESET}" if color else padded


def _render_meta_line(sq: QuotaSquare, *, color: bool) -> str:
    meta_parts = [p for p in (sq.resets_in if sq.resets_in != "—" else "", sq.banked_text) if p]
    meta_raw = _clip(" · ".join(meta_parts) if meta_parts else "—", _CARD_W)
    meta_padded = f"{meta_raw:^{_CARD_W}}"
    return f"{_DIM}{meta_padded}{_RESET}" if color else meta_padded


def _render_card(sq: QuotaSquare, *, color: bool) -> list[str]:
    """Return fixed-width lines for one quota square card."""
    title_pad = f"{_clip(f'{sq.provider_name} · {sq.label}', _CARD_W):^{_CARD_W}}"
    if color:
        title_line = f"{_BOLD}{_fg(_hex_to_rgb(sq.segments[0].color))}{title_pad}{_RESET}"
        border = _fg(_BORDER_RGB)
        div = f"{_bg(_EMPTY_BG)}{_fg(_DIVIDER_RGB)}│{_RESET}"
    else:
        title_line, border, div = title_pad, "", "│"

    rst = _RESET if color else ""
    rows: list[str] = [title_line, f"{border}╭{'─' * _SINGLE_W}╮{rst}"]
    split = len(sq.segments) >= 2
    for row_from_bottom in range(_SQUARE_ROWS - 1, -1, -1):
        if split:
            l_seg, r_seg = sq.segments[0], sq.segments[1]
            left_s = _fill_cell_row(
                l_seg.left, row_from_bottom, _HALF_W, _hex_to_rgb(l_seg.color), color=color,
            )
            right_s = _fill_cell_row(
                r_seg.left, row_from_bottom, _HALF_W, _hex_to_rgb(r_seg.color), color=color,
            )
            inner = f"{left_s}{div}{right_s}"
        else:
            seg = sq.segments[0]
            inner = _fill_cell_row(
                seg.left, row_from_bottom, _SINGLE_W, _hex_to_rgb(seg.color), color=color,
            )
        rows.append(f"{border}│{rst}{inner}{border}│{rst}")
    rows.append(f"{border}╰{'─' * _SINGLE_W}╯{rst}")
    rows.append(_render_metric_line(sq, color=color))
    rows.append(_render_meta_line(sq, color=color))
    return rows


def render_squares_terminal(
    squares: Sequence[QuotaSquare],
    *,
    color: bool = True,
    width: int | None = None,
    header: str | None = None,
    legend_split: bool = True,
) -> str:
    """Render a responsive grid of filled quota squares as terminal text."""
    if not squares:
        return "\n  No active quota readings found — run `ai-quotas -r`.\n"

    term_w = width or shutil.get_terminal_size((96, 24)).columns
    per_row = max(1, (term_w - 2 + len(_GAP)) // (_CARD_W + len(_GAP)))
    per_row = min(per_row, 4, len(squares))

    out: list[str] = [""]
    title = header or "AI QUOTAS · remaining"
    if color:
        out.append(f"  {_BOLD}{title}{_RESET}")
    else:
        out.append(f"  {title}")

    has_claude_split = any(sq.provider == "claude" and len(sq.segments) >= 2 for sq in squares)
    if legend_split and has_claude_split:
        if color:
            o_col = _fg(_hex_to_rgb("#E07A5F"))
            f_col = _fg(_hex_to_rgb("#F4B942"))
            out.append(
                f"  {_DIM}Claude split:{_RESET} {o_col}█ Opus (left){_RESET}  {f_col}█ Fable (right){_RESET}"
            )
        else:
            out.append("  Claude split: O = Opus (left) | F = Fable (right)")
    out.append("")

    for idx in range(0, len(squares), per_row):
        chunk = squares[idx : idx + per_row]
        cards = [_render_card(sq, color=color) for sq in chunk]
        for line_i in range(len(cards[0])):
            out.append("  " + _GAP.join(card[line_i] for card in cards))
        out.append("")

    return "\n".join(out)


def render_web_frame(*, command: str, url: str, color: bool = True) -> str:
    """Big framed border highlighting launch command and URL for the web view."""
    rows = [
        "AI QUOTAS SQUARES · WEB VISUALIZATION",
        "",
        f"Launch command :  {command}",
        f"View URL       :  {url}",
        "",
        "Launching auto-opens the URL in your browser. Press Ctrl-C to stop.",
    ]
    inner_w = max(len(r) for r in rows) + 4
    top = "╔" + "═" * inner_w + "╗"
    sep = "╠" + "═" * inner_w + "╣"
    bot = "╚" + "═" * inner_w + "╝"

    def box_line(text: str, *, bold: bool = False) -> str:
        padded = f"  {text:<{inner_w - 2}}"
        if color and bold:
            return f"║{_BOLD}{padded}{_RESET}║"
        return f"║{padded}║"

    lines = [
        "",
        top,
        box_line(rows[0], bold=True),
        sep,
        box_line(rows[2], bold=True),
        box_line(rows[3], bold=True),
        sep,
        box_line(rows[5]),
        bot,
        "",
    ]
    if color:
        accent = _fg((120, 210, 255))
        lines[1] = accent + lines[1] + _RESET
        lines[3] = accent + lines[3] + _RESET
        lines[6] = accent + lines[6] + _RESET
        lines[8] = accent + lines[8] + _RESET
    return "\n".join(lines)


def run_squares_terminal(
    path: Path,
    *,
    include_all: bool = False,
    color: bool | None = None,
    watch: float | None = None,
) -> int:
    """Print filled quota squares to stdout (optionally refreshing on an interval)."""
    use_color = sys.stdout.isatty() if color is None else color

    def _draw() -> str:
        samples = load_samples(path, latest_only=True)
        credits = load_reset_credits(path)
        all_squares = build_squares(samples, credits, include_all=True)
        squares = (
            all_squares
            if include_all
            else [sq for sq in all_squares if not sq.excluded and not sq.missing]
        )
        hidden = max(0, len(all_squares) - len(squares))
        age = min(
            (seg.age_minutes for sq in squares for seg in sq.segments if seg.age_minutes is not None),
            default=None,
        )
        age_str = f"as of {age:.0f}m ago" if isinstance(age, (int, float)) else "saved readings"
        hdr = f"AI QUOTAS · remaining ({age_str})"
        text = render_squares_terminal(squares, color=use_color, header=hdr)
        if hidden and not include_all:
            note = f"  (+{hidden} excluded/stale hidden · pass --all to show · --web for browser)\n"
            text += (f"{_DIM}{note}{_RESET}" if use_color else note)
        return text

    if not watch or watch <= 0:
        print(_draw())
        return 0

    try:
        while True:
            if sys.stdout.isatty():
                sys.stdout.write("\033[2J\033[H")
            sys.stdout.write(_draw())
            sys.stdout.flush()
            time.sleep(watch)
    except KeyboardInterrupt:
        print()
        return 0
