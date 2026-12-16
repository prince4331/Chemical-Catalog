"""Where the product photo comes from, best first:

1. ``image`` column of the uploaded CSV (a file path)
2. your own photos folder (file named after the product, e.g. ``citric-acid.jpg``)
3. an AI-generated studio photo from any OpenAI-compatible image API (optional, uses your key)
4. a web image search (last resort; these are other sellers' photos)
"""
from __future__ import annotations

import base64
import io
import re
import threading
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .config import resolve_path
from .models import ProductData
from .utils import get_logger, slugify

log = get_logger("photos")

PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")

DEFAULT_PHOTO_PROMPT = (
    "Professional commercial product photograph for a B2B chemical supplier. A {package} of "
    "{product_name} ({appearance}) standing upright, filling most of the frame, on the clean light-grey "
    "floor of a bright modern chemical warehouse with stainless-steel equipment softly blurred behind. "
    "In front: a small glass dish with a heap of the product and a stainless-steel scoop. Plain white "
    "packaging with a blank label area: no text, no letters, no logos, no certification marks. "
    "Soft natural daylight, realistic shadows, sharp focus on the package, photorealistic, 50mm lens."
)

# A full commercial advert photo (no text). The app shows it beside a colour panel that holds the words, so
# the product should sit in the middle of the frame with a little space around it.
NO_BRANDS = ("Every object is plain and unbranded: no brand names, no famous products, no drink bottles or cans, "
             "no text, no letters, no numbers, no logos, no labels with writing, no watermark, no signature.")
DEFAULT_SCENE_PROMPT = (
    "High-end commercial advertising photograph for {product_name} ({appearance}). Hero product: a clean "
    "unbranded {package} with a blank label, standing in the centre of the frame on a glossy round display "
    "podium, with a small glass bowl of the product in front of it{props_clause}. Background: rich {mood} "
    "colour studio backdrop with a soft spotlight glow behind the product, gentle light rays and soft bokeh. "
    "Leave a little empty space around the product; do not let anything touch the edges. " + NO_BRANDS + " "
    "Cinematic studio lighting, rim light, crisp reflections, photorealistic, sharp focus, advertising photography."
)

# Puts the user's own product photo into the same kind of scene (images.edit).
DEFAULT_EDIT_PROMPT = (
    "Turn this product photo into a high-end commercial advert photo. Keep the product exactly as it is "
    "(same shape, same packaging, same label) and place it standing in the centre of the frame on a "
    "glossy round display podium{props_clause}, with a small glass bowl of {product_name} ({appearance}) in "
    "front. Background: rich {mood} colour studio backdrop with a soft spotlight glow, gentle light rays "
    "and bokeh. Do not add any new text, brand names, famous products, logos or watermarks; any added objects "
    "must be plain and unbranded. Cinematic studio lighting, realistic shadows and reflections, photorealistic."
)

# Props the AI suggested that would make the image AI draw someone else's product.
BRANDED_PROPS = re.compile(r"\b(cola|coke|pepsi|sprite|fanta|7up|red ?bull|nestl|starbucks|mcdonald|brand|logo|"
                           r"soda|soft drink|energy drink|can of|bottle of|bottled drink|beverage bottle)\b", re.I)


def safe_props(props: list[str]) -> list[str]:
    """Drops props that tend to come out as branded products (drink bottles, cans, famous names)."""
    return [x for x in props if x and not BRANDED_PROPS.search(x)][:4]


COLOUR_NAMES = [((245, 124, 0), "warm orange"), ((211, 47, 47), "deep red"), ((251, 192, 45), "golden yellow"),
                ((56, 142, 60), "fresh green"), ((30, 136, 229), "fresh blue"), ((123, 31, 162), "royal purple"),
                ((236, 64, 122), "soft pink"), ((121, 85, 72), "warm brown"), ((0, 150, 136), "teal"),
                ((11, 61, 145), "deep blue"), ((150, 150, 155), "silver grey")]


def colour_name(rgb: tuple) -> str:
    return min(COLOUR_NAMES, key=lambda cn: sum((a - b) ** 2 for a, b in zip(cn[0], rgb)))[1]


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


class PhotoLibrary:
    """Matches products to photos in a folder by file name (case/spacing/dashes ignored)."""

    def __init__(self, folder: str = ""):
        self.folder = resolve_path(folder) if folder else None
        self._index: dict[str, Path] | None = None

    def _build(self) -> dict[str, Path]:
        idx: dict[str, Path] = {}
        if self.folder and self.folder.is_dir():
            for f in sorted(self.folder.rglob("*")):
                if f.suffix.lower() in PHOTO_EXTS and f.is_file():
                    idx.setdefault(_norm(f.stem), f)
        return idx

    def find(self, *names: str) -> Path | None:
        if self._index is None:
            self._index = self._build()
        if not self._index:
            return None
        keys = [_norm(n) for n in names if n]
        for k in keys:  # exact match first
            if k in self._index:
                return self._index[k]
        for k in keys:  # then "citric-acid-25kg-bag.jpg" style names
            if len(k) < 4:
                continue
            for stem, path in self._index.items():
                if stem.startswith(k) or k.startswith(stem) and len(stem) >= 6:
                    return path
        return None


class PhotoGenerator:
    """Generates a studio product photo through an OpenAI-compatible ``/images/generations`` API.

    Works with OpenAI (gpt-image-1, dall-e-3), Google Gemini's OpenAI endpoint (imagen models),
    Together, and other compatible services. Costs money on paid APIs, so it is off by default.
    """

    def __init__(self, cfg: dict, client: Any = None):
        self.cfg = cfg or {}
        self._client = client
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        """Plain product photos from AI (the "ai" photo source)."""
        return bool(self.cfg.get("ai_generate")) and bool(self.cfg.get("ai_model"))

    @property
    def configured(self) -> bool:
        """Model, base URL and key are set, so AI ad images can be made."""
        return bool(self.cfg.get("ai_model") and self.cfg.get("ai_base_url") and self.cfg.get("ai_api_key"))

    @property
    def client(self):
        with self._lock:
            if self._client is None:
                key = self.cfg.get("ai_api_key", "")
                base = self.cfg.get("ai_base_url", "")
                if not key or not base:
                    raise RuntimeError("Product photo AI needs a base URL and an API key "
                                       "(AI & Integrations > Product photo AI).")
                from openai import OpenAI
                self._client = OpenAI(base_url=base, api_key=key,
                                      timeout=float(self.cfg.get("ai_timeout_seconds", 120)), max_retries=0)
            return self._client

    def build_prompt(self, product: ProductData, mode: str = "photo") -> str:
        """mode: photo (plain package photo), scene (full commercial advert photo) or edit (own photo)."""
        pack = (product.standard_packaging[0] if product.standard_packaging else "25kg bag").lower()
        if "drum" in pack:
            package = "blue HDPE chemical drum"
        elif "jar" in pack or "bottle" in pack or "can" in pack:
            package = "plain white HDPE jar"
        elif "ibc" in pack or "tank" in pack:
            package = "IBC tote container"
        else:
            package = "white woven polypropylene 25 kg sack"
        if mode == "scene":
            tpl = self.cfg.get("ai_scene_prompt") or DEFAULT_SCENE_PROMPT
        elif mode == "edit":
            tpl = self.cfg.get("ai_edit_prompt") or DEFAULT_EDIT_PROMPT
        else:
            tpl = self.cfg.get("ai_prompt") or DEFAULT_PHOTO_PROMPT
        from .commercial import mood_colour
        props = safe_props(product.ad_props)
        values = {"product_name": product.product_name, "package": package,
                  "appearance": product.appearance or "white crystalline powder",
                  "category": product.category,
                  "mood": colour_name(mood_colour(product, None, (30, 136, 229))),
                  "props": ", ".join(props),
                  "props_clause": (", surrounded by " + ", ".join(props)) if props else "",
                  "headline": product.ad_headline}
        try:
            return tpl.format(**values)
        except (KeyError, IndexError, ValueError):
            return tpl

    def generate(self, product: ProductData, dest: Path, mode: str = "photo",
                 source_image: Path | None = None) -> Path:
        """Makes one image. With mode "edit" and a source image, the real photo goes into the scene."""
        if mode == "edit" and not source_image:
            mode = "scene"
        prompt = self.build_prompt(product, mode)
        kwargs: dict[str, Any] = dict(model=self.cfg.get("ai_model"), prompt=prompt, n=1,
                                      size=self.cfg.get("ai_size") or "1024x1024")
        if self.cfg.get("ai_response_b64", True):
            kwargs["response_format"] = "b64_json"

        def call():
            if mode == "edit":
                with open(source_image, "rb") as fh:
                    return self.client.images.edit(image=fh, **kwargs)
            return self.client.images.generate(**kwargs)

        def _size_rejected(msg: str) -> bool:
            # Some image APIs enforce a minimum total pixel count (e.g. Seedream 4.5 needs
            # >= 3,686,400 px). Detect that kind of error so we can retry with a bigger size.
            low = msg.lower()
            return "size" in low and ("pixel" in low or "at least" in low)

        try:
            resp = call()
        except Exception as exc:
            msg = str(exc)
            # gpt-image-1 rejects response_format (it always returns base64)
            if "response_format" in msg and "response_format" in kwargs:
                kwargs.pop("response_format")
                resp = call()
            elif _size_rejected(msg) and str(kwargs.get("size")) != "2048x2048":
                log.warning("Image API rejected size %s (%s) – retrying with 2048x2048.",
                            kwargs.get("size"), msg.splitlines()[0] if msg else msg)
                kwargs["size"] = "2048x2048"
                resp = call()
            else:
                raise
        item = resp.data[0]
        b64 = getattr(item, "b64_json", None)
        if b64:
            data = base64.b64decode(b64)
        else:
            url = getattr(item, "url", None)
            if not url:
                raise RuntimeError("image API returned no image")
            import requests
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            data = r.content
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        dest.parent.mkdir(parents=True, exist_ok=True)
        out = dest.with_suffix(".png")
        img.save(out, "PNG")
        log.info("AI made a %s image for %s (%dx%d).", mode, product.product_name, img.width, img.height)
        return out

    def test(self) -> str:
        resp = self.client.models.list()
        ids = [getattr(m, "id", "") for m in getattr(resp, "data", resp)]
        return f"Connected. {len(ids)} models available."


def photo_slug(product: ProductData) -> str:
    return slugify(product.product_name)


__all__ = ["PhotoLibrary", "PhotoGenerator", "DEFAULT_PHOTO_PROMPT", "DEFAULT_SCENE_PROMPT",
           "DEFAULT_EDIT_PROMPT", "PHOTO_EXTS", "colour_name", "safe_props"]
