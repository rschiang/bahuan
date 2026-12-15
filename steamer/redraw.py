"""`steamer redraw`: derive art from upstream masters by recolouring and recombining.

art/derived/emoji_u<key>.svg is generated (git-ignored) from art/recipes.toml.
A recipe marked `draft = true` lands in art/derived/draft/ instead, which
materialize.py does not look at, so drafts never reach the font until
`steamer approve` clears the flag.
Hand-authored art still goes in art/fixes/ and wins over a recipe.
"""

import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from xml.etree import ElementTree as ET

from . import palette
from .emoji import ROOT, by_key, key_from_filename, toned
from .eras import catalog
from .fixups import SVG_NS, apply, own_fill, picosvg_ok, recolor, set_fill, set_style, style
from .parts import (
    BBOX_TOLERANCE,
    HIDDEN,
    SHAPES,
    Box,
    boxes_of,
    expand_keep,
    load_parts,
    master_text,
    paths_of,
    shape_elements,
    shapes,
    union_box,
    viewbox_of,
)

RECIPES = ROOT / "art" / "recipes.toml"
DERIVED = ROOT / "art" / "derived"
DRAFT = DERIVED / "draft"
DERIVED_PNG = DERIVED / "png"
FIXES = ROOT / "art" / "fixes"

HEX = re.compile(r"#[0-9A-Fa-f]{6}")
VARIANT = re.compile(r"[a-z0-9-]+")
URL_REF = re.compile(r"url\(#([^)]+)\)")
URL_KEY = re.compile(r"url\(#([^)\s]+)\)")
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
PAINT_SERVERS = {f"{{{SVG_NS}}}{t}" for t in ("linearGradient", "radialGradient")}
STROKE_PROPS = ("fill", "stroke", "stroke-width", "stroke-dasharray", "stroke-linecap")
GEOMETRY = ("cx", "cy", "r", "rx", "ry", "x", "y", "width", "height", "points", "x1", "y1", "x2", "y2")
CANVAS = 128
CANVAS_SLACK = 0.5  # 7.1 masters themselves sit up to 0.2 outside
PREVIEWS = (72, 144)  # px: contact sheets and the gallery's look-alike test; the gallery's 2x tiles


@dataclass(frozen=True)
class Layer:
    """A master, or a named part of one, drawn on top of the donor.

    `keep` selects shapes by index; with `part` set it selects among the part's
    own shapes instead, so `part = "eyes.wide", keep = [0]` is one lens.
    Placement puts the layer's bounding-box centre at `at` in the 128x128
    canvas, scaled, rotated and mirrored about that centre.
    """

    era: str = ""
    src: str = ""
    part: str = ""
    keep: tuple = ()
    recolor: dict[str, str] = field(default_factory=dict)
    drop: tuple[str, ...] = ()
    fill: str = ""
    subpath: int | None = None  # keep only this subpath of each <path>
    scale: float = 1.0
    at: tuple[float, float] | None = None  # target centre, canvas units
    rotate: float = 0.0  # degrees, clockwise
    mirror: bool = False  # flip horizontally
    outline: "Outline | None" = None  # draw the shapes as strokes instead of fills
    flatten: bool = False  # gradients become their first stop; translucent overlays go
    cut: tuple[Box, ...] = ()  # delete the shapes whose bounding box is one of these
    paint: dict[int, str] = field(default_factory=dict)  # fill shape N of the master
    stroke: "Stroke | None" = None  # add a stroke around the shapes, keeping their fill
    strip: tuple[str, ...] = ()  # delete the elements whose id contains one of these
    tones: str = ""  # a [tones.*] table: a skin-tone member takes this master's toned twin and the table's ops
    retone: str = ""  # a [tones.*] table: a skin-tone member recolours this same master by the table
    second: bool = False  # in a `pair` recipe: follows the second person's tone
    shared: frozenset = frozenset()  # recolor keys that came from a tones table, not from the recipe
    clip: tuple | None = None  # [x, y, w, h] in the master's own coordinates: only what lies inside stays
    spare: tuple[int, ...] = ()  # shapes `flatten` leaves as drawn, gradient and opacity included
    trim: float | None = None  # clip the layer's shapes to its own silhouette shrunk by this much
    opacity: dict[int, float] = field(default_factory=dict)  # opacity of shape N of the master, 0 to 1


@dataclass(frozen=True)
class Recipe:
    key: str
    era: str  # donor era id, from "era:key"
    src: str  # donor key
    why: str
    keep: tuple = ()  # shape indices to keep: ints and inclusive [first, last] pairs
    recolor: dict[str, str] = field(default_factory=dict)  # "#rrggbb" → "#rrggbb"
    drop: tuple[str, ...] = ()  # delete elements with this fill
    fill: str = ""  # fill for elements with none
    subpath: int | None = None  # keep only this subpath of each <path>
    scale: float = 1.0
    at: tuple[float, float] | None = None  # target centre, canvas units
    rotate: float = 0.0  # degrees, clockwise
    mirror: bool = False  # flip horizontally
    outline: "Outline | None" = None  # draw the shapes as strokes instead of fills
    add: tuple[Layer, ...] = ()  # masters drawn on top, in order
    draft: bool = False  # keep out of the font until `steamer approve`
    overflow: bool = False  # drawn past the canvas on purpose; lint asks for it to be said
    family: str = ""  # the base key a skin-tone member was expanded from (the base carries its own)
    flatten: bool = False  # gradients become their first stop; translucent overlays go
    cut: tuple[Box, ...] = ()  # delete the shapes whose bounding box is one of these
    paint: dict[int, str] = field(default_factory=dict)  # fill shape N of the master
    stroke: "Stroke | None" = None  # add a stroke around the shapes, keeping their fill
    trim: float | None = None  # clip everything to the silhouette shrunk by this much
    variant: str = ""  # one of several candidate drawings of `key`, from a `["key@name"]` table
    strip: tuple[str, ...] = ()  # delete the elements whose id contains one of these
    tones: str = ""  # a [tones.*] table: a skin-tone member takes the donor's toned twin and the table's ops
    retone: str = ""  # a [tones.*] table: a skin-tone member recolours the same donor by the table
    pair: str = ""  # two people: the ZWJ spelling whose first and last codepoints take the two tones
    second: bool = False  # in a `pair` recipe: follows the second person's tone
    shared: frozenset = frozenset()  # recolor keys that came from a tones table, not from the recipe
    clip: tuple | None = None  # [x, y, w, h] in the master's own coordinates: only what lies inside stays
    spare: tuple[int, ...] = ()  # shapes `flatten` leaves as drawn, gradient and opacity included
    opacity: dict[int, float] = field(default_factory=dict)  # opacity of shape N of the master, 0 to 1

    @property
    def id(self) -> str:
        """`key`, or `key@variant`: what files and the recipes dict are named by."""
        return f"{self.key}@{self.variant}" if self.variant else self.key


@dataclass(frozen=True)
class Outline:
    """Shapes drawn as an unfilled, round-capped stroke; `dash` is on/off lengths."""

    color: str
    width: float
    dash: tuple[float, ...] = ()


@dataclass(frozen=True)
class Stroke:
    """A stroke added around shapes, their fill kept; `on` limits it to shapes of these fills."""

    color: str
    width: float
    on: tuple[str, ...] = ()


def _colour(v: str, key: str) -> str:
    """A recipe colour as hex: palette names resolve to the colour the era draws."""
    try:
        return palette.resolve(v)
    except ValueError as e:
        raise ValueError(f"recipes.toml [{key}]: {e}") from None


def _recolor(t: dict, key: str) -> dict[str, str]:
    return {k: _colour(v, key) for k, v in t.get("recolor", {}).items()}


def _fill(t: dict, key: str) -> str:
    return _colour(t["fill"], key) if t.get("fill") else ""


def _outline(t, key: str) -> Outline | None:
    if t is None:
        return None
    c = t.get("color", "")
    return Outline(
        _colour(c, key) if c and isinstance(c, str) else c, t.get("width", 0), tuple(t.get("dash", ()))
    )


def _stroke(t, key: str) -> Stroke | None:
    if t is None:
        return None
    return Stroke(
        _colour(t.get("color", ""), key),
        t.get("width", 0),
        tuple(_colour(c, key) for c in t.get("on", ())),
    )


def _paint_map(t: dict, key: str) -> dict[int, str]:
    out = {}
    for k, v in t.get("paint", {}).items():
        try:
            out[int(k)] = _colour(v, key)
        except ValueError:
            raise ValueError(f"recipes.toml [{key}]: paint key {k!r} is not a shape index") from None
    return out


def _opacity_map(t: dict, key: str) -> dict[int, float]:
    out = {}
    for k, v in t.get("opacity", {}).items():
        try:
            out[int(k)] = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"recipes.toml [{key}]: opacity {k!r} = {v!r} is not a shape index and a number") from None
    return out


def _cut(t: dict) -> tuple:
    return tuple(tuple(b) if isinstance(b, list) else b for b in t.get("cut", ()))


def _clip(t: dict) -> tuple | None:
    return tuple(t["clip"]) if isinstance(t.get("clip"), list) else t.get("clip")


def _at(v) -> tuple[float, float] | None:
    return (float(v[0]), float(v[1])) if v is not None else None


def _layer(t: dict, key: str) -> Layer:
    era, _, src = t.get("from", "").partition(":")
    return Layer(
        era=era,
        src=src,
        part=t.get("part", ""),
        keep=tuple(t.get("keep", ())),
        recolor=_recolor(t, key),
        drop=tuple(t.get("drop", ())),
        fill=_fill(t, key),
        subpath=t.get("subpath"),
        scale=float(t.get("scale", 1.0)),
        at=_at(t.get("at")),
        rotate=float(t.get("rotate", 0.0)),
        mirror=bool(t.get("mirror", False)),
        outline=_outline(t.get("outline"), key),
        flatten=bool(t.get("flatten", False)),
        cut=_cut(t),
        paint=_paint_map(t, key),
        stroke=_stroke(t.get("stroke"), key),
        strip=tuple(t.get("strip", ())),
        tones=t.get("tones", ""),
        retone=t.get("retone", ""),
        second=bool(t.get("second", False)),
        clip=_clip(t),
        spare=tuple(t.get("spare", ())),
        trim=float(t["trim"]) if "trim" in t else None,
        opacity=_opacity_map(t, key),
    )


def _recipe(key: str, t: dict) -> Recipe:
    era, _, src = t.get("from", "").partition(":")
    return Recipe(
        key=key,
        era=era,
        src=src,
        why=t.get("why", ""),
        keep=tuple(t.get("keep", ())),
        recolor=_recolor(t, key),
        drop=tuple(t.get("drop", ())),
        fill=_fill(t, key),
        subpath=t.get("subpath"),
        scale=float(t.get("scale", 1.0)),
        at=_at(t.get("at")),
        rotate=float(t.get("rotate", 0.0)),
        mirror=bool(t.get("mirror", False)),
        outline=_outline(t.get("outline"), key),
        add=tuple(_layer(x, key) for x in t.get("add", ())),
        draft=t.get("draft", False),
        overflow=t.get("overflow", False),
        flatten=bool(t.get("flatten", False)),
        cut=_cut(t),
        paint=_paint_map(t, key),
        stroke=_stroke(t.get("stroke"), key),
        trim=float(t["trim"]) if "trim" in t else None,
        strip=tuple(t.get("strip", ())),
        tones=t.get("tones", ""),
        retone=t.get("retone", ""),
        pair=key.partition("@")[0] if t.get("pair") is True else t.get("pair", ""),
        second=bool(t.get("second", False)),
        clip=_clip(t),
        spare=tuple(t.get("spare", ())),
        opacity=_opacity_map(t, key),
    )


def pair_key(key: str, pair: str, t1: str, t2: str) -> str:
    """The emoji of a two-person drawing whose first person has tone t1 and whose second has t2.

    `pair` is the ZWJ spelling of the two people (`1f469_200d_1f91d_200d_1f468` for `1f46b`):
    its first and last codepoints take the tones. When both match and the emoji has a
    shorter spelling of its own, that one is toned instead (`1f46b_1f3fb`, `1f46f_1f3fb_200d_2642`).
    """
    if t1 == t2 and pair != key:
        return toned(key, t1)
    cps = pair.split("_")
    return "_".join([cps[0], t1, *cps[1:], t2])


def _toned(part, tone: str, tables: dict, where: str, tone2: str | None = None):
    """A recipe or layer as one skin-tone member draws it: the table's ops, and for `tones` the toned master."""
    name = part.tones or part.retone
    if not name:
        return part
    if tone2 is not None and part.second:
        tone = tone2
    ops = tables[name].get(tone, {})
    extra = _recolor(ops, where)
    return replace(
        part,
        src=toned(part.src, tone) if part.tones and tone != "base" else part.src,
        recolor={**part.recolor, **extra},
        fill=_fill(ops, where) or part.fill,
        shared=part.shared | frozenset(extra),
    )


def load(path: Path | None = None) -> dict[str, Recipe]:
    """Every recipe by id; one with `tones`, `retone` or `pair` comes back as its whole skin-tone family.

    A table named `"key@name"` is a variant of `key`: its members are `key@name`,
    `<toned key>@name`, and all of them have `family = "key@name"` when toned.
    """
    path = RECIPES if path is None else path
    if not path.exists():
        return {}
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    tones = doc.pop("tones", {})
    for name, entries in tones.items():
        for tone, ops in entries.items():
            if set(ops) - {"recolor", "fill"}:
                raise ValueError(f"recipes.toml tones.{name}.{tone}: only recolor and fill are allowed")
    out = {}
    for table, t in doc.items():
        key, _, variant = table.partition("@")
        at = f"@{variant}" if variant else ""
        r = replace(_recipe(table, t), key=key, variant=variant)
        where = f"recipes.toml [{table}]"
        for n, part in enumerate((r, *r.add)):
            w = where if not n else f"{where} add[{n - 1}]"
            if part.tones and part.retone:
                raise ValueError(f"{w}: has both tones and retone; pick one")
            if (part.tones or part.retone) not in ("", *tones):
                raise ValueError(f"{w}: unknown tones {part.tones or part.retone!r}")
            if (part.tones or part.retone) and getattr(part, "part", ""):
                raise ValueError(f"{w}: tones and retone need from, not part")
            if part.second and not r.pair:
                raise ValueError(f"{w}: second needs pair")
            if part.tones and r.pair:
                raise ValueError(f"{w}: a pair is recoloured with retone, not tones")
        name = r.tones or r.retone
        if r.pair:
            if "untoned" in t:
                raise ValueError(f"{where}: untoned does not go with pair")
            members = [("base", "base", key)] + [
                (t1, t2, pair_key(key, r.pair, t1, t2)) for t1 in palette.TONE_IDS for t2 in palette.TONE_IDS
            ]
            for t1, t2, k in members:
                out[k + at] = replace(
                    _toned(r, t1, tones, table, t2),
                    key=k,
                    family=table,
                    add=tuple(_toned(x, t1, tones, table, t2) for x in r.add),
                )
            continue
        if not name:
            if "untoned" in t:
                raise ValueError(f"{where}: untoned needs tones")
            if any(x.tones or x.retone for x in r.add):
                raise ValueError(f"{where}: a layer has tones or retone but the recipe has neither")
            out[table] = r
            continue
        if "untoned" in t:  # the untoned emoji is drawn by a recipe of its own
            u = {**t["untoned"], "why": t.get("why", ""), "draft": t.get("draft", False)}
            out[table] = replace(_recipe(table, u), key=key, variant=variant, family=table)
        for tone in tones[name]:
            if tone == "base" and "untoned" in t:
                continue
            k = key if tone == "base" else toned(key, tone)
            out[k + at] = replace(
                _toned(r, tone, tones, table),
                key=k,
                family=table,
                add=tuple(_toned(x, tone, tones, table) for x in r.add),
            )
    return out


def fix_keys() -> set[str]:
    return {k for f in FIXES.glob("emoji_u*.svg") if (k := key_from_filename(f.name))}


def ships(key: str, recipes: dict[str, Recipe] | None = None) -> str:
    """What replaces the era pick for key: "fix", "derived" (approved recipe) or ""."""
    if (FIXES / f"emoji_u{key}.svg").exists():
        return "fix"
    r = (load() if recipes is None else recipes).get(key)
    return "derived" if r is not None and not r.draft else ""


def drafts_in(keys) -> list[str]:
    """Recipe blocks to approve for these emoji: drafts only, a skin tone standing for its family, no repeats."""
    recipes = load()
    return list(dict.fromkeys(r.family or k for k in keys if (r := recipes.get(k)) is not None and r.draft))


def _lower(colours) -> set[str]:
    return {c.lower() for c in colours}


def render(r: Recipe) -> str:
    """Donor text → derived SVG text."""
    return transform(catalog()[r.era].master(r.src).read_text(encoding="utf-8"), r)


def transform(text: str, r: Recipe) -> str:
    text, _ = apply(text)
    root = ET.fromstring(text)
    _paint(root, r, r.id)
    _reframe(root, r)
    for i, layer in enumerate(r.add):
        _compose(root, layer, f"{r.id} add[{i}]", i)
    if r.trim is not None:
        _trim(root, r.trim, r.id)
    out = palette.apply(ET.tostring(root, encoding="unicode"), r.key)
    if err := picosvg_ok(out):
        raise ValueError(f"{r.id}: {err}")
    return out


def source(layer: Layer) -> tuple[str, str, tuple]:
    """A layer's (era, key, keep) — from `part` when it names one, else `from`."""
    if layer.part:
        p = load_parts()[layer.part]
        return p.era, p.src, p.keep
    return layer.era, layer.src, layer.keep


def _n(v: float) -> str:
    return f"{round(v, 3):g}"


def _place(boxes, layer: Layer) -> str:
    """Transform putting the layer's box centre at `at`, scaled/rotated about it."""
    if layer.at is None and layer.scale == 1 and not layer.rotate and not layer.mirror:
        return ""
    bx, by, bw, bh = union_box(boxes)
    px, py = bx + bw / 2, by + bh / 2
    cx, cy = layer.at if layer.at is not None else (px, py)
    sx = -layer.scale if layer.mirror else layer.scale
    out = []
    if (cx, cy) != (0, 0):
        out.append(f"translate({_n(cx)},{_n(cy)})")
    if layer.rotate:
        out.append(f"rotate({_n(layer.rotate)})")
    if (sx, layer.scale) != (1.0, 1.0):
        out.append(f"scale({_n(sx)},{_n(layer.scale)})")
    if (px, py) != (0, 0):
        out.append(f"translate({_n(-px)},{_n(-py)})")
    return " ".join(out)


def _reframe(root, r: Recipe) -> None:
    """Place the donor's own drawing, so a base can be shrunk or moved like a layer."""
    tf = _place(boxes_of(root), r)
    if not tf:
        return
    g = ET.Element(f"{{{SVG_NS}}}g")
    g.set("transform", tf)
    kids = [c for c in root if c.tag != f"{{{SVG_NS}}}defs"]
    for c in kids:
        root.remove(c)
    g.extend(kids)
    root.append(g)


def _drop_dead_gradients(root) -> None:
    """Remove gradients nothing references any more."""

    def refs() -> set[str]:
        out: set[str] = set()
        for el in root.iter():
            for v in el.attrib.values():
                out.update(URL_REF.findall(v))
            if (h := el.get(XLINK_HREF, "")).startswith("#"):
                out.add(h[1:])
        return out

    while True:  # a gradient may only be referenced by another dead gradient
        used = refs()
        dead = [
            (p, c)
            for p in root.iter()
            for c in list(p)
            if c.tag in PAINT_SERVERS and c.get("id") not in used
        ]
        if not dead:
            return
        for p, c in dead:
            p.remove(c)


def _scope_ids(root, prefix: str) -> None:
    """Drop gradients nothing references any more, then prefix every id left."""
    _drop_dead_gradients(root)
    ids = {el.get("id") for el in root.iter() if el.get("id")}
    for el in root.iter():
        for a, v in list(el.attrib.items()):
            if a == "id":
                el.set(a, prefix + v)
            elif a == XLINK_HREF and v.startswith("#") and v[1:] in ids:
                el.set(a, "#" + prefix + v[1:])
            elif "url(#" in v:
                el.set(
                    a,
                    URL_REF.sub(
                        lambda m: f"url(#{prefix}{m.group(1)})" if m.group(1) in ids else m.group(0),
                        v,
                    ),
                )


def _compose(root, layer: Layer, where: str, n: int) -> None:
    """Append another master's drawing on top, placed by the layer's transform."""
    era, src, keep = source(layer)
    text, _ = apply(catalog()[era].master(src).read_text(encoding="utf-8"))
    donor = ET.fromstring(text)
    numbered = shape_elements(donor)
    if keep:
        _keep(donor, keep, where)
    if layer.part and layer.keep:
        _keep(donor, layer.keep, f"{where} part {layer.part}")
    _paint(donor, layer, where, skip_keep=True, numbered=numbered)
    if layer.trim is not None:
        _trim(donor, layer.trim, where)
    g = ET.SubElement(root, f"{{{SVG_NS}}}g")
    if tf := _place(boxes_of(donor), layer):
        g.set("transform", tf)
    _scope_ids(donor, f"l{n}-")  # two masters may both define SVGID_1_
    g.extend(list(donor))


def _subpath(root, n: int) -> None:
    """Keep only subpath n of every `<path>`; Illustrator frames carry their cut-out as one."""
    for el in root.iter(f"{{{SVG_NS}}}path"):
        parts = [p for p in el.get("d", "").split("M") if p.strip()]
        if n >= len(parts):
            raise ValueError(f"subpath {n}: path has only {len(parts)}")
        el.set("d", "M" + parts[n].strip())


def _remove(root, els) -> None:
    doomed = {id(el) for el in els}
    if not doomed:
        return
    for parent in root.iter():
        for child in list(parent):
            if id(child) in doomed:
                parent.remove(child)


def _prune_groups(root) -> None:
    """Groups emptied by a cut would still be serialized; drop them, innermost first."""
    g = f"{{{SVG_NS}}}g"
    while True:
        empty = [
            (parent, child)
            for parent in root.iter()
            for child in list(parent)
            if child.tag == g and len(child) == 0
        ]
        if not empty:
            return
        for parent, child in empty:
            parent.remove(child)


def _keep(root, spec, where: str) -> None:
    """Keep only the listed shapes, by index in document order."""
    els = shape_elements(root)
    wanted = set(expand_keep(spec, len(els), where))
    _remove(root, (el for i, el in enumerate(els) if i not in wanted))
    _prune_groups(root)


def _cull(root) -> None:
    """Drop shapes wholly outside the viewBox: Illustrator leaves scraps there that skew placement.

    A `<use>` of a shape in `<defs>` counts as that shape, at the use's own transform.
    """
    from picosvg.svg import from_element
    from picosvg.svg_transform import Affine2D

    vx, vy, vw, vh = viewbox_of(root)

    def off(x, y, w, h) -> bool:
        return x + w < vx or y + h < vy or x > vx + vw or y > vy + vh

    doomed = [el for el, box in zip(shape_elements(root), boxes_of(root)) if off(*box)]
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    for el in _drawn(root):
        href = el.get(XLINK_HREF) or el.get("href") or ""
        if el.tag != f"{{{SVG_NS}}}use" or (target := by_id.get(href[1:])) is None or target.tag not in SHAPES:
            continue
        p = from_element(target).as_path()
        if raw := el.get("transform"):
            p = p.apply_transform(Affine2D.fromstring(raw))
        b = p.bounding_box()
        if off(b.x, b.y, b.w, b.h):
            doomed.append(el)
    _remove(root, doomed)


def _cut_boxes(root, boxes, where: str) -> None:
    """Delete the shapes whose bounding box is one of `boxes`."""
    found = list(zip(shape_elements(root), boxes_of(root)))
    doomed = []
    for box in boxes:
        hits = [el for el, b in found if all(abs(a - c) <= BBOX_TOLERANCE for a, c in zip(b, box))]
        if not hits:
            raise ValueError(f"{where}: cut box {box} matches no shape")
        doomed += hits
    _remove(root, doomed)


def _decl(el, name: str) -> str | None:
    return style(el).get(name, el.get(name))


def _drawn(root):
    """Every element under root that is painted: not inside <defs>, <clipPath> and friends."""
    for c in root:
        if c.tag in HIDDEN:
            continue
        yield c
        yield from _drawn(c)


def _stops(grad, by_id) -> list[tuple[str, float]]:
    """(colour, opacity) per stop, following xlink:href to the gradient that has them."""
    seen = set()
    while grad is not None and id(grad) not in seen:
        seen.add(id(grad))
        stops = grad.findall(f"{{{SVG_NS}}}stop")
        if stops:
            return [
                (_decl(s, "stop-color") or "#000000", float(_decl(s, "stop-opacity") or 1))
                for s in stops
            ]
        href = grad.get(XLINK_HREF) or grad.get("href") or ""
        grad = by_id.get(href[1:]) if href.startswith("#") else None
    return []


def _flatten(root, spare: frozenset = frozenset()) -> None:
    """Gradient fills become their first stop, or go when a stop is see-through; translucent shapes go.

    `spare` holds the ids of elements `paint` is about to fill or `spare` names: they stay,
    and so do the groups around them, opacity included (a painted lens stays a see-through lens).
    """
    parent = {id(c): p for p in root.iter() for c in p}
    held = set(spare)
    for i in spare:
        p = parent.get(i)
        while p is not None:
            held.add(id(p))
            p = parent.get(id(p))
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    doomed = []
    for el in _drawn(root):
        if id(el) in spare:
            continue
        m = URL_REF.fullmatch((own_fill(el) or "").strip())
        grad = by_id.get(m.group(1)) if m else None
        if grad is None or grad.tag not in PAINT_SERVERS:
            continue
        stops = _stops(grad, by_id)
        if any(o < 1 for _, o in stops):
            doomed.append(el)
        elif stops:
            set_fill(el, stops[0][0])
    _remove(root, doomed)
    g = f"{{{SVG_NS}}}g"
    _remove(
        root,
        [
            el
            for el in _drawn(root)
            if (el.tag in SHAPES or el.tag == g)
            and id(el) not in held
            and any(float(_decl(el, a) or 1) < 1 for a in ("opacity", "fill-opacity"))
        ],
    )
    _drop_dead_gradients(root)


def _opaque(el) -> None:
    """Drop the element's own opacity: a painted shape is a solid one."""
    for a in ("opacity", "fill-opacity"):
        el.attrib.pop(a, None)
    decls = style(el)
    if "opacity" in decls or "fill-opacity" in decls:
        set_style(el, {k: v for k, v in decls.items() if k not in ("opacity", "fill-opacity")})


def _strip_targets(root, names, where: str) -> list:
    """The elements whose id contains one of `names`: Illustrator spells a layer `eyebrows`, `eyebrows_1_`, …"""
    hits = [el for el in root.iter() if (i := el.get("id")) and any(n in i for n in names)]
    if not hits:
        raise ValueError(f"{where}: strip {list(names)} matches no id")
    return hits


def _clipped(el, p, affine, core) -> bool:
    """Cut a shape down to the part of it inside `core`; False when nothing of it is left."""
    from picosvg import svg_pathops
    from picosvg.svg_types import SVGPath

    cmds = list(svg_pathops.intersection([p.as_cmd_seq(), core], [_decl(el, "fill-rule") or "nonzero", "nonzero"]))
    if not cmds:
        return False
    el.tag = f"{{{SVG_NS}}}path"
    for a in GEOMETRY:
        el.attrib.pop(a, None)
    el.set("d", SVGPath.from_commands(cmds).apply_transform(affine.inverse()).round_floats(2).d)
    return True


def _clip_box(root, box) -> None:
    """Keep only what lies inside the box [x, y, w, h]: a drawing cut along straight lines."""
    from picosvg.svg_types import SVGPath

    x, y, w, h = box
    core = list(SVGPath(d=f"M{x},{y}H{x + w}V{y + h}H{x}Z").as_cmd_seq())
    _remove(root, [el for el, p, affine in paths_of(root) if not _clipped(el, p, affine, core)])
    _prune_groups(root)


def _trim(root, trim: float, where: str) -> None:
    """Clip every shape to the silhouette (the shapes of shape 0's fill) shrunk by `trim`."""
    from picosvg import svg_pathops

    drawn = paths_of(root)
    if not drawn:
        return
    colour = own_fill(drawn[0][0])
    if colour is None or colour.startswith("url("):
        raise ValueError(f"{where}: trim needs shape 0 filled with a colour, not {colour}")
    colour = colour.lower()
    sil = [(el, p) for el, p, _ in drawn if (own_fill(el) or "").lower() == colour]
    outline = list(
        svg_pathops.union(
            [p.as_cmd_seq() for _, p in sil], [_decl(el, "fill-rule") or "nonzero" for el, _ in sil]
        )
    )
    core = outline
    if trim:
        rim = list(svg_pathops.stroke(outline, "round", "round", 2 * trim, 4, 0.05))
        core = list(svg_pathops.difference([outline, rim], ["nonzero", "nonzero"]))
    on_sil = {id(el) for el, _ in sil}
    _remove(root, [el for el, p, affine in drawn if id(el) not in on_sil and not _clipped(el, p, affine, core)])
    _prune_groups(root)


def _paint(root, ops, where: str = "", skip_keep: bool = False, numbered=None) -> None:
    if numbered is None:
        numbered = shape_elements(root)
    stripped = _strip_targets(root, ops.strip, where) if ops.strip else []
    if ops.subpath is not None:
        _subpath(root, ops.subpath)
    if ops.keep and not skip_keep:
        _keep(root, ops.keep, where)
    _remove(root, stripped)
    _cull(root)
    if ops.cut:
        _cut_boxes(root, ops.cut, where)
    if ops.clip:
        _clip_box(root, ops.clip)
    if ops.flatten:
        _flatten(root, frozenset(id(numbered[i]) for i in (*ops.paint, *ops.spare, *ops.opacity) if i < len(numbered)))
    _prune_groups(root)
    drop, fill = ops.drop, ops.fill
    dropped = _lower(drop)
    if dropped:
        for parent in root.iter():
            for child in list(parent):
                f = own_fill(child)
                if f and f.lower() in dropped:
                    parent.remove(child)

    if ops.recolor:
        recolor(root, ops.recolor)

    if ops.paint:
        alive = {id(el) for el in shape_elements(root)}
        for i, colour in ops.paint.items():
            if i >= len(numbered):
                raise ValueError(f"{where}: paint index {i} but master has {len(numbered)} shapes")
            if id(numbered[i]) not in alive:
                raise ValueError(f"{where}: paint index {i} names a shape an earlier step removed")
            set_fill(numbered[i], colour)
            _opaque(numbered[i])

    if ops.opacity:
        alive = {id(el) for el in shape_elements(root)}
        for i, value in ops.opacity.items():
            if i >= len(numbered):
                raise ValueError(f"{where}: opacity index {i} but master has {len(numbered)} shapes")
            if id(numbered[i]) not in alive:
                raise ValueError(f"{where}: opacity index {i} names a shape an earlier step removed")
            _opaque(numbered[i])
            numbered[i].set("opacity", _n(value))

    if fill:

        def walk(el, inherited: bool) -> None:
            has = inherited or own_fill(el) is not None
            if el.tag in SHAPES and not has:
                el.set("fill", fill)
            for c in el:
                walk(c, has)

        walk(root, False)

    if s := ops.stroke:
        on = _lower(s.on)
        for el in shape_elements(root):
            if on and (own_fill(el) or "").lower() not in on:
                continue
            decls = {k: v for k, v in style(el).items() if not k.startswith("stroke")}
            if decls:
                set_style(el, decls)
            else:
                el.attrib.pop("style", None)
            el.set("stroke", s.color)
            el.set("stroke-width", _n(s.width))
            el.set("stroke-linejoin", "round")

    if ops.outline:
        o = ops.outline
        for el in shape_elements(root):
            decls = {k: v for k, v in style(el).items() if k not in STROKE_PROPS}
            if decls:
                set_style(el, decls)
            else:
                el.attrib.pop("style", None)
            el.set("fill", "none")
            el.set("stroke", o.color)
            el.set("stroke-width", _n(o.width))
            el.set("stroke-linecap", "round")
            if o.dash:
                el.set("stroke-dasharray", " ".join(_n(v) for v in o.dash))


def _write(path: Path, data: bytes) -> bool:
    if path.exists() and path.read_bytes() == data:
        return False
    path.write_bytes(data)
    return True


def render_path(rid: str, size: int = 72) -> Path:
    """The preview of a recipe id (`key` or `key@variant`) or a fix."""
    return DERIVED_PNG / str(size) / f"{rid}.png"


def svg_path(rid: str, draft: bool) -> Path:
    return (DRAFT if draft else DERIVED) / f"emoji_u{rid}.svg"


def build(log=print) -> list[str]:
    from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

    from .fetch import render_one

    recipes = load()
    DERIVED.mkdir(parents=True, exist_ok=True)
    DRAFT.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor() as pool:  # building the SVG texts is most of a build
        texts = list(pool.map(render, recipes.values(), chunksize=16))
    jobs: list[tuple[Path, Path, int]] = []  # (svg, png, size), rasterised together below
    for (key, r), text in zip(recipes.items(), texts):
        svg = svg_path(key, r.draft)
        # A key that changed draft state must not leave its old file behind.
        svg_path(key, not r.draft).unlink(missing_ok=True)
        fresh = _write(svg, text.encode("utf-8"))
        for size in PREVIEWS:
            if fresh:
                render_path(key, size).unlink(missing_ok=True)
            jobs.append((svg, render_path(key, size), size))
    for folder, draft in ((DERIVED, False), (DRAFT, True)):
        keep = {f"emoji_u{k}.svg" for k, r in recipes.items() if r.draft == draft}
        for f in folder.glob("emoji_u*.svg"):
            if f.name not in keep:
                f.unlink()
    fixes = fix_keys()
    for key in fixes:  # previews only, so sheets and the gallery can show what ships
        src = FIXES / f"emoji_u{key}.svg"
        for size in PREVIEWS:
            png = render_path(key, size)
            if png.exists() and png.stat().st_mtime < src.stat().st_mtime:
                png.unlink()
            jobs.append((src, png, size))
    with ThreadPoolExecutor() as pool:  # resvg runs as a subprocess
        list(pool.map(lambda j: render_one(j[0], "svg", j[1], j[2]), jobs))
    for f in DERIVED_PNG.glob("*/*.png"):
        if f.stem not in recipes and f.stem not in fixes:
            f.unlink()
    drafts = sum(1 for r in recipes.values() if r.draft)
    log(f"art/derived: {len(recipes) - drafts} SVGs, {drafts} drafts awaiting approval")
    return list(recipes)


def _promoted(t):
    """A copy of a variant's table with `draft` gone, so tomlkit writes it under a new name."""
    import tomlkit

    new = tomlkit.table()
    for k, v in t.items():
        if k == "draft":
            continue
        if isinstance(v, tomlkit.items.AoT):
            layers = tomlkit.aot()
            for layer in v:
                lt = tomlkit.table()
                for lk, lv in layer.items():
                    lt.add(lk, lv)
                layers.append(lt)
            new.add(k, layers)
        else:
            new.add(k, v)
    return new


def approve(ids: list[str], path: Path | None = None) -> list[str]:
    """Clear `draft` on the named recipe tables, keeping the file's comments.

    A variant `key@name` is promoted: it becomes the table `key` and the
    emoji's other variants are deleted. Returns the table keys as they are now.
    """
    import tomlkit

    path = RECIPES if path is None else path
    doc = tomlkit.parse(path.read_text(encoding="utf-8"))
    for rid in ids:
        if rid not in doc:
            raise ValueError(f"no recipe for {rid!r}")
        if "draft" not in doc[rid]:
            raise ValueError(f"{rid} is not a draft")
    picked: dict[str, str] = {}
    for rid in ids:
        key = rid.partition("@")[0]
        if key in picked and picked[key] != rid:
            raise ValueError(f"{key}: approve one variant, not both {picked[key]} and {rid}")
        picked[key] = rid
    for key, rid in picked.items():
        if rid == key:
            doc[key].pop("draft")
            continue
        doc._replace(rid, key, _promoted(doc[rid]))  # same place in the file, new name
        for other in [k for k in doc if k.startswith(f"{key}@")]:
            del doc[other]
    path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return list(picked)


def ink_box(svg: str) -> Box:
    """Bounds of what picosvg draws: strokes become fills, hidden shapes are gone."""
    from picosvg.svg import SVG

    return union_box(
        (b.x, b.y, b.w, b.h)
        for b in (s.bounding_box() for s in SVG.fromstring(svg).topicosvg().shapes())
    )


def overflow_of(svg: str) -> dict[str, float]:
    """Side → units drawn beyond the canvas, for sides over CANVAS_SLACK."""
    x, y, w, h = ink_box(svg)
    sides = {"left": -x, "top": -y, "right": x + w - CANVAS, "bottom": y + h - CANVAS}
    return {s: round(v, 1) for s, v in sides.items() if v > CANVAS_SLACK}


def lint(recipes: dict[str, Recipe] | None = None) -> list[str]:
    if recipes is None:
        try:
            recipes = load()
        except ValueError as e:
            return [str(e)]
    errs = []
    keys = by_key()
    eras = catalog()
    parts = load_parts()
    variants = {r.key for r in recipes.values() if r.variant}
    for key, r in recipes.items():  # key is the recipe id: `key@name` for a variant
        n0 = len(errs)
        if r.key not in keys:
            errs.append(f"recipes.toml [{key}]: unknown emoji key")
        if r.variant:
            if not VARIANT.fullmatch(r.variant):
                errs.append(f"recipes.toml [{key}]: variant name must be lowercase letters, digits and dashes")
            if r.draft is not True:
                errs.append(f"recipes.toml [{key}]: a variant is always a draft; approve promotes it")
        elif r.key in variants and r.family in ("", key):
            errs.append(f"recipes.toml [{key}]: has variants; name this table {key}@<name>")
        for n, part in enumerate((r, *r.add)):
            where = f"recipes.toml [{key}]" if not n else f"recipes.toml [{key}] add[{n - 1}]"
            named = getattr(part, "part", "")
            if named and (part.era or part.src):
                errs.append(f"{where}: has both part and from; pick one")
                continue
            if named:
                if named not in parts:
                    errs.append(f"{where}: unknown part {named!r}")
                    continue
                era, src = parts[named].era, parts[named].src
            else:
                if n and not part.src:
                    errs.append(f"{where}: needs part or from")
                    continue
                era, src = part.era, part.src
            known = era in eras and src in eras[era].index()
            if era not in eras:
                errs.append(f"{where}: unknown donor era {era!r}")
            elif not known:
                errs.append(f"{where}: donor {era}:{src} not in the era index")
            elif part.keep or part.paint or part.spare or part.opacity:
                try:
                    n_master = len(shapes(master_text(era, src)))
                    n_shapes = n_master
                    if named:
                        n_shapes = len(expand_keep(parts[named].keep, n_master, where))
                    if part.keep:
                        expand_keep(part.keep, n_shapes, where)
                    if not named:
                        errs += [
                            f"{where}: {op} index {i} but master has {n_master} shapes"
                            for op, indices in (("paint", part.paint), ("spare", part.spare), ("opacity", part.opacity))
                            for i in indices
                            if not 0 <= i < n_master
                        ]
                except ValueError as e:
                    errs.append(str(e))
            if named and part.paint:
                errs.append(f"{where}: paint needs from, not part")
            if named and part.spare:
                errs.append(f"{where}: spare needs from, not part")
            if named and part.opacity:
                errs.append(f"{where}: opacity needs from, not part")
            errs += [
                f"{where}: opacity {v!r} of shape {i} is not between 0 and 1"
                for i, v in part.opacity.items()
                if not 0 <= v <= 1
            ]
            if part.spare and not part.flatten:
                errs.append(f"{where}: spare only holds shapes back from flatten; add flatten = true or drop it")
            if part.clip is not None and not (
                isinstance(part.clip, tuple)
                and len(part.clip) == 4
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in part.clip)
                and part.clip[2] > 0
                and part.clip[3] > 0
            ):
                errs.append(f"{where}: clip {part.clip!r} is not [x, y, w, h]")
            if n and part.trim is not None and part.trim < 0:
                errs.append(f"{where}: trim must be 0 or more")
            for c in part.recolor:
                m = URL_KEY.fullmatch(c)
                if not m and not HEX.fullmatch(c):
                    errs.append(f"{where}: bad colour {c!r} (want #rrggbb or url(#id))")
                elif known and c not in part.shared:
                    # A key the donor does not draw recolours nothing: a typo, or an era pin moved.
                    # A tones table is shared by many donors, so its keys are exempt.
                    text = master_text(era, src)
                    if (f'id="{m.group(1)}"' not in text) if m else not re.search(c, text, re.I):
                        errs.append(f"{where}: recolor key {c} not in {era}:{src}")
                if m and part.flatten:
                    errs.append(f"{where}: flatten resolves gradients first; recolor the stop colour instead of {c}")
            if (o := part.outline) and not (
                isinstance(o.color, str)
                and HEX.fullmatch(o.color)
                and o.width > 0
                and all(v > 0 for v in o.dash)
            ):
                errs.append(f"{where}: bad outline")
            if (s := part.stroke) and not (isinstance(s.width, (int, float)) and s.width > 0):
                errs.append(f"{where}: stroke width must be above 0")
            errs += [
                f"{where}: cut entry {b!r} is not [x, y, w, h]"
                for b in part.cut
                if not (
                    isinstance(b, tuple)
                    and len(b) == 4
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in b)
                )
            ]
            colours = [
                *part.recolor.values(),
                *part.drop,
                *([part.fill] if part.fill else []),
                *part.paint.values(),
                *([part.stroke.color, *part.stroke.on] if part.stroke else []),
            ]
            errs += [
                f"{where}: bad colour {c!r} (want #rrggbb)"
                for c in colours
                if not HEX.fullmatch(c)
            ]
        if not r.why:
            errs.append(f"recipes.toml [{key}]: missing why")
        if not isinstance(r.draft, bool):
            errs.append(f"recipes.toml [{key}]: draft must be true or false")
        if not isinstance(r.overflow, bool):
            errs.append(f"recipes.toml [{key}]: overflow must be true or false")
        if r.trim is not None and r.trim < 0:
            errs.append(f"recipes.toml [{key}]: trim must be 0 or more")
        if (FIXES / f"emoji_u{r.key}.svg").exists():
            errs.append(f"recipes.toml [{key}]: also in art/fixes/ (ambiguous owner)")
        # The canvas, once per drawing: a skin-tone member has its base's shapes,
        # unless `untoned` drew the base from another master; then its first tone is checked too.
        if len(errs) > n0:
            continue
        if r.family not in ("", key):
            base = recipes.get(r.family)
            if (
                base is None
                or r.key != toned(base.key, "1f3fb")
                or (r.era, r.src) in ((base.era, base.src), (base.era, toned(base.src, "1f3fb")))
            ):
                continue
        try:
            over = overflow_of(render(r))
        except ValueError as e:
            errs.append(str(e))
            continue
        if over and not r.overflow:
            sides = ", ".join(f"{s} {v:g}" for s, v in over.items())
            errs.append(
                f"recipes.toml [{key}]: draws outside the canvas ({sides}); move it in or set overflow = true"
            )
        elif r.overflow and not over:
            errs.append(f"recipes.toml [{key}]: overflow = true but the art fits the canvas")
    return errs
