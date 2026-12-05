"""
visuals/cards.py

Owner, 2026-11-17 ("I want all of these"): the pictures, drawn locally with Pillow; nothing is sent anywhere to be drawn.

- `render(card)`: PNG bytes for a card spec from an EmbedSpec (`{"type": "task", ...}` or `{"type": "week", ...}`); None for anything
  it cannot draw, so a bad spec costs the picture, never the message.
- The bot's Discord avatar and banner are the owner's own design and are never set by code (owner, 2026-11-18).

Never drawn, by design: the Trust score or level, or anything about when the release comes.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

from visuals.style import COLORS

__all__ = ["render", "STATE_COLORS"]

logger = logging.getLogger("ai_coach_keyholder.visuals")

BG_TOP, BG_BOTTOM = (48, 28, 46), (26, 16, 26)          # owner, 2026-11-23: a dark plum, her look (was a dark navy)
TEXT, MUTED, TRACK = (240, 240, 245), (160, 162, 180), (60, 62, 80)
GOLD = (241, 196, 15)
STATE_COLORS = {"clean": (46, 204, 113), "missed": (231, 76, 60), "vacation": (149, 165, 166), "none": None}
_FONT_DIRS = (Path("C:/Windows/Fonts"), Path("/usr/share/fonts/truetype/dejavu"), Path("/Library/Fonts"))
_FONT_FILES = {True: ("segoeuib.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf"), False: ("segoeui.ttf", "DejaVuSans.ttf", "Arial.ttf")}


def _rgb(name: str | None) -> tuple[int, int, int]:
    value = COLORS.get(name or "", COLORS["blue"])
    return (value >> 16) & 255, (value >> 8) & 255, value & 255


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    for folder in _FONT_DIRS:
        for name in _FONT_FILES[bold]:
            path = folder / name
            if path.exists():
                try:
                    return ImageFont.truetype(str(path), size)
                except OSError:
                    continue
    return ImageFont.load_default(size=size)


def _canvas(width: int, height: int, top=BG_TOP, bottom=BG_BOTTOM):
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (width, height), bottom)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        t = y / max(1, height - 1)
        draw.line([(0, y), (width, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    return image, draw


def _png(image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _padlock(draw, cx: float, cy: float, size: float, color, *, keyhole=BG_BOTTOM, open_: bool = False) -> None:
    """A padlock centred on (cx, cy), `size` tall."""
    body_w, body_h = size * 0.78, size * 0.55
    body_top = cy - size / 2 + size * 0.45
    shackle_w, thick = size * 0.52, max(2, size * 0.1)
    left = cx - shackle_w / 2
    lift = size * 0.14 if open_ else 0
    draw.arc([left, cy - size / 2 - lift, left + shackle_w, cy - size / 2 + shackle_w - lift], 180, 360, fill=color, width=round(thick))
    draw.line([(left + thick / 2, cy - size / 2 + shackle_w / 2 - lift), (left + thick / 2, body_top + 2 - (lift if open_ else 0))],
              fill=color, width=round(thick))
    right = left + shackle_w - thick / 2
    draw.line([(right, cy - size / 2 + shackle_w / 2 - lift), (right, body_top + 2)], fill=color, width=round(thick))
    draw.rounded_rectangle([cx - body_w / 2, body_top, cx + body_w / 2, body_top + body_h], radius=size * 0.08, fill=color)
    r = size * 0.07
    hole_y = body_top + body_h * 0.42
    draw.ellipse([cx - r, hole_y - r, cx + r, hole_y + r], fill=keyhole)
    draw.polygon([(cx - r * 0.55, hole_y), (cx + r * 0.55, hole_y), (cx + r * 0.9, hole_y + body_h * 0.33), (cx - r * 0.9, hole_y + body_h * 0.33)],
                 fill=keyhole)


def _wrap(draw, text: str, font, width: int, max_lines: int) -> list[str]:
    words, lines, line = text.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= width:
            line = trial
            continue
        if line:
            lines.append(line)
        line = word
        if len(lines) == max_lines:
            break
    if line and len(lines) < max_lines:
        lines.append(line)
    if len(lines) == max_lines and " ".join(lines) != " ".join(words):
        while lines[-1] and draw.textlength(lines[-1] + "...", font=font) > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip() + "..."
    return lines


# ---------------------------------------------------------------------------------------------------------------------- task card

def _task(card: dict) -> bytes:
    width, height = 900, 260
    image, draw = _canvas(width, height)
    accent = _rgb(card.get("color"))
    draw.rectangle([0, 0, 12, height], fill=accent)
    draw.text((48, 34), str(card.get("label") or "TASK")[:40], font=_font(22, bold=True), fill=accent)
    headline = _font(40, bold=True)
    y = 74
    for line in _wrap(draw, str(card.get("headline") or ""), headline, 640, 2):
        draw.text((48, y), line, font=headline, fill=TEXT)
        y += 52
    note = str(card.get("note") or "")[:60]
    if note:
        font = _font(22, bold=True)
        w = draw.textlength(note, font=font)
        draw.rounded_rectangle([48, height - 66, 48 + w + 32, height - 26], radius=20, fill=(60, 52, 20))
        draw.text((64, height - 61), note, font=font, fill=GOLD)
    _padlock(draw, width - 110, height / 2, 130, accent)
    return _png(image)


# ---------------------------------------------------------------------------------------------------------------------- week card

def _week(card: dict) -> bytes:
    days = list(card.get("days") or [])[:7]
    tiles = list(card.get("tiles") or [])[:5]
    panels = [(key, fn) for key, fn in (("training", _training_panel), ("lifts", _lifts_panel), ("sleep", _sleep_panel)) if card.get(key)]
    base = 400 if tiles else 230
    width, height = 900, base + PANEL_H * len(panels)
    image, draw = _canvas(width, height)
    accent = _rgb("blue")
    draw.rectangle([0, 0, width, 8], fill=accent)
    draw.text((40, 30), str(card.get("title") or "Your week")[:60], font=_font(34, bold=True), fill=TEXT)
    label_font, step = _font(20, bold=True), (width - 80) / 7
    for i, day in enumerate(days):
        cx, cy, r = 40 + step * i + step / 2, 140, 30
        color = STATE_COLORS.get(day.get("state"))
        if color is None:
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=TRACK, width=4)
        else:
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)
        label = str(day.get("label") or "")[:3]
        draw.text((cx - draw.textlength(label, font=label_font) / 2, cy + r + 8), label, font=label_font, fill=MUTED)
    if tiles:
        tile_w, gap, top = (width - 80 - 16 * (len(tiles) - 1)) / len(tiles), 16, 250
        name_font, value_font = _font(15, bold=True), _font(34, bold=True)
        for i, tile in enumerate(tiles):
            x = 40 + i * (tile_w + gap)
            draw.rounded_rectangle([x, top, x + tile_w, top + 120], radius=14, fill=(42, 44, 60))
            draw.text((x + 16, top + 12), str(tile.get("label") or "")[:16].upper(), font=name_font, fill=MUTED)
            done, total = tile.get("done"), tile.get("total")
            value = str(tile.get("value") if tile.get("value") is not None else f"{done}/{total}")[:10]
            draw.text((x + 16, top + 38), value, font=value_font, fill=TEXT)
            if isinstance(done, (int, float)) and isinstance(total, (int, float)) and total > 0:
                frac = max(0.0, min(1.0, done / total))
                bar_top = top + 92
                draw.rounded_rectangle([x + 16, bar_top, x + tile_w - 16, bar_top + 10], radius=5, fill=TRACK)
                if frac > 0:
                    color = STATE_COLORS["clean"] if frac >= 0.999 else (GOLD if frac >= 0.5 else STATE_COLORS["missed"])
                    draw.rounded_rectangle([x + 16, bar_top, x + 16 + (tile_w - 32) * frac, bar_top + 10], radius=5, fill=color)
    for i, (key, panel) in enumerate(panels):
        try:
            panel(draw, list(card[key]), base + PANEL_H * i, width)
        except Exception:
            logger.exception("A %s panel of the weekly card could not be drawn; the rest stays.", key)
    return _png(image)


# ---------------------------------------------------------------------------------------------------------------------- D115 panels
# Owner, 2026-12-05 ("Both"): training and sleep under the week. Only what the review's text says too; never Trust, tokens or the release.

PANEL_H = 250
EXCUSED = (149, 165, 166)


def _panel_title(draw, title: str, top: float, legend: tuple = ()) -> None:
    draw.line([40, top + 6, 860, top + 6], fill=TRACK, width=2)
    draw.text((40, top + 18), title, font=_font(18, bold=True), fill=MUTED)
    x, font = 860, _font(15, bold=True)
    for label, color in reversed(legend):
        x -= draw.textlength(label, font=font)
        draw.text((x, top + 20), label, font=font, fill=MUTED)
        x -= 22
        draw.rounded_rectangle([x, top + 22, x + 14, top + 36], radius=3, fill=color)
        x -= 18


def _training_panel(draw, weeks: list, top: float, width: int) -> None:
    _panel_title(draw, f"TRAINING, LAST {len(weeks)} WEEKS", top,
                 (("Done", STATE_COLORS["clean"]), ("Moved", EXCUSED), ("Missed", STATE_COLORS["missed"])))
    weeks = weeks[-8:]
    floor, room = top + 205, 140
    most = max([3] + [int(w.get("done") or 0) + int(w.get("excused") or 0) + int(w.get("missed") or 0) for w in weeks])
    unit, step = room / most, (width - 80) / max(1, len(weeks))
    small, label_font = _font(18, bold=True), _font(15, bold=True)
    for i, w in enumerate(weeks):
        cx, half = 40 + step * i + step / 2, min(34, step * 0.3)
        y = floor
        for part, color in (("done", STATE_COLORS["clean"]), ("excused", EXCUSED), ("missed", STATE_COLORS["missed"])):
            n = int(w.get(part) or 0)
            if n:
                draw.rectangle([cx - half, y - n * unit, cx + half, y], fill=color)
                y -= n * unit
        if y == floor:
            draw.line([cx - half, floor, cx + half, floor], fill=TRACK, width=3)
        done = str(int(w.get("done") or 0))
        draw.text((cx - draw.textlength(done, font=small) / 2, y - 26), done, font=small, fill=TEXT)
        label = str(w.get("label") or "")[:7]
        draw.text((cx - draw.textlength(label, font=label_font) / 2, floor + 8), label, font=label_font, fill=MUTED)


def _sleep_panel(draw, nights: list, top: float, width: int) -> None:
    _panel_title(draw, "SLEEP SCORE", top, (("High 85+", STATE_COLORS["clean"]), ("OK 70+", GOLD), ("Low", STATE_COLORS["missed"])))
    nights = nights[:7]
    floor, room = top + 190, 120
    step = (width - 80) / max(1, len(nights))
    value_font, label_font = _font(18, bold=True), _font(15, bold=True)
    for i, n in enumerate(nights):
        cx, half, score = 40 + step * i + step / 2, min(30, step * 0.3), n.get("score")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            color = STATE_COLORS["clean"] if score >= 85 else GOLD if score >= 70 else STATE_COLORS["missed"]
            h = room * max(0.0, min(100.0, float(score))) / 100
            draw.rounded_rectangle([cx - half, floor - h, cx + half, floor], radius=6, fill=color)
            text = f"{score:g}"
            draw.text((cx - draw.textlength(text, font=value_font) / 2, floor - h - 26), text, font=value_font, fill=TEXT)
        else:
            draw.rounded_rectangle([cx - half, floor - 12, cx + half, floor], radius=4, outline=TRACK, width=2)
        label = str(n.get("label") or "")[:3]
        hours = n.get("hours")
        under = f"{label} {hours:.1f}h" if isinstance(hours, (int, float)) and not isinstance(hours, bool) else label
        draw.text((cx - draw.textlength(under, font=label_font) / 2, floor + 8), under, font=label_font, fill=MUTED)


def _lifts_panel(draw, lifts: list, top: float, width: int) -> None:
    _panel_title(draw, "TOP WEIGHTS", top)
    lifts = [l for l in lifts if len(l.get("points") or []) >= 2][:3]
    box_w = (width - 80 - 20 * (max(1, len(lifts)) - 1)) / max(1, len(lifts))
    name_font, value_font, label_font = _font(17, bold=True), _font(22, bold=True), _font(13, bold=True)
    for i, lift in enumerate(lifts):
        x0, y0 = 40 + i * (box_w + 20), top + 50
        draw.rounded_rectangle([x0, y0, x0 + box_w, y0 + 180], radius=14, fill=(42, 44, 60))
        points = [(str(d), float(kg)) for d, kg in lift["points"]]
        draw.text((x0 + 16, y0 + 10), str(lift.get("name") or "").replace("_", " ").upper()[:18], font=name_font, fill=MUTED)
        value = f"{points[0][1]:g} -> {points[-1][1]:g} kg"
        draw.text((x0 + 16, y0 + 34), value, font=value_font, fill=TEXT)
        lo, hi = min(kg for _d, kg in points), max(kg for _d, kg in points)
        span = (hi - lo) or 1.0
        left, right, bottom, height = x0 + 24, x0 + box_w - 24, y0 + 150, 70
        xy = [(left + (right - left) * j / (len(points) - 1), bottom - height * (kg - lo) / span) for j, (_d, kg) in enumerate(points)]
        draw.line(xy, fill=GOLD, width=4)
        for px, py in xy:
            draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=GOLD)
        draw.text((left - 8, bottom + 8), points[0][0][:7], font=label_font, fill=MUTED)
        last = points[-1][0][:7]
        draw.text((right + 8 - draw.textlength(last, font=label_font), bottom + 8), last, font=label_font, fill=MUTED)


# ---------------------------------------------------------------------------------------------------------------------- milestone card

def _milestone(card: dict) -> bytes:
    """D116 (owner, 2026-12-05): the number, what it counts, one line."""
    width, height = 900, 260
    image, draw = _canvas(width, height)
    draw.rectangle([0, 0, 12, height], fill=GOLD)
    number = str(card.get("number") or "")[:4]
    big = _font(120, bold=True)
    draw.text((48, 40), number, font=big, fill=GOLD)
    x = 48 + draw.textlength(number, font=big) + 28
    draw.text((x, 78), str(card.get("unit") or "")[:20], font=_font(30, bold=True), fill=TEXT)
    y = 124
    for line in _wrap(draw, str(card.get("line") or ""), _font(24), 760 - int(x - 48), 2):
        draw.text((x, y), line, font=_font(24), fill=MUTED)
        y += 32
    _padlock(draw, width - 100, height / 2, 110, GOLD)
    return _png(image)


_RENDERERS = {"task": _task, "week": _week, "milestone": _milestone}


def render(card: dict | None) -> bytes | None:
    if not isinstance(card, dict) or card.get("type") not in _RENDERERS:
        return None
    try:
        return _RENDERERS[card["type"]](card)
    except Exception:
        logger.exception("A %s card could not be drawn; the message goes without it.", card.get("type"))
        return None


