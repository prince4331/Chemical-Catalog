"""A found photo must look like the product: no brown cocoa photo for white baking powder. No network."""
from PIL import Image

from core.media_studio import BackgroundRemover, MediaStudio
from core.models import ProductData
from core.photo_check import colour_matches, expected_colours
from core.stock_photos import StockPhotoSearcher, _Hit, subject_from_name
from tests.test_stock_and_styles import BRAND, FakeHTTP


class ApproveAll:
    """Stands in for the vision AI: approves every photo (web photos are only used after a check)."""
    check_photos = True
    check_ads = False
    enabled = True
    broken = False
    cfg = {"max_photo_checks": 6}

    def check_photo(self, product, path):
        from core.vision_qa import Verdict
        return Verdict(ok=True, reason="", checked=True)

    check_subject = lambda self, product, path, subject: self.check_photo(product, path)
    check_scene = check_photo


def baking_powder() -> ProductData:
    return ProductData("Baking Powder", "Food Grade", appearance="White, fine, free-flowing powder",
                       synonyms=["Double Acting Baking Powder", "Leavening Agent"])


def cocoa_photo(path):
    img = Image.new("RGB", (800, 600), (70, 70, 75))                       # dark slate
    img.paste(Image.new("RGB", (500, 380), (120, 50, 25)), (150, 110))      # heap of brown powder
    img.save(path)
    return path


def white_powder_photo(path):
    img = Image.new("RGB", (800, 600), (60, 60, 64))
    img.paste(Image.new("RGB", (500, 380), (245, 244, 240)), (150, 110))
    img.save(path)
    return path


def test_expected_colours():
    assert expected_colours("White, fine, free-flowing powder") == {"white"}
    assert expected_colours("White to pale yellow crystals") == {"white", "yellow"}
    assert expected_colours("Colourless clear liquid") == set()
    assert expected_colours("") == set()


def test_brown_photo_is_refused_for_a_white_product(tmp_path):
    ok, why = colour_matches(cocoa_photo(tmp_path / "c.jpg"), "White powder")
    assert not ok and "white" in why
    assert colour_matches(white_powder_photo(tmp_path / "w.jpg"), "White powder")[0]
    assert colour_matches(cocoa_photo(tmp_path / "c2.jpg"), "Brown powder")[0]
    assert colour_matches(cocoa_photo(tmp_path / "c3.jpg"), "")[0]          # nothing to compare with


def test_cocoa_tags_do_not_make_baking_powder():
    s = StockPhotoSearcher({})
    cocoa = _Hit(url="u", provider="pixabay", text="cocoa, cocoa powder, chocolate, ingredient, baking",
                 width=1280, height=854)
    real = _Hit(url="u", provider="pexels", text="Baking powder in a measuring spoon", width=3000, height=2000)
    assert not s.relevant(cocoa, "Baking Powder", False)
    assert s.relevant(real, "Baking Powder", False)


def test_baking_powder_gets_no_kitchen_scene_as_source_photo():
    assert subject_from_name("Baking Powder") == ""
    assert subject_from_name("Mango Flavour") == "mango"
    assert StockPhotoSearcher({}).subject_queries(baking_powder()) == []


def test_media_studio_skips_a_wrongly_coloured_stock_photo(tmp_path):
    brown = tmp_path / "brown.jpg"
    cocoa_photo(brown)
    http = FakeHTTP(pexels={"photos": [{"alt": "Baking powder", "width": 3000, "height": 2000,
                                        "photographer": "A", "url": "https://www.pexels.com/photo/1/",
                                        "src": {"large2x": "https://img.pexels.example/1.jpg"}}]})
    http_content = brown.read_bytes()
    orig = http.__call__

    def get(url, **kw):
        r = orig(url, **kw)
        if "img." in url:
            r.content = http_content
        return r
    stock = StockPhotoSearcher({"pexels_api_key": "k"}, http_get=get)
    media = MediaStudio(BRAND, {"enabled": False}, remover=BackgroundRemover(enabled=False),
                        photo_cfg={"order": ["stock"]}, stock=stock)
    res = media.get_product_photo(baking_powder(), tmp_path)
    assert res.photo is None and res.kind == ""
    assert any("white" in r["reason"] for r in res.qa_rejected)


def test_web_photos_need_the_ai_check(tmp_path):
    from core.media_studio import ImageSearcher
    calls = []
    searcher = ImageSearcher({"enabled": True}, search_fn=lambda q: calls.append(q) or [])
    media = MediaStudio(BRAND, {"enabled": True}, searcher=searcher, remover=BackgroundRemover(enabled=False),
                        photo_cfg={"order": ["web"], "allow_web_photos": True})
    assert media.get_product_photo(baking_powder(), tmp_path).kind == "" and calls == []
    media.qa = ApproveAll()
    media.get_product_photo(baking_powder(), tmp_path)
    assert calls                                    # with the check on, the web is searched


def test_liquids_are_not_colour_checked_and_dishes_are_no_source_photo():
    assert expected_colours("Pale yellow to amber mobile liquid with a lemony aroma") == set()
    from core.stock_photos import DISH_WORDS
    assert {"stew", "noodles", "market"} <= DISH_WORDS


def test_ai_that_did_not_get_the_picture_is_asked_again():
    from core.vision_qa import VisionQA
    answers = [{"ok": False, "shows": "no image provided", "reason": "No picture was attached"},
               {"ok": True, "shows": "fresh lemongrass stalks", "reason": "clear"}]
    qa = VisionQA({"enabled": True}, {"model": "m", "base_url": "http://x", "api_key": "k"}, client=object())
    qa._ask = lambda prompt, image: answers.pop(0)
    v = qa.check_subject(ProductData("Lemongrass Oil", "Cosmetic"), Image.new("RGB", (64, 64)), "lemongrass")
    assert v.ok and v.checked and not answers


def test_scene_layout_uses_only_your_own_product_photo(tmp_path):
    from core.media_studio import AdComposer
    c = AdComposer(BRAND)
    p = ProductData("Lemongrass Oil", "Cosmetic", appearance="Pale yellow liquid", photo_subject="lemongrass stalks")
    scene = Image.new("RGB", (1600, 1200), (225, 230, 200))
    bottle = Image.new("RGBA", (400, 700), (0, 0, 0, 0))
    bottle.paste((200, 120, 30, 255), (50, 50, 350, 680))
    for size in ((1080, 1080), (1080, 1350), (1200, 628)):
        own = c.compose(p, bottle, "commercial", size, photo_kind="folder", subject=scene)
        web = c.compose(p, bottle, "commercial", size, photo_kind="web", subject=scene)
        assert own.size == size and web.size == size
        assert own.tobytes() != web.tobytes()      # a web bottle (another company's label) is left out


def test_qa_knows_your_own_label_is_fine():
    from core.vision_qa import VisionQA
    seen = []
    qa = VisionQA({"enabled": True, "brand_name": "SM Corporation"},
                  {"model": "m", "base_url": "http://x", "api_key": "k"}, client=object())
    qa._ask = lambda prompt, image: seen.append(prompt) or {"ok": True, "shows": "jar", "reason": "fine"}
    qa.check_photo(ProductData("Shrimp Powder", "Food"), Image.new("RGB", (64, 64)))
    qa.check_ad(ProductData("Shrimp Powder", "Food"), Image.new("RGB", (64, 64)))
    assert all('"SM Corporation"' in s and "never reject" in s for s in seen)


def test_seedream_is_asked_for_no_ai_stamp_and_shrimp_gets_a_source_photo(tmp_path):
    from core.product_photos import PhotoGenerator
    calls = []

    class Images:
        def generate(self, **kw):
            calls.append(kw)
            raise RuntimeError("stop")

    class Client:
        images = Images()
    gen = PhotoGenerator({"ai_model": "seedream", "ai_base_url": "https://ark.ap-southeast.bytepluses.com/api/v3",
                          "ai_api_key": "k"}, client=Client())
    try:
        gen.generate(ProductData("Shrimp Powder", "Food"), tmp_path / "x", mode="scene")
    except Exception:
        pass
    assert calls and calls[0]["extra_body"] == {"watermark": False}
    s = StockPhotoSearcher({})
    assert s.subject_queries(ProductData("Shrimp Powder", "Food", photo_subject="fresh shrimp")) == ["fresh shrimp"]
    assert s.subject_queries(ProductData("Sodium Benzoate", "Food", photo_subject="pickled vegetables")) == []


def test_ai_scene_fills_every_ad_size():
    from core.media_studio import AdComposer
    c = AdComposer(BRAND)
    scene = Image.new("RGB", (1024, 1024), (200, 120, 90))
    for size in ((1080, 1080), (1080, 1350), (1200, 628)):
        assert c.compose(ProductData("Shrimp Powder", "Food"), None, "commercial", size, ai_scene=scene).size == size


def test_names_are_title_cased_and_amber_glass_is_fine_for_ai_photos():
    from core.pipeline import title_case
    from core.vision_qa import SCENE_PROMPT
    assert title_case("Mint flavour") == "Mint Flavour"
    assert title_case("pH buffer of USP grade") == "pH Buffer of USP Grade"
    assert title_case("Di-sodium E211") == "Di-sodium E211"
    assert "amber" in SCENE_PROMPT and "tinted glass" in SCENE_PROMPT


def test_seedream_gets_your_photo_on_the_generate_call(tmp_path):
    import base64
    import io
    from core.product_photos import PhotoGenerator
    calls = []

    class Images:
        def edit(self, **kw):
            raise AssertionError("BytePlus Ark has no edits endpoint")

        def generate(self, **kw):
            calls.append(kw)
            buf = io.BytesIO()
            Image.new("RGB", (64, 64)).save(buf, "PNG")
            item = type("I", (), {"b64_json": base64.b64encode(buf.getvalue()).decode()})
            return type("R", (), {"data": [item]})

    class Client:
        images = Images()

    mine = tmp_path / "mint-flavour.png"
    Image.new("RGBA", (300, 500), (0, 0, 0, 0)).save(mine)
    gen = PhotoGenerator({"ai_model": "seedream", "ai_base_url": "https://ark.ap-southeast.bytepluses.com/api/v3",
                          "ai_api_key": "k"}, client=Client())
    gen.generate(ProductData("Mint Flavour", "Food"), tmp_path / "out", mode="edit", source_image=mine)
    extra = calls[0]["extra_body"]
    assert extra["image"].startswith("data:image/jpeg;base64,") and extra["watermark"] is False
    assert "Keep the product exactly" in calls[0]["prompt"]
