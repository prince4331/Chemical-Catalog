"""AI quality check (vision QA): all model calls are faked."""
import json
import threading
from pathlib import Path

from core.media_studio import BackgroundRemover, ImageSearcher, MediaStudio
from core.models import JobOptions, JobResult, ProductData, ProductInput
from core.stock_photos import StockPhotoSearcher
from core.vision_qa import VisionQA
from tests.conftest import FakeOpenAI
from tests.test_pipeline_video import make_pipeline
from tests.test_stock_and_styles import BRAND, FakeHTTP, baking

YES = json.dumps({"ok": True, "shows": "white powder in a bowl", "reason": "fits the product"})
NO = json.dumps({"ok": False, "shows": "a steam train", "reason": "unrelated subject"})
AD_OK = json.dumps({"ok": True, "problems": [], "reason": "looks good"})
AD_BAD = json.dumps({"ok": False, "problems": ["picture shows a train"], "reason": "wrong picture"})


def qa(replies, **cfg):
    fake = FakeOpenAI(replies)
    return VisionQA({"enabled": True, **cfg}, {"model": "vision-x"}, client=fake), fake


def two_openverse_photos():
    return FakeHTTP(openverse={"results": [
        {"url": "https://img.ov.example/train.jpg", "license": "cc0", "title": "Baking soda", "width": 3000,
         "height": 2000},
        {"url": "https://img.ov.example/good.jpg", "license": "cc0", "title": "Baking soda", "width": 3000,
         "height": 2000}]})


def test_off_by_default_and_sends_the_picture():
    assert not VisionQA({}, {"model": "m", "api_key": "k", "base_url": "u"}).enabled
    q, fake = qa([YES])
    from PIL import Image
    v = q.check_photo(baking(), Image.new("RGB", (900, 700), "white"))
    assert v.ok and v.checked and "white powder" in v.reason
    content = fake.calls[0]["messages"][0]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "Sodium Bicarbonate" in content[0]["text"] and fake.calls[0]["model"] == "vision-x"


def test_rejected_stock_photo_is_skipped_for_the_next_one(tmp_path):
    q, fake = qa([NO, YES])
    http = two_openverse_photos()
    media = MediaStudio(BRAND, {"enabled": False}, remover=BackgroundRemover(enabled=False),
                        photo_cfg={"order": ["stock"]}, stock=StockPhotoSearcher({}, http_get=http), qa=q)
    res = media.get_product_photo(baking(), tmp_path)
    assert res.kind == "stock" and http.calls[-1][0] == "https://img.ov.example/good.jpg"
    assert res.qa_rejected and "train" in res.qa_rejected[0]["reason"]


def test_web_photo_refused_means_no_photo(tmp_path, product_photo):
    q, _ = qa([NO])
    from tests.conftest import FakeResponse
    searcher = ImageSearcher({}, search_fn=lambda s: [{"image": "https://img.example/p.png", "width": 800,
                                                       "height": 800}],
                             http_get=lambda url: FakeResponse(200, content=Path(product_photo).read_bytes(),
                                                               headers={"Content-Type": "image/png"}))
    media = MediaStudio(BRAND, {"enabled": True}, searcher=searcher, remover=BackgroundRemover(enabled=False),
                        photo_cfg={"order": ["web"], "allow_web_photos": True}, qa=q)
    res = media.get_product_photo(baking(), tmp_path)
    assert res.source == "" and res.qa_rejected


def test_text_only_model_turns_the_check_off_once():
    q, fake = qa([RuntimeError("Error 400: this model does not support image input")])
    from PIL import Image
    img = Image.new("RGB", (500, 500))
    assert q.check_photo(baking(), img).checked is False
    assert not q.enabled and q.check_photo(baking(), img).checked is False
    assert len(fake.calls) == 1


def test_a_reply_without_json_keeps_checking():
    q, _ = qa(["I think it is fine"])
    from PIL import Image
    assert q.check_photo(baking(), Image.new("RGB", (500, 500))).checked is False
    assert q.enabled


def test_pipeline_remakes_a_failed_ad_without_the_photo(settings, product_photo):
    pipe = make_pipeline(settings, product_photo)
    pipe.media.photo_cfg = {"order": ["web"], "allow_web_photos": True}
    q, fake = qa([YES, AD_BAD, AD_OK])
    pipe.media.qa = q
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False), threading.Event())
    out = Path(job.output_dir)
    report = json.loads((out / "qa_report.json").read_text())
    assert report["ad"]["ok"] is False and report["ad_remade"]["ok"] is True
    assert job.status == "done" and job.source_image == "" and not (out / "cutout.png").exists()
    assert len(fake.calls) == 3


def test_pipeline_flags_an_ad_that_still_fails(settings, product_photo):
    pipe = make_pipeline(settings, product_photo)
    pipe.media.photo_cfg = {"order": ["web"], "allow_web_photos": True}
    pipe.media.qa, _ = qa([YES, AD_BAD, AD_BAD])
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False), threading.Event())
    assert job.status == "partial" and any("AI QA" in e for e in job.errors)


def test_you_are_asked_before_a_failed_ad_is_thrown_away(settings, product_photo):
    pipe = make_pipeline(settings, product_photo)
    pipe.media.photo_cfg = {"order": ["web"], "allow_web_photos": True}
    pipe.media.qa, fake = qa([YES, AD_BAD])
    asked = []
    pipe.ask = lambda req: asked.append(req) or True          # you press "Keep it"
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False), threading.Event())
    assert asked and asked[0]["what"] == "finished ad" and "wrong picture" in asked[0]["reason"]
    assert job.status == "done" and len(fake.calls) == 2     # kept: no remake, no second check
    report = json.loads((Path(job.output_dir) / "qa_report.json").read_text())
    assert report["ad"]["kept_by_you"] is True


def test_answering_reject_does_what_the_ai_said(settings, product_photo):
    pipe = make_pipeline(settings, product_photo)
    pipe.media.photo_cfg = {"order": ["web"], "allow_web_photos": True}
    pipe.media.qa, _ = qa([YES, AD_BAD, AD_BAD])
    pipe.ask = lambda req: False                                # you press "Reject"
    job = pipe.run(JobResult(input=ProductInput("citric acid")),
                   JobOptions(generate_ad_image=True, export_excel=False), threading.Event())
    assert job.status == "partial"


def test_batch_runner_waits_for_your_answer_and_can_stop_asking():
    import queue
    from core.pipeline import BatchRunner
    events = queue.Queue()
    runner = BatchRunner(settings=None, events=events)

    def answer(keep, follow):
        kind, req = events.get(timeout=5)
        assert kind == "confirm" and req["what"] == "AI ad photo"
        req["keep"], req["follow_ai"] = keep, follow
        req["done"].set()
    t = threading.Thread(target=answer, args=(True, False)); t.start()
    assert runner.ask_user({"product": "Mint", "what": "AI ad photo", "image": None, "reason": "x"}) is True
    t.join()
    t = threading.Thread(target=answer, args=(False, True)); t.start()
    assert runner.ask_user({"product": "Mint", "what": "AI ad photo", "image": None, "reason": "x"}) is False
    t.join()
    assert runner.ask_user({"product": "Mint", "what": "AI ad photo", "image": None, "reason": "x"}) is False
    assert events.empty()                                       # "don't ask again in this batch"
