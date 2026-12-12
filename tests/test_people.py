"""People recipes: no eyebrow layer survives, and no skin or hair colour is a near miss of the 7.1 palette.

The 7.1 people have no eyebrows and one skin, shade and hair colour per tone
(`[tone.*]` in art/palette.toml). A derived person that keeps a newer master's
slightly different yellow or brown, or its eyebrows, is the seam this catches.
Each part of a recipe is checked after its own ops, before composition.
"""

import re
from xml.etree import ElementTree as ET

from steamer import palette, redraw
from steamer.emoji import by_key
from steamer.eras import catalog
from steamer.fixups import apply

SLOTS = ("skin", "skin-shade", "hair")
NEAR = 12  # RGB distance under which a colour reads as a drifted spelling of a palette colour

# Colours near a 7.1 skin or hair colour that are something else in that drawing, by recipe table.
NOT_SKIN: dict[str, set[str]] = {
    **dict.fromkeys(("1f9d1_200d_2696", "1f468_200d_2696", "1f469_200d_2696"), {"#995F33"}),  # the gavel
    **dict.fromkeys(("1f9d1_200d_2708", "1f468_200d_2708", "1f469_200d_2708"), {"#303030"}),  # the cap's visor
    **dict.fromkeys(("1f9b9", "1f9b9_200d_2642", "1f9b9_200d_2640"), {"#1F1D1B"}),  # the mask and suit
    **dict.fromkeys(("1f9de", "1f9de_200d_2642", "1f9de_200d_2640"), {"#FEBC12"}),  # the genie's gold
    "1f9d9": {"#754C3F"},  # the staff
    "1f3c4": {"#BC9671"},  # the board's stripes
    "1f3cb": {"#2F3030"},  # the weights
    "1f9db_200d_2640": {"#3A3233"},  # the cloak
    "1fac8": {"#6D4C40", "#6E4B41"},  # fur, on a creature with no skin tones
}


def _rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def _far(c: str, wanted: list[str]) -> bool:
    r = _rgb(c)
    return all(sum((a - b) ** 2 for a, b in zip(r, _rgb(w))) > NEAR**2 for w in wanted)


def _painted(part, n: int) -> str:
    """Part n of a recipe (0: the donor, else a layer) after its own ops, as `transform` and `_compose` run them."""
    era, src, keep = redraw.source(part) if n else (part.era, part.src, part.keep)
    text, _ = apply(catalog()[era].master(src).read_text(encoding="utf-8"))
    root = ET.fromstring(text)
    if not n:
        redraw._paint(root, part, src)
    else:
        numbered = redraw.shape_elements(root)
        if keep:
            redraw._keep(root, keep, src)
        if part.part and part.keep:
            redraw._keep(root, part.keep, src)
        redraw._paint(root, part, src, skip_keep=True, numbered=numbered)
    return ET.tostring(root, encoding="unicode")


def problems() -> list[str]:
    p, keys, out = palette.load(), by_key(), set()
    for rid, r in redraw.load().items():
        e = keys[r.key]
        if not (e.subgroup.startswith("person") or e.subgroup == "family"):
            continue
        tones = [c for c in r.key.split("_") if c in palette.TONE_IDS] or ["base"]
        allowed = set().union(*(p.owners.get(level, {}) for level in (*tones, "global")))
        wanted = [p.names[f"{s}.{t}"] for t in tones for s in SLOTS if f"{s}.{t}" in p.names]
        table = r.family or rid
        for n, part in enumerate((r, *r.add)):
            svg = _painted(part, n)
            if re.search(r'id="[^"]*eyebrow', svg):
                out.add(f"{table}: an eyebrow layer survives ({rid})")
            for c in palette.colours(svg):
                if c not in allowed and c not in NOT_SKIN.get(table, ()) and not _far(c, wanted):
                    out.add(f"{table}: {c} is near a 7.1 skin or hair colour but is not one ({tones[0]})")
    return sorted(out)


def test_people_recipes_have_no_eyebrows_and_only_7_1_skin_and_hair():
    found = problems()
    assert not found, f"{len(found)} problems:\n" + "\n".join(found[:60])
