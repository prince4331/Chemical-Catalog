"""Brand & Templates tab: company identity, colours, logo, template and ad size, with live preview."""
from __future__ import annotations

import threading

import customtkinter as ctk

from core.commercial import STYLE_LABELS
from core.media_studio import AD_SIZES, AdComposer, load_templates
from core.models import ProductData

from .widgets import color_row, entry_row, file_row, option_row, section_label

SAMPLE = ProductData(
    product_name="Sodium Bicarbonate (Baking Soda)", category="Food Grade", chemical_formula="NaHCO3",
    cas_number="144-55-8", grades_available=["Food Grade", "Industrial"], common_origins=["China"],
    standard_packaging=["25kg Bag"], key_applications=["Bakery", "Beverages", "Detergents"],
    website_full_description="-", facebook_short_caption="-")


class BrandTab:
    FIELDS = [("company_name", "Company name"), ("tagline", "Tagline"), ("badge_text", "Badge text"),
              ("phone", "Phone"), ("whatsapp", "WhatsApp"), ("website", "Website"), ("address", "Address")]
    COLORS = [("primary_color", "Primary colour"), ("secondary_color", "Secondary colour"),
              ("accent_color", "Accent / badge colour"), ("text_color", "Title text colour")]

    def __init__(self, app, parent: ctk.CTkFrame):
        self.app = app
        brand = app.settings.data.get("brand", {})
        parent.grid_columnconfigure(0, weight=3, uniform="b")
        parent.grid_columnconfigure(1, weight=2, uniform="b")
        parent.grid_rowconfigure(0, weight=1)
        form = ctk.CTkScrollableFrame(parent)
        form.grid(row=0, column=0, sticky="nsew", padx=(8, 4), pady=8)
        form.grid_columnconfigure(1, weight=1)
        side = ctk.CTkFrame(parent)
        side.grid(row=0, column=1, sticky="nsew", padx=(4, 8), pady=8)
        side.grid_columnconfigure(0, weight=1)

        self.vars: dict[str, ctk.StringVar] = {}
        r = 0
        section_label(form, "Company", r); r += 1
        for key, label in self.FIELDS:
            self.vars[key] = ctk.StringVar(value=brand.get(key, ""))
            entry_row(form, r, label, self.vars[key]); r += 1
        self.vars["logo_path"] = ctk.StringVar(value=brand.get("logo_path", ""))
        file_row(form, r, "Logo (PNG with transparency)", self.vars["logo_path"],
                 [("Images", "*.png *.jpg *.jpeg *.webp")]); r += 1
        self.vars["font_path"] = ctk.StringVar(value=brand.get("font_path", ""))
        file_row(form, r, "Custom bold font (optional)", self.vars["font_path"], [("Fonts", "*.ttf *.otf")]); r += 1

        section_label(form, "Colours", r); r += 1
        for key, label in self.COLORS:
            self.vars[key] = ctk.StringVar(value=brand.get(key, "#000000"))
            color_row(form, r, label, self.vars[key]); r += 1

        section_label(form, "Ad template", r); r += 1
        self.templates = load_templates()
        self.tpl_names = {v.get("label", k): k for k, v in self.templates.items()}
        current_tpl = brand.get("template", "commercial")
        current_label = next((lbl for lbl, k in self.tpl_names.items() if k == current_tpl), list(self.tpl_names)[0])
        self.tpl_var = ctk.StringVar(value=current_label)
        option_row(form, r, "Template", self.tpl_var, list(self.tpl_names)); r += 1
        self.vars["ad_size"] = ctk.StringVar(value=brand.get("ad_size", "1080x1080"))
        option_row(form, r, "Ad size", self.vars["ad_size"], list(AD_SIZES)); r += 1
        self.layout_names = {v: k for k, v in STYLE_LABELS.items()}
        self.layout_var = ctk.StringVar(value=STYLE_LABELS.get(brand.get("ad_layout", "auto"), STYLE_LABELS["auto"]))
        option_row(form, r, "Commercial ad look", self.layout_var, list(self.layout_names)); r += 1
        self.vars["scene_image"] = ctk.StringVar(value=brand.get("scene_image", ""))
        file_row(form, r, "Studio background photo (optional)", self.vars["scene_image"],
                 [("Images", "*.png *.jpg *.jpeg *.webp")]); r += 1
        ctk.CTkLabel(form, text=("Commercial Ad: big product name, selling points and an order button, in the "
                                 "product's own colour (free, no AI needed). 'Auto' gives each product its own look "
                                 "(podium, light or colour panel); a free stock photo is shown beside a colour "
                                 "panel.\nProduct Photo: your "
                                 "real photo fills the ad.  Product Studio: product on a warehouse scene.\nFor an AI "
                                 "advert photo, pick 'AI image' on the Generator screen."),
                     anchor="w", justify="left", text_color="gray60", wraplength=520).grid(
            row=r, column=0, columnspan=3, sticky="w", padx=12, pady=(0, 6)); r += 1

        btns = ctk.CTkFrame(form, fg_color="transparent")
        btns.grid(row=r, column=0, columnspan=3, sticky="w", padx=8, pady=14)
        ctk.CTkButton(btns, text="💾 Save brand settings", command=self.save).pack(side="left", padx=4)
        ctk.CTkButton(btns, text="👁 Preview", fg_color="gray30", command=self.preview).pack(side="left", padx=4)

        ctk.CTkLabel(side, text="Template preview (sample product)",
                     font=ctk.CTkFont(size=15, weight="bold")).grid(row=0, column=0, sticky="w", padx=10, pady=8)
        self.preview_lbl = ctk.CTkLabel(side, text="Press Preview to render a sample ad.", height=420)
        self.preview_lbl.grid(row=1, column=0, sticky="nsew", padx=10, pady=6)
        self._img = None

    def collect(self) -> dict:
        data = {k: v.get().strip() for k, v in self.vars.items()}
        data["template"] = self.tpl_names.get(self.tpl_var.get(), "commercial")
        data["ad_layout"] = self.layout_names.get(self.layout_var.get(), "auto")
        return data

    def save(self):
        for k, v in self.collect().items():
            self.app.settings.set("brand", k, v)
        self.app.settings.save()
        self.app.log("Brand settings saved.")
        self.preview()

    def preview(self):
        brand = {**self.app.settings.section("brand"), **self.collect()}

        def work():
            try:
                img = AdComposer(brand).compose(SAMPLE, None, brand["template"], brand.get("ad_size", "1080x1080"))
                img.thumbnail((460, 460))
                self.app.after(0, lambda: self._show(img))
            except Exception as exc:
                self.app.after(0, lambda: self.app.log(f"Preview failed: {exc}"))

        threading.Thread(target=work, daemon=True).start()

    def _show(self, img):
        self._img = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
        self.preview_lbl.configure(image=self._img, text="")
