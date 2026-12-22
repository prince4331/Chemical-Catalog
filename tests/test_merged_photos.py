"""Spelling fix prompt, source photos (mangoes for mango flavour) and merged-photo ads. No network."""
from pathlib import Path

from PIL import Image

from core.commercial import compose_photo
from core.llm_client import build_messages
from core.media_studio import AdComposer, BackgroundRemover, MediaStudio
from core.models import ProductData, ProductInput
from core.stock_photos import StockPhotoSearcher, subject_from_name
from tests.test_stock_and_styles import BRAND, FakeHTTP, jpeg


def mango() -> ProductData:
    return ProductData("Mango Flavour", "Food Grade", appearance="Pale yellow liquid",
                       standard_packaging=["1kg Bottle"], photo_subject="fresh mangoes")


def test_prompt_asks_to_fix_spelling_and_for_a_photo_subject():
    system = build_messages(ProductInput("Msngo flavor"), "", {})[0]["content"]
    assert "misspell" in system and "photo_subject" in system
    assert ProductData.from_dict({"product_name": "Mango Flavour", "photo_subject": "fresh mangoes",
                                  "website_full_description": "x", "facebook_short_caption": "y"}
                                 ).photo_subject == "fresh mangoes"


def test_subject_comes_from_the_ai_and_the_name():
    assert subject_from_name("Mango Flavour") == "mango"
    assert subject_from_name("Vanilla Essence (Food Grade)") == "vanilla"
    assert subject_from_name("Sodium Benzoate") == ""
    assert StockPhotoSearcher({}).subject_queries(mango()) == ["fresh mangoes", "mango", "fresh mango"]
    # a preservative next to pickles reads as a pickle ad: chemicals get no source photo
    benzoate = ProductData("Sodium Benzoate", "Food Grade", photo_subject="pickled vegetables")
    assert StockPhotoSearcher({}).subject_queries(benzoate) == []


def test_lookalike_photo_of_another_product_is_refused(tmp_path):
    http = FakeHTTP(openverse={"results": [
        {"url": "https://img.ov.example/olive.jpg", "license": "cc0", "title": "olive oil yellow liquid glass bottle",
         "width": 3000, "height": 2000}]})
    p = ProductData("Lemon Flavour", "Food Grade", appearance="Yellow liquid")
    assert StockPhotoSearcher({}, http_get=http).find(p, tmp_path) is None


def test_mango_photo_is_found_and_merged_with_the_product(tmp_path):
    http = FakeHTTP(openverse={"results": [{"url": "https://img.ov.example/m.jpg", "license": "cc0",
                                            "title": "fresh mangoes", "width": 3000, "height": 2000}]})
    media = MediaStudio(BRAND, {"enabled": False}, remover=BackgroundRemover(enabled=False),
                        photo_cfg={"order": ["stock"]}, stock=StockPhotoSearcher({}, http_get=http))
    res = media.get_product_photo(mango(), tmp_path)
    assert res.subject is not None and res.subject_credit["query"] == "fresh mangoes"
    plain = media.make_ad(mango(), None, tmp_path / "plain.png")
    merged = media.make_ad(mango(), None, tmp_path / "merged.png", subject=res.subject)
    assert Image.open(merged).size == (1080, 1080)
    assert Image.open(plain).tobytes() != Image.open(merged).tobytes()


def test_inset_and_front_layouts_in_every_size():
    c = AdComposer(BRAND)
    photo = Image.new("RGB", (1600, 1200), (240, 200, 60))
    fruit = Image.new("RGB", (900, 900), (250, 160, 20))
    prod = Image.new("RGBA", (300, 600), (255, 255, 255, 255))
    for size in [(1080, 1080), (1080, 1350), (1920, 1080), (1080, 1920)]:
        for style in ("photo_split", "photo_top"):
            a = compose_photo(c, mango(), photo, size, style=style, inset=fruit)
            b = compose_photo(c, mango(), photo, size, style=style, front=prod)
            assert a.size == b.size == size


def test_no_drawn_package_when_there_is_no_real_photo(monkeypatch):
    import core.media_studio as ms
    calls = []
    monkeypatch.setattr(ms, "draw_package_mockup", lambda *a, **k: calls.append(1) or Image.new("RGBA", (10, 10)))
    c = AdComposer(BRAND)
    fruit = Image.new("RGB", (900, 900), (250, 160, 20))
    for template in ("commercial", "product_studio", "product_hero"):
        assert c.compose(mango(), None, template, "1080x1080").size == (1080, 1080)
        assert c.compose(mango(), None, template, "1080x1350", subject=fruit).size == (1080, 1350)
    assert calls == []
