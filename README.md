# B2B Product & Chemical Catalog Auto-Factory

A desktop app for a wholesale chemical and raw-materials trader (Mitford, Dhaka) that turns a
product name into a complete catalog entry:

1. **Structured product data** from any OpenAI-compatible AI (Groq, Gemini, Mistral, OpenAI, local Ollama or a custom URL, using your own key).
2. **A commercial ad image**: finds a product photo, removes the background, and places it on a branded template with your logo, colours, badge and phone/WhatsApp footer.
3. **An optional 10–15 s vertical promo video** (1080×1920) with animated text, an edge-tts voice-over and background music.
4. **An Excel catalog** with thumbnails, specs, price/MOQ columns and the captions.
5. **Optional publishing** to your website (REST API or browser automation) and your Facebook Page (Graph API or browser automation).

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
│   ├── media_studio.py     # image search, rembg cut-out, ad templates (Pillow)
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

### 2. Brand & Templates
Set your company name, tagline, badge text (default *"Wholesale & Bulk Available • Mitford, Dhaka"*), phone, WhatsApp, website, logo and colours. Choose a template (*Corporate*, *Clean White*, *Dark Premium*, or the example *Fresh Green*) and an ad size (1080×1080, 1080×1350, 1200×628, 1080×1920). Press **Preview** to see a sample ad.

### 3. Generator
* Type a product (with optional notes, price, MOQ) and press **Add to list**, or **Bulk upload** a file:
  * **.txt**: one product per line, optional notes after `|` (see `assets/samples/products.txt`).
  * **.csv**: a `product_name` column, plus optional `notes`, `price`, `moq`, and `image` (a local photo to use instead of searching). Other columns are passed to the AI as extra facts (see `assets/samples/products.csv`).
* Tick the outputs you want and press **▶ Start**. **■ Stop** halts after the current step.
* The right panel shows the latest ad, the data and the captions. **Copy Facebook caption** puts the caption on the clipboard.

### 4. Batch Queue & Logs
Live status of each product (queued / running / done / partial / failed / stopped), its publish results and errors, and the log. **Open** opens a product's folder.

### Output
```
output/
├── product_catalog.xlsx            # + product_catalog.records.json (source data for rebuilding)
├── publish_ledger.json             # what was already posted/uploaded
└── 2026-12-15/citric-acid-monohydrate/
    ├── product.json  facebook_caption.txt  website_description.txt
    ├── source.png  cutout.png  ad.png  promo.mp4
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

`product_name`, `category` (Industrial Chemical / Food Grade / Cosmetic / General Product), `chemical_formula` ("N/A" if none), `cas_number`, `grades_available`, `common_origins`, `standard_packaging`, `key_applications`, `website_full_description` (220–420 words, B2B product page) and `facebook_short_caption` (short Bengali + English post with bullets, call to action with your phone/WhatsApp, and hashtags).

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
* **Field mapping**: JSON of *your API's field* → *template*. Placeholders: `{product_name} {category} {chemical_formula} {cas_number} {grades_available} {common_origins} {standard_packaging} {key_applications} {website_full_description} {facebook_short_caption} {price} {moq} {image_url} {slug} {ad_image_path} {video_path}`. Nested objects are allowed.

**Browser automation (Playwright)**: login page URL, username/password and their selectors, the "new product" page URL, a JSON map of *CSS selector → template* for each field, the file-input selector for the image, the submit selector, and an optional success selector. A screenshot of the result is saved in the product folder.

### Connecting it to the SM Corporation website
The current site has no product-upload API, so nothing is wired to it yet. Either option works:
1. **Recommended: add an API route** to the Next.js admin, e.g. `POST /api/admin/products`, protected by a long random token (checked against an environment variable), that accepts JSON and creates a product as a **draft**. Add `POST /api/admin/upload` for the image if you store images separately. Then set the endpoint, `auth_type: bearer`, the token, and a field mapping that matches your product model (e.g. `name`, `slug: "{slug}"`, `category`, `description`, `images: ["{image_url}"]`, `status: "draft"`).
2. **No code change: browser automation** against the admin panel. Fill in the login URL, the admin's "add product" page URL, and the CSS selectors of its form fields.

Creating products as drafts lets you review them in the admin before they go live.

---

## Facebook Page poster

**Graph API (recommended)**: needs your **Page ID** and a **Page access token** with `pages_manage_posts` and `pages_read_engagement` (create it in Meta for Developers / Graph API Explorer and swap it for a long-lived token). It posts the video to `/{page-id}/videos` when one was made and *Post the video* is ticked, otherwise the ad image to `/{page-id}/photos`, with the `facebook_short_caption`. Tick **Upload as unpublished** to review posts in Meta Business Suite before they go live. An expired token (error 190) stops right away with a clear message.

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

`config/settings.json` is listed in `.gitignore`.

---

## Customising
* **Templates**: add a JSON file to `assets/templates/` such as `{"base": "dark_premium", "label": "My Gold", "title_color": "accent"}`. Keys: `background` (`gradient`/`light`/`dark`), `stage` (`card`/`shadow`/`glow`), `title_color` (`text`/`primary`/`accent`), `header_text`, `header_band`, `footer` (`dark`/`primary`/`black`).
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
