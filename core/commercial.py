"""The "commercial" ad look: product on a lit podium in its own colour mood, with a headline,
three selling points and an order button. Works with no AI at all (free), and the same text block
is laid over an AI-generated commercial scene when the user picks "AI image".
"""
from __future__ import annotations

import colorsys
import math
import random
import re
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


def mood_colour(p: ProductData, cutout: Image.Image | None, fallback: tuple) -> tuple[int, int, int]:
    """The colour the whole ad is built around: AI's pick, then the product's own colour, then the photo."""
    rgb = parse_hex(p.ad_color) or appearance_rgb(p) or dominant_colour(cutout) or tuple(fallback[:3])
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    # keep it rich enough to carry a dark background with white text
    s = max(s, 0.45) if s > 0.08 else s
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


# ------------------------------------------------------------------ layouts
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
    ha = colorsys.rgb_to_hsv(*(x / 255 for x in accent[:3]))[0]
    hm = colorsys.rgb_to_hsv(*(x / 255 for x in mood[:3]))[0]
    if min(abs(ha - hm), 1 - abs(ha - hm)) < 0.07:
        return mix(lit_tone(mood), (255, 255, 255), 0.45)
    return tuple(accent[:3])


def _text_block(c: "AdComposer", canvas: Image.Image, p: ProductData, box: tuple[int, int, int, int],
                mood: tuple, centred: bool = False, compact: bool = False, middle: bool = False,
                part: str = "all", bottom_align: bool = False) -> int:
    """See _draw_text_block. ``part`` = all | top (kicker to chips) | bottom (benefits and button).
    With ``middle`` the block is centred vertically inside box; with ``bottom_align`` it ends at its bottom."""
    if middle or bottom_align:
        probe = canvas.copy()
        bottom = _draw_text_block(c, probe, p, box, mood, centred, compact, part)
        spare = box[3] - bottom
        if spare > 0:
            box = (box[0], box[1] + (spare if bottom_align else spare // 2), box[2], box[3])
    return _draw_text_block(c, canvas, p, box, mood, centred, compact, part)


def text_height(c: "AdComposer", size: tuple[int, int], p: ProductData, box, mood, part: str, **kw) -> int:
    probe = Image.new("RGBA", size, (0, 0, 0, 255))
    return _draw_text_block(c, probe, p, box, mood, part=part, **kw) - box[1]


def _draw_text_block(c: "AdComposer", canvas: Image.Image, p: ProductData, box: tuple[int, int, int, int],
                     mood: tuple, centred: bool = False, compact: bool = False, part: str = "all") -> int:
    """Kicker, headline, product name, formula chips, three benefits and the order button inside box.
    Returns the bottom y used."""
    from .media_studio import fit_text, readable_on, text_size
    x0, y0, x1, y1 = box
    W, H = canvas.size
    u = min(W, H) / 1080
    max_w = x1 - x0
    d = ImageDraw.Draw(canvas)
    accent = c.accent
    hi = highlight(accent, mood)
    y = y0

    def place_x(width: int) -> int:
        return x0 + (max_w - width) // 2 if centred else x0

    if part != "bottom":
        # kicker
        kicker = (p.grades_available[0] if p.grades_available else p.category).upper()
        kf = c.fonts.get(int(24 * u))
        spaced = " ".join(kicker)[:60] if len(kicker) <= 18 else kicker
        kw, kh = text_size(d, spaced, kf)
        bar = int(36 * u)
        kx = place_x(kw + (0 if centred else bar + int(12 * u)))
        if not centred:
            d.rounded_rectangle((kx, y + kh // 2 - 2, kx + bar, y + kh // 2 + 2), radius=2, fill=hi + (255,))
            kx += bar + int(12 * u)
        d.text((kx, y), spaced, font=kf, fill=hi)
        y += kh + int(18 * u)
        # headline
        head = default_headline(p)
        hmax = int((86 if not compact else 64) * u)
        hfont, hlines, hlh = fit_text(d, head, c.fonts, max_w, int(H * (0.24 if not compact else 0.15)),
                                      max_size=hmax, min_size=int(36 * u), max_lines=3 if not compact else 2)
        for ln in hlines:
            tw = text_size(d, ln, hfont)[0]
            xx = place_x(tw)
            d.text((xx + 3, y + 4), ln, font=hfont, fill=(0, 0, 0, 90))
            d.text((xx, y), ln, font=hfont, fill=(255, 255, 255))
            y += int(hlh * 0.96)
        y += int(6 * u)
        # product name
        nfont, nlines, nlh = fit_text(d, p.product_name, c.fonts, max_w, int(H * 0.11),
                                      max_size=int(40 * u), min_size=int(24 * u), max_lines=2)
        for ln in nlines:
            tw = text_size(d, ln, nfont)[0]
            d.text((place_x(tw), y), ln, font=nfont, fill=hi)
            y += nlh
        # formula / CAS chips
        bits = c._info_bits(p)[:2]
        if bits:
            y += int(10 * u)
            cf = c.fonts.get(int(22 * u))
            if centred:
                from .media_studio import formula_width
                total = sum((text_size(d, lb, cf)[0] if lb else 0) + (formula_width(d, v, cf) if f else
                            text_size(d, v, cf)[0]) + int(40 * u) for lb, v, f in bits)
                cx = place_x(total)
            else:
                cx = x0
            y = c._chips_row(canvas, cx, y, max_w, bits, cf, glass(mood) + (255,), (255, 255, 255),
                             int(14 * u), int(6 * u))
            d = ImageDraw.Draw(canvas)
    if part == "top":
        return y
    if part == "bottom":
        y -= int((26 if not compact else 16) * u)
    # benefits
    y += int((26 if not compact else 16) * u)
    bf = c.fonts.get(int((31 if not compact else 27) * u))
    icon = int(bf.size * 1.15)
    benefits = default_benefits(p)
    if centred:
        # one row of pills
        pill_h = icon + int(14 * u)
        widths = [icon + int(10 * u) + text_size(d, b, bf)[0] + int(30 * u) for b in benefits]
        gap = int(12 * u)
        while sum(widths) + gap * (len(widths) - 1) > max_w and bf.size > 14:
            bf = c.fonts.get(bf.size - 1)
            icon = int(bf.size * 1.15)
            pill_h = icon + int(14 * u)
            widths = [icon + int(10 * u) + text_size(d, b, bf)[0] + int(30 * u) for b in benefits]
        bx = place_x(sum(widths) + gap * (len(widths) - 1))
        for b, w in zip(benefits, widths):
            d.rounded_rectangle((bx, y, bx + w, y + pill_h), radius=pill_h // 2, fill=glass(mood) + (255,))
            check_icon(d, bx + int(8 * u), y + (pill_h - icon) // 2, icon, accent + (255,), readable_on(accent))
            d.text((bx + int(8 * u) + icon + int(10 * u), y + (pill_h - bf.size) // 2 - int(bf.size * 0.1)), b,
                   font=bf, fill=(255, 255, 255))
            bx += w + gap
        y += pill_h
    else:
        for b in benefits:
            line = b
            while text_size(d, line, bf)[0] > max_w - icon - int(16 * u) and len(line) > 4:
                line = line[:-2].rstrip() + "…" if not line.endswith("…") else line[:-2] + "…"
            check_icon(d, x0, y + int(bf.size * 0.02), icon, accent + (255,), readable_on(accent))
            d.text((x0 + icon + int(16 * u), y + int(bf.size * 0.08)), line, font=bf, fill=(255, 255, 255))
            y += int(icon * 1.45)
    # order button
    btn, number = _cta_text(c)
    y += int((24 if not compact else 18) * u)
    ff = c.fonts.get(int(32 * u))
    tw, th = text_size(d, btn, ff)
    padx, pady = int(34 * u), int(17 * u)
    bw, bh = tw + padx * 2 + int(40 * u), th + pady * 2
    while bw > max_w and ff.size > 14:
        ff = c.fonts.get(ff.size - 2)
        tw, th = text_size(d, btn, ff)
        bw, bh = tw + padx * 2 + int(40 * u), th + pady * 2
    bx = place_x(bw)
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((bx + 4, y + 10, bx + bw + 4, y + bh + 10), radius=bh // 2,
                                         fill=(0, 0, 0, 110))
    canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(max(4, int(10 * u)))))
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((bx, y, bx + bw, y + bh), radius=bh // 2, fill=accent + (255,))
    d.rounded_rectangle((bx + 3, y + 3, bx + bw - 3, y + bh // 2), radius=bh // 2,
                        fill=mix(accent, (255, 255, 255), 0.25) + (90,))
    bb = d.textbbox((0, 0), btn, font=ff)
    fg = readable_on(accent)
    d.text((bx + padx - bb[0], y + (bh - th) // 2 - bb[1]), btn, font=ff, fill=fg)
    # arrow
    ax = bx + padx + tw + int(14 * u)
    ay = y + bh // 2
    s = int(11 * u)
    d.line([(ax, ay), (ax + 2 * s, ay)], fill=fg, width=max(2, int(4 * u)))
    d.line([(ax + s, ay - s), (ax + 2 * s, ay), (ax + s, ay + s)], fill=fg, width=max(2, int(4 * u)))
    y += bh
    if number:
        nf = c.fonts.get(int(26 * u))
        y += int(12 * u)
        nw = text_size(d, number, nf)[0]
        d.text((place_x(nw), y), number, font=nf, fill=(255, 255, 255))
        y += int(34 * u)
    return y


def _slim_footer(c: "AdComposer", canvas: Image.Image, mood: tuple, h: int) -> None:
    from .media_studio import fit_text, text_size
    W, H = canvas.size
    d = ImageDraw.Draw(canvas)
    band = Image.new("RGBA", (W, h), mix(deep_tone(mood), (0, 0, 0), 0.45) + (225,))
    canvas.alpha_composite(band, (0, H - h))
    d.rectangle((0, H - h, W, H - h + max(2, h // 22)), fill=c.accent + (255,))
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
        tw, th = text_size(d, lines[0], font)
        bb = d.textbbox((0, 0), lines[0], font=font)
        d.text(((W - tw) // 2 - bb[0], H - h + (h - th) // 2 - bb[1] + 1), lines[0], font=font,
               fill=(235, 238, 244))


def _header(c: "AdComposer", canvas: Image.Image, p: ProductData, m: int, h: int, y: int,
            mood: tuple = (30, 60, 120)) -> None:
    from .media_studio import text_size
    W = canvas.width
    u = min(canvas.size) / 1080
    c._brand_mark(canvas, m, y, h, (255, 255, 255))
    d = ImageDraw.Draw(canvas)
    cat = p.category.upper()
    cf = c.fonts.get(int(22 * u))
    cw, _ = text_size(d, cat, cf)
    c._chip(d, (W - m - cw - int(32 * u), y + int(h * 0.2)), cat, cf, glass(mood) + (255,), (255, 255, 255),
            int(16 * u), int(8 * u))


def compose_commercial(c: "AdComposer", p: ProductData, cutout: Image.Image | None,
                       size: tuple[int, int]) -> Image.Image:
    """Free design: product on a lit podium in its colour mood, headline, benefits and order button."""
    from .media_studio import draw_package_mockup, draw_sample_dish, trim_transparent
    W, H = size
    u = min(W, H) / 1080
    m = int(W * 0.055)
    landscape = W / H > 1.3
    portrait = H > W * 1.1
    tall = H >= W * 1.6
    mood = mood_colour(p, cutout, c.secondary)
    powder = powder_rgb(p)
    footer_h = int(H * (0.075 if not landscape else 0.09))
    if portrait:
        top_box = (m, int(H * 0.11), W - m, int(H * 0.4))
        top_h = text_height(c, (W, H), p, top_box, mood, "top", centred=True, compact=not tall)
        bot_h = text_height(c, (W, H), p, (m, 0, W - m, H), mood, "bottom", centred=True, compact=not tall)
        st_top = top_box[1] + top_h + int(H * 0.02)
        st_bot = H - footer_h - bot_h - int(H * 0.03)
        stage = (int(W * 0.08), st_top, int(W * 0.92), st_bot)
        focus = (0.5, (st_top + st_bot) / 2 / H)
    elif landscape:
        stage = (int(W * 0.5), int(H * 0.14), int(W * 0.97), H - footer_h - int(H * 0.03))
        focus = (0.73, 0.52)
    else:
        stage = (int(W * 0.47), int(H * 0.15), int(W * 0.98), H - footer_h - int(H * 0.02))
        focus = (0.72, 0.5)
    canvas = commercial_background((W, H), mood, focus)
    # ---- product
    is_mockup = cutout is None
    if is_mockup:
        logo = c._logo(90) if c.brand.get("logo_path") else None
        prod = draw_package_mockup(p, c.brand, c.fonts, 1100, c.primary, c.secondary, logo)
    else:
        prod = trim_transparent(cutout.convert("RGBA"))
    sl, st, sr, sb = stage
    sw, sh = sr - sl, sb - st
    pod_w = int(min(sw * (0.82 if not portrait else 0.7), sh * 0.62))
    podium, top_c = draw_podium(pod_w, mix(mood, (255, 255, 255), 0.72))
    pod_x = sl + (sw - podium.width) // 2
    pod_y = sb - podium.height
    surface_y = pod_y + top_c          # centre of the podium top
    avail_h = surface_y - st
    scale = min(pod_w * 0.78 / prod.width, avail_h * 0.98 / prod.height)
    prod = prod.resize((max(1, int(prod.width * scale)), max(1, int(prod.height * scale))),
                       Image.Resampling.LANCZOS)
    px = sl + (sw - prod.width) // 2
    py = surface_y + int(pod_w * 0.03) - prod.height
    # glow behind the product
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gr = int(max(prod.width, prod.height) * 0.62)
    gcx, gcy = px + prod.width // 2, py + prod.height // 2
    gd.ellipse((gcx - gr, gcy - gr, gcx + gr, gcy + gr), fill=mix(mood, (255, 255, 255), 0.75) + (150,))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(int(90 * u))))
    canvas.alpha_composite(podium, (pod_x, pod_y))
    if p.is_single_chemical and not is_liquid(p) and appearance_rgb(p):
        floating_particles(canvas, (sl, st, sr, surface_y), powder)
    # contact shadow on the podium top
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((px + prod.width * 0.08, py + prod.height - prod.width * 0.07,
                                    px + prod.width * 0.92, py + prod.height + prod.width * 0.05),
                                   fill=(0, 0, 0, 120))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(max(6, prod.width // 22))))
    # rim light: a thin bright edge from the spotlight
    alpha = prod.getchannel("A")
    rim = Image.new("RGBA", prod.size, (255, 255, 255, 0))
    edge = alpha.filter(ImageFilter.FIND_EDGES).filter(ImageFilter.GaussianBlur(2)).point(lambda v: min(90, v))
    rim.putalpha(edge)
    canvas.alpha_composite(prod, (px, py))
    canvas.alpha_composite(rim, (px, py))
    # powder in a glass dish on the podium, and specks floating around
    if p.is_single_chemical and not is_liquid(p):
        dish = draw_sample_dish(int(pod_w * 0.34), powder)
        dx = pod_x + int(podium.width * 0.06)
        dy = surface_y + int(pod_w * 0.06) - dish.height
        canvas.alpha_composite(dish, (dx, dy))
    # ---- text
    head_h = int(H * (0.07 if portrait else 0.085))
    _header(c, canvas, p, m, head_h, int(H * 0.035), mood)
    if portrait:
        _text_block(c, canvas, p, top_box, mood, centred=True, compact=not tall, part="top")
        _text_block(c, canvas, p, (m, st_bot, W - m, H - footer_h - int(H * 0.025)), mood, centred=True,
                    compact=True, part="bottom", bottom_align=True)
    elif landscape:
        _text_block(c, canvas, p, (m, int(H * 0.17), int(W * 0.5), H - footer_h - int(H * 0.02)), mood,
                    compact=True, middle=True)
    else:
        _text_block(c, canvas, p, (m, int(H * 0.15), int(W * 0.5), H - footer_h - int(H * 0.02)), mood,
                    middle=True)
    _slim_footer(c, canvas, mood, footer_h)
    return canvas


def compose_ai_scene(c: "AdComposer", p: ProductData, scene: Image.Image, size: tuple[int, int],
                     cutout: Image.Image | None = None) -> Image.Image:
    """An AI-made commercial photo fills the ad; the headline block sits on a soft colour fade on the
    side the prompt asked the AI to leave empty."""
    from .media_studio import cover_crop, vertical_fade
    W, H = size
    portrait = H > W * 1.1
    tall = H >= W * 1.6
    landscape = W / H > 1.3
    m = int(W * 0.055)
    mood = mood_colour(p, cutout, c.secondary)
    deep = deep_tone(mood)
    footer_h = int(H * (0.075 if not landscape else 0.09))
    if portrait:
        # heading on top, the product part of the scene in the middle, selling points and button below
        top_box = (m, int(H * 0.11), W - m, int(H * 0.4))
        top_h = text_height(c, (W, H), p, top_box, mood, "top", centred=True, compact=not tall)
        bot_h = text_height(c, (W, H), p, (m, 0, W - m, H), mood, "bottom", centred=True, compact=not tall)
        area_top = top_box[1] + top_h - int(H * 0.02)
        area_h = H - footer_h - area_top
        canvas = Image.new("RGBA", (W, H), deep + (255,))
        canvas.paste(cover_crop(scene.convert("RGB"), (W, area_h), (0.72, 0.55)), (0, area_top))
        a0, a1 = area_top / H, (area_top + int(H * 0.08)) / H
        canvas.alpha_composite(vertical_fade((W, H), deep, 255, 0, a0, a1))
        b0 = (H - footer_h - bot_h - int(H * 0.09)) / H
        canvas.alpha_composite(vertical_fade((W, H), deep, 0, 225, b0, (H - footer_h - bot_h + int(H * 0.01)) / H))
        _header(c, canvas, p, m, int(H * 0.07), int(H * 0.035), mood)
        _text_block(c, canvas, p, top_box, mood, centred=True, compact=not tall, part="top")
        _text_block(c, canvas, p, (m, H - footer_h - bot_h - int(H * 0.04), W - m, H - footer_h - int(H * 0.025)),
                    mood, centred=True, compact=not tall, part="bottom", bottom_align=True)
    else:
        # the prompt keeps the product on the right; fade the left for the text
        canvas = cover_crop(scene.convert("RGB"), (W, H), (0.62, 0.5)).convert("RGBA")
        grad = Image.linear_gradient("L").rotate(-90, expand=True).resize((W, H))  # 255 left -> 0 right
        mask = grad.point(lambda v: int(min(255, max(0, (v - 70) * 1.55))))
        layer = Image.new("RGBA", (W, H), deep + (255,))
        layer.putalpha(mask.point(lambda v: int(v * 0.93)))
        canvas.alpha_composite(layer)
        canvas.alpha_composite(vertical_fade((W, H), deep, 150, 0, 0.0, 0.16))
        head_h = int(H * 0.085)
        _header(c, canvas, p, m, head_h, int(H * 0.035), mood)
        top = int(H * (0.2 if landscape else 0.16))
        _text_block(c, canvas, p, (m, top, int(W * 0.48), H - footer_h - int(H * 0.02)), mood,
                    compact=landscape, middle=True)
    _slim_footer(c, canvas, mood, footer_h)
    return canvas


__all__ = ["compose_commercial", "compose_ai_scene", "mood_colour", "appearance_rgb", "default_headline",
           "default_benefits", "dominant_colour", "parse_hex", "powder_rgb", "is_liquid"]
