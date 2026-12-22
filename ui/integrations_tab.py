"""AI & Integrations tab: BYOK AI provider, image search, video, website and Facebook settings."""
from __future__ import annotations

import json
import threading
from tkinter import messagebox

import customtkinter as ctk

from core.llm_client import PROVIDERS, LLMClient, LLMConfig
from core.product_photos import PhotoGenerator
from core.publishers import FacebookPublisher

from .widgets import entry_row, file_row, option_row, section_label, textbox_row

VOICES = ["en-US-AriaNeural", "en-US-GuyNeural", "en-GB-RyanNeural", "en-IN-NeerjaNeural",
          "en-IN-PrabhatNeural", "bn-BD-NabanitaNeural", "bn-BD-PradeepNeural", "bn-IN-TanishaaNeural"]


class IntegrationsTab:
    def __init__(self, app, parent: ctk.CTkFrame):
        self.app = app
        s = app.settings.data
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)
        f = ctk.CTkScrollableFrame(parent)
        f.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        f.grid_columnconfigure(1, weight=1)
        self.frame = f
        V = ctk.StringVar
        r = 0

        # ------------------------------------------------------------ AI
        section_label(f, "AI provider (bring your own key)", r, pady=(6, 6)); r += 1
        ai = s["ai"]
        label_to_key = {v["label"]: k for k, v in PROVIDERS.items()}
        self.provider_labels = label_to_key
        self.provider_var = V(value=PROVIDERS.get(ai.get("provider", "groq"), PROVIDERS["groq"])["label"])
        option_row(f, r, "Provider", self.provider_var, list(label_to_key), command=self._provider_changed); r += 1
        self.base_url_var = V(value=ai.get("base_url", ""))
        entry_row(f, r, "Base URL", self.base_url_var); r += 1
        self.api_key_var = V(value=ai.get("api_key", ""))
        entry_row(f, r, "API key", self.api_key_var, show="•",
                  placeholder="or set env var B2B_AI_API_KEY"); r += 1
        ctk.CTkLabel(f, text="Model", anchor="w").grid(row=r, column=0, sticky="w", padx=12, pady=4)
        mrow = ctk.CTkFrame(f, fg_color="transparent")
        mrow.grid(row=r, column=1, columnspan=2, sticky="we", padx=12, pady=4)
        self.model_var = V(value=ai.get("model", ""))
        self.model_box = ctk.CTkComboBox(mrow, variable=self.model_var, values=[ai.get("model", "")] if ai.get("model") else [],
                                         width=360)
        self.model_box.pack(side="left")
        ctk.CTkButton(mrow, text="⟳ Fetch models", width=120, command=self.fetch_models).pack(side="left", padx=8)
        ctk.CTkButton(mrow, text="Test", width=70, fg_color="gray30", command=self.test_ai).pack(side="left")
        r += 1
        ctk.CTkLabel(f, text="Temperature", anchor="w").grid(row=r, column=0, sticky="w", padx=12, pady=4)
        self.temp_var = ctk.DoubleVar(value=float(ai.get("temperature", 0.4)))
        trow = ctk.CTkFrame(f, fg_color="transparent")
        trow.grid(row=r, column=1, sticky="w", padx=12)
        ctk.CTkSlider(trow, from_=0, to=1, number_of_steps=20, variable=self.temp_var, width=240).pack(side="left")
        self.temp_lbl = ctk.CTkLabel(trow, text=f"{self.temp_var.get():.2f}")
        self.temp_lbl.pack(side="left", padx=8)
        self.temp_var.trace_add("write", lambda *_: self.temp_lbl.configure(text=f"{self.temp_var.get():.2f}"))
        r += 1
        self.json_mode_var = ctk.BooleanVar(value=ai.get("use_json_mode", True))
        ctk.CTkCheckBox(f, text="Ask the model for strict JSON (turn off if your provider rejects it)",
                        variable=self.json_mode_var).grid(row=r, column=1, sticky="w", padx=12, pady=4); r += 1
        self.context_box = textbox_row(f, r, "Business context", ai.get("business_context", ""), height=70); r += 1

        # ------------------------------------------------ product photos
        section_label(f, "Product photos", r); r += 1
        ph = s.get("product_photo", {})
        self.photos_folder_var = V(value=ph.get("photos_folder", ""))
        file_row(f, r, "Your product photos folder", self.photos_folder_var, None, folder=True); r += 1
        ctk.CTkLabel(f, text=("Name each photo after the product, e.g. citric-acid-anhydrous.jpg. A real photo of your "
                              "own bag or drum gives the best ad. The app looks here first."),
                     wraplength=620, justify="left", text_color="gray70").grid(row=r, column=1, columnspan=2,
                                                                               sticky="w", padx=12); r += 1
        order = ph.get("order", ["folder", "stock", "ai", "web"])
        self.photo_order_var = V(value=" → ".join(order))
        option_row(f, r, "Where to look, in order", self.photo_order_var,
                   ["folder → stock → ai → web", "folder → stock → web", "folder → stock", "folder → stock → ai",
                    "folder → ai → web", "folder → web", "folder"]); r += 1
        ctk.CTkLabel(f, text=("stock = free copyright-free photo libraries (below). web = any photo on the internet: "
                              "may be copyrighted or show another seller's bag."),
                     wraplength=620, justify="left", text_color="gray60").grid(row=r, column=1, columnspan=2,
                                                                               sticky="w", padx=12); r += 1

        section_label(f, "Free stock photos (copyright-free, free for commercial use)", r); r += 1
        sp = s.get("stock_photos", {})
        self.stock_on_var = ctk.BooleanVar(value=sp.get("enabled", True))
        ctk.CTkCheckBox(f, text="Look for a free photo in Pexels, Pixabay and Openverse",
                        variable=self.stock_on_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.pexels_key_var = V(value=sp.get("pexels_api_key", ""))
        entry_row(f, r, "Pexels API key (free)", self.pexels_key_var, show="•",
                  placeholder="pexels.com/api  or env var B2B_PEXELS_API_KEY"); r += 1
        self.pixabay_key_var = V(value=sp.get("pixabay_api_key", ""))
        entry_row(f, r, "Pixabay API key (free)", self.pixabay_key_var, show="•",
                  placeholder="pixabay.com/api/docs  or env var B2B_PIXABAY_API_KEY"); r += 1
        self.openverse_var = ctk.BooleanVar(value=sp.get("openverse_enabled", True))
        ctk.CTkCheckBox(f, text="Openverse (no key needed; only CC0 / public domain photos)",
                        variable=self.openverse_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.stock_generic_var = ctk.BooleanVar(value=sp.get("allow_generic", True))
        ctk.CTkCheckBox(f, text="If no photo of the exact product is found, use a look-alike (e.g. white powder in a bowl)",
                        variable=self.stock_generic_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        ctk.CTkLabel(f, text=("Pexels and Pixabay photos are free for commercial use with no credit needed. The "
                              "photographer and licence are saved in photo_credit.json next to each ad."),
                     wraplength=620, justify="left", text_color="gray60").grid(row=r, column=1, columnspan=2,
                                                                               sticky="w", padx=12); r += 1
        ctk.CTkButton(f, text="Test photo libraries", width=160, fg_color="gray30", command=self.test_stock).grid(
            row=r, column=1, sticky="w", padx=12, pady=4); r += 1

        section_label(f, "AI quality check (vision QA manager)", r); r += 1
        qa = s.get("vision_qa", {})
        self.qa_on_var = ctk.BooleanVar(value=qa.get("enabled", False))
        ctk.CTkCheckBox(f, text="Let a vision AI check every photo before it is used, and the finished ad",
                        variable=self.qa_on_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.qa_photos_var = ctk.BooleanVar(value=qa.get("check_photos", True))
        ctk.CTkCheckBox(f, text="Check found / AI photos (a wrong photo is skipped and the next one is tried)",
                        variable=self.qa_photos_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.qa_ads_var = ctk.BooleanVar(value=qa.get("check_ads", True))
        ctk.CTkCheckBox(f, text="Check the finished ad (name spelling, picture fits, nothing broken)",
                        variable=self.qa_ads_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self._ask_labels = {"ai": "Ask me before it rejects an AI picture or the finished ad",
                            "all": "Ask me every time (also found stock / source photos)",
                            "off": "Never ask: the AI decides alone"}
        self.qa_ask_var = V(value=self._ask_labels.get(qa.get("ask_me", "ai"), self._ask_labels["ai"]))
        option_row(f, r, "Before rejecting", self.qa_ask_var, list(self._ask_labels.values())); r += 1
        self.qa_base_var = V(value=qa.get("base_url", ""))
        entry_row(f, r, "Vision base URL", self.qa_base_var,
                  placeholder="empty = same as the main AI above"); r += 1
        self.qa_key_var = V(value=qa.get("api_key", ""))
        entry_row(f, r, "Vision API key", self.qa_key_var, show="•",
                  placeholder="empty = same key as the main AI"); r += 1
        self.qa_model_var = V(value=qa.get("model", ""))
        entry_row(f, r, "Vision model", self.qa_model_var,
                  placeholder="must see images, e.g. gpt-4o-mini, gemini-3.5-flash, seed-2-0-lite-260428"); r += 1
        ctk.CTkLabel(f, text=("The model must accept images. If it can't, the check turns itself off for that run "
                              "and photos are used as before. Each check is one small AI call. Why a photo was "
                              "refused is saved in qa_report.json next to the ad."),
                     wraplength=620, justify="left", text_color="gray60").grid(row=r, column=1, columnspan=2,
                                                                               sticky="w", padx=12); r += 1
        ctk.CTkButton(f, text="Test vision model", width=160, fg_color="gray30", command=self.test_qa).grid(
            row=r, column=1, sticky="w", padx=12, pady=4); r += 1

        section_label(f, "Product photo AI (optional, paid per image)", r); r += 1
        ctk.CTkLabel(f, text="These settings are also used when you pick 'AI image' for the ad on the Generator screen.",
                     anchor="w", text_color="gray60").grid(row=r, column=1, sticky="w", padx=12, pady=(0, 3)); r += 1
        self.photo_base_var = V(value=ph.get("ai_base_url", "https://api.openai.com/v1"))
        entry_row(f, r, "Image API base URL", self.photo_base_var); r += 1
        self.photo_key_var = V(value=ph.get("ai_api_key", ""))
        entry_row(f, r, "Image API key", self.photo_key_var, show="•",
                  placeholder="or env var B2B_PHOTO_AI_API_KEY"); r += 1
        self.photo_model_var = V(value=ph.get("ai_model", ""))
        entry_row(f, r, "Image model", self.photo_model_var, placeholder="e.g. gpt-image-1"); r += 1
        self.photo_size_var = V(value=ph.get("ai_size", "1024x1024"))
        option_row(f, r, "Image size", self.photo_size_var,
                   ["1024x1024", "1024x1536", "1536x1024", "2048x2048"]); r += 1
        self.photo_save_var = ctk.BooleanVar(value=ph.get("save_generated_to_folder", True))
        ctk.CTkCheckBox(f, text="Save AI photos into the photos folder so each product is paid for once",
                        variable=self.photo_save_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        ctk.CTkButton(f, text="Test image API", width=140, fg_color="gray30", command=self.test_photo_ai).grid(
            row=r, column=1, sticky="w", padx=12, pady=4); r += 1

        section_label(f, "Chemical data", r); r += 1
        cd = s.get("chem_data", {})
        self.chem_var = ctk.BooleanVar(value=cd.get("enabled", True))
        ctk.CTkCheckBox(f, text=("Check formula, CAS and IUPAC name against PubChem (free) and draw the bond "
                                 "structure"), variable=self.chem_var).grid(row=r, column=1, sticky="w", padx=12,
                                                                           pady=3); r += 1
        ts = s.get("text_specs", {})
        self.ts_web_var = ctk.BooleanVar(value=ts.get("in_website_description", True))
        ctk.CTkCheckBox(f, text="Write formula, CAS, IUPAC name and bond details into the website description text",
                        variable=self.ts_web_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.ts_fb_var = ctk.BooleanVar(value=ts.get("in_facebook_caption", True))
        ctk.CTkCheckBox(f, text="Add a short spec and bond list to the Facebook caption",
                        variable=self.ts_fb_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        sc = s.get("spec_card", {})
        self.spec_size_var = V(value=sc.get("size", "1600x1000"))
        option_row(f, r, "Spec card size", self.spec_size_var, ["1600x1000", "1080x1350", "1080x1080"]); r += 1

        # -------------------------------------------------- image search
        section_label(f, "Product image search (web)", r); r += 1
        im = s["image_search"]
        self.img_enabled = ctk.BooleanVar(value=im.get("enabled", True))
        self.rembg_var = ctk.BooleanVar(value=im.get("remove_background", True))
        ctk.CTkCheckBox(f, text="Search the web for a product photo (DuckDuckGo, safe search)",
                        variable=self.img_enabled).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        ctk.CTkCheckBox(f, text="Remove background with rembg (AI cut-out)",
                        variable=self.rembg_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.query_suffix_var = V(value=im.get("query_suffix", ""))
        entry_row(f, r, "Extra search words", self.query_suffix_var); r += 1
        self.min_res_var = V(value=str(im.get("min_width", 400)))
        entry_row(f, r, "Minimum image size (px)", self.min_res_var, width=120); r += 1

        # --------------------------------------------------------- video AI
        section_label(f, "Video AI (optional, paid per video)", r); r += 1
        va = s.get("video_ai", {})
        self.va_model_var = V(value=va.get("ai_model", ""))
        entry_row(f, r, "Video model", self.va_model_var,
                  placeholder="e.g. seedance-1-0-pro-250528 (turn it on in your BytePlus console)"); r += 1
        self.va_base_var = V(value=va.get("ai_base_url", ""))
        entry_row(f, r, "Video base URL", self.va_base_var,
                  placeholder="empty = same as Product photo AI"); r += 1
        self.va_key_var = V(value=va.get("ai_api_key", ""))
        entry_row(f, r, "Video API key", self.va_key_var, show="•",
                  placeholder="empty = same key as Product photo AI"); r += 1
        self.va_seconds_var = V(value=str(va.get("duration", 5)))
        option_row(f, r, "AI clip length (s)", self.va_seconds_var, ["5", "10"]); r += 1
        self.va_res_var = V(value=va.get("resolution", "720p"))
        option_row(f, r, "AI clip quality", self.va_res_var, ["480p", "720p", "1080p"]); r += 1
        ctk.CTkLabel(f, text=("Works with BytePlus ModelArk (Seedance). Choose 'AI video (paid)' in the Generator "
                              "tab to use it. Longer and sharper clips cost more."),
                     wraplength=620, justify="left", text_color="gray60").grid(row=r, column=1, columnspan=2,
                                                                               sticky="w", padx=12); r += 1

        # --------------------------------------------------------- video
        section_label(f, "Promo video", r); r += 1
        vd = s["video"]
        self.voice_var = V(value=vd.get("tts_voice", VOICES[0]))
        ctk.CTkLabel(f, text="Voice (edge-tts)", anchor="w").grid(row=r, column=0, sticky="w", padx=12, pady=4)
        ctk.CTkComboBox(f, variable=self.voice_var, values=VOICES, width=260).grid(row=r, column=1, sticky="w",
                                                                                  padx=12, pady=4); r += 1
        self.tts_var = ctk.BooleanVar(value=vd.get("tts_enabled", True))
        ctk.CTkCheckBox(f, text="Add voice-over", variable=self.tts_var).grid(row=r, column=1, sticky="w",
                                                                              padx=12, pady=3); r += 1
        self.music_var = V(value=vd.get("background_music_path", ""))
        file_row(f, r, "Background music (mp3/m4a)", self.music_var, [("Audio", "*.mp3 *.m4a *.wav *.aac")]); r += 1
        self.ambient_var = ctk.BooleanVar(value=vd.get("generate_ambient_music", True))
        ctk.CTkCheckBox(f, text="If no music file: generate a soft background pad",
                        variable=self.ambient_var).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.duration_var = V(value=str(vd.get("duration_seconds", 12)))
        entry_row(f, r, "Length (10-15 s)", self.duration_var, width=80); r += 1
        self.ffmpeg_var = V(value=vd.get("ffmpeg_path", "ffmpeg"))
        entry_row(f, r, "ffmpeg path", self.ffmpeg_var); r += 1

        # ------------------------------------------------------- website
        section_label(f, "Website uploader", r); r += 1
        web = s["website"]
        rest = web.get("rest", {})
        pw = web.get("playwright", {})
        self.web_mode = V(value=web.get("mode", "rest"))
        option_row(f, r, "Mode", self.web_mode, ["rest", "playwright", "rest_then_playwright"]); r += 1
        self.web_endpoint = V(value=rest.get("endpoint_url", ""))
        entry_row(f, r, "REST endpoint URL", self.web_endpoint, placeholder="https://yoursite.com/api/products"); r += 1
        self.web_auth = V(value=rest.get("auth_type", "bearer"))
        option_row(f, r, "Auth type", self.web_auth, ["bearer", "api_key", "token", "none"]); r += 1
        self.web_token = V(value=rest.get("token", ""))
        entry_row(f, r, "Token / API key", self.web_token, show="•", placeholder="or env var B2B_WEBSITE_TOKEN"); r += 1
        self.web_send_as = V(value=rest.get("send_as", "json"))
        option_row(f, r, "Send as", self.web_send_as, ["json", "multipart"]); r += 1
        self.web_img_upload = V(value=rest.get("image_upload_url", ""))
        entry_row(f, r, "Image upload URL (optional)", self.web_img_upload); r += 1
        self.mapping_box = textbox_row(f, r, "Field mapping (JSON)",
                                       json.dumps(rest.get("field_mapping", {}), indent=2), height=170); r += 1
        ctk.CTkLabel(f, text="Placeholders: {product_name} {category} {chemical_formula} {cas_number} "
                             "{grades_available} {common_origins} {standard_packaging} {key_applications} "
                             "{website_full_description} {facebook_short_caption} {price} {moq} {image_url} {slug} "
                             "{description_html} {spec_card_url} {structure_image_url} {iupac_name} "
                             "{molecular_weight} {pubchem_url} {chemical_formula_pretty}",
                     wraplength=620, justify="left", text_color="gray70").grid(row=r, column=1, columnspan=2,
                                                                               sticky="w", padx=12); r += 1
        self.pw_login = V(value=pw.get("login_url", ""))
        entry_row(f, r, "Browser: login page URL", self.pw_login); r += 1
        self.pw_user = V(value=pw.get("username", ""))
        entry_row(f, r, "Browser: username/email", self.pw_user); r += 1
        self.pw_pass = V(value=pw.get("password", ""))
        entry_row(f, r, "Browser: password", self.pw_pass, show="•", placeholder="or env var B2B_WEBSITE_PASSWORD"); r += 1
        self.pw_new = V(value=pw.get("new_product_url", ""))
        entry_row(f, r, "Browser: new product page URL", self.pw_new); r += 1
        self.selectors_box = textbox_row(f, r, "Browser: field selectors (JSON)",
                                         json.dumps(pw.get("field_selectors", {}), indent=2), height=110); r += 1
        self.pw_img_sel = V(value=pw.get("image_input_selector", ""))
        entry_row(f, r, "Browser: image input selector", self.pw_img_sel); r += 1
        self.pw_submit = V(value=pw.get("submit_selector", ""))
        entry_row(f, r, "Browser: submit selector", self.pw_submit); r += 1
        self.pw_success = V(value=pw.get("success_selector", ""))
        entry_row(f, r, "Browser: success selector", self.pw_success); r += 1
        self.pw_headless = ctk.BooleanVar(value=pw.get("headless", True))
        ctk.CTkCheckBox(f, text="Run the browser hidden (headless)", variable=self.pw_headless).grid(
            row=r, column=1, sticky="w", padx=12, pady=3); r += 1

        # ------------------------------------------------------ Facebook
        section_label(f, "Facebook Page", r); r += 1
        fb = s["facebook"]
        self.fb_mode = V(value=fb.get("mode", "graph_api"))
        option_row(f, r, "Mode", self.fb_mode, ["graph_api", "playwright", "graph_then_playwright"]); r += 1
        self.fb_page_id = V(value=fb.get("page_id", ""))
        entry_row(f, r, "Page ID", self.fb_page_id); r += 1
        self.fb_token = V(value=fb.get("page_access_token", ""))
        entry_row(f, r, "Page access token", self.fb_token, show="•", placeholder="or env var B2B_FB_PAGE_TOKEN"); r += 1
        self.fb_version = V(value=fb.get("api_version", "v21.0"))
        entry_row(f, r, "Graph API version", self.fb_version, width=100); r += 1
        self.fb_video = ctk.BooleanVar(value=fb.get("prefer_video", True))
        ctk.CTkCheckBox(f, text="Post the video when one was made (otherwise the ad image)",
                        variable=self.fb_video).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.fb_draft = ctk.BooleanVar(value=fb.get("publish_as_draft", False))
        ctk.CTkCheckBox(f, text="Upload as unpublished (review in Meta Business Suite before it goes live)",
                        variable=self.fb_draft).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.fb_spec = ctk.BooleanVar(value=fb.get("include_spec_card", False))
        ctk.CTkCheckBox(f, text="Add the chemical spec card as a second photo in the post",
                        variable=self.fb_spec).grid(row=r, column=1, sticky="w", padx=12, pady=3); r += 1
        self.fb_page_url = V(value=fb.get("playwright", {}).get("page_url", ""))
        entry_row(f, r, "Browser: Page URL", self.fb_page_url, placeholder="https://www.facebook.com/YourPage"); r += 1
        ctk.CTkButton(f, text="Open Facebook login window (browser mode)", fg_color="gray30",
                      command=self.fb_login).grid(row=r, column=1, sticky="w", padx=12, pady=6); r += 1

        ctk.CTkButton(f, text="💾 Save all settings", height=38, command=self.save).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=12, pady=18)

    # ----------------------------------------------------------------- AI
    def _provider_key(self) -> str:
        return self.provider_labels.get(self.provider_var.get(), "custom")

    def _provider_changed(self, _label=None):
        key = self._provider_key()
        if key != "custom":
            self.base_url_var.set(PROVIDERS[key]["base_url"])
        self.model_var.set(PROVIDERS[key].get("default_model", ""))
        self.model_box.configure(values=[])

    def _llm(self) -> LLMClient:
        cfg = LLMConfig.from_settings({**self.app.settings.section("ai"), **self.collect_ai()})
        env_key = self.app.settings.get("ai", "api_key")  # includes env override
        if not cfg.api_key and env_key:
            cfg.api_key = env_key
        return LLMClient(cfg)

    def fetch_models(self):
        self.app.log("Fetching models…")

        def work():
            try:
                models = self._llm().list_models()
                self.app.after(0, lambda: self._set_models(models))
            except Exception as exc:
                msg = str(exc)
                self.app.after(0, lambda: messagebox.showerror("Could not fetch models", msg))

        threading.Thread(target=work, daemon=True).start()

    def _set_models(self, models: list[str]):
        self.model_box.configure(values=models)
        if models and self.model_var.get() not in models:
            self.model_var.set(models[0])
        self.app.log(f"{len(models)} models available.")

    def test_ai(self):
        def work():
            try:
                msg = self._llm().test_connection()
                self.app.after(0, lambda: messagebox.showinfo("AI provider", msg))
            except Exception as exc:
                err = str(exc)
                self.app.after(0, lambda: messagebox.showerror("AI provider", err))

        threading.Thread(target=work, daemon=True).start()

    def test_photo_ai(self):
        cfg = {"ai_generate": True, "ai_base_url": self.photo_base_var.get().strip(),
               "ai_api_key": self.photo_key_var.get().strip() or self.app.settings.get("product_photo", "ai_api_key"),
               "ai_model": self.photo_model_var.get().strip()}

        def work():
            try:
                msg = PhotoGenerator(cfg).test()
                self.app.after(0, lambda: messagebox.showinfo("Product photo AI", msg))
            except Exception as exc:
                err = str(exc)
                self.app.after(0, lambda: messagebox.showerror("Product photo AI", err))

        threading.Thread(target=work, daemon=True).start()

    def collect_stock(self) -> dict:
        return {"enabled": bool(self.stock_on_var.get()), "pexels_api_key": self.pexels_key_var.get().strip(),
                "pixabay_api_key": self.pixabay_key_var.get().strip(),
                "openverse_enabled": bool(self.openverse_var.get()), "allow_generic": bool(self.stock_generic_var.get())}

    def collect_qa(self) -> dict:
        return {"enabled": bool(self.qa_on_var.get()), "check_photos": bool(self.qa_photos_var.get()),
                "check_ads": bool(self.qa_ads_var.get()), "base_url": self.qa_base_var.get().strip(),
                "api_key": self.qa_key_var.get().strip(), "model": self.qa_model_var.get().strip(),
                "ask_me": next((k for k, v in self._ask_labels.items() if v == self.qa_ask_var.get()), "ai")}

    def test_qa(self):
        from core.vision_qa import VisionQA
        cfg = {**self.app.settings.section("vision_qa"), **self.collect_qa()}
        ai = {**self.app.settings.section("ai"), **{k: v for k, v in self.collect_ai().items() if v != ""}}

        def work():
            msg = VisionQA(cfg, ai).test()
            self.app.after(0, lambda: messagebox.showinfo("AI quality check", msg))

        threading.Thread(target=work, daemon=True).start()

    def test_stock(self):
        from core.stock_photos import StockPhotoSearcher
        cfg = {**self.app.settings.section("stock_photos"), **{k: v for k, v in self.collect_stock().items() if v != ""}}

        def work():
            try:
                msg = StockPhotoSearcher(cfg).test()
                self.app.after(0, lambda: messagebox.showinfo("Free stock photos", msg))
            except Exception as exc:
                err = str(exc)
                self.app.after(0, lambda: messagebox.showerror("Free stock photos", err))

        threading.Thread(target=work, daemon=True).start()

    def fb_login(self):
        self.save(quiet=True)
        pub = FacebookPublisher(self.app.settings.section("facebook"))
        self.app.log("Opening a browser window. Log in to Facebook there, then close the window.")
        threading.Thread(target=lambda: self._safe(pub.open_login_window), daemon=True).start()

    def _safe(self, fn):
        try:
            fn()
        except Exception as exc:
            msg = str(exc)
            self.app.after(0, lambda: messagebox.showerror("Browser", msg))

    # ---------------------------------------------------------------- save
    def collect_ai(self) -> dict:
        return {"provider": self._provider_key(), "base_url": self.base_url_var.get().strip(),
                "api_key": self.api_key_var.get().strip(), "model": self.model_var.get().strip(),
                "temperature": round(float(self.temp_var.get()), 2), "use_json_mode": bool(self.json_mode_var.get()),
                "business_context": self.context_box.get("1.0", "end").strip()}

    def save(self, quiet: bool = False):
        try:
            mapping = json.loads(self.mapping_box.get("1.0", "end") or "{}")
            selectors = json.loads(self.selectors_box.get("1.0", "end") or "{}")
            if not isinstance(mapping, dict) or not isinstance(selectors, dict):
                raise ValueError("must be a JSON object")
        except Exception as exc:
            messagebox.showerror("Invalid JSON", f"Field mapping / selectors: {exc}")
            return
        try:
            duration = max(10, min(15, int(float(self.duration_var.get()))))
            min_res = max(100, int(self.min_res_var.get()))
        except ValueError:
            messagebox.showerror("Invalid number", "Video length and image size must be numbers.")
            return
        st = self.app.settings
        for k, v in self.collect_ai().items():
            st.set("ai", k, v)
        st.set("product_photo", "photos_folder", self.photos_folder_var.get().strip())
        st.set("product_photo", "order", [x.strip() for x in self.photo_order_var.get().split("→") if x.strip()])
        for k, v in self.collect_stock().items():
            st.set("stock_photos", k, v)
        for k, v in self.collect_qa().items():
            st.set("vision_qa", k, v)
        st.set("product_photo", "ai_generate", False)   # only the 'AI image (paid)' ad style pays for AI images
        st.set("product_photo", "ai_base_url", self.photo_base_var.get().strip())
        st.set("product_photo", "ai_api_key", self.photo_key_var.get().strip())
        st.set("product_photo", "ai_model", self.photo_model_var.get().strip())
        st.set("product_photo", "ai_size", self.photo_size_var.get())
        st.set("product_photo", "save_generated_to_folder", bool(self.photo_save_var.get()))
        st.set("chem_data", "enabled", bool(self.chem_var.get()))
        st.set("text_specs", "in_website_description", bool(self.ts_web_var.get()))
        st.set("text_specs", "in_facebook_caption", bool(self.ts_fb_var.get()))
        st.set("spec_card", "size", self.spec_size_var.get())
        st.set("image_search", "enabled", bool(self.img_enabled.get()))
        st.set("image_search", "remove_background", bool(self.rembg_var.get()))
        st.set("image_search", "query_suffix", self.query_suffix_var.get().strip())
        st.set("image_search", "min_width", min_res)
        st.set("image_search", "min_height", min_res)
        st.set("video_ai", "ai_model", self.va_model_var.get().strip())
        st.set("video_ai", "ai_base_url", self.va_base_var.get().strip())
        st.set("video_ai", "ai_api_key", self.va_key_var.get().strip())
        st.set("video_ai", "duration", int(self.va_seconds_var.get() or 5))
        st.set("video_ai", "resolution", self.va_res_var.get())
        st.set("video", "tts_voice", self.voice_var.get().strip())
        st.set("video", "tts_enabled", bool(self.tts_var.get()))
        st.set("video", "background_music_path", self.music_var.get().strip())
        st.set("video", "generate_ambient_music", bool(self.ambient_var.get()))
        st.set("video", "duration_seconds", duration)
        st.set("video", "ffmpeg_path", self.ffmpeg_var.get().strip() or "ffmpeg")
        st.set("website", "mode", self.web_mode.get())
        st.set("website", "rest", "endpoint_url", self.web_endpoint.get().strip())
        st.set("website", "rest", "auth_type", self.web_auth.get())
        st.set("website", "rest", "token", self.web_token.get().strip())
        st.set("website", "rest", "send_as", self.web_send_as.get())
        st.set("website", "rest", "image_upload_url", self.web_img_upload.get().strip())
        st.set("website", "rest", "field_mapping", mapping)
        st.set("website", "playwright", "login_url", self.pw_login.get().strip())
        st.set("website", "playwright", "username", self.pw_user.get().strip())
        st.set("website", "playwright", "password", self.pw_pass.get())
        st.set("website", "playwright", "new_product_url", self.pw_new.get().strip())
        st.set("website", "playwright", "field_selectors", selectors)
        st.set("website", "playwright", "image_input_selector", self.pw_img_sel.get().strip())
        st.set("website", "playwright", "submit_selector", self.pw_submit.get().strip())
        st.set("website", "playwright", "success_selector", self.pw_success.get().strip())
        st.set("website", "playwright", "headless", bool(self.pw_headless.get()))
        st.set("facebook", "mode", self.fb_mode.get())
        st.set("facebook", "page_id", self.fb_page_id.get().strip())
        st.set("facebook", "page_access_token", self.fb_token.get().strip())
        st.set("facebook", "api_version", self.fb_version.get().strip() or "v21.0")
        st.set("facebook", "prefer_video", bool(self.fb_video.get()))
        st.set("facebook", "include_spec_card", bool(self.fb_spec.get()))
        st.set("facebook", "publish_as_draft", bool(self.fb_draft.get()))
        st.set("facebook", "playwright", "page_url", self.fb_page_url.get().strip())
        st.save()
        if not quiet:
            self.app.log("Settings saved.")
            messagebox.showinfo("Saved", "Settings saved to config/settings.json")
