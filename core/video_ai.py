"""Promo video made by a video AI (BytePlus ModelArk / Seedance task API). Paid per video, off by default.

The AI only animates a clean product picture. Company name, product name, order line, voice-over and music are
added here with ffmpeg, so the AI cannot garble any text.
"""
from __future__ import annotations

import base64
import io
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageOps

from .media_studio import fit_text, text_size, vertical_fade
from .models import ProductData
from .utils import CancelledError, get_logger
from .video_maker import H, W, VideoError, VideoMaker, probe_duration

log = get_logger("video")

DEFAULT_PROMPT = (
    "Slow, smooth camera push-in on this product photo, like a premium television commercial. The product "
    "stays still and unchanged, its label stays sharp and exactly the same. Gentle movement of light, soft "
    "background blur, small natural motion of leaves or powder dust. No new objects, no new text, no people."
)


def video_settings(video_ai: dict, photo_ai: dict) -> dict:
    """An empty base URL / key means: the same account as the product photo AI."""
    cfg = dict(video_ai or {})
    for key in ("ai_base_url", "ai_api_key"):
        cfg[key] = (cfg.get(key) or (photo_ai or {}).get(key) or "").strip()
    return cfg


class AIVideoMaker:
    """``http(method, url, **kwargs)`` can be injected (tests never touch the network)."""

    def __init__(self, cfg: dict, overlay: VideoMaker, http: Callable[..., Any] | None = None,
                 poll_seconds: float = 6.0):
        self.cfg = cfg or {}
        self.overlay = overlay        # supplies the brand, fonts, ffmpeg, voice and music
        self.poll_seconds = poll_seconds
        self._http = http

    @property
    def configured(self) -> bool:
        return bool(self.cfg.get("ai_model") and self.cfg.get("ai_base_url") and self.cfg.get("ai_api_key"))

    def _request(self, method: str, url: str, **kw):
        if self._http is not None:
            return self._http(method, url, **kw)
        import requests
        return requests.request(method, url, **kw)

    def _api(self, method: str, path: str, **kw) -> dict:
        url = self.cfg["ai_base_url"].rstrip("/") + path
        resp = self._request(method, url, headers={"Authorization": f"Bearer {self.cfg['ai_api_key']}"},
                             timeout=60, **kw)
        try:
            data = resp.json() or {}
        except ValueError:
            data = {}
        if resp.status_code >= 300:
            msg = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else ""
            raise VideoError(f"video AI answered {resp.status_code}: {msg or str(data)[:200]}")
        return data

    # ------------------------------------------------------------ AI clip
    def _data_url(self, picture: Path) -> str:
        img = ImageOps.exif_transpose(Image.open(picture)).convert("RGB")
        img.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=92)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    def _clip(self, picture: Path, dest: Path, stop: threading.Event | None) -> Path:
        body = {
            "model": self.cfg["ai_model"],
            "content": [
                {"type": "text", "text": self.cfg.get("prompt") or DEFAULT_PROMPT},
                {"type": "image_url", "image_url": {"url": self._data_url(picture)}, "role": "first_frame"},
            ],
            "duration": int(self.cfg.get("duration", 5)),
            "resolution": self.cfg.get("resolution", "720p"),
            "ratio": "adaptive",      # follow the picture's shape
            "watermark": False,
        }
        task = self._api("POST", "/contents/generations/tasks", json=body).get("id")
        if not task:
            raise VideoError("video AI gave no task id")
        log.info("Video AI is working (task %s); this usually takes a few minutes.", task)
        deadline = time.monotonic() + float(self.cfg.get("timeout_seconds", 600))
        while True:
            if stop is not None and stop.wait(self.poll_seconds):
                try:
                    self._api("DELETE", f"/contents/generations/tasks/{task}")   # works while still queued
                except Exception:
                    pass
                raise CancelledError("stopped by user")
            if stop is None:
                time.sleep(self.poll_seconds)
            data = self._api("GET", f"/contents/generations/tasks/{task}")
            status = data.get("status")
            if status == "succeeded":
                break
            if status in ("failed", "expired", "cancelled"):
                why = (data.get("error") or {}).get("message", "") if isinstance(data.get("error"), dict) else ""
                raise VideoError(f"video AI {status}: {why or 'no reason given'}")
            if time.monotonic() > deadline:
                raise VideoError(f"video AI did not finish in time (task {task})")
        url = (data.get("content") or {}).get("video_url")
        if not url:
            raise VideoError("video AI finished but gave no video address")
        resp = self._request("GET", url, timeout=300)
        if resp.status_code != 200 or not resp.content:
            raise VideoError("could not download the AI video")
        dest.write_bytes(resp.content)
        return dest

    # ------------------------------------------------------------ words on top
    def _words(self, product: ProductData, path: Path) -> Path:
        """Transparent 1080x1920 layer: company at the top, product name and order line at the bottom."""
        brand, fonts = self.overlay.brand, self.overlay.fonts
        accent = self.overlay.accent
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        layer.alpha_composite(vertical_fade((W, H), (0, 0, 0), 190, 0, 0.0, 0.24))
        layer.alpha_composite(vertical_fade((W, H), (0, 0, 0), 0, 225, 0.64, 1.0))
        d = ImageDraw.Draw(layer)

        def centred(text: str, y: int, size: int, fill, bold: bool = True) -> int:
            font, lines, lh = fit_text(d, text, fonts, W - 120, int(size * 2.6), max_size=size,
                                       min_size=24, max_lines=2, bold=bold)
            for line in lines:
                tw, _ = text_size(d, line, font)
                d.text(((W - tw) // 2, y), line, font=font, fill=fill)
                y += lh
            return y

        y = centred(brand.get("company_name") or "", 90, 66, (255, 255, 255))
        if brand.get("tagline"):
            centred(brand["tagline"], y + 10, 36, (230, 234, 240), bold=False)
        y = centred(product.product_name, 1420, 100, tuple(accent[:3]))
        if product.ad_headline:
            y = centred(product.ad_headline, y + 16, 46, (255, 255, 255), bold=False)
        number = brand.get("whatsapp") or brand.get("phone") or ""
        if number:
            label = f"Order on WhatsApp  {number}" if brand.get("whatsapp") else f"Call to order  {number}"
            centred(label, max(y + 40, 1700), 46, (255, 255, 255))
        layer.save(path)
        return path

    # ------------------------------------------------------------ main
    def make_video(self, product: ProductData, picture: Path, out_path: Path, work_dir: Path,
                   stop_event: threading.Event | None = None) -> Path:
        if not self.overlay.available():
            raise VideoError("ffmpeg was not found. Install it and/or set its path in AI & Integrations.")
        if not self.configured:
            raise VideoError("Video AI has no model, base URL or key (AI & Integrations > Video AI)")
        work_dir.mkdir(parents=True, exist_ok=True)
        clip = self._clip(Path(picture), work_dir / "ai_clip.mp4", stop_event)
        ffmpeg = self.overlay.ffmpeg
        clip_len = probe_duration(clip, self.overlay.ffprobe) or float(self.cfg.get("duration", 5))

        voice, music = self.overlay._prepare_audio(product, work_dir, 15.0)
        total = max(clip_len, 8.0)
        if voice:
            total = max(total, min(20.0, (probe_duration(voice, self.overlay.ffprobe) or 0) + 1.5))

        # forward + backward, so a short clip can repeat without a visible jump
        pingpong = work_dir / "pingpong.mp4"
        self._run([ffmpeg, "-y", "-loglevel", "error", "-i", str(clip), "-filter_complex",
                   "[0:v]split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-an",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", str(pingpong)])
        words = self._words(product, work_dir / "words.png")
        silent = work_dir / "composed.mp4"
        graph = (f"[0:v]split[a][b];"
                 f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,"
                 f"eq=brightness=-0.2[bg];"
                 f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
                 f"[bg][fg]overlay=(W-w)/2:(H-h)/2[v1];"
                 f"[v1][1:v]overlay=0:0,fps=25,format=yuv420p[v]")
        self._run([ffmpeg, "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(pingpong), "-i", str(words),
                   "-filter_complex", graph, "-map", "[v]", "-an", "-t", f"{total:.2f}", "-c:v", "libx264",
                   "-crf", "20", str(silent)])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        self.overlay._mux(silent, voice, music, out_path, total)
        return out_path

    @staticmethod
    def _run(cmd: list[str]) -> None:
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise VideoError(f"ffmpeg failed: {res.stderr.strip()[:300]}")
