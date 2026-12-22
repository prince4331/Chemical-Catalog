"""Product photo sources, product-first ad layouts, PubChem data, structure drawing and spec card."""
import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from core.chem_data import (ChemLookup, cas_check, draw_structure, draw_structure_svg, formula_counts,
                            formula_tokens, pretty_formula, same_formula)
from core.excel_exporter import ExcelExporter
from core.media_studio import AD_SIZES, AdComposer, BackgroundRemover, ImageSearcher, MediaStudio, load_templates
from core.models import JobResult, ProductData, ProductInput
from core.product_photos import PhotoGenerator, PhotoLibrary
from core.publishers import FacebookPublisher, WebsitePublisher
from core.spec_card import SpecCardMaker, description_html, product_page_html, spec_rows
from tests.conftest import SAMPLE_JSON, FakeHTTP, FakeResponse, fake_pubchem

CITRIC = dict(product_name="Citric Acid (Anhydrous)", category="Food Grade", chemical_formula="C6H8O7",
              cas_number="77-92-9", grades_available=["Food Grade", "BP"], standard_packaging=["25kg Bag"],
              key_applications=["Beverages", "Confectionery"], website_full_description="Overview\nGood acid.",
              facebook_short_caption="cap", molecular_weight="192.12 g/mol",
              iupac_name="2-hydroxypropane-1,2,3-tricarboxylic acid", smiles="C(C(=O)O)C(CC(=O)O)(C(=O)O)O",
              e_number="E330", pubchem_cid="311", data_source="PubChem CID 311")


def citric() -> ProductData:
    return ProductData(**CITRIC)


# ------------------------------------------------------------- formulas
def test_formula_helpers():
    assert pretty_formula("C6H8O7") == "C₆H₈O₇"
    assert pretty_formula("CuSO4·5H2O") == "CuSO₄·5H₂O"  # the hydrate's 5 stays full size
    assert pretty_formula("Ca(OH)2") == "Ca(OH)₂"
    assert formula_tokens("H2O") == [("H", False), ("2", True), ("O", False)]
    assert formula_counts("Al2(SO4)3") == {"Al": 2, "S": 3, "O": 12}
    assert same_formula("C6H8O7·H2O", "C6H10O8") and not same_formula("NaCl", "KCl")
    assert cas_check("77-92-9") and not cas_check("77-92-8")


# --------------------------------------------------------------- PubChem
def test_pubchem_enrich_fills_and_keeps_readable_formula():
    calls = []
    p = ProductData.from_dict(SAMPLE_JSON)
    info = ChemLookup({"enabled": True}, http_get=fake_pubchem(calls=calls)).enrich(p)
    assert info is not None and p.pubchem_cid == "22230"
    assert "5949-29-1" in calls[0]                     # looked up by CAS first
    assert p.chemical_formula == "C6H8O7·H2O"          # same atoms as C6H10O8, so the AI's form is kept
    assert p.molecular_weight == "210.14 g/mol" and p.smiles.endswith(".O")
    assert (p.chebi_id, p.hmdb_id, p.e_number) == ("31404", "HMDB0000094", "E330")
    assert p.data_source == "PubChem CID 22230"


def test_pubchem_rejects_mismatched_cas_and_skips_mixtures():
    p = ProductData.from_dict(dict(SAMPLE_JSON, cas_number="7647-14-5"))  # NaCl's CAS on citric acid
    assert ChemLookup({}, http_get=fake_pubchem()).enrich(p) is None
    assert p.pubchem_cid == ""
    calls = []
    mix = ProductData.from_dict(dict(SAMPLE_JSON, product_name="Floor cleaner blend", chemical_formula="N/A",
                                     cas_number="N/A"))
    assert ChemLookup({}, http_get=fake_pubchem(calls=calls)).enrich(mix) is None and calls == []


def test_pubchem_fixes_wrong_formula_and_no_match():
    p = ProductData.from_dict(dict(SAMPLE_JSON, chemical_formula="C6H8O6", cas_number="N/A"))
    ChemLookup({}, http_get=fake_pubchem()).enrich(p)
    assert p.chemical_formula == "C6H10O8" and p.cas_number == "5949-29-1"
    none = ChemLookup({}, http_get=fake_pubchem({"cids": None}))
    assert none.enrich(ProductData.from_dict(SAMPLE_JSON)) is None


# --------------------------------------------------------------- structure
def test_structure_png_and_svg():
    img = draw_structure(CITRIC["smiles"], (600, 450))
    assert img is not None and img.mode == "RGBA"
    assert img.getchannel("A").getextrema()[0] == 0           # transparent background
    svg = draw_structure_svg(CITRIC["smiles"])
    assert svg.startswith("<svg") and "<?xml" not in svg
    assert draw_structure("not a smiles!!") is None and draw_structure_svg("") == ""


# ------------------------------------------------------------ photo sources
def test_photo_library_matches_by_name(tmp_path, product_photo):
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "Citric-Acid_Anhydrous.JPG").write_bytes(product_photo.read_bytes())
    (folder / "caustic-soda-flakes-25kg.png").write_bytes(product_photo.read_bytes())
    lib = PhotoLibrary(str(folder))
    assert lib.find("Citric Acid Anhydrous").name == "Citric-Acid_Anhydrous.JPG"
    assert lib.find("Caustic Soda Flakes").name.startswith("caustic")
    assert lib.find("Glycerine") is None


class FakeImagesClient:
    def __init__(self, png: bytes, fail_first_with: str = ""):
        self.calls = []
        self.fail = fail_first_with
        self.images = SimpleNamespace(generate=self._gen)

    def _gen(self, **kw):
        self.calls.append(kw)
        if self.fail and len(self.calls) == 1:
            raise RuntimeError(self.fail)
        return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(self.png).decode())])


def test_photo_generator_prompt_and_b64(tmp_path, png_bytes):
    client = FakeImagesClient(png_bytes, fail_first_with="Unknown parameter: response_format")
    client.png = png_bytes
    gen = PhotoGenerator({"ai_generate": True, "ai_model": "gpt-image-1"}, client=client)
    out = gen.generate(citric(), tmp_path / "ai")
    assert out.exists() and Image.open(out).size == (800, 800)
    prompt = client.calls[0]["prompt"]
    assert "Citric Acid" in prompt and "no logos" in prompt and "woven" in prompt
    assert "response_format" not in client.calls[1]  # retried without it


def _studio(settings, tmp_path, product_photo, order, **photo_cfg):
    eff = settings.effective()
    searcher = ImageSearcher(eff["image_search"], search_fn=lambda q: [{"image": "https://x/p.png", "width": 800,
                                                                         "height": 800}],
                             http_get=lambda url: FakeResponse(200, content=product_photo.read_bytes(),
                                                               headers={"Content-Type": "image/png"}))
    cfg = dict(eff["product_photo"], order=order, **photo_cfg)
    ms = MediaStudio(eff["brand"], eff["image_search"], searcher=searcher, remover=BackgroundRemover(True),
                     photo_cfg=cfg)
    ms.remover._rembg = lambda img: None
    return ms


def test_photo_order_folder_then_ai_then_web(settings, tmp_path, product_photo, png_bytes):
    folder = tmp_path / "photos"
    folder.mkdir()
    ms = _studio(settings, tmp_path, product_photo, ["folder", "ai", "web"], photos_folder=str(folder),
                 ai_generate=True, ai_model="m")
    client = FakeImagesClient(png_bytes)
    client.png = png_bytes
    ms.generator._client = client
    res = ms.get_product_photo(citric(), tmp_path / "w")
    assert res.kind == "ai" and res.photo is not None and res.cutout is not None
    assert (folder / "citric-acid-anhydrous.png").exists()        # saved for reuse
    res2 = ms.get_product_photo(citric(), tmp_path / "w")
    assert res2.kind == "folder" and len(client.calls) == 1        # no second paid call

    web = _studio(settings, tmp_path, product_photo, ["folder", "web"])
    from tests.test_photo_check import ApproveAll
    web.qa = ApproveAll()
    web.photo_cfg["allow_web_photos"] = True                                          # web photos are only used once checked
    assert web.get_product_photo(citric(), tmp_path / "w2").kind == "web"
    none = _studio(settings, tmp_path, product_photo, ["folder"])
    assert none.get_product_photo(citric(), tmp_path / "w3").photo is None


def test_transparent_png_goes_to_studio_not_full_frame(settings, tmp_path, product_photo):
    cut = tmp_path / "cut.png"
    im = Image.new("RGBA", (500, 700), (0, 0, 0, 0))
    im.paste((200, 30, 30, 255), (100, 100, 400, 650))
    im.save(cut)
    ms = _studio(settings, tmp_path, product_photo, [])
    res = ms.get_product_photo(citric(), tmp_path / "w", local_image=str(cut))
    assert res.kind == "input" and res.photo is None and res.cutout is not None


# --------------------------------------------------------------- layouts
@pytest.mark.parametrize("size", list(AD_SIZES))
def test_product_first_layouts_render(settings, product_photo, size):
    brand = settings.effective()["brand"]
    comp = AdComposer(brand)
    photo = Image.open(product_photo).convert("RGB")
    hero = comp.compose(citric(), None, "product_hero", size, photo=photo)
    assert hero.size == AD_SIZES[size]
    studio = comp.compose(citric(), None, "product_studio", size)            # printed-bag mock-up
    assert studio.size == AD_SIZES[size]
    assert comp.compose(citric(), None, "product_hero", size).size == AD_SIZES[size]  # no photo -> studio


def test_hero_shows_the_photo_large(settings, tmp_path):
    photo = Image.new("RGB", (900, 900), (210, 40, 40))  # solid red product photo
    ad = AdComposer(settings.effective()["brand"]).compose(citric(), None, "product_hero", "1080x1080", photo=photo)
    rgb = ad.convert("RGB")
    red = sum(1 for x in range(0, 1080, 20) for y in range(0, 1080, 20)
              if rgb.getpixel((x, y))[0] > 150 and rgb.getpixel((x, y))[1] < 90)
    assert red / (54 * 54) > 0.45   # at least ~half the ad is the product photo


def test_new_templates_listed():
    t = load_templates()
    assert t["product_hero"]["layout"] == "hero" and t["product_studio"]["layout"] == "studio"
    assert "corporate_blue" in t  # old ones still work


# --------------------------------------------------------------- spec card
def test_spec_card_and_html(settings, tmp_path, product_photo):
    brand = settings.effective()["brand"]
    mk = SpecCardMaker(brand, {"size": "1600x1000"})
    out = mk.make(citric(), tmp_path / "spec.png", photo=Image.open(product_photo))
    assert Image.open(out).size == (1600, 1000)
    out2 = mk.make(citric(), tmp_path / "spec2.png", size="1080x1350")
    assert Image.open(out2).size == (1080, 1350)
    labels = [r[0] for r in spec_rows(citric())]
    assert labels[:5] == ["Name", "IUPAC", "Formula", "CAS", "Mol. weight"]
    html = description_html(citric(), "https://cdn.example/s.png")
    assert "C<sub>6</sub>H<sub>8</sub>O<sub>7</sub>" in html and "https://cdn.example/s.png" in html
    assert "<script" not in html and "pubchem.ncbi.nlm.nih.gov/compound/311" in html
    page = product_page_html(citric(), brand, photo_rel="source.png", structure_svg="<svg></svg>")
    assert page.startswith("<!DOCTYPE html>") and "source.png" in page and "copy" in page


# ------------------------------------------------------------- publishing
def _job(tmp_path, product_photo):
    ad = tmp_path / "ad.png"
    spec = tmp_path / "spec_card.png"
    struct = tmp_path / "structure.png"
    for p in (ad, spec, struct):
        p.write_bytes(product_photo.read_bytes())
    src = tmp_path / "source.png"
    src.write_bytes(product_photo.read_bytes())
    return JobResult(input=ProductInput("citric acid"), product=citric(), ad_image=str(ad), spec_card=str(spec),
                     structure_image=str(struct), source_image=str(src))


def test_facebook_multi_photo_post(tmp_path, product_photo):
    http = FakeHTTP([FakeResponse(200, {"id": "p1"}), FakeResponse(200, {"id": "p2"}),
                     FakeResponse(200, {"id": "page_post"})])
    fb = FacebookPublisher({"page_id": "123", "page_access_token": "T", "include_spec_card": True}, http=http)
    res = fb.publish(_job(tmp_path, product_photo), attempts=1)
    assert res == "posted 2-photo post page_post"
    assert [c[2]["data"].get("published") for c in http.calls[:2]] == ["false", "false"]
    feed = http.calls[2]
    assert feed[1].endswith("/123/feed") and json.loads(feed[2]["data"]["attached_media[1]"]) == {"media_fbid": "p2"}

    single = FakeHTTP([FakeResponse(200, {"id": "x"})])
    FacebookPublisher({"page_id": "1", "page_access_token": "T", "include_spec_card": False},
                      http=single).publish(_job(tmp_path, product_photo), attempts=1)
    assert len(single.calls) == 1 and single.calls[0][1].endswith("/photos")


def test_website_uploads_photo_spec_and_structure(tmp_path, product_photo):
    http = FakeHTTP([FakeResponse(200, {"url": "https://cdn/1.png"}), FakeResponse(200, {"url": "https://cdn/2.png"}),
                     FakeResponse(200, {"url": "https://cdn/3.png"}), FakeResponse(201, {"id": 7})])
    cfg = {"mode": "rest", "rest": {"endpoint_url": "https://shop.example/api/products", "token": "T",
                                    "image_upload_url": "https://shop.example/api/upload",
                                    "field_mapping": {"name": "{product_name}", "image": "{image_url}",
                                                      "spec": "{spec_card_url}", "html": "{description_html}"}}}
    res = WebsitePublisher(cfg, http=http).publish(_job(tmp_path, product_photo), attempts=1)
    assert res == "uploaded 7"
    uploads = [c for c in http.calls if c[1].endswith("/upload")]
    assert [list(c[2]["files_read"].values())[0][0] for c in uploads] == ["source.png", "spec_card.png",
                                                                         "structure.png"]
    payload = http.calls[-1][2]["json"]
    assert payload["image"] == "https://cdn/1.png" and payload["spec"] == "https://cdn/2.png"
    assert 'src="https://cdn/3.png"' in payload["html"] and "<sub>6</sub>" in payload["html"]


def test_excel_has_chemistry_columns(tmp_path, product_photo):
    job = _job(tmp_path, product_photo)
    xl = ExcelExporter(tmp_path / "cat.xlsx")
    xl.add_job(job)
    from openpyxl import load_workbook
    ws = load_workbook(tmp_path / "cat.xlsx").active
    headers = [c.value for c in ws[1]]
    for h in ("IUPAC Name", "Mol. Weight", "PubChem", "Spec Card"):
        assert h in headers
    formula = ws.cell(row=2, column=headers.index("Chemical Formula") + 1).value
    assert formula == "C₆H₈O₇"
    pub = ws.cell(row=2, column=headers.index("PubChem") + 1)
    assert pub.hyperlink.target.endswith("/compound/311")


# ------------------------------------------------------- specs as text
def test_text_specs_in_description_and_caption():
    from core.spec_card import apply_text_specs
    p = citric()
    p.facebook_short_caption = "Citric acid wholesale ✅\nCall us today\n\n#Chemicals #MitfordDhaka"
    apply_text_specs(p)
    d = p.website_full_description
    assert d.startswith("Overview\nGood acid.")
    for want in ("Chemical Specifications", "IUPAC name: 2-hydroxypropane-1,2,3-tricarboxylic acid",
                 "Formula: C₆H₈O₇", "CAS No.: 77-92-9", "Molecular weight: 192.12 g/mol",
                 "E number: E330", "Structure & Bonds", "Bonds: 17 single (8 with H), 3 double (C=O ×3) covalent",
                 "Functional groups: 3 carboxylic acid (–COOH), alcohol hydroxyl (–OH)",
                 "Rings: none (open chain)", "H-bond donors / acceptors: 4 / 4"):
        assert want in d, want
    cap = p.facebook_short_caption.split("\n")
    assert cap[-1] == "#Chemicals #MitfordDhaka"            # hashtags stay last
    assert "🧪 Formula: C₆H₈O₇" in cap and cap.index("🧪 Formula: C₆H₈O₇") > cap.index("Call us today")
    apply_text_specs(p)                                      # running twice doesn't add it twice
    assert p.website_full_description.count("Chemical Specifications") == 1
    assert p.facebook_short_caption.count("🧪") == 1
    html = description_html(p)
    assert "Structure &amp; bonds" in html and html.count("Chemical Specifications") == 0


def test_text_specs_ionic_mixture_and_off_switch():
    from core.spec_card import apply_text_specs, spec_text
    soda = ProductData(product_name="Sodium Bicarbonate", chemical_formula="NaHCO3", cas_number="144-55-8",
                       smiles="C(=O)(O)[O-].[Na+]", website_full_description="Body", facebook_short_caption="cap")
    t = spec_text(soda)
    assert "Bond type: ionic compound of CHO₃⁻ and Na⁺" in t and "carboxylic" not in t
    mix = ProductData(product_name="Floor cleaner", website_full_description="Body", facebook_short_caption="cap")
    apply_text_specs(mix)
    assert mix.website_full_description == "Body" and mix.chemical_specs_text == ""
    p = citric()
    apply_text_specs(p, {"in_website_description": False, "in_facebook_caption": False})
    assert p.website_full_description == CITRIC["website_full_description"] and p.chemical_specs_text
