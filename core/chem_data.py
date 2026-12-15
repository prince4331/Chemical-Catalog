"""Verified chemical data from PubChem (free, no key) and 2D bond-structure drawings.

PubChem is used to check and complete what the AI wrote: IUPAC name, molecular formula and
weight, SMILES (for the structure drawing), CAS, ChEBI, HMDB and E-numbers. Structures are drawn
with RDKit when it is installed, otherwise PubChem's own PNG is used.
"""
from __future__ import annotations

import io
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from .models import ProductData
from .utils import get_logger

log = get_logger("chem")

PUBCHEM = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
PUBCHEM_PAGE = "https://pubchem.ncbi.nlm.nih.gov/compound/{cid}"

_SUB = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
_CAS_RE = re.compile(r"^\d{2,7}-\d{2}-\d$")


# ============================================================ formulas
def formula_tokens(formula: str) -> list[tuple[str, bool]]:
    """Split a formula into (text, is_subscript) runs: "C6H8O7" -> C,6↓,H,8↓,O,7↓.

    Digits right after an element symbol or a closing bracket are subscripts; digits that start a
    part (e.g. the 5 in "CuSO4·5H2O") stay normal size.
    """
    out: list[tuple[str, bool]] = []
    prev = ""
    for m in re.finditer(r"\d+|[^\d]", formula or ""):
        tok = m.group(0)
        is_sub = tok.isdigit() and bool(prev) and (prev[-1].isalpha() or prev[-1] in ")]")
        if out and out[-1][1] == is_sub:
            out[-1] = (out[-1][0] + tok, is_sub)
        else:
            out.append((tok, is_sub))
        prev = tok
    return out


def pretty_formula(formula: str) -> str:
    """Unicode subscripts for captions and spreadsheets: C6H8O7 -> C₆H₈O₇."""
    if not formula or formula == "N/A":
        return formula
    return "".join(t.translate(_SUB) if sub else t for t, sub in formula_tokens(formula))


def cas_check(cas: str) -> bool:
    if not _CAS_RE.match(cas or ""):
        return False
    a, b, c = cas.split("-")
    digits = (a + b)[::-1]
    return sum((i + 1) * int(d) for i, d in enumerate(digits)) % 10 == int(c)


def formula_counts(formula: str) -> dict[str, int]:
    """Element counts, hydrates included: "C6H8O7·H2O" -> {"C": 6, "H": 10, "O": 8}."""
    total: dict[str, int] = {}
    for part in re.split(r"[·.*•]", formula or ""):
        m = re.match(r"^\s*(\d+)(.*)$", part)
        mult, body = (int(m.group(1)), m.group(2)) if m else (1, part)
        tokens = re.findall(r"[A-Z][a-z]?|\d+|[()\[\]]", body)
        counts, _ = _parse_group(tokens, 0)
        for el, n in counts.items():
            total[el] = total.get(el, 0) + n * mult
    return total


def _parse_group(tokens: list[str], i: int) -> tuple[dict[str, int], int]:
    counts: dict[str, int] = {}
    while i < len(tokens):
        tok = tokens[i]
        if tok in ")]":
            return counts, i + 1
        if tok in "([":
            inner, i = _parse_group(tokens, i + 1)
        elif tok.isdigit():  # stray number; ignore
            i += 1
            continue
        else:
            inner, i = {tok: 1}, i + 1
        n = 1
        if i < len(tokens) and tokens[i].isdigit():
            n, i = int(tokens[i]), i + 1
        for el, c in inner.items():
            counts[el] = counts.get(el, 0) + c * n
    return counts, i


def same_formula(a: str, b: str) -> bool:
    ca, cb = formula_counts(a), formula_counts(b)
    return bool(ca) and ca == cb


# ============================================================== lookup
@dataclass
class ChemInfo:
    cid: str = ""
    title: str = ""
    iupac_name: str = ""
    formula: str = ""
    molecular_weight: str = ""
    smiles: str = ""
    cas_numbers: list[str] = field(default_factory=list)
    chebi_id: str = ""
    hmdb_id: str = ""
    e_number: str = ""
    synonyms: list[str] = field(default_factory=list)

    @property
    def url(self) -> str:
        return PUBCHEM_PAGE.format(cid=self.cid) if self.cid else ""


class ChemLookup:
    """Looks a product up on PubChem. ``http_get(url, timeout)`` is injectable for tests."""

    def __init__(self, cfg: dict | None = None, http_get: Callable[..., Any] | None = None):
        self.cfg = cfg or {}
        self._http_get = http_get

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    def _get(self, url: str):
        timeout = float(self.cfg.get("timeout_seconds", 15))
        if self._http_get:
            return self._http_get(url, timeout)
        import requests
        return requests.get(url, timeout=timeout, headers={"User-Agent": "B2B-Catalog-Factory/1.0"})

    def _json(self, path: str) -> dict | None:
        resp = self._get(f"{PUBCHEM}/{path}")
        code = getattr(resp, "status_code", 200)
        if code == 404:
            return None
        if code >= 400:
            raise RuntimeError(f"PubChem returned HTTP {code}")
        return resp.json()

    def find_cid(self, product: ProductData) -> str:
        queries: list[str] = []
        if cas_check(product.cas_number):
            queries.append(product.cas_number)  # most precise
        queries.append(product.product_name)
        # also try the name without grade words like "Food Grade", "(Anhydrous)" etc.
        stripped = re.sub(r"\(.*?\)|\b(food|cosmetic|industrial|technical|pharma|usp|bp|grade)\b", " ",
                          product.product_name, flags=re.I)
        stripped = re.sub(r"\s+", " ", stripped).strip()
        if stripped and stripped.lower() != product.product_name.lower():
            queries.append(stripped)
        for q in queries:
            data = self._json(f"compound/name/{urllib.parse.quote(q, safe='')}/cids/JSON")
            cids = (data or {}).get("IdentifierList", {}).get("CID") or []
            if cids:
                return str(cids[0])
        return ""

    def fetch(self, cid: str) -> ChemInfo:
        info = ChemInfo(cid=cid)
        props = "Title,IUPACName,MolecularFormula,MolecularWeight,SMILES,ConnectivitySMILES,IsomericSMILES"
        data = None
        try:
            data = self._json(f"compound/cid/{cid}/property/{props}/JSON")
        except RuntimeError:
            # older PubChem property names
            data = self._json(f"compound/cid/{cid}/property/Title,IUPACName,MolecularFormula,"
                              f"MolecularWeight,CanonicalSMILES,IsomericSMILES/JSON")
        rows = (data or {}).get("PropertyTable", {}).get("Properties") or [{}]
        p = rows[0]
        info.title = str(p.get("Title", ""))
        info.iupac_name = str(p.get("IUPACName", ""))
        info.formula = str(p.get("MolecularFormula", ""))
        mw = p.get("MolecularWeight", "")
        info.molecular_weight = f"{float(mw):.2f} g/mol" if str(mw).replace(".", "", 1).isdigit() else str(mw)
        info.smiles = str(p.get("SMILES") or p.get("IsomericSMILES") or p.get("ConnectivitySMILES")
                          or p.get("CanonicalSMILES") or "")
        syn = self._json(f"compound/cid/{cid}/synonyms/JSON") or {}
        names = ((syn.get("InformationList", {}).get("Information") or [{}])[0]).get("Synonym") or []
        for s in names:
            s = str(s).strip()
            if cas_check(s) and s not in info.cas_numbers:
                info.cas_numbers.append(s)
            elif not info.chebi_id and re.fullmatch(r"CHEBI:\d+", s, re.I):
                info.chebi_id = s.split(":")[1]
            elif not info.hmdb_id and re.fullmatch(r"HMDB\d{5,7}", s, re.I):
                info.hmdb_id = s.upper()
            elif not info.e_number and re.fullmatch(r"E ?\d{3}[a-z]?", s, re.I):
                info.e_number = s.replace(" ", "").upper()
        info.synonyms = [s for s in names[:40] if _is_plain_name(str(s))][:8]
        return info

    def structure_png(self, cid: str) -> Image.Image | None:
        resp = self._get(f"{PUBCHEM}/compound/cid/{cid}/PNG?image_size=large")
        if getattr(resp, "status_code", 200) != 200:
            return None
        return Image.open(io.BytesIO(resp.content)).convert("RGBA")

    def enrich(self, product: ProductData) -> ChemInfo | None:
        """Fill PubChem fields into ``product`` in place. Returns the info, or None if not found."""
        if not self.enabled or not product.is_single_chemical:
            return None
        cid = self.find_cid(product)
        if not cid:
            log.info("PubChem has no match for %s.", product.product_name)
            return None
        info = self.fetch(cid)
        # Guard against a wrong match: the AI's CAS must be one PubChem knows for this compound.
        if cas_check(product.cas_number) and info.cas_numbers and product.cas_number not in info.cas_numbers:
            log.warning("PubChem match for %s (CID %s) lists CAS %s, not %s; ignoring the match.",
                        product.product_name, cid, ", ".join(info.cas_numbers[:3]), product.cas_number)
            return None
        product.pubchem_cid = cid
        product.iupac_name = info.iupac_name or product.iupac_name
        product.molecular_weight = info.molecular_weight or product.molecular_weight
        product.smiles = info.smiles or product.smiles
        product.chebi_id = info.chebi_id or product.chebi_id
        product.hmdb_id = info.hmdb_id or product.hmdb_id
        product.e_number = info.e_number or product.e_number
        if info.formula:
            if product.chemical_formula in ("", "N/A"):
                product.chemical_formula = info.formula
            elif not same_formula(product.chemical_formula, info.formula):
                log.info("Formula for %s corrected from %s to %s (PubChem).", product.product_name,
                         product.chemical_formula, info.formula)
                product.chemical_formula = info.formula
            # else: same atoms (e.g. "C6H8O7·H2O" vs "C6H10O8"): keep the more readable form
        if product.cas_number in ("", "N/A") and info.cas_numbers:
            product.cas_number = info.cas_numbers[0]
        if not product.synonyms and info.synonyms:
            product.synonyms = info.synonyms[:6]
        product.data_source = f"PubChem CID {cid}"
        return info


def _is_plain_name(s: str) -> bool:
    if len(s) > 40 or cas_check(s) or re.search(r"\d{3,}|[:_]|^[A-Z0-9]{8,}$", s):
        return False
    return bool(re.search(r"[a-zA-Z]{3}", s))


# ============================================================ drawing
def hex_rgb(value: str, default=(0, 0, 0)) -> tuple[int, int, int]:
    v = (value or "").lstrip("#")
    try:
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except (ValueError, IndexError):
        return default


def draw_structure(smiles: str, size: tuple[int, int] = (900, 700), bond_color: str = "#8B6508",
                   label_color: str = "#0B3D5B", line_width: int = 4) -> Image.Image | None:
    """2D skeletal structure with transparent background, or None if RDKit can't draw it."""
    if not smiles:
        return None
    try:
        from rdkit import Chem
        from rdkit.Chem.Draw import rdMolDraw2D
    except ImportError:
        return None
    mol = Chem.MolFromSmiles(smiles)
    if mol is None or mol.GetNumAtoms() == 0 or mol.GetNumAtoms() > 120:
        return None
    try:
        from rdkit.Chem import rdDepictor
        rdDepictor.SetPreferCoordGen(True)
        rdDepictor.Compute2DCoords(mol)
    except Exception:  # pragma: no cover
        pass
    w, h = size
    drawer = rdMolDraw2D.MolDraw2DCairo(w, h)
    opts = drawer.drawOptions()
    bc = tuple(c / 255 for c in hex_rgb(bond_color, (139, 101, 8)))
    lc = tuple(c / 255 for c in hex_rgb(label_color, (11, 61, 91)))
    opts.clearBackground = False
    opts.setBackgroundColour((1, 1, 1, 0))
    opts.bondLineWidth = line_width
    opts.scaleBondWidth = False
    opts.singleColourBonds = True
    opts.setSymbolColour(bc + (1,))
    opts.setAtomPalette({-1: lc, 6: bc, 1: lc})
    opts.minFontSize = max(14, int(min(w, h) * 0.045))
    opts.maxFontSize = max(30, int(min(w, h) * 0.08))
    opts.padding = 0.08
    opts.multipleBondOffset = 0.18
    drawer.DrawMolecule(mol)
    drawer.FinishDrawing()
    img = Image.open(io.BytesIO(drawer.GetDrawingText())).convert("RGBA")
    return img


def draw_structure_svg(smiles: str, bond_color: str = "#8B6508", label_color: str = "#0B3D5B",
                       size: tuple[int, int] = (520, 420)) -> str:
    """Scalable SVG of the structure for web pages ("" if RDKit is missing or the SMILES is bad)."""
    if not smiles:
        return ""
    try:
        from rdkit import Chem
        from rdkit.Chem.Draw import rdMolDraw2D
    except ImportError:
        return ""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None or mol.GetNumAtoms() == 0 or mol.GetNumAtoms() > 120:
        return ""
    drawer = rdMolDraw2D.MolDraw2DSVG(*size)
    opts = drawer.drawOptions()
    bc = tuple(c / 255 for c in hex_rgb(bond_color, (139, 101, 8)))
    lc = tuple(c / 255 for c in hex_rgb(label_color, (11, 61, 91)))
    opts.clearBackground = False
    opts.bondLineWidth = 3
    opts.singleColourBonds = True
    opts.setSymbolColour(bc + (1,))
    opts.setAtomPalette({-1: lc, 6: bc, 1: lc})
    drawer.DrawMolecule(mol)
    drawer.FinishDrawing()
    svg = drawer.GetDrawingText()
    svg = re.sub(r"<\?xml[^>]*>\s*", "", svg)
    return svg.replace("width='%dpx'" % size[0], "width='100%'").replace("height='%dpx'" % size[1], "")


def recolor_pubchem_png(img: Image.Image, color: str = "#0B3D5B") -> Image.Image:
    """PubChem PNGs are dark lines on white: make white transparent and tint the lines."""
    rgb = hex_rgb(color, (11, 61, 91))
    gray = img.convert("L")
    alpha = gray.point(lambda v: 255 - v if v < 235 else 0)
    out = Image.new("RGBA", img.size, rgb + (255,))
    out.putalpha(alpha)
    bbox = alpha.getbbox()
    return out.crop(bbox) if bbox else out


def structure_image(product: ProductData, lookup: ChemLookup | None, *, size=(900, 700),
                    bond_color="#8B6508", label_color="#0B3D5B", line_width: int = 4) -> Image.Image | None:
    img = draw_structure(product.smiles, size, bond_color, label_color, line_width)
    if img is None and lookup is not None and product.pubchem_cid:
        try:
            png = lookup.structure_png(product.pubchem_cid)
            if png is not None:
                img = recolor_pubchem_png(png, label_color)
        except Exception as exc:
            log.debug("PubChem structure image failed: %s", exc)
    if img is not None:
        bbox = img.getchannel("A").getbbox()
        if bbox:
            img = img.crop(bbox)
    return img


def save_structure(img: Image.Image, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG")
    return path


__all__ = ["ChemLookup", "ChemInfo", "formula_tokens", "pretty_formula", "cas_check", "draw_structure",
           "draw_structure_svg",
           "structure_image", "recolor_pubchem_png", "PUBCHEM_PAGE"]


# ============================================================ bonds as text
# (name, symbol, SMARTS). Order matters a little: acids before plain hydroxyls/carbonyls.
FUNCTIONAL_GROUPS = [
    ("carboxylic acid", "–COOH", "[CX3](=O)[OX2H1]"),
    ("carboxylate", "–COO⁻", "[CX3](=O)[OX1-]"),
    ("ester", "–COO–", "[#6][CX3](=O)[OX2H0][#6]"),
    ("amide", "–CONH–", "[NX3][CX3](=[OX1])"),
    ("aldehyde", "–CHO", "[CX3H1](=O)[#6,#1]"),
    ("ketone", "C=O", "[#6][CX3](=O)[#6]"),
    ("alcohol hydroxyl", "–OH", "[CX4][OX2H]"),
    ("phenol", "Ar–OH", "c[OX2H]"),
    ("ether", "–O–", "[OD2]([#6])[#6]"),
    ("primary amine", "–NH₂", "[NX3;H2;!$(NC=O)][#6]"),
    ("secondary amine", "–NH–", "[NX3;H1;!$(NC=O)]([#6])[#6]"),
    ("nitrile", "–C≡N", "[CX2]#[NX1]"),
    ("nitro", "–NO₂", "[$([NX3](=O)=O),$([NX3+](=O)[O-])]"),
    ("sulfonic acid", "–SO₃H", "[SX4](=O)(=O)[OX2H]"),
    ("sulfate / sulfonate", "–SO₃⁻", "[SX4](=O)(=O)[OX1-,OX2H0]"),
    ("phosphate", "–PO₄", "P(=O)(O)O"),
    ("thiol", "–SH", "[SX2H]"),
    ("alkene", "C=C", "[CX3]=[CX3]"),
    ("alkyne", "C≡C", "[CX2]#[CX2]"),
    ("aromatic ring", "Ar", "a1aaaaa1"),
    ("halide", "–X", "[#6][F,Cl,Br,I]"),
]


@dataclass
class BondInfo:
    single: int = 0
    single_h: int = 0  # single bonds to hydrogen (C–H, O–H, N–H)
    double: int = 0
    triple: int = 0
    aromatic: int = 0
    double_kinds: list[str] = field(default_factory=list)  # e.g. ["C=O ×3"]
    rings: int = 0
    aromatic_rings: int = 0
    groups: list[tuple[str, str, int]] = field(default_factory=list)  # (name, symbol, count)
    hbd: int = 0
    hba: int = 0
    rotatable: int = 0
    ionic: bool = False
    ions: list[str] = field(default_factory=list)
    water: int = 0  # waters of hydration in the SMILES

    @property
    def bond_line(self) -> str:
        parts = []
        if self.single:
            parts.append(f"{self.single} single" + (f" ({self.single_h} with H)" if self.single_h else ""))
        if self.double:
            kinds = f" ({', '.join(self.double_kinds)})" if self.double_kinds else ""
            parts.append(f"{self.double} double{kinds}")
        if self.triple:
            parts.append(f"{self.triple} triple")
        if self.aromatic:
            parts.append(f"{self.aromatic} aromatic")
        return ", ".join(parts)

    @property
    def groups_line(self) -> str:
        return ", ".join(f"{n} {name} ({sym})" if n > 1 else f"{name} ({sym})" for name, sym, n in self.groups)


def bond_info(smiles: str) -> BondInfo | None:
    """Count bonds, rings and functional groups from SMILES (needs RDKit). None if not possible."""
    if not smiles:
        return None
    try:
        from rdkit import Chem
        from rdkit.Chem import Lipinski, rdMolDescriptors
    except ImportError:
        return None
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    info = BondInfo()
    frags = Chem.GetMolFrags(mol, asMols=True)
    main = []
    for f in frags:
        if f.GetNumAtoms() == 1 and f.GetAtomWithIdx(0).GetSymbol() == "O" and f.GetAtomWithIdx(0).GetFormalCharge() == 0:
            info.water += 1
            continue
        main.append(f)
    charged = [f for f in main if Chem.GetFormalCharge(f) != 0]
    if len(main) > 1 and charged:
        info.ionic = True
        for f in charged:
            q = Chem.GetFormalCharge(f)
            sym = pretty_formula(re.sub(r"[+-]\d*$", "", rdMolDescriptors.CalcMolFormula(f)))
            sup = str(abs(q)).translate(str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")) if abs(q) > 1 else ""
            sym += sup + ("⁺" if q > 0 else "⁻")
            if sym not in info.ions:
                info.ions.append(sym)
    double_kinds: dict[str, int] = {}
    for f in main:
        fh = Chem.AddHs(f)
        for b in fh.GetBonds():
            t = b.GetBondType()
            if b.GetIsAromatic() or t == Chem.BondType.AROMATIC:
                info.aromatic += 1
            elif t == Chem.BondType.DOUBLE:
                info.double += 1
                a1, a2 = sorted([b.GetBeginAtom().GetSymbol(), b.GetEndAtom().GetSymbol()],
                                key=lambda s: (s == "O", s != "C", s))
                k = f"{a1}={a2}"
                double_kinds[k] = double_kinds.get(k, 0) + 1
            elif t == Chem.BondType.TRIPLE:
                info.triple += 1
            elif t == Chem.BondType.SINGLE:
                info.single += 1
                if "H" in (b.GetBeginAtom().GetSymbol(), b.GetEndAtom().GetSymbol()):
                    info.single_h += 1
        ri = f.GetRingInfo()
        info.rings += ri.NumRings()
        info.aromatic_rings += rdMolDescriptors.CalcNumAromaticRings(f)
        info.hbd += Lipinski.NumHDonors(f)
        info.hba += Lipinski.NumHAcceptors(f)
        info.rotatable += rdMolDescriptors.CalcNumRotatableBonds(f)
    info.double_kinds = [f"{k} ×{n}" if n > 1 else k for k, n in double_kinds.items()]
    used: set[int] = set()

    def organic(frag) -> bool:
        # A carbon bonded to C or H: skips carbonate, bicarbonate, cyanide and other inorganic ions.
        return any(a.GetSymbol() == "C" and (a.GetTotalNumHs() > 0 or any(n.GetSymbol() == "C" for n in a.GetNeighbors()))
                   for a in frag.GetAtoms())

    main_org = [f if organic(f) else None for f in main]
    for name, sym, smarts in FUNCTIONAL_GROUPS:
        patt = Chem.MolFromSmarts(smarts)
        if patt is None:
            continue
        count = 0
        for f_idx, f in enumerate(main_org):
            if f is None:
                continue
            for match in f.GetSubstructMatches(patt):
                key = hash((f_idx,) + tuple(sorted(match)))
                # skip a hydroxyl/carbonyl that is already part of an acid/ester/amide match
                if any(hash((f_idx, a)) in used for a in match if f.GetAtomWithIdx(a).GetSymbol() in "ON"):
                    continue
                count += 1
                for a in match:
                    if f.GetAtomWithIdx(a).GetSymbol() in "ON":
                        used.add(hash((f_idx, a)))
        if count:
            if name == "aromatic ring":
                count = info.aromatic_rings or count
            info.groups.append((name, sym, count))
    return info
