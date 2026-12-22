"""The "commercial" ad look: product on a lit podium in its own colour mood, with a headline,
three selling points and an order button. Works with no AI at all (free), and the same text block
is laid over an AI-generated commercial scene when the user picks "AI image".
"""
from __future__ import annotations

import colorsys
import math
import random
import re
import zlib
from dataclasses import dataclass, replace as dc_replace
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageFilter

from .models import ProductData

if TYPE_CHECKING:  # pragma: no cover
    from .media_studio import AdComposer

# words in the product's "appearance" -> the colour of the powder/liquid
APPEARANCE_COLOURS: list[tuple[str, tuple[int, int, int]]] = [
    ("dark red", (150, 30, 40)), ("red", (211, 47, 47)), ("orange", (245, 124, 0)),
    ("amber", (255, 160, 0)), ("golden", (230, 170, 30)), ("gold", (230, 170, 30)),
    ("yellow", (251, 192, 45)), ("green", (56, 142, 60)), ("blue", (30, 136, 229)),
    ("violet", (123, 31, 162)), ("purple", (123, 31, 162)), ("pink", (236, 64, 122)),
    ("brown", (121, 85, 72)), ("tan", (190, 150, 100)), ("beige", (225, 205, 170)),
    ("cream", (240, 228, 200)), ("off-white", (245, 240, 228)), ("black", (45, 45, 48)),
    ("grey", (150, 150, 155)), ("gray", (150, 150, 155)),
]
WHITE_WORDS = ("white", "colourless", "colorless", "clear", "transparent")


def mix(a: tuple, b: tuple, t: float) -> tuple[int, int, int]:
    """Blend colour a towards b by t (0..1)."""
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def appearance_rgb(p: ProductData) -> tuple[int, int, int] | None:
    """The product's own colour from its appearance text, or None for white/colourless products."""
    text = (p.appearance or "").lower()
    best: tuple[int, tuple[int, int, int]] | None = None
    for word, rgb in APPEARANCE_COLOURS:
        m = re.search(rf"\b{re.escape(word)}", text)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), rgb)
    return best[1] if best else None


def powder_rgb(p: ProductData) -> tuple[int, int, int]:
    return appearance_rgb(p) or (250, 250, 250)


def is_liquid(p: ProductData) -> bool:
    text = f"{p.appearance} {' '.join(p.standard_packaging)}".lower()
    return any(w in text for w in ("liquid", "oil", "solution", "syrup", "gel")) and "powder" not in text


def dominant_colour(img: Image.Image | None) -> tuple[int, int, int] | None:
    """The most common clearly coloured hue in a cut-out (labels, product colour), if any."""
    if img is None:
        return None
    small = img.convert("RGBA").copy()
    small.thumbnail((72, 72))
    buckets: dict[int, list[tuple[int, int, int]]] = {}
    px = small.load()
    pixels = (px[x, y] for y in range(small.height) for x in range(small.width))
    for r, g, b, a in pixels:
        if a < 200:
            continue
        h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        if s < 0.42 or v < 0.3:
            continue
        buckets.setdefault(int(h * 12) % 12, []).append((r, g, b))
    if not buckets:
        return None
    best = max(buckets.values(), key=len)
    if len(best) < 12:
        return None
    n = len(best)
    return tuple(sum(c[i] for c in best) // n for i in range(3))


def parse_hex(value: str) -> tuple[int, int, int] | None:
    v = (value or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", v):
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))
    return None


# Fresh colours per category, used when a product is white/grey (so ads are never dull grey).
CATEGORY_PALETTES: dict[str, list[tuple[int, int, int]]] = {
    "Food Chemical": [(0, 150, 136), (67, 160, 71), (245, 124, 0), (229, 57, 53), (0, 131, 143)],
    "Cosmetic Chemical": [(216, 27, 96), (142, 36, 170), (0, 137, 123), (255, 112, 67), (92, 107, 192)],
    "Pharmaceutical": [(30, 136, 229), (0, 151, 167), (57, 73, 171), (0, 137, 123)],
    "Agricultural Chemical": [(67, 160, 71), (124, 179, 66), (249, 168, 37), (0, 121, 107)],
    "Industrial Chemical": [(21, 101, 192), (239, 108, 0), (0, 121, 107), (198, 40, 40)],
}
DEFAULT_PALETTE = [(30, 136, 229), (0, 150, 136), (142, 36, 170), (245, 124, 0), (216, 27, 96)]


def product_seed(p: ProductData) -> int:
    """A stable number per product, so the same product always gets the same look."""
    return zlib.crc32(re.sub(r"\W+", "", p.product_name.lower()).encode("utf-8"))


def category_colour(p: ProductData) -> tuple[int, int, int]:
    pal = CATEGORY_PALETTES.get(p.category, DEFAULT_PALETTE)
    return pal[product_seed(p) % len(pal)]


def _saturation(rgb: tuple) -> float:
    return colorsys.rgb_to_hsv(*(c / 255 for c in rgb[:3]))[1]


def mood_colour(p: ProductData, cutout: Image.Image | None, fallback: tuple) -> tuple[int, int, int]:
    """The colour the whole ad is built around: AI's pick, then the product's own colour, then the photo,
    then a fresh colour for its category. Greys, whites and blacks are skipped (they make a dull ad)."""
    for rgb in (parse_hex(p.ad_color), appearance_rgb(p), dominant_colour(cutout)):
        if rgb and _saturation(rgb) >= 0.25 and 40 < max(rgb) and min(rgb) < 235:
            break
    else:
        rgb = category_colour(p)
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    # keep it rich enough to carry a dark background with white text
    s = max(s, 0.55)
    v = min(max(v, 0.55), 0.92)
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h, s, v))


def default_headline(p: ProductData) -> str:
    if p.ad_headline:
        return p.ad_headline
    grades = [g for g in p.grades_available if g]
    if grades:
        return f"Premium {grades[0]}"
    return {"Food Chemical": "Pure Food Ingredient", "Cosmetic Chemical": "Pure Cosmetic Ingredient",
            "Pharmaceutical": "Pharma Quality Supply", "Agricultural Chemical": "Grow More, Spend Less",
            "Industrial Chemical": "Industrial Strength Quality"}.get(p.category, "Quality You Can Trust")


def default_benefits(p: ProductData) -> list[str]:
    out = [b for b in p.ad_benefits if b][:3]
    extra = []
    if p.grades_available:
        extra.append(" / ".join(p.grades_available[:2]))
    if p.common_origins:
        extra.append(f"Imported from {p.common_origins[0]}")
    extra += ["Bulk stock ready", "COA & MSDS on request"]
    for e in extra:
        if len(out) >= 3:
            break
        if e.lower() not in (o.lower() for o in out):
            out.append(e)
    return out[:3]


# ------------------------------------------------------------------ drawing pieces
def radial(size: tuple[int, int], centre: tuple[float, float], radius: float, inner: tuple, outer: tuple,
           power: float = 1.0) -> Image.Image:
    """RGB image: inner colour at centre fading to outer colour at radius (pixels)."""
    W, H = size
    r = max(2, int(radius))
    mask = Image.radial_gradient("L").resize((2 * r, 2 * r), Image.Resampling.BILINEAR)
    if power != 1.0:
        mask = mask.point(lambda v: int(255 * (v / 255) ** power))
    full = Image.new("L", size, 255)
    full.paste(mask, (int(centre[0] - r), int(centre[1] - r)))
    return Image.composite(Image.new("RGB", size, outer[:3]), Image.new("RGB", size, inner[:3]), full)


def hsv_tone(rgb: tuple, s: float | None = None, v: float = 0.5, hue_shift: float = 0.0) -> tuple[int, int, int]:
    h, s0, _ = colorsys.rgb_to_hsv(*(x / 255 for x in rgb[:3]))
    if s0 < 0.08:  # greys stay grey
        s = s0
    return tuple(int(x * 255) for x in colorsys.hsv_to_rgb((h + hue_shift) % 1.0, s0 if s is None else s, v))


def deep_tone(mood: tuple) -> tuple[int, int, int]:
    """A rich dark version of the mood colour (warm colours lean red instead of going brown)."""
    h = colorsys.rgb_to_hsv(*(x / 255 for x in mood[:3]))[0]
    warm = h < 0.17 or h > 0.92
    return hsv_tone(mood, 0.95, 0.44 if warm else 0.32, -0.03 if warm else 0.0)


def lit_tone(mood: tuple) -> tuple[int, int, int]:
    return hsv_tone(mood, 0.5, 1.0)


def commercial_background(size: tuple[int, int], mood: tuple, focus: tuple[float, float],
                          seed: int = 3) -> Image.Image:
    """Deep colour-mood backdrop with a spotlight behind the product, light rays and bokeh."""
    W, H = size
    deep = deep_tone(mood)
    lit = lit_tone(mood)
    fx, fy = focus
    bg = radial(size, (W * fx, H * fy), max(W, H) * 0.78, lit, deep, power=0.85).convert("RGBA")
    # a soft second glow so the corners are not flat
    glow2 = radial(size, (W * 0.12, H * 0.08), max(W, H) * 0.6, mix(mood, deep, 0.45), deep).convert("RGBA")
    glow2.putalpha(110)
    bg = Image.alpha_composite(bg, glow2)
    rnd = random.Random(seed)
    # light rays falling from above the product
    rays = Image.new("RGBA", size, (0, 0, 0, 0))
    rd = ImageDraw.Draw(rays)
    top = (W * fx, -H * 0.15)
    for k in range(7):
        ang = math.radians(70 + k * 6.5 + rnd.uniform(-2, 2))
        spread = math.radians(rnd.uniform(1.2, 2.6))
        L = H * 1.5
        p1 = (top[0] + L * math.cos(ang - spread), top[1] + L * math.sin(ang - spread))
        p2 = (top[0] + L * math.cos(ang + spread), top[1] + L * math.sin(ang + spread))
        rd.polygon([top, p1, p2], fill=(255, 255, 255, rnd.randint(10, 26)))
    rays = rays.filter(ImageFilter.GaussianBlur(max(6, W // 70)))
    fade = Image.linear_gradient("L").resize(size).point(lambda v: 255 - v)  # strong at top
    rays.putalpha(Image.composite(rays.getchannel("A"), Image.new("L", size, 0), fade))
    bg = Image.alpha_composite(bg, rays)
    # bokeh circles
    bokeh = Image.new("RGBA", size, (0, 0, 0, 0))
    bd = ImageDraw.Draw(bokeh)
    for _ in range(22):
        r = rnd.uniform(0.008, 0.045) * W
        x = rnd.uniform(0.35, 1.0) * W if rnd.random() < 0.75 else rnd.uniform(0, 0.35) * W
        y = rnd.uniform(0.0, 0.75) * H
        col = mix(mood, (255, 255, 255), rnd.uniform(0.4, 0.9))
        bd.ellipse((x - r, y - r, x + r, y + r), fill=col + (rnd.randint(25, 70),))
    bg = Image.alpha_composite(bg, bokeh.filter(ImageFilter.GaussianBlur(max(2, W // 300))))
    # gentle vignette
    vmask = Image.radial_gradient("L").resize(size).point(lambda v: int(max(0, v - 150) * 1.1))
    shadow = Image.new("RGBA", size, (0, 0, 0, 255))
    shadow.putalpha(vmask)
    return Image.alpha_composite(bg, shadow)


def draw_podium(width: int, colour: tuple) -> tuple[Image.Image, int]:
    """A two-tier round display podium. Returns (image, y of the top surface centre)."""
    w = width
    eh = int(w * 0.2)               # ellipse height of the top
    t1 = int(w * 0.13)              # top tier height
    t2 = int(w * 0.09)              # bottom tier height
    w2 = int(w * 1.16)              # bottom tier width
    H = eh + t1 + t2 + int(eh * 1.3)
    img = Image.new("RGBA", (w2, H), (0, 0, 0, 0))
    base = tuple(colour[:3])
    light = mix(base, (255, 255, 255), 0.6)
    dark = mix(base, (0, 0, 0), 0.12)

    def cylinder(cx: int, top_y: int, cw: int, ch: int, ceh: int, side_col, top_col):
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        l, r = cx - cw // 2, cx + cw // 2
        d.rectangle((l, top_y + ceh // 2, r, top_y + ceh // 2 + ch), fill=side_col + (255,))
        d.ellipse((l, top_y + ch, r, top_y + ch + ceh), fill=side_col + (255,))
        # horizontal shading across the side (dark edges, bright centre-left)
        grad = Image.new("L", (cw, 1))
        for x in range(cw):
            f = x / max(1, cw - 1)
            v = 0.72 + 0.5 * math.exp(-((f - 0.38) ** 2) / 0.06)
            grad.putpixel((x, 0), max(0, min(255, int(v * 160))))
        g = grad.resize((cw, ch + ceh))
        shade_l = Image.new("L", img.size, 160)
        shade_l.paste(g, (l, top_y + ceh // 2))
        from PIL import ImageChops
        rgb = layer.convert("RGB")
        lit_rgb = ImageChops.multiply(rgb, Image.merge("RGB", [shade_l.point(lambda v: min(255, int(v * 1.6)))] * 3))
        out = Image.merge("RGBA", (*lit_rgb.split(), layer.getchannel("A")))
        img.alpha_composite(out)
        d = ImageDraw.Draw(img)
        d.ellipse((l, top_y, r, top_y + ceh), fill=top_col + (255,))
        # rim highlight on the top edge
        d.arc((l + 1, top_y + 1, r - 1, top_y + ceh - 1), 160, 380, fill=(255, 255, 255, 170),
              width=max(2, cw // 260))

    cx = w2 // 2
    cylinder(cx, eh // 2 + t1, w2, t2, int(eh * 1.12), dark, mix(base, (255, 255, 255), 0.25))
    cylinder(cx, 0, w, t1, eh, base, light)
    return img, eh // 2


def check_icon(d: ImageDraw.ImageDraw, x: int, y: int, size: int, fill, mark) -> None:
    d.ellipse((x, y, x + size, y + size), fill=fill)
    s = size
    d.line([(x + s * 0.27, y + s * 0.52), (x + s * 0.44, y + s * 0.69), (x + s * 0.74, y + s * 0.34)],
           fill=mark, width=max(2, int(s * 0.13)), joint="curve")


def floating_particles(canvas: Image.Image, box: tuple[int, int, int, int], colour: tuple, seed: int = 11,
                       count: int = 46) -> None:
    """Small specks of product drifting around it (a 'powder burst' feel)."""
    l, t, r, b = box
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    rnd = random.Random(seed)
    for _ in range(count):
        x = rnd.uniform(l, r)
        y = rnd.uniform(t, b)
        s = rnd.uniform(2, 7) * canvas.width / 1080
        col = mix(colour, (255, 255, 255), rnd.uniform(0, 0.35))
        d.ellipse((x - s, y - s, x + s, y + s), fill=col + (rnd.randint(120, 230),))
    canvas.alpha_composite(layer.filter(ImageFilter.GaussianBlur(0.6)))


# ------------------------------------------------------------------ styles
DESIGN_STYLES = ("podium", "light", "split")
STYLE_LABELS = {"auto": "Auto (a different look per product)", "podium": "Podium spotlight (dark)",
                "light": "Light and fresh", "split": "Colour panel"}


def pick_style(p: ProductData, choice: str = "auto") -> str:
    """The design style for a product: the user's pick, or one chosen per product (stable)."""
    choice = (choice or "auto").lower()
    if choice in DESIGN_STYLES:
        return choice
    return DESIGN_STYLES[product_seed(p) % len(DESIGN_STYLES)]


def _hue_close(a: tuple, b: tuple, limit: float = 0.07) -> bool:
    ha = colorsys.rgb_to_hsv(*(x / 255 for x in a[:3]))[0]
    hb = colorsys.rgb_to_hsv(*(x / 255 for x in b[:3]))[0]
    return min(abs(ha - hb), 1 - abs(ha - hb)) < limit


def _cta_text(c: "AdComposer") -> tuple[str, str]:
    """(button text, number line under it)."""
    wa = c.brand.get("whatsapp") or ""
    phone = c.brand.get("phone") or ""
    if wa:
        return "Order on WhatsApp", wa
    if phone:
        return "Call to Order", phone
    return "Inbox Us to Order", c.brand.get("website") or ""


def glass(mood: tuple) -> tuple[int, int, int]:
    """Opaque 'frosted glass' fill for chips on the dark side of the ad."""
    return mix(deep_tone(mood), (255, 255, 255), 0.2)


def highlight(accent: tuple, mood: tuple) -> tuple[int, int, int]:
    """Accent colour for small text, unless it is too close to the mood colour."""
    if _hue_close(accent, mood):
        return mix(lit_tone(mood), (255, 255, 255), 0.45)
    return tuple(accent[:3])


@dataclass
class Theme:
    light: bool
    fg: tuple            # main text
    soft: tuple          # headline under the name
    kicker: tuple
    chip_fill: tuple
    chip_fg: tuple
    name_bg: tuple | None  # colour box behind the product name; None = big plain name with an accent bar
    name_fg: tuple
    bar: tuple
    icon: tuple


def make_theme(c: "AdComposer", mood: tuple, light: bool = False, name_box: bool = True) -> Theme:
    from .media_studio import readable_on
    accent = tuple(c.accent[:3])
    deep = deep_tone(mood)
    if light:
        ink = mix(deep, (0, 0, 0), 0.45)
        return Theme(True, ink, mix(ink, (255, 255, 255), 0.2), deep, mix(mood, (255, 255, 255), 0.82), ink,
                     deep if name_box else None, (255, 255, 255) if name_box else ink,
                     deep if _hue_close(accent, mood) else accent, deep)
    close = _hue_close(accent, mood)
    if name_box:
        nb = (255, 255, 255) if close else accent
        nf = deep if close else readable_on(accent)
    else:
        nb, nf = None, (255, 255, 255)
    hi = highlight(accent, mood)
    return Theme(False, (255, 255, 255), (234, 238, 245), hi, glass(mood), (255, 255, 255), nb, nf, hi, accent)


# ------------------------------------------------------------------ text block
def draw_copy(c: "AdComposer", canvas: Image.Image, p: ProductData, box: tuple[int, int, int, int], mood: tuple,
              th: Theme, centred: bool = False, compact: bool = False, part: str = "all", chips: bool = True,
              scale: float = 1.0) -> int:
    """The ad's words inside box. part = all | top (kicker, big product name, headline, chips) |
    bottom (selling points and order button). Returns the bottom y used."""
    from .media_studio import fit_text, formula_width, readable_on, text_size, wrap_text
    x0, y0, x1, y1 = box
    W, H = canvas.size
    u = min(W, H) / 1080 * scale
    max_w = x1 - x0
    d = ImageDraw.Draw(canvas)
    accent = tuple(c.accent[:3])
    y = y0

    def px(width: int) -> int:
        return x0 + (max_w - width) // 2 if centred else x0

    def soft_shadow(rect: tuple, radius: int, alpha: int = 80) -> None:
        l, t, r, b = (int(v) for v in rect)
        pad = int(26 * u) + 4
        lay = Image.new("RGBA", (r - l + 2 * pad, b - t + 2 * pad), (0, 0, 0, 0))
        ImageDraw.Draw(lay).rounded_rectangle((pad, pad, pad + r - l, pad + b - t), radius=radius,
                                              fill=(0, 0, 0, alpha))
        canvas.alpha_composite(lay.filter(ImageFilter.GaussianBlur(max(3, int(12 * u)))),
                               (l - pad, t - pad + int(7 * u)))

    if part != "bottom":
        # kicker: grade or category, small and spaced
        kicker = (p.grades_available[0] if p.grades_available else p.category).upper()
        spaced = " ".join(kicker) if len(kicker) <= 18 else kicker
        kf = c.fonts.get(int(24 * u))
        bar = int(36 * u) if not centred else 0
        while text_size(d, spaced, kf)[0] + bar + int(12 * u) > max_w and kf.size > 10:
            kf = c.fonts.get(kf.size - 1)
        kw, kh = text_size(d, spaced, kf)
        kx = px(kw + (bar + int(12 * u) if bar else 0))
        if bar:
            d.rounded_rectangle((kx, y + kh // 2 - 2, kx + bar, y + kh // 2 + 2), radius=2, fill=th.kicker + (255,))
            kx += bar + int(12 * u)
        d.text((kx, y), spaced, font=kf, fill=th.kicker)
        y += kh + int(16 * u)
        # the product name: the biggest words on the ad, in a colour box (or with a bold accent bar)
        full = re.sub(r"\s+", " ", p.product_name).strip()
        name = re.sub(r"\s*\(.*?\)\s*", " ", full).strip() or full
        variant = " ".join(re.findall(r"\((.*?)\)", full)).strip()
        boxed = th.name_bg is not None
        padx, pady = (int(22 * u), int(10 * u)) if boxed else (0, 0)
        nfont, nlines, _ = fit_text(d, name, c.fonts, max_w - 2 * padx, int(H * (0.3 if not compact else 0.2) * scale),
                                    max_size=int((104 if not compact else 80) * u), min_size=int(38 * u),
                                    max_lines=3 if not compact else 2)
        ref = d.textbbox((0, 0), "Hg", font=nfont)
        cap_top, cap_h = ref[1], ref[3] - ref[1]
        for ln in nlines:
            bb = d.textbbox((0, 0), ln, font=nfont)
            tw = bb[2] - bb[0]
            if boxed:
                bw, bh = tw + 2 * padx, cap_h + 2 * pady
                bx = px(bw)
                soft_shadow((bx, y, bx + bw, y + bh), int(14 * u), 70 if not th.light else 45)
                d = ImageDraw.Draw(canvas)
                d.rounded_rectangle((bx, y, bx + bw, y + bh), radius=int(14 * u), fill=th.name_bg + (255,))
                d.text((bx + padx - bb[0], y + pady - cap_top), ln, font=nfont, fill=th.name_fg)
                y += bh + int(9 * u)
            else:
                xx = px(tw) - bb[0]
                if not th.light:
                    d.text((xx + 3, y - cap_top + 4), ln, font=nfont, fill=(0, 0, 0, 90))
                d.text((xx, y - cap_top), ln, font=nfont, fill=th.name_fg)
                y += int(cap_h * 1.3)
        if not boxed:
            bw_, bh_ = int(130 * u), max(4, int(9 * u))
            d.rounded_rectangle((px(bw_), y + int(2 * u), px(bw_) + bw_, y + int(2 * u) + bh_), radius=bh_ // 2,
                                fill=th.bar + (255,))
            y += bh_ + int(14 * u)
        else:
            y += int(4 * u)
        if variant:  # "(Vegetable Glycerine 99.5%)" goes on its own smaller line
            vfont, vlines, vlh = fit_text(d, variant, c.fonts, max_w, int(H * 0.08 * scale),
                                          max_size=int((36 if not compact else 30) * u), min_size=int(20 * u),
                                          max_lines=1)
            y += int(2 * u)
            for ln in vlines:
                d.text((px(text_size(d, ln, vfont)[0]), y), ln, font=vfont, fill=th.kicker)
                y += vlh
        # the AI's headline, smaller, under the name
        head = default_headline(p)
        if head and head.strip().lower() not in (name.lower(), full.lower()):
            hfont, hlines, hlh = fit_text(d, head, c.fonts, max_w, int(H * 0.12 * scale),
                                          max_size=int((44 if not compact else 36) * u), min_size=int(22 * u),
                                          max_lines=2)
            for ln in hlines:
                tw = text_size(d, ln, hfont)[0]
                d.text((px(tw), y), ln, font=hfont, fill=th.soft)
                y += hlh
        # formula / CAS chips
        bits = c._info_bits(p)[:2] if chips else []
        if bits:
            y += int(10 * u)
            cf = c.fonts.get(int(22 * u))
            if centred:
                total = sum((text_size(d, lb, cf)[0] if lb else 0) + (formula_width(d, v, cf) if f else
                            text_size(d, v, cf)[0]) + int(36 * u) for lb, v, f in bits)
                cx = px(min(total, max_w))
            else:
                cx = x0
            y = c._chips_row(canvas, cx, y, max_w, bits, cf, th.chip_fill + (255,), th.chip_fg,
                             int(14 * u), int(6 * u))
            d = ImageDraw.Draw(canvas)
    if part == "top":
        return y
    if part == "all":
        y += int((28 if not compact else 18) * u)
    # selling points (never cut off: they wrap or shrink)
    benefits = default_benefits(p)
    bsize = int((31 if not compact else 27) * u)
    icon_fg = readable_on(th.icon)
    if centred:
        gap = int(12 * u)
        f = c.fonts.get(bsize)

        def widths_for(font) -> list[int]:
            ic = int(font.size * 1.15)
            return [ic + int(10 * u) + text_size(d, b, font)[0] + int(30 * u) for b in benefits]

        widths = widths_for(f)
        while sum(widths) + gap * (len(widths) - 1) > max_w and f.size > max(12, int(26 * u)):
            f = c.fonts.get(f.size - 1)
            widths = widths_for(f)
        icon = int(f.size * 1.15)
        pill_h = icon + int(14 * u)
        rows: list[list[tuple[str, int]]] = []
        cur: list[tuple[str, int]] = []
        cw = 0
        for b, w in zip(benefits, widths):
            w = min(w, max_w)
            if cur and cw + gap + w > max_w:
                rows.append(cur)
                cur, cw = [], 0
            cur.append((b, w))
            cw += (gap if cw else 0) + w
        if cur:
            rows.append(cur)
        for row in rows:
            rw = sum(w for _, w in row) + gap * (len(row) - 1)
            bx = px(rw)
            for b, w in row:
                text = b
                room = w - icon - int(10 * u) - int(30 * u)  # same sum as widths_for, so short points never get cut
                while text_size(d, text, f)[0] > room and len(text) > 4:
                    text = text[:-2].rstrip() + "…"
                d.rounded_rectangle((bx, y, bx + w, y + pill_h), radius=pill_h // 2, fill=th.chip_fill + (255,))
                check_icon(d, bx + int(8 * u), y + (pill_h - icon) // 2, icon, th.icon + (255,), icon_fg)
                d.text((bx + int(8 * u) + icon + int(10 * u), y + (pill_h - f.size) // 2 - int(f.size * 0.1)), text,
                       font=f, fill=th.chip_fg)
                bx += w + gap
            y += pill_h + int(10 * u)
        y -= int(10 * u)
    else:
        f = c.fonts.get(bsize)
        icon = int(f.size * 1.15)
        off = icon + int(16 * u)
        lh = int(f.size * 1.2)
        for b in benefits:
            lines = wrap_text(d, b, f, max_w - off)
            if len(lines) > 2:
                lines = lines[:2]
                while text_size(d, lines[1] + "…", f)[0] > max_w - off and len(lines[1]) > 2:
                    lines[1] = lines[1][:-1]
                lines[1] = lines[1].rstrip() + "…"
            check_icon(d, x0, y + int(f.size * 0.02), icon, th.icon + (255,), icon_fg)
            for i, ln in enumerate(lines):
                d.text((x0 + off, y + int(f.size * 0.08) + i * lh), ln, font=f, fill=th.fg)
            y += max(int(icon * 1.45), lh * len(lines) + int(icon * 0.45))
    # order button
    btn, number = _cta_text(c)
    y += int((24 if not compact else 18) * u)
    ff = c.fonts.get(int(32 * u))
    tw, tht = text_size(d, btn, ff)
    padx, pady = int(34 * u), int(17 * u)
    bw, bh = tw + padx * 2 + int(40 * u), tht + pady * 2
    while bw > max_w and ff.size > 12:
        ff = c.fonts.get(ff.size - 2)
        tw, tht = text_size(d, btn, ff)
        bw, bh = tw + padx * 2 + int(40 * u), tht + pady * 2
    bx = px(bw)
    soft_shadow((bx, y, bx + bw, y + bh), bh // 2, 100)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((bx, y, bx + bw, y + bh), radius=bh // 2, fill=accent + (255,))
    d.rounded_rectangle((bx + 3, y + 3, bx + bw - 3, y + bh // 2), radius=bh // 2,
                        fill=mix(accent, (255, 255, 255), 0.22) + (255,))
    d.rounded_rectangle((bx + 3, y + bh // 2 - bh // 4, bx + bw - 3, y + bh // 2 + 2), radius=0,
                        fill=mix(accent, (255, 255, 255), 0.11) + (255,))
    bb = d.textbbox((0, 0), btn, font=ff)
    fg = readable_on(accent)
    d.text((bx + padx - bb[0], y + (bh - tht) // 2 - bb[1]), btn, font=ff, fill=fg)
    ax, ay, s = bx + padx + tw + int(14 * u), y + bh // 2, int(11 * u)
    d.line([(ax, ay), (ax + 2 * s, ay)], fill=fg, width=max(2, int(4 * u)))
    d.line([(ax + s, ay - s), (ax + 2 * s, ay), (ax + s, ay + s)], fill=fg, width=max(2, int(4 * u)))
    y += bh
    if number:
        nf = c.fonts.get(int(26 * u))
        y += int(12 * u)
        nw = text_size(d, number, nf)[0]
        d.text((px(nw), y), number, font=nf, fill=th.fg)
        y += int(34 * u)
    return y


def copy_height(c: "AdComposer", size: tuple[int, int], p: ProductData, box, mood, th: Theme, part: str,
                **kw) -> int:
    probe = Image.new("RGBA", size, (0, 0, 0, 255))
    return draw_copy(c, probe, p, box, mood, th, part=part, **kw) - box[1]


FIT_STEPS = [dict(compact=False, chips=True, scale=1.0), dict(compact=True, chips=True, scale=1.0),
             dict(compact=True, chips=False, scale=1.0), dict(compact=True, chips=False, scale=0.9),
             dict(compact=True, chips=False, scale=0.8), dict(compact=True, chips=False, scale=0.7)]


def fit_copy(c: "AdComposer", size, p: ProductData, box, mood, th: Theme, part: str, centred: bool,
             max_h: int, start: int = 0) -> tuple[dict, int]:
    """The roomiest text setting whose height fits max_h: (settings, height). Story-size ads (9:16)
    try slightly bigger words first, since they have more height to fill."""
    h = 0
    steps = FIT_STEPS[start:]
    if size[1] >= size[0] * 1.6 and start == 0:
        steps = [dict(compact=False, chips=True, scale=1.18)] + steps
    for kw in steps:
        h = copy_height(c, size, p, box, mood, th, part, centred=centred, **kw)
        if h <= max_h:
            return kw, h
    return FIT_STEPS[-1], h


def place_copy(c, canvas, p, box, mood, th: Theme, part: str = "all", centred: bool = False,
               align: str = "middle", start: int = 0) -> int:
    """Fits the words into box and draws them (vertically centred, or at its top/bottom)."""
    max_h = box[3] - box[1]
    kw, h = fit_copy(c, canvas.size, p, box, mood, th, part, centred, max_h, start)
    top = box[1] + {"top": 0, "bottom": max(0, max_h - h)}.get(align, max(0, (max_h - h) // 2))
    return draw_copy(c, canvas, p, (box[0], top, box[2], box[3]), mood, th, centred=centred, part=part, **kw)


# ------------------------------------------------------------------ header / footer
def _slim_footer(c: "AdComposer", canvas: Image.Image, mood: tuple, h: int) -> None:
    from .media_studio import fit_text, text_size
    W, H = canvas.size
    d = ImageDraw.Draw(canvas)
    d.rectangle((0, H - h, W, H), fill=mix(deep_tone(mood), (0, 0, 0), 0.45) + (255,))
    d.rectangle((0, H - h, W, H - h + max(2, h // 22)), fill=tuple(c.accent[:3]) + (255,))
    parts = [c.brand.get("badge_text") or "Wholesale & Bulk Available"]
    if c.brand.get("website"):
        parts.append(c.brand["website"])
    addr = c.brand.get("address") or "Mitford, Dhaka"
    if addr.split(",")[0].strip().lower() not in parts[0].lower():
        parts.append(addr)
    text = "   •   ".join(parts)
    m = int(W * 0.05)
    font, lines, _ = fit_text(d, text, c.fonts, W - 2 * m, int(h * 0.7), max_size=int(h * 0.36),
                              min_size=10, max_lines=1)
    if lines:
        tw, th_ = text_size(d, lines[0], font)
        bb = d.textbbox((0, 0), lines[0], font=font)
        d.text(((W - tw) // 2 - bb[0], H - h + (h - th_) // 2 - bb[1] + 1), lines[0], font=font,
               fill=(235, 238, 244))


def _header(c: "AdComposer", canvas: Image.Image, p: ProductData, m: int, h: int, y: int, mood: tuple,
            th: Theme | None = None, chip_right: bool = True) -> None:
    from .media_studio import text_size
    th = th or make_theme(c, mood)
    W = canvas.width
    u = min(canvas.size) / 1080
    c._brand_mark(canvas, m, y, h, th.fg)
    if chip_right:
        d = ImageDraw.Draw(canvas)
        cat = p.category.upper()
        cf = c.fonts.get(int(22 * u))
        cw, _ = text_size(d, cat, cf)
        c._chip(d, (W - m - cw - int(32 * u), y + int(h * 0.2)), cat, cf, th.chip_fill + (255,), th.chip_fg,
                int(16 * u), int(8 * u))


# ------------------------------------------------------------------ backgrounds and shapes
def light_background(size: tuple[int, int], mood: tuple, seed: int = 5) -> Image.Image:
    """A bright, fresh backdrop tinted with the mood colour, with soft shapes."""
    W, H = size
    top = mix(mood, (255, 255, 255), 0.93)
    bot = mix(mood, (255, 255, 255), 0.8)
    grad = Image.linear_gradient("L").resize((W, H))
    bg = Image.composite(Image.new("RGB", size, bot), Image.new("RGB", size, top), grad).convert("RGBA")
    rnd = random.Random(seed)
    blobs = Image.new("RGBA", size, (0, 0, 0, 0))
    bd = ImageDraw.Draw(blobs)
    for _ in range(5):
        r = rnd.uniform(0.12, 0.3) * max(W, H)
        x, y = rnd.uniform(-0.1, 1.1) * W, rnd.uniform(-0.1, 1.1) * H
        bd.ellipse((x - r, y - r, x + r, y + r), fill=mix(mood, (255, 255, 255), rnd.uniform(0.55, 0.75)) + (60,))
    return Image.alpha_composite(bg, blobs.filter(ImageFilter.GaussianBlur(max(W, H) // 18)))


def dot_grid(canvas: Image.Image, x: int, y: int, cols: int, rows: int, gap: int, r: int, colour: tuple) -> None:
    d = ImageDraw.Draw(canvas)
    for i in range(cols):
        for j in range(rows):
            cx, cy = x + i * gap, y + j * gap
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour)


def colour_disc(canvas: Image.Image, cx: int, cy: int, r: int, mood: tuple) -> None:
    """A big round colour 'stage' behind the product, with a thin ring and a soft shine."""
    disc = radial((2 * r, 2 * r), (r * 0.7, r * 0.6), r * 1.5, mix(mood, (255, 255, 255), 0.25),
                  mix(mood, (0, 0, 0), 0.08)).convert("RGBA")
    mask = Image.new("L", (2 * r, 2 * r), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 2 * r - 1, 2 * r - 1), fill=255)
    disc.putalpha(mask)
    canvas.alpha_composite(disc, (cx - r, cy - r))
    d = ImageDraw.Draw(canvas)
    rr = int(r * 1.1)
    d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=mood[:3] + (110,), width=max(2, r // 90))


def side_panel(size: tuple[int, int], mood: tuple, edge: str, depth: int, bulge: int) -> Image.Image:
    """A solid colour panel with one curved edge. edge = right | bottom | top; depth = panel size in px."""
    W, H = size
    deep = deep_tone(mood)
    grad = radial(size, (0, 0), max(W, H) * 1.2, mix(deep, mood, 0.55), mix(deep, (0, 0, 0), 0.2))
    mask = Image.new("L", size, 0)
    md = ImageDraw.Draw(mask)
    steps = 40
    if edge == "right":
        pts = [(0, 0)] + [(depth + bulge * math.sin(math.pi * i / steps), H * i / steps) for i in range(steps + 1)] \
              + [(0, H)]
    elif edge == "bottom":
        pts = [(0, 0), (W, 0)] + [(W * (1 - i / steps), depth + bulge * math.sin(math.pi * i / steps))
                                  for i in range(steps + 1)]
    else:  # top edge, panel fills to the bottom
        pts = [(0, H), (W, H)] + [(W * (1 - i / steps), H - depth - bulge * math.sin(math.pi * i / steps))
                                  for i in range(steps + 1)]
    md.polygon(pts, fill=255)
    out = grad.convert("RGBA")
    out.putalpha(mask)
    return out


def inset_crop(img: Image.Image, frac: float) -> Image.Image:
    """Cuts a thin border off a photo (AI services sometimes stamp a small mark in a corner)."""
    if frac <= 0:
        return img
    dx, dy = int(img.width * frac), int(img.height * frac)
    return img.crop((dx, dy, img.width - dx, img.height - dy))


# ------------------------------------------------------------------ product placement
def _product_image(c: "AdComposer", p: ProductData, cutout: Image.Image | None, mood: tuple) -> tuple[Image.Image, bool]:
    from .media_studio import draw_package_mockup, trim_transparent
    if cutout is None:
        logo = c._logo(90) if c.brand.get("logo_path") else None
        return draw_package_mockup(p, c.brand, c.fonts, 1100, deep_tone(mood), mood, logo,
                                   variant=product_seed(p)), True
    return trim_transparent(cutout.convert("RGBA")), False


def _fit(prod: Image.Image, max_w: float, max_h: float) -> Image.Image:
    scale = min(max_w / prod.width, max_h / prod.height)
    return prod.resize((max(1, int(prod.width * scale)), max(1, int(prod.height * scale))), Image.Resampling.LANCZOS)


def _contact_shadow(canvas: Image.Image, px: int, py: int, prod: Image.Image, alpha: int = 120) -> None:
    W, H = canvas.size
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((px + prod.width * 0.08, py + prod.height - prod.width * 0.07,
                                    px + prod.width * 0.92, py + prod.height + prod.width * 0.05),
                                   fill=(0, 0, 0, alpha))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(max(6, prod.width // 22))))


def _place_on_disc(c, canvas, p, prod: Image.Image, stage: tuple, mood: tuple) -> None:
    """Product standing on a colour disc in a light area, with a sample dish of powder."""
    from .media_studio import draw_sample_dish
    sl, st, sr, sb = stage
    sw, sh = sr - sl, sb - st
    r = int(min(sw, sh) * 0.43)
    cx, cy = sl + sw // 2, st + sh // 2
    colour_disc(canvas, cx, cy, r, mood)
    dot_grid(canvas, cx - int(r * 1.22), cy - int(r * 1.0), 5, 5, max(8, r // 9), max(2, r // 70),
             mix(mood, (0, 0, 0), 0.1) + (150,))
    prod = _fit(prod, sw * 0.74, sh * 0.86)
    px = sl + (sw - prod.width) // 2
    py = min(sb - prod.height, cy + int(r * 0.92) - prod.height)
    py = max(st, py)
    _contact_shadow(canvas, px, py, prod, 110)
    canvas.alpha_composite(prod, (px, py))
    if p.is_single_chemical and not is_liquid(p):
        dish = draw_sample_dish(int(prod.width * 0.42), powder_rgb(p))
        canvas.alpha_composite(dish, (max(sl, px - int(dish.width * 0.45)), py + prod.height - int(dish.height * 0.8)))


def _place_on_podium(c, canvas, p, prod: Image.Image, stage: tuple, mood: tuple, portrait: bool) -> None:
    from .media_studio import draw_sample_dish
    W, H = canvas.size
    u = min(W, H) / 1080
    sl, st, sr, sb = stage
    sw, sh = sr - sl, sb - st
    pod_w = int(min(sw * (0.82 if not portrait else 0.7), sh * 0.62))
    podium, top_c = draw_podium(pod_w, mix(mood, (255, 255, 255), 0.72))
    pod_x = sl + (sw - podium.width) // 2
    pod_y = sb - podium.height
    surface_y = pod_y + top_c
    prod = _fit(prod, pod_w * 0.78, (surface_y - st) * 0.98)
    px = sl + (sw - prod.width) // 2
    py = surface_y + int(pod_w * 0.03) - prod.height
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gr = int(max(prod.width, prod.height) * 0.62)
    gcx, gcy = px + prod.width // 2, py + prod.height // 2
    ImageDraw.Draw(glow).ellipse((gcx - gr, gcy - gr, gcx + gr, gcy + gr),
                                 fill=mix(mood, (255, 255, 255), 0.75) + (150,))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(int(90 * u))))
    canvas.alpha_composite(podium, (pod_x, pod_y))
    if p.is_single_chemical and not is_liquid(p) and appearance_rgb(p):
        floating_particles(canvas, (sl, st, sr, surface_y), powder_rgb(p))
    _contact_shadow(canvas, px, py, prod)
    alpha = prod.getchannel("A")
    rim = Image.new("RGBA", prod.size, (255, 255, 255, 0))
    rim.putalpha(alpha.filter(ImageFilter.FIND_EDGES).filter(ImageFilter.GaussianBlur(2)).point(lambda v: min(90, v)))
    canvas.alpha_composite(prod, (px, py))
    canvas.alpha_composite(rim, (px, py))
    if p.is_single_chemical and not is_liquid(p):
        dish = draw_sample_dish(int(pod_w * 0.34), powder_rgb(p))
        canvas.alpha_composite(dish, (pod_x + int(podium.width * 0.06), surface_y + int(pod_w * 0.06) - dish.height))


# ------------------------------------------------------------------ layouts
def _frame(W: int, H: int) -> dict:
    landscape = W / H > 1.3
    portrait = H > W * 1.1
    return dict(m=int(W * 0.055), landscape=landscape, portrait=portrait, u=min(W, H) / 1080,
                footer_h=int(H * (0.075 if not landscape else 0.09)),
                head_h=int(H * (0.07 if portrait else 0.085)), head_y=int(H * 0.035))


def _portrait_bands(c, p, size, mood, th_top: Theme, th_bot: Theme, fr: dict) -> dict:
    """For tall ads: words on top, product in the middle, selling points and button at the bottom."""
    W, H = size
    m = fr["m"]
    top_box = (m, int(H * 0.115), W - m, int(H * 0.115) + int(H * 0.3))
    top_kw, top_h = fit_copy(c, size, p, top_box, mood, th_top, "top", True, top_box[3] - top_box[1])
    bot_kw, bot_h = fit_copy(c, size, p, (m, 0, W - m, H), mood, th_bot, "bottom", True, int(H * 0.25))
    st_top = top_box[1] + top_h + int(H * 0.02)
    bot_top = H - fr["footer_h"] - int(H * 0.025) - bot_h
    return dict(top_box=top_box, top_kw=top_kw, top_h=top_h, bot_kw=bot_kw, bot_h=bot_h, st_top=st_top,
                bot_top=bot_top, stage=(int(W * 0.08), st_top, int(W * 0.92), bot_top - int(H * 0.015)))


def _draw_portrait_words(c, canvas, p, mood, th_top, th_bot, b: dict) -> None:
    W, H = canvas.size
    m = b["top_box"][0]
    draw_copy(c, canvas, p, b["top_box"], mood, th_top, centred=True, part="top", **b["top_kw"])
    draw_copy(c, canvas, p, (m, b["bot_top"], W - m, H), mood, th_bot, centred=True, part="bottom", **b["bot_kw"])


def compose_commercial(c: "AdComposer", p: ProductData, cutout: Image.Image | None, size: tuple[int, int],
                       style: str | None = None) -> Image.Image:
    """Free design ads. style = podium | light | split, or None for the brand setting (auto = per product)."""
    style = pick_style(p, style or c.brand.get("ad_layout", "auto"))
    W, H = size
    fr = _frame(W, H)
    m, portrait, landscape, footer_h = fr["m"], fr["portrait"], fr["landscape"], fr["footer_h"]
    mood = mood_colour(p, cutout, c.secondary)
    prod, _ = _product_image(c, p, cutout, mood)
    seed = product_seed(p)

    if style == "light":
        th = make_theme(c, mood, light=True, name_box=True)
        canvas = light_background((W, H), mood, seed)
        if portrait:
            b = _portrait_bands(c, p, (W, H), mood, th, th, fr)
            _place_on_disc(c, canvas, p, prod, b["stage"], mood)
            _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th)
            _draw_portrait_words(c, canvas, p, mood, th, th, b)
        else:
            tx1 = int(W * 0.5)
            _place_on_disc(c, canvas, p, prod, (tx1, int(H * 0.13), W - int(W * 0.03), H - footer_h - int(H * 0.03)),
                           mood)
            _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th)
            place_copy(c, canvas, p, (m, int(H * (0.17 if landscape else 0.15)), tx1 - m // 2,
                                      H - footer_h - int(H * 0.03)), mood, th)
    elif style == "split":
        th = make_theme(c, mood, light=False, name_box=bool(seed & 8))
        th_light = make_theme(c, mood, light=True)
        canvas = light_background((W, H), mood, seed)
        if portrait:
            b = _portrait_bands(c, p, (W, H), mood, th, th, fr)
            canvas.alpha_composite(side_panel((W, H), mood, "bottom", b["st_top"] - int(H * 0.01), int(H * 0.035)))
            canvas.alpha_composite(side_panel((W, H), mood, "top", H - b["bot_top"] + int(H * 0.02), int(H * 0.03)))
            stage = b["stage"]
            _place_on_disc(c, canvas, p, prod, (stage[0], stage[1] + int(H * 0.03), stage[2], stage[3]), mood)
            _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th)
            _draw_portrait_words(c, canvas, p, mood, th, th, b)
        else:
            pw = int(W * (0.5 if not landscape else 0.48))
            canvas.alpha_composite(side_panel((W, H), mood, "right", pw, int(W * 0.04)))
            _place_on_disc(c, canvas, p, prod, (pw + int(W * 0.04), int(H * 0.12), W - int(W * 0.02),
                                                H - footer_h - int(H * 0.03)), mood)
            _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th, chip_right=False)
            d = ImageDraw.Draw(canvas)
            from .media_studio import text_size
            cat = p.category.upper()
            cf = c.fonts.get(int(22 * fr["u"]))
            cw, _ = text_size(d, cat, cf)
            c._chip(d, (W - m - cw - int(32 * fr["u"]), fr["head_y"] + int(fr["head_h"] * 0.2)), cat, cf,
                    th_light.chip_fill + (255,), th_light.chip_fg, int(16 * fr["u"]), int(8 * fr["u"]))
            place_copy(c, canvas, p, (m, int(H * (0.17 if landscape else 0.15)), pw - m // 2,
                                      H - footer_h - int(H * 0.03)), mood, th)
    else:  # podium
        th = make_theme(c, mood, light=False, name_box=True)
        if portrait:
            b = _portrait_bands(c, p, (W, H), mood, th, th, fr)
            canvas = commercial_background((W, H), mood, (0.5, (b["stage"][1] + b["stage"][3]) / 2 / H))
            _place_on_podium(c, canvas, p, prod, b["stage"], mood, True)
            _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th)
            _draw_portrait_words(c, canvas, p, mood, th, th, b)
        else:
            if landscape:
                stage, focus = (int(W * 0.5), int(H * 0.14), int(W * 0.97), H - footer_h - int(H * 0.03)), (0.73, 0.52)
            else:
                stage, focus = (int(W * 0.47), int(H * 0.15), int(W * 0.98), H - footer_h - int(H * 0.02)), (0.72, 0.5)
            canvas = commercial_background((W, H), mood, focus)
            _place_on_podium(c, canvas, p, prod, stage, mood, False)
            _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th)
            place_copy(c, canvas, p, (m, int(H * (0.17 if landscape else 0.15)), int(W * 0.5),
                                      H - footer_h - int(H * 0.02)), mood, th)
    _slim_footer(c, canvas, mood, footer_h)
    return canvas


def _round_inset(canvas: Image.Image, img: Image.Image, cx: int, cy: int, r: int, ring: tuple) -> None:
    """A round photo with a white ring and a soft shadow (e.g. fresh mangoes beside a flavour bottle)."""
    from .media_studio import cover_crop
    W, H = canvas.size
    ring_w = max(4, r // 14)
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((cx - r - ring_w, cy - r - ring_w + r // 10, cx + r + ring_w,
                                    cy + r + ring_w + r // 10), fill=(0, 0, 0, 120))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(max(6, r // 6))))
    d = ImageDraw.Draw(canvas)
    d.ellipse((cx - r - ring_w, cy - r - ring_w, cx + r + ring_w, cy + r + ring_w), fill=ring + (255,))
    pic = cover_crop(img.convert("RGB"), (2 * r, 2 * r)).convert("RGBA")
    mask = Image.new("L", (2 * r * 3, 2 * r * 3), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 2 * r * 3 - 1, 2 * r * 3 - 1), fill=255)
    pic.putalpha(mask.resize((2 * r, 2 * r), Image.Resampling.LANCZOS))
    canvas.alpha_composite(pic, (cx - r, cy - r))


def _stand_in_front(canvas: Image.Image, prod: Image.Image, area: tuple, mood: tuple, x_frac: float = 0.5) -> None:
    """The product (cut-out or printed mock-up) standing in front of a photo, with a glow and a ground shadow
    so it reads as one picture."""
    W, H = canvas.size
    al, at, ar, ab = area
    aw, ah = ar - al, ab - at
    prod = _fit(prod, aw * 0.56, ah * 0.66)
    px = int(al + aw * x_frac - prod.width / 2)
    px = max(al + int(aw * 0.04), min(px, ar - prod.width - int(aw * 0.04)))
    py = ab - prod.height - int(ah * 0.05)
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gr = int(max(prod.width, prod.height) * 0.6)
    gcx, gcy = px + prod.width // 2, py + prod.height // 2
    ImageDraw.Draw(glow).ellipse((gcx - gr, gcy - gr, gcx + gr, gcy + gr),
                                 fill=mix(mood, (255, 255, 255), 0.8) + (120,))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(max(20, gr // 3))))
    _contact_shadow(canvas, px, py, prod, 150)
    canvas.alpha_composite(prod, (px, py))


def compose_text_only(c: "AdComposer", p: ProductData, size: tuple[int, int]) -> Image.Image:
    """No real photo of the product or its source: a clean design of colour and words only (no drawn
    package, which never looks like a real product)."""
    W, H = size
    fr = _frame(W, H)
    m, footer_h, u = fr["m"], fr["footer_h"], fr["u"]
    mood = mood_colour(p, None, c.secondary)
    th = make_theme(c, mood, light=False, name_box=True)
    canvas = commercial_background((W, H), mood, (0.5, 0.45))
    # soft rings behind the words, placed per product so ads don't all look alike
    seed = product_seed(p)
    rings = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rings)
    for i in range(3):
        r = int(min(W, H) * (0.34 + 0.16 * i))
        cx = int(W * (0.82 if seed & 1 else 0.18))
        cy = int(H * (0.2 if seed & 2 else 0.8))
        rd.ellipse((cx - r, cy - r, cx + r, cy + r), outline=lit_tone(mood) + (40 - i * 10,),
                   width=max(3, int(26 * u) - i * 6))
    canvas.alpha_composite(rings)
    if p.is_single_chemical and appearance_rgb(p) and not is_liquid(p):
        floating_particles(canvas, (0, int(H * 0.12), W, H - footer_h), powder_rgb(p), seed=seed)
    _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th)
    top = fr["head_y"] + fr["head_h"] + int(H * 0.04)
    side = int(W * (0.12 if fr["landscape"] else 0.08))
    place_copy(c, canvas, p, (side, top, W - side, H - footer_h - int(H * 0.04)), mood, th, centred=True)
    _slim_footer(c, canvas, mood, footer_h)
    return canvas


def compose_photo(c: "AdComposer", p: ProductData, photo: Image.Image, size: tuple[int, int],
                  cutout: Image.Image | None = None, focus: tuple[float, float] = (0.5, 0.5),
                  style: str | None = None, inset: Image.Image | None = None,
                  front: Image.Image | None = None) -> Image.Image:
    """A whole photo (free stock photo or AI scene) beside a solid colour panel that holds the words,
    so the text never covers the product. style = photo_split | photo_top (square ads), or None = per product.
    Several photos are merged into one picture: ``front`` (the product, cut out or as a printed mock-up) stands
    in front of the photo, and ``inset`` (e.g. the fresh fruit for a flavour) is shown in a round frame."""
    from .media_studio import cover_crop, vertical_fade
    W, H = size
    fr = _frame(W, H)
    m, portrait, landscape, footer_h, u = fr["m"], fr["portrait"], fr["landscape"], fr["footer_h"], fr["u"]
    seed = product_seed(p)
    mood = mood_colour(p, cutout, c.secondary)
    th = make_theme(c, mood, light=False, name_box=not bool(seed & 4))
    photo = photo.convert("RGB")
    if style is None:
        style = "photo_top" if (not portrait and not landscape and seed & 2) else "photo_split"
    canvas = Image.new("RGBA", (W, H), deep_tone(mood) + (255,))
    if portrait:
        b = _portrait_bands(c, p, (W, H), mood, th, th, fr)
        a_top = b["st_top"] - int(H * 0.03)
        a_bot = b["bot_top"] + int(H * 0.02)
        canvas.paste(cover_crop(photo, (W, a_bot - a_top), focus), (0, a_top))
        if front is not None:
            _stand_in_front(canvas, front, (0, a_top + int(H * 0.05), W, a_bot - int(H * 0.035)), mood)
        canvas.alpha_composite(side_panel((W, H), mood, "bottom", a_top + int(H * 0.005), int(H * 0.03)))
        canvas.alpha_composite(side_panel((W, H), mood, "top", H - a_bot + int(H * 0.005), int(H * 0.025)))
        if inset is not None:
            r = int(min(W * 0.17, (a_bot - a_top) * 0.2))
            _round_inset(canvas, inset, W - fr["m"] - r, a_bot - r - int(H * 0.05), r, (255, 255, 255))
        _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th)
        _draw_portrait_words(c, canvas, p, mood, th, th, b)
    elif style == "photo_top":
        ph = int(H * 0.5)
        canvas.paste(cover_crop(photo, (W, ph + int(H * 0.04)), focus), (0, 0))
        canvas.alpha_composite(vertical_fade((W, H), (0, 0, 0), 150, 0, 0.0, 0.17))
        if front is not None:
            _stand_in_front(canvas, front, (int(W * 0.4), int(H * 0.1), W, ph - int(H * 0.025)), mood, 0.55)
        canvas.alpha_composite(side_panel((W, H), mood, "top", H - ph, int(H * 0.035)))
        if inset is not None:
            r = int(H * 0.115)
            _round_inset(canvas, inset, W - m - r, ph - r - int(H * 0.03), r, (255, 255, 255))
        _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, make_theme(c, mood), chip_right=True)
        top = ph + int(H * 0.05)
        bottom = H - footer_h - int(H * 0.025)
        place_copy(c, canvas, p, (m, top, int(W * 0.56), bottom), mood, th, part="top", start=1)
        place_copy(c, canvas, p, (int(W * 0.6), top, W - m, bottom), mood, th, part="bottom", start=1)
    else:
        pw = int(W * (0.47 if not landscape else 0.46))
        canvas.paste(cover_crop(photo, (W - pw + int(W * 0.02), H - footer_h), focus), (pw - int(W * 0.02), 0))
        if front is not None:
            _stand_in_front(canvas, front, (pw + int(W * 0.04), int(H * 0.12), W, H - footer_h), mood, 0.55)
        canvas.alpha_composite(side_panel((W, H), mood, "right", pw, int(W * 0.035)))
        if inset is not None:
            r = int(min(W - pw, H) * 0.19)
            _round_inset(canvas, inset, W - m - r, H - footer_h - r - int(H * 0.04), r, (255, 255, 255))
        _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, th, chip_right=False)
        place_copy(c, canvas, p, (m, int(H * (0.17 if landscape else 0.15)), pw - m // 3,
                                  H - footer_h - int(H * 0.03)), mood, th)
    _slim_footer(c, canvas, mood, footer_h)
    return canvas


def _light(size: tuple[int, int], centre: tuple[float, float], radius: float, colour: tuple,
           alpha_in: int, alpha_out: int) -> Image.Image:
    """A round light (or vignette) overlay: alpha_in at the centre fading to alpha_out at radius and beyond."""
    W, H = size
    r = max(2, int(radius))
    grad = Image.radial_gradient("L").resize((2 * r, 2 * r), Image.Resampling.BILINEAR)
    full = Image.new("L", size, 255)
    full.paste(grad, (int(centre[0] - r), int(centre[1] - r)))
    alpha = full.point(lambda v: int(alpha_in + (alpha_out - alpha_in) * v / 255))
    out = Image.new("RGBA", size, tuple(colour[:3]) + (0,))
    out.putalpha(alpha)
    return out


def _depth_of_field(photo: Image.Image, blur: int, sharp_from: float) -> Image.Image:
    """Like a camera focused on the front: the top of the photo is soft, the bottom stays sharp."""
    W, H = photo.size
    soft = photo.filter(ImageFilter.GaussianBlur(blur))
    mask = Image.new("L", (1, H))
    for y in range(H):
        t = (y / H - sharp_from + 0.18) / 0.18
        mask.putpixel((0, y), int(255 * max(0.0, min(1.0, t))))
    return Image.composite(photo, soft, mask.resize((W, H)))


def _callout(c: "AdComposer", canvas: Image.Image, text: str, x: int, y: int, to: tuple[int, int], u: float) -> None:
    """A small hand-written style label with a curved arrow ("Fresh lemongrass" -> the stalks)."""
    from .media_studio import text_size
    d = ImageDraw.Draw(canvas)
    font = c.fonts.get(int(30 * u), bold=False)
    tw, th = text_size(d, text, font)
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).text((x + 2, y + 2), text, font=font, fill=(0, 0, 0, 160))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(3)))
    d.text((x, y), text, font=font, fill=(255, 255, 255))
    sx, sy = x + tw * 0.55, y + th + int(14 * u)
    ex, ey = to
    pts = []
    for i in range(21):  # quadratic curve bending right
        t = i / 20
        cx_, cy_ = sx + (ex - sx) * 0.9, sy
        pts.append(((1 - t) ** 2 * sx + 2 * (1 - t) * t * cx_ + t * t * ex,
                    (1 - t) ** 2 * sy + 2 * (1 - t) * t * cy_ + t * t * ey))
    col = tuple(c.accent[:3])
    d.line(pts, fill=col, width=max(3, int(4 * u)), joint="curve")
    ang = math.atan2(ey - pts[-3][1], ex - pts[-3][0])
    hl = 18 * u
    for da in (2.6, -2.6):
        d.line((ex, ey, ex + hl * math.cos(ang + da), ey + hl * math.sin(ang + da)), fill=col,
               width=max(3, int(4 * u)))


def compose_scene(c: "AdComposer", p: ProductData, scene: Image.Image, size: tuple[int, int],
                  front: Image.Image | None = None, subject_label: str = "", sharp: bool = False) -> Image.Image:
    """A full-picture product scene, like a photo shoot: the source photo (lemongrass, mangoes) fills the
    whole ad with a soft background and sharp front, the product (your own photo, cut out) stands in the
    middle with a shadow, and only a few words sit on a dark fade at the bottom. No colour panel, no list."""
    from .media_studio import cover_crop, fit_text, text_size, vertical_fade
    W, H = size
    fr = _frame(W, H)
    m, u = fr["m"], fr["u"]
    mood = mood_colour(p, front, c.secondary)
    # wide banner + a full product photo (AI scene): the whole picture on the right, the words on the left
    split = fr["landscape"] and front is None
    if split:
        pw = min(int(H * scene.width / scene.height), int(W * 0.56))
        back = cover_crop(scene.convert("RGB"), (W, H)).filter(ImageFilter.GaussianBlur(max(12, W // 60)))
        back = Image.blend(back, Image.new("RGB", (W, H), (0, 0, 0)), 0.55)
        pic = cover_crop(scene.convert("RGB"), (pw, H), (0.5, 0.5)).convert("RGBA")
        fade = Image.new("L", (pw, 1))
        for x in range(pw):
            fade.putpixel((x, 0), int(255 * min(1.0, x / (pw * 0.18))))
        pic.putalpha(fade.resize((pw, H)))
        back = back.convert("RGBA")
        back.alpha_composite(pic, (W - pw, 0))
        photo = back.convert("RGB")
        tx0, tx1 = m, W - pw + int(pw * 0.05)
    else:
        photo = cover_crop(scene.convert("RGB"), (W, H), (0.5, 0.55))
        tx0, tx1 = 0, W
    tw_ = tx1 - tx0
    if not sharp and not split:   # an AI photo already has its own depth of field
        photo = _depth_of_field(photo, max(6, W // 110), 0.62 if front is not None else 0.0)
    canvas = photo.convert("RGBA")
    # light: a warm glow where the product stands, darker edges (vignette)
    canvas.alpha_composite(_light((W, H), (W * 0.5, H * 0.48), max(W, H) * 0.55, (255, 250, 235), 70, 0))
    canvas.alpha_composite(_light((W, H), (W * 0.5, H * 0.5), max(W, H) * 0.75, (0, 0, 0), 0, 130))
    canvas.alpha_composite(vertical_fade((W, H), (0, 0, 0), 150, 0, 0.0, 0.2))
    text_top = int(H * (0.36 if split else 0.72 if not fr["landscape"] else 0.66))
    if not split:
        canvas.alpha_composite(vertical_fade((W, H), (0, 0, 0), 0, 225, (text_top - H * 0.14) / H, 1.0))
    if front is not None:
        room_top = fr["head_y"] + fr["head_h"] + int(H * 0.03)
        bottom = text_top - int(H * 0.025)
        prod = _fit(front, W * (0.4 if not fr["landscape"] else 0.28), (bottom - room_top) * 0.95)
        px = (W - prod.width) // 2
        py = bottom - prod.height
        rim = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        r = int(max(prod.width, prod.height) * 0.62)
        ImageDraw.Draw(rim).ellipse((W // 2 - r, py + prod.height // 2 - r, W // 2 + r, py + prod.height // 2 + r),
                                    fill=(255, 248, 225, 90))
        canvas.alpha_composite(rim.filter(ImageFilter.GaussianBlur(max(20, r // 3))))
        _contact_shadow(canvas, px, py, prod, 170)
        canvas.alpha_composite(prod, (px, py))
        if subject_label:
            _callout(c, canvas, subject_label, m, int(H * 0.27), (max(m + 40, px - int(W * 0.06)), int(H * 0.47)), u)
    # brand at the top, grade chip on the right
    th = make_theme(c, mood)
    _header(c, canvas, p, m, fr["head_h"], fr["head_y"], mood, dc_replace(th, fg=(255, 255, 255)))
    d = ImageDraw.Draw(canvas)
    # words: product name (accent on the first word), one headline, one order line
    name = p.product_name
    nf, nlines, nlh = fit_text(d, name, c.fonts, tw_ - (0 if split else 2 * m), int(H * 0.11), max_size=int(78 * u),
                               min_size=int(34 * u), max_lines=1)
    y = text_top
    if nlines:
        first, _, rest = nlines[0].partition(" ")
        tw, _ = text_size(d, nlines[0], nf)
        x = tx0 + (tw_ - tw) // 2
        bb = d.textbbox((0, 0), nlines[0], font=nf)
        d.text((x - bb[0], y - bb[1]), first, font=nf, fill=tuple(c.accent[:3]))
        if rest:
            fw = d.textlength(first + " ", font=nf)
            d.text((x - bb[0] + fw, y - bb[1]), rest, font=nf, fill=(255, 255, 255))
        y += nlh + int(H * 0.018)
    headline = (p.ad_headline or default_headline(p)).strip()
    hf, hlines, hlh = fit_text(d, headline, c.fonts, int(tw_ * 0.86), int(H * 0.09), max_size=int(38 * u),
                               min_size=int(22 * u), max_lines=2, bold=False)
    for line in hlines:
        tw, _ = text_size(d, line, hf)
        bb = d.textbbox((0, 0), line, font=hf)
        d.text((tx0 + (tw_ - tw) // 2 - bb[0], y - bb[1]), line, font=hf, fill=(236, 240, 236))
        y += hlh
    y += int(H * 0.025)
    cta, number = _cta_text(c)
    line = f"{cta}  •  {number}" if number else cta
    lf = c.fonts.get(int(28 * u))
    tw, th_ = text_size(d, line, lf)
    pad_x, pad_y = int(26 * u), int(12 * u)
    bx = tx0 + (tw_ - tw) // 2 - pad_x
    by = min(y, H - th_ - 2 * pad_y - int(H * 0.035))
    d.rounded_rectangle((bx, by, bx + tw + 2 * pad_x, by + th_ + 2 * pad_y), radius=(th_ + 2 * pad_y) // 2,
                        fill=tuple(c.accent[:3]) + (255,))
    bb = d.textbbox((0, 0), line, font=lf)
    d.text((bx + pad_x - bb[0], by + pad_y - bb[1]), line, font=lf, fill=(20, 22, 26))
    return canvas


def compose_ai_scene(c: "AdComposer", p: ProductData, scene: Image.Image, size: tuple[int, int],
                     cutout: Image.Image | None = None) -> Image.Image:
    """An AI-made commercial photo, shown like a stock photo: beside the colour panel, never under the words.
    A thin border is trimmed off first, which removes most small corner marks."""
    return compose_photo(c, p, inset_crop(scene.convert("RGB"), 0.06), size, cutout, focus=(0.5, 0.5))


# kept for older code and tests
def default_text_theme(c: "AdComposer", mood: tuple) -> Theme:
    return make_theme(c, mood)


__all__ = ["compose_commercial", "compose_photo", "compose_text_only", "compose_scene", "compose_ai_scene", "mood_colour", "appearance_rgb",
           "default_headline", "default_benefits", "dominant_colour", "parse_hex", "powder_rgb", "is_liquid",
           "pick_style", "DESIGN_STYLES", "STYLE_LABELS", "category_colour", "product_seed"]
