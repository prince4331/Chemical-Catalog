"""Free, copyright-free product photos from stock photo libraries with a free API.

* Pexels   - free API key (https://www.pexels.com/api/). Pexels licence: free for commercial use,
             no credit needed.
* Pixabay  - free API key (https://pixabay.com/api/docs/). Pixabay content licence: free for
             commercial use, no credit needed.
* Openverse - no key needed (https://api.openverse.org/). Only CC0 and Public Domain photos are
             asked for, so they are free for commercial use with no credit needed.

Photos are downloaded once into the job folder (the libraries ask apps not to hotlink). The
photographer and licence are kept next to the ad in photo_credit.json, in case you want to credit them.
"""
from __future__ import annotations

import io
import logging
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

from .models import ProductData

log = logging.getLogger(__name__)

PEXELS_URL = "https://api.pexels.com/v1/search"
PIXABAY_URL = "https://pixabay.com/api/"
OPENVERSE_URL = "https://api.openverse.org/v1/images/"
PROVIDERS = ("pexels", "pixabay", "openverse")
USER_AGENT = "B2B-Catalog-Auto-Factory/1.0 (+desktop app)"

# words that say nothing about what the photo shows
STOP_WORDS = {"food", "grade", "cosmetic", "industrial", "pharma", "pharmaceutical", "technical", "usp", "bp",
              "ip", "fcc", "pure", "powder", "liquid", "anhydrous", "monohydrate", "the", "and", "for", "with",
              "extra", "premium", "quality", "kg", "bag", "drum", "a", "of", "in"}
# never use a photo that shows these (other companies' products / logos)
BRAND_WORDS = {"coca", "cola", "coke", "pepsi", "sprite", "fanta", "nestle", "logo", "brand", "trademark",
               "starbucks", "redbull", "mcdonald"}
# photos of these are never a product shot (archive scans, people, vehicles, places)
OFF_TOPIC_WORDS = {"locomotive", "train", "railway", "railroad", "crew", "archives", "archive", "portrait",
                   "people", "man", "woman", "men", "women", "girl", "boy", "child", "children", "car", "truck",
                   "ship", "boat", "aircraft", "airplane", "street", "building", "church", "map", "soldier",
                   "army", "war", "parade", "football", "wedding", "selfie", "dog", "cat", "horse",
                   # scans of old adverts, books and other companies' labels (Openverse / Flickr archives)
                   "recipe", "recipes", "advertisement", "advertising", "advert", "ad", "ads", "newspaper",
                   "magazine", "vintage", "antique", "illustration", "engraving", "page", "book", "scan",
                   "scanned", "poster", "label", "labels", "tradecard", "catalog", "catalogue", "document",
                   "receipts", "company", "co", "inc", "ltd", "manufacturing", "ephemera", "lithograph"}
# a look-alike "white powder" photo must not be a landscape ("powder snow")
NATURE_WORDS = {"snow", "snowy", "snowdrift", "ice", "frost", "frozen", "winter", "sand", "beach", "desert",
                "dune", "cloud", "clouds", "sky", "mountain", "landscape", "nature", "sea", "water", "ocean",
                "forest", "tree", "trees", "field", "rock", "stone", "dust", "smoke", "fog", "milky", "galaxy"}
# a source photo (fresh lemongrass) must show the ingredient itself, not a meal or a market made with it
DISH_WORDS = {"soup", "stew", "curry", "dish", "noodles", "noodle", "pork", "chicken", "beef", "meat", "fish",
              "shrimp", "prawn", "rice", "salad", "meal", "dinner", "lunch", "restaurant", "market", "stall",
              "cooking", "cooked", "braised", "fried", "grilled", "plate", "recipe", "cuisine", "sauce",
              "pho", "tom", "yum", "drink", "cocktail", "tea", "street", "vendor", "skewer", "barbecue"}
# words that say the photo shows the raw ingredient clearly: ranked first
FRESH_WORDS = {"fresh", "isolated", "stalk", "stalks", "stem", "stems", "leaves", "leaf", "plant", "herb",
               "herbs", "raw", "bunch", "harvest", "closeup", "close", "white", "background", "fruit", "fruits",
               "flower", "flowers", "pods", "peel", "whole", "organic", "ingredient"}
# a year from before 2000 in a title means an archive item, not a product photo
OLD_YEAR = re.compile(r"\b1[6-9]\d\d\b")
# a one-word name (e.g. "Benzoate") is only trusted when the photo also looks like a product shot
PRODUCT_CONTEXT_WORDS = {"powder", "crystal", "crystals", "granule", "granules", "chemical", "chemicals", "salt",
                         "liquid", "bottle", "jar", "bag", "sack", "bowl", "spoon", "lab", "laboratory",
                         "ingredient", "ingredients", "preservative", "additive", "sample", "flakes", "pellets",
                         "solution", "food", "cosmetic", "industrial", "packaging", "container", "beaker", "flask"}


@dataclass
class StockPhoto:
    path: str
    provider: str
    title: str = ""
    author: str = ""
    licence: str = ""
    page_url: str = ""
    query: str = ""
    width: int = 0
    height: int = 0

    def credit(self) -> dict:
        return asdict(self)


@dataclass
class _Hit:
    url: str
    provider: str
    text: str
    width: int = 0
    height: int = 0
    title: str = ""
    author: str = ""
    licence: str = ""
    page_url: str = ""
    extra: dict = field(default_factory=dict)


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower())]


# words that name what kind of product it is, not what it tastes / smells / looks like
# only these make a "source photo" (mangoes for Mango Flavour); "Baking Powder" is not made of baking
KIND_WORDS = {"flavour", "flavor", "flavours", "flavors", "flavouring", "flavoring", "essence", "essences",
              "fragrance", "perfume", "aroma", "extract", "concentrate", "emulsion", "colour", "color", "colours",
              "colors", "oil", "oils", "dye", "pigment", "essential"}
# words removed from the name before what is left becomes the source ("Natural Mango Flavour" -> "mango")
FILLER_WORDS = KIND_WORDS | {"powder", "paste", "syrup", "compound", "natural", "artificial", "nature",
                             "identical", "liquid", "food", "grade"}
# the form of the product: kept in the name phrase a photo must mention ("baking powder", not "baking")
FORM_WORDS = {"powder", "liquid", "oil", "crystal", "crystals", "granules", "flakes", "paste", "syrup"}
# photos tagged with one of these show a different product, unless the product's own name says it
OTHER_PRODUCTS = {"cocoa", "chocolate", "cinnamon", "turmeric", "paprika", "chili", "chilli", "curry",
                  "coffee", "matcha", "cumin", "henna", "cocaine", "drug", "drugs", "spice", "spices",
                  "pepper", "masala", "saffron", "makeup", "cosmetics", "powdered", "washing", "laundry",
                  "detergent", "cleaning", "bleach", "soap", "dishwashing"}
# a look-alike photo ("yellow liquid in glass bottle") must not show a different, named product
LOOKALIKE_CONFLICTS = {"olive", "oil", "honey", "beer", "wine", "whisky", "whiskey", "juice", "milk", "coffee",
                       "tea", "perfume", "vinegar", "sauce", "soap", "shampoo", "medicine", "pills", "tablets",
                       "flour", "sugar", "salt", "lotion", "cream", "petrol", "fuel"} | OTHER_PRODUCTS


def subject_from_name(name: str) -> str:
    """"Mango Flavour" -> "mango", "Lavender Essential Oil" -> "lavender"; "" when nothing is left."""
    words = [w for w in re.findall(r"[A-Za-z]+", re.sub(r"\(.*?\)", " ", name or ""))
             if w.lower() not in FILLER_WORDS | STOP_WORDS]
    named_kind = any(w in KIND_WORDS for w in _words(name))
    return " ".join(words).lower() if named_kind and 0 < len(words) <= 3 else ""


def is_code(name: str) -> bool:
    """CAS numbers, E-numbers (E211), INS / EC codes and other ids: they match archive catalogue numbers,
    not photos of the product."""
    n = name.strip()
    if re.search(r"\d{2,}-\d{2}-\d", n):
        return True
    if re.fullmatch(r"(?i)(e|ins|ec|fema|cas|cid|un)?[\s-]?\d[\d\s.\-/a-z]*", n):
        return True
    return sum(c.isdigit() for c in n) >= 3 or not re.search(r"[a-zA-Z]{3,}", n)


def key_words(query: str) -> list[str]:
    """The words of a query that a matching photo must mention."""
    return [w for w in _words(query) if w not in STOP_WORDS and len(w) > 2 and not w.isdigit()]


class StockPhotoSearcher:
    """Searches the stock libraries in turn and downloads the best matching photo.

    ``http_get(url, params=..., headers=..., timeout=...)`` can be injected (tests never touch the network);
    it must return an object with ``status_code``, ``json()`` and ``content``.
    """

    def __init__(self, cfg: dict | None = None, http_get: Callable[..., Any] | None = None):
        self.cfg = cfg or {}
        self._http_get = http_get

    # ------------------------------------------------------------ settings
    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True)) and bool(self.active_providers())

    def active_providers(self) -> list[str]:
        order = self.cfg.get("providers") or list(PROVIDERS)
        out = []
        for name in order:
            if name == "pexels" and self.cfg.get("pexels_api_key"):
                out.append(name)
            elif name == "pixabay" and self.cfg.get("pixabay_api_key"):
                out.append(name)
            elif name == "openverse" and self.cfg.get("openverse_enabled", True):
                out.append(name)
        return out

    def _get(self, url: str, params: dict | None = None, headers: dict | None = None):
        timeout = float(self.cfg.get("timeout_seconds", 15))
        hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
        if self._http_get:
            return self._http_get(url, params=params, headers=hdrs, timeout=timeout)
        import requests
        return requests.get(url, params=params, headers=hdrs, timeout=timeout)

    # ------------------------------------------------------------ queries
    def queries(self, product: ProductData) -> list[tuple[str, bool]]:
        """(query, generic) pairs: the product's own names first, then a generic look-alike photo."""
        out: list[tuple[str, bool]] = []
        seen: set[str] = set()

        def add(q: str, generic: bool = False) -> None:
            q = re.sub(r"\s+", " ", q).strip()
            if q and q.lower() not in seen and key_words(q):
                seen.add(q.lower())
                out.append((q, generic))

        name = re.sub(r"\(.*?\)", " ", product.product_name)
        add(name)
        for syn in product.synonyms[:4]:
            if len(syn) <= 40 and not is_code(syn):  # skip CAS numbers, E-numbers and other codes
                add(syn)
        if self.cfg.get("allow_generic", True):
            look = (product.appearance or "").lower()
            colour = next((c for c in ("white", "yellow", "orange", "red", "green", "blue", "brown", "black",
                                       "pink", "purple", "golden", "clear") if c in look), "white")
            liquid = any(w in look for w in ("liquid", "oil", "solution", "syrup", "gel"))
            if liquid:
                add(f"{'clear' if colour == 'white' else colour} liquid in glass bottle", True)
            else:
                add(f"{colour} powder in bowl", True)
                add(f"{colour} powder", True)
        return out

    # ------------------------------------------------------------ providers
    def _pexels(self, query: str) -> list[_Hit]:
        resp = self._get(PEXELS_URL, params={"query": query, "per_page": 20},
                         headers={"Authorization": self.cfg.get("pexels_api_key", "")})
        if getattr(resp, "status_code", 200) != 200:
            raise RuntimeError(f"Pexels answered {getattr(resp, 'status_code', '?')}")
        hits = []
        for ph in (resp.json() or {}).get("photos", []) or []:
            src = ph.get("src") or {}
            url = src.get("large2x") or src.get("large") or src.get("original")
            if not url:
                continue
            hits.append(_Hit(url=url, provider="pexels", text=ph.get("alt") or "", width=int(ph.get("width") or 0),
                             height=int(ph.get("height") or 0), title=ph.get("alt") or "",
                             author=ph.get("photographer") or "", licence="Pexels License (free commercial use)",
                             page_url=ph.get("url") or ""))
        return hits

    def _pixabay(self, query: str) -> list[_Hit]:
        resp = self._get(PIXABAY_URL, params={"key": self.cfg.get("pixabay_api_key", ""), "q": query[:100],
                                              "image_type": "photo", "safesearch": "true", "per_page": 20})
        if getattr(resp, "status_code", 200) != 200:
            raise RuntimeError(f"Pixabay answered {getattr(resp, 'status_code', '?')}")
        hits = []
        for ph in (resp.json() or {}).get("hits", []) or []:
            url = ph.get("largeImageURL") or ph.get("webformatURL")
            if not url:
                continue
            hits.append(_Hit(url=url, provider="pixabay", text=ph.get("tags") or "",
                             width=int(ph.get("imageWidth") or 0), height=int(ph.get("imageHeight") or 0),
                             title=ph.get("tags") or "", author=ph.get("user") or "",
                             licence="Pixabay Content License (free commercial use)", page_url=ph.get("pageURL") or ""))
        return hits

    def _openverse(self, query: str) -> list[_Hit]:
        licences = self.cfg.get("openverse_licenses") or "cc0,pdm"
        resp = self._get(OPENVERSE_URL, params={"q": query, "license": licences, "page_size": 20,
                                                "mature": "false", "category": "photograph"})
        if getattr(resp, "status_code", 200) != 200:
            raise RuntimeError(f"Openverse answered {getattr(resp, 'status_code', '?')}")
        allowed = {x.strip().lower() for x in licences.split(",")}
        hits = []
        for ph in (resp.json() or {}).get("results", []) or []:
            lic = str(ph.get("license") or "").lower()
            if lic not in allowed:  # double check: only free-for-commercial-use, no-credit licences
                continue
            tags = " ".join(t.get("name", "") for t in ph.get("tags") or [] if isinstance(t, dict))
            hits.append(_Hit(url=ph.get("url") or "", provider="openverse", text=f"{ph.get('title') or ''} {tags}",
                             width=int(ph.get("width") or 0), height=int(ph.get("height") or 0),
                             title=ph.get("title") or "", author=ph.get("creator") or "",
                             licence=("CC0 (public domain)" if lic == "cc0" else "Public Domain Mark"),
                             page_url=ph.get("foreign_landing_url") or ""))
        return [h for h in hits if h.url]

    def search(self, provider: str, query: str) -> list[_Hit]:
        return {"pexels": self._pexels, "pixabay": self._pixabay, "openverse": self._openverse}[provider](query)

    # ------------------------------------------------------------ choosing
    def relevant(self, hit: _Hit, query: str, generic: bool) -> bool:
        words = set(_words(hit.text))
        if words & BRAND_WORDS or words & OFF_TOPIC_WORDS or OLD_YEAR.search(hit.text or ""):
            return False
        need = key_words(query)
        if generic:  # "white powder in bowl": the photo must show a powder/liquid as a product, not snow
            if words & NATURE_WORDS:
                return False
            form = [w for w in ("powder", "liquid", "oil") if w in query.lower()]
            if form and not any(f in words or f + "s" in words for f in form):
                return False
            return bool(words & (PRODUCT_CONTEXT_WORDS - set(form)))
        if not need or any(any(c.isdigit() for c in w) for w in need):
            return False                     # codes match catalogue numbers, not products
        if not all(w in words or w + "s" in words or w.rstrip("s") in words for w in need):
            return False
        # "Baking Powder" needs the words together: a cocoa photo tagged "baking, cocoa powder" is not it
        phrase = [w for w in _words(query) if w not in STOP_WORDS or w in FORM_WORDS]
        if len(phrase) > 1:
            text = " ".join(_words(hit.text))
            if not re.search(r"\b" + r"\s+".join(re.escape(w) + "s?" for w in phrase) + r"\b", text):
                return False
        # one-word names ("Benzoate", "Borax") also need a hint that the photo shows a product
        return len(need) > 1 or bool(words & PRODUCT_CONTEXT_WORDS)

    def score(self, hit: _Hit) -> float:
        min_w = int(self.cfg.get("min_width", 800))
        if hit.width and hit.width < min_w:
            return -1
        if not hit.width or not hit.height:
            return 0.4
        ratio = hit.width / hit.height
        shape = 1 - min(abs(1.15 - ratio), 1.2) / 1.2   # square to slightly wide photos fit every ad size
        size = min(hit.width * hit.height, 3000 * 2000) / (3000 * 2000)
        return shape * 0.7 + size * 0.3

    def download(self, hit: _Hit, dest: Path) -> Path | None:
        try:
            resp = self._get(hit.url)
            if getattr(resp, "status_code", 200) != 200:
                return None
            data = resp.content
            if not data or len(data) > 25 * 1024 * 1024:
                return None
            img = Image.open(io.BytesIO(data))
            img.load()
            img = ImageOps.exif_transpose(img).convert("RGB")
            if min(img.size) < 400:
                return None
            img.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
            dest.parent.mkdir(parents=True, exist_ok=True)
            out = dest.with_suffix(".jpg")
            img.save(out, "JPEG", quality=92)
            hit.width, hit.height = img.size
            return out
        except Exception as exc:
            log.debug("Skipping stock photo %s: %s", hit.url, exc)
            return None

    def subject_queries(self, product: ProductData) -> list[str]:
        """What to show next to the product: "Mango Flavour" -> "fresh mangoes" (from the AI) and "mango".
        Only for products named after what they taste / smell / look like (flavours, essences, oils, colours):
        a preservative shown next to pickles reads as a pickle ad."""
        out: list[str] = []
        if not subject_from_name(product.product_name) and not self._made_from(product):
            return out
        name_subject = subject_from_name(product.product_name)
        for q in (product.photo_subject, name_subject, f"fresh {name_subject}" if name_subject else ""):
            q = re.sub(r"\s+", " ", q or "").strip()
            if q and key_words(q) and not is_code(q) and q.lower() not in (x.lower() for x in out):
                out.append(q)
        return out[:3]

    @staticmethod
    def _made_from(product: ProductData) -> bool:
        """"Shrimp Powder" -> "fresh shrimp": the AI's source photo names what the product is made of (a word of
        its name). "Sodium Benzoate" -> "pickled vegetables" is only what it is used in: not shown."""
        subject = set(_words(product.photo_subject))
        name = {w for w in _words(product.product_name) if w not in FILLER_WORDS | STOP_WORDS and len(w) > 2}
        return bool(subject and name and any(w in subject or w + "s" in subject or w.rstrip("s") in subject
                                             for w in name))

    def find_subject(self, product: ProductData, dest_dir: Path, stop_event: threading.Event | None = None,
                     accept: Callable[[Path], bool] | None = None) -> StockPhoto | None:
        """A free photo of the product's natural source (the mangoes for mango flavour), or None."""
        if not self.enabled:
            return None
        return self._find_from(product, [(q, False) for q in self.subject_queries(product)], dest_dir,
                               stop_event, accept, prefix="subject", conflicts=False)

    def find(self, product: ProductData, dest_dir: Path, stop_event: threading.Event | None = None,
             accept: Callable[[Path], bool] | None = None, generic: bool = True,
             only_generic: bool = False) -> StockPhoto | None:
        """The best free photo for the product, downloaded into dest_dir, or None.
        ``accept(path)`` (the AI quality check) can refuse a downloaded photo; the next one is tried.
        ``generic=False`` skips look-alike photos (used when a photo of the product's source is shown)."""
        if not self.enabled:
            return None
        queries = [(q, g) for q, g in self.queries(product) if (generic or not g) and (g or not only_generic)]
        return self._find_from(product, queries, dest_dir, stop_event, accept, prefix="stock")

    def _find_from(self, product: ProductData, queries: list[tuple[str, bool]], dest_dir: Path,
                   stop_event: threading.Event | None, accept: Callable[[Path], bool] | None,
                   prefix: str = "stock", conflicts: bool = True) -> StockPhoto | None:
        providers = self.active_providers()
        failed: set[str] = set()
        own = set(_words(f"{product.product_name} {product.appearance} {' '.join(product.synonyms)} "
                         f"{product.photo_subject}"))
        for query, generic in queries:
            for provider in providers:
                if provider in failed:
                    continue
                if stop_event is not None and stop_event.is_set():
                    from .utils import CancelledError
                    raise CancelledError("stopped by user")
                try:
                    hits = self.search(provider, query)
                except Exception as exc:
                    log.warning("%s photo search failed: %s", provider.title(), exc)
                    failed.add(provider)
                    continue
                good = [h for h in hits if self.relevant(h, query, generic) and self.score(h) >= 0
                        and not (conflicts and (set(_words(h.text))
                                                & (LOOKALIKE_CONFLICTS if generic else OTHER_PRODUCTS)) - own)
                        and not (prefix == "subject" and set(_words(h.text)) & DISH_WORDS)]
                if prefix == "subject":   # plain photos of the ingredient first, then the biggest
                    good.sort(key=lambda h: (min(len(set(_words(h.text)) & FRESH_WORDS), 3), self.score(h)),
                              reverse=True)
                else:
                    good.sort(key=self.score, reverse=True)
                for i, hit in enumerate(good[:4]):
                    path = self.download(hit, dest_dir / f"{prefix}_{provider}_{i}")
                    if path and accept is not None and not accept(path):
                        continue
                    if path:
                        log.info("Free stock photo for %s from %s (%s): %s", product.product_name,
                                 provider.title(), hit.licence, hit.page_url or hit.url)
                        return StockPhoto(path=str(path), provider=provider, title=hit.title[:200],
                                          author=hit.author, licence=hit.licence, page_url=hit.page_url,
                                          query=query, width=hit.width, height=hit.height)
        if queries:
            log.info("No free %s photo matched %s.", prefix, product.product_name)
        return None

    def test(self) -> str:
        """Checks each provider with a sample search. Returns a short report."""
        lines = []
        for provider in PROVIDERS:
            if provider not in self.active_providers():
                lines.append(f"{provider.title()}: off (no API key)" if provider != "openverse"
                             else "Openverse: off")
                continue
            try:
                n = len(self.search(provider, "baking soda"))
                lines.append(f"{provider.title()}: working ({n} photos for 'baking soda')")
            except Exception as exc:
                lines.append(f"{provider.title()}: not working ({exc})")
        return "\n".join(lines)


__all__ = ["StockPhotoSearcher", "StockPhoto", "PROVIDERS", "key_words", "is_code", "subject_from_name"]
