"""Make old upstream SVGs acceptable to picosvg/nanoemoji.

Each fixup returns the new text, or None when it doesn't apply; the names of
the ones that ran go into art/PROVENANCE.tsv.
"""

import re
from xml.etree import ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

_RULE_RE = re.compile(r"([^{}]+)\{([^}]*)\}")


def _q(tag: str) -> str:
    return f"{{{SVG_NS}}}{tag}"


def style(el) -> dict[str, str]:
    """`style="fill:#aaa;opacity:1"` → {"fill": "#aaa", "opacity": "1"}."""
    return {
        k.strip(): v.strip()
        for k, v in (d.split(":", 1) for d in el.get("style", "").split(";") if ":" in d)
    }


def set_style(el, decls: dict[str, str]) -> None:
    el.set("style", ";".join(f"{k}:{v}" for k, v in decls.items()))


def own_fill(el) -> str | None:
    """The element's own fill, from `style` or the attribute; None when inherited."""
    return style(el).get("fill", el.get("fill"))


def set_fill(el, colour: str) -> None:
    """Set the element's own fill where it declares it: in `style` when that has one, else the attribute."""
    decls = style(el)
    if "fill" in decls:
        decls["fill"] = colour
        set_style(el, decls)
    else:
        el.set("fill", colour)


PAINT = ("fill", "stroke", "stop-color")


def recolor(root, mapping: dict[str, str]) -> int:
    """Repaint every fill, stroke and stop-color that is a key of `mapping` (any case); returns how many."""
    mapping = {k.lower(): v for k, v in mapping.items()}
    n = 0
    for el in root.iter():
        for attr in PAINT:
            if (v := el.get(attr)) and v.lower() in mapping:
                el.set(attr, mapping[v.lower()])
                n += 1
        decls = style(el)
        hits = 0
        for attr in PAINT:
            if (v := decls.get(attr)) and v.lower() in mapping:
                decls[attr] = mapping[v.lower()]
                hits += 1
        if hits:
            set_style(el, decls)
            n += hits
    return n


def inline_css(text: str) -> str | None:
    """Illustrator exports put fills in `<style>.st0{fill:#FCC21B}`; inline them."""
    if "<style" not in text:
        return None
    root = ET.fromstring(text)
    rules: dict[str, dict[str, str]] = {}
    for style in root.iter(_q("style")):
        for sel, body in _RULE_RE.findall(style.text or ""):
            decls = dict(
                (p.strip(), v.strip())
                for p, v in (d.split(":", 1) for d in body.split(";") if ":" in d)
            )
            for s in sel.split(","):
                s = s.strip()
                if s.startswith("."):
                    rules.setdefault(s[1:], {}).update(decls)
    for el in root.iter():
        classes = el.attrib.pop("class", "").split()
        for c in classes:
            for prop, val in rules.get(c, {}).items():
                el.attrib.setdefault(prop, val)  # attributes on the element win
    for parent in root.iter():
        for child in list(parent):
            if child.tag == _q("style"):
                parent.remove(child)
    return ET.tostring(root, encoding="unicode")


def _num(v: float) -> str:
    return f"{round(v, 4):g}"


def outline_svg_fonts(text: str) -> str | None:
    """Illustrator embeds an SVG font for live text (7.1 📆's date); draw its glyphs as paths.

    Each `<text>` set in an embedded font becomes a `<g>` with the text's transform
    and one path per character; the `<font>` itself is left for `drop_unsupported`.
    """
    if "<font" not in text or "<text" not in text:
        return None
    root = ET.fromstring(text)
    fonts = {}
    for font in root.iter(_q("font")):
        face = font.find(_q("font-face"))
        if face is None:
            continue
        default = float(font.get("horiz-adv-x", 0))
        glyphs = {
            g.get("unicode"): (g.get("d", ""), float(g.get("horiz-adv-x", default)))
            for g in font.iter(_q("glyph"))
            if g.get("unicode")
        }
        fonts[face.get("font-family")] = (float(face.get("units-per-em", 1000)), glyphs)

    def family(el) -> str:
        return style(el).get("font-family", el.get("font-family", "")).strip("'\" ")

    texts = [
        (parent, i, el)
        for parent in root.iter()
        for i, el in enumerate(parent)
        if el.tag == _q("text") and family(el) in fonts
    ]
    for parent, i, el in texts:
        decls = style(el)
        upm, glyphs = fonts[family(el)]
        size = float(decls.get("font-size", el.get("font-size", "16")).removesuffix("px"))
        fill = decls.get("fill", el.get("fill", "#000000"))
        s, pen = size / upm, 0.0
        g = ET.Element(_q("g"))
        if tf := el.get("transform"):
            g.set("transform", tf)
        for ch in "".join(el.itertext()).strip():
            if ch not in glyphs:
                pen += 0.25 * size
                continue
            d, adv = glyphs[ch]
            if d:
                ET.SubElement(
                    g,
                    _q("path"),
                    {"d": d, "transform": f"translate({_num(pen)},0) scale({_num(s)},{_num(-s)})", "fill": fill},
                )
            pen += adv * s
        parent.remove(el)
        parent.insert(i, g)
    return ET.tostring(root, encoding="unicode") if texts else None


def drop_unsupported(text: str) -> str | None:
    """Remove `<image>`, `<font>` and `<text>`; nanoemoji can't use them."""
    root = ET.fromstring(text)
    dropped = False
    for parent in root.iter():
        for child in list(parent):
            if child.tag in (_q("image"), _q("font"), _q("text")):
                parent.remove(child)
                dropped = True
    return ET.tostring(root, encoding="unicode") if dropped else None


FIXUPS = [inline_css, outline_svg_fonts, drop_unsupported]


def apply(text: str) -> tuple[str, list[str]]:
    applied = []
    for fix in FIXUPS:
        if (new := fix(text)) is not None:
            text, applied = new, applied + [fix.__name__]
    return text, applied


def picosvg_ok(text: str) -> str | None:
    """None if picosvg accepts the SVG, else the error."""
    from picosvg.svg import SVG

    try:
        SVG.fromstring(text).topicosvg()
        return None
    except Exception as e:  # picosvg raises plain ValueErrors
        return f"{type(e).__name__}: {e}"[:300]
