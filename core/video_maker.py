"""Vertical 1080x1920 promo video: Pillow-rendered animated frames + edge-tts voice + music, muxed by ffmpeg."""
from __future__ import annotations

import asyncio
import math
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from .config import resolve_path
from .media_studio import (FontManager, draw_formula, fit_text, hex_to_rgb, readable_on, shade, text_size,
                           wrap_text)
from .chem_data import pretty_formula
from .models import ProductData
from .utils import CancelledError, get_logger

log = get_logger("video")

W, H = 1080, 1920


class VideoError(Exception):
    pass


def find_binary(name: str, configured: str = "") -> str:
    for cand in (configured, name):
        if not cand:
            continue
        p = resolve_path(cand) if ("/" in cand or "\\" in cand) else None
        if p and p.is_file():
            return str(p)
        found = shutil.which(cand)
        if found:
            return found
    return ""


def probe_duration(path: Path, ffprobe: str) -> float:
    if not ffprobe:
        return 0.0
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(path)],
                             capture_output=True, text=True, timeout=30)
        return float(out.stdout.strip() or 0)
    except Exception:
        return 0.0


def build_narration(p: ProductData, brand: dict) -> str:
    apps = ", ".join(p.key_applications[:3])
    company = brand.get("company_name") or "us"
    place = (brand.get("address") or "Mitford, Dhaka").split(",")[0]
    pack = p.standard_packaging[0] if p.standard_packaging else "bulk packing"
    text = f"{p.product_name}. "
    if apps:
        text += f"Used in {apps}. "
    text += f"Available wholesale in {pack} from {company}, {place}. Order in bulk today."
    return text


def tts_to_file(text: str, voice: str, rate: str, out_path: Path) -> Path:
    """Synthesize speech with edge-tts (needs internet)."""
    import edge_tts

    async def _run() -> None:
        comm = edge_tts.Communicate(text, voice=voice, rate=rate or "+0%")
        await comm.save(str(out_path))

    try:
        asyncio.run(_run())
    except RuntimeError:  # an event loop already running in this thread
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_run())
        finally:
            loop.close()
    if not out_path.exists() or out_path.stat().st_size < 200:
        raise VideoError("edge-tts produced no audio")
    return out_path


def ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


class VideoMaker:
    def __init__(self, brand: dict, cfg: dict, tts_fn: Callable[[str, str, str, Path], Path] | None = None):
        self.brand = brand
        self.cfg = cfg
        self.tts_fn = tts_fn or tts_to_file
        self.fonts = FontManager(brand.get("font_path", ""))
        self.primary = hex_to_rgb(brand.get("primary_color", "#0B3D91"))
        self.secondary = hex_to_rgb(brand.get("secondary_color", "#1E88E5"), (30, 136, 229))
        self.accent = hex_to_rgb(brand.get("accent_color", "#FFB300"), (255, 179, 0))
        self.ffmpeg = find_binary("ffmpeg", cfg.get("ffmpeg_path", "ffmpeg"))
        self.ffprobe = find_binary("ffprobe", cfg.get("ffprobe_path", "ffprobe"))

    def available(self) -> bool:
        return bool(self.ffmpeg)

    # ------------------------------------------------------------ layers
    def _background(self) -> Image.Image:
        grad = Image.linear_gradient("L").resize((W, H))
        bg = Image.composite(Image.new("RGB", (W, H), shade(self.primary, 0.35)),
                             Image.new("RGB", (W, H), self.primary), grad).convert("RGBA")
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse((-200, 300, W + 200, 1300), fill=self.secondary + (120,))
        return Image.alpha_composite(bg, glow.filter(ImageFilter.GaussianBlur(140)))

    def _text_card(self, title: str, lines: list[str], width: int = W - 140) -> Image.Image:
        """A rounded translucent card with a heading and bullet lines."""
        tmp = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        tfont = self.fonts.get(56)
        bfont = self.fonts.get(42, bold=False)
        wrapped: list[str] = []
        for ln in lines:
            wrapped.extend(wrap_text(tmp, ln, bfont, width - 120) or [""])
        wrapped = wrapped[:9]
        h = 60 + 80 + len(wrapped) * 58 + 50
        card = Image.new("RGBA", (width, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        d.rounded_rectangle((0, 0, width - 1, h - 1), radius=40, fill=(255, 255, 255, 235))
        d.rounded_rectangle((0, 0, 16, h - 1), radius=8, fill=self.accent + (255,))
        d.text((60, 50), title, font=tfont, fill=self.primary)
        y = 50 + 90
        for ln in wrapped:
            d.text((60, y), ln, font=bfont, fill=(30, 36, 48))
            y += 58
        return card

    def _title_layer(self, product: ProductData) -> Image.Image:
        layer = Image.new("RGBA", (W, 330), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        font, lines, lh = fit_text(d, product.product_name, self.fonts, W - 120, 230, max_size=92,
                                   min_size=48, max_lines=2)
        y = 10
        for ln in lines:
            tw, _ = text_size(d, ln, font)
            d.text(((W - tw) // 2 + 3, y + 4), ln, font=font, fill=(0, 0, 0, 120))
            d.text(((W - tw) // 2, y), ln, font=font, fill=(255, 255, 255))
            y += lh
        sub = product.category
        if product.chemical_formula != "N/A":
            sub += f"  •  {pretty_formula(product.chemical_formula)}"
        sfont = self.fonts.get(44, bold=False)
        tw, _ = text_size(d, sub, sfont)
        d.text(((W - tw) // 2, y + 14), sub, font=sfont, fill=self.accent)
        return layer

    def _spec_layer(self, product: ProductData, structure: Image.Image | None) -> Image.Image:
        """Formula / CAS / weight on the left, the bond structure on the right."""
        width, h = W - 140, 520
        card = Image.new("RGBA", (width, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        d.rounded_rectangle((0, 0, width - 1, h - 1), radius=40, fill=(255, 255, 255, 240))
        d.rounded_rectangle((0, 0, 16, h - 1), radius=8, fill=self.accent + (255,))
        d.text((60, 44), "Chemical Specs", font=self.fonts.get(54), fill=self.primary)
        lf = self.fonts.get(34, bold=False)
        vf = self.fonts.get(44)
        y = 140
        text_w = 470 if structure is not None else width - 120
        rows = []
        if product.chemical_formula not in ("", "N/A"):
            rows.append(("Formula", product.chemical_formula, True))
        if product.cas_number not in ("", "N/A"):
            rows.append(("CAS", product.cas_number, False))
        if product.molecular_weight:
            rows.append(("Mol. weight", product.molecular_weight, False))
        if product.e_number:
            rows.append(("E number", product.e_number, False))
        for label, value, is_formula in rows[:4]:
            d.text((60, y), label, font=lf, fill=(90, 98, 112))
            if is_formula:
                draw_formula(d, (60, y + 40), value, vf, (24, 30, 40))
            else:
                vfont, vl, _ = fit_text(d, value, self.fonts, text_w, 60, max_size=44, min_size=24, max_lines=1)
                d.text((60, y + 40), vl[0] if vl else value, font=vfont, fill=(24, 30, 40))
            y += 92
        if structure is not None:
            st = structure.copy()
            box = (width - 60 - 400, 60, width - 50, h - 40)
            st.thumbnail((box[2] - box[0], box[3] - box[1]), Image.Resampling.LANCZOS)
            card.alpha_composite(st, (box[0] + (box[2] - box[0] - st.width) // 2,
                                      box[1] + (box[3] - box[1] - st.height) // 2))
        return card

    def _cta_layer(self, product: ProductData) -> Image.Image:
        contact = []
        if self.brand.get("phone"):
            contact.append(f"Call: {self.brand['phone']}")
        if self.brand.get("whatsapp"):
            contact.append(f"WhatsApp: {self.brand['whatsapp']}")
        if self.brand.get("website"):
            contact.append(self.brand["website"])
        pack = ", ".join(product.standard_packaging[:3]) or "Bulk packing"
        lines = [f"Packing: {pack}"]
        if product.common_origins:
            lines.append(f"Origin: {', '.join(product.common_origins[:3])}")
        lines.extend(contact or [self.brand.get("address") or "Mitford, Dhaka"])
        return self._text_card("Bulk Orders Welcome", lines)

    # ------------------------------------------------------------- audio
    def _prepare_audio(self, product: ProductData, work: Path, duration: float) -> tuple[Path | None, Path | None]:
        voice_path = None
        if self.cfg.get("tts_enabled", True):
            try:
                voice_path = self.tts_fn(build_narration(product, self.brand),
                                         self.cfg.get("tts_voice", "en-US-AriaNeural"),
                                         self.cfg.get("tts_rate", "+0%"), work / "voice.mp3")
            except Exception as exc:
                log.warning("Voice-over skipped (edge-tts failed: %s)", exc)
                voice_path = None
        music_path = None
        configured = resolve_path(self.cfg.get("background_music_path", ""))
        if configured and configured.is_file():
            music_path = configured
        elif self.cfg.get("generate_ambient_music", True):
            music_path = work / "ambient.m4a"
            # A soft major-chord pad with slow tremolo, generated locally (no copyright issues).
            expr = ("0.25*sin(2*PI*220*t)+0.18*sin(2*PI*277.18*t)+0.16*sin(2*PI*329.63*t)"
                    "+0.08*sin(2*PI*440*t)")
            cmd = [self.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                   f"aevalsrc='{expr}':s=44100:d={duration + 1:.2f}",
                   "-af", f"tremolo=f=0.4:d=0.5,afade=t=in:d=1.2,afade=t=out:st={max(0.5, duration - 1.5):.2f}:d=1.5,"
                          "lowpass=f=1800,volume=0.6",
                   "-c:a", "aac", "-b:a", "128k", str(music_path)]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                log.warning("Could not generate ambient music: %s", res.stderr.strip()[:300])
                music_path = None
        return voice_path, music_path

    # -------------------------------------------------------------- main
    def make_video(self, product: ProductData, ad_image_path: Path | None, cutout: Image.Image | None,
                   out_path: Path, work_dir: Path, stop_event: threading.Event | None = None,
                   structure: Image.Image | None = None) -> Path:
        if not self.available():
            raise VideoError("ffmpeg was not found. Install it and/or set its path in AI & Integrations.")
        work_dir.mkdir(parents=True, exist_ok=True)
        fps = int(self.cfg.get("fps", 25))
        target = float(self.cfg.get("duration_seconds", 12))
        target = max(10.0, min(15.0, target))

        voice_path, music_path = self._prepare_audio(product, work_dir, target)
        if voice_path:
            vlen = probe_duration(voice_path, self.ffprobe)
            if vlen:
                target = max(10.0, min(15.0, vlen + 1.5))
        n_frames = int(target * fps)

        bg = self._background()
        # Hero visual: the finished ad if available, else the cut-out on a white card.
        hero: Image.Image
        show_logo_bar = False
        if ad_image_path and Path(ad_image_path).is_file():
            hero = Image.open(ad_image_path).convert("RGBA")
            hero.thumbnail((W - 100, 1150), Image.Resampling.LANCZOS)
            mask = Image.new("L", hero.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, hero.width - 1, hero.height - 1), radius=36, fill=255)
            hero.putalpha(mask)
        elif cutout is not None:
            show_logo_bar = True
            hero = Image.new("RGBA", (W - 160, W - 160), (255, 255, 255, 255))
            c = cutout.copy()
            c.thumbnail((hero.width - 80, hero.height - 80), Image.Resampling.LANCZOS)
            hero.alpha_composite(c, ((hero.width - c.width) // 2, (hero.height - c.height) // 2))
        else:
            raise VideoError("no ad image or product image to build the video from")

        title = self._title_layer(product)
        apps = self._text_card("Key Applications", [f"• {a}" for a in product.key_applications[:6]]
                               or ["• Industrial & commercial use"])
        cta = self._cta_layer(product)
        logo_bar = self._logo_bar() if show_logo_bar else None

        # Scenes: (layer, start, end, y, slide-in from x). Times in seconds.
        has_spec = product.is_single_chemical and (structure is not None or product.chemical_formula != "N/A")
        if has_spec:
            spec = self._spec_layer(product, structure)
            marks = [0.5, target * 0.32, target * 0.55, target * 0.76]
            scenes = [(title, marks[0], marks[1], 1380, W), (spec, marks[1], marks[2], 1210, W),
                      (apps, marks[2], marks[3], 1210, W), (cta, marks[3], None, 1210, -cta.width)]
        else:
            marks = [0.5, target * 0.42, target * 0.72]
            scenes = [(title, marks[0], marks[1], 1380, W), (apps, marks[1], marks[2], 1210, W),
                      (cta, marks[2], None, 1210, -cta.width)]
        s1_end = marks[1]

        out_path.parent.mkdir(parents=True, exist_ok=True)
        silent = work_dir / "video_silent.mp4"
        cmd = [self.ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "21", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(silent)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for i in range(n_frames):
                if stop_event is not None and stop_event.is_set():
                    raise CancelledError("stopped by user")
                t = i / fps
                frame = self._frame(t, target, s1_end, bg, hero, scenes, logo_bar)
                assert proc.stdin is not None
                proc.stdin.write(frame.convert("RGB").tobytes())
            assert proc.stdin is not None
            proc.stdin.close()
            err = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
            if proc.wait() != 0:
                raise VideoError(f"ffmpeg encode failed: {err[:400]}")
        except BaseException:
            proc.kill()
            proc.wait()
            raise

        self._mux(silent, voice_path, music_path, out_path, target)
        log.info("Video saved: %s (%.1fs)", out_path.name, target)
        return out_path

    def _logo_bar(self) -> Image.Image:
        bar = Image.new("RGBA", (W, 150), (0, 0, 0, 0))
        d = ImageDraw.Draw(bar)
        path = resolve_path(self.brand.get("logo_path", ""))
        x = 60
        if path and path.is_file():
            try:
                logo = ImageOps.exif_transpose(Image.open(path)).convert("RGBA")
                logo.thumbnail((260, 100), Image.Resampling.LANCZOS)
                bar.alpha_composite(logo, (x, (150 - logo.height) // 2))
                x += logo.width + 24
            except Exception:
                pass
        font = self.fonts.get(48)
        d.text((x, 45), self.brand.get("company_name") or "", font=font, fill=(255, 255, 255))
        return bar

    def _frame(self, t, total, s1_end, bg, hero, scenes, logo_bar) -> Image.Image:
        frame = bg.copy()
        # gentle Ken Burns zoom on the hero for the whole video
        zoom = 1.0 + 0.06 * (t / total)
        hw, hh = int(hero.width * zoom), int(hero.height * zoom)
        h_img = hero.resize((hw, hh), Image.Resampling.BILINEAR)
        hero_y = 200 if t < s1_end else int(200 - 60 * ease_out((t - s1_end) / 0.6))
        frame.alpha_composite(h_img, ((W - hw) // 2, hero_y))
        if logo_bar is not None:
            frame.alpha_composite(logo_bar, (0, 40))

        def place(layer: Image.Image, start: float, y: int, end: float | None = None, from_x: int = W):
            if t < start:
                return
            p = ease_out((t - start) / 0.7)
            x = int(from_x * (1 - p) + ((W - layer.width) // 2) * p)
            alpha = p
            if end is not None and t > end - 0.4:
                alpha = max(0.0, (end - t) / 0.4)
            if alpha <= 0:
                return
            lay = layer
            if alpha < 1:
                lay = layer.copy()
                lay.putalpha(layer.getchannel("A").point(lambda a: int(a * alpha)))
            frame.alpha_composite(lay, (x, y))

        for layer, start, end, y, from_x in scenes:
            place(layer, start, y, end=end, from_x=from_x)
        # pulsing badge at the bottom
        if t > 0.8:
            pulse = 1 + 0.04 * math.sin(t * 4)
            badge = self.brand.get("badge_text") or "Wholesale & Bulk Available"
            font = self.fonts.get(int(40 * pulse))
            d = ImageDraw.Draw(frame)
            tw, th = text_size(d, badge, font)
            while tw > W - 120 and font.size > 20:
                font = self.fonts.get(font.size - 2)
                tw, th = text_size(d, badge, font)
            x, y = (W - tw) // 2, 1790
            d.rounded_rectangle((x - 30, y - 18, x + tw + 30, y + th + 26), radius=40, fill=self.accent + (255,))
            bb = d.textbbox((0, 0), badge, font=font)
            d.text((x - bb[0], y - bb[1] + 4), badge, font=font, fill=readable_on(self.accent))
        # fade in / out
        fade = min(1.0, t / 0.4, max(0.0, (total - t) / 0.5))
        if fade < 1:
            black = Image.new("RGBA", (W, H), (0, 0, 0, int(255 * (1 - fade))))
            frame.alpha_composite(black)
        return frame

    def _mux(self, silent: Path, voice: Path | None, music: Path | None, out_path: Path, duration: float) -> None:
        vol = float(self.cfg.get("music_volume", 0.18))
        inputs = ["-i", str(silent)]
        filters = []
        labels = []
        idx = 1
        if voice:
            inputs += ["-i", str(voice)]
            filters.append(f"[{idx}:a]adelay=400|400,volume=1.0[v]")
            labels.append("[v]")
            idx += 1
        if music:
            inputs += ["-stream_loop", "-1", "-i", str(music)]  # loop short tracks; -t caps the output
            filters.append(f"[{idx}:a]volume={vol if voice else min(1.0, vol * 3):.3f},"
                           f"afade=t=out:st={max(0.1, duration - 1.2):.2f}:d=1.2[m]")
            labels.append("[m]")
            idx += 1
        if not labels:
            shutil.copyfile(silent, out_path)
            return
        if len(labels) == 2:
            filters.append("[v][m]amix=inputs=2:duration=longest:dropout_transition=0[aout]")
        else:
            filters.append(f"{labels[0]}anull[aout]")
        cmd = [self.ffmpeg, "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(filters),
               "-map", "0:v", "-map", "[aout]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
               "-t", f"{duration:.2f}", "-movflags", "+faststart", str(out_path)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            log.warning("Audio mix failed (%s); saving video without sound.", res.stderr.strip()[:300])
            shutil.copyfile(silent, out_path)
