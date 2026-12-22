import json
import queue
import subprocess
import threading
from pathlib import Path

import pytest

from core.llm_client import LLMClient, LLMConfig
from core.media_studio import BackgroundRemover, ImageSearcher, MediaStudio
from core.models import JobOptions, JobResult, ProductData, ProductInput
from core.pipeline import BatchRunner, Pipeline
from core.publishers import FacebookPublisher, WebsitePublisher
from core.video_maker import VideoMaker
from core.chem_data import ChemLookup
from tests.conftest import SAMPLE_JSON, FakeHTTP, FakeOpenAI, FakeResponse, fake_pubchem, fake_tts, has_ffmpeg

needs_ffmpeg = pytest.mark.skipif(not has_ffmpeg(), reason="ffmpeg not installed")


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def make_pipeline(settings, product_photo, *, fb_http=None, web_http=None, llm_replies=None):
    eff = settings.effective()
    llm = LLMClient(LLMConfig.from_settings(eff["ai"]), client=FakeOpenAI(llm_replies))
    searcher = ImageSearcher(eff["image_search"],
                             search_fn=lambda q: [{"image": "https://img.example/p.png", "width": 800, "height": 800}],
                             http_get=lambda url: FakeResponse(200, content=Path(product_photo).read_bytes(),
                                                               headers={"Content-Type": "image/png"}))
    media = MediaStudio(eff["brand"], eff["image_search"], searcher=searcher,
                        remover=BackgroundRemover(enabled=True))
    media.remover._rembg = lambda img: None  # skip the AI model download in tests; plain removal runs
    from tests.test_photo_check import ApproveAll
    media.qa = ApproveAll()
    media.photo_cfg["allow_web_photos"] = True                  # web photos are only used once the vision AI approved them
    video = VideoMaker(eff["brand"], dict(eff["video"], duration_seconds=10, fps=12), tts_fn=fake_tts)
    web_cfg = dict(eff["website"], mode="rest")
    web_cfg["rest"] = dict(web_cfg["rest"], endpoint_url="https://shop.example/api/products", token="T")
    fb_cfg = dict(eff["facebook"], page_id="123", page_access_token="PAT")
    chem = ChemLookup({"enabled": True}, http_get=fake_pubchem())
    return Pipeline(settings, llm=llm, media=media, video=video, chem=chem,
                    website=WebsitePublisher(web_cfg, http=web_http or FakeHTTP()),
                    facebook=FacebookPublisher(fb_cfg, http=fb_http or FakeHTTP([FakeResponse(200, {"id": "1"})])))


@needs_ffmpeg
def test_full_pipeline_all_outputs(settings, product_photo):
    fb_http, web_http = FakeHTTP([FakeResponse(200, {"id": "9"})]), FakeHTTP([FakeResponse(201, {"id": 3})])
    pipe = make_pipeline(settings, product_photo, fb_http=fb_http, web_http=web_http)
    opts = JobOptions(generate_ad_image=True, generate_video=True, export_excel=True,
                      upload_website=True, post_facebook=True, generate_spec_card=True)
    job = pipe.run(JobResult(input=ProductInput("citric acid")), opts, threading.Event())
    assert job.status == "done", job.errors
    out = Path(job.output_dir)
    for name in ("product.json", "facebook_caption.txt", "website_description.txt", "ad.png", "promo.mp4",
                 "cutout.png", "spec_card.png", "structure.png", "product_page.html", "website_description.html"):
        assert (out / name).exists(), name
    info = probe(out / "promo.mp4")
    v = [s for s in info["streams"] if s["codec_type"] == "video"][0]
    assert (v["width"], v["height"]) == (1080, 1920)
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    assert 9.5 <= float(info["format"]["duration"]) <= 15.5
    assert (settings.output_dir() / "product_catalog.xlsx").exists()
    assert job.product.pubchem_cid == "22230" and job.product.chemical_formula == "C6H8O7·H2O"
    assert "<sub>" in (out / "product_page.html").read_text(encoding="utf-8")
    desc = (out / "website_description.txt").read_text(encoding="utf-8")
    assert "Chemical Specifications" in desc and "CAS No.: 5949-29-1" in desc and "Formula: C₆H₈O₇·H₂O" in desc
    assert "Structure & Bonds" in desc and "3 carboxylic acid" in desc and "Water of crystallisation: 1 H₂O" in desc
    cap = (out / "facebook_caption.txt").read_text(encoding="utf-8")
    assert "🧪 Formula: C₆H₈O₇·H₂O" in cap and cap.startswith("সাইট্রিক এসিড পাইকারি")
    assert "videos" in fb_http.calls[0][1]  # video preferred for Facebook
    assert job.website_result.startswith("uploaded")
    assert not list((settings.output_dir() / "_tmp").glob("job_*"))  # temp cleaned up

    # Re-running the same product must not post it again
    job2 = pipe.run(JobResult(input=ProductInput("citric acid")), opts, threading.Event())
    assert job2.facebook_result.startswith("skipped") and job2.website_result.startswith("skipped")
    assert len(fb_http.calls) == 1 and len(web_http.calls) == 1


def test_pipeline_survives_failed_publish_and_bad_ai(settings, product_photo):
    fb_http = FakeHTTP([FakeResponse(400, {"error": {"code": 190, "message": "expired"}})])
    pipe = make_pipeline(settings, product_photo, fb_http=fb_http)
    opts = JobOptions(generate_ad_image=True, export_excel=True, post_facebook=True)
    job = pipe.run(JobResult(input=ProductInput("citric acid")), opts, threading.Event())
    assert job.status == "partial" and job.facebook_result == "failed"
    assert Path(job.ad_image).exists()

    bad = make_pipeline(settings, product_photo, llm_replies=["garbage"])
    job = bad.run(JobResult(input=ProductInput("mystery")), opts, threading.Event())
    assert job.status == "failed"


def test_batch_runner_events_and_stop(settings, product_photo):
    events = queue.Queue()
    runner = BatchRunner(settings, events, pipeline_factory=lambda s: make_pipeline(s, product_photo))
    items = [ProductInput(f"Product {i}") for i in range(3)]
    runner.start(items, JobOptions(generate_ad_image=True, export_excel=False))
    runner.join(60)
    kinds = []
    while not events.empty():
        kinds.append(events.get()[0])
    assert kinds[-1] == "batch_done" and kinds.count("progress") == 3
    assert all(j.status == "done" for j in runner.jobs)

    runner2 = BatchRunner(settings, queue.Queue(), pipeline_factory=lambda s: make_pipeline(s, product_photo))
    runner2.start(items, JobOptions(generate_ad_image=True, export_excel=False))
    runner2.stop()
    runner2.join(60)
    assert any(j.status == "cancelled" for j in runner2.jobs)


@needs_ffmpeg
def test_video_without_voice_or_music(settings, tmp_path):
    from PIL import Image
    ad = tmp_path / "ad.png"
    Image.new("RGB", (1080, 1080), "teal").save(ad)
    vm = VideoMaker(settings.section("brand"), {"tts_enabled": False, "generate_ambient_music": False,
                                                "duration_seconds": 10, "fps": 10})
    out = vm.make_video(ProductData.from_dict(SAMPLE_JSON), ad, None, tmp_path / "v.mp4", tmp_path / "w")
    info = probe(out)
    assert [s["codec_type"] for s in info["streams"]] == ["video"]
