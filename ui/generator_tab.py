"""Generator tab: single entry / bulk upload, option toggles, start/stop, live preview."""
from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image

from core.chem_data import pretty_formula
from core.input_loader import dedupe, load_file
from core.models import JobOptions, JobResult, ProductInput

from .widgets import open_path


class GeneratorTab:
    def __init__(self, app, parent: ctk.CTkFrame):
        self.app = app
        self.items: list[ProductInput] = []
        defaults = app.settings.get("defaults", default={}) or {}
        parent.grid_columnconfigure(0, weight=1, uniform="g")
        parent.grid_columnconfigure(1, weight=1, uniform="g")
        parent.grid_rowconfigure(0, weight=1)

        left = ctk.CTkScrollableFrame(parent, label_text="Products to generate")
        left.grid(row=0, column=0, sticky="nsew", padx=(8, 4), pady=8)
        left.grid_columnconfigure(1, weight=1)
        right = ctk.CTkFrame(parent)
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 8), pady=8)
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        # ---- single entry
        self.name_var = ctk.StringVar()
        self.notes_var = ctk.StringVar()
        self.price_var = ctk.StringVar()
        self.moq_var = ctk.StringVar()
        r = 0
        ctk.CTkLabel(left, text="Single product", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=10, pady=(6, 4)); r += 1
        for label, var, ph in (("Product name", self.name_var, "e.g. Citric Acid Monohydrate"),
                               ("Notes (optional)", self.notes_var, "e.g. Food grade, China origin, 25kg bag"),
                               ("Price (optional)", self.price_var, "e.g. 210/kg"),
                               ("MOQ (optional)", self.moq_var, "e.g. 1 bag")):
            ctk.CTkLabel(left, text=label, anchor="w").grid(row=r, column=0, sticky="w", padx=10, pady=3)
            e = ctk.CTkEntry(left, textvariable=var, placeholder_text=ph)
            e.grid(row=r, column=1, sticky="we", padx=10, pady=3)
            if var is self.name_var:
                e.bind("<Return>", lambda _e: self.add_single())
            r += 1
        btns = ctk.CTkFrame(left, fg_color="transparent")
        btns.grid(row=r, column=0, columnspan=2, sticky="we", padx=6, pady=6); r += 1
        ctk.CTkButton(btns, text="➕ Add to list", command=self.add_single).pack(side="left", padx=4)
        ctk.CTkButton(btns, text="📂 Bulk upload .txt / .csv", command=self.bulk_upload).pack(side="left", padx=4)
        ctk.CTkButton(btns, text="Clear list", fg_color="gray30", command=self.clear_items).pack(side="left", padx=4)

        self.list_box = ctk.CTkTextbox(left, height=180)
        self.list_box.grid(row=r, column=0, columnspan=2, sticky="we", padx=10, pady=4); r += 1
        self.list_box.configure(state="disabled")

        # ---- toggles
        ctk.CTkLabel(left, text="Outputs", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=10, pady=(12, 4)); r += 1
        self.opt_vars = {
            "generate_ad_image": ctk.BooleanVar(value=defaults.get("generate_ad_image", True)),
            "generate_spec_card": ctk.BooleanVar(value=defaults.get("generate_spec_card", False)),
            "generate_video": ctk.BooleanVar(value=defaults.get("generate_video", False)),
            "export_excel": ctk.BooleanVar(value=defaults.get("export_excel", True)),
            "upload_website": ctk.BooleanVar(value=defaults.get("upload_website", False)),
            "post_facebook": ctk.BooleanVar(value=defaults.get("post_facebook", False)),
        }
        labels = {"generate_ad_image": "Generate Commercial Ad Image",
                  "generate_spec_card": "Also make a spec card image (optional)",
                  "generate_video": "Generate Promo Video (10-15s, 1080x1920)",
                  "export_excel": "Export to Excel",
                  "upload_website": "Auto-Upload to Website",
                  "post_facebook": "Auto-Post to Facebook Page"}
        for key, var in self.opt_vars.items():
            ctk.CTkCheckBox(left, text=labels[key], variable=var).grid(
                row=r, column=0, columnspan=2, sticky="w", padx=14, pady=3)
            r += 1
        # ---- how the ad image is made
        pcfg = app.settings.get("product_photo", default={}) or {}
        ctk.CTkLabel(left, text="Ad image style", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=10, pady=(12, 4)); r += 1
        self.STYLE_LABELS = {"design": "Design (free)", "ai": "AI image (paid)"}
        self.style_var = ctk.StringVar(value=self.STYLE_LABELS.get(pcfg.get("ad_style", "design"), "Design (free)"))
        ctk.CTkSegmentedButton(left, values=list(self.STYLE_LABELS.values()), variable=self.style_var,
                               command=lambda _v: self._style_changed()).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=14, pady=3); r += 1
        self.my_photo_var = ctk.BooleanVar(value=pcfg.get("ai_use_my_photo", True))
        self.my_photo_chk = ctk.CTkCheckBox(left, text="Put my own product photo into the AI scene (when I have one)",
                                            variable=self.my_photo_var)
        self.my_photo_chk.grid(row=r, column=0, columnspan=2, sticky="w", padx=14, pady=3); r += 1
        self.style_hint = ctk.CTkLabel(left, text="", anchor="w", justify="left", text_color="gray60", wraplength=430)
        self.style_hint.grid(row=r, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 4)); r += 1
        self._style_changed()
        ctk.CTkLabel(left, text="Promo video style", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=10, pady=(12, 4)); r += 1
        self.VIDEO_LABELS = {"slideshow": "Slideshow (free)", "ai": "AI video (paid)"}
        vcfg = app.settings.get("video_ai", default={}) or {}
        self.video_style_var = ctk.StringVar(value=self.VIDEO_LABELS.get(vcfg.get("style"), "Slideshow (free)"))
        ctk.CTkSegmentedButton(left, values=list(self.VIDEO_LABELS.values()), variable=self.video_style_var).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=14, pady=3); r += 1
        ctk.CTkLabel(left, text="Used when 'Generate Promo Video' is ticked. AI video animates the product picture "
                                "and is charged per video; set it up in AI & Integrations > Video AI.",
                     anchor="w", justify="left", text_color="gray60", wraplength=430).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 4)); r += 1
        ctk.CTkButton(left, text="Save these toggles as default", fg_color="gray30",
                      command=self.save_defaults).grid(row=r, column=0, columnspan=2, sticky="w", padx=14, pady=6)
        r += 1

        run = ctk.CTkFrame(left, fg_color="transparent")
        run.grid(row=r, column=0, columnspan=2, sticky="we", padx=6, pady=(10, 4)); r += 1
        self.start_btn = ctk.CTkButton(run, text="▶  Start", height=40, fg_color="#1F8B4C", hover_color="#176B3A",
                                       command=self.start)
        self.start_btn.pack(side="left", padx=4, fill="x", expand=True)
        self.stop_btn = ctk.CTkButton(run, text="■  Stop", height=40, fg_color="#B03A2E", hover_color="#8E2F25",
                                      command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=4, fill="x", expand=True)
        self.progress = ctk.CTkProgressBar(left)
        self.progress.grid(row=r, column=0, columnspan=2, sticky="we", padx=10, pady=6); r += 1
        self.progress.set(0)
        self.status_lbl = ctk.CTkLabel(left, text="Ready.", anchor="w")
        self.status_lbl.grid(row=r, column=0, columnspan=2, sticky="we", padx=10, pady=(0, 8))

        # ---- preview
        head = ctk.CTkFrame(right, fg_color="transparent")
        head.grid(row=0, column=0, sticky="we", padx=6, pady=(8, 4))
        ctk.CTkLabel(head, text="Latest result", font=ctk.CTkFont(size=15, weight="bold")).pack(side="left", padx=4)
        self.view_var = ctk.StringVar(value="Ad image")
        self.view_switch = ctk.CTkSegmentedButton(head, values=["Ad image", "Spec card", "Product photo"],
                                                  variable=self.view_var, command=lambda _v: self._show_image())
        self.view_switch.pack(side="right", padx=4)
        self.preview_lbl = ctk.CTkLabel(right, text="The ad preview will appear here.", height=360)
        self.preview_lbl.grid(row=1, column=0, sticky="nsew", padx=10, pady=4)
        self.preview_text = ctk.CTkTextbox(right, height=200, wrap="word")
        self.preview_text.grid(row=2, column=0, sticky="nsew", padx=10, pady=4)
        pbtn = ctk.CTkFrame(right, fg_color="transparent")
        pbtn.grid(row=3, column=0, sticky="we", padx=6, pady=6)
        self.open_dir_btn = ctk.CTkButton(pbtn, text="Open product folder", state="disabled",
                                          command=lambda: open_path(self._last_dir))
        self.open_dir_btn.pack(side="left", padx=4)
        self.open_page_btn = ctk.CTkButton(pbtn, text="Open product page", state="disabled",
                                           command=lambda: open_path(self._last_page))
        self.open_page_btn.pack(side="left", padx=4)
        ctk.CTkButton(pbtn, text="Copy Facebook caption", command=self.copy_caption).pack(side="left", padx=4)
        self._last_dir = ""
        self._last_page = ""
        self._last_job = None
        self._last_caption = ""
        self._preview_image = None

    # ---------------------------------------------------------- list
    def _refresh_list(self):
        self.list_box.configure(state="normal")
        self.list_box.delete("1.0", "end")
        for i, it in enumerate(self.items, 1):
            extra = f"  —  {it.notes}" if it.notes else ""
            self.list_box.insert("end", f"{i}. {it.name}{extra}\n")
        self.list_box.configure(state="disabled")
        self.status_lbl.configure(text=f"{len(self.items)} product(s) in the list.")

    def add_single(self):
        name = self.name_var.get().strip()
        if not name:
            return
        self.items = dedupe(self.items + [ProductInput(name=name, notes=self.notes_var.get().strip(),
                                                       price=self.price_var.get().strip(),
                                                       moq=self.moq_var.get().strip())])
        for v in (self.name_var, self.notes_var, self.price_var, self.moq_var):
            v.set("")
        self._refresh_list()

    def bulk_upload(self):
        path = filedialog.askopenfilename(title="Choose a product list",
                                          filetypes=[("Product lists", "*.txt *.csv"), ("All files", "*.*")])
        if not path:
            return
        try:
            loaded = load_file(path)
        except Exception as exc:
            messagebox.showerror("Could not read file", str(exc))
            return
        self.items = dedupe(self.items + loaded)
        self._refresh_list()
        self.app.log(f"Loaded {len(loaded)} product(s) from {Path(path).name}")

    def clear_items(self):
        self.items = []
        self._refresh_list()

    def video_style(self) -> str:
        return "ai" if self.video_style_var.get() == self.VIDEO_LABELS["ai"] else "slideshow"

    def ad_style(self) -> str:
        return "ai" if self.style_var.get() == self.STYLE_LABELS["ai"] else "design"

    def _style_changed(self):
        ai = self.ad_style() == "ai"
        # this box only matters for AI images: hide it in Design (free) instead of showing it greyed out
        if ai:
            self.my_photo_chk.grid()
        else:
            self.my_photo_chk.grid_remove()
        if ai:
            text = ("An AI image model makes a full advert photo (podium, props, lighting) and the app adds your "
                    "headline, selling points and order button. Costs money per image; set the model and key in "
                    "AI & Integrations > Product photo AI.")
        else:
            text = ("Free, no AI image cost. Real photos only: your own product photo (photos folder), a free "
                    "stock photo, or for flavours / essences / oils a photo of the fruit or flower. With no photo, "
                    "a clean colour-and-words design. Headline, 3 selling points and an order button.")
        self.style_hint.configure(text=text)

    def options(self) -> JobOptions:
        opts = JobOptions(**{k: bool(v.get()) for k, v in self.opt_vars.items()})
        opts.ad_style = self.ad_style()
        opts.video_style = self.video_style()
        opts.ai_use_my_photo = bool(self.my_photo_var.get())
        return opts

    def save_defaults(self):
        for k, v in self.opt_vars.items():
            self.app.settings.set("defaults", k, bool(v.get()))
        self.app.settings.set("product_photo", "ad_style", self.ad_style())
        self.app.settings.set("video_ai", "style", self.video_style())
        self.app.settings.set("product_photo", "ai_use_my_photo", bool(self.my_photo_var.get()))
        self.app.settings.save()
        self.status_lbl.configure(text="Default toggles saved.")

    # ----------------------------------------------------------- run
    def start(self):
        if self.name_var.get().strip():
            self.add_single()
        if not self.items:
            messagebox.showinfo("Nothing to do", "Add a product name or upload a .txt/.csv list first.")
            return
        opts = self.options()
        problem = self.app.check_ready(opts)
        if problem:
            messagebox.showwarning("Setup needed", problem)
            return
        if (opts.upload_website or opts.post_facebook) and self.app.settings.get("app", "confirm_before_publishing",
                                                                                 default=True):
            targets = []
            if opts.upload_website:
                targets.append("upload to your website")
            if opts.post_facebook:
                targets.append("post publicly on your Facebook Page")
            if not messagebox.askyesno("Confirm publishing",
                                       f"This batch will {' and '.join(targets)} for {len(self.items)} product(s).\n\n"
                                       "Products already published before are skipped.\nContinue?"):
                return
        self.app.start_batch(list(self.items), opts)
        self.items = []
        self._refresh_list()

    def stop(self):
        self.app.stop_batch()
        self.status_lbl.configure(text="Stopping after the current step…")

    def set_running(self, running: bool):
        self.start_btn.configure(state="disabled" if running else "normal")
        self.stop_btn.configure(state="normal" if running else "disabled")
        if not running:
            self.progress.stop()

    def set_progress(self, done: int, total: int):
        self.progress.set(done / max(1, total))
        self.status_lbl.configure(text=f"Processed {done} of {total}")

    # ------------------------------------------------------- preview
    def show_job(self, job: JobResult):
        if job.status == "running" and job.step:
            self.status_lbl.configure(text=f"{job.name}: {job.step}…")
        self._last_job = job
        self._show_image()
        if job.product_page and Path(job.product_page).exists():
            self._last_page = job.product_page
            self.open_page_btn.configure(state="normal")
        if job.product and job.status in ("done", "partial"):
            p = job.product
            self._last_caption = p.facebook_short_caption
            chem = f"Formula: {pretty_formula(p.chemical_formula)}   CAS: {p.cas_number}"
            if p.molecular_weight:
                chem += f"   MW: {p.molecular_weight}"
            if p.iupac_name:
                chem += f"\nIUPAC: {p.iupac_name}"
            if p.data_source:
                chem += f"\n(checked against {p.data_source})"
            text = (f"{p.product_name}  [{p.category}]\n{chem}\n"
                    f"Grades: {', '.join(p.grades_available)}\nPackaging: {', '.join(p.standard_packaging)}\n\n"
                    f"── Facebook caption ──\n{p.facebook_short_caption}\n\n"
                    f"── Website description ──\n{p.website_full_description}")
            self.preview_text.delete("1.0", "end")
            self.preview_text.insert("1.0", text)
        if job.output_dir:
            self._last_dir = job.output_dir
            self.open_dir_btn.configure(state="normal")

    def _show_image(self):
        job = self._last_job
        if job is None:
            return
        path = {"Ad image": job.ad_image, "Spec card": job.spec_card,
                "Product photo": job.source_image}.get(self.view_var.get(), "") or job.ad_image
        if not path or not Path(path).exists():
            return
        try:
            img = Image.open(path)
            img.thumbnail((420, 420))
            self._preview_image = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
            self.preview_lbl.configure(image=self._preview_image, text="")
        except Exception:
            pass

    def copy_caption(self):
        if self._last_caption:
            self.app.clipboard_clear()
            self.app.clipboard_append(self._last_caption)
            self.status_lbl.configure(text="Facebook caption copied.")
