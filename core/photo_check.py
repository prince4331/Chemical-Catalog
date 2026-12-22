"""Free checks that a found photo can really be the product, before it goes into an ad.

The colour check compares the photo with the product's known appearance: baking powder is white, so a
photo full of brown (cocoa) powder is refused, whatever its tags say.
"""
from __future__ import annotations

import colorsys
import logging
import re
from pathlib import Path

from PIL import Image, ImageOps

log = logging.getLogger("catalog_factory.photos")

# colour word in the appearance text -> colour family
COLOUR_WORDS = {
    "white": "white", "off-white": "white", "offwhite": "white", "cream": "white", "ivory": "white",
    "yellow": "yellow", "yellowish": "yellow", "lemon": "yellow", "golden": "golden", "gold": "golden",
    "amber": "golden", "orange": "orange", "red": "red", "reddish": "red", "crimson": "red",
    "pink": "pink", "purple": "purple", "violet": "purple", "blue": "blue", "bluish": "blue",
    "green": "green", "greenish": "green", "brown": "brown", "brownish": "brown", "tan": "brown",
    "black": "black", "grey": "grey", "gray": "grey",
}
# words that make colour meaningless for a photo (a clear liquid takes any colour from its background)
NO_COLOUR = ("colourless", "colorless", "clear", "transparent")
# hue ranges in degrees for coloured families
HUES = {
    "red": [(345, 360), (0, 15)], "orange": [(15, 42)], "yellow": [(40, 70)], "golden": [(30, 58)],
    "green": [(70, 170)], "blue": [(170, 260)], "purple": [(260, 300)], "pink": [(300, 350), (0, 10)],
    "brown": [(0, 45)],
}


def expected_colours(appearance: str) -> set[str]:
    """The colour families the product can show: "White to off-white powder" -> {"white"};
    an empty set means "don't check" (no colour said, or a clear / colourless product)."""
    text = (appearance or "").lower()
    if not text or any(w in text for w in NO_COLOUR):
        return set()
    # a liquid in a bottle takes its colour from the glass, the label and the background (an amber oil in a
    # green-leaf scene): only powders and solids, which fill the frame, are colour-checked
    if re.search(r"\b(liquid|oil|solution|syrup|emulsion|gel|lotion)\b", text):
        return set()
    text = text.replace("off white", "off-white")
    return {COLOUR_WORDS[w] for w in re.findall(r"[a-z]+(?:-[a-z]+)?", text) if w in COLOUR_WORDS}


def _pixels(path: Path) -> list[tuple[float, float, float]]:
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((160, 160))
    w, h = img.size
    img = img.crop((int(w * 0.15), int(h * 0.15), int(w * 0.85), int(h * 0.85)))  # the middle: the product
    return [colorsys.rgb_to_hsv(r / 255, g / 255, b / 255) for r, g, b in (img.get_flattened_data() if hasattr(img, 'get_flattened_data') else img.getdata())]


def _share(px: list, test) -> float:
    return sum(1 for p in px if test(*p)) / max(len(px), 1)


def _in_hues(h: float, ranges: list[tuple[int, int]]) -> bool:
    deg = h * 360
    return any(a <= deg < b for a, b in ranges)


def colour_matches(path: str | Path, appearance: str) -> tuple[bool, str]:
    """(ok, reason). Refuses a photo whose middle is mostly a colour the product can't have."""
    want = expected_colours(appearance)
    if not want:
        return True, ""
    try:
        px = _pixels(Path(path))
    except Exception as exc:
        log.debug("Colour check skipped for %s: %s", path, exc)
        return True, ""
    strong = _share(px, lambda h, s, v: s > 0.35 and v > 0.10)      # clearly coloured pixels (cocoa brown too)
    light = _share(px, lambda h, s, v: s < 0.22 and v > 0.70)       # white / pale pixels
    # grey or dark backgrounds (slate, shadows) say nothing: compare coloured against white only
    coloured_vs_white = strong / max(strong + light, 1e-6)
    reasons = []
    for colour in want:
        if colour == "white":
            if coloured_vs_white < 0.60 and light >= 0.08:
                return True, ""
            reasons.append(f"more coloured than white ({strong:.0%} coloured, {light:.0%} white), "
                           "but the product is white")
        elif colour == "black":
            if _share(px, lambda h, s, v: v < 0.25) >= 0.12:
                return True, ""
            reasons.append("no dark area, product is black")
        elif colour == "grey":
            if strong < 0.45:
                return True, ""
            reasons.append("mostly coloured, product is grey")
        else:
            ranges = HUES[colour]
            if colour == "brown":
                hit = _share(px, lambda h, s, v: s > 0.30 and 0.15 < v < 0.75 and _in_hues(h, ranges))
            else:
                hit = _share(px, lambda h, s, v: s > 0.30 and v > 0.25 and _in_hues(h, ranges))
            if hit >= 0.08:
                return True, ""
            reasons.append(f"hardly any {colour} ({hit:.0%})")
    return False, "; ".join(reasons)
