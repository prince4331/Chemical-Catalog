"""Data models: the product record produced by the AI engine and the batch job."""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from .utils import as_list

CATEGORIES = ["Industrial Chemical", "Food Grade", "Cosmetic", "General Product"]

PRODUCT_FIELDS = [
    "product_name", "category", "chemical_formula", "cas_number", "grades_available",
    "common_origins", "standard_packaging", "key_applications",
    "website_full_description", "facebook_short_caption",
]
LIST_FIELDS = {"grades_available", "common_origins", "standard_packaging", "key_applications", "synonyms",
               "ad_benefits", "ad_props"}
OPTIONAL_STR_FIELDS = ["appearance", "iupac_name", "molecular_weight", "smiles", "pubchem_cid",
                       "chebi_id", "hmdb_id", "e_number", "data_source", "chemical_specs_text",
                       "description_body", "caption_body", "ad_headline", "ad_color", "photo_subject"]


def normalize_category(value: str | None) -> str:
    v = (value or "").strip().lower()
    if not v:
        return "General Product"
    if "food" in v:
        return "Food Grade"
    if "cosmet" in v or "personal care" in v or "skin" in v:
        return "Cosmetic"
    if "industr" in v or "chemical" in v or "technical" in v:
        return "Industrial Chemical"
    for c in CATEGORIES:
        if c.lower() == v:
            return c
    return "General Product"


@dataclass
class ProductData:
    product_name: str
    category: str = "General Product"
    chemical_formula: str = "N/A"
    cas_number: str = "N/A"
    grades_available: list[str] = field(default_factory=list)
    common_origins: list[str] = field(default_factory=list)
    standard_packaging: list[str] = field(default_factory=list)
    key_applications: list[str] = field(default_factory=list)
    website_full_description: str = ""
    facebook_short_caption: str = ""
    # Optional extras. The AI may fill appearance/synonyms; the rest come from PubChem.
    appearance: str = ""
    synonyms: list[str] = field(default_factory=list)
    iupac_name: str = ""
    molecular_weight: str = ""
    smiles: str = ""
    pubchem_cid: str = ""
    chebi_id: str = ""
    hmdb_id: str = ""
    e_number: str = ""
    data_source: str = ""
    # Text spec block (formula, CAS, IUPAC, bonds...) and the AI's own text before that block was added.
    chemical_specs_text: str = ""
    description_body: str = ""
    caption_body: str = ""
    # Ad copy and look suggested by the AI (all optional; the ad falls back to sensible defaults).
    ad_headline: str = ""
    ad_color: str = ""
    ad_benefits: list[str] = field(default_factory=list)
    ad_props: list[str] = field(default_factory=list)
    photo_subject: str = ""      # what an ad photo should show besides the product, e.g. "fresh mangoes"

    @classmethod
    def from_dict(cls, data: dict[str, Any], fallback_name: str = "") -> "ProductData":
        if not isinstance(data, dict):
            raise ValueError("AI response is not a JSON object")
        name = str(data.get("product_name") or fallback_name or "").strip()
        if not name:
            raise ValueError("AI response has no product_name")

        def clean_str(key: str, default: str = "N/A") -> str:
            v = data.get(key)
            if v is None or (isinstance(v, str) and not v.strip()):
                return default
            if isinstance(v, (list, tuple)):
                v = ", ".join(map(str, v))
            v = str(v).strip()
            return default if v.lower() in {"none", "null", "n/a", "na", "-", "not applicable"} else v

        obj = cls(
            product_name=name,
            category=normalize_category(data.get("category")),
            chemical_formula=clean_str("chemical_formula"),
            cas_number=clean_str("cas_number"),
            grades_available=as_list(data.get("grades_available")),
            common_origins=as_list(data.get("common_origins")),
            standard_packaging=as_list(data.get("standard_packaging")),
            key_applications=as_list(data.get("key_applications")),
            website_full_description=clean_str("website_full_description", ""),
            facebook_short_caption=clean_str("facebook_short_caption", ""),
        )
        for key in OPTIONAL_STR_FIELDS:
            setattr(obj, key, clean_str(key, ""))
        obj.synonyms = as_list(data.get("synonyms"))[:8]
        obj.ad_benefits = [b[:40] for b in as_list(data.get("ad_benefits"))][:3]
        obj.ad_props = as_list(data.get("ad_props"))[:4]
        obj.ad_headline = obj.ad_headline[:60]
        if not obj.website_full_description:
            raise ValueError("AI response has an empty website_full_description")
        if not obj.facebook_short_caption:
            raise ValueError("AI response has an empty facebook_short_caption")
        return obj

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def is_single_chemical(self) -> bool:
        return bool(self.smiles) or self.chemical_formula not in ("", "N/A") or self.cas_number not in ("", "N/A")

    def template_values(self) -> dict[str, Any]:
        """Flat values for {placeholder} substitution (lists joined by commas)."""
        out: dict[str, Any] = {}
        for k, v in self.to_dict().items():
            out[k] = ", ".join(v) if isinstance(v, list) else v
        return out


@dataclass
class ProductInput:
    """One line of user input (single entry or a row from .txt/.csv)."""
    name: str
    notes: str = ""
    price: str = ""
    moq: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class JobOptions:
    generate_ad_image: bool = True
    generate_spec_card: bool = False
    generate_video: bool = False
    export_excel: bool = True
    upload_website: bool = False
    post_facebook: bool = False
    # How the ad image is made: "" = use settings, "design" = free built-in design, "ai" = AI image.
    ad_style: str = ""
    # With "ai": put the real product photo into the AI scene (None = use settings).
    ai_use_my_photo: bool | None = None
    # How the promo video is made: "" = use settings, "slideshow" = free, "ai" = video AI (paid).
    video_style: str = ""


@dataclass
class JobResult:
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    input: ProductInput | None = None
    status: str = "queued"          # queued | running | done | failed | partial | cancelled
    step: str = ""
    product: ProductData | None = None
    source_image: str = ""
    ad_image: str = ""
    spec_card: str = ""
    structure_image: str = ""
    product_page: str = ""
    video: str = ""
    ai_scene_ok: bool = False      # an AI ad picture was made and accepted
    output_dir: str = ""
    website_result: str = ""
    facebook_result: str = ""
    errors: list[str] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    created_at: float = field(default_factory=time.time)

    @property
    def name(self) -> str:
        if self.product:
            return self.product.product_name
        return self.input.name if self.input else "?"
