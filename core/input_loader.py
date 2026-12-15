"""Read products from a single entry, a .txt list or a .csv sheet."""
from __future__ import annotations

import csv
import io
from pathlib import Path

from .models import ProductInput

NAME_KEYS = ("product_name", "name", "product", "item", "product name")
KNOWN = {"notes": ("notes", "note", "details", "description_hint", "remarks"),
         "price": ("price", "rate", "unit_price"),
         "moq": ("moq", "min_order", "minimum_order")}


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_txt(text: str) -> list[ProductInput]:
    """One product per line. Optional notes after '|'. Lines starting with # are comments."""
    items: list[ProductInput] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, notes = line.partition("|")
        if name.strip():
            items.append(ProductInput(name=name.strip(), notes=notes.strip()))
    return dedupe(items)


def parse_csv(text: str) -> list[ProductInput]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        return []
    fields = {f.strip().lower(): f for f in reader.fieldnames if f}
    name_col = next((fields[k] for k in NAME_KEYS if k in fields), reader.fieldnames[0])
    cols = {key: next((fields[a] for a in aliases if a in fields), None) for key, aliases in KNOWN.items()}
    used = {name_col, *[c for c in cols.values() if c]}
    items: list[ProductInput] = []
    for row in reader:
        name = (row.get(name_col) or "").strip()
        if not name or name.startswith("#"):
            continue
        extra = {k.strip(): (v or "").strip() for k, v in row.items() if k and k not in used and (v or "").strip()}
        items.append(ProductInput(
            name=name,
            notes=(row.get(cols["notes"]) or "").strip() if cols["notes"] else "",
            price=(row.get(cols["price"]) or "").strip() if cols["price"] else "",
            moq=(row.get(cols["moq"]) or "").strip() if cols["moq"] else "",
            extra=extra,
        ))
    return dedupe(items)


def load_file(path: str | Path) -> list[ProductInput]:
    p = Path(path)
    text = _read_text(p)
    if p.suffix.lower() == ".csv":
        return parse_csv(text)
    return parse_txt(text)


def dedupe(items: list[ProductInput]) -> list[ProductInput]:
    seen: set[str] = set()
    out: list[ProductInput] = []
    for it in items:
        key = it.name.lower()
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out
