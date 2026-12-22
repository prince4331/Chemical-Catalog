"""Universal bring-your-own-key AI engine using the OpenAI-compatible SDK.

Works with Groq, Google Gemini (OpenAI-compatible endpoint), Mistral, OpenAI, local Ollama
and any custom OpenAI-compatible base URL.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from typing import Any

from .models import CATEGORIES, PRODUCT_FIELDS, ProductData, ProductInput
from .utils import get_logger, retry

log = get_logger("llm")

PROVIDERS: dict[str, dict[str, str]] = {
    "groq": {"label": "Groq", "base_url": "https://api.groq.com/openai/v1",
             "default_model": "llama-3.3-70b-versatile"},
    "gemini": {"label": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
               "default_model": "gemini-2.0-flash"},
    "mistral": {"label": "Mistral", "base_url": "https://api.mistral.ai/v1",
                "default_model": "mistral-small-latest"},
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1",
               "default_model": "gpt-4o-mini"},
    "ollama": {"label": "Local Ollama", "base_url": "http://localhost:11434/v1",
               "default_model": "llama3.1"},
    "custom": {"label": "Custom Base URL", "base_url": "", "default_model": ""},
}


class LLMError(Exception):
    pass


class LLMConfigError(LLMError):
    """Missing key/model/base URL — retrying will not help."""


def cas_is_valid(cas: str) -> bool:
    """Validate a CAS Registry Number using its check digit (e.g. 7647-14-5)."""
    m = re.fullmatch(r"(\d{2,7})-(\d{2})-(\d)", (cas or "").strip())
    if not m:
        return False
    digits = (m.group(1) + m.group(2))[::-1]
    total = sum((i + 1) * int(d) for i, d in enumerate(digits))
    return total % 10 == int(m.group(3))


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model reply (handles ```json fences and chatter)."""
    if not text or not text.strip():
        raise LLMError("empty response from model")
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.S | re.I)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Find the outermost balanced {...}
    start = cleaned.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = cleaned[start:i + 1]
                    try:
                        obj = json.loads(candidate)
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        break
        start = cleaned.find("{", start + 1)
    raise LLMError("could not find a JSON object in the model response")


def build_messages(item: ProductInput, business_context: str, brand: dict) -> list[dict[str, str]]:
    contact_bits = []
    if brand.get("phone"):
        contact_bits.append(f"Phone: {brand['phone']}")
    if brand.get("whatsapp"):
        contact_bits.append(f"WhatsApp: {brand['whatsapp']}")
    if brand.get("website"):
        contact_bits.append(f"Website: {brand['website']}")
    contact = "; ".join(contact_bits) or "(no contact details configured - write 'Inbox us' style CTA)"
    company = brand.get("company_name") or "our company"
    location = brand.get("address") or "Mitford, Dhaka, Bangladesh"

    system = f"""You are a senior B2B product cataloguer for a wholesale trading company.
Company: {company}. Location: {location}.
Business context: {business_context}

Return ONLY one JSON object (no markdown, no commentary) with exactly these keys:
{{
  "product_name": string  // clean commercial name with spelling mistakes corrected, correct capitalisation,
  "category": one of {json.dumps(CATEGORIES)},
  "chemical_formula": string  // e.g. "NaHCO3"; "N/A" if not a single defined chemical,
  "cas_number": string  // e.g. "144-55-8"; "N/A" if not applicable or not certain,
  "grades_available": [string]  // e.g. "Food Grade", "BP", "USP", "Industrial", "Cosmetic Grade",
  "common_origins": [string]  // typical source countries in the Bangladesh import market, e.g. "China", "India", "Malaysia",
  "standard_packaging": [string]  // e.g. "25kg Bag", "50kg Drum", "210kg Drum", "1MT IBC",
  "key_applications": [string]  // 4-8 concrete industries/uses,
  "appearance": string  // physical form, e.g. "White crystalline powder", "Colourless viscous liquid",
  "synonyms": [string]  // 2-5 common trade/market names, e.g. "Sour salt",
  "ad_headline": string  // 2-5 word punchy English ad headline, e.g. "Nature's Brightest Colour",
  "ad_benefits": [string]  // exactly 3 short selling points, 2-4 words each (max 26 characters), e.g. "Food grade", "Rich natural colour",
  "ad_color": string  // hex colour matching the product's real colour or mood, e.g. "#F57C00" for beta carotene,
  "ad_props": [string]  // 2-4 objects to style a commercial photo of it, e.g. "fresh carrots", "orange juice glass",
  "photo_subject": string  // 1-3 words: the natural thing its ad photo should show next to it, e.g. "fresh mangoes"
                           // for mango flavour, "lavender flowers" for lavender oil, "vanilla pods" for vanilla
                           // essence; "" for chemicals, additives and preservatives (they are not made of a food),
  "website_full_description": string,
  "facebook_short_caption": string
}}

Rules:
- The seller types product names fast and often misspells them ("Msngo flavor", "Sodim benzoat",
  "citrik acid"). Work out the product they mean and use the correctly spelt name everywhere,
  including product_name, the description, the caption and the headline. Use British spelling for
  "Flavour" and "Colour" in names.
- Accuracy first. Never invent a CAS number or formula: if you are not certain, use "N/A".
  Mixtures, blends, branded or general products use "N/A" for both.
- website_full_description: 220-420 words of professional B2B English for a product page, plain text
  with short section headings on their own lines: Overview, Specifications & Grades, Applications,
  Packaging & Origin, Why Buy From {company}. Mention bulk/wholesale supply from {location}.
  Do not state prices, purity figures or certifications you cannot know; say "COA/MSDS available on request".
- facebook_short_caption: a SHORT wholesale post (max ~700 characters), mixing Bengali and English
  naturally: a hook line, 3-5 bullet lines starting with "✅" or "🔹", a call to action with the contact
  details below, then 5-8 relevant hashtags (e.g. #MitfordDhaka #ChemicalSupplier #Wholesale).
  It must be much shorter than the website description.
- ad_headline / ad_benefits: honest, no prices or certifications you cannot know. ad_color: the product's own
  colour (orange, red, green...); for white or colourless products pick a clean, cool, saturated colour
  (deep blue, teal, green or royal purple) - never brown, tan, amber, orange, grey, white, black or beige,
  which make a white product look brown or dirty.
  ad_props: plain, unbranded things linked to its use (fruit, leaves, bakery bread, plain glass jars, lab
  glassware), no people, no drink bottles or cans, no brand names.
- Contact details to use in the caption: {contact}
"""
    user = f"Product: {item.name}"
    if item.notes:
        user += f"\nSeller notes (treat as facts from the seller): {item.notes}"
    if item.extra:
        extra = "; ".join(f"{k}: {v}" for k, v in item.extra.items() if v)
        if extra:
            user += f"\nExtra details from the seller: {extra}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


@dataclass
class LLMConfig:
    provider: str = "groq"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.4
    max_tokens: int = 1800
    timeout_seconds: float = 60
    use_json_mode: bool = True
    business_context: str = ""

    @classmethod
    def from_settings(cls, ai: dict) -> "LLMConfig":
        provider = ai.get("provider", "groq")
        base_url = ai.get("base_url") or PROVIDERS.get(provider, {}).get("base_url", "")
        return cls(
            provider=provider,
            base_url=base_url,
            api_key=ai.get("api_key", ""),
            model=ai.get("model") or PROVIDERS.get(provider, {}).get("default_model", ""),
            temperature=float(ai.get("temperature", 0.4)),
            max_tokens=int(ai.get("max_tokens", 1800)),
            timeout_seconds=float(ai.get("timeout_seconds", 60)),
            use_json_mode=bool(ai.get("use_json_mode", True)),
            business_context=ai.get("business_context", ""),
        )


class LLMClient:
    def __init__(self, config: LLMConfig, client: Any = None):
        self.config = config
        self._client = client
        self._json_mode_supported = config.use_json_mode
        self._lock = threading.Lock()

    # -------------------------------------------------------------- client
    def _effective_key(self) -> str:
        if self.config.api_key:
            return self.config.api_key
        if self.config.provider == "ollama" or "localhost" in self.config.base_url \
                or "127.0.0.1" in self.config.base_url:
            return "ollama"  # local servers ignore the key but the SDK requires one
        return ""

    @property
    def client(self):
        with self._lock:
            if self._client is None:
                if not self.config.base_url:
                    raise LLMConfigError("No base URL set. Pick a provider or enter a custom base URL.")
                key = self._effective_key()
                if not key:
                    raise LLMConfigError("No API key set for the selected AI provider.")
                from openai import OpenAI  # imported lazily so tests can run without network
                self._client = OpenAI(base_url=self.config.base_url, api_key=key,
                                      timeout=self.config.timeout_seconds, max_retries=0)
            return self._client

    # -------------------------------------------------------------- models
    def list_models(self) -> list[str]:
        """Fetch model ids live from the provider's /models endpoint."""
        ids: list[str] = []
        try:
            resp = self.client.models.list()
            data = getattr(resp, "data", resp)
            for m in data:
                mid = getattr(m, "id", None) or (m.get("id") if isinstance(m, dict) else None)
                if mid:
                    ids.append(mid[len("models/"):] if mid.startswith("models/") else mid)
        except LLMConfigError:
            raise
        except Exception as exc:
            if self.config.provider == "ollama" or ":11434" in self.config.base_url:
                ids = self._ollama_tags()
            else:
                raise LLMError(f"could not list models: {exc}") from exc
        return sorted(set(ids))

    def _ollama_tags(self) -> list[str]:
        import requests
        root = re.sub(r"/v1/?$", "", self.config.base_url.rstrip("/"))
        r = requests.get(f"{root}/api/tags", timeout=10)
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]

    def test_connection(self) -> str:
        models = self.list_models()
        return f"Connected. {len(models)} models available."

    # ----------------------------------------------------------- generate
    def _chat(self, messages: list[dict]) -> str:
        if not self.config.model:
            raise LLMConfigError("No model selected. Use 'Fetch models' and pick one.")
        kwargs: dict[str, Any] = dict(model=self.config.model, messages=messages,
                                      temperature=self.config.temperature,
                                      max_tokens=self.config.max_tokens)
        if self._json_mode_supported:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            resp = self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            msg = str(exc).lower()
            if self._json_mode_supported and ("response_format" in msg or "json" in msg) \
                    and ("unsupported" in msg or "not support" in msg or "invalid" in msg):
                log.info("Provider rejected JSON mode; retrying without it.")
                self._json_mode_supported = False
                kwargs.pop("response_format", None)
                resp = self.client.chat.completions.create(**kwargs)
            else:
                raise
        content = resp.choices[0].message.content
        return content or ""

    def generate_product(self, item: ProductInput, brand: dict, *, attempts: int = 3,
                         backoff: float = 2.0, stop_event: threading.Event | None = None) -> ProductData:
        messages = build_messages(item, self.config.business_context, brand)
        no_retry = (LLMConfigError,) + _fatal_openai_errors()

        def once() -> ProductData:
            raw = self._chat(messages)
            data = extract_json(raw)
            product = ProductData.from_dict(data, fallback_name=item.name)
            if product.cas_number != "N/A" and not cas_is_valid(product.cas_number):
                log.warning("Discarding CAS number %r for %s: check digit is invalid.",
                            product.cas_number, product.product_name)
                product.cas_number = "N/A"
            return product

        return retry(once, attempts=attempts, backoff=backoff, label=f"AI data for '{item.name}'",
                     stop_event=stop_event, no_retry=no_retry)


def _fatal_openai_errors() -> tuple:
    try:
        import openai
        return (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError)
    except Exception:  # pragma: no cover
        return ()


__all__ = ["PROVIDERS", "LLMClient", "LLMConfig", "LLMError", "LLMConfigError",
           "extract_json", "cas_is_valid", "build_messages", "PRODUCT_FIELDS"]
