"""Formatted .xlsx catalog with embedded thumbnails.

openpyxl drops existing pictures when it re-opens a workbook, so every record is also kept in
a JSON sidecar (``<name>.records.json``) and the workbook is rebuilt from it on each export.
That keeps thumbnails for every row and lets a re-run update a product instead of duplicating it.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image

from .chem_data import pretty_formula
from .models import JobResult
from .utils import get_logger, slugify

log = get_logger("excel")

COLUMNS: list[tuple[str, str, int]] = [
    # (header, record key, width)
    ("#", "_index", 5),
    ("Preview", "_thumb", 18),
    ("Product Name", "product_name", 30),
    ("Category", "category", 18),
    ("Chemical Formula", "chemical_formula", 16),
    ("CAS Number", "cas_number", 14),
    ("IUPAC Name", "iupac_name", 30),
    ("Mol. Weight", "molecular_weight", 14),
    ("Appearance", "appearance", 20),
    ("PubChem", "pubchem_url", 16),
    ("Grades Available", "grades_available", 24),
    ("Common Origins", "common_origins", 20),
    ("Standard Packaging", "standard_packaging", 24),
    ("Key Applications", "key_applications", 40),
    ("Price ({currency}/kg)", "price", 14),
    ("MOQ", "moq", 12),
    ("Stock Status", "stock_status", 14),
    ("Website Description", "website_full_description", 70),
    ("Facebook Caption", "facebook_short_caption", 55),
    ("Chemical Specs & Bonds", "chemical_specs_text", 50),
    ("Ad Image Path", "ad_image", 40),
    ("Spec Card", "spec_card", 30),
    ("Product Page", "product_page", 30),
    ("Video Path", "video", 40),
    ("Source Image", "source_image", 30),
    ("Website Upload", "website_result", 22),
    ("Facebook Post", "facebook_result", 22),
    ("Notes", "notes", 30),
    ("Updated", "updated", 18),
]


LINK_KEYS = ("ad_image", "video", "source_image", "spec_card", "product_page", "pubchem_url")


class ExcelExporter:
    _lock = threading.Lock()

    def __init__(self, xlsx_path: Path, cfg: dict | None = None):
        self.path = Path(xlsx_path)
        self.cfg = cfg or {}
        self.records_path = self.path.with_suffix(".records.json")

    # ----------------------------------------------------------- records
    def _load_records(self) -> list[dict[str, Any]]:
        if self.records_path.exists():
            try:
                return json.loads(self.records_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                log.warning("Records file is damaged; starting a new one: %s", self.records_path)
        return []

    def _save_records(self, records: list[dict[str, Any]]) -> None:
        self.records_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.records_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.records_path)

    @staticmethod
    def record_from_job(job: JobResult) -> dict[str, Any]:
        if job.product is None:
            raise ValueError("job has no product data")
        rec: dict[str, Any] = job.product.to_dict()
        rec.update({
            "price": job.input.price if job.input else "",
            "moq": job.input.moq if job.input else "",
            "stock_status": "",
            "notes": job.input.notes if job.input else "",
            "ad_image": job.ad_image,
            "spec_card": job.spec_card,
            "product_page": job.product_page,
            "pubchem_url": f"https://pubchem.ncbi.nlm.nih.gov/compound/{job.product.pubchem_cid}"
            if job.product.pubchem_cid else "",
            "video": job.video,
            "source_image": job.source_image,
            "website_result": job.website_result,
            "facebook_result": job.facebook_result,
            "updated": time.strftime("%Y-%m-%d %H:%M"),
        })
        return rec

    def upsert(self, record: dict[str, Any]) -> None:
        with ExcelExporter._lock:
            records = self._load_records()
            key = slugify(record.get("product_name", ""))
            for i, existing in enumerate(records):
                if slugify(existing.get("product_name", "")) == key:
                    # keep values the user typed in the sheet-side fields if the new run left them blank
                    for k in ("price", "moq", "stock_status"):
                        if not record.get(k) and existing.get(k):
                            record[k] = existing[k]
                    records[i] = record
                    break
            else:
                records.append(record)
            self._save_records(records)
            self._write_workbook(records)

    def add_job(self, job: JobResult) -> Path:
        self.upsert(self.record_from_job(job))
        return self.path

    # ---------------------------------------------------------- workbook
    def _write_workbook(self, records: list[dict[str, Any]]) -> None:
        from openpyxl import Workbook
        from openpyxl.drawing.image import Image as XLImage
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        currency = self.cfg.get("currency", "BDT")
        embed = bool(self.cfg.get("embed_thumbnails", True))
        thumb_px = int(self.cfg.get("thumbnail_size", 110))

        wb = Workbook()
        ws = wb.active
        ws.title = "Catalog"
        header_fill = PatternFill("solid", fgColor="0B3D91")
        header_font = Font(bold=True, color="FFFFFF")
        thin = Side(style="thin", color="D0D7E2")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        stripe = PatternFill("solid", fgColor="F3F6FB")

        for col, (header, _key, width) in enumerate(COLUMNS, start=1):
            c = ws.cell(row=1, column=col, value=header.format(currency=currency))
            c.fill, c.font, c.border = header_fill, header_font, border
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(col)].width = width
        ws.row_dimensions[1].height = 32
        ws.freeze_panes = "C2"

        thumb_dir = self.path.parent / ".thumbs"
        for r, rec in enumerate(records, start=2):
            for col, (_header, key, _w) in enumerate(COLUMNS, start=1):
                if key == "_index":
                    value: Any = r - 1
                elif key == "_thumb":
                    value = None
                else:
                    value = rec.get(key, "")
                    if isinstance(value, list):
                        value = ", ".join(map(str, value))
                cell = ws.cell(row=r, column=col, value=value)
                cell.border = border
                cell.alignment = Alignment(vertical="top", wrap_text=key not in LINK_KEYS)
                if r % 2 == 0:
                    cell.fill = stripe
                if key == "product_name":
                    cell.font = Font(bold=True)
                if key in LINK_KEYS and value and str(value).startswith("https://"):
                    cell.hyperlink = str(value)
                    cell.value = "Open"
                    cell.font = Font(color="1E5BB8", underline="single")
                elif key in LINK_KEYS and value and Path(str(value)).exists():
                    cell.hyperlink = Path(str(value)).resolve().as_uri()
                    cell.font = Font(color="1E5BB8", underline="single")
                elif key == "chemical_formula" and value:
                    cell.value = pretty_formula(str(value))
            ws.row_dimensions[r].height = max(60, thumb_px * 0.78) if embed else 60

            img_path = rec.get("ad_image") or rec.get("source_image")
            if embed and img_path and Path(img_path).exists():
                try:
                    thumb_dir.mkdir(parents=True, exist_ok=True)
                    tpath = thumb_dir / f"{slugify(rec.get('product_name', ''))}_{r}.png"
                    with Image.open(img_path) as im:
                        im = im.convert("RGB")
                        im.thumbnail((thumb_px, thumb_px))
                        im.save(tpath, "PNG")
                    xl = XLImage(str(tpath))
                    ws.add_image(xl, f"B{r}")
                except Exception as exc:
                    log.warning("Thumbnail failed for %s: %s", rec.get("product_name"), exc)

        ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{max(1, len(records) + 1)}"

        # Second sheet: social captions ready to copy
        cs = wb.create_sheet("FB Captions")
        cs.append(["Product Name", "Facebook Caption"])
        for c in cs[1]:
            c.fill, c.font = header_fill, header_font
        cs.column_dimensions["A"].width = 32
        cs.column_dimensions["B"].width = 100
        for rec in records:
            cs.append([rec.get("product_name", ""), rec.get("facebook_short_caption", "")])
            cs.cell(row=cs.max_row, column=2).alignment = Alignment(wrap_text=True, vertical="top")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.stem + ".tmp.xlsx")
        try:
            wb.save(tmp)
            os.replace(tmp, self.path)
        except PermissionError as exc:
            tmp.unlink(missing_ok=True)
            raise PermissionError(f"Close '{self.path.name}' in Excel and try again ({exc}).") from exc
        log.info("Excel updated: %s (%d products)", self.path.name, len(records))
