"""`steamer redraw`: the engine that renders recipes (recipes.py) into derived SVGs.

art/derived/emoji_u<key>.svg is generated (git-ignored) from art/recipes.toml;
drafts land in art/derived/draft/.
"""

import hashlib
import json
import re
from dataclasses import fields, is_dataclass, replace
from pathlib import Path
from xml.etree import ElementTree as ET

from . import optimize, palette, recipes
from .emoji import by_key, toned
from .eras import catalog
from .fixups import SVG_NS, apply, own_fill, picosvg_ok, recolor, set_fill, set_style, style
from .parts import (
    BBOX_TOLERANCE,
    PAINT_SERVERS,
    SHAPES,
    URL_REF,
    XLINK_HREF,
    Box,
    boxes_of,
    decl,
    drawn,
    expand_keep,
    load_parts,
    master_text,
    paths_of,
    shape_elements,
    shapes,
    stops,
    union_box,
    use_boxes,
    viewbox_of,
)
from .recipes import Layer, Recipe, load

HEX = re.compile(r"#[0-9A-Fa-f]{6}")
VARIANT = re.compile(r"[a-z0-9-]+")
URL_KEY = re.compile(r"url\(#([^)\s]+)\)")
STROKE_PROPS = ("fill", "stroke", "stroke-width", "stroke-dasharray", "stroke-linecap")
GEOMETRY = ("cx", "cy", "r", "rx", "ry", "x", "y", "width", "height", "points", "x1", "y1", "x2", "y2")
CANVAS = 128
CANVAS_SLACK = 0.5  # 7.1 masters themselves sit up to 0.2 outside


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
    tf = _place(boxes_of(donor), layer)
    if layer.stencil:
        _stencil(root, donor, tf, where)
        return
    g = ET.SubElement(root, f"{{{SVG_NS}}}g")
    if tf:
        g.set("transform", tf)
    _scope_ids(donor, f"l{n}-")  # two masters may both define SVGID_1_
    g.extend(list(donor))


def _stencil(root, donor, tf: str, where: str) -> None:
    """Cut everything drawn so far to the placed donor's shapes; the donor itself draws nothing."""
    from picosvg import svg_pathops

    wrap = ET.Element(f"{{{SVG_NS}}}svg")
    g = ET.SubElement(wrap, f"{{{SVG_NS}}}g")
    if tf:
        g.set("transform", tf)
    g.extend(list(donor))
    cut = paths_of(wrap)
    if not cut:
        raise ValueError(f"{where}: stencil has no shape")
    core = list(
        svg_pathops.union([p.as_cmd_seq() for _, p, _ in cut], [decl(el, "fill-rule") or "nonzero" for el, _, _ in cut])
    )
    if use_boxes(root):
        raise ValueError(f"{where}: a stencil cannot cut <use> copies; cut them first")
    _remove(root, [el for el, p, affine in paths_of(root) if not _clipped(el, p, affine, core)])
    _prune_groups(root)
    if not paths_of(root):
        raise ValueError(f"{where}: stencil leaves nothing under it")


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
    vx, vy, vw, vh = viewbox_of(root)

    def off(x, y, w, h) -> bool:
        return x + w < vx or y + h < vy or x > vx + vw or y > vy + vh

    doomed = [el for el, box in zip(shape_elements(root), boxes_of(root)) if off(*box)]
    doomed += [el for el, box in use_boxes(root) if off(*box)]
    _remove(root, doomed)


def _cut_boxes(root, boxes, where: str) -> None:
    """Delete the shapes, and <use> copies of shapes, whose bounding box is one of `boxes`."""
    found = list(zip(shape_elements(root), boxes_of(root))) + use_boxes(root)
    doomed = []
    for box in boxes:
        hits = [el for el, b in found if all(abs(a - c) <= BBOX_TOLERANCE for a, c in zip(b, box))]
        if not hits:
            raise ValueError(f"{where}: cut box {box} matches no shape")
        doomed += hits
    _remove(root, doomed)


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
    for el in drawn(root):
        if id(el) in spare:
            continue
        m = URL_REF.fullmatch((own_fill(el) or "").strip())
        grad = by_id.get(m.group(1)) if m else None
        if grad is None or grad.tag not in PAINT_SERVERS:
            continue
        s = stops(grad, by_id)
        if any(o < 1 for _, _, o in s):
            doomed.append(el)
        elif s:
            set_fill(el, s[0][1])
    _remove(root, doomed)
    g = f"{{{SVG_NS}}}g"
    _remove(
        root,
        [
            el
            for el in drawn(root)
            if (el.tag in SHAPES or el.tag == g)
            and id(el) not in held
            and any(float(decl(el, a) or 1) < 1 for a in ("opacity", "fill-opacity"))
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

    cmds = list(svg_pathops.intersection([p.as_cmd_seq(), core], [decl(el, "fill-rule") or "nonzero", "nonzero"]))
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
            [p.as_cmd_seq() for _, p in sil], [decl(el, "fill-rule") or "nonzero" for el, _ in sil]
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


ENGINE = ("emoji", "eras", "fixups", "palette", "parts", "recipes", "redraw", "optimize")  # modules a render depends on


def _code() -> str:
    """What every render depends on besides its recipe: this engine's source and its SVG libraries."""
    from importlib.metadata import version

    h = hashlib.sha1()
    for name in ENGINE:
        h.update((Path(__file__).parent / f"{name}.py").read_bytes())
    for dist in ("picosvg", "skia-pathops"):
        h.update(version(dist).encode())
    return h.hexdigest()


def _plain(v):
    """A recipe as JSON-ready data, the same for equal recipes."""
    if is_dataclass(v):
        return {f.name: _plain(getattr(v, f.name)) for f in fields(v)}
    if isinstance(v, (tuple, list)):
        return [_plain(x) for x in v]
    if isinstance(v, frozenset):
        return sorted(_plain(x) for x in v)
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    return v


def fingerprint(r: Recipe, code: str) -> str:
    """Everything a recipe's output depends on: the recipe (not its why), its masters, its palette swaps, the engine."""
    eras = catalog()
    masters = []
    for part in (r, *r.add):
        era, src, keep = source(part) if isinstance(part, Layer) else (part.era, part.src, part.keep)
        sha = eras[era].index().get(src, {}).get("sha", "") if era in eras else ""
        masters.append([era, src, _plain(keep), sha])
    data = [_plain(replace(r, why="")), masters, sorted(palette.swaps(r.key).items()), code]
    return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()


def draw(job: tuple[Recipe, str]) -> tuple[str, dict]:
    """A recipe's SVG at an optimization level ("raw": as the recipe drew it) and its report row."""
    r, level = job
    raw = render(r)
    if level == "raw":
        return raw, {}
    res = optimize.guarded(raw, level)
    return res.text, res.row()


def build(log=print, force: bool = False, level: str = optimize.LEVEL) -> list[str]:
    """Render the recipes whose inputs changed since the last build (every one with `force`); returns their ids.

    Each is optimized up to `level` ("raw": written as the recipe drew it)."""
    from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

    from .fetch import render_one

    book = load()
    recipes.DERIVED.mkdir(parents=True, exist_ok=True)
    recipes.DRAFT.mkdir(parents=True, exist_ok=True)
    state = recipes.DERIVED / "fingerprints.json"
    old = {} if force or not state.exists() else json.loads(state.read_text(encoding="utf-8"))
    code = f"{_code()}:{level}"
    prints = {rid: fingerprint(r, code) for rid, r in book.items()}
    stale = [
        rid for rid, r in book.items()
        if old.get(rid) != prints[rid] or not recipes.svg_path(rid, r.draft).exists()
    ]
    if len(stale) > 16:
        with ProcessPoolExecutor() as pool:  # building the SVG texts is most of a build
            drawn = list(pool.map(draw, ((book[rid], level) for rid in stale), chunksize=16))
    else:
        drawn = [draw((book[rid], level)) for rid in stale]
    report = recipes.DERIVED / "optimize.json"
    rows = {} if force or not report.exists() else json.loads(report.read_text(encoding="utf-8"))
    redone = set(stale)
    rows = {rid: row for rid, row in rows.items() if rid in book and rid not in redone}
    changed = []
    for rid, (text, row) in zip(stale, drawn):
        if row:
            rows[rid] = row
        r = book[rid]
        # A key that changed draft state must not leave its old file behind.
        recipes.svg_path(rid, not r.draft).unlink(missing_ok=True)
        if _write(recipes.svg_path(rid, r.draft), text.encode("utf-8")):
            changed.append(rid)
            for size in recipes.PREVIEWS:
                recipes.render_path(rid, size).unlink(missing_ok=True)
    for folder, draft in ((recipes.DERIVED, False), (recipes.DRAFT, True)):
        keep = {f"emoji_u{k}.svg" for k, r in book.items() if r.draft == draft}
        for f in folder.glob("emoji_u*.svg"):
            if f.name not in keep:
                f.unlink()
    state.write_text(json.dumps(prints, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    report.write_text(json.dumps(rows, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    jobs: list[tuple[Path, Path, int]] = [  # (svg, png, size): render_one skips previews that exist
        (recipes.svg_path(rid, r.draft), recipes.render_path(rid, size), size)
        for rid, r in book.items()
        for size in recipes.PREVIEWS
    ]
    with ThreadPoolExecutor() as pool:  # resvg runs as a subprocess
        list(pool.map(lambda j: render_one(j[0], "svg", j[1], j[2]), jobs))
    for f in recipes.DERIVED_PNG.glob("*/*.png"):
        if f.stem not in book:
            f.unlink()
    drafts = sum(1 for r in book.values() if r.draft)
    log(
        f"art/derived: {len(book) - drafts} SVGs, {drafts} drafts awaiting approval; "
        f"rendered {len(stale)}, changed {len(changed)}"
    )
    if changed:
        log("changed: " + " ".join(changed[:40]) + (" …" if len(changed) > 40 else ""))
    if rows:
        log(optimize.summary(rows))
    return stale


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


def lint(recipes: dict[str, Recipe] | None = None, *, only: set[str] | None = None, landed: bool = True) -> list[str]:
    """Problems in the recipes; `only` limits them to these tables, `landed=False` skips what only a landed table owes."""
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
        if only is not None and (r.family or key) not in only:
            continue
        n0 = len(errs)
        if r.key not in keys:
            errs.append(f"recipes.toml [{key}]: unknown emoji key")
        if r.variant:
            if not VARIANT.fullmatch(r.variant):
                errs.append(f"recipes.toml [{key}]: variant name must be lowercase letters, digits and dashes")
            if landed and r.draft is not True:
                errs.append(f"recipes.toml [{key}]: a variant is always a draft; approve promotes it")
        elif landed and r.key in variants and r.family in ("", key):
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
            if n and not isinstance(part.stencil, bool):
                errs.append(f"{where}: stencil must be true or false")
            if n and part.stencil is True:
                errs += [
                    f"{where}: a stencil draws nothing; {op} has no effect"
                    for op, on in (
                        ("recolor", bool(part.recolor)),
                        ("paint", bool(part.paint)),
                        ("opacity", bool(part.opacity)),
                        ("fill", bool(part.fill)),
                        ("stroke", part.stroke is not None),
                        ("outline", part.outline is not None),
                    )
                    if on
                ]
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
        if landed and not r.why:
            errs.append(f"recipes.toml [{key}]: missing why")
        if not isinstance(r.draft, bool):
            errs.append(f"recipes.toml [{key}]: draft must be true or false")
        if not isinstance(r.overflow, bool):
            errs.append(f"recipes.toml [{key}]: overflow must be true or false")
        if r.trim is not None and r.trim < 0:
            errs.append(f"recipes.toml [{key}]: trim must be 0 or more")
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
