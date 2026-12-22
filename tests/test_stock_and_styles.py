"""Free stock photos (all network calls mocked), per-product ad styles, colours and AI prompt safety."""
import io
import json
import threading
from pathlib import Path

import pytest
from PIL import Image

from core.commercial import (DESIGN_STYLES, compose_ai_scene, compose_commercial, compose_photo, mood_colour,
                             pick_style)
from core.config import Settings
from core.media_studio import AD_SIZES, AdComposer, MediaStudio, package_shape
from core.models import JobOptions, JobResult, ProductData, ProductInput
from core.product_photos import PhotoGenerator, safe_props
from core.stock_photos import StockPhotoSearcher, key_words
from tests.test_pipeline_video import make_pipeline

BRAND = {"company_name": "Demo Chemicals", "whatsapp": "+880 1XXX-XXXXXX", "accent_color": "#FFB300"}


def jpeg(colour=(236, 233, 226), size=(1600, 1200)) -> bytes:  # off-white, like the powders tested
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, "JPEG")
    return buf.getvalue()


class Resp:
    def __init__(self, status=200, data=None, content=b""):
        self.status_code = status
        self._data = data
        self.content = content

    def json(self):
        return self._data


class FakeHTTP:
    """Answers the three photo APIs and the photo downloads; records every call."""

    def __init__(self, pexels=None, pixabay=None, openverse=None, fail=()):
        self.answers = {"pexels": pexels or {"photos": []}, "pixabay": pixabay or {"hits": []},
                        "openverse": openverse or {"results": []}}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params or {}, headers or {}))
        for name in ("pexels", "pixabay", "openverse"):
            if f"{name}." in url and "/photos/" not in url and "img." not in url:
                if name in self.fail:
                    return Resp(500)
                return Resp(200, self.answers[name])
        return Resp(200, content=jpeg())

    def searches(self, name):
        return [c for c in self.calls if f"{name}." in c[0] and "img." not in c[0]]


def pexels_photo(alt, w=4000, h=3000, url="https://img.pexels.example/1.jpg"):
    return {"alt": alt, "width": w, "height": h, "photographer": "Ana", "url": "https://www.pexels.com/photo/1/",
            "src": {"large2x": url}}


def baking() -> ProductData:
    return ProductData("Sodium Bicarbonate (Food Grade)", "Food Chemical", "NaHCO3", "144-55-8", ["Food Grade"],
                       synonyms=["Baking soda", "144-55-8"], appearance="White crystalline powder",
                       ad_color="#9E9E9E")


# ------------------------------------------------------------------ stock photos
def test_queries_use_names_then_a_generic_look_alike():
    qs = StockPhotoSearcher({}).queries(baking())
    assert qs[0] == ("Sodium Bicarbonate", False)
    assert ("Baking soda", False) in qs
    assert not any("144-55-8" in q for q, _ in qs)            # CAS numbers are not searched
    assert ("white powder in bowl", True) in qs
    assert key_words("Sodium Bicarbonate food grade") == ["sodium", "bicarbonate"]


def test_only_openverse_runs_without_keys_and_off_means_off():
    assert StockPhotoSearcher({}).active_providers() == ["openverse"]
    s = StockPhotoSearcher({"pexels_api_key": "P", "pixabay_api_key": "X"})
    assert s.active_providers() == ["pexels", "pixabay", "openverse"]
    off = StockPhotoSearcher({"enabled": False, "pexels_api_key": "P"}, http_get=FakeHTTP())
    assert off.find(baking(), Path("/nonexistent")) is None


def test_pexels_picks_a_matching_photo_and_keeps_the_credit(tmp_path):
    http = FakeHTTP(pexels={"photos": [
        pexels_photo("A Coca-Cola bottle and baking soda"),                # brand: never used
        pexels_photo("Sugar cubes on a table"),                           # does not match
        pexels_photo("Baking soda in a wooden bowl", url="https://img.pexels.example/good.jpg")]})
    s = StockPhotoSearcher({"pexels_api_key": "PKEY", "providers": ["pexels"]}, http_get=http)
    found = s.find(baking(), tmp_path)
    assert found is not None and Path(found.path).exists()
    assert found.provider == "pexels" and found.author == "Ana" and "commercial" in found.licence
    assert found.query == "Baking soda"
    assert http.calls[-1][0] == "https://img.pexels.example/good.jpg"
    assert http.searches("pexels")[0][2]["Authorization"] == "PKEY"   # key goes in the header, not the URL


def test_openverse_accepts_only_cc0_and_public_domain(tmp_path):
    http = FakeHTTP(openverse={"results": [
        {"url": "https://img.ov.example/by.jpg", "license": "by", "title": "Sodium bicarbonate powder",
         "width": 3000, "height": 2000, "creator": "X"},
        {"url": "https://img.ov.example/cc0.jpg", "license": "cc0", "title": "Sodium bicarbonate",
         "tags": [{"name": "powder"}], "width": 3000, "height": 2000, "creator": "Y",
         "foreign_landing_url": "https://example.org/p"}]})
    found = StockPhotoSearcher({}, http_get=http).find(baking(), tmp_path)
    assert found.provider == "openverse" and found.licence.startswith("CC0")
    assert http.searches("openverse")[0][1]["license"] == "cc0,pdm"
    assert http.calls[-1][0] == "https://img.ov.example/cc0.jpg"


def test_a_failing_library_is_skipped_and_generic_photo_is_last_resort(tmp_path):
    http = FakeHTTP(pixabay={"hits": [{"largeImageURL": "https://img.px.example/w.jpg", "tags": "white, powder, bowl",
                                       "imageWidth": 3000, "imageHeight": 2000, "user": "u", "pageURL": "p"}]},
                    fail={"pexels"})
    s = StockPhotoSearcher({"pexels_api_key": "P", "pixabay_api_key": "X", "openverse_enabled": False},
                           http_get=http)
    found = s.find(baking(), tmp_path)
    assert found.provider == "pixabay" and found.query == "white powder in bowl"
    assert len(http.searches("pexels")) == 1                       # not asked again after it failed
    no_generic = StockPhotoSearcher({"pixabay_api_key": "X", "openverse_enabled": False, "allow_generic": False},
                                    http_get=FakeHTTP(pixabay=http.answers["pixabay"]))
    assert no_generic.find(baking(), tmp_path / "b") is None


def test_media_studio_uses_stock_photo_before_web(tmp_path, product_photo):
    http = FakeHTTP(openverse={"results": [{"url": "https://img.ov.example/a.jpg", "license": "pdm",
                                            "title": "Baking soda", "width": 2400, "height": 2000}]})
    web_calls = []
    from core.media_studio import BackgroundRemover, ImageSearcher
    searcher = ImageSearcher({}, search_fn=lambda q: web_calls.append(q) or [])
    media = MediaStudio(BRAND, {"enabled": True}, searcher=searcher, remover=BackgroundRemover(enabled=False),
                        photo_cfg={"order": ["folder", "stock", "web"]},
                        stock=StockPhotoSearcher({}, http_get=http))
    res = media.get_product_photo(baking(), tmp_path)
    assert res.kind == "stock" and res.credit["licence"] == "Public Domain Mark" and res.photo is not None
    assert web_calls == []
    out = media.make_ad(baking(), res.cutout, tmp_path / "ad.png", photo=res.photo, photo_kind="stock")
    assert Image.open(out).size == (1080, 1080)


def test_pipeline_saves_photo_credit(settings, product_photo):
    pipe = make_pipeline(settings, product_photo)
    http = FakeHTTP(openverse={"results": [{"url": "https://img.ov.example/a.jpg", "license": "cc0",
                                            "title": "Citric acid crystals", "width": 2400, "height": 2000}]})
    pipe.media.stock = StockPhotoSearcher({}, http_get=http)
    pipe.media.photo_cfg = {"order": ["folder", "stock", "web"]}
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False), threading.Event())
    assert job.status == "done", job.errors
    credit = json.loads((Path(job.output_dir) / "photo_credit.json").read_text())
    assert credit["provider"] == "openverse" and credit["licence"].startswith("CC0")


def test_settings_add_stock_once_and_env_keys(tmp_path, monkeypatch):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"product_photo": {"order": ["folder", "ai", "web"], "ad_style": "design"},
                             "image_search": {"query_suffix": "25kg bag product photo"}}))
    s = Settings(path=p)
    assert s.get("product_photo", "order") == ["folder", "stock", "ai", "web"]
    assert s.get("image_search", "query_suffix") == "product"
    assert s.get("stock_photos", "pexels_api_key") == "" and s.get("stock_photos", "openverse_enabled") is True
    s.set("product_photo", "order", ["folder", "web"])       # the user removes it later: it stays removed
    s.save()
    assert Settings(path=p).get("product_photo", "order") == ["folder", "web"]
    monkeypatch.setenv("B2B_PEXELS_API_KEY", "envkey")
    assert Settings(path=p).get("stock_photos", "pexels_api_key") == "envkey"


# ------------------------------------------------------------------ looks
def test_white_products_get_a_fresh_colour_not_grey():
    import colorsys
    for name in ("Sodium Bicarbonate", "Sodium Benzoate", "Citric Acid", "Kojic Acid"):
        p = ProductData(name, "Food Chemical", appearance="White powder", ad_color="#9E9E9E")
        mood = mood_colour(p, None, (128, 128, 128))
        assert colorsys.rgb_to_hsv(*(c / 255 for c in mood))[1] >= 0.5, name
    # a real product colour still wins
    assert mood_colour(ProductData("B", appearance="Orange powder"), None, (0, 0, 0))[0] > 200


def test_styles_differ_between_products_and_follow_the_choice():
    names = ["Sodium Bicarbonate", "Sodium Benzoate", "Citric Acid", "Glycerin", "Kojic Acid", "Beta Carotene",
             "Xanthan Gum", "Potassium Sorbate"]
    styles = {pick_style(ProductData(n)) for n in names}
    assert len(styles) >= 2 and styles <= set(DESIGN_STYLES)
    assert pick_style(ProductData("A")) == pick_style(ProductData("A"))      # same product, same look
    assert pick_style(ProductData("A"), "light") == "light"


@pytest.mark.parametrize("style", DESIGN_STYLES)
@pytest.mark.parametrize("size", list(AD_SIZES.values()))
def test_every_style_renders_every_size(style, size):
    c = AdComposer(BRAND)
    img = compose_commercial(c, baking(), None, size, style=style)
    assert img.size == size


@pytest.mark.parametrize("style", ["photo_split", "photo_top"])
@pytest.mark.parametrize("size", list(AD_SIZES.values()))
def test_photo_layouts_keep_words_off_the_photo(style, size):
    c = AdComposer(BRAND)
    photo = Image.new("RGB", (1600, 1200), (250, 0, 250))              # magenta stand-in photo
    img = compose_photo(c, baking(), photo, size, style=style).convert("RGB")
    W, H = size
    # the words sit on the colour panel: the left middle of a side-by-side ad shows no photo
    if style == "photo_split" and W >= H * 0.95 and not H > W * 1.1:
        assert img.getpixel((int(W * 0.06), H // 2)) != (250, 0, 250)
        assert img.getpixel((int(W * 0.85), H // 2))[0] > 200 and img.getpixel((int(W * 0.85), H // 2))[1] < 60


def test_ai_scene_border_is_trimmed():
    c = AdComposer(BRAND)
    scene = Image.new("RGB", (1000, 1000), (0, 200, 0))
    scene.paste((255, 0, 0), (900, 900, 1000, 1000))                   # a "watermark" in the corner
    img = compose_ai_scene(c, baking(), scene, (1080, 1080)).convert("RGB")
    reds = sum(1 for x in range(500, 1080, 20) for y in range(0, 990, 20)
               if img.getpixel((x, y))[0] > 230 and img.getpixel((x, y))[1] < 40)
    assert reds == 0


def test_package_shape_follows_packaging():
    assert package_shape(ProductData("A", standard_packaging=["25kg Bag"])) == "bag"
    assert package_shape(ProductData("A", standard_packaging=["200L Drum"], appearance="Clear liquid")) == "drum"
    assert package_shape(ProductData("A", standard_packaging=["1kg Bottle"], appearance="Clear liquid")) == "bottle"
    assert package_shape(ProductData("A", "Cosmetic Chemical", standard_packaging=["1kg Jar"])) == "jar"


def test_ai_prompts_ban_brands_and_watermarks():
    p = ProductData("Sodium Benzoate", appearance="White powder",
                    ad_props=["Coca-Cola bottle", "soda can", "fresh lemons", "plain glass jar"])
    assert safe_props(p.ad_props) == ["fresh lemons", "plain glass jar"]
    gen = PhotoGenerator({"ai_model": "m", "ai_base_url": "u", "ai_api_key": "k"})
    for mode in ("scene", "edit"):
        text = gen.build_prompt(p, mode)
        assert "Coca" not in text and "soda can" not in text and "fresh lemons" in text
        assert "watermark" in text and "brand" in text


def test_e_numbers_are_not_searched_and_archive_photos_are_refused(tmp_path):
    benzoate = ProductData("Sodium Benzoate (Food Grade)", "Food Chemical", "C7H5NaO2", "532-32-1", ["Food Grade"],
                           synonyms=["E211", "Benzoate of soda", "532-32-1"], appearance="White powder")
    s = StockPhotoSearcher({})
    assert not any(q in ("E211", "532-32-1") for q, _ in s.queries(benzoate))
    train = {"url": "https://img.ov.example/t.jpg", "license": "cc0", "width": 2400, "height": 2000,
             "title": "PB15 CLASS LOCOMOTIVE No 444 WITH TRAIN CREW Sodium Benzoate E211"}
    http = FakeHTTP(openverse={"results": [train]})
    assert StockPhotoSearcher({"allow_generic": False}, http_get=http).find(benzoate, tmp_path) is None
    from core.stock_photos import _Hit
    hit = _Hit(url="u", provider="openverse", text="Benzoate", width=2000, height=1600)
    assert not s.relevant(hit, "Benzoate", False)               # one word, nothing says it is a product
    hit.text = "Benzoate preservative powder in a jar"
    assert s.relevant(hit, "Benzoate", False)
