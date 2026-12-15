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
        return bool(self.cfg.get("ai_generate")) and bool(self.cfg.get("ai_model"))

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

    def build_prompt(self, product: ProductData) -> str:
        pack = (product.standard_packaging[0] if product.standard_packaging else "25kg bag").lower()
        if "drum" in pack:
            package = "blue HDPE chemical drum"
        elif "jar" in pack or "bottle" in pack or "can" in pack:
            package = "plain white HDPE jar"
        elif "ibc" in pack or "tank" in pack:
            package = "IBC tote container"
        else:
            package = "white woven polypropylene 25 kg sack"
        tpl = self.cfg.get("ai_prompt") or DEFAULT_PHOTO_PROMPT
        values = {"product_name": product.product_name, "package": package,
                  "appearance": product.appearance or "white crystalline powder",
                  "category": product.category}
        try:
            return tpl.format(**values)
        except (KeyError, IndexError, ValueError):
            return tpl

    def generate(self, product: ProductData, dest: Path) -> Path:
        prompt = self.build_prompt(product)
        kwargs: dict[str, Any] = dict(model=self.cfg.get("ai_model"), prompt=prompt, n=1,
                                      size=self.cfg.get("ai_size") or "1024x1024")
        if self.cfg.get("ai_response_b64", True):
            kwargs["response_format"] = "b64_json"
        try:
            resp = self.client.images.generate(**kwargs)
        except Exception as exc:
            # gpt-image-1 rejects response_format (it always returns base64)
            if "response_format" in str(exc) and "response_format" in kwargs:
                kwargs.pop("response_format")
                resp = self.client.images.generate(**kwargs)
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
        log.info("Generated a product photo for %s (%dx%d).", product.product_name, img.width, img.height)
        return out

    def test(self) -> str:
        resp = self.client.models.list()
        ids = [getattr(m, "id", "") for m in getattr(resp, "data", resp)]
        return f"Connected. {len(ids)} models available."


def photo_slug(product: ProductData) -> str:
    return slugify(product.product_name)


__all__ = ["PhotoLibrary", "PhotoGenerator", "DEFAULT_PHOTO_PROMPT", "PHOTO_EXTS"]
