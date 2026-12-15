"""Product image search/download, background removal and commercial ad composition."""
from __future__ import annotations

import io
import json
import os
import platform
import threading
from dataclasses import dataclass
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
            except TypeError:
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
                          stop_event: threading.Event | None = None) -> Path | None:
        try:
            cands = self.candidates(product)
        except Exception as exc:
            log.warning("Image search failed for %s: %s", product.product_name, exc)
            return None
        for i, cand in enumerate(cands[:tries]):
            if stop_event is not None and stop_event.is_set():
                raise CancelledError("stopped by user")
            path = self.download_valid(cand.url, dest_dir / f"source_{i}")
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


# ============================================================ templates
BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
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

    # ------------------------------------------------------------ main
    def compose(self, product: ProductData, product_img: Image.Image | None,
                template: str = "corporate_blue", size: str | tuple = "1080x1080") -> Image.Image:
        templates = load_templates()
        tpl = templates.get(template) or templates["corporate_blue"]
        W, H = AD_SIZES.get(size, (1080, 1080)) if isinstance(size, str) else size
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


class MediaStudio:
    """High-level helper used by the pipeline."""

    def __init__(self, brand: dict, search_cfg: dict, searcher: ImageSearcher | None = None,
                 remover: BackgroundRemover | None = None):
        self.brand = brand
        self.search_cfg = search_cfg
        self.searcher = searcher or ImageSearcher(search_cfg)
        self.remover = remover or BackgroundRemover(enabled=bool(search_cfg.get("remove_background", True)))
        self.composer = AdComposer(brand)

    def get_product_cutout(self, product: ProductData, work_dir: Path, local_image: str = "",
                           stop_event: threading.Event | None = None) -> tuple[Image.Image | None, str]:
        """Returns (cut-out RGBA image or None, source path)."""
        src: Path | None = None
        if local_image:
            p = resolve_path(local_image)
            if p and p.is_file():
                src = p
            else:
                log.warning("Image file from input not found: %s", local_image)
        if src is None and self.search_cfg.get("enabled", True):
            src = self.searcher.find_and_download(product, work_dir, stop_event=stop_event)
        if src is None:
            return None, ""
        img = ImageOps.exif_transpose(Image.open(src)).convert("RGBA")
        img.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
        cutout = self.remover.remove(img)
        return cutout, str(src)

    def make_ad(self, product: ProductData, cutout: Image.Image | None, out_path: Path,
                template: str | None = None, size: str | None = None) -> Path:
        img = self.composer.compose(product, cutout, template or self.brand.get("template", "corporate_blue"),
                                    size or self.brand.get("ad_size", "1080x1080"))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.suffix.lower() in (".jpg", ".jpeg"):
            img.convert("RGB").save(out_path, "JPEG", quality=92, optimize=True)
        else:
            img.save(out_path, "PNG", optimize=True)
        return out_path


def platform_name() -> str:
    return platform.system()
