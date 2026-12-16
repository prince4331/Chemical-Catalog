# B2B Product & Chemical Catalog Auto-Factory

A desktop app for a wholesale chemical and raw-materials trader (Mitford, Dhaka) that turns a
product name into a complete catalog entry:

1. **Structured product data** from any OpenAI-compatible AI (Groq, Gemini, Mistral, OpenAI, local Ollama or a custom URL, using your own key).
2. **A product-first ad image**: your real product photo fills the ad (or a printed 25 kg bag mock-up on a studio scene), with your logo, badge, formula chips and phone/WhatsApp footer.
3. **Chemical specs written into the description text**: name, IUPAC name, formula with subscripts (C₆H₈O₇), CAS, molecular weight, E number, ChEBI/HMDB, and the structure and bonds (single/double bonds, functional groups, rings, H-bond donors/acceptors, ionic or covalent), checked against PubChem. The website also gets an interactive HTML version, and a spec card image is optional.
4. **An optional 10–15 s vertical promo video** (1080×1920) with animated text, an edge-tts voice-over and background music.
5. **An Excel catalog** with thumbnails, specs, price/MOQ columns and the captions.
6. **Optional publishing** to your website (REST API or browser automation) and your Facebook Page (Graph API or browser automation).

Everything runs on a background thread, so the window never freezes. Every network step is retried with backoff, and temporary downloads are cleaned up automatically.

---

## Project layout

```
b2b-catalog-factory/
├── main.py                 # start the GUI, or run headless with --cli
├── requirements.txt
├── config/
│   ├── settings.json         # your settings (created by the app on first save; git-ignored)
│   └── settings.default.json # defaults; missing keys are filled from here
├── core/
│   ├── llm_client.py       # BYOK AI engine, live /models fetch, JSON parsing, CAS check
│   ├── media_studio.py     # product photo sources, rembg cut-out, ad layouts (Pillow)
│   ├── product_photos.py   # your photos folder + optional AI product photo
│   ├── chem_data.py        # PubChem check, formula subscripts, RDKit bond structure
│   ├── spec_card.py        # spec card image + interactive product page HTML
│   ├── video_maker.py      # vertical promo video (Pillow frames + edge-tts + ffmpeg)
│   ├── excel_exporter.py   # formatted .xlsx with embedded thumbnails
│   ├── publishers.py       # website + Facebook publishers, publish history
│   ├── pipeline.py         # per-product pipeline and background batch runner
│   ├── input_loader.py     # .txt / .csv parsing
│   ├── models.py, config.py, utils.py
├── ui/                     # CustomTkinter dashboard (4 tabs)
├── assets/                 # logo/, fonts/, music/, templates/, samples/
├── tests/                  # pytest suite (no real AI/website/Facebook calls)
└── output/                 # results, created on first run
```

---

## Setup on Ubuntu (22.04 / 24.04)

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-tk ffmpeg
cd b2b-catalog-factory
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install --with-deps chromium   # only needed for browser-automation publishing
python main.py
```

## Setup on Windows 10/11

1. Install **Python 3.10–3.12** from python.org. Tick **"Add python.exe to PATH"** (tkinter is included).
2. Install **ffmpeg** (only for videos): `winget install Gyan.FFmpeg`, then open a new terminal. You can also download it from ffmpeg.org and set its full path in *AI & Integrations → ffmpeg path*.
3. In PowerShell:

```powershell
cd b2b-catalog-factory
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install chromium   # only for browser-automation publishing
python main.py
```

If PowerShell blocks the activate script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

**First run:** the first background removal downloads the rembg model (about 176 MB) into a `.rembg` folder in your home directory. After that it works offline.

---

## Using the app

### 1. AI & Integrations
* Pick a **Provider**. The base URL fills in automatically:

  | Provider | Base URL |
  |---|---|
  | Groq | `https://api.groq.com/openai/v1` |
  | Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` |
  | Mistral | `https://api.mistral.ai/v1` |
  | OpenAI | `https://api.openai.com/v1` |
  | Local Ollama | `http://localhost:11434/v1` (no key needed) |
  | Custom | any OpenAI-compatible URL |
* Paste your **API key**, press **⟳ Fetch models** (lists models live from the provider) and pick one. **Test** checks the connection.
* Press **Save all settings**.

### Product photos (the most important part of a good ad)
The ad is only as good as the product photo, so the app looks for one in this order (change it under *Where to look, in order*):

1. **Your photos folder** (AI & Integrations → *Your product photos folder*). Name each photo after the product, e.g. `citric-acid-anhydrous.jpg`, `Caustic Soda Flakes.png`. Spaces, dashes, underscores and capitals don't matter, and `citric-acid.jpg` also matches "Citric Acid Anhydrous". A real photo of **your own** bag or drum, ideally with a scoop or dish of the material in front, gives the best result. A CSV `image` column still wins over everything.
2. **Free stock photos** (copyright-free, free for commercial use). The app searches free photo libraries by the product's name and its other names (e.g. "Sodium Bicarbonate", then "Baking soda"):
   * **Openverse**: works with no key. Only CC0 and Public Domain photos are used.
   * **Pexels**: get a free API key at https://www.pexels.com/api/ and paste it under AI & Integrations → *Free stock photos*. Free for commercial use, no credit needed.
   * **Pixabay**: get a free API key at https://pixabay.com/api/docs/. Free for commercial use, no credit needed.

   A photo is used only when its description mentions the product (photos that mention a brand such as Coca-Cola are skipped). If no photo of the exact product is found, a look-alike such as "white powder in a bowl" is used (turn this off with the *look-alike* tick box). The photographer, licence and page link are saved in `photo_credit.json` next to the ad. A stock photo is shown whole, beside a colour panel with the words, so nothing covers it. **Test photo libraries** checks your keys.
3. **AI product photo** (optional, **off by default, costs money per image**). Any OpenAI-compatible image API (e.g. `gpt-image-1`). The prompt asks for a realistic plain white unbranded bag or drum in a warehouse with a glass dish and scoop, and **no text, logos or certification marks**, so the app never invents a brand or a certificate you don't hold. With *Save AI photos into the photos folder* on, each product is paid for once and reused after that.
4. **Web search** (DuckDuckGo). Last, because web photos may be copyrighted. Web photos often show another company's brand, label and phone number, so check them before you publish. Remove `web` from the order to use the printed bag with **your** label instead.

A photo with a transparent background is treated as a cut-out and placed on the studio scene instead.

> Don't publish a photo that shows another company's brand name or certification logos (ISO, Halal, HACCP...). Use your own photo or an unbranded one.

### Chemical data (PubChem)
For single chemicals, the app looks the product up on **PubChem** (free, no key) by CAS number, then by name. It only accepts the match when the CAS numbers agree. It then fills in the IUPAC name, molecular weight, SMILES, ChEBI/HMDB IDs and E number, and corrects a wrong formula. A hydrate written the readable way (`C6H8O7·H2O`) is kept when it has the same atoms as PubChem's formula. The bond structure is drawn with **RDKit** in gold bonds and navy atom labels. Mixtures and general products are skipped. Turn it off under *Chemical data*.

### Specs and bonds as text
After the AI writes the description, the app adds a **Chemical Specifications** and a **Structure & Bonds** section to the website description, and a short spec list (🧪 formula, CAS, IUPAC, molecular weight, bonds, functional groups) to the Facebook caption, just above the hashtags. It is plain text, so it can be copied, searched and edited like the rest of the description. Bonds are counted with RDKit from the PubChem structure; mixtures and general products get no spec section. Turn either part off under *Chemical data*. The AI's own text is kept in `product.json` as `description_body` and `caption_body`, and the block alone is `chemical_specs_text` (also a placeholder and an Excel column).

### 2. Brand & Templates
Set your company name, tagline, badge text (default *"Wholesale & Bulk Available • Mitford, Dhaka"*), phone, WhatsApp, website, logo and colours. Templates:
* **Commercial Ad** (default, free): the **product name is the biggest text**, in a colour box, with the AI's headline smaller under it, formula/CAS chips, **3 selling points** with check marks (long ones wrap, they are never cut off) and an **Order on WhatsApp** button with your number. Each ad is built around the product's own colour; white and grey products get a fresh colour for their category (green, teal, orange... for food; pink, purple... for cosmetics), never dull grey. *Commercial ad look* picks the layout:
  * **Auto** (default): each product gets its own look, always the same for the same product, so a page of posts doesn't repeat.
  * **Podium spotlight**: the product on a lit round podium on a dark colour background with light rays and bokeh.
  * **Light and fresh**: a bright background with the product on a big colour disc.
  * **Colour panel**: a solid colour panel with the words, and the product on a colour disc beside it.

  With no photo, the app draws your own package with your label, matching the product: a white woven sack or brown paper bag, a drum, a jar for cosmetic ingredients sold in jars, or a bottle for liquids. A free stock photo (or an AI image) is shown whole beside the colour panel, or above it in square ads. Portrait sizes put the name on top and the selling points and button under the product. The headline, selling points and colour come from the AI (`ad_headline`, `ad_benefits`, `ad_color`); if the AI leaves them out, sensible ones are made from the grades and origin. Settings saved before this version switch to Commercial Ad once; pick another template any time.
* **Product Photo (full frame)**: the product photo fills most of the ad, with the name, formula/CAS chips and badge on a panel below.
* **Product Studio**: a cut-out of your product, or a printed bag mock-up with your label, standing on a warehouse scene with a shadow and a dish of the material. Add your own *Studio background photo* if you like.
* The older *Corporate*, *Clean White*, *Dark Premium* and *Fresh Green* templates are still there.

Ad sizes: 1080×1080, 1080×1350, 1200×628, 1080×1920. Press **Preview** to see a sample ad.

### 3. Generator
* Type a product (with optional notes, price, MOQ) and press **Add to list**, or **Bulk upload** a file:
  * **.txt**: one product per line, optional notes after `|` (see `assets/samples/products.txt`).
  * **.csv**: a `product_name` column, plus optional `notes`, `price`, `moq`, and `image` (a local photo to use instead of searching). Other columns are passed to the AI as extra facts (see `assets/samples/products.csv`).
* Tick the outputs you want and press **▶ Start**. **■ Stop** halts after the current step.
* **Ad image style**:
  * **Design (free)**: the Commercial Ad design above, made on your computer with no AI image cost.
  * **AI image (paid)**: an image model (set under AI & Integrations → *Product photo AI*) makes a full commercial advert photo: the product in the centre on a glossy podium, plain unbranded props that suit it (the AI suggests them, e.g. fresh carrots for beta carotene), a colour backdrop with spotlight and bokeh. The prompt forbids brand names, famous products, drink bottles and cans, text, logos and watermarks, and props such as "soda bottle" are dropped before the prompt is sent. The app shows the AI photo beside its own colour panel, so your words never cover the product, and trims a thin border off the photo, which removes most small corner marks. The text is always sharp and correct (image models misspell text). One image call per product. If it fails, the free design is used and the job notes it.
  * **Put my own product photo into the AI scene**: when the product has your own photo (CSV `image` column or your photos folder), the AI places that exact product into the scene (image edit) instead of inventing a package. Web photos are never used for this, because they usually carry another seller's label and phone number. The AI image is saved as `ai_scene.png`.
  * **Save these toggles as default** remembers the style too.
* **Also make a spec card image** (off by default) makes `spec_card.png` (1600×1000 by default; 1080×1350 and 1080×1080 in settings) with the spec table and bond structure, plus `product_page.html`: an interactive page with the photo, the spec table, the structure, click-to-copy CAS, a PubChem link and fold-out sections.
* The right panel shows the latest ad, spec card or product photo (switch at the top), the data and the captions. **Open product page** opens the HTML page. **Copy Facebook caption** puts the caption on the clipboard.

### 4. Batch Queue & Logs
Live status of each product (queued / running / done / partial / failed / stopped), its publish results and errors, and the log. **Open** opens a product's folder.

### Output
```
output/
├── product_catalog.xlsx            # + product_catalog.records.json (source data for rebuilding)
├── publish_ledger.json             # what was already posted/uploaded
└── 2026-12-15/citric-acid-monohydrate/
    ├── product.json  facebook_caption.txt  website_description.txt
    ├── source.jpg  cutout.png  ad.png  ai_scene.png (AI image style)  photo_credit.json (stock photo)  promo.mp4
    ├── structure.png  spec_card.png  product_page.html  website_description.html
```
Re-running a product **updates** its Excel row (price/MOQ you typed are kept) and **skips** publishing if it was already posted. *Reset publish history* in the Queue tab clears that.

### Headless mode
```bash
python main.py --cli assets/samples/products.txt            # data + ad + Excel
python main.py --cli "Sodium Benzoate" --video              # one product with video
python main.py --cli products.csv --facebook                # asks before posting (add --yes to skip)
```

---

## The AI data

Every product gets this JSON:

`product_name`, `category` (Industrial Chemical / Food Grade / Cosmetic / General Product), `chemical_formula` ("N/A" if none), `cas_number`, `grades_available`, `common_origins`, `standard_packaging`, `key_applications`, `website_full_description` (220–420 words, B2B product page) and `facebook_short_caption` (short Bengali + English post with bullets, call to action with your phone/WhatsApp, and hashtags). For the ad it also suggests `ad_headline` (2–5 words), `ad_benefits` (3 short selling points), `ad_color` (a hex colour matching the product) and `ad_props` (things to style an AI advert photo with).

Safeguards:
* The model is told never to guess a CAS number or formula. Every CAS number is also checked with its **check digit**, and an invalid one is replaced with "N/A".
* JSON mode is used when the provider supports it, and switched off automatically when it doesn't. Replies wrapped in markdown or extra text are still parsed.
* Bad replies are retried. A wrong key or model stops right away with a clear message.

> AI text can still be wrong. Check specs, grades and claims before you publish, especially for food and cosmetic chemicals.

---

## Website uploader

`AI & Integrations → Website uploader`. Modes: `rest`, `playwright`, or `rest_then_playwright` (falls back to the browser if the API fails).

**REST**
* **Endpoint URL**, **Method** (POST), **Auth**: `bearer` (`Authorization: Bearer <token>`), `api_key` (custom header), `token`, or `none`.
* **Send as** `json` or `multipart` (the ad image is attached as the `image_field`).
* Optional **Image upload URL**: the image is uploaded first, and the returned URL (key `image_url_response_key`, e.g. `data.url`) is available as `{image_url}`.
* **Field mapping**: JSON of *your API's field* → *template*. Placeholders: `{product_name} {category} {chemical_formula} {cas_number} {grades_available} {common_origins} {standard_packaging} {key_applications} {website_full_description} {facebook_short_caption} {price} {moq} {image_url} {slug} {ad_image_path} {video_path}`, plus `{description_html}` (formatted description with the spec table, a "Structure & bonds" section and the structure image, no scripts), `{chemical_specs_text}`, `{spec_card_url}`, `{structure_image_url}`, `{iupac_name}`, `{molecular_weight}`, `{pubchem_url}` and `{chemical_formula_pretty}` (C₆H₈O₇). Nested objects are allowed.
* `rest.main_image`: `photo` (default) uploads the real product photo as the main image, `ad` uploads the ad. With `upload_spec_images` on and an image upload URL set, the spec card and structure are uploaded too.

**Browser automation (Playwright)**: login page URL, username/password and their selectors, the "new product" page URL, a JSON map of *CSS selector → template* for each field, the file-input selector for the image, the submit selector, and an optional success selector. A screenshot of the result is saved in the product folder.

### Connecting it to the SM Corporation website
The current site has no product-upload API, so nothing is wired to it yet. Either option works:
1. **Recommended: add an API route** to the Next.js admin, e.g. `POST /api/admin/products`, protected by a long random token (checked against an environment variable), that accepts JSON and creates a product as a **draft**. Add `POST /api/admin/upload` for the image if you store images separately. Then set the endpoint, `auth_type: bearer`, the token, and a field mapping that matches your product model (e.g. `name`, `slug: "{slug}"`, `category`, `description`, `images: ["{image_url}"]`, `status: "draft"`).
2. **No code change: browser automation** against the admin panel. Fill in the login URL, the admin's "add product" page URL, and the CSS selectors of its form fields.

Creating products as drafts lets you review them in the admin before they go live.

---

## Facebook Page poster

**Graph API (recommended)**: needs your **Page ID** and a **Page access token** with `pages_manage_posts` and `pages_read_engagement` (create it in Meta for Developers / Graph API Explorer and swap it for a long-lived token). It posts the video to `/{page-id}/videos` when one was made and *Post the video* is ticked, otherwise the ad image to `/{page-id}/photos`, with the `facebook_short_caption`. With *Add the chemical spec card as a second photo* on (off by default), it makes one post with two photos: the ad and the spec card. Tick **Upload as unpublished** to review posts in Meta Business Suite before they go live. An expired token (error 190) stops right away with a clear message.

**Browser automation (fallback)**: press **Open Facebook login window** and log in yourself in the browser that opens. Your Facebook password is never stored by this app, only the browser profile in `config/fb_browser_profile`. Set the Page URL. Facebook changes its page layout often, so the selectors in `settings.json → facebook.playwright` may need updating. Prefer the Graph API.

Before any batch that publishes, the app asks for confirmation (setting `app.confirm_before_publishing`).

---

## Keeping secrets safe
`config/settings.json` ships with **empty** API keys, tokens, passwords, phone and WhatsApp. Whatever you enter in the app is saved there in plain text, so keep that file private. Better: set secrets as environment variables, which override the file and are never written to it:

| Variable | Setting |
|---|---|
| `B2B_AI_API_KEY`, `B2B_AI_BASE_URL`, `B2B_AI_MODEL` | AI provider |
| `B2B_WEBSITE_TOKEN` | website REST token |
| `B2B_WEBSITE_USERNAME`, `B2B_WEBSITE_PASSWORD` | website browser login |
| `B2B_FB_PAGE_ID`, `B2B_FB_PAGE_TOKEN` | Facebook Graph API |
| `B2B_PHOTO_AI_API_KEY` | product photo AI |
| `B2B_PEXELS_API_KEY`, `B2B_PIXABAY_API_KEY` | free stock photo libraries |

`config/settings.json` is listed in `.gitignore`.

---

## Customising
* **Templates**: add a JSON file to `assets/templates/` such as `{"base": "dark_premium", "label": "My Gold", "title_color": "accent"}`. Keys: `background` (`gradient`/`light`/`dark`), `stage` (`card`/`shadow`/`glow`), `title_color` (`text`/`primary`/`accent`), `header_text`, `header_band`, `footer` (`dark`/`primary`/`black`).
* **AI image prompts**: `product_photo.ai_scene_prompt` (AI advert photo) and `product_photo.ai_edit_prompt` (your photo into a scene) in `config/settings.json` replace the built-in prompts. Placeholders: `{product_name}`, `{appearance}`, `{package}`, `{mood}` (colour name), `{props}`, `{props_clause}`, `{headline}`, `{category}`. Keep the product in the centre and keep "no text, logos, brand names or watermark" in the prompt.
* **Fonts**: drop `.ttf` files into `assets/fonts/` (a name containing "bold" is used for titles).
* **Music**: put a royalty-free track in `assets/music/` and select it. Without one, a soft pad is generated.
* **Voices**: any edge-tts voice, e.g. `bn-BD-NabanitaNeural` for Bengali narration (run `edge-tts --list-voices`).
* **Image search**: change the extra search words, the minimum size, or turn search off and give each product a local `image` in the CSV.

## Running the tests
```bash
pip install pytest
python -m pytest -q
```
The tests use fake AI, website and Facebook responses. Nothing real is called. The video tests need ffmpeg.

## Troubleshooting
| Problem | Fix |
|---|---|
| `No module named tkinter` (Ubuntu) | `sudo apt install python3-tk` |
| Video step fails with "ffmpeg was not found" | Install ffmpeg or set its full path in AI & Integrations |
| No voice in the video | edge-tts needs internet; the video is still made with music only |
| "No usable image found" | Image search was blocked or found nothing; the ad uses a drum/bag illustration. Add an `image` column in the CSV or change the search words |
| Excel "PermissionError" | Close the workbook in Excel and run again |
| Bengali text looks broken inside the app window (Linux) | Tk on Linux can't join Bengali letters. The caption files, Excel and Facebook posts are correct; only the on-screen preview is affected. Windows displays it properly |
| Playwright errors | `python -m playwright install chromium` |
| Model list empty / 401 | Check the key and base URL; for Gemini use a Google AI Studio key |

Logs are in `logs/app.log`.
