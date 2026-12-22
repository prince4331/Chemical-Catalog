"""AI quality check ("QA manager") with a vision model.

Before a photo found on the internet or made by AI goes into an ad, a vision model looks at it and says
whether it really shows the product (or a fitting look-alike such as a white powder). After the ad is made,
it looks at the finished ad: is the product name spelled right, does the picture fit, is anything broken?

It uses any OpenAI-compatible chat API that takes images (GPT-4o, Gemini, Seed VLM, Qwen-VL, Llama-Vision,
local Ollama llava ...). By default it uses the main AI settings; a separate vision model can be set.

If the model cannot see images or the call fails, the check is skipped (the photo is used as before) and
it is not tried again for the rest of the run, so a text-only model never costs one failed call per product.
"""
from __future__ import annotations

import base64
import re
import io
import logging
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from .llm_client import PROVIDERS, LLMError, extract_json
from .models import ProductData

log = logging.getLogger(__name__)


@dataclass
class Verdict:
    ok: bool
    reason: str = ""
    checked: bool = True            # False: no check was made (QA off or the model could not see images)
    problems: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


SKIPPED = Verdict(ok=True, reason="not checked", checked=False)

PHOTO_PROMPT = """You are the quality manager of a wholesale chemical and raw-material company.
We want to use this picture in a commercial advertisement for: {name}
Category: {category}. Looks like: {appearance}.

Accept the picture only if it shows one of these:
- the product itself (e.g. the powder, crystals, granules, flakes or liquid), or a plain look-alike a buyer
  would take for it (a plain white powder in a bowl for a white powder product),
- the product in a plain bowl, spoon, jar, bottle, sack, bag, drum or lab glassware.

Reject it if:
- a buyer would say it is a DIFFERENT product (e.g. cocoa, spices, coffee, flour bags, washing powder or
  detergent, cosmetics, drugs, pickles, snow, sand), even if it is the same colour,
- it has the wrong colour or form for "{appearance}",
- it shows mainly an unrelated subject (vehicles, buildings, landscapes, animals, people, old archive scans,
  adverts, documents, maps, screenshots, diagrams, text pages),
- any brand name, label text or logo of another company is readable,
- it is blurry, broken, dark or very low quality.
When unsure, reject: a wrong photo is worse than none.{own_brand}

Answer only JSON: {{"ok": true or false, "shows": "<what the picture shows, max 12 words>",
"reason": "<why, max 20 words>"}}"""

SUBJECT_PROMPT = """You are the quality manager of a wholesale chemical and raw-material company.
We want to show this picture next to our product "{name}" in an advertisement, to show what it is made
from or tastes / smells like. The picture should clearly show: {subject}.

Accept it only if {subject} is clearly the main subject, it looks fresh and appetising (or clean), and it is a
good quality photo. Reject it if it mainly shows something else, people, another company's brand, logo or
packaging, a lot of text, or if it is blurry or broken.

Answer only JSON: {{"ok": true or false, "shows": "<what the picture shows, max 12 words>",
"reason": "<why, max 20 words>"}}"""

SCENE_PROMPT = """You are the quality manager of a wholesale chemical and raw-material company.
This is an AI-made advertising photo for our product: {name} (looks like: {appearance}).
It is meant to show our product in its package with our own label, among things that fit it.

Accept it unless a customer would see a REAL problem:
- the label text is misspelled, garbled, or names a different product,
- a logo or brand name of ANOTHER company is visible,
- it clearly shows a different product, or something unsafe, disturbing or unrelated,
- extra text, watermarks or "AI generated" marks are visible,
- it is broken, distorted or very low quality.
Do NOT reject it for packaging choices: tinted glass (amber, brown, blue, green), plastic or metal containers
change how the liquid looks and are normal. Do not reject it for small differences in shade or props.{own_brand}

Answer only JSON: {{"ok": true or false, "shows": "<what the picture shows, max 12 words>",
"reason": "<why, max 20 words>"}}"""

AD_PROMPT = """You are the quality manager of a wholesale chemical and raw-material company.
This is a finished advertisement image for: {name}
Its picture should show the product (looks like: {appearance}) or a fitting product shot{subject_line}.

Check it:
1. Is the product name "{name}" written correctly and readable?
2. Does the picture fit the product? (A printed bag or label mock-up is fine. Unrelated subjects such as
   vehicles, trains, people, buildings or old archive photos are NOT fine.)
3. Is anything broken: text cut off, text overlapping other text, garbled letters, empty areas, glitches?

Answer only JSON: {{"ok": true or false, "problems": ["<short problem>", ...], "reason": "<one line summary>"}}
"ok" is false only for a real problem a customer would notice.{own_brand}"""


def image_data_url(image: Image.Image | str | Path, max_side: int = 1024) -> str:
    img = image if isinstance(image, Image.Image) else Image.open(image)
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


_NOT_SEEN = re.compile(r"no (image|picture|photo)|(image|picture|photo)\s+(was\s+)?(not|wasn't)\s+"
                       r"(provided|attached|received|included|visible|shown)|not (provided|attached|received)|"
                       r"cannot see|can't see|unable to (see|view)", re.I)


def _did_not_see(data: dict) -> bool:
    """The model answered about a picture it never got ("No image provided")."""
    return bool(_NOT_SEEN.search(f"{data.get('shows', '')} {data.get('reason', '')}"))


class VisionQA:
    """``cfg`` is the "vision_qa" settings section, ``ai`` the main "ai" section (used for anything not set).
    ``client`` (an OpenAI-like object) can be injected by tests."""

    def __init__(self, cfg: dict | None = None, ai: dict | None = None, client: Any = None):
        self.cfg = cfg or {}
        self.ai = ai or {}
        self._client = client
        self._lock = threading.Lock()
        self.broken = ""             # why the check stopped working for this run, if it did

    # ------------------------------------------------------------ settings
    @property
    def base_url(self) -> str:
        if self.cfg.get("base_url"):
            return self.cfg["base_url"]
        provider = self.ai.get("provider", "")
        return self.ai.get("base_url") or PROVIDERS.get(provider, {}).get("base_url", "")

    @property
    def model(self) -> str:
        return self.cfg.get("model") or self.ai.get("model", "")

    @property
    def api_key(self) -> str:
        key = self.cfg.get("api_key") or ("" if self.cfg.get("base_url") else self.ai.get("api_key", ""))
        if not key and any(h in self.base_url for h in ("localhost", "127.0.0.1", ":11434")):
            key = "ollama"
        return key

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", False)) and not self.broken and \
            (self._client is not None or bool(self.base_url and self.model and self.api_key))

    @property
    def check_photos(self) -> bool:
        return self.enabled and bool(self.cfg.get("check_photos", True))

    @property
    def check_ads(self) -> bool:
        return self.enabled and bool(self.cfg.get("check_ads", True))

    def client(self):
        with self._lock:
            if self._client is None:
                from openai import OpenAI
                self._client = OpenAI(base_url=self.base_url, api_key=self.api_key,
                                      timeout=float(self.cfg.get("timeout_seconds", 60)), max_retries=1)
            return self._client

    def _own_brand(self) -> str:
        """The seller's own name on the label is wanted, not "another company's brand"."""
        name = (self.cfg.get("brand_name") or "").strip()
        if not name:
            return ""
        return (f'\nThe seller is "{name}". Its own name "{name}" on the product label is CORRECT and wanted: '
                f'never reject the picture for it. Only names, brands or logos of OTHER companies are a problem.')

    # ------------------------------------------------------------ calls
    def _ask(self, prompt: str, image) -> dict:
        resp = self.client().chat.completions.create(
            model=self.model, temperature=0, max_tokens=int(self.cfg.get("max_tokens", 400)),
            messages=[{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": image_data_url(image)}}]}])
        return extract_json(resp.choices[0].message.content or "")

    def _verdict(self, prompt: str, image, what: str) -> Verdict:
        if not self.enabled:
            return SKIPPED
        try:
            data = self._ask(prompt, image)
            if _did_not_see(data):       # some gateways now and then drop the picture: ask once more
                data = self._ask(prompt, image)
                if _did_not_see(data):
                    log.warning("AI quality check: the model did not receive the %s picture; not used.", what)
                    return Verdict(ok=False, reason="the AI did not receive the picture", checked=False)
        except LLMError as exc:          # it answered, but not in JSON: keep checking the next ones
            log.warning("AI quality check of the %s gave no clear answer (%s); using it unchecked.", what, exc)
            return SKIPPED
        except Exception as exc:
            msg = str(exc)
            low = msg.lower()
            # a model that cannot take images, a bad key or model: stop asking for the rest of the run
            if any(k in low for k in ("image", "vision", "multimodal", "content type", "401", "403", "404",
                                      "not found", "unauthor", "permission", "invalid")):
                self.broken = msg[:200]
                log.warning("AI quality check turned off for this run: the model '%s' could not check images "
                            "(%s). Pick a vision model in AI & Integrations.", self.model, msg[:160])
            else:
                log.warning("AI quality check of the %s failed (%s); using it unchecked.", what, msg[:160])
            return SKIPPED
        ok = data.get("ok")
        if isinstance(ok, str):
            ok = ok.strip().lower() in ("true", "yes", "ok", "pass")
        problems = [str(p) for p in (data.get("problems") or []) if str(p).strip()]
        reason = str(data.get("reason") or data.get("shows") or "").strip()
        if data.get("shows") and data.get("reason"):
            reason = f"shows {data['shows']}: {data['reason']}"
        return Verdict(ok=bool(ok), reason=reason[:300], problems=problems[:6])

    def check_photo(self, product: ProductData, image) -> Verdict:
        """Is this picture right for the product's ad?"""
        if not self.check_photos:
            return SKIPPED
        prompt = PHOTO_PROMPT.format(own_brand=self._own_brand(), name=product.product_name,
                                     category=product.category or "chemical",
                                     appearance=product.appearance or "not given")
        v = self._verdict(prompt, image, "photo")
        if v.checked:
            log.info("AI QA %s photo for %s: %s", "accepted" if v.ok else "REJECTED", product.product_name,
                     v.reason)
        return v

    def check_scene(self, product: ProductData, image) -> Verdict:
        """Is the AI-made ad photo fine? Judged on real problems only (label, other brands, wrong product)."""
        if not self.check_photos:
            return SKIPPED
        prompt = SCENE_PROMPT.format(own_brand=self._own_brand(), name=product.product_name,
                                     appearance=product.appearance or "not given")
        v = self._verdict(prompt, image, "AI photo")
        if v.checked:
            log.info("AI QA %s the AI photo for %s: %s", "accepted" if v.ok else "REJECTED", product.product_name,
                     v.reason)
        return v

    def check_subject(self, product: ProductData, image, subject: str) -> Verdict:
        """Does this picture clearly show the product's source (e.g. fresh mangoes for mango flavour)?"""
        if not self.check_photos:
            return SKIPPED
        v = self._verdict(SUBJECT_PROMPT.format(name=product.product_name, subject=subject), image, "photo")
        if v.checked:
            log.info("AI QA %s %s photo for %s: %s", "accepted" if v.ok else "REJECTED", subject,
                     product.product_name, v.reason)
        return v

    def check_ad(self, product: ProductData, image) -> Verdict:
        """Is the finished ad right (name, picture, nothing broken)?"""
        if not self.check_ads:
            return SKIPPED
        subject_line = f", and may also show {product.photo_subject}" if product.photo_subject else ""
        prompt = AD_PROMPT.format(own_brand=self._own_brand(), name=product.product_name, appearance=product.appearance or "not given",
                                  subject_line=subject_line)
        v = self._verdict(prompt, image, "ad")
        if v.checked:
            log.info("AI QA %s the ad for %s: %s", "passed" if v.ok else "FAILED", product.product_name,
                     v.reason or "; ".join(v.problems))
        return v

    def test(self, image=None) -> str:
        """Sends one small picture to check the model can see. Returns a short report."""
        if not self.base_url or not self.model:
            return "No model set. Fill in the vision model, or set the main AI model."
        img = image or Image.new("RGB", (256, 256), (250, 250, 250))
        try:
            data = self._ask('What colour is this picture? Answer only JSON: {"ok": true, "reason": "<colour>"}',
                             img)
            return f"Working: model '{self.model}' can see images (it says: {data.get('reason', data)})."
        except Exception as exc:
            return f"Not working with model '{self.model}': {str(exc)[:300]}"


__all__ = ["VisionQA", "Verdict", "SKIPPED", "image_data_url"]
