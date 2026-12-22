"""
visuals/cards.py

Owner, 2026-11-17 ("I want all of these"): the pictures, drawn locally with Pillow; nothing is sent anywhere to be drawn.
Owner, 2026-12-05 ("Improve the graphics", chose "Picture cards"): an icon per kind, smoother (supersampled) edges, and clearer charts (gridlines, thin columns with a gap between parts, values on the caps, a
legend wherever colour carries meaning, and an icon on every day so its state never rests on colour alone).

D276 (owner, 2026-12-23, "Update the graphics"): redrawn after his own avatar, a gold heart key on a chain over black. The kind's icon hangs as a
pendant on that chain, the surfaces are flat and nearly black, and gold is kept for the chain, the tokens and what was earned. Lines get their
own card: the sentence in handwriting on ruled paper.

- `render(card)`: PNG bytes for a card spec from an EmbedSpec (`{"type": "task", ...}`, `"week"`, `"milestone"` or `"lines"`); None for anything
  it cannot draw, so a bad spec costs the picture, never the message.
- Everything is drawn at SS times its size and scaled down to OUT, so edges are smooth; coordinates below are in the logical
  900-pixel-wide frame.
- Fonts: Segoe UI on Windows, DejaVu on Linux, Arial on macOS, else Pillow's own; a missing font changes the look, never the content.
- The bot's Discord avatar and banner are the owner's own design and are never set by code (owner, 2026-11-18).

Never drawn, by design: the Trust score or level, or anything about when the release comes.
"""

from __future__ import annotations

import io
import logging
import math
from functools import lru_cache
from pathlib import Path

from visuals.style import COLORS

__all__ = ["render", "STATE_COLORS"]

logger = logging.getLogger("ai_coach_keyholder.visuals")

SS, OUT = 3, 1.5                    # drawn at 3x, saved at 1.5x: smooth edges, sharp on a phone

BG_TOP, BG_BOTTOM = (30, 19, 29), (17, 11, 17)          # D276: nearly black, with a trace of her plum (owner, 2026-11-23)
TEXT, MUTED, FAINT = (244, 240, 246), (178, 166, 184), (120, 106, 124)
PANEL, TRACK = (39, 27, 38), (255, 255, 255, 30)
GOLD, GOLD_DEEP = (238, 184, 76), (178, 122, 36)          # the avatar's gold
# Status colours, checked on the plum surface with the dataviz validator (2026-12-05): good/neutral/critical and good/warning/critical
# pass the colour-blind separation (worst 9.2) and 3:1 contrast. Each is shown with a legend or an icon too.
GOOD, WARN, BAD, NEUTRAL = (52, 211, 153), (245, 185, 66), (242, 84, 91), (142, 154, 175)
STATE_COLORS = {"clean": GOOD, "missed": BAD, "vacation": NEUTRAL, "none": None}
STATE_WORDS = {"clean": "clean", "missed": "missed", "vacation": "vacation", "none": "not counted yet"}
EXCUSED = NEUTRAL

_FONT_DIRS = (Path("C:/Windows/Fonts"), Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/dejavu"),
              Path("/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"))
_FONT_FILES = {
    "regular": ("segoeui.ttf", "DejaVuSans.ttf", "Arial.ttf"),
    "semibold": ("seguisb.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf"),
    "bold": ("segoeuib.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf"),
    "hand": ("segoepr.ttf", "Inkfree.ttf", "DejaVuSans-Oblique.ttf", "Bradley Hand Bold.ttf", "Arial Italic.ttf"),
    "black": ("seguibl.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf", "Arial Black.ttf", "Arial Bold.ttf"),
}


def _rgb(name: str | None) -> tuple[int, int, int]:
    value = COLORS.get(name or "", COLORS["rose"])
    return (value >> 16) & 255, (value >> 8) & 255, value & 255


def _mix(a, b, t: float) -> tuple[int, int, int]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a[:3], b[:3]))


@lru_cache(maxsize=64)
def _font(size: float, weight: str = "bold"):
    from PIL import ImageFont
    px = max(1, round(size * SS))
    for folder in _FONT_DIRS:
        for name in _FONT_FILES[weight]:
            path = folder / name
            if path.exists():
                try:
                    return ImageFont.truetype(str(path), px)
                except OSError:
                    continue
    return ImageFont.load_default(size=px)


class _Pen:
    """An RGBA canvas drawn at SS times the logical size; every method takes logical coordinates."""

    def __init__(self, width: float, height: float, *, top=BG_TOP, bottom=BG_BOTTOM) -> None:
        from PIL import Image, ImageDraw
        self.w, self.h = width, height
        size = (round(width * SS), round(height * SS))
        mask = Image.linear_gradient("L").resize((512, 512)).rotate(-28, resample=Image.Resampling.BICUBIC).crop((106, 106, 406, 406))
        # RGB with an RGBA pen: colours with alpha blend into what is below (an RGBA image would overwrite its alpha instead)
        self.image = Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), mask.resize(size))
        self.draw = ImageDraw.Draw(self.image, "RGBA")

    # -- primitives ----------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _s(values) -> list[float]:
        return [v * SS for v in values]

    def rect(self, box, radius: float = 0, fill=None, outline=None, width: float = 1, corners=None) -> None:
        x0, y0, x1, y1 = box
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            return
        radius = min(radius, (x1 - x0) / 2, (y1 - y0) / 2)
        self.draw.rounded_rectangle(self._s(box), radius=radius * SS, fill=fill, outline=outline, width=max(1, round(width * SS)),
                                    corners=corners)

    def ellipse(self, box, fill=None, outline=None, width: float = 1) -> None:
        self.draw.ellipse(self._s(box), fill=fill, outline=outline, width=max(1, round(width * SS)))

    def circle(self, cx: float, cy: float, r: float, **kw) -> None:
        self.ellipse((cx - r, cy - r, cx + r, cy + r), **kw)

    def line(self, points, fill, width: float = 2) -> None:
        flat = [c * SS for point in points for c in point]
        self.draw.line(flat, fill=fill, width=max(1, round(width * SS)), joint="curve")
        r = width / 2                                        # round caps
        for x, y in (points[0], points[-1]):
            self.circle(x, y, r, fill=fill)

    def polygon(self, points, fill) -> None:
        self.draw.polygon([(x * SS, y * SS) for x, y in points], fill=fill)

    def arc(self, box, start: float, end: float, fill, width: float) -> None:
        self.draw.arc(self._s(box), start, end, fill=fill, width=max(1, round(width * SS)))

    def length(self, text: str, size: float, weight: str = "bold", spacing: float = 0) -> float:
        return self.draw.textlength(text, font=_font(size, weight)) / SS + spacing * max(0, len(text) - 1)

    def text(self, x: float, y: float, text: str, size: float, *, weight: str = "bold", fill=TEXT, anchor: str = "la",
             spacing: float = 0) -> float:
        """Draws text; returns its logical width. `spacing` adds letter spacing (then only l/m/r + the vertical anchor apply)."""
        font = _font(size, weight)
        if not spacing:
            self.draw.text((x * SS, y * SS), text, font=font, fill=fill, anchor=anchor)
            return self.length(text, size, weight)
        total = self.length(text, size, weight, spacing)
        cx = x - (total / 2 if anchor[0] == "m" else total if anchor[0] == "r" else 0)
        for ch in text:
            self.draw.text((cx * SS, y * SS), ch, font=font, fill=fill, anchor="l" + anchor[1])
            cx += self.draw.textlength(ch, font=font) / SS + spacing
        return total

    def panel(self, box, radius: float = 18) -> None:
        """A flat panel, one step lighter than the card."""
        self.rect(box, radius, fill=PANEL)

    def png(self) -> bytes:
        from PIL import Image
        out = self.image.resize((round(self.w * OUT), round(self.h * OUT)), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        out.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()


# ---------------------------------------------------------------------------------------------------------------------- icons
# Each is drawn inside a box of `s` around (cx, cy) in colour `c`; `hole` is the colour of cut-outs (the disc behind it).

def _padlock(pen: _Pen, cx, cy, s, c, hole) -> None:
    body_w, body_h, thick = s * 0.74, s * 0.5, s * 0.11
    body_top = cy - s / 2 + s * 0.44
    shackle = s * 0.48
    pen.arc((cx - shackle / 2, cy - s / 2, cx + shackle / 2, cy - s / 2 + shackle), 180, 360, c, thick)
    for x in (cx - shackle / 2 + thick / 2, cx + shackle / 2 - thick / 2):
        pen.rect((x - thick / 2, cy - s / 2 + shackle / 2 - 1, x + thick / 2, body_top + 2), fill=c)
    pen.rect((cx - body_w / 2, body_top, cx + body_w / 2, body_top + body_h), radius=s * 0.09, fill=c)
    r, hy = s * 0.065, body_top + body_h * 0.4
    pen.circle(cx, hy, r, fill=hole)
    pen.polygon([(cx - r * 0.5, hy), (cx + r * 0.5, hy), (cx + r * 0.8, hy + body_h * 0.34), (cx - r * 0.8, hy + body_h * 0.34)], hole)


def _star_points(cx, cy, r_out, r_in, n=5, turn=-90):
    pts = []
    for i in range(n * 2):
        r = r_out if i % 2 == 0 else r_in
        a = math.radians(turn + i * 180 / n)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _medal(pen: _Pen, cx, cy, s, c, hole) -> None:
    top, w = cy - s / 2, s * 0.17
    pen.polygon([(cx - s * 0.3, top), (cx - s * 0.3 + w, top), (cx + w * 0.6, cy), (cx - w * 0.4, cy)], _mix(c, hole, 0.35))
    pen.polygon([(cx + s * 0.3, top), (cx + s * 0.3 - w, top), (cx - w * 0.6, cy), (cx + w * 0.4, cy)], c)
    r, my = s * 0.3, cy + s * 0.18
    pen.circle(cx, my, r, fill=c)
    pen.circle(cx, my, r * 0.78, outline=hole, width=max(1.5, s * 0.03))
    pen.polygon(_star_points(cx, my, r * 0.5, r * 0.22), hole)


def _dumbbell(pen: _Pen, cx, cy, s, c, hole) -> None:
    pen.rect((cx - s * 0.3, cy - s * 0.05, cx + s * 0.3, cy + s * 0.05), radius=s * 0.03, fill=c)
    for side in (-1, 1):
        pen.rect((cx + side * s * 0.3 - s * 0.06, cy - s * 0.3, cx + side * s * 0.3 + s * 0.06, cy + s * 0.3), radius=s * 0.04, fill=c)
        x = cx + side * s * 0.42
        pen.rect((x - s * 0.05, cy - s * 0.2, x + s * 0.05, cy + s * 0.2), radius=s * 0.04, fill=c)


def _flame(pen: _Pen, cx, cy, s, c, hole) -> None:
    def drop(scale, dy):
        pts = []
        for i in range(64):
            t = 2 * math.pi * i / 64
            x = math.sin(t) * math.sin(t / 2) ** 1.4
            y = -math.cos(t)
            pts.append((cx + x * s * 0.42 * scale, cy + dy + y * s * 0.48 * scale))
        return pts
    pen.polygon(drop(1.0, 0), c)
    pen.polygon(drop(0.5, s * 0.22), hole)


def _checklist(pen: _Pen, cx, cy, s, c, hole) -> None:
    for i in range(3):
        y = cy - s * 0.32 + i * s * 0.32
        box = s * 0.2
        x0 = cx - s * 0.4
        pen.rect((x0, y - box / 2, x0 + box, y + box / 2), radius=s * 0.04, fill=c)
        pen.line([(x0 + box * 0.22, y), (x0 + box * 0.44, y + box * 0.22), (x0 + box * 0.8, y - box * 0.24)], hole, max(1.5, s * 0.035))
        pen.rect((cx - s * 0.1, y - s * 0.045, cx + s * 0.42, y + s * 0.045), radius=s * 0.045, fill=c)


def _renew(pen: _Pen, cx, cy, s, c, hole) -> None:
    r, w = s * 0.34, s * 0.1
    pen.arc((cx - r, cy - r, cx + r, cy + r), 200, 470, c, w)
    a = math.radians(110)
    tip = (cx + r * math.cos(a), cy + r * math.sin(a))
    pen.polygon([(tip[0] - s * 0.17, tip[1] - s * 0.02), (tip[0] + s * 0.08, tip[1] - s * 0.17), (tip[0] + s * 0.06, tip[1] + s * 0.12)], c)


def _coin(pen: _Pen, cx, cy, s, c, hole) -> None:
    pen.circle(cx, cy, s / 2, fill=GOLD_DEEP)
    pen.circle(cx, cy - s * 0.04, s * 0.46, fill=c)
    pen.circle(cx, cy - s * 0.04, s * 0.32, outline=_mix(c, GOLD_DEEP, 0.7), width=max(1, s * 0.06))
    pen.polygon(_star_points(cx, cy - s * 0.04, s * 0.18, s * 0.08), _mix(c, GOLD_DEEP, 0.7))


def _moon(pen: _Pen, cx, cy, s, c, hole) -> None:
    from PIL import Image, ImageDraw
    size = max(1, round(s * SS))
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    d.ellipse([size * 0.08, size * 0.08, size * 0.92, size * 0.92], fill=255)
    d.ellipse([size * 0.34, size * -0.06, size * 1.1, size * 0.7], fill=0)
    pen.image.paste(Image.new("RGB", (size, size), tuple(c[:3])), (round((cx - s / 2) * SS), round((cy - s / 2) * SS)), mask)


def _calendar(pen: _Pen, cx, cy, s, c, hole) -> None:
    x0, y0, x1, y1 = cx - s * 0.4, cy - s * 0.32, cx + s * 0.4, cy + s * 0.4
    pen.rect((x0, y0, x1, y1), radius=s * 0.1, fill=c)
    pen.rect((x0 + s * 0.08, y0 + s * 0.22, x1 - s * 0.08, y1 - s * 0.08), radius=s * 0.05, fill=hole)
    for i in range(3):
        for j in range(2):
            x, y = x0 + s * 0.2 + i * s * 0.2, y0 + s * 0.38 + j * s * 0.18
            pen.rect((x - s * 0.05, y - s * 0.05, x + s * 0.05, y + s * 0.05), radius=s * 0.02, fill=c)
    for x in (cx - s * 0.2, cx + s * 0.2):
        pen.rect((x - s * 0.04, cy - s * 0.44, x + s * 0.04, y0 + s * 0.1), radius=s * 0.04, fill=c)


def _trend(pen: _Pen, cx, cy, s, c, hole) -> None:
    pts = [(cx - s * 0.42, cy + s * 0.26), (cx - s * 0.12, cy - s * 0.02), (cx + s * 0.06, cy + s * 0.14), (cx + s * 0.38, cy - s * 0.22)]
    pen.line(pts, c, max(2, s * 0.1))
    tip = pts[-1]
    pen.polygon([(tip[0] + s * 0.08, tip[1] - s * 0.08), (tip[0] - s * 0.2, tip[1] - s * 0.06), (tip[0] + s * 0.06, tip[1] + s * 0.2)], c)


def _check(pen: _Pen, cx, cy, s, c, hole=None) -> None:
    pen.line([(cx - s * 0.32, cy + s * 0.02), (cx - s * 0.08, cy + s * 0.26), (cx + s * 0.34, cy - s * 0.24)], c, max(2, s * 0.14))


def _cross(pen: _Pen, cx, cy, s, c, hole=None) -> None:
    d = s * 0.26
    pen.line([(cx - d, cy - d), (cx + d, cy + d)], c, max(2, s * 0.14))
    pen.line([(cx - d, cy + d), (cx + d, cy - d)], c, max(2, s * 0.14))


def _sun(pen: _Pen, cx, cy, s, c, hole=None) -> None:
    pen.circle(cx, cy, s * 0.17, fill=c)
    for i in range(8):
        a = math.radians(i * 45)
        pen.line([(cx + math.cos(a) * s * 0.28, cy + math.sin(a) * s * 0.28), (cx + math.cos(a) * s * 0.4, cy + math.sin(a) * s * 0.4)],
                 c, max(1.5, s * 0.07))


def _heart(cx, cy, s, n=72) -> list:
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        x = 16 * math.sin(t) ** 3
        y = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
        pts.append((cx + x * s / 34, cy + y * s / 34))
    return pts


def _heart_key(pen: _Pen, cx, cy, s, c, hole) -> None:
    """The key of the avatar: a ring, an open heart, a shaft with two teeth. `s` is its height, (cx, cy) its middle."""
    top = cy - s / 2
    pen.circle(cx, top + s * 0.06, s * 0.06, fill=c)
    pen.circle(cx, top + s * 0.06, s * 0.032, fill=hole)
    w = s * 0.1
    pen.rect((cx - w / 2, top + s * 0.4, cx + w / 2, top + s), radius=w / 2, fill=c)
    for y in (0.77, 0.88):
        pen.rect((cx, top + s * y, cx + s * 0.125, top + s * (y + 0.06)), fill=c)
    heart = top + s * 0.29
    pen.polygon(_heart(cx, heart, s * 0.5), c)
    pen.polygon(_heart(cx, heart - s * 0.005, s * 0.355), hole)


ICONS = {"obedience_task": _padlock, "temptation": _flame, "task_board": _checklist, "recovery_task": _renew, "training": _dumbbell,
         "milestone": _medal}


def _chain(pen: _Pen, x0, y0, x1, y1, link: float = 11) -> None:
    """A fine gold chain from (x0, y0) to (x1, y1): links in turn seen from the front and from the side."""
    length = math.hypot(x1 - x0, y1 - y0)
    n = max(1, round(length / (link * 0.72)))
    dx, dy = (x1 - x0) / length, (y1 - y0) / length
    for i in range(n):
        t = (i + 0.5) / n
        cx, cy, half = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, link * 0.46
        a, b = (cx - dx * half, cy - dy * half), (cx + dx * half, cy + dy * half)
        if i % 2:
            pen.line([a, b], GOLD_DEEP, 2.2)
        else:
            pen.line([a, b], GOLD, 5)
            pen.line([(cx - dx * half * 0.55, cy - dy * half * 0.55), (cx + dx * half * 0.55, cy + dy * half * 0.55)], BG_BOTTOM, 1.5)


def _pendant(pen: _Pen, cx, cy, r, accent, icon) -> None:
    """The kind's icon as a medallion on the chain."""
    ring = cy - r - 9
    _chain(pen, cx - 46, -6, cx - 4, ring - 7)
    _chain(pen, cx + 46, -6, cx + 4, ring - 7)
    pen.circle(cx, ring, 9, outline=GOLD, width=4)
    pen.circle(cx, cy, r, fill=GOLD)
    pen.circle(cx, cy, r - 4, fill=_mix(accent, BG_BOTTOM, 0.78))
    icon(pen, cx, cy, r * 1.05, _mix(accent, (255, 255, 255), 0.3), _mix(accent, BG_BOTTOM, 0.78))


def _key_on_chain(pen: _Pen, cx, y0, height, spread: float = 40) -> None:
    ring = y0 + height * 0.06
    _chain(pen, cx - spread, -6, cx - 3, ring - 3)
    _chain(pen, cx + spread, -6, cx + 3, ring - 3)
    _heart_key(pen, cx, y0 + height / 2, height, GOLD, BG_BOTTOM)


def _wrap(pen: _Pen, text: str, size: float, width: float, max_lines: int, weight: str = "bold") -> list[str]:
    words, lines, line = text.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if pen.length(trial, size, weight) <= width:
            line = trial
            continue
        if line:
            lines.append(line)
        line = word
        if len(lines) == max_lines:
            break
    if line and len(lines) < max_lines:
        lines.append(line)
    if lines and " ".join(lines) != " ".join(words):
        while lines[-1] and pen.length(lines[-1] + "...", size, weight) > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip() + "..."
    return lines


def _fit(pen: _Pen, text: str, width: float, sizes=((44, 2), (38, 3), (32, 3)), weight: str = "bold") -> tuple[float, list[str]]:
    """The largest size at which the text fits whole; else the smallest, cut with '...'."""
    for size, lines in sizes:
        wrapped = _wrap(pen, text, size, width, lines, weight)
        if " ".join(wrapped) == " ".join(text.split()):
            return size, wrapped
    size, lines = sizes[-1]
    return size, _wrap(pen, text, size, width, lines, weight)


def _chip(pen: _Pen, x, y, text: str, *, color=GOLD, icon=_coin) -> None:
    w = pen.length(text, 20, "semibold")
    pen.rect((x, y, x + w + 66, y + 42), radius=21, fill=tuple(color) + (34,), outline=tuple(color) + (90,), width=1)
    icon(pen, x + 23, y + 21, 24, color, BG_BOTTOM)
    pen.text(x + 44, y + 21, text, 20, weight="semibold", fill=_mix(color, (255, 255, 255), 0.35), anchor="lm")


# ---------------------------------------------------------------------------------------------------------------------- task card

def _clock(pen: _Pen, cx, cy, s, c, hole) -> None:
    pen.circle(cx, cy, s * 0.42, outline=c, width=s * 0.1)
    pen.line([(cx, cy - s * 0.2), (cx, cy), (cx + s * 0.15, cy + s * 0.08)], c, s * 0.09)


def _chips(pen: _Pen, card: dict, y: float) -> None:
    x = 44
    for key, icon, color in (("time", _clock, MUTED), ("note", _coin, GOLD)):
        text = str(card.get(key) or "")[:60]
        if text:
            icon(pen, x + 12, y, 24, color, BG_BOTTOM)
            x += 34 + pen.text(x + 34, y, text, 20, weight="semibold", fill=TEXT, anchor="lm") + 30


def _task(card: dict) -> bytes:
    width, height = 900, 300
    pen = _Pen(width, height)
    accent = _rgb(card.get("color"))
    pen.text(44, 46, str(card.get("label") or "Task")[:40].capitalize(), 20, weight="semibold", fill=_mix(accent, (255, 255, 255), 0.3), anchor="lm")
    size, lines = _fit(pen, str(card.get("headline") or ""), 610)
    y = 74
    for line in lines:
        pen.text(44, y, line, size, fill=TEXT)
        y += size * 1.22
    _chips(pen, card, height - 42)
    _pendant(pen, 768, 172, 78, accent, ICONS.get(str(card.get("kind") or ""), _padlock))
    return pen.png()


# ---------------------------------------------------------------------------------------------------------------------- lines card

PAPER, RULE, MARGIN, INK = (246, 240, 226), (188, 204, 222), (222, 128, 134), (38, 44, 92)


def _lines(card: dict) -> bytes:
    """D276: the sentence as it will look on the sheet, and how many times."""
    width, height = 900, 300
    pen = _Pen(width, height)
    times = max(1, int(card.get("times") or 1))
    pen.text(44, 46, "Lines", 20, weight="semibold", fill=_mix(GOLD, (255, 255, 255), 0.3), anchor="lm")
    number = f"{times}\u00d7"
    pen.text(40, 78, number, 92, weight="black", fill=TEXT)
    pen.text(44, 214, "by hand, on paper", 20, weight="semibold", fill=MUTED)
    x0, x1, top, step = 330, 868, 26, 36
    pen.rect((x0, top, x1, height + 20), radius=8, fill=PAPER)
    rows = [top + 48 + step * i for i in range(7)]
    for y in rows:
        pen.rect((x0, y, x1, y + 1.4), fill=RULE)
    pen.rect((x0 + 46, top, x0 + 47.6, height), fill=MARGIN)
    size, room = 20, x1 - x0 - 46 - 32
    sentence = _wrap(pen, str(card.get("sentence") or ""), size, room, 3, "hand")
    row, count = 0, 0
    while row + len(sentence) <= len(rows) and count < times:
        fade = 0.0 if count == 0 else min(0.86, 0.45 + 0.2 * count)          # the first one is written, the rest is still to come
        for i, line in enumerate(sentence):
            if i == 0:
                pen.text(x0 + 36, rows[row] - 9, str(count + 1), 14, weight="semibold", fill=_mix(INK, PAPER, max(fade, 0.35)), anchor="rm")
            pen.text(x0 + 60, rows[row] - 7, line, size, weight="hand", fill=_mix(INK, PAPER, fade), anchor="ls")
            row += 1
        count += 1
    return pen.png()


# ---------------------------------------------------------------------------------------------------------------------- milestone card

def _milestone(card: dict) -> bytes:
    """D116 (owner, 2026-12-05): the number, what it counts, one line."""
    width, height = 900, 300
    pen = _Pen(width, height)
    number = str(card.get("number") or "")[:5]
    size = 132
    while size > 80 and pen.length(number, size, "black") > 300:
        size -= 6
    pen.text(44, 46, "Milestone", 20, weight="semibold", fill=GOLD, anchor="lm")
    w = pen.text(42, 58, number, size, weight="black", fill=GOLD)
    x = 44 + w + 30
    text_w = 670 - x
    pen.text(x, 100, str(card.get("unit") or "")[:24], 30, fill=TEXT)
    y = 146
    for line in _wrap(pen, str(card.get("line") or ""), 22, text_w, 3, "regular"):
        pen.text(x, y, line, 22, weight="regular", fill=MUTED)
        y += 30
    _key_on_chain(pen, 778, 78, 196)
    return pen.png()


# ---------------------------------------------------------------------------------------------------------------------- week card

DAY_ICONS = {"clean": (_check, BG_BOTTOM), "missed": (_cross, TEXT), "vacation": (_sun, BG_BOTTOM)}
TILE_H, PANEL_GAP = 132, 22
PANEL_H = {"training": 290, "lifts": 262, "sleep": 290}


def _meter_color(frac: float):
    return GOOD if frac >= 0.999 else (WARN if frac >= 0.5 else BAD)


def _legend(pen: _Pen, right: float, y: float, items) -> None:
    x = right
    for label, color in reversed(items):
        x -= pen.length(label, 15, "semibold")
        pen.text(x, y, label, 15, weight="semibold", fill=MUTED, anchor="lm")
        x -= 22
        pen.rect((x, y - 7, x + 14, y + 7), radius=4, fill=color)
        x -= 20


def _panel_head(pen: _Pen, box, title: str, icon, legend=()) -> None:
    x0, y0, x1, _ = box
    pen.panel(box)
    icon(pen, x0 + 34, y0 + 34, 24, GOLD, PANEL)
    pen.text(x0 + 60, y0 + 33, title, 20, fill=TEXT, anchor="lm")
    if legend:
        _legend(pen, x1 - 22, y0 + 32, legend)


def _week(card: dict) -> bytes:
    days = list(card.get("days") or [])[:7]
    tiles = list(card.get("tiles") or [])[:5]
    panels = [(key, fn) for key, fn in (("training", _training_panel), ("lifts", _lifts_panel), ("sleep", _sleep_panel)) if card.get(key)]
    width = 900
    top = 274 + (TILE_H + PANEL_GAP if tiles else 0)
    height = top + sum(PANEL_H[k] + PANEL_GAP for k, _fn in panels) + 18
    pen = _Pen(width, height)
    _key_on_chain(pen, width - 72, 14, 84, spread=20)
    pen.text(34, 42, str(card.get("title") or "Your week")[:60], 32, fill=TEXT, anchor="lm")
    counts = {}
    for day in days:
        counts[day.get("state")] = counts.get(day.get("state"), 0) + 1
    summary = "  \u00b7  ".join(f"{n} {STATE_WORDS[s]}" for s, n in counts.items() if s in STATE_WORDS)
    if summary:
        pen.text(34, 78, summary, 17, weight="semibold", fill=MUTED, anchor="lm")

    pen.panel((30, 110, width - 30, 256))
    step = (width - 100) / 7
    for i, day in enumerate(days):
        cx, cy, r = 50 + step * i + step / 2, 166, 27
        state = day.get("state")
        color = STATE_COLORS.get(state)
        if color is None:
            pen.circle(cx, cy, r, outline=TRACK, width=3)
        else:
            pen.circle(cx, cy, r, fill=color)
            icon, ink = DAY_ICONS.get(state, (None, None))
            if icon:
                icon(pen, cx, cy, r * 1.1, ink)
        pen.text(cx, cy + r + 22, str(day.get("label") or "")[:3], 16, weight="semibold", fill=MUTED, anchor="mm")

    if tiles:
        gap = 16
        tile_w = (width - 60 - gap * (len(tiles) - 1)) / len(tiles)
        y0 = 274
        for i, tile in enumerate(tiles):
            x = 30 + i * (tile_w + gap)
            pen.panel((x, y0, x + tile_w, y0 + TILE_H), radius=16)
            pen.text(x + 18, y0 + 26, str(tile.get("label") or "")[:16], 16, weight="semibold", fill=MUTED, anchor="lm")
            done, total = tile.get("done"), tile.get("total")
            value = str(tile.get("value") if tile.get("value") is not None else f"{done}/{total}")[:10]
            value_w = pen.text(x + 18, y0 + 70, value, 36, fill=TEXT, anchor="lm")
            if isinstance(done, (int, float)) and isinstance(total, (int, float)) and total > 0:
                frac = max(0.0, min(1.0, done / total))
                bar_y = y0 + TILE_H - 26
                pen.rect((x + 18, bar_y, x + tile_w - 18, bar_y + 8), radius=4, fill=TRACK)
                if frac > 0:
                    pen.rect((x + 18, bar_y, x + 18 + max(8, (tile_w - 36) * frac), bar_y + 8), radius=4, fill=_meter_color(frac))
                pct = f"{round(frac * 100)}%"
                if 18 + value_w + 10 + pen.length(pct, 15, "semibold") <= tile_w - 18:      # only where it fits beside the value
                    pen.text(x + tile_w - 18, y0 + 74, pct, 15, weight="semibold", fill=FAINT, anchor="rm")
            elif tile.get("label") == "Tokens":
                _coin(pen, x + tile_w - 38, y0 + 72, 34, GOLD, BG_BOTTOM)

    y = top
    for key, panel in panels:
        try:
            panel(pen, list(card[key]), (30, y, width - 30, y + PANEL_H[key]))
        except Exception:
            logger.exception("A %s panel of the weekly card could not be drawn; the rest stays.", key)
        y += PANEL_H[key] + PANEL_GAP
    return pen.png()


# ---------------------------------------------------------------------------------------------------------------------- D115 panels
# Owner, 2026-12-05 ("Both"): training and sleep under the week. Only what the review's text says too; never Trust, tokens or the release.

def _grid(pen: _Pen, left, right, floor, room, ticks, top_value, label=lambda v: f"{v:g}") -> None:
    for v in ticks:
        y = floor - room * v / top_value
        pen.line([(left, y), (right, y)], (255, 255, 255, 22 if v else 46), 1)
        pen.text(left - 10, y, label(v), 13, weight="semibold", fill=FAINT, anchor="rm")


def _column(pen: _Pen, cx, half, parts, floor, unit) -> float:
    """Stacked parts from the floor up, a 2-pixel gap between them, the top one rounded. Returns the top's y."""
    drawn = [(n, color) for n, color in parts if n > 0]
    y = floor
    for j, (n, color) in enumerate(drawn):
        h = n * unit
        top_part = j == len(drawn) - 1
        bottom = y - (2 if j else 0)
        pen.rect((cx - half, y - h, cx + half, bottom), radius=5 if top_part else 0, fill=color,
                 corners=(True, True, False, False) if top_part else None)
        y -= h
    return y


def _training_panel(pen: _Pen, weeks: list, box) -> None:
    x0, y0, x1, y1 = box
    weeks = weeks[-8:]
    _panel_head(pen, box, f"Training, last {len(weeks)} weeks", _dumbbell, (("Done", GOOD), ("Moved", EXCUSED), ("Missed", BAD)))
    totals = [int(w.get("done") or 0) + int(w.get("excused") or 0) + int(w.get("missed") or 0) for w in weeks]
    most = max([3] + totals)
    left, right, floor, room = x0 + 56, x1 - 24, y1 - 46, y1 - 46 - (y0 + 92)
    _grid(pen, left, right, floor, room, range(0, most + 1), most, label=lambda v: str(v))
    step = (right - left) / max(1, len(weeks))
    for i, (w, total) in enumerate(zip(weeks, totals)):
        cx, half = left + step * i + step / 2, min(17, step * 0.22)
        done = int(w.get("done") or 0)
        parts = [(done, GOOD), (int(w.get("excused") or 0), EXCUSED), (int(w.get("missed") or 0), BAD)]
        top = _column(pen, cx, half, parts, floor, room / most)
        last = i == len(weeks) - 1
        pen.text(cx, top - 14, f"{done}/{total}" if total else "\u2013", 16, fill=TEXT if total else FAINT, anchor="mm")
        pen.text(cx, floor + 22, str(w.get("label") or "")[:7], 14, weight="bold" if last else "semibold", fill=TEXT if last else MUTED,
                 anchor="mm")


def _lifts_panel(pen: _Pen, lifts: list, box) -> None:
    x0, y0, x1, y1 = box
    _panel_head(pen, box, "Top weights", _trend)
    lifts = [lift for lift in lifts if len(lift.get("points") or []) >= 2][:3]
    gap = 16
    box_w = (x1 - x0 - 40 - gap * (max(1, len(lifts)) - 1)) / max(1, len(lifts))
    for i, lift in enumerate(lifts):
        bx0, by0 = x0 + 20 + i * (box_w + gap), y0 + 64
        bx1, by1 = bx0 + box_w, y1 - 18
        pen.rect((bx0, by0, bx1, by1), radius=14, fill=(255, 255, 255, 10))
        points = [(str(d), float(kg)) for d, kg in lift["points"]]
        pen.text(bx0 + 16, by0 + 22, str(lift.get("name") or "").replace("_", " ").capitalize()[:18], 15, weight="semibold", fill=MUTED, anchor="lm")
        first, last = points[0][1], points[-1][1]
        pen.text(bx0 + 16, by0 + 54, f"{first:g} \u2192 {last:g} kg", 22, fill=TEXT, anchor="lm")
        delta = last - first
        if delta:
            sign = "+" if delta > 0 else "\u2212"
            text = f"{sign}{abs(delta):g}"
            color = GOOD if delta > 0 else BAD
            tw = pen.length(text, 14, "bold")
            pen.rect((bx1 - 16 - tw - 18, by0 + 12, bx1 - 16, by0 + 34), radius=11, fill=tuple(color) + (40,))
            pen.text(bx1 - 16 - 9 - tw, by0 + 23, text, 14, fill=_mix(color, (255, 255, 255), 0.3), anchor="lm")
        lo, hi = min(kg for _d, kg in points), max(kg for _d, kg in points)
        span = (hi - lo) or 1.0
        left, right, bottom, height = bx0 + 20, bx1 - 20, by1 - 34, by1 - 34 - (by0 + 84)
        xy = [(left + (right - left) * j / (len(points) - 1), bottom - height * (kg - lo) / span) for j, (_d, kg) in enumerate(points)]
        pen.polygon(xy + [(right, bottom), (left, bottom)], GOLD + (26,))
        pen.line([(left, bottom), (right, bottom)], (255, 255, 255, 30), 1)
        pen.line(xy, GOLD, 3)
        for j, (px, py) in enumerate(xy):
            end = j in (0, len(xy) - 1)
            pen.circle(px, py, 7 if end else 5.5, fill=PANEL)
            pen.circle(px, py, 5 if end else 3.5, fill=GOLD)
        pen.text(left, bottom + 16, points[0][0][:7], 12, weight="semibold", fill=FAINT, anchor="lm")
        pen.text(right, bottom + 16, points[-1][0][:7], 12, weight="semibold", fill=FAINT, anchor="rm")


def _sleep_panel(pen: _Pen, nights: list, box) -> None:
    x0, y0, x1, y1 = box
    _panel_head(pen, box, "Sleep score", _moon, (("85+", GOOD), ("70+", WARN), ("Under 70", BAD)))
    nights = nights[:7]
    left, right, floor, room = x0 + 56, x1 - 24, y1 - 50, y1 - 50 - (y0 + 92)
    _grid(pen, left, right, floor, room, (0, 70, 85), 100)
    step = (right - left) / max(1, len(nights))
    for i, n in enumerate(nights):
        cx, half, score = left + step * i + step / 2, min(17, step * 0.22), n.get("score")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            color = GOOD if score >= 85 else WARN if score >= 70 else BAD
            h = room * max(0.0, min(100.0, float(score))) / 100
            pen.rect((cx - half, floor - h, cx + half, floor), radius=5, fill=color, corners=(True, True, False, False))
            pen.text(cx, floor - h - 14, f"{score:g}", 16, fill=TEXT, anchor="mm")
        else:
            pen.text(cx, floor - 14, "\u2013", 16, fill=FAINT, anchor="mm")
        pen.text(cx, floor + 18, str(n.get("label") or "")[:3], 14, weight="semibold", fill=MUTED, anchor="mm")
        hours = n.get("hours")
        if isinstance(hours, (int, float)) and not isinstance(hours, bool):
            pen.text(cx, floor + 36, f"{hours:.1f} h", 13, weight="semibold", fill=FAINT, anchor="mm")


_RENDERERS = {"task": _task, "lines": _lines, "week": _week, "milestone": _milestone}


def render(card: dict | None) -> bytes | None:
    if not isinstance(card, dict) or card.get("type") not in _RENDERERS:
        return None
    try:
        return _RENDERERS[card["type"]](card)
    except Exception:
        logger.exception("A %s card could not be drawn; the message goes without it.", card.get("type"))
        return None
