"""AI video: the task API is faked; the words and sound are added with the real ffmpeg."""
import json
import shutil
import subprocess
import threading

import pytest
from PIL import Image

from core.models import ProductData
from core.video_ai import AIVideoMaker, video_settings
from core.video_maker import VideoError, VideoMaker, probe_duration
from tests.test_stock_and_styles import BRAND

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


class Resp:
    def __init__(self, data=None, content=b"", status=200):
        self.status_code, self._data, self.content = status, data, content

    def json(self):
        return self._data


def test_empty_key_and_url_reuse_the_photo_ai_account():
    cfg = video_settings({"ai_model": "v"}, {"ai_base_url": "https://ark/api/v3", "ai_api_key": "k"})
    assert cfg["ai_base_url"] == "https://ark/api/v3" and cfg["ai_api_key"] == "k"
    assert video_settings({"ai_api_key": "own"}, {"ai_api_key": "k"})["ai_api_key"] == "own"


@needs_ffmpeg
def test_task_is_polled_and_the_words_are_added(tmp_path):
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=720x720:rate=24:duration=2", "-pix_fmt", "yuv420p", str(clip)], check=True)
    picture = tmp_path / "p.png"
    Image.new("RGB", (900, 900), (240, 200, 80)).save(picture)
    calls, states = [], ["running", "succeeded"]

    def http(method, url, **kw):
        calls.append((method, url, kw))
        if method == "POST":
            return Resp({"id": "cgt-1"})
        if url.endswith("/cgt-1"):
            return Resp({"status": states.pop(0), "content": {"video_url": "https://files/x.mp4"}})
        return Resp(content=clip.read_bytes())

    overlay = VideoMaker(BRAND, {"tts_enabled": False, "generate_ambient_music": True, "ffmpeg_path": "ffmpeg"})
    maker = AIVideoMaker({"ai_model": "seedance", "ai_base_url": "https://ark/api/v3", "ai_api_key": "k",
                          "duration": 5}, overlay, http=http, poll_seconds=0.01)
    out = maker.make_video(ProductData("Mint Flavour", "Food", ad_headline="Cool Mint"), picture,
                           tmp_path / "promo.mp4", tmp_path / "w", stop_event=threading.Event())
    body = calls[0][2]["json"]
    assert body["content"][1]["role"] == "first_frame" and body["watermark"] is False
    assert body["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
                                      "-of", "json", str(out)], capture_output=True, text=True).stdout)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1080, 1920)
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    assert 7.5 <= probe_duration(out, "ffprobe") <= 8.6


def test_failed_task_gives_the_reason(tmp_path):
    picture = tmp_path / "p.png"
    Image.new("RGB", (500, 500)).save(picture)

    def http(method, url, **kw):
        if method == "POST":
            return Resp({"id": "t"})
        return Resp({"status": "failed", "error": {"message": "model not activated"}})

    overlay = VideoMaker(BRAND, {"ffmpeg_path": "ffmpeg"})
    overlay.ffmpeg = overlay.ffmpeg or "ffmpeg"
    maker = AIVideoMaker({"ai_model": "m", "ai_base_url": "u", "ai_api_key": "k"}, overlay, http=http,
                         poll_seconds=0.01)
    with pytest.raises(VideoError, match="model not activated"):
        maker.make_video(ProductData("X", "Food"), picture, tmp_path / "o.mp4", tmp_path / "w")
