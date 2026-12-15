"""Chemical spec card (image) and an interactive product page / website description (HTML).

The card shows Name, IUPAC name, formula with real subscripts, CAS, molecular weight, E-number,
ChEBI, HMDB and the 2D bond structure, over a soft blurred product photo or the brand colours.
"""
from __future__ import annotations

import html
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from .chem_data import ChemLookup, pretty_formula, structure_image, PUBCHEM_PAGE
from .media_studio import (AdComposer, FontManager, cover_crop, draw_formula, fit_text, hex_to_rgb, readable_on,
                           shade, text_size, wrap_text)
from .models import ProductData
from .utils import get_logger

log = get_logger("spec")

CARD_SIZES = {"1600x1000": (1600, 1000), "1080x1350": (1080, 1350), "1080x1080": (1080, 1080)}


def spec_rows(p: ProductData) -> list[tuple[str, str, bool]]:
    """(label, value, is_formula) rows that have a value."""
    rows: list[tuple[str, str, bool]] = [("Name", p.product_name, False)]
    if p.iupac_name:
        rows.append(("IUPAC", p.iupac_name, False))
    if p.chemical_formula not in ("", "N/A"):
        rows.append(("Formula", p.chemical_formula, True))
    if p.cas_number not in ("", "N/A"):
        rows.append(("CAS", p.cas_number, False))
    if p.molecular_weight:
        rows.append(("Mol. weight", p.molecular_weight, False))
    if p.e_number:
        rows.append(("E number", p.e_number, False))
    if p.chebi_id:
        rows.append(("ChEBI", p.chebi_id, False))
    if p.hmdb_id:
        rows.append(("HMDB", p.hmdb_id, False))
    if p.appearance:
        rows.append(("Appearance", p.appearance, False))
    return rows


def _id_line(p: ProductData) -> str:
    bits = []
    if p.e_number:
        bits.append(f"E number: {p.e_number}")
    if p.chebi_id:
        bits.append(f"ChEBI: {p.chebi_id}")
    if p.hmdb_id:
        bits.append(f"HMDB: {p.hmdb_id}")
    return " | ".join(bits)


def bond_lines(p: ProductData) -> list[tuple[str, str]]:
    """(label, value) lines about the structure and bonds, from SMILES. Empty without RDKit or SMILES."""
    from .chem_data import bond_info
    b = bond_info(p.smiles)
    if b is None:
        return []
    rows: list[tuple[str, str]] = []
    if b.ionic:
        rows.append(("Bond type", "ionic compound of " + " and ".join(b.ions)))
        if b.bond_line:
            rows.append(("Bonds in the ion", f"{b.bond_line} covalent"))
    elif b.bond_line:
        rows.append(("Bonds", f"{b.bond_line} covalent"))
    if b.groups:
        rows.append(("Functional groups", b.groups_line))
    if b.rings:
        rows.append(("Rings", f"{b.rings} ring{'s' if b.rings > 1 else ''}"
                     + (f", {b.aromatic_rings} aromatic" if b.aromatic_rings else "")))
    elif not b.ionic and b.bond_line:
        rows.append(("Rings", "none (open chain)"))
    if b.hbd or b.hba:
        rows.append(("H-bond donors / acceptors", f"{b.hbd} / {b.hba}"))
    if b.water:
        rows.append(("Water of crystallisation", f"{b.water} H₂O"))
    if p.smiles:
        rows.append(("SMILES", p.smiles))
    return rows


def spec_text(p: ProductData) -> str:
    """Plain-text chemical specification block for descriptions and catalogs."""
    if not p.is_single_chemical:
        return ""
    lines = ["Chemical Specifications"]
    for label, value, is_formula in spec_rows(p):
        if label in ("E number", "ChEBI", "HMDB"):
            continue
        label = {"IUPAC": "IUPAC name", "CAS": "CAS No.", "Mol. weight": "Molecular weight"}.get(label, label)
        lines.append(f"{label}: {pretty_formula(value) if is_formula else value}")
    ids = _id_line(p)
    if ids:
        lines.append(ids)
    bonds = bond_lines(p)
    if bonds:
        lines += ["", "Structure & Bonds"] + [f"{k}: {v}" for k, v in bonds]
    if p.data_source:
        lines += ["", f"Data checked against {p.data_source}."]
    return "\n".join(lines)


def spec_text_short(p: ProductData) -> str:
    """A few lines for a Facebook post."""
    if not p.is_single_chemical:
        return ""
    out = []
    if p.chemical_formula not in ("", "N/A"):
        out.append(f"🧪 Formula: {pretty_formula(p.chemical_formula)}")
    if p.cas_number not in ("", "N/A"):
        out.append(f"🔢 CAS No.: {p.cas_number}")
    if p.iupac_name:
        out.append(f"🔬 IUPAC: {p.iupac_name}")
    if p.molecular_weight:
        out.append(f"⚖️ Mol. weight: {p.molecular_weight}")
    if p.e_number:
        out.append(f"🏷️ {p.e_number}")
    for k, v in bond_lines(p):
        if k in ("Bonds", "Bond type"):
            out.append(f"🔗 {k}: {v}")
        elif k == "Functional groups":
            out.append(f"⚗️ {v}")
    return "\n".join(out)


def _insert_before_hashtags(caption: str, block: str) -> str:
    lines = caption.rstrip().split("\n")
    i = len(lines)
    while i > 0 and (lines[i - 1].strip().startswith("#") or not lines[i - 1].strip()):
        i -= 1
    if i == 0:  # caption is only hashtags
        i = len(lines)
    head, tail = "\n".join(lines[:i]).rstrip(), "\n".join(lines[i:]).strip()
    return f"{head}\n\n{block}" + (f"\n\n{tail}" if tail else "")


def apply_text_specs(p: ProductData, cfg: dict | None = None) -> None:
    """Write the spec block into the description text and the Facebook caption (as text, not an image).

    Idempotent: the AI's own text is kept in description_body / caption_body and rebuilt from there."""
    cfg = cfg or {}
    if not p.description_body:
        p.description_body = p.website_full_description
    if not p.caption_body:
        p.caption_body = p.facebook_short_caption
    p.chemical_specs_text = spec_text(p)
    if not p.chemical_specs_text:
        return
    if cfg.get("in_website_description", True):
        p.website_full_description = f"{p.description_body.rstrip()}\n\n{p.chemical_specs_text}"
    if cfg.get("in_facebook_caption", True):
        short = spec_text_short(p)
        if short:
            p.facebook_short_caption = _insert_before_hashtags(p.caption_body, short)


def wrap_chem(d: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    """Like wrap_text, but long chemical names may also break after a hyphen or comma."""
    import re
    tokens = re.findall(r"[^\s\-,]+[\-,]?\s*|[\-,]\s*|\s+", text or "")
    lines, cur = [], ""
    for tok in tokens:
        trial = cur + tok
        if text_size(d, trial.rstrip(), font)[0] <= max_width or not cur.strip():
            cur = trial
        else:
            lines.append(cur.rstrip())
            cur = tok.lstrip()
    if cur.strip():
        lines.append(cur.rstrip())
    return lines


def _hex_lattice(size: tuple[int, int], color=(255, 255, 255), alpha: int = 70, band: float = 0.2) -> Image.Image:
    """Faint molecule-like hexagon network across the top of the card."""
    W, H = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    r = max(30, W // 26)
    dx, dy = r * 1.75, r * 1.5
    lw = max(1, W // 900)
    y = -r
    row = 0
    while y < H * band + r:
        x = -r + (dx / 2 if row % 2 else 0)
        while x < W + r:
            pts = [(x + r * math.cos(math.radians(60 * k + 30)), y + r * math.sin(math.radians(60 * k + 30)))
                   for k in range(6)]
            fade = max(0.0, 1 - max(0.0, y) / (H * band))
            a = int(alpha * fade)
            if a > 3:
                d.line(pts + [pts[0]], fill=color + (a,), width=lw)
                for px, py in pts[::2]:
                    d.ellipse((px - 3 * lw, py - 3 * lw, px + 3 * lw, py + 3 * lw), fill=color + (a,))
            x += dx
        y += dy
        row += 1
    return layer


class SpecCardMaker:
    def __init__(self, brand: dict, cfg: dict | None = None, lookup: ChemLookup | None = None):
        self.brand = brand
        self.cfg = cfg or {}
        self.lookup = lookup
        self.fonts = FontManager(brand.get("font_path", ""))
        self.primary = hex_to_rgb(brand.get("primary_color", "#0B3D91"))
        self.secondary = hex_to_rgb(brand.get("secondary_color", "#1E88E5"), (30, 136, 229))
        self.accent = hex_to_rgb(brand.get("accent_color", "#FFB300"), (255, 179, 0))
        self.bond_color = self.cfg.get("bond_color") or "#8B6508"
        self.label_color = self.cfg.get("atom_label_color") or "#%02x%02x%02x" % shade(self.primary, 0.55)

    def structure(self, product: ProductData, size=(900, 700), line_width: int = 4) -> Image.Image | None:
        return structure_image(product, self.lookup, size=size, bond_color=self.bond_color,
                               label_color=self.label_color, line_width=line_width)

    def _background(self, size, photo: Image.Image | None) -> Image.Image:
        W, H = size
        if photo is not None and self.cfg.get("background", "photo") == "photo":
            bg = cover_crop(photo.convert("RGB"), size).filter(ImageFilter.GaussianBlur(max(12, W // 70)))
            tint = Image.new("RGB", size, shade(self.secondary, 1.72))
            bg = Image.blend(bg, tint, 0.62)
        else:
            top, bottom = shade(self.secondary, 1.55), shade(self.secondary, 1.82)
            grad = Image.linear_gradient("L").resize((W, H))
            bg = Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), grad)
        bg = bg.convert("RGBA")
        bg.alpha_composite(_hex_lattice(size, (255, 255, 255), 95, 0.2))
        return bg

    def make(self, product: ProductData, out_path: Path, photo: Image.Image | None = None,
             structure: Image.Image | None = None, size: str | None = None) -> Path:
        W, H = CARD_SIZES.get(size or self.cfg.get("size", "1600x1000"), (1600, 1000))
        canvas = self._background((W, H), photo)
        d = ImageDraw.Draw(canvas)
        u = min(W, H) / 1000
        ink = (24, 30, 40)
        muted = (60, 70, 84)
        portrait = H > W
        m = int(W * 0.065)
        footer_h = int(H * 0.085)
        def place_structure(box, structure):
            bw, bh = box[2] - box[0], box[3] - box[1]
            if bw < 40 or bh < 40:
                return False
            if structure is None:
                structure = self.structure(product, (bw, bh), max(3, int(5 * u)))
            if structure is None:
                return False
            st = structure.copy()
            scale = min(bw / st.width, bh / st.height, 2.5)
            st = st.resize((max(1, int(st.width * scale)), max(1, int(st.height * scale))), Image.Resampling.LANCZOS)
            canvas.alpha_composite(st, (box[0] + (bw - st.width) // 2, box[1] + (bh - st.height) // 2))
            return True

        if portrait:
            sbox = (W, H, W, H)  # placed under the table once its height is known
        else:
            sbox = (int(W * 0.58), int(H * 0.26), int(W * 0.95), int(H * 0.72))
            if not place_structure(sbox, structure):
                sbox = (W, H, W, H)
        # spec table
        fsize = int(42 * u) if not portrait else int(36 * u)
        font = self.fonts.get(fsize, bold=False)
        lab_x = m
        val_x = m + int(W * (0.2 if not portrait else 0.27))
        y = int(H * (0.14 if not portrait else 0.1))
        row_gap = int(fsize * 1.32)
        for label, value, is_formula in spec_rows(product):
            right = W - m if (y + row_gap < sbox[1] or y > sbox[3]) else sbox[0] - int(W * 0.02)
            d.text((lab_x, y), label, font=font, fill=ink)
            if is_formula:
                draw_formula(d, (val_x, y), value, font, ink)
                y += row_gap
                continue
            lines = wrap_chem(d, value, font, right - val_x)[:2]
            for ln in lines:
                d.text((val_x, y), ln, font=font, fill=ink)
                y += row_gap
            if y > H * 0.62 and not portrait:
                break
        if portrait:
            box = (int(W * 0.12), y + int(H * 0.02), int(W * 0.88), int(H * 0.74))
            if place_structure(box, structure):
                sbox = box
        # bottom: applications, grades & packaging
        y = max(y + int(H * 0.03), sbox[3] + int(H * 0.02) if portrait and sbox[0] < W else int(H * 0.74)
                if not portrait else 0)
        small = self.fonts.get(int(fsize * 0.86), bold=False)
        extra: list[tuple[str, str]] = []
        if product.key_applications:
            extra.append(("Applications:", ", ".join(product.key_applications[:6])))
        pack = ", ".join(product.grades_available[:3] + product.standard_packaging[:2])
        if pack:
            extra.append(("Grades & packing:", pack))
        lab_w = max(text_size(d, lab, small)[0] for lab, _ in extra) + int(20 * u) if extra else 0
        for label, value in extra:
            lines = wrap_text(d, value, small, W - 2 * m - lab_w)
            room = (H - footer_h - int(H * 0.02) - y) // int(small.size * 1.25)
            if room <= 0:
                break
            d.text((lab_x, y), label, font=small, fill=muted)
            for ln in lines[:max(1, min(2, room))]:
                d.text((lab_x + lab_w, y), ln, font=small, fill=muted)
                y += int(small.size * 1.25)
            y += int(small.size * 0.35)
        # footer: brand + contact + data source
        fill = shade(self.primary, 0.5)
        d.rectangle((0, H - footer_h, W, H), fill=fill + (255,))
        d.rectangle((0, H - footer_h, W, H - footer_h + max(3, int(4 * u))), fill=self.accent + (255,))
        comp = AdComposer(self.brand)
        logo = comp._logo(int(footer_h * 0.62))
        canvas.alpha_composite(logo, (m, H - footer_h + (footer_h - logo.height) // 2 + 2))
        on = readable_on(fill)
        ffont = self.fonts.get(int(footer_h * 0.3))
        info = "   |   ".join(x for x in [self.brand.get("company_name", ""), comp._contact_line()] if x)
        fx = m + logo.width + int(16 * u)
        src = product.data_source
        src_font = self.fonts.get(int(footer_h * 0.22), bold=False)
        src_w = text_size(d, src, src_font)[0] + int(20 * u) if src else 0
        ff, fl, _ = fit_text(d, info, self.fonts, W - fx - m - src_w, footer_h, max_size=ffont.size, min_size=10,
                             max_lines=1)
        if fl:
            th = text_size(d, fl[0], ff)[1]
            bb = d.textbbox((0, 0), fl[0], font=ff)
            d.text((fx, H - footer_h + (footer_h - th) // 2 - bb[1] + 2), fl[0], font=ff, fill=on)
        if src:
            sw, sh = text_size(d, src, src_font)
            d.text((W - m - sw, H - footer_h + (footer_h - sh) // 2), src, font=src_font, fill=shade(on, 0.85)
                   if on == (255, 255, 255) else on)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.convert("RGB").save(out_path, "PNG", optimize=True)
        return out_path


# ================================================================ HTML
def _paragraphs(text: str) -> str:
    """Plain AI description -> HTML: short lines become headings, the rest paragraphs."""
    out: list[str] = []
    for block in [b.strip() for b in (text or "").replace("\r", "").split("\n") if b.strip()]:
        if len(block) < 60 and not block.endswith((".", "!", "?", ":")):
            out.append(f"<h3>{html.escape(block)}</h3>")
        else:
            out.append(f"<p>{html.escape(block)}</p>")
    return "\n".join(out)


def formula_html(formula: str) -> str:
    from .chem_data import formula_tokens
    return "".join(f"<sub>{html.escape(t)}</sub>" if sub else html.escape(t) for t, sub in formula_tokens(formula))


def spec_table_html(p: ProductData) -> str:
    rows = []
    for label, value, is_formula in spec_rows(p):
        val = formula_html(value) if is_formula else html.escape(value)
        if label == "CAS":
            val = f'<span class="copy" title="Click to copy">{val}</span>'
        rows.append(f"<tr><th>{html.escape(label)}</th><td>{val}</td></tr>")
    if p.pubchem_cid:
        rows.append(f'<tr><th>PubChem</th><td><a href="{PUBCHEM_PAGE.format(cid=p.pubchem_cid)}" '
                    f'target="_blank" rel="noopener">CID {html.escape(p.pubchem_cid)}</a></td></tr>')
    return '<table class="spec">\n' + "\n".join(rows) + "\n</table>"


def description_html(p: ProductData, structure_url: str = "", include_table: bool = True) -> str:
    """Website-ready HTML (no scripts): spec table, structure picture, description, applications."""
    parts = ['<div class="chem-product">']
    if include_table and p.is_single_chemical:
        parts.append(spec_table_html(p))
    if structure_url:
        parts.append(f'<figure class="structure"><img src="{html.escape(structure_url)}" '
                     f'alt="{html.escape(p.product_name)} chemical structure"><figcaption>2D structure'
                     f'</figcaption></figure>')
    bonds = bond_lines(p) if p.is_single_chemical else []
    if bonds:
        parts.append('<details open class="bonds"><summary>Structure &amp; bonds</summary><table class="spec">' +
                     "".join(f"<tr><th>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in bonds) +
                     "</table></details>")
    parts.append(_paragraphs(p.description_body or p.website_full_description))
    if p.key_applications:
        parts.append("<details open><summary>Key applications</summary><ul>" +
                     "".join(f"<li>{html.escape(a)}</li>" for a in p.key_applications) + "</ul></details>")
    pack = p.grades_available + p.standard_packaging
    if pack:
        parts.append("<details><summary>Grades &amp; packaging</summary><ul>" +
                     "".join(f"<li>{html.escape(a)}</li>" for a in pack) + "</ul></details>")
    parts.append("</div>")
    return "\n".join(parts)


PAGE_CSS = """
body{font-family:Segoe UI,Roboto,Arial,sans-serif;margin:0;background:#eef3f8;color:#18202b}
.wrap{max-width:1040px;margin:24px auto;background:#fff;border-radius:16px;overflow:hidden;
box-shadow:0 8px 30px rgba(0,0,0,.08)}
header{background:var(--brand);color:#fff;padding:18px 28px;display:flex;justify-content:space-between;
align-items:center}
header b{font-size:20px} header span{opacity:.85;font-size:14px}
.hero{display:grid;grid-template-columns:1.1fr .9fr;gap:24px;padding:28px}
.hero img.photo{width:100%;border-radius:12px;object-fit:cover;max-height:420px}
h1{margin:0 0 6px;font-size:32px} .sub{color:#4b5563;margin-bottom:14px}
table.spec{border-collapse:collapse;width:100%;font-size:16px}
table.spec th{text-align:left;color:#4b5563;font-weight:600;padding:7px 12px 7px 0;width:130px;vertical-align:top}
table.spec td{padding:7px 0;border-bottom:1px solid #e5e7eb}
.copy{cursor:pointer;border-bottom:1px dashed #9ca3af} .copy.ok:after{content:" ✓ copied";color:#16a34a}
.structure{margin:0;text-align:center;background:#f8fafc;border-radius:12px;padding:12px}
.structure svg,.structure img{max-width:100%;height:auto}
.structure svg path:hover,.structure svg ellipse:hover{stroke-width:6px}
.body{padding:0 28px 28px} .body h3{color:var(--brand);margin:22px 0 6px}
details{background:#f8fafc;border-radius:10px;padding:10px 14px;margin:12px 0}
summary{cursor:pointer;font-weight:600}
.cta{background:var(--accent);padding:14px 28px;font-weight:700;text-align:center}
@media(max-width:760px){.hero{grid-template-columns:1fr}}
"""


def product_page_html(p: ProductData, brand: dict, *, photo_rel: str = "", structure_svg: str = "",
                      spec_card_rel: str = "") -> str:
    """A self-contained, interactive product page to preview locally or paste into a site."""
    from .media_studio import AdComposer
    contact = AdComposer(brand)._contact_line()
    primary = brand.get("primary_color", "#0B3D91")
    accent = brand.get("accent_color", "#FFB300")
    visual = ""
    if photo_rel:
        visual = f'<img class="photo" src="{html.escape(photo_rel)}" alt="{html.escape(p.product_name)}">'
    struct = ""
    if structure_svg:
        struct = f'<figure class="structure">{structure_svg}<figcaption>2D structure · hover the bonds' \
                 f'</figcaption></figure>'
    elif spec_card_rel:
        struct = f'<img class="photo" src="{html.escape(spec_card_rel)}" alt="spec card">'
    sub = " · ".join(x for x in [p.category, pretty_formula(p.chemical_formula) if p.chemical_formula != "N/A" else "",
                                 f"CAS {p.cas_number}" if p.cas_number != "N/A" else ""] if x)
    body = description_html(p, include_table=False)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(p.product_name)} | {html.escape(brand.get('company_name', ''))}</title>
<style>:root{{--brand:{html.escape(primary)};--accent:{html.escape(accent)}}}{PAGE_CSS}</style></head>
<body><div class="wrap">
<header><b>{html.escape(brand.get('company_name', ''))}</b><span>{html.escape(brand.get('tagline', ''))}</span></header>
<div class="hero"><div><h1>{html.escape(p.product_name)}</h1><div class="sub">{html.escape(sub)}</div>
{spec_table_html(p)}</div><div>{visual}{struct}</div></div>
<div class="body">{body}</div>
<div class="cta">{html.escape(brand.get('badge_text', ''))} — {html.escape(contact)}</div>
</div>
<script>document.querySelectorAll('.copy').forEach(function(e){{e.onclick=function(){{
navigator.clipboard&&navigator.clipboard.writeText(e.textContent);e.classList.add('ok');
setTimeout(function(){{e.classList.remove('ok')}},1500)}}}});</script>
</body></html>"""


__all__ = ["SpecCardMaker", "spec_rows", "spec_table_html", "description_html", "product_page_html",
           "formula_html", "CARD_SIZES"]
