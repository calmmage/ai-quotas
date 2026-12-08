"""Weekly availability as a PNG for the Telegram report: the dashboard panel's look, dark theme.

Pillow draws it (uv dependency group ``report``); without Pillow ``availability_png`` returns None
and the report goes out without this picture, like any other plot that fails.
"""
from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path
from typing import Any

from ai_quotas.availability import Account, Bar, compact, peak, percent

S = 2  # drawn at 2x: Telegram downsizes, text stays sharp
BG, PANEL, BORDER, DIVIDER = (17, 19, 26), (27, 30, 39), (66, 71, 84), (58, 62, 74)
WELL, TEXT, MUTED = (31, 34, 44), (232, 234, 239), (142, 148, 160)
CARD, GAP, PAD, COLS = 200, 18, 36, 4
MINI_MIN, MINI_H, MINI_GAP = 96, 58, 8
FILL_ALPHA = 0.5
_FONTS = ("/System/Library/Fonts/HelveticaNeue.ttc", "/System/Library/Fonts/Helvetica.ttc")


def _font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont

    for path in _FONTS:
        if Path(path).exists():
            return ImageFont.truetype(path, size * S, index=1 if bold else 0)
    return ImageFont.load_default(size * S)


def _rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def _mix(color: tuple[int, int, int], under: tuple[int, int, int], alpha: float) -> tuple[int, ...]:
    return tuple(round(c * alpha + u * (1 - alpha)) for c, u in zip(color, under, strict=True))


def _center(draw: Any, cx: float, y: float, text: str, font: Any, fill: Any) -> None:
    draw.text((cx * S, y * S), text, font=font, fill=fill, anchor="mt")


def _bar(draw: Any, box: tuple[float, float, float, float], bar: Bar, top: float, mini: bool) -> None:
    """One column: fill from the bottom by tokens / group peak, labels centred like the web."""
    x0, y0, x1, y1 = box
    if top and bar.tokens:
        h = (y1 - y0) * min(1.0, bar.tokens / top)
        draw.rectangle((x0 * S, (y1 - h) * S, x1 * S, y1 * S), fill=_mix(_rgb(bar.color), WELL, FILL_ALPHA))
    cx = (x0 + x1) / 2
    if mini:
        _center(draw, cx, y0 + 10, percent(bar.pct), _font(15, True), TEXT)
        _center(draw, cx, y0 + 31, compact(bar.tokens), _font(13), TEXT)
        return
    lines = ([(bar.name, _font(15), 18)] if bar.name else []) + [
        (compact(bar.tokens), _font(21, True), 26), (percent(bar.pct), _font(15), 18)]
    y = (y0 + y1) / 2 - sum(step for _, _, step in lines) / 2
    for text, font, step in lines:
        _center(draw, cx, y, text, font, TEXT)
        y += step


def _card(img: Any, x: float, y: float, w: float, h: float, account: Account, top: float, mini: bool) -> None:
    """A rounded well: bars drawn on their own tile, pasted through a rounded mask (no square corners)."""
    from PIL import Image, ImageDraw

    radius = (4 if mini else 9) * S
    tile = Image.new("RGB", (round(w * S), round(h * S)), WELL)
    draw = ImageDraw.Draw(tile)
    width = w / len(account.bars)
    for i, bar in enumerate(account.bars):
        _bar(draw, (i * width, 0, (i + 1) * width, h), bar, top, mini)
        if i:
            draw.line((i * width * S, 0, i * width * S, h * S), fill=DIVIDER, width=S)
    mask = Image.new("L", tile.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, tile.size[0] - 1, tile.size[1] - 1), radius, fill=255)
    img.paste(tile, (round(x * S), round(y * S)), mask)
    ImageDraw.Draw(img).rounded_rectangle((x * S, y * S, (x + w) * S, (y + h) * S), radius, outline=BORDER, width=S)


def _name(draw: Any, x: float, y: float, w: float, text: str, size: int) -> None:
    font = _font(size)
    words, line, rows = text.split(), "", []
    for word in words:  # wrap to the card width, as the web's overflow-wrap does
        trial = f"{line} {word}".strip()
        if line and draw.textlength(trial, font=font) > w * S:
            rows.append(line)
            line = word
        else:
            line = trial
    rows.append(line)
    for k, row in enumerate(rows[:2]):
        draw.text((x * S, (y + k * (size + 3)) * S), row, font=font, fill=TEXT)


def render(accounts: list[Account], *, written: datetime | None, tz: Any = None) -> bytes:
    from PIL import Image, ImageDraw

    big, small = [a for a in accounts if a.big], [a for a in accounts if not a.big]
    rows = -(-len(big) // COLS)
    width = 2 * PAD + COLS * CARD + (COLS - 1) * GAP
    inner = width - 2 * PAD
    # One row of minis when they fit at MINI_MIN wide, as the web's auto-fit grid does.
    mini_cols = max(1, min(len(small), (inner + MINI_GAP) // (MINI_MIN + MINI_GAP)))
    mini_w = (inner - (mini_cols - 1) * MINI_GAP) / mini_cols
    mini_rows = -(-len(small) // mini_cols) if small else 0
    height = PAD + 76 + rows * (CARD + 44) + (mini_rows * (MINI_H + 48) + 34 if small else 0) + PAD
    img = Image.new("RGB", (width * S, height * S), BG)
    draw = ImageDraw.Draw(img)
    draw.text((PAD * S, PAD * S), "Weekly availability", font=_font(26, True), fill=TEXT)
    stamp = f" · data {written.astimezone(tz):%a %-d %b %H:%M}" if written else ""
    draw.text((PAD * S, (PAD + 36) * S), "Estimated tokens left · % of weekly quota" + stamp,
              font=_font(15), fill=MUTED)
    top, y = peak(big), PAD + 76
    for i, account in enumerate(big):
        x = PAD + (i % COLS) * (CARD + GAP)
        cy = y + (i // COLS) * (CARD + 44)
        _card(img, x, cy, CARD, CARD, account, top, False)
        _name(draw, x, cy + CARD + 8, CARD, account.name, 16)
    if small:
        y += rows * (CARD + 44)
        draw.text((PAD * S, y * S), "Small accounts", font=_font(17, True), fill=TEXT)
        y += 34
        top = peak(small)
        for i, account in enumerate(small):
            x = PAD + (i % mini_cols) * (mini_w + MINI_GAP)
            cy = y + (i // mini_cols) * (MINI_H + 48)
            _card(img, x, cy, mini_w, MINI_H, account, top, True)
            _name(draw, x, cy + MINI_H + 6, mini_w, account.name, 14)
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def availability_png(accounts: list[Account], *, written: datetime | None, tz: Any = None) -> bytes | None:
    """PNG bytes, or None without Pillow, without accounts or on any drawing failure."""
    if not accounts:
        return None
    try:
        return render(accounts, written=written, tz=tz)
    except Exception:  # a picture failure must never stop the report
        return None
