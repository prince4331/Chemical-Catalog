import pytest

from core.models import JobResult, ProductData, ProductInput
from core.publishers import (FacebookPublisher, PublishError, PublishLedger, WebsitePublisher,
                             render_mapping)
from tests.conftest import SAMPLE_JSON, FakeHTTP, FakeResponse


@pytest.fixture
def job(tmp_path):
    ad = tmp_path / "ad.png"
    ad.write_bytes(b"\x89PNG fake")
    return JobResult(input=ProductInput("citric", price="210"), product=ProductData.from_dict(SAMPLE_JSON),
                     ad_image=str(ad))


def web_cfg(**rest):
    base = {"endpoint_url": "https://shop.example/api/products", "token": "T", "auth_type": "bearer",
            "send_as": "json", "field_mapping": {"name": "{product_name}", "price": "{price}",
                                                 "meta": {"cas": "{cas_number}"}, "status": "draft"}}
    base.update(rest)
    return {"mode": "rest", "rest": base}


def test_render_mapping():
    out = render_mapping({"a": "{x}", "b": {"c": "{y}"}, "n": 5}, {"x": "1", "y": ["p", "q"]})
    assert out == {"a": "1", "b": {"c": "p, q"}, "n": 5}


def test_website_rest_json(job):
    http = FakeHTTP([FakeResponse(201, {"data": {"id": 7}})])
    res = WebsitePublisher(web_cfg(), http=http).publish(job, backoff=0.01)
    method, url, kw = http.calls[0]
    assert method == "POST" and url.endswith("/api/products")
    assert kw["headers"]["Authorization"] == "Bearer T"
    assert kw["json"] == {"name": "Citric Acid Monohydrate", "price": "210", "meta": {"cas": "5949-29-1"},
                          "status": "draft"}
    assert "7" in res


def test_website_retries_5xx_then_succeeds(job):
    http = FakeHTTP([FakeResponse(503, {"message": "busy"}), FakeResponse(200, {"id": 1})])
    WebsitePublisher(web_cfg(), http=http).publish(job, attempts=3, backoff=0.01)
    assert len(http.calls) == 2


def test_website_4xx_not_retried(job):
    http = FakeHTTP([FakeResponse(401, {"message": "bad token"})])
    with pytest.raises(PublishError, match="401"):
        WebsitePublisher(web_cfg(), http=http).publish(job, attempts=3, backoff=0.01)
    assert len(http.calls) == 1


def test_website_image_upload_first(job):
    http = FakeHTTP([FakeResponse(200, {"file": {"url": "https://cdn/x.png"}}), FakeResponse(200, {"id": 2})])
    cfg = web_cfg(image_upload_url="https://shop.example/api/upload", image_url_response_key="file.url",
                  field_mapping={"image": "{image_url}"})
    WebsitePublisher(cfg, http=http).publish(job, backoff=0.01)
    assert http.calls[0][1].endswith("/api/upload")
    assert http.calls[1][2]["json"] == {"image": "https://cdn/x.png"}


def test_website_missing_endpoint(job):
    with pytest.raises(PublishError, match="endpoint"):
        WebsitePublisher({"mode": "rest", "rest": {}}, http=FakeHTTP()).publish(job, backoff=0.01)


def test_website_rest_then_browser_fallback(job):
    class FakePage:
        def __init__(self):
            self.actions = []
        def __getattr__(self, name):
            return lambda *a, **k: self.actions.append((name, a))
    page = FakePage()

    class FakeBrowser:
        def new_page(self): return page
        def close(self): pass

    class FakePW:
        chromium = type("C", (), {"launch": staticmethod(lambda headless=True: FakeBrowser())})()
        def __enter__(self): return self
        def __exit__(self, *a): pass

    cfg = web_cfg()
    cfg["mode"] = "rest_then_playwright"
    cfg["playwright"] = {"new_product_url": "https://shop.example/admin/new",
                         "field_selectors": {"#name": "{product_name}"}, "image_input_selector": "#img",
                         "submit_selector": "#save"}
    http = FakeHTTP([FakeResponse(400, {"message": "bad"})])
    res = WebsitePublisher(cfg, http=http, playwright_factory=FakePW).publish(job, backoff=0.01)
    assert res == "uploaded via browser"
    names = [a[0] for a in page.actions]
    assert ("fill", ("#name", "Citric Acid Monohydrate")) in page.actions
    assert "set_input_files" in names and "click" in names


def fb_cfg(**kw):
    base = {"mode": "graph_api", "page_id": "123", "page_access_token": "PAT", "api_version": "v21.0",
            "prefer_video": True}
    base.update(kw)
    return base


def test_facebook_photo_post(job):
    http = FakeHTTP([FakeResponse(200, {"id": "1", "post_id": "123_9"})])
    res = FacebookPublisher(fb_cfg(), http=http).publish(job, backoff=0.01)
    _, url, kw = http.calls[0]
    assert url == "https://graph.facebook.com/v21.0/123/photos"
    assert kw["data"]["caption"] == SAMPLE_JSON["facebook_short_caption"]
    assert kw["data"]["access_token"] == "PAT" and kw["data"]["published"] == "true"
    assert "source" in kw["files_read"]
    assert "123_9" in res


def test_facebook_video_post_and_draft(job, tmp_path):
    vid = tmp_path / "promo.mp4"
    vid.write_bytes(b"fake mp4")
    job.video = str(vid)
    http = FakeHTTP([FakeResponse(200, {"id": "55"})])
    FacebookPublisher(fb_cfg(publish_as_draft=True), http=http).publish(job, backoff=0.01)
    _, url, kw = http.calls[0]
    assert url == "https://graph-video.facebook.com/v21.0/123/videos"
    assert kw["data"]["description"] == SAMPLE_JSON["facebook_short_caption"]
    assert kw["data"]["published"] == "false"


def test_facebook_expired_token_not_retried(job):
    http = FakeHTTP([FakeResponse(400, {"error": {"code": 190, "message": "Session has expired"}})])
    with pytest.raises(PublishError, match="expired"):
        FacebookPublisher(fb_cfg(), http=http).publish(job, attempts=3, backoff=0.01)
    assert len(http.calls) == 1


def test_facebook_needs_credentials(job):
    with pytest.raises(PublishError, match="Page ID"):
        FacebookPublisher(fb_cfg(page_id=""), http=FakeHTTP()).publish(job, backoff=0.01)


def test_ledger(tmp_path):
    led = PublishLedger(tmp_path / "ledger.json")
    assert led.get("Citric Acid", "facebook") is None
    led.record("Citric Acid", "facebook", {"result": "posted"})
    assert led.get("citric acid", "facebook")["result"] == "posted"
    led.clear()
    assert led.get("Citric Acid", "facebook") is None
