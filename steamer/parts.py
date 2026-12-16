"""`steamer parts`: what shapes each face master is made of, and the part catalog.

A *shape index* is the position of a shape element in document order of a
fixed-up master (`fixups.apply`, so Illustrator class styles are already
inline). `art/parts.toml` and the `keep` op in `art/recipes.toml` both select by
that index, so the indexing lives here and `redraw.py` imports it.

Outputs, all under sheets/:
  parts-<era>.tsv        one row per shape of every face master
  parts-map/<era>/*.png  the master with each shape's index drawn on it
"""

import re
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from xml.etree import ElementTree as ET

from . import palette
from .emoji import ROOT, subgroups
from .eras import catalog
from .fixups import SVG_NS, apply, own_fill, style

PARTS = ROOT / "art" / "parts.toml"
SHEETS = ROOT / "sheets"
BBOX_TOLERANCE = 0.5  # how far a parts.toml bbox may drift before lint complains

SHAPES = {
    f"{{{SVG_NS}}}{t}" for t in ("path", "circle", "ellipse", "polygon", "polyline", "rect", "line")
}
HIDDEN = {
    f"{{{SVG_NS}}}{t}" for t in ("defs", "clipPath", "mask", "symbol", "marker", "pattern")
}
PAINT_SERVERS = {f"{{{SVG_NS}}}{t}" for t in ("linearGradient", "radialGradient")}
URL_REF = re.compile(r"url\(#([^)]+)\)")
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
HEX = re.compile(r"#[0-9A-Fa-f]{6}")

FACE_SUBGROUPS = (
    "face-smiling", "face-affection", "face-tongue", "face-hand", "face-neutral-skeptical",
    "face-sleepy", "face-unwell", "face-hat", "face-glasses", "face-concerned", "face-negative",
    "face-costume", "cat-face", "monkey-face",
)

Box = tuple[float, float, float, float]


def shape_elements(root) -> list[ET.Element]:
    """Drawn shape elements under `root`, in document order.

    Art inside <defs>, <clipPath> and friends is skipped: it is never painted,
    and cutting a path another element clips with would dangle the reference.
    """
    out: list[ET.Element] = []

    def walk(el):
        for c in el:
            if c.tag in HIDDEN:
                continue
            if c.tag in SHAPES:
                out.append(c)
            walk(c)

    walk(root)
    return out


def shapes(text: str) -> list[ET.Element]:
    """Shape elements of a fixed-up master, in document order. Index = position here."""
    return shape_elements(ET.fromstring(text))


def decl(el, name: str) -> str | None:
    """A presentation property, from `style` or the attribute."""
    return style(el).get(name, el.get(name))


def drawn(root):
    """Every element under root that is painted: not inside <defs>, <clipPath> and friends."""
    for c in root:
        if c.tag in HIDDEN:
            continue
        yield c
        yield from drawn(c)


def _offset(stop) -> float:
    v = (decl(stop, "offset") or "0").strip()
    return float(v[:-1]) / 100 if v.endswith("%") else float(v)


def stops(grad, by_id) -> list[tuple[float, str, float]]:
    """(offset, colour, opacity) per stop, following xlink:href to the gradient that has them."""
    seen = set()
    while grad is not None and id(grad) not in seen:
        seen.add(id(grad))
        found = grad.findall(f"{{{SVG_NS}}}stop")
        if found:
            return [
                (_offset(s), decl(s, "stop-color") or "#000000", float(decl(s, "stop-opacity") or 1))
                for s in found
            ]
        href = grad.get(XLINK_HREF) or grad.get("href") or ""
        grad = by_id.get(href[1:]) if href.startswith("#") else None
    return []


def use_boxes(root) -> list[tuple[ET.Element, Box]]:
    """(use, box) per drawn <use> of a shape in <defs>: the shape's box at the use's own transform."""
    from picosvg.svg import from_element
    from picosvg.svg_transform import Affine2D

    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    found = []
    for el in drawn(root):
        href = el.get(XLINK_HREF) or el.get("href") or ""
        if el.tag != f"{{{SVG_NS}}}use" or (target := by_id.get(href[1:])) is None or target.tag not in SHAPES:
            continue
        p = from_element(target).as_path()
        if raw := el.get("transform"):
            p = p.apply_transform(Affine2D.fromstring(raw))
        b = p.bounding_box()
        found.append((el, (b.x, b.y, b.w, b.h)))
    return found


def _gradient(el, by_id):
    m = URL_REF.fullmatch((own_fill(el) or "").strip())
    grad = by_id.get(m.group(1)) if m else None
    return grad if grad is not None and grad.tag in PAINT_SERVERS else None


def flat(el, by_id) -> tuple[str | None, float]:
    """The colour and opacity `flatten` with `paint` and `opacity` would give the shape.

    A gradient gives its first stop when every stop is opaque, else its most opaque
    stop at its average opacity over the stop offsets. The shape's own `opacity`
    and `fill-opacity` multiply in. The colour is None for an inherited fill or one that is not hex.
    """
    alpha = 1.0
    grad = _gradient(el, by_id)
    if grad is not None:
        s = stops(grad, by_id)
        if not s:
            colour = None
        elif all(o >= 1 for _, _, o in s):
            colour = s[0][1]
        else:
            colour = max(s, key=lambda t: t[2])[1]  # the first of the most opaque
            pts, last = [(0.0, s[0][2])], 0.0
            for off, _, o in s:
                last = min(max(off, last), 1.0)
                pts.append((last, o))
            pts.append((1.0, s[-1][2]))
            alpha = sum((x2 - x1) * (a1 + a2) / 2 for (x1, a1), (x2, a2) in zip(pts, pts[1:]))
    else:
        colour = own_fill(el)
    for a in ("opacity", "fill-opacity"):
        alpha *= float(decl(el, a) or 1)
    colour = colour.strip().upper() if colour and HEX.fullmatch(colour.strip()) else None
    return colour, round(alpha, 2)


def _named(colour: str | None, key: str) -> str:
    if colour is None:
        return "-"
    if name := palette.name_of(colour, key):
        return f"= {name}"
    name, _, d = palette.nearest(colour, 1)[0]
    return f"≈ {name} ΔE {d:.1f}"


def describe(text: str, label: str, key: str = "") -> list[str]:
    """One line per shape of a fixed-up master, and per `<use>` copy: what each op would see.

    Columns: index, tag, own fill, what `flatten` does to it, box, id, nearest palette name.
    """
    root = ET.fromstring(text)
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    parent = {id(c): p for p in root.iter() for c in p}
    g = f"{{{SVG_NS}}}g"

    def group_alpha(el) -> float:
        a, p = 1.0, parent.get(id(el))
        while p is not None:
            if p.tag == g:
                a *= float(decl(p, "opacity") or 1)
            p = parent.get(id(p))
        return a

    def row(index: str, el, box: Box) -> list[str]:
        colour, alpha = flat(el, by_id)
        if alpha < 1:
            what = f"gone; paint {colour or '-'} opacity {alpha:.2f}"
        elif _gradient(el, by_id) is not None:
            what = colour or "-"
        else:
            what = "."
        if (ga := group_alpha(el)) < 1:
            what += f" (in group ×{round(ga, 2):g})"
        x, y, w, h = box
        return [
            index, el.tag.rpartition("}")[2], own_fill(el) or "-", what,
            f"[{x:.1f}, {y:.1f}, {w:.1f}, {h:.1f}]", el.get("id") or "-", _named(colour, key),
        ]

    els, uses = shape_elements(root), use_boxes(root)
    rows = [row(str(i), el, box) for i, (el, box) in enumerate(zip(els, boxes_of(root)))]
    rows += [row(f"u{i}", el, box) for i, (el, box) in enumerate(uses)]
    widths = [max((len(r[c]) for r in rows), default=0) for c in range(7)]
    lines = [f"{label}  {len(els)} shapes, {len(uses)} <use>"]
    lines += ["  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip() for r in rows]
    return lines


def paths_of(root):
    """(element, SVGPath in user units, the element's accumulated transform) per drawn shape."""
    from picosvg.svg import from_element
    from picosvg.svg_transform import Affine2D

    out = []

    def walk(el, txf):
        for c in el:
            if c.tag in HIDDEN:
                continue
            t = txf
            if raw := c.get("transform"):
                t = Affine2D.compose_ltr((Affine2D.fromstring(raw), txf))
            if c.tag in SHAPES:
                p = from_element(c).as_path()
                out.append((c, p.apply_transform(t) if t != Affine2D.identity() else p, t))
            walk(c, t)

    start = Affine2D.identity()
    if raw := root.get("transform"):
        start = Affine2D.fromstring(raw)
    walk(root, start)
    return out


def boxes_of(root) -> list[Box]:
    """(x, y, w, h) per drawn shape under `root`, in the same order as `shape_elements()`."""
    return [(b.x, b.y, b.w, b.h) for b in (p.bounding_box() for _, p, _ in paths_of(root))]


def shape_boxes(text: str) -> list[Box]:
    """(x, y, w, h) per shape, in the same order as `shapes()`."""
    return boxes_of(ET.fromstring(text))


def union_box(boxes) -> Box:
    """The box containing every box; (0, 0, 0, 0) when there are none."""
    boxes = list(boxes)
    if not boxes:
        return (0.0, 0.0, 0.0, 0.0)
    x = min(b[0] for b in boxes)
    y = min(b[1] for b in boxes)
    return (x, y, max(b[0] + b[2] for b in boxes) - x, max(b[1] + b[3] for b in boxes) - y)


def expand_keep(spec, n: int, where: str = "keep") -> list[int]:
    """`[0, 1, [45, 46]]` → sorted indices; ranges are inclusive."""
    out: set[int] = set()
    for item in spec:
        if isinstance(item, int) and not isinstance(item, bool):
            span = [item]
        elif (
            isinstance(item, (list, tuple))
            and len(item) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in item)
        ):
            span = list(range(item[0], item[1] + 1))
        else:
            raise ValueError(f"{where}: bad keep entry {item!r} (want an int or [first, last])")
        for i in span:
            if not 0 <= i < n:
                raise ValueError(f"{where}: keep index {i} but master has {n} shapes")
            out.add(i)
    return sorted(out)


@cache
def master_text(era: str, src: str) -> str:
    """A master after fixups; this is the text every shape index is counted against."""
    path = catalog()[era].master(src)
    if path is None:
        raise ValueError(f"{era}:{src} is not in the era index")
    return apply(path.read_text(encoding="utf-8"))[0]


def face_keys(era: str) -> list[str]:
    """Face-subgroup keys with a vector master in this era, in emoji-test order."""
    idx, sg = catalog()[era].index(), subgroups()
    return [
        e.key
        for name in FACE_SUBGROUPS
        for e in sg[name]
        if idx.get(e.key, {}).get("format") == "svg" and "alias_of" not in idx.get(e.key, {})
    ]


# ── the part catalog ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Part:
    name: str
    era: str
    src: str
    keep: tuple
    bbox: Box
    why: str


def load_parts(path: Path = PARTS) -> dict[str, Part]:
    if not path.exists():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8")).get("part", {})
    out = {}
    for name, t in data.items():
        era, _, src = t.get("from", "").partition(":")
        out[name] = Part(
            name=name,
            era=era,
            src=src,
            keep=tuple(t.get("keep", ())),
            bbox=tuple(float(v) for v in t.get("bbox", (0, 0, 0, 0))),
            why=t.get("why", ""),
        )
    return out


def part_box(p: Part) -> Box:
    """The bounding box of a part's kept shapes, measured now."""
    text = master_text(p.era, p.src)
    boxes = shape_boxes(text)
    idx = expand_keep(p.keep, len(boxes), f"parts.toml [{p.name}]")
    return union_box(boxes[i] for i in idx)


def lint(parts: dict[str, Part] | None = None) -> list[str]:
    """Catch index drift: a part whose kept shapes no longer sit where it says."""
    errs = []
    eras = catalog()
    for name, p in (load_parts() if parts is None else parts).items():
        where = f"parts.toml [{name}]"
        if p.era not in eras:
            errs.append(f"{where}: unknown donor era {p.era!r}")
            continue
        if p.src not in eras[p.era].index():
            errs.append(f"{where}: donor {p.era}:{p.src} not in the era index")
            continue
        if not p.keep:
            errs.append(f"{where}: missing keep")
            continue
        if not p.why:
            errs.append(f"{where}: missing why")
        try:
            box = part_box(p)
        except ValueError as e:
            errs.append(f"{where}: {e}".replace(f"{where}: {where}: ", f"{where}: "))
            continue
        if len(p.bbox) != 4:
            errs.append(f"{where}: bbox must be [x, y, w, h]")
        elif any(abs(a - b) > BBOX_TOLERANCE for a, b in zip(box, p.bbox)):
            got = " ".join(f"{v:.1f}" for v in box)
            want = " ".join(f"{v:.1f}" for v in p.bbox)
            errs.append(f"{where}: shapes moved — bbox is {got}, parts.toml says {want}")
    return errs


# ── reports ──────────────────────────────────────────────────────────────────


def inventory(era: str, keys: list[str] | None = None) -> list[list[str]]:
    rows = []
    wanted = keys or face_keys(era)
    for key in wanted:
        text = master_text(era, key)
        for i, (el, box) in enumerate(zip(shapes(text), shape_boxes(text))):
            x, y, w, h = box
            rows.append([
                key, str(i), own_fill(el) or "-",
                f"{x:.1f}", f"{y:.1f}", f"{w:.1f}", f"{h:.1f}", f"{w * h:.0f}",
            ])
    return rows


def _tsv(path: Path, columns: list[str], rows: list[list[str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\t".join(columns) + "\n" + "".join("\t".join(r) + "\n" for r in rows), encoding="utf-8"
    )
    return path


def inventory_tsv(era: str, keys: list[str] | None = None, out_dir: Path = SHEETS, log=print) -> Path:
    rows = inventory(era, keys)
    p = _tsv(
        out_dir / f"parts-{era}.tsv",
        ["key", "index", "fill", "x", "y", "w", "h", "area"],
        rows,
    )
    log(f"{p.relative_to(ROOT)}: {len(rows)} shapes")
    return p


def viewbox_of(root) -> Box:
    vb = root.get("viewBox", "0 0 128 128").replace(",", " ").split()
    return tuple(float(v) for v in vb[:4])  # type: ignore[return-value]


def map_png(era: str, key: str, out: Path, size: int = 384) -> Path:
    """The master at `size` px with every shape's index drawn at its box centre."""
    from PIL import Image, ImageDraw

    from .fetch import rasterize
    from .sheets import _font

    text = master_text(era, key)
    out.parent.mkdir(parents=True, exist_ok=True)
    art = rasterize(text, size)
    im = Image.new("RGBA", art.size, "white")
    im.alpha_composite(art)
    d = ImageDraw.Draw(im)
    vx, vy, vw, vh = viewbox_of(ET.fromstring(text))
    font = _font(max(11, size // 24))
    for i, (x, y, w, h) in enumerate(shape_boxes(text)):
        cx = (x + w / 2 - vx) / (vw or 1) * size
        cy = (y + h / 2 - vy) / (vh or 1) * size
        d.text(
            (cx, cy), str(i), fill="#C2185B", font=font, anchor="mm",
            stroke_width=3, stroke_fill="white",
        )
    im.convert("RGB").save(out, optimize=True)
    return out


def maps(era: str, keys: list[str] | None = None, out_dir: Path = SHEETS, log=print) -> list[Path]:
    written = [
        map_png(era, key, out_dir / "parts-map" / era / f"{key}.png")
        for key in (keys or face_keys(era))
    ]
    if written:
        log(f"wrote {len(written)} maps to {written[0].parent.relative_to(ROOT)}/")
    return written
