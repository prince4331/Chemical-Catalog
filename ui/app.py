"""Main window: four-tab dark dashboard wired to the background batch runner."""
from __future__ import annotations

import queue
from tkinter import messagebox

import customtkinter as ctk

from core.config import PROJECT_ROOT, Settings
from core.models import JobOptions, ProductInput
from core.pipeline import BatchRunner
from core.utils import get_logger, setup_logging
from core.video_maker import find_binary

from .brand_tab import BrandTab
from .generator_tab import GeneratorTab
from .integrations_tab import IntegrationsTab
from .queue_tab import QueueTab

APP_TITLE = "B2B Product & Chemical Catalog Auto-Factory"


class CatalogApp(ctk.CTk):
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings()
        ctk.set_appearance_mode(self.settings.get("app", "appearance_mode", default="dark"))
        ctk.set_default_color_theme(self.settings.get("app", "color_theme", default="blue"))
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1280x820")
        self.minsize(1040, 680)

        self.log_queue: "queue.Queue[str]" = queue.Queue()
        self.events: "queue.Queue[tuple]" = queue.Queue()
        setup_logging(PROJECT_ROOT / "logs", self.log_queue)
        self.logger = get_logger("ui")
        self.runner = BatchRunner(self.settings, self.events)

        header = ctk.CTkFrame(self, height=56, corner_radius=0)
        header.pack(fill="x")
        ctk.CTkLabel(header, text="🧪  " + APP_TITLE, font=ctk.CTkFont(size=20, weight="bold")).pack(
            side="left", padx=16, pady=12)
        self.header_status = ctk.CTkLabel(header, text="Idle", text_color="gray70")
        self.header_status.pack(side="right", padx=16)

        self.tabs = ctk.CTkTabview(self)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        for name in ("Generator", "Brand & Templates", "AI & Integrations", "Batch Queue & Logs"):
            self.tabs.add(name)
        self.queue_tab = QueueTab(self, self.tabs.tab("Batch Queue & Logs"))
        self.generator = GeneratorTab(self, self.tabs.tab("Generator"))
        self.brand_tab = BrandTab(self, self.tabs.tab("Brand & Templates"))
        self.integrations = IntegrationsTab(self, self.tabs.tab("AI & Integrations"))

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(150, self._pump)
        self.logger.info("Ready. Output folder: %s", self.settings.output_dir())

    # ----------------------------------------------------------- helpers
    def log(self, msg: str) -> None:
        self.logger.info(msg)

    def check_ready(self, opts: JobOptions) -> str | None:
        ai = self.settings.section("ai")
        local = ai.get("provider") == "ollama" or "localhost" in ai.get("base_url", "")
        if not ai.get("base_url"):
            return "Set an AI provider / base URL in 'AI & Integrations'."
        if not ai.get("api_key") and not local:
            return "Enter your AI API key in 'AI & Integrations' (or set B2B_AI_API_KEY)."
        if not ai.get("model"):
            return "Pick an AI model in 'AI & Integrations' (use 'Fetch models')."
        if opts.generate_ad_image and opts.ad_style == "ai":
            ph = self.settings.section("product_photo")
            if not (ph.get("ai_model") and ph.get("ai_base_url") and ph.get("ai_api_key")):
                return ("'AI image' needs an image model, base URL and key in AI & Integrations > Product photo AI, "
                        "or pick 'Design (free)'.")
        if opts.generate_video and opts.video_style == "ai":
            from core.video_ai import video_settings
            va = video_settings(self.settings.section("video_ai"), self.settings.section("product_photo"))
            if not (va.get("ai_model") and va.get("ai_base_url") and va.get("ai_api_key")):
                return ("'AI video' needs a video model, base URL and key in AI & Integrations > Video AI, "
                        "or pick 'Slideshow (free)'.")
        if opts.generate_video and not find_binary("ffmpeg", self.settings.get("video", "ffmpeg_path", default="")):
            return "Video needs ffmpeg. Install it (see README) or untick 'Generate Promo Video'."
        if opts.post_facebook:
            fb = self.settings.section("facebook")
            if fb.get("mode", "graph_api") != "playwright" and not (fb.get("page_id") and fb.get("page_access_token")):
                return "Facebook posting needs a Page ID and Page access token (AI & Integrations)."
        if opts.upload_website:
            web = self.settings.section("website")
            if web.get("mode") == "rest" and not web.get("rest", {}).get("endpoint_url"):
                return "Website upload needs a REST endpoint URL (AI & Integrations)."
        return None

    def start_batch(self, items: list[ProductInput], opts: JobOptions) -> None:
        try:
            self.runner = BatchRunner(self.settings, self.events)
            self.runner.start(items, opts)
        except RuntimeError as exc:
            messagebox.showwarning("Busy", str(exc))
            return
        self.generator.set_running(True)
        self.generator.progress.set(0)
        self.header_status.configure(text=f"Running {len(items)} product(s)…", text_color="#4FA3F7")

    def stop_batch(self) -> None:
        self.runner.stop()

    # ------------------------------------------------------ event pump
    def _pump(self) -> None:
        try:
            for _ in range(200):
                line = self.log_queue.get_nowait()
                self.queue_tab.append_log(line)
        except queue.Empty:
            pass
        try:
            for _ in range(100):
                kind, payload = self.events.get_nowait()
                if kind == "job":
                    self.queue_tab.update_job(payload)
                    self.generator.show_job(payload)
                elif kind == "confirm":
                    from .confirm_dialog import ConfirmRejectDialog
                    self.header_status.configure(text="Waiting for your decision…", text_color="#F0B44C")
                    ConfirmRejectDialog(self, payload)
                elif kind == "progress":
                    self.generator.set_progress(*payload)
                elif kind == "batch_done":
                    self.generator.set_running(False)
                    s = payload
                    text = (f"Done: {s.get('done', 0)} ok, {s.get('partial', 0)} partial, "
                            f"{s.get('failed', 0)} failed, {s.get('cancelled', 0)} stopped ({s.get('seconds', 0)}s)")
                    self.header_status.configure(text=text, text_color="gray70")
                    self.generator.status_lbl.configure(text=text)
        except queue.Empty:
            pass
        self.after(150, self._pump)

    def on_close(self) -> None:
        if self.runner.running:
            if not messagebox.askyesno("Batch running", "A batch is still running. Stop it and quit?"):
                return
            self.runner.stop()
            self.runner.join(timeout=5)
        self.destroy()


def run() -> None:
    app = CatalogApp()
    app.mainloop()
