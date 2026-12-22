"""Product image search/download, background removal and commercial ad composition."""
from __future__ import annotations

import io
import json
import os
import platform
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .config import ASSETS_DIR, resolve_path
from .models import ProductData
from .utils import CancelledError, get_logger

log = get_logger("media")

AD_SIZES = {
    "1080x1080": (1080, 1080),   # Facebook/Instagram square
    "1080x1350": (1080, 1350),   # Facebook/Instagram portrait
    "1200x628": (1200, 628),     # Facebook link/landscape
    "1080x1920": (1080, 1920),   # Stories / Reels
}

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# =============================================================== colours
def hex_to_rgb(value: str, default: tuple = (11, 61, 145)) -> tuple[int, int, int]:
    v = (value or "").strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    try:
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except (ValueError, IndexError):
        return default


def shade(rgb: tuple, factor: float) -> tuple[int, int, int]:
    """factor < 1 darkens, > 1 lightens."""
    if factor <= 1:
        return tuple(max(0, int(c * factor)) for c in rgb)  # type: ignore[return-value]
    return tuple(min(255, int(c + (255 - c) * (factor - 1))) for c in rgb)  # type: ignore[return-value]


def luminance(rgb: tuple) -> float:
    r, g, b = (c / 255 for c in rgb[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def readable_on(rgb: tuple) -> tuple[int, int, int]:
    return (20, 24, 31) if luminance(rgb) > 0.6 else (255, 255, 255)


# ================================================================= fonts
class FontManager:
    """Finds a usable bold/regular TrueType font on Windows, Linux and macOS."""

    BOLD_CANDIDATES = [
        "C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
    ]
    REGULAR_CANDIDATES = [
        "C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf",
    ]

    def __init__(self, custom_font: str = ""):
        self._cache: dict[tuple[str, int], Any] = {}
        fonts_dir = ASSETS_DIR / "fonts"
        bundled = sorted(fonts_dir.glob("*.ttf")) + sorted(fonts_dir.glob("*.otf")) if fonts_dir.exists() else []
        bundled_bold = [str(p) for p in bundled if "bold" in p.name.lower()]
        bundled_reg = [str(p) for p in bundled if "bold" not in p.name.lower()]
        custom = str(resolve_path(custom_font)) if custom_font else ""
        self.bold_path = self._first([custom] + bundled_bold + self.BOLD_CANDIDATES)
        self.regular_path = self._first(bundled_reg + self.REGULAR_CANDIDATES) or self.bold_path
        if not self.bold_path:
            self.bold_path = self.regular_path
        if not self.bold_path:
            log.warning("No TrueType font found; using Pillow's built-in font. "
                        "Put a .ttf file in assets/fonts for better results.")

    @staticmethod
    def _first(paths: Iterable[str]) -> str:
        for p in paths:
            if p and os.path.isfile(p):
                return p
        return ""

    def get(self, size: int, bold: bool = True):
        size = max(8, int(size))
        path = self.bold_path if bold else self.regular_path
        key = (path, size)
        if key not in self._cache:
            if path:
                self._cache[key] = ImageFont.truetype(path, size)
            else:
                self._cache[key] = ImageFont.load_default(size=size)
        return self._cache[key]


def text_size(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int]:
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0], box[3] - box[1]


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words = (text or "").split()
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if text_size(draw, trial, font)[0] <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def fit_text(draw, text: str, fonts: FontManager, max_width: int, max_height: int,
             max_size: int, min_size: int = 14, max_lines: int = 2, bold: bool = True):
    """Largest font size where ``text`` wraps into <= max_lines within the box."""
    size = max_size
    while size >= min_size:
        font = fonts.get(size, bold)
        lines = wrap_text(draw, text, font, max_width)
        line_h = int(size * 1.18)
        if len(lines) <= max_lines and line_h * len(lines) <= max_height \
                and all(text_size(draw, ln, font)[0] <= max_width for ln in lines):
            return font, lines, line_h
        size -= 2
    font = fonts.get(min_size, bold)
    lines = wrap_text(draw, text, font, max_width)[:max_lines]
    if lines:
        last = lines[-1]
        while last and text_size(draw, last + "…", font)[0] > max_width:
            last = last[:-1]
        lines[-1] = last + "…" if last != lines[-1] else last
    return font, lines, int(min_size * 1.18)


# ========================================================= image search
@dataclass
class ImageCandidate:
    url: str
    width: int = 0
    height: int = 0
    title: str = ""
    source: str = ""

    def score(self) -> float:
        if not self.width or not self.height:
            return 0.5
        ratio = self.width / self.height
        squareness = 1 - min(abs(1 - ratio), 1)
        size_score = min(self.width * self.height, 1600 * 1600) / (1600 * 1600)
        return squareness * 0.6 + size_score * 0.4


class ImageSearcher:
    """Searches the web (DuckDuckGo via the ddgs package) and downloads a clean product photo."""

    def __init__(self, cfg: dict, search_fn: Callable[..., list[dict]] | None = None,
                 http_get: Callable[..., Any] | None = None):
        self.cfg = cfg
        self._search_fn = search_fn
        self._http_get = http_get

    def _search(self, query: str) -> list[dict]:
        if self._search_fn:
            return self._search_fn(query)
        kwargs = dict(region=self.cfg.get("region", "wt-wt"),
                      safesearch=self.cfg.get("safesearch", "on"),
                      max_results=int(self.cfg.get("max_results", 15)))
        try:
            from ddgs import DDGS  # new package name
        except ImportError:  # pragma: no cover - older installs
            from duckduckgo_search import DDGS  # type: ignore
        with DDGS() as ddgs:
            try:
                return list(ddgs.images(query, backend="duckduckgo", **kwargs))
            except TypeError:  # older ddgs without the backend kwarg
                return list(ddgs.images(query, **kwargs))
            except Exception as exc:  # backend blocked/broken – retry with the default backend
                log.warning("DuckDuckGo backend failed (%s) – retrying with the default backend.", exc)
                return list(ddgs.images(query, **kwargs))

    def build_query(self, product: ProductData) -> str:
        suffix = self.cfg.get("query_suffix", "")
        cat = "" if product.category == "General Product" else product.category.lower()
        return " ".join(x for x in [product.product_name, cat, suffix] if x).strip()

    def candidates(self, product: ProductData) -> list[ImageCandidate]:
        query = self.build_query(product)
        log.info("Searching images: %s", query)
        results = self._search(query)
        cands: list[ImageCandidate] = []
        for r in results or []:
            url = r.get("image") or r.get("url")
            if not url or not str(url).startswith(("http://", "https://")):
                continue
            try:
                w, h = int(r.get("width") or 0), int(r.get("height") or 0)
            except (TypeError, ValueError):
                w = h = 0
            min_w, min_h = int(self.cfg.get("min_width", 400)), int(self.cfg.get("min_height", 400))
            if (w and w < min_w) or (h and h < min_h):
                continue
            cands.append(ImageCandidate(url=str(url), width=w, height=h,
                                        title=str(r.get("title", "")), source=str(r.get("source", ""))))
        cands.sort(key=lambda c: c.score(), reverse=True)
        return cands

    def _get(self, url: str):
        if self._http_get:
            return self._http_get(url)
        import requests
        return requests.get(url, timeout=float(self.cfg.get("download_timeout_seconds", 15)),
                            headers={"User-Agent": USER_AGENT}, stream=True)

    def download_valid(self, url: str, dest: Path) -> Path | None:
        try:
            resp = self._get(url)
            if getattr(resp, "status_code", 200) != 200:
                return None
            ctype = (getattr(resp, "headers", {}) or {}).get("Content-Type", "image/")
            if "image" not in ctype.lower():
                return None
            data = resp.content
            if not data or len(data) > 15 * 1024 * 1024:
                return None
            img = Image.open(io.BytesIO(data))
            img.load()
            img = ImageOps.exif_transpose(img)
            if img.width < int(self.cfg.get("min_width", 400)) or img.height < int(self.cfg.get("min_height", 400)):
                return None
            ratio = img.width / img.height
            if ratio < 0.4 or ratio > 2.5:
                return None
            if img.mode in ("P", "LA", "L", "CMYK", "I;16", "I"):
                img = img.convert("RGBA")
            dest.parent.mkdir(parents=True, exist_ok=True)
            out = dest.with_suffix(".png")
            img.save(out, "PNG")
            return out
        except Exception as exc:  # network errors, bad images, etc.
            log.debug("Skipping image %s: %s", url, exc)
            return None

    def find_and_download(self, product: ProductData, dest_dir: Path, *, tries: int = 6,
                          stop_event: threading.Event | None = None,
                          accept: Callable[[Path], bool] | None = None) -> Path | None:
        try:
            cands = self.candidates(product)
        except Exception as exc:
            log.warning("Image search failed for %s: %s", product.product_name, exc)
            return None
        for i, cand in enumerate(cands[:tries]):
            if stop_event is not None and stop_event.is_set():
                raise CancelledError("stopped by user")
            path = self.download_valid(cand.url, dest_dir / f"source_{i}")
            if path and accept is not None and not accept(path):
                continue
            if path:
                log.info("Picked product image %dx%d from %s", cand.width, cand.height, cand.source or cand.url[:60])
                return path
        log.warning("No usable image found for %s", product.product_name)
        return None


# ===================================================== background removal
class BackgroundRemover:
    """rembg when installed (AI cut-out); otherwise a plain near-white background removal."""

    _session = None
    _lock = threading.Lock()

    def __init__(self, enabled: bool = True, model: str = "u2net"):
        self.enabled = enabled
        self.model = model

    def remove(self, img: Image.Image) -> Image.Image:
        img = img.convert("RGBA")
        if not self.enabled:
            return img
        if img.getchannel("A").getextrema()[0] < 250:
            return trim_transparent(img)  # already has transparency
        try:
            out = self._rembg(img)
            if out is not None and _alpha_coverage(out) > 0.03:
                return trim_transparent(out)
        except Exception as exc:
            log.warning("rembg background removal failed (%s); using simple white-background removal.", exc)
        return trim_transparent(remove_plain_background(img))

    def _rembg(self, img: Image.Image) -> Image.Image | None:
        try:
            import rembg  # heavy optional dependency
        except ImportError:
            log.info("rembg is not installed; using simple background removal.")
            return None
        with BackgroundRemover._lock:
            if BackgroundRemover._session is None:
                BackgroundRemover._session = rembg.new_session(self.model)
            session = BackgroundRemover._session
        result = rembg.remove(img, session=session)
        if isinstance(result, bytes):
            result = Image.open(io.BytesIO(result))
        return result.convert("RGBA")


def _alpha_coverage(img: Image.Image) -> float:
    alpha = img.getchannel("A").point(lambda a: 255 if a > 32 else 0)
    hist = alpha.histogram()
    return hist[255] / max(1, img.width * img.height)


def remove_plain_background(img: Image.Image, tolerance: int = 28) -> Image.Image:
    """Flood-fill from the borders and make the near-uniform background transparent."""
    rgba = img.convert("RGBA")
    rgb = rgba.convert("RGB")
    w, h = rgb.size
    work = rgb.copy()
    marker = (255, 0, 254)
    seeds = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2)]
    for s in seeds:
        px = work.getpixel(s)
        if px == marker:
            continue
        if luminance(px) < 0.75:  # only remove light/plain backgrounds
            continue
        ImageDraw.floodfill(work, s, marker, thresh=tolerance)
    mask = Image.new("L", (w, h), 255)
    mpx = mask.load()
    wpx = work.load()
    for y in range(h):
        for x in range(w):
            if wpx[x, y] == marker:
                mpx[x, y] = 0
    mask = mask.filter(ImageFilter.GaussianBlur(1.2))
    rgba.putalpha(mask)
    return rgba


def trim_transparent(img: Image.Image, pad: int = 4) -> Image.Image:
    bbox = img.getchannel("A").point(lambda a: 255 if a > 12 else 0).getbbox()
    if not bbox:
        return img
    l, t, r, b = bbox
    return img.crop((max(0, l - pad), max(0, t - pad), min(img.width, r + pad), min(img.height, b + pad)))


# ======================================================== placeholder art
def draw_placeholder_package(product: ProductData, size: tuple[int, int], color: tuple,
                             fonts: FontManager) -> Image.Image:
    """A generic drum/bag illustration used when no product photo is available."""
    w, h = size
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    body = (int(w * 0.18), int(h * 0.08), int(w * 0.82), int(h * 0.95))
    is_bag = any("bag" in p.lower() or "sack" in p.lower() for p in product.standard_packaging)
    base = shade(color, 0.85)
    if is_bag:
        d.rounded_rectangle(body, radius=int(w * 0.09), fill=(236, 232, 222, 255), outline=(190, 184, 170, 255), width=4)
        for i in range(1, 6):
            y = body[1] + i * (body[3] - body[1]) // 7
            d.line((body[0] + 18, y, body[2] - 18, y), fill=(220, 214, 200, 255), width=2)
        d.polygon([(body[0] + 30, body[1]), (body[2] - 30, body[1]), (body[2] - 60, body[1] - int(h * 0.05)),
                   (body[0] + 60, body[1] - int(h * 0.05))], fill=(225, 220, 208, 255))
    else:
        d.rounded_rectangle(body, radius=int(w * 0.05), fill=base + (255,))
        for frac in (0.18, 0.5, 0.82):
            y = body[1] + int((body[3] - body[1]) * frac)
            d.rounded_rectangle((body[0] - 6, y - 7, body[2] + 6, y + 7), radius=6, fill=shade(base, 0.7) + (255,))
        d.ellipse((body[0], body[1] - 18, body[2], body[1] + 18), fill=shade(base, 1.25) + (255,))
    label = (int(w * 0.26), int(h * 0.36), int(w * 0.74), int(h * 0.66))
    d.rounded_rectangle(label, radius=12, fill=(255, 255, 255, 245))
    font, lines, lh = fit_text(d, product.product_name, fonts, label[2] - label[0] - 24,
                               label[3] - label[1] - 20, max_size=int(h * 0.07), min_size=12, max_lines=3)
    y = label[1] + ((label[3] - label[1]) - lh * len(lines)) // 2
    for ln in lines:
        tw, _ = text_size(d, ln, font)
        d.text((label[0] + (label[2] - label[0] - tw) // 2, y), ln, font=font, fill=shade(color, 0.6))
        y += lh
    return img


# ====================================================== formula drawing
def formula_width(d: ImageDraw.ImageDraw, formula: str, font) -> int:
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    return draw_formula(probe, (0, -10000), formula, font, (0, 0, 0, 0))


def draw_formula(d: ImageDraw.ImageDraw, xy: tuple[int, int], formula: str, font, fill,
                 sub_font=None) -> int:
    """Draws a formula with real subscripts (C6H8O7 -> C₆H₈O₇ look). Returns the width drawn."""
    from .chem_data import formula_tokens
    size = getattr(font, "size", 20)
    if sub_font is None:
        sub_font = font.font_variant(size=max(8, int(size * 0.64))) if hasattr(font, "font_variant") else font
    x, y = xy
    for tok, sub in formula_tokens(formula):
        if sub:
            d.text((x, y + int(size * 0.42)), tok, font=sub_font, fill=fill)
            x += text_size(d, tok, sub_font)[0] + 1
        else:
            bb = d.textbbox((0, 0), tok, font=font)
            d.text((x, y), tok, font=font, fill=fill)
            x += bb[2] + (1 if tok.isalpha() else 0)
    return x - xy[0]


# ============================================================ scenes
def cover_crop(img: Image.Image, size: tuple[int, int], focus: tuple[float, float] = (0.5, 0.5)) -> Image.Image:
    """Scale ``img`` to fill ``size`` and crop the overflow around ``focus`` (fractions)."""
    W, H = size
    scale = max(W / img.width, H / img.height)
    nw, nh = max(W, int(img.width * scale + 0.5)), max(H, int(img.height * scale + 0.5))
    big = img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = int(min(max(0, nw * focus[0] - W / 2), nw - W))
    top = int(min(max(0, nh * focus[1] - H / 2), nh - H))
    return big.crop((left, top, left + W, top + H))


def vertical_fade(size: tuple[int, int], color: tuple, top_alpha: int, bottom_alpha: int,
                  start: float = 0.0, end: float = 1.0) -> Image.Image:
    """An overlay whose alpha goes from top_alpha to bottom_alpha between start and end (fractions of H)."""
    W, H = size
    col = Image.new("L", (1, H), 0)
    px = col.load()
    for y in range(H):
        f = y / max(1, H - 1)
        if f <= start:
            a = top_alpha
        elif f >= end:
            a = bottom_alpha
        else:
            t = (f - start) / (end - start)
            t = t * t * (3 - 2 * t)
            a = top_alpha + (bottom_alpha - top_alpha) * t
        px[0, y] = int(a)
    layer = Image.new("RGBA", size, tuple(color[:3]) + (255,))
    layer.putalpha(col.resize(size))
    return layer


def studio_scene(size: tuple[int, int], tint: tuple, floor_y: float = 0.72,
                 scene_image: Image.Image | None = None) -> Image.Image:
    """A soft photo-studio / clean-warehouse backdrop with a floor, or a blurred scene photo."""
    W, H = size
    if scene_image is not None:
        bg = cover_crop(scene_image.convert("RGB"), size).filter(ImageFilter.GaussianBlur(max(2, W // 260)))
        bg = Image.blend(bg, Image.new("RGB", size, (245, 247, 250)), 0.18)
        return bg.convert("RGBA")
    wall_top = shade(tint, 1.86)
    wall_bot = shade(tint, 1.93)
    floor_top, floor_bot = (226, 229, 234), (242, 244, 247)
    fy = int(H * floor_y)
    bg = Image.new("RGB", size, wall_bot)
    wall = Image.composite(Image.new("RGB", (W, fy), wall_bot), Image.new("RGB", (W, fy), wall_top),
                           Image.linear_gradient("L").resize((W, fy)))
    floor = Image.composite(Image.new("RGB", (W, H - fy), floor_bot), Image.new("RGB", (W, H - fy), floor_top),
                            Image.linear_gradient("L").resize((W, H - fy)))
    bg.paste(wall, (0, 0))
    bg.paste(floor, (0, fy))
    # soft horizon and a window-light glow
    glow = Image.new("RGBA", size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.rectangle((0, fy - 2, W, fy + 3), fill=(190, 196, 205, 120))
    gd.ellipse((int(W * 0.15), int(-H * 0.25), int(W * 0.85), int(H * 0.55)), fill=(255, 255, 255, 120))
    bg = Image.alpha_composite(bg.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(max(4, W // 40))))
    # faint shelving silhouettes so it reads as a warehouse/lab, not a void
    sil = Image.new("RGBA", size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sil)
    shelf_col = shade(tint, 1.55) + (70,)
    for x0 in (0.02, 0.78):
        x1 = x0 + 0.2
        sd.rectangle((int(W * x0), int(H * 0.18), int(W * x1), fy), outline=shelf_col, width=max(2, W // 300))
        for k in range(1, 4):
            yy = int(H * 0.18) + k * (fy - int(H * 0.18)) // 4
            sd.line((int(W * x0), yy, int(W * x1), yy), fill=shelf_col, width=max(2, W // 300))
    bg = Image.alpha_composite(bg, sil.filter(ImageFilter.GaussianBlur(max(3, W // 160))))
    return bg


def ground_shadow(canvas: Image.Image, box: tuple[int, int, int, int], strength: int = 120) -> None:
    """Soft contact shadow under an object standing on the floor (box = object's l, t, r, b)."""
    l, t, r, b = box
    w = r - l
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.ellipse((l - w * 0.06, b - w * 0.07, r + w * 0.06, b + w * 0.06), fill=(30, 34, 40, strength))
    canvas.alpha_composite(layer.filter(ImageFilter.GaussianBlur(max(6, w // 14))))
    tight = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(tight).ellipse((l + w * 0.04, b - w * 0.025, r - w * 0.04, b + w * 0.02), fill=(20, 22, 26, 150))
    canvas.alpha_composite(tight.filter(ImageFilter.GaussianBlur(max(3, w // 40))))


def _shading_map(w: int, h: int, profile: list[tuple[float, float]]) -> Image.Image:
    """Horizontal brightness profile (x fraction -> factor 0..1.2) as an L image (128 = 1.0)."""
    row = Image.new("L", (w, 1))
    px = row.load()
    for x in range(w):
        f = x / max(1, w - 1)
        for (x0, v0), (x1, v1) in zip(profile, profile[1:]):
            if x0 <= f <= x1:
                t = (f - x0) / max(1e-6, x1 - x0)
                v = v0 + (v1 - v0) * (t * t * (3 - 2 * t))
                break
        else:
            v = profile[-1][1]
        px[x, 0] = max(0, min(255, int(v * 212)))
    return row.resize((w, h))


def _apply_shading(img: Image.Image, shade_map: Image.Image) -> Image.Image:
    """Multiply RGB by the shading map (212 = unchanged) keeping alpha."""
    r, g, b, a = img.split()
    return Image.merge("RGBA", (_mul(r, shade_map), _mul(g, shade_map), _mul(b, shade_map), a))


def _mul(ch: Image.Image, m: Image.Image) -> Image.Image:
    """ch * m / 212 (so 212 leaves the channel unchanged and higher values brighten it)."""
    from PIL import ImageChops
    base = ImageChops.multiply(ch, m.point(lambda v: min(255, int(v * 255 / 212))))
    extra = m.point(lambda v: max(0, int((v - 212) * 6)))  # gentle highlight above 1.0
    return ImageChops.add(base, ImageChops.multiply(ch, extra))


def draw_package_mockup(product: ProductData, brand: dict, fonts: "FontManager", height: int = 1100,
                        primary: tuple = (11, 61, 145), secondary: tuple = (30, 136, 229),
                        logo: Image.Image | None = None, variant: int = 0) -> Image.Image:
    """A printed sack, paper bag, drum, jar or bottle with the brand's own label, used when no photo exists.
    The package follows the product's packaging (bag / drum / jar / bottle); ``variant`` picks between a
    white woven sack and a brown paper bag so different products don't all look the same."""
    shape = package_shape(product)
    if shape == "drum":
        return _drum_mockup(product, brand, fonts, height, primary, secondary, logo)
    if shape == "jar":
        return _jar_mockup(product, brand, fonts, height, primary, secondary, logo)
    if shape == "bottle":
        return _bottle_mockup(product, brand, fonts, height, primary, secondary, logo)
    body = (214, 182, 138) if (variant % 3 == 1 and product.category in ("Food Chemical", "Agricultural Chemical",
                                                                           "General Product")) else (244, 244, 240)
    H = height
    W = int(H * 0.66)
    gus = int(W * 0.14)              # side gusset width
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    top = int(H * 0.05)
    base = body + (255,)
    import math
    bulge = W * 0.022
    pts: list[tuple[float, float]] = []
    steps = 24
    # top edge (sags a little in the middle), right side (bulges), bottom (rounded), left side
    shoulder = H * 0.075   # the filled sack pulls in towards the sewn top
    for i in range(steps + 1):
        t = i / steps
        pts.append((W * 0.09 + t * W * 0.82, top + math.sin(math.pi * t) * H * 0.01))
    for i in range(1, steps + 1):
        t = i / steps
        y = top + t * (H * 0.955 - top)
        pull = max(0.0, 1 - (y - top) / shoulder) ** 2 * W * 0.06
        pts.append((W * 0.965 - bulge + bulge * 2 * math.sin(math.pi * min(1, t * 1.1)) - t * W * 0.01 - pull, y))
    for i in range(1, steps):
        t = i / steps
        pts.append((W * 0.955 - t * W * 0.91, H * 0.955 + math.sin(math.pi * t) * H * 0.03))
    for i in range(steps, -1, -1):
        t = i / steps
        y = top + t * (H * 0.955 - top)
        pull = max(0.0, 1 - (y - top) / shoulder) ** 2 * W * 0.06
        pts.append((W * 0.035 + bulge - bulge * 2 * math.sin(math.pi * min(1, t * 1.1)) + t * W * 0.01 + pull, y))
    d.polygon(pts, fill=base)
    # folded gusset corners at the top
    d.polygon([(W * 0.09, top), (W * 0.03 + bulge, top + shoulder * 1.1), (gus, top + shoulder * 0.9)],
              fill=shade(body, 0.88) + (255,))
    d.polygon([(W * 0.91, top), (W * 0.97 - bulge, top + shoulder * 1.1), (W * 0.86, top + shoulder * 0.7)],
              fill=shade(body, 0.93) + (255,))
    # crimped, stitched top seam
    seam_h = int(H * 0.045)
    d.rounded_rectangle((int(W * 0.07), top - int(seam_h * 0.55), int(W * 0.93), top + int(seam_h * 0.45)),
                        radius=6, fill=shade(body, 0.96) + (255,))
    for x in range(int(W * 0.09), int(W * 0.9), 14):
        d.line((x, top, x + 7, top), fill=shade(body, 0.78) + (255,), width=2)
    # woven texture
    tex = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    td = ImageDraw.Draw(tex)
    for y in range(top, H, 4):
        td.line((0, y, W, y), fill=(0, 0, 0, 6))
    for x in range(0, W, 4):
        td.line((x, top, x, H), fill=(0, 0, 0, 3))
    img = Image.alpha_composite(img, Image.composite(tex, Image.new("RGBA", (W, H)), img.getchannel("A")))
    # light: gusset in shadow, front face lit softly from the left-front
    gx = gus / W
    img = _apply_shading(img, _shading_map(W, H, [(0, 0.6), (gx - 0.01, 0.76), (gx + 0.012, 0.93),
                                                   (0.42, 1.0), (0.66, 0.99), (0.9, 0.9), (1, 0.74)]))
    # soft fabric folds: big blurred light/dark patches
    folds = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    fd = ImageDraw.Draw(folds)
    fd.ellipse((int(W * 0.2), int(H * 0.86), int(W * 0.7), int(H * 1.04)), fill=(0, 0, 0, 34))
    fd.ellipse((int(W * 0.55), int(H * 0.02), int(W * 1.05), int(H * 0.2)), fill=(0, 0, 0, 26))
    fd.ellipse((int(W * 0.25), int(H * 0.06), int(W * 0.6), int(H * 0.16)), fill=(255, 255, 255, 60))
    fd.polygon([(int(W * 0.18), H), (int(W * 0.34), int(H * 0.88)), (int(W * 0.4), int(H * 0.9)),
                (int(W * 0.26), H)], fill=(0, 0, 0, 30))
    folds = folds.filter(ImageFilter.GaussianBlur(max(6, W // 30)))
    img = Image.alpha_composite(img, Image.composite(folds, Image.new("RGBA", (W, H)), img.getchannel("A")))
    d = ImageDraw.Draw(img)
    d.line((gus, top + int(H * 0.025), gus + 3, int(H * 0.95)), fill=shade(body, 0.84) + (255,), width=3)
    # vertical text on the gusset
    side_txt = f"{product.product_name.upper()}  •  {_net_weight(product)}"
    sf = fonts.get(max(12, int(gus * 0.42)))
    tw, th = text_size(d, side_txt, sf)
    strip = Image.new("RGBA", (tw + 10, th + 12), (0, 0, 0, 0))
    ImageDraw.Draw(strip).text((5, 0), side_txt, font=sf, fill=shade(primary, 0.8) + (235,))
    strip = strip.rotate(-90, expand=True)
    if strip.height > H * 0.8:
        strip.thumbnail((gus, int(H * 0.8)))
    img.alpha_composite(strip, (max(0, (gus - strip.width) // 2), int(H * 0.12)))
    # printed front label
    label = _print_label(product, brand, fonts, (W - gus - int(W * 0.08), int(H * 0.82)), primary, secondary, logo)
    img.alpha_composite(label, (gus + int(W * 0.05), int(H * 0.11)))
    return img


def package_shape(product: ProductData) -> str:
    """bag | drum | jar | bottle, from the product's packaging and look."""
    pack = " ".join(product.standard_packaging).lower()
    look = (product.appearance or "").lower()
    liquid = any(w in look for w in ("liquid", "oil", "solution", "syrup")) and "powder" not in look
    big = re.search(r"\b(2[0-9]|[3-9][0-9]|[1-9][0-9]{2,})\s*(kg|l|ltr|litre|liter)\b", pack)
    if any(w in pack for w in ("bottle", "jerrican", "jerry can", "ml")) or (liquid and not big and "drum" not in pack):
        return "bottle"
    if "drum" in pack and "bag" not in pack or (liquid and "bag" not in pack):
        return "drum"
    if any(w in pack for w in ("jar", "tub", "pail", "bucket", "container")) or (
            product.category == "Cosmetic Chemical" and pack and not big and "bag" not in pack):
        return "jar"
    return "bag"


def _jar_mockup(product, brand, fonts, height, primary, secondary, logo) -> Image.Image:
    """A wide plastic tub with a coloured screw lid and a wrap-around label."""
    H = height
    W = int(H * 0.82)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lid_h, eh = int(H * 0.2), int(H * 0.09)
    body_top = lid_h - eh // 2
    d.rounded_rectangle((int(W * 0.02), body_top, int(W * 0.98), H - eh // 2), radius=int(W * 0.05),
                        fill=(248, 248, 246, 255))
    d.ellipse((int(W * 0.02), H - eh, int(W * 0.98), H - 1), fill=(240, 240, 238, 255))
    lid = shade(primary, 1.05)
    d.rounded_rectangle((0, eh // 2, W, lid_h), radius=int(W * 0.04), fill=lid + (255,))
    for x in range(int(W * 0.03), W - int(W * 0.03), max(6, W // 60)):
        d.line((x, eh, x, lid_h - 6), fill=shade(lid, 0.82) + (255,), width=2)
    d.ellipse((0, 0, W, eh), fill=shade(lid, 1.25) + (255,))
    img = _apply_shading(img, _shading_map(W, H, [(0, 0.62), (0.28, 1.0), (0.42, 1.1), (0.78, 0.9), (1, 0.62)]))
    lw, lh = int(W * 0.76), int(H * 0.62)
    band = Image.new("RGBA", (W, lh + int(H * 0.04)), (0, 0, 0, 0))
    ImageDraw.Draw(band).rectangle((int(W * 0.04), 0, int(W * 0.96), band.height), fill=secondary[:3] + (40,))
    img.alpha_composite(band, (0, lid_h + int(H * 0.04)))
    label = _print_label(product, brand, fonts, (lw, lh), primary, secondary, logo)
    img.alpha_composite(label, ((W - lw) // 2, lid_h + int(H * 0.06)))
    return img


def _bottle_mockup(product, brand, fonts, height, primary, secondary, logo) -> Image.Image:
    """A plastic bottle / jerrican shape for liquids."""
    H = height
    W = int(H * 0.5)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cap_w, cap_h = int(W * 0.34), int(H * 0.09)
    neck_h = int(H * 0.05)
    shoulder = int(H * 0.12)
    top = cap_h + neck_h
    body = (246, 247, 248)
    d.rounded_rectangle(((W - cap_w) // 2, 0, (W + cap_w) // 2, cap_h), radius=int(cap_w * 0.12),
                        fill=shade(primary, 1.05) + (255,))
    for x in range((W - cap_w) // 2 + 6, (W + cap_w) // 2 - 4, max(5, cap_w // 14)):
        d.line((x, 4, x, cap_h - 4), fill=shade(primary, 0.8) + (255,), width=2)
    nw = int(cap_w * 0.86)
    d.rectangle(((W - nw) // 2, cap_h - 2, (W + nw) // 2, top + 4), fill=shade(body, 0.95) + (255,))
    d.polygon([((W - nw) // 2, top), ((W + nw) // 2, top), (W, top + shoulder), (0, top + shoulder)],
              fill=body + (255,))
    d.rounded_rectangle((0, top + shoulder - 4, W, H - 2), radius=int(W * 0.08), fill=body + (255,))
    img = _apply_shading(img, _shading_map(W, H, [(0, 0.6), (0.25, 1.0), (0.4, 1.12), (0.8, 0.88), (1, 0.6)]))
    lw, lh = int(W * 0.84), int(H * 0.56)
    label = _print_label(product, brand, fonts, (lw, lh), primary, secondary, logo)
    plate = Image.new("RGBA", (W, lh + int(H * 0.05)), (0, 0, 0, 0))
    ImageDraw.Draw(plate).rectangle((0, 0, W, plate.height), fill=secondary[:3] + (55,))
    img.alpha_composite(plate, (0, top + shoulder + int(H * 0.04)))
    img.alpha_composite(label, ((W - lw) // 2, top + shoulder + int(H * 0.065)))
    return img


def _net_weight(product: ProductData) -> str:
    for p in product.standard_packaging:
        m = re.search(r"(\d+(?:\.\d+)?)\s*(kg|g|l|ltr|litre|liter)\b", p, re.I)
        if m:
            return f"{m.group(1)} {m.group(2).lower().replace('ltr', 'L').replace('litre', 'L').replace('liter', 'L')}"
    return "25 kg"


def _print_label(product: ProductData, brand: dict, fonts: "FontManager", size: tuple[int, int],
                 primary: tuple, secondary: tuple, logo: Image.Image | None) -> Image.Image:
    w, h = size
    lab = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(lab)
    dark = shade(primary, 0.55)
    ink = (52, 60, 72)
    y = 0
    lh = int(h * 0.075)
    if logo is not None:
        lg = logo.copy()
        lg.thumbnail((lh * 3, lh), Image.Resampling.LANCZOS)
        lab.alpha_composite(lg, (0, y))
        lx = lg.width + int(w * 0.04)
    else:
        lx = 0
    company = brand.get("company_name") or ""
    cfont, clines, clh = fit_text(d, company.upper(), fonts, w - lx, lh, max_size=int(lh * 0.62), min_size=10,
                                  max_lines=2)
    cy = y + (lh - clh * len(clines)) // 2
    for ln in clines:
        d.text((lx, cy), ln, font=cfont, fill=dark)
        cy += clh
    y += lh + int(h * 0.07)
    # product name (big), grade/variant line
    name = re.sub(r"\s*\(.*?\)\s*", " ", product.product_name).strip()
    variant = " ".join(re.findall(r"\((.*?)\)", product.product_name))
    nfont, nlines, nlh = fit_text(d, name.upper(), fonts, w, int(h * 0.26), max_size=int(h * 0.12),
                                  min_size=14, max_lines=2)
    for ln in nlines:
        d.text((0, y), ln, font=nfont, fill=dark)
        y += nlh
    if variant:
        vfont, vl, vlh = fit_text(d, variant.upper(), fonts, w, int(h * 0.08), max_size=int(h * 0.07), min_size=12,
                                  max_lines=1)
        d.text((0, y), vl[0], font=vfont, fill=secondary)
        y += vlh
    y += int(h * 0.02)
    grades = " • ".join(g.upper() for g in product.grades_available[:3]) or product.category.upper()
    gfont, gl, glh = fit_text(d, grades, fonts, w, int(h * 0.05), max_size=int(h * 0.042), min_size=10, max_lines=1)
    d.text((0, y), gl[0] if gl else grades, font=gfont, fill=ink)
    y += glh + int(h * 0.012)
    d.line((0, y, int(w * 0.92), y), fill=secondary, width=max(2, h // 300))
    y += int(h * 0.04)
    # specs
    sfont = fonts.get(int(h * 0.04), bold=False)
    rows: list[tuple[str, str, bool]] = []
    if product.cas_number not in ("", "N/A"):
        rows.append(("CAS No.", product.cas_number, False))
    if product.chemical_formula not in ("", "N/A"):
        rows.append(("Formula", product.chemical_formula, True))
    if product.molecular_weight:
        rows.append(("Mol. Wt.", product.molecular_weight, False))
    rows.append(("Net Wt.", _net_weight(product), False))
    for k, v, is_formula in rows:
        d.text((0, y), f"{k}: ", font=sfont, fill=ink)
        kx = text_size(d, f"{k}: ", sfont)[0] + int(h * 0.006)
        if is_formula:
            draw_formula(d, (kx, y), v, sfont, ink)
        else:
            d.text((kx, y), v, font=sfont, fill=ink)
        y += int(h * 0.058)
    y = int(h * 0.92)
    foot = f"Wholesale supply • {brand.get('address') or 'Mitford, Dhaka'}"
    ffont, fl, _ = fit_text(d, foot, fonts, w, int(h * 0.05), max_size=int(h * 0.03), min_size=9, max_lines=1,
                            bold=False)
    if fl:
        d.text((0, y), fl[0], font=ffont, fill=(110, 118, 128))
    return lab


def _drum_mockup(product, brand, fonts, height, primary, secondary, logo) -> Image.Image:
    H = height
    W = int(H * 0.68)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    body_col = shade(secondary, 0.9) + (255,)
    rim = int(H * 0.05)
    d.rounded_rectangle((0, rim // 2, W, H - 4), radius=int(W * 0.06), fill=body_col)
    for frac in (0.3, 0.68):
        yy = int(H * frac)
        d.rounded_rectangle((-2, yy - 9, W + 2, yy + 9), radius=8, fill=shade(secondary, 0.72) + (255,))
    d.ellipse((0, 0, W, rim), fill=shade(secondary, 1.15) + (255,))
    d.ellipse((int(W * 0.62), int(rim * 0.25), int(W * 0.76), int(rim * 0.75)), fill=shade(secondary, 0.6) + (255,))
    img = _apply_shading(img, _shading_map(W, H, [(0, 0.55), (0.3, 1.0), (0.42, 1.12), (0.75, 0.9), (1, 0.6)]))
    lw, lh = int(W * 0.7), int(H * 0.34)
    plate = Image.new("RGBA", (lw + 40, lh + 40), (0, 0, 0, 0))
    ImageDraw.Draw(plate).rounded_rectangle((0, 0, lw + 39, lh + 39), radius=14, fill=(250, 250, 247, 255))
    label = _print_label(product, brand, fonts, (lw, int(lh * 1.0)), primary, secondary, logo)
    label = label.resize((lw, lh), Image.Resampling.LANCZOS) if label.size != (lw, lh) else label
    plate.alpha_composite(label, (20, 20))
    img.alpha_composite(plate, ((W - plate.width) // 2, int(H * 0.33)))
    return img


def draw_sample_dish(width: int, powder: tuple = (250, 250, 250)) -> Image.Image:
    """A small glass dish with a heap of white product, placed in front of the package."""
    w = width
    h = int(w * 0.42)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((0, int(h * 0.25), w, h - 2), fill=(215, 225, 232, 150), outline=(180, 196, 206, 230), width=3)
    d.ellipse((int(w * 0.05), int(h * 0.3), int(w * 0.95), int(h * 0.9)), fill=(232, 238, 242, 120))
    heap = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    hd = ImageDraw.Draw(heap)
    # a low mound: half-ellipse dome sitting on a flat ellipse base
    hd.ellipse((int(w * 0.14), int(h * 0.42), int(w * 0.86), int(h * 0.8)), fill=powder + (255,))
    hd.chord((int(w * 0.14), int(h * 0.0), int(w * 0.86), int(h * 1.2)), 180, 360, fill=powder + (255,))
    shade_v = Image.linear_gradient("L").resize((w, h)).point(lambda v: 225 - v // 6)
    heap = _apply_shading(heap, _shading_map(w, h, [(0, 0.88), (0.38, 1.0), (1, 0.86)]))
    heap = _apply_shading(heap, shade_v)
    grain = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grain)
    import random
    rnd = random.Random(7)
    for _ in range(w * 3):
        x, y = rnd.randint(int(w * 0.14), int(w * 0.86)), rnd.randint(int(h * 0.06), int(h * 0.78))
        gd.point((x, y), fill=(200, 205, 212, 120))
    heap = Image.alpha_composite(heap, Image.composite(grain, Image.new("RGBA", (w, h)), heap.getchannel("A")))
    img.alpha_composite(heap)
    d = ImageDraw.Draw(img)
    d.arc((0, int(h * 0.25), w, h - 2), 20, 160, fill=(255, 255, 255, 200), width=3)
    return img


# ============================================================ templates
BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
    "commercial": {"label": "Commercial Ad (big name, selling points, order button)", "layout": "commercial",
                   "background": "gradient", "stage": "glow", "title_color": "text", "header_text": "text",
                   "footer": "dark"},
    "product_hero": {"label": "Product Photo (full frame)", "layout": "hero", "background": "gradient",
                     "stage": "card", "title_color": "text", "header_text": "text", "footer": "dark"},
    "product_studio": {"label": "Product Studio (product on stage)", "layout": "studio", "background": "light",
                       "stage": "shadow", "title_color": "primary", "header_text": "text", "footer": "dark"},
    "corporate_blue": {"label": "Corporate (brand gradient)", "background": "gradient", "stage": "card",
                       "title_color": "text", "header_text": "text", "footer": "dark"},
    "clean_white": {"label": "Clean White", "background": "light", "stage": "shadow",
                    "title_color": "primary", "header_text": "on_primary", "footer": "primary",
                    "header_band": True},
    "dark_premium": {"label": "Dark Premium", "background": "dark", "stage": "glow",
                     "title_color": "accent", "header_text": "text", "footer": "black"},
}


def load_templates() -> dict[str, dict[str, Any]]:
    """Built-in templates plus any JSON files in assets/templates ({"base": ..., overrides})."""
    templates = {k: dict(v) for k, v in BUILTIN_TEMPLATES.items()}
    tdir = ASSETS_DIR / "templates"
    if tdir.exists():
        for f in sorted(tdir.glob("*.json")):
            try:
                spec = json.loads(f.read_text(encoding="utf-8"))
                base = dict(templates.get(spec.get("base", "corporate_blue"), BUILTIN_TEMPLATES["corporate_blue"]))
                base.update({k: v for k, v in spec.items() if k != "base"})
                base.setdefault("label", f.stem.replace("_", " ").title())
                templates[f.stem] = base
            except Exception as exc:
                log.warning("Ignoring template %s: %s", f.name, exc)
    return templates


# ============================================================ composer
class AdComposer:
    def __init__(self, brand: dict):
        self.brand = brand
        self.fonts = FontManager(brand.get("font_path", ""))
        self.primary = hex_to_rgb(brand.get("primary_color", "#0B3D91"))
        self.secondary = hex_to_rgb(brand.get("secondary_color", "#1E88E5"), (30, 136, 229))
        self.accent = hex_to_rgb(brand.get("accent_color", "#FFB300"), (255, 179, 0))
        self.text = hex_to_rgb(brand.get("text_color", "#FFFFFF"), (255, 255, 255))

    # ---------------------------------------------------------- pieces
    def _background(self, size, tpl) -> Image.Image:
        w, h = size
        kind = tpl.get("background", "gradient")
        if kind == "light":
            top, bottom = (246, 248, 252), (255, 255, 255)
        elif kind == "dark":
            top, bottom = (14, 17, 22), (27, 35, 48)
        else:
            top, bottom = self.primary, self.secondary
        grad = Image.linear_gradient("L").resize((w, h))
        bg = Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), grad).convert("RGBA")
        deco = Image.new("RGBA", size, (0, 0, 0, 0))
        d = ImageDraw.Draw(deco)
        u = w / 1080
        if kind == "dark":
            glow = Image.new("RGBA", size, (0, 0, 0, 0))
            gd = ImageDraw.Draw(glow)
            r = int(min(w, h) * 0.42)
            cx, cy = w // 2, int(h * 0.45)
            gd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=self.secondary + (110,))
            bg = Image.alpha_composite(bg, glow.filter(ImageFilter.GaussianBlur(int(120 * u))))
        else:
            circle_col = (255, 255, 255, 22) if kind == "gradient" else self.primary + (16,)
            d.ellipse((int(w * 0.62), int(-h * 0.12), int(w * 1.25), int(h * 0.42)), fill=circle_col)
            d.ellipse((int(-w * 0.25), int(h * 0.55), int(w * 0.35), int(h * 1.1)), fill=circle_col)
            d.polygon([(w, int(h * 0.7)), (w, h), (int(w * 0.72), h)], fill=self.accent + (60,))
        return Image.alpha_composite(bg, deco)

    def _logo(self, box_h: int) -> Image.Image:
        path = resolve_path(self.brand.get("logo_path", ""))
        if path and path.is_file():
            try:
                logo = ImageOps.exif_transpose(Image.open(path)).convert("RGBA")
                logo.thumbnail((box_h * 3, box_h), Image.Resampling.LANCZOS)
                return logo
            except Exception as exc:
                log.warning("Could not load logo %s: %s", path, exc)
        # Monogram fallback
        name = self.brand.get("company_name") or "Co"
        initials = "".join(p[0] for p in name.split()[:2]).upper() or "C"
        img = Image.new("RGBA", (box_h, box_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((0, 0, box_h - 1, box_h - 1), fill=self.accent + (255,))
        font = self.fonts.get(int(box_h * 0.42))
        tw, th = text_size(d, initials, font)
        bbox = d.textbbox((0, 0), initials, font=font)
        d.text(((box_h - tw) / 2 - bbox[0], (box_h - th) / 2 - bbox[1]), initials, font=font,
               fill=readable_on(self.accent))
        return img

    def _paste_product(self, canvas: Image.Image, product_img: Image.Image, box: tuple, tpl) -> None:
        l, t, r, b = box
        bw, bh = r - l, b - t
        pimg = product_img.copy()
        pimg.thumbnail((int(bw * 0.86), int(bh * 0.86)), Image.Resampling.LANCZOS)
        if pimg.width < bw * 0.5 and pimg.height < bh * 0.5:  # upscale small cut-outs
            scale = min(bw * 0.7 / pimg.width, bh * 0.7 / pimg.height)
            pimg = pimg.resize((int(pimg.width * scale), int(pimg.height * scale)), Image.Resampling.LANCZOS)
        x = l + (bw - pimg.width) // 2
        y = t + (bh - pimg.height) // 2
        alpha = pimg.getchannel("A")
        stage = tpl.get("stage", "card")
        if stage == "glow":
            glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            g = Image.new("RGBA", pimg.size, self.secondary + (255,))
            g.putalpha(alpha.point(lambda a: int(a * 0.8)))
            glow.paste(g, (x, y), g)
            canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(28)))
        shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sh = Image.new("RGBA", pimg.size, (0, 0, 0, 255))
        sh.putalpha(alpha.point(lambda a: int(a * 0.45)))
        off = max(6, int(canvas.width * 0.012))
        shadow.paste(sh, (x + off, y + off * 2), sh)
        canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(max(6, canvas.width // 90))))
        canvas.alpha_composite(pimg, (x, y))

    def _chip(self, d: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, font, fill, fg, pad_x, pad_y,
              anchor_center: bool = False) -> tuple[int, int, int, int]:
        tw, th = text_size(d, text, font)
        bb = d.textbbox((0, 0), text, font=font)
        w, h = tw + pad_x * 2, th + pad_y * 2
        x, y = xy
        if anchor_center:
            x -= w // 2
        d.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=fill)
        d.text((x + pad_x - bb[0], y + pad_y - bb[1]), text, font=font, fill=fg)
        return (x, y, x + w, y + h)

    def _contact_line(self) -> str:
        parts = []
        if self.brand.get("phone"):
            parts.append(f"Call: {self.brand['phone']}")
        if self.brand.get("whatsapp"):
            parts.append(f"WhatsApp: {self.brand['whatsapp']}")
        if self.brand.get("website"):
            parts.append(self.brand["website"])
        if not parts:
            parts.append(self.brand.get("address") or "Mitford, Dhaka")
        return "   |   ".join(parts)

    def _subtitle(self, p: ProductData) -> str:
        bits = []
        if p.chemical_formula and p.chemical_formula != "N/A":
            bits.append(p.chemical_formula)
        if p.cas_number and p.cas_number != "N/A":
            bits.append(f"CAS {p.cas_number}")
        if p.grades_available:
            bits.append(" / ".join(p.grades_available[:3]))
        if not bits and p.key_applications:
            bits.append(", ".join(p.key_applications[:3]))
        return "  •  ".join(bits)

    # ------------------------------------------------ product-first layouts
    def _info_bits(self, p: ProductData) -> list[tuple[str, str, bool]]:
        """(label, value, is_formula) chips shown under the product name."""
        bits: list[tuple[str, str, bool]] = []
        if p.chemical_formula not in ("", "N/A"):
            bits.append(("", p.chemical_formula, True))
        if p.cas_number not in ("", "N/A"):
            bits.append(("CAS ", p.cas_number, False))
        for g in p.grades_available[:2]:
            bits.append(("", g, False))
        return bits

    def _chips_row(self, canvas: Image.Image, x: int, y: int, max_w: int, bits, font, fill, fg,
                   pad_x: int, pad_y: int) -> int:
        """Draws chips left to right (wrapping once). Returns the y below the last row."""
        d = ImageDraw.Draw(canvas)
        h = int(font.size * 1.15) + pad_y * 2
        cx, cy = x, y
        rows = 1
        for label, value, is_formula in bits:
            tw = (text_size(d, label, font)[0] if label else 0) + (
                formula_width(d, value, font) if is_formula else text_size(d, value, font)[0])
            w = tw + pad_x * 2
            if cx + w > x + max_w and cx > x:
                if rows == 2:
                    break
                rows += 1
                cx, cy = x, cy + h + pad_y
            d.rounded_rectangle((cx, cy, cx + w, cy + h), radius=h // 2, fill=fill)
            tx = cx + pad_x
            ty = cy + (h - font.size) // 2 - int(font.size * 0.08)
            if label:
                d.text((tx, ty), label, font=font, fill=fg)
                tx += text_size(d, label, font)[0]
            if is_formula:
                draw_formula(d, (tx, ty), value, font, fg)
            else:
                d.text((tx, ty), value, font=font, fill=fg)
            cx += w + pad_x // 2
        return cy + h

    def _brand_mark(self, canvas: Image.Image, x: int, y: int, h: int, color) -> int:
        """Logo + company name + tagline at (x, y). Returns the width used."""
        d = ImageDraw.Draw(canvas)
        logo = self._logo(h)
        canvas.alpha_composite(logo, (x, y + (h - logo.height) // 2))
        tx = x + logo.width + int(h * 0.28)
        company = self.brand.get("company_name") or ""
        tagline = self.brand.get("tagline") or ""
        nf = self.fonts.get(int(h * 0.42))
        tf = self.fonts.get(int(h * 0.26), bold=False)
        if tagline:
            d.text((tx, y + int(h * 0.02)), company, font=nf, fill=color)
            d.text((tx, y + int(h * 0.56)), tagline, font=tf, fill=color)
        else:
            d.text((tx, y + int(h * 0.25)), company, font=nf, fill=color)
        return tx - x + max(text_size(d, company, nf)[0], text_size(d, tagline, tf)[0] if tagline else 0)

    def _footer(self, canvas: Image.Image, footer_h: int, u: float) -> None:
        d = ImageDraw.Draw(canvas)
        W, H = canvas.size
        m = int(W * 0.05)
        fill = shade(self.primary, 0.55)
        d.rectangle((0, H - footer_h, W, H), fill=fill + (255,))
        d.rectangle((0, H - footer_h, W, H - footer_h + max(3, int(5 * u))), fill=self.accent + (255,))
        contact = self._contact_line()
        ffont, flines, _ = fit_text(d, contact, self.fonts, W - 2 * m, footer_h - 10,
                                    max_size=int(32 * u), min_size=12, max_lines=1)
        if flines:
            tw, th = text_size(d, flines[0], ffont)
            bb = d.textbbox((0, 0), flines[0], font=ffont)
            d.text(((W - tw) // 2 - bb[0], H - footer_h + (footer_h - th) // 2 - bb[1] + 2), flines[0],
                   font=ffont, fill=readable_on(fill))

    def _scene_image(self) -> Image.Image | None:
        path = resolve_path(self.brand.get("scene_image", ""))
        if path and path.is_file():
            try:
                return ImageOps.exif_transpose(Image.open(path)).convert("RGB")
            except Exception as exc:
                log.warning("Could not load scene image %s: %s", path, exc)
        return None

    def compose_hero(self, product: ProductData, photo: Image.Image, size: tuple[int, int]) -> Image.Image:
        """The real product photo fills the whole ad; text sits on soft fades at the top and bottom."""
        W, H = size
        u = min(W, H) / 1080
        m = int(W * 0.05)
        landscape = W / H > 1.3
        footer_h = int(H * (0.1 if landscape else 0.075))
        if landscape:
            # photo on the left 58%, info panel on the right
            pw = int(W * 0.58)
            canvas = Image.new("RGBA", (W, H), shade(self.primary, 0.35) + (255,))
            canvas.paste(cover_crop(photo.convert("RGB"), (pw, H - footer_h), (0.5, 0.55)), (0, 0))
            canvas.alpha_composite(Image.composite(
                Image.new("RGBA", (W, H), shade(self.primary, 0.35) + (255,)), Image.new("RGBA", (W, H)),
                Image.linear_gradient("L").rotate(90).resize((W, H)).point(
                    lambda v: 0 if v > 110 else int((110 - v) * 2.3))))
            x0, max_w = pw + int(W * 0.03), W - pw - int(W * 0.03) - m
            y = int(H * 0.07)
            self._brand_mark(canvas, x0, y, int(H * 0.1), self.text)
            y += int(H * 0.18)
        else:
            # photo fills everything above an info panel, so the text never covers the product
            panel_h = int(H * (0.25 if H <= W else 0.21 if H < W * 1.5 else 0.18))
            photo_h = H - footer_h - panel_h + int(H * 0.04)
            panel_col = shade(self.primary, 0.3)
            canvas = Image.new("RGBA", (W, H), panel_col + (255,))
            canvas.paste(cover_crop(photo.convert("RGB"), (W, photo_h), (0.5, 0.5)), (0, 0))
            canvas.alpha_composite(vertical_fade((W, H), (6, 12, 24), 170, 0, 0.0, 0.17))
            fade_start = (photo_h - int(H * 0.09)) / H
            canvas.alpha_composite(vertical_fade((W, H), panel_col, 0, 255, fade_start, photo_h / H))
            self._brand_mark(canvas, m, int(H * 0.03), int(H * (0.075 if H > W else 0.085)), (255, 255, 255))
            x0, max_w = m, W - 2 * m
            y = H - footer_h - panel_h + int(H * 0.035)
        d = ImageDraw.Draw(canvas)
        cat = product.category.upper()
        cat_font = self.fonts.get(int(24 * u))
        if not landscape:
            cw, _ = text_size(d, cat, cat_font)
            self._chip(d, (W - m - cw - int(36 * u), int(H * 0.045)), cat, cat_font, self.accent + (255,),
                       readable_on(self.accent), int(18 * u), int(9 * u))
        title_max = int(64 * u) if not landscape else int(70 * u)
        font, lines, lh = fit_text(d, product.product_name, self.fonts, max_w,
                                   int(H * (0.2 if landscape else 0.09)), max_size=title_max,
                                   min_size=int(30 * u), max_lines=2 if landscape else 1)
        for ln in lines:
            d.text((x0 + 2, y + 3), ln, font=font, fill=(0, 0, 0, 120))
            d.text((x0, y), ln, font=font, fill=(255, 255, 255))
            y += lh
        y += int(10 * u)
        chip_font = self.fonts.get(int(26 * u))
        y = self._chips_row(canvas, x0, y, max_w, self._info_bits(product), chip_font, (255, 255, 255, 232),
                            shade(self.primary, 0.6), int(18 * u), int(8 * u))
        d = ImageDraw.Draw(canvas)
        badge = self.brand.get("badge_text") or "Wholesale & Bulk Available"
        bfont = self.fonts.get(int(26 * u))
        while text_size(d, badge, bfont)[0] > max_w - int(52 * u) and bfont.size > 12:
            bfont = self.fonts.get(bfont.size - 2)
        by = y + int(14 * u)
        if by + int(50 * u) < H - footer_h:
            self._chip(d, (x0, by), badge, bfont, self.accent + (255,), readable_on(self.accent),
                       int(22 * u), int(10 * u))
        if landscape and product.key_applications:
            afont = self.fonts.get(int(24 * u), bold=False)
            yy = by + int(70 * u)
            for app in product.key_applications[:4]:
                if yy + int(32 * u) > H - footer_h - int(10 * u):
                    break
                line = wrap_text(d, f"• {app}", afont, max_w)[0]
                d.text((x0, yy), line, font=afont, fill=(225, 232, 245))
                yy += int(32 * u)
        self._footer(canvas, footer_h, u)
        return canvas

    def compose_studio(self, product: ProductData, cutout: Image.Image | None,
                       size: tuple[int, int]) -> Image.Image:
        """Product stands large in a clean studio/warehouse scene. Without a photo, a printed sack
        mock-up with the brand's own label stands in."""
        W, H = size
        u = min(W, H) / 1080
        m = int(W * 0.05)
        landscape = W / H > 1.3
        footer_h = int(H * (0.1 if landscape else 0.075))
        header_h = int(H * (0.13 if landscape else 0.1))
        floor_y = 0.78 if H > W else 0.74
        canvas = studio_scene((W, H), self.secondary, floor_y, self._scene_image())
        is_mockup = cutout is None
        if is_mockup:
            cutout = draw_package_mockup(product, self.brand, self.fonts, 1100, self.primary, self.secondary,
                                         self._logo(90) if self.brand.get("logo_path") else None)
        # product: as big as the space allows, standing on the floor line
        if landscape:
            area = (m, header_h, int(W * 0.55), H - footer_h - int(H * 0.04))
        elif H > W:
            area = (m, header_h + int(H * 0.02), W - m, int(H * 0.8))
        else:
            area = (int(W * 0.04), header_h + int(H * 0.01), int(W * 0.64), H - footer_h - int(96 * u))
        aw, ah = area[2] - area[0], area[3] - area[1]
        prod = cutout.copy()
        scale = min(aw * 0.96 / prod.width, ah / prod.height)
        prod = prod.resize((max(1, int(prod.width * scale)), max(1, int(prod.height * scale))),
                           Image.Resampling.LANCZOS)
        px = area[0] + (aw - prod.width) // 2
        py = area[3] - prod.height
        ground_shadow(canvas, (px, py, px + prod.width, area[3]))
        canvas.alpha_composite(prod, (px, py))
        if is_mockup and product.is_single_chemical:
            dish = draw_sample_dish(int(prod.width * 0.5))
            dx = min(px + prod.width - int(dish.width * 0.35), area[2] - dish.width + int(W * 0.06))
            dy = area[3] - dish.height + int(dish.height * 0.12)
            ground_shadow(canvas, (dx, dy, dx + dish.width, dy + dish.height - int(dish.height * 0.1)), 70)
            canvas.alpha_composite(dish, (dx, dy))
        d = ImageDraw.Draw(canvas)
        # header: brand on the left, category chip on the right
        ink = shade(self.primary, 0.6)
        self._brand_mark(canvas, m, int(header_h * 0.18), int(header_h * 0.66), ink)
        cat = product.category.upper()
        cat_font = self.fonts.get(int(24 * u))
        cw, _ = text_size(d, cat, cat_font)
        self._chip(d, (W - m - cw - int(36 * u), int(header_h * 0.32)), cat, cat_font, self.accent + (255,),
                   readable_on(self.accent), int(18 * u), int(9 * u))
        # info panel
        if landscape or H <= W:
            x0 = area[2] + int(W * 0.02)
            max_w = W - m - x0
            y = header_h + int(H * (0.12 if landscape else 0.14))
        else:
            x0, max_w = m, W - 2 * m
            y = int(H * 0.815)
        if not is_mockup or landscape or H > W:
            font, lines, lh = fit_text(d, product.product_name, self.fonts, max_w, int(H * 0.2),
                                       max_size=int(70 * u), min_size=int(28 * u), max_lines=3)
        else:
            font, lines, lh = fit_text(d, product.product_name, self.fonts, max_w, int(H * 0.24),
                                       max_size=int(64 * u), min_size=int(26 * u), max_lines=3)
        for ln in lines:
            d.text((x0, y), ln, font=font, fill=shade(self.primary, 0.55))
            y += lh
        y += int(12 * u)
        chip_font = self.fonts.get(int(26 * u))
        y = self._chips_row(canvas, x0, y, max_w, self._info_bits(product), chip_font, self.primary + (255,),
                            readable_on(self.primary), int(16 * u), int(8 * u))
        d = ImageDraw.Draw(canvas)
        if (landscape or H <= W) and product.key_applications:
            afont = self.fonts.get(int(24 * u), bold=False)
            y += int(16 * u)
            for app in product.key_applications[:5]:
                if y + int(32 * u) > H - footer_h - int(90 * u):
                    break
                line = wrap_text(d, f"• {app}", afont, max_w)[0]
                d.text((x0, y), line, font=afont, fill=(60, 68, 82))
                y += int(32 * u)
        badge = self.brand.get("badge_text") or "Wholesale & Bulk Available"
        bfont = self.fonts.get(int(26 * u))
        while text_size(d, badge, bfont)[0] > W - 2 * m - int(52 * u) and bfont.size > 12:
            bfont = self.fonts.get(bfont.size - 2)
        if landscape:
            while text_size(d, badge, bfont)[0] > max_w - int(48 * u) and bfont.size > 11:
                bfont = self.fonts.get(bfont.size - 1)
            self._chip(d, (x0, H - footer_h - int(62 * u)), badge, bfont, self.accent + (255,),
                       readable_on(self.accent), int(22 * u), int(10 * u))
        else:
            self._chip(d, (W // 2, H - footer_h - int(72 * u)), badge, bfont, self.accent + (255,),
                       readable_on(self.accent), int(24 * u), int(11 * u), anchor_center=True)
        self._footer(canvas, footer_h, u)
        return canvas

    # ------------------------------------------------------------ main
    def compose(self, product: ProductData, product_img: Image.Image | None,
                template: str = "commercial", size: str | tuple = "1080x1080",
                photo: Image.Image | None = None, ai_scene: Image.Image | None = None,
                photo_kind: str = "", subject: Image.Image | None = None) -> Image.Image:
        """``product_img`` is the background-free cut-out; ``photo`` the original product photo;
        ``ai_scene`` an AI-made commercial photo (when given it fills the ad, whatever the template).
        A free stock photo (``photo_kind`` "stock") is shown as a whole photo beside a colour panel."""
        from .commercial import compose_commercial, compose_photo, compose_scene, compose_text_only, inset_crop
        from .stock_photos import subject_from_name
        templates = load_templates()
        tpl = templates.get(template) or templates["commercial"]
        W, H = AD_SIZES.get(size, (1080, 1080)) if isinstance(size, str) else size
        if ai_scene is not None:
            return compose_scene(self, product, inset_crop(ai_scene.convert("RGB"), 0.03), (W, H), None,
                                 sharp=True)
        if photo_kind == "web":
            # photos found by web search show other companies' packs and labels: never in an ad
            product_img, photo = None, None
        layout = tpl.get("layout", "classic")
        if layout == "commercial":
            # Only real photos are used: no drawn bag or bottle.
            if photo is not None and photo_kind == "stock":
                return compose_photo(self, product, photo, (W, H), product_img, inset=subject)
            if subject is not None:
                # a photo-shoot scene: the source photo (lemongrass) fills the ad, and only YOUR product photo
                # stands in front - a bottle found on the web carries another company's label
                own = photo_kind in ("input", "folder", "")
                front = trim_transparent(product_img.convert("RGBA")) if product_img is not None and own else None
                label = (product.photo_subject or subject_from_name(product.product_name)).strip()
                label = label[:1].upper() + label[1:]
                return compose_scene(self, product, subject, (W, H), front,
                                     subject_label=label if front is not None else "")
            if product_img is None:
                return compose_text_only(self, product, (W, H))
            return compose_commercial(self, product, product_img, (W, H))
        if layout == "hero":
            if photo is not None:
                return self.compose_hero(product, photo, (W, H))
            layout = "studio"
        if layout == "studio":
            if product_img is None:   # no real photo: words only, never a drawn package
                return compose_text_only(self, product, (W, H))
            return self.compose_studio(product, product_img, (W, H))
        canvas = self._background((W, H), tpl)
        d = ImageDraw.Draw(canvas)
        u = min(W, H) / 1080
        m = int(W * 0.05)
        landscape = W / H > 1.3

        header_text = {"text": self.text, "on_primary": readable_on(self.primary)}.get(
            tpl.get("header_text", "text"), self.text)
        if tpl.get("background") == "light" and tpl.get("header_text") == "text":
            header_text = self.primary
        title_col = {"text": self.text, "primary": self.primary, "accent": self.accent}.get(
            tpl.get("title_color", "text"), self.text)
        sub_col = (70, 78, 92) if tpl.get("background") == "light" else (225, 232, 245)

        # ---------- header
        hh = int(H * (0.16 if landscape else 0.12))
        if tpl.get("header_band"):
            d.rectangle((0, 0, W, hh), fill=self.primary + (255,))
        logo = self._logo(int(hh * 0.62))
        canvas.alpha_composite(logo, (m, (hh - logo.height) // 2))
        tx = m + logo.width + int(18 * u)
        name_font = self.fonts.get(int(hh * 0.26))
        tag_font = self.fonts.get(int(hh * 0.16), bold=False)
        company = self.brand.get("company_name") or ""
        tagline = self.brand.get("tagline") or ""
        ny = int(hh * 0.24) if tagline else int(hh * 0.36)
        d.text((tx, ny), company, font=name_font, fill=header_text)
        if tagline:
            d.text((tx, ny + int(hh * 0.33)), tagline, font=tag_font, fill=header_text)
        cat_font = self.fonts.get(int(hh * 0.15))
        cw, _ = text_size(d, product.category.upper(), cat_font)
        self._chip(d, (W - m - cw - int(36 * u), int(hh * 0.34)), product.category.upper(), cat_font,
                   self.accent + (255,), readable_on(self.accent), int(18 * u), int(9 * u))

        # ---------- product image
        if product_img is None:
            product_img = draw_placeholder_package(product, (800, 800), self.secondary, self.fonts)
        footer_h = int(H * (0.11 if landscape else 0.085))
        if landscape:
            stage = (m, hh + int(H * 0.04), int(W * 0.48), H - footer_h - int(H * 0.06))
            text_box = (int(W * 0.52), hh + int(H * 0.06), W - m, H - footer_h - int(H * 0.05))
        else:
            stage_bottom = int(H * (0.66 if H > W else 0.63))
            stage = (m, hh + int(H * 0.02), W - m, stage_bottom)
            text_box = (m, stage_bottom + int(H * 0.06), W - m, H - footer_h - int(H * 0.02))
        if tpl.get("stage") == "card":
            card = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            cd = ImageDraw.Draw(card)
            cd.rounded_rectangle((stage[0] + 6, stage[1] + 12, stage[2] + 6, stage[3] + 12),
                                 radius=int(36 * u), fill=(0, 0, 0, 70))
            canvas.alpha_composite(card.filter(ImageFilter.GaussianBlur(14)))
            d.rounded_rectangle(stage, radius=int(36 * u), fill=(255, 255, 255, 255))
        self._paste_product(canvas, product_img, stage, tpl)
        d = ImageDraw.Draw(canvas)

        # ---------- badge
        badge = self.brand.get("badge_text") or "Wholesale & Bulk Available"
        bfont = self.fonts.get(int(30 * u))
        if landscape:
            bx, by = text_box[0], text_box[3] - int(64 * u)
            self._chip(d, (bx, by), badge, bfont, self.accent + (255,), readable_on(self.accent),
                       int(24 * u), int(12 * u))
        else:
            while text_size(d, badge, bfont)[0] > W - 2 * m - 60 and bfont.size > 14:
                bfont = self.fonts.get(bfont.size - 2)
            self._chip(d, (W // 2, stage[3] - int(30 * u)), badge, bfont, self.accent + (255,),
                       readable_on(self.accent), int(26 * u), int(13 * u), anchor_center=True)

        # ---------- title + subtitle
        tl, tt, tr, tb = text_box
        avail_h = tb - tt
        font, lines, lh = fit_text(d, product.product_name, self.fonts, tr - tl, int(avail_h * 0.62),
                                   max_size=int(78 * u), min_size=int(30 * u), max_lines=2)
        y = tt
        for ln in lines:
            tw, _ = text_size(d, ln, font)
            x = tl if landscape else (W - tw) // 2
            d.text((x, y), ln, font=font, fill=title_col)
            y += lh
        sub = self._subtitle(product)
        if sub:
            sfont, slines, slh = fit_text(d, sub, self.fonts, tr - tl, max(10, tb - y - 4),
                                          max_size=int(32 * u), min_size=int(18 * u), max_lines=2, bold=False)
            y += int(6 * u)
            for ln in slines:
                tw, _ = text_size(d, ln, sfont)
                x = tl if landscape else (W - tw) // 2
                d.text((x, y), ln, font=sfont, fill=sub_col)
                y += slh
        if landscape and product.key_applications:
            afont = self.fonts.get(int(26 * u), bold=False)
            y += int(10 * u)
            for app in product.key_applications[:4]:
                if y + int(34 * u) > tb - int(70 * u):
                    break
                line = wrap_text(d, f"• {app}", afont, tr - tl)[0]
                d.text((tl, y), line, font=afont, fill=sub_col)
                y += int(34 * u)

        # ---------- footer
        footer_fill = {"dark": shade(self.primary, 0.45), "primary": self.primary,
                       "black": (8, 10, 14)}.get(tpl.get("footer", "dark"), shade(self.primary, 0.45))
        d.rectangle((0, H - footer_h, W, H), fill=footer_fill + (255,))
        d.rectangle((0, H - footer_h, W, H - footer_h + max(3, int(5 * u))), fill=self.accent + (255,))
        contact = self._contact_line()
        ffont, flines, flh = fit_text(d, contact, self.fonts, W - 2 * m, footer_h - 10,
                                      max_size=int(32 * u), min_size=12, max_lines=1)
        if flines:
            tw, th = text_size(d, flines[0], ffont)
            bb = d.textbbox((0, 0), flines[0], font=ffont)
            d.text(((W - tw) // 2 - bb[0], H - footer_h + (footer_h - th) // 2 - bb[1] + 2), flines[0],
                   font=ffont, fill=readable_on(footer_fill))
        return canvas


@dataclass
class ProductPhoto:
    photo: Image.Image | None = None     # original photo (RGB), used full-frame by the hero layout
    cutout: Image.Image | None = None    # background removed (RGBA), used by studio layouts and video
    source: str = ""                     # file path of the photo
    kind: str = ""                       # input | folder | stock | ai | web | "" (none -> printed mock-up)
    credit: dict | None = None           # stock photos: provider, photographer, licence, page link
    qa_rejected: list = field(default_factory=list)  # photos the AI quality check refused, with why
    subject: Image.Image | None = None   # photo of what it is made from / tastes like (mangoes for mango flavour)
    subject_source: str = ""
    subject_credit: dict | None = None


class MediaStudio:
    """High-level helper used by the pipeline."""

    def __init__(self, brand: dict, search_cfg: dict, searcher: ImageSearcher | None = None,
                 remover: BackgroundRemover | None = None, photo_cfg: dict | None = None,
                 library=None, generator=None, stock_cfg: dict | None = None, stock=None, qa=None):
        from .product_photos import PhotoGenerator, PhotoLibrary
        from .stock_photos import StockPhotoSearcher
        self.brand = brand
        self.search_cfg = search_cfg
        self.photo_cfg = photo_cfg or {}
        self.searcher = searcher or ImageSearcher(search_cfg)
        self.remover = remover or BackgroundRemover(enabled=bool(search_cfg.get("remove_background", True)))
        self.library = library or PhotoLibrary(self.photo_cfg.get("photos_folder", ""))
        self.generator = generator or PhotoGenerator(
            dict(self.photo_cfg, brand_name=self.photo_cfg.get("brand_name") or brand.get("company_name", "")))
        self.stock = stock or StockPhotoSearcher(stock_cfg if stock_cfg is not None else {"enabled": False})
        self.composer = AdComposer(brand)
        self.ask: Callable[[dict], bool] | None = None   # set when the user wants to be asked about found photos
        from .vision_qa import VisionQA
        self.qa = qa or VisionQA({"enabled": False})

    def _qa_gate(self, product: ProductData, rejected: list[dict], subject: str = "",
                 budget: list | None = None, strict: bool = False) -> Callable[[Path], bool] | None:
        """accept(path) for photo searches: the AI quality check, at most ``max_photo_checks`` per product.
        ``strict``: a photo the AI could not actually look at is refused (used for guessed look-alikes)."""
        if not self.qa.check_photos:
            return (lambda path: False) if strict else None
        budget = budget if budget is not None else [int(self.qa.cfg.get("max_photo_checks", 6))]

        def accept(path: Path) -> bool:
            if budget[0] <= 0:
                return False         # out of checks: don't use unchecked internet photos
            budget[0] -= 1
            v = self.qa.check_subject(product, path, subject) if subject else self.qa.check_photo(product, path)
            if not v.ok and self.ask is not None and v.checked and \
                    self.ask({"product": product.product_name, "what": f"{subject or 'product'} photo",
                              "image": path, "reason": v.reason}):
                log.info("%s: you KEPT the photo %s (the AI QA said: %s).", product.product_name, Path(path).name,
                         v.reason)
                return True
            if not v.ok:
                rejected.append({"photo": Path(path).name, "reason": v.reason})
            return v.ok and (v.checked or not strict)
        return accept

    @staticmethod
    def _colour_gate(product: ProductData, rejected: list[dict],
                     then: Callable[[Path], bool] | None) -> Callable[[Path], bool]:
        """accept(path): free colour check first (white baking powder is never a brown cocoa photo),
        then the AI quality check when it is on."""
        from .photo_check import colour_matches

        def accept(path: Path) -> bool:
            ok, why = colour_matches(path, product.appearance)
            if not ok:
                log.info("Photo %s refused for %s: %s", Path(path).name, product.product_name, why)
                rejected.append({"photo": Path(path).name, "reason": why})
                return False
            return then(path) if then is not None else True
        return accept

    def _from_ai(self, product: ProductData, work_dir: Path) -> Path | None:
        if not self.generator.enabled:
            return None
        try:
            out = self.generator.generate(product, work_dir / "ai_photo")
        except Exception as exc:
            log.warning("AI product photo failed for %s: %s", product.product_name, exc)
            return None
        folder = self.library.folder
        if self.photo_cfg.get("save_generated_to_folder", True) and folder and folder.is_dir():
            from .utils import slugify
            keep = folder / f"{slugify(product.product_name)}.png"
            if not keep.exists():
                keep.write_bytes(out.read_bytes())
                self.library._index = None  # re-scan next time
                log.info("Saved the AI photo to %s so it is reused next time.", keep)
        return out

    def get_product_photo(self, product: ProductData, work_dir: Path, local_image: str = "", input_name: str = "",
                          stop_event: threading.Event | None = None, skip_ai: bool = False) -> ProductPhoto:
        src: Path | None = None
        kind = ""
        credit: dict | None = None
        if local_image:
            p = resolve_path(local_image)
            if p and p.is_file():
                src, kind = p, "input"
            else:
                log.warning("Image file from input not found: %s", local_image)
        order = self.photo_cfg.get("order") or ["folder", "stock", "ai", "web"]
        rejected: list[dict] = []
        budget = [int(self.qa.cfg.get("max_photo_checks", 6))]
        accept = self._colour_gate(product, rejected, self._qa_gate(product, rejected, budget=budget))
        # the source photo (lemongrass) has its own checks: it must not use up the product photo's
        subject = self._subject_photo(product, work_dir, rejected, [3], stop_event) \
            if self.photo_cfg.get("show_subject", True) and not local_image else None
        for source in order:
            if src is not None:
                break
            if stop_event is not None and stop_event.is_set():
                raise CancelledError("stopped by user")
            if source in ("folder", "local"):
                src = self.library.find(product.product_name, input_name)
                kind = "folder"
            elif source == "stock":
                # with a photo of the source (mangoes), a look-alike "yellow liquid" photo adds nothing
                found = self.stock.find(product, work_dir, stop_event=stop_event, accept=accept, generic=False)
                if not found and subject is None and self.qa.check_photos:
                    # a guessed look-alike ("white powder") is only used when the vision AI says it fits:
                    # unchecked, it was cocoa, snow or washing powder for baking powder
                    strict = self._colour_gate(product, rejected,
                                               self._qa_gate(product, rejected, budget=budget, strict=True))
                    found = self.stock.find(product, work_dir, stop_event=stop_event, accept=strict,
                                            only_generic=True)
                if found:
                    src, kind, credit = Path(found.path), "stock", found.credit()
            elif source == "ai":
                if skip_ai:  # the AI ad scene is made later; don't pay for a second image
                    continue
                src = self._from_ai(product, work_dir)
                kind = "ai"
                if src is not None and accept is not None and not accept(src):
                    src = None
            elif source == "web" and self.search_cfg.get("enabled", True):
                # web image search returns anything (machines, other brands' packs): only what the vision AI
                # has looked at and approved is used
                if not self.photo_cfg.get("allow_web_photos", False):
                    continue    # web photos show other companies' packs and labels: never used in ads
                if not self.qa.check_photos:
                    log.info("Web image search skipped for %s: turn on the AI quality check to use web photos.",
                             product.product_name)
                    continue
                strict = self._colour_gate(product, rejected,
                                           self._qa_gate(product, rejected, budget=budget, strict=True))
                src = self.searcher.find_and_download(product, work_dir, stop_event=stop_event, accept=strict)
                kind = "web"
        if src is None:
            return ProductPhoto(qa_rejected=rejected, **(subject or {}))
        img = ImageOps.exif_transpose(Image.open(src))
        img.load()
        has_alpha = img.mode in ("RGBA", "LA", "P") and img.convert("RGBA").getchannel("A").getextrema()[0] < 250
        rgba = img.convert("RGBA")
        rgba.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        cutout = self.remover.remove(rgba)
        if has_alpha:  # a transparent PNG is already a cut-out: show it in the studio, not full-frame
            photo = None
        else:
            photo = rgba.convert("RGB")
        log.info("Product photo for %s: %s (%s)", product.product_name, Path(src).name, kind)
        return ProductPhoto(photo=photo, cutout=cutout, source=str(src), kind=kind, credit=credit,
                            qa_rejected=rejected, **(subject or {}))

    def _subject_photo(self, product: ProductData, work_dir: Path, rejected: list, budget: list,
                       stop_event: threading.Event | None) -> dict | None:
        """A free photo of what the product is made from / tastes like, e.g. fresh mangoes for mango flavour."""
        queries = self.stock.subject_queries(product) if self.stock.enabled else []
        if not queries:
            return None
        accept = self._qa_gate(product, rejected, subject=queries[0], budget=budget)
        try:
            found = self.stock.find_subject(product, work_dir, stop_event=stop_event, accept=accept)
        except CancelledError:
            raise
        except Exception as exc:
            log.warning("Source photo search failed for %s: %s", product.product_name, exc)
            return None
        if not found:
            return None
        img = ImageOps.exif_transpose(Image.open(found.path)).convert("RGB")
        log.info("Source photo for %s: %s (%s)", product.product_name, found.query, found.provider)
        return {"subject": img, "subject_source": found.path, "subject_credit": found.credit()}

    def get_product_cutout(self, product: ProductData, work_dir: Path, local_image: str = "",
                           stop_event: threading.Event | None = None) -> tuple[Image.Image | None, str]:
        """Backwards-compatible helper: (cut-out or None, source path)."""
        res = self.get_product_photo(product, work_dir, local_image, stop_event=stop_event)
        return res.cutout, res.source

    def ai_scene(self, product: ProductData, work_dir: Path, source: str = "", source_kind: str = "",
                 use_my_photo: bool = True) -> Image.Image | None:
        """An AI-made commercial photo for the ad, or None if it can't be made (the free design is used).
        Only the user's own photo (CSV image or photos folder) is put into the scene: web photos carry
        other sellers' labels."""
        if not self.generator.configured:
            log.warning("AI ad image is on, but Product photo AI has no model/base URL/key; using the design.")
            return None
        own = use_my_photo and source and source_kind in ("input", "folder", "ai")
        try:
            out = self.generator.generate(product, work_dir / "ai_ad_scene", mode="edit" if own else "scene",
                                          source_image=Path(source) if own else None)
            img = Image.open(out)
            img.load()
            return img.convert("RGB")
        except Exception as exc:
            log.warning("AI ad image failed for %s (%s); using the built-in design.", product.product_name, exc)
            return None

    def make_ad(self, product: ProductData, cutout: Image.Image | None, out_path: Path,
                template: str | None = None, size: str | None = None,
                photo: Image.Image | None = None, ai_scene: Image.Image | None = None,
                photo_kind: str = "", subject: Image.Image | None = None) -> Path:
        img = self.composer.compose(product, cutout, template or self.brand.get("template", "commercial"),
                                    size or self.brand.get("ad_size", "1080x1080"), photo=photo, ai_scene=ai_scene,
                                    photo_kind=photo_kind, subject=subject)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.suffix.lower() in (".jpg", ".jpeg"):
            img.convert("RGB").save(out_path, "JPEG", quality=92, optimize=True)
        else:
            img.save(out_path, "PNG", optimize=True)
        return out_path


def platform_name() -> str:
    return platform.system()
