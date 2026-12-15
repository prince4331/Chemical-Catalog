import io
import zipfile

import pytest
from PIL import Image

from core.excel_exporter import ExcelExporter
from core.media_studio import (AD_SIZES, AdComposer, BackgroundRemover, ImageSearcher, MediaStudio,
                               load_templates, remove_plain_background, trim_transparent)
from core.models import JobResult, ProductData, ProductInput
from tests.conftest import SAMPLE_JSON, FakeResponse

PRODUCT = ProductData.from_dict(SAMPLE_JSON)


def test_plain_background_removal(product_photo):
    out = trim_transparent(remove_plain_background(Image.open(product_photo)))
    assert out.getpixel((0, 0))[3] < 40           # corner is now transparent
    cx, cy = out.width // 2, int(out.height * 0.1)
    assert out.getpixel((cx, cy))[3] > 200          # product body stays opaque
    assert out.width < 800 and out.height < 800      # trimmed to the product


@pytest.mark.parametrize("template", list(load_templates()))
@pytest.mark.parametrize("size", list(AD_SIZES))
def test_compose_all_templates_and_sizes(template, size, product_photo, settings):
    brand = settings.section("brand")
    cut = remove_plain_background(Image.open(product_photo))
    img = AdComposer(brand).compose(PRODUCT, cut, template, size)
    assert img.size == AD_SIZES[size]
    # footer carries the brand's dark/primary colour, i.e. something was drawn there
    assert img.getpixel((5, img.height - 5))[:3] != (255, 255, 255)


def test_compose_without_photo_uses_placeholder(settings, tmp_path):
    studio = MediaStudio(settings.section("brand"), {"enabled": False})
    path = studio.make_ad(PRODUCT, None, tmp_path / "ad.png")
    assert Image.open(path).size == (1080, 1080)


def test_image_search_picks_first_valid_download(png_bytes, tmp_path):
    results = [
        {"image": "https://a.example/tiny.jpg", "width": 100, "height": 100},     # filtered by size
        {"image": "https://b.example/page.html", "width": 900, "height": 900},    # not an image
        {"image": "https://c.example/good.png", "width": 800, "height": 800},
    ]

    def http_get(url):
        if "page.html" in url:
            return FakeResponse(200, content=b"<html>", headers={"Content-Type": "text/html"})
        return FakeResponse(200, content=png_bytes, headers={"Content-Type": "image/png"})

    queries = []
    searcher = ImageSearcher({"min_width": 400, "min_height": 400, "query_suffix": "bag"},
                             search_fn=lambda q: queries.append(q) or results, http_get=http_get)
    path = searcher.find_and_download(PRODUCT, tmp_path)
    assert path is not None and path.exists()
    assert "Citric Acid Monohydrate" in queries[0] and "bag" in queries[0]


def test_image_search_failure_returns_none(tmp_path):
    def boom(q):
        raise RuntimeError("rate limited")
    assert ImageSearcher({}, search_fn=boom).find_and_download(PRODUCT, tmp_path) is None


def test_background_remover_disabled_keeps_image(product_photo):
    out = BackgroundRemover(enabled=False).remove(Image.open(product_photo))
    assert out.size == (800, 800)


def _job(tmp_path, name="Citric Acid Monohydrate", price=""):
    ad = tmp_path / f"{name}.png"
    Image.new("RGB", (400, 400), "navy").save(ad)
    p = ProductData.from_dict(dict(SAMPLE_JSON, product_name=name))
    return JobResult(input=ProductInput(name, price=price), product=p, ad_image=str(ad), status="done")


def test_excel_export_with_thumbnails_and_upsert(tmp_path):
    from openpyxl import load_workbook
    xlsx = tmp_path / "catalog.xlsx"
    ex = ExcelExporter(xlsx, {"currency": "BDT", "thumbnail_size": 100})
    ex.add_job(_job(tmp_path, price="210/kg"))
    ex.add_job(_job(tmp_path, name="Glycerin USP"))
    ex.add_job(_job(tmp_path))  # same product again -> updated, not duplicated, price kept
    wb = load_workbook(xlsx)
    ws = wb["Catalog"]
    assert ws.max_row == 3
    headers = [c.value for c in ws[1]]
    assert "Price (BDT/kg)" in headers and "Facebook Caption" in headers
    names = [ws.cell(row=r, column=headers.index("Product Name") + 1).value for r in (2, 3)]
    assert names == ["Citric Acid Monohydrate", "Glycerin USP"]
    assert ws.cell(row=2, column=headers.index("Price (BDT/kg)") + 1).value == "210/kg"
    assert "FB Captions" in wb.sheetnames
    with zipfile.ZipFile(xlsx) as z:
        media = [n for n in z.namelist() if n.startswith("xl/media/")]
    assert len(media) == 2
