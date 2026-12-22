"""Commercial ad look, AI ad image (mocked), ad copy from the AI and the settings switch."""
import base64
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from core.commercial import (appearance_rgb, default_benefits, default_headline, dominant_colour, mood_colour,
                             parse_hex)
from core.config import Settings
from core.media_studio import AD_SIZES, AdComposer, load_templates
from core.models import JobOptions, JobResult, ProductData, ProductInput
from core.product_photos import PhotoGenerator
from tests.conftest import SAMPLE_JSON
from tests.test_pipeline_video import make_pipeline


def beta() -> ProductData:
    return ProductData("Beta Carotene", "Food Grade", "C40H56", "7235-40-7", ["Food Grade", "Cosmetic Grade"],
                       ["China"], ["25kg Drum"], ["Beverages"], "Overview", "cap",
                       appearance="Orange-red crystalline powder", ad_headline="Nature's Brightest Colour",
                       ad_benefits=["Rich natural colour", "Vitamin A source", "Bulk stock ready"],
                       ad_color="#F57C00", ad_props=["fresh carrots", "orange juice"])


class FakeImages:
    """Stand-in for the image API: records generate/edit calls and returns a solid image."""

    def __init__(self, colour=(20, 160, 90), fail=False):
        im = Image.new("RGB", (1024, 1024), colour)
        import io
        buf = io.BytesIO()
        im.save(buf, "PNG")
        self.png = buf.getvalue()
        self.calls = []
        self.fail = fail
        self.images = SimpleNamespace(generate=lambda **kw: self._do("generate", kw),
                                      edit=lambda **kw: self._do("edit", kw))

    def _do(self, kind, kw):
        if "image" in kw:
            kw = dict(kw, image_name=Path(kw["image"].name).name)
            kw.pop("image")
        self.calls.append((kind, kw))
        if self.fail:
            raise RuntimeError("quota exceeded")
        return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(self.png).decode())])


def test_colours_and_copy_fallbacks():
    assert appearance_rgb(beta()) == (245, 124, 0)            # "orange" comes first in "Orange-red"
    assert appearance_rgb(ProductData("X", appearance="White crystalline powder")) is None
    assert parse_hex("#f57c00") == (245, 124, 0) and parse_hex("orange") is None
    plain = ProductData("Citric Acid", "Food Chemical", grades_available=["Food Grade"], common_origins=["China"])
    assert default_headline(plain) == "Premium Food Grade"
    assert default_benefits(plain) == ["Food Grade", "Imported from China", "Bulk stock ready"]
    assert default_headline(beta()) == "Nature's Brightest Colour"
    red = Image.new("RGBA", (100, 100), (220, 30, 30, 255))
    assert dominant_colour(red)[0] > 180
    m = mood_colour(beta(), None, (0, 0, 255))
    assert m[0] > m[2]                                          # warm, from the AI's colour


def test_ai_ad_fields_parsed():
    data = dict(SAMPLE_JSON, ad_headline="Pure Sour Power", ad_benefits=["Food grade", "Fast dissolving",
                                                                          "Bulk ready", "extra"],
                ad_color="#2E7D32", ad_props=["lemons", "soda glass"])
    p = ProductData.from_dict(data)
    assert p.ad_headline == "Pure Sour Power" and len(p.ad_benefits) == 3 and p.ad_props == ["lemons", "soda glass"]
    assert ProductData.from_dict(SAMPLE_JSON).ad_benefits == []  # optional


@pytest.mark.parametrize("size", list(AD_SIZES))
def test_commercial_layout_renders(settings, product_photo, size):
    comp = AdComposer(settings.effective()["brand"])
    cut = Image.open(product_photo).convert("RGBA")
    for cutout in (cut, None):                                  # photo, and printed mock-up
        ad = comp.compose(beta(), cutout, "commercial", size)
        assert ad.size == AD_SIZES[size]
    scene = Image.new("RGB", (1024, 1024), (30, 120, 200))
    assert comp.compose(beta(), None, "commercial", size, ai_scene=scene).size == AD_SIZES[size]


def test_commercial_is_colourful_not_a_white_card(settings):
    ad = AdComposer(settings.effective()["brand"]).compose(beta(), None, "commercial", "1080x1080").convert("RGB")
    px = [ad.getpixel((x, y)) for x in range(0, 1080, 30) for y in range(0, 1000, 30)]
    warm = sum(1 for r, g, b in px if r > b + 40)
    white = sum(1 for r, g, b in px if min(r, g, b) > 235)
    assert warm / len(px) > 0.5 and white / len(px) < 0.15


def test_default_template_is_commercial():
    t = load_templates()
    assert t["commercial"]["layout"] == "commercial"
    defaults = json.loads((Path(__file__).parent.parent / "config" / "settings.default.json").read_text())
    assert defaults["brand"]["template"] == "commercial"
    assert defaults["product_photo"]["ad_style"] == "design"   # AI image is off unless chosen


def test_old_settings_switch_to_commercial(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"brand": {"template": "corporate_blue"}}))
    assert Settings(path=p).get("brand", "template") == "commercial"
    p.write_text(json.dumps({"brand": {"template": "dark_premium"}, "product_photo": {"ad_style": "design"}}))
    assert Settings(path=p).get("brand", "template") == "dark_premium"  # a later choice is kept


def test_scene_and_edit_prompts(tmp_path, product_photo):
    gen = PhotoGenerator({"ai_model": "gpt-image-1", "ai_base_url": "u", "ai_api_key": "k"})
    scene = gen.build_prompt(beta(), "scene")
    assert "fresh carrots" in scene and "centre of the frame" in scene and "no watermark" in scene and "no logos" in scene
    branded = PhotoGenerator({"brand_name": "SM Corporation"}).build_prompt(beta(), "scene")
    assert '"SM Corporation"' in branded and f'"{beta().product_name}"' in branded   # YOUR label, no one else's
    edit = gen.build_prompt(beta(), "edit")
    assert "Keep the product exactly" in edit
    fake = FakeImages()
    gen._client = fake
    gen.generate(beta(), tmp_path / "e", mode="edit", source_image=product_photo)
    gen.generate(beta(), tmp_path / "s", mode="edit")             # no photo -> scene
    assert [c[0] for c in fake.calls] == ["edit", "generate"]
    assert fake.calls[0][1]["image_name"] == "photo.png"


def _ai_pipeline(settings, product_photo, fake, folder=None):
    settings.set("product_photo", "ai_model", "gpt-image-1")
    settings.set("product_photo", "ai_api_key", "k")
    settings.set("product_photo", "ai_generate", True)
    if folder:
        settings.set("product_photo", "photos_folder", str(folder))
    settings.save()
    pipe = make_pipeline(settings, product_photo)
    from core.product_photos import PhotoLibrary
    pcfg = settings.effective()["product_photo"]
    pipe.media.photo_cfg = pcfg
    pipe.media.library = PhotoLibrary(pcfg.get("photos_folder", ""))
    pipe.media.generator = PhotoGenerator(pcfg, client=fake)
    return pipe


def test_pipeline_ai_ad_uses_own_photo(settings, product_photo, tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "citric-acid-monohydrate.png").write_bytes(product_photo.read_bytes())
    fake = FakeImages()
    pipe = _ai_pipeline(settings, product_photo, fake, folder)
    job = pipe.run(JobResult(input=ProductInput("citric acid monohydrate")),
                   JobOptions(generate_ad_image=True, export_excel=False, ad_style="ai"), threading.Event())
    assert job.status == "done", job.errors
    assert (Path(job.output_dir) / "ai_scene.png").exists()
    assert [c[0] for c in fake.calls] == ["edit"]                # one paid call, with the real photo
    # the green AI scene fills the ad
    ad = Image.open(job.ad_image).convert("RGB")
    assert ad.getpixel((900, 500))[1] > 120


def test_pipeline_ai_ad_never_edits_web_photos_and_skips_photo_ai(settings, product_photo):
    fake = FakeImages()
    pipe = _ai_pipeline(settings, product_photo, fake)
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False, ad_style="ai"), threading.Event())
    assert job.status == "done", job.errors
    assert [c[0] for c in fake.calls] == ["generate"]            # scene only, no extra package photo


def test_pipeline_ai_failure_falls_back_to_design(settings, product_photo):
    pipe = _ai_pipeline(settings, product_photo, FakeImages(fail=True))
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False, ad_style="ai"), threading.Event())
    assert Path(job.ad_image).exists()
    assert any("built-in design" in e for e in job.errors)


def test_pipeline_design_style_makes_no_ai_call(settings, product_photo):
    fake = FakeImages()
    pipe = _ai_pipeline(settings, product_photo, fake)
    settings.set("product_photo", "order", ["folder", "web"])
    pipe.media.photo_cfg["order"] = ["folder", "web"]
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False, ad_style="design"), threading.Event())
    assert job.status == "done" and fake.calls == []


def test_design_style_never_makes_an_ai_photo_even_with_ai_in_the_photo_order(settings, product_photo):
    fake = FakeImages()
    pipe = _ai_pipeline(settings, product_photo, fake)
    pipe.media.photo_cfg["order"] = ["folder", "ai", "web"]
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False, ad_style="design"), threading.Event())
    assert job.status == "done" and fake.calls == []
