"""`steamer optimize`: rewrite an SVG as plain paths and measure what changed.

`optimize()` is pure geometry; `guarded()` renders the art before and after and falls back a level
when the two do not match.
"""

import copy
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import pathops
from lxml import etree
from picosvg import svg_pathops
from picosvg.svg import SVG
from picosvg.svg_transform import Affine2D
from PIL import ImageChops, ImageColor, ImageFilter

from . import fetch, fixups

LEVELS = ("flat", "merged", "healed")
LEVEL = LEVELS[-1]  # what redraw and materialize ask for
STROKE_SCALE = 8.0  # picosvg outlines a stroke as if a unit were a pixel; outline at 8x
DIGITS = 2  # decimals of every path coordinate written
SLIVER = 1e-3  # units²: an area below this is nothing
TOUCH = 0.05  # units: shapes nearer than this touch
LIP = 4.0  # units a shape grows, unseen, under an opaque shape: a full pixel down to 32 px
MARGIN = 0.25  # units; a lip stays 2 * MARGIN clear of the covering shape's own edge
SIZE, REDUCE = 512, 4  # the gate renders at 512 px and also judges at 128 px
NOTICE = 6  # of 255: a pixel difference above this is a change
WORST = 48  # of 255: largest difference allowed on any 128 px pixel
MEAN = 0.005  # largest mean difference allowed, as a share of full scale

PathOp = pathops.PathOp
_NS = re.compile(r' xmlns(:\w+)?="[^"]+"')
_URL = re.compile(r"url\(#([^)\s]+)\)")


class _Flat(SVG):
    """picosvg with strokes outlined at STROKE_SCALE and scaled back, so curves stay fine."""

    def _stroke(self, shape):
        k = STROKE_SCALE
        big = shape.as_path().apply_transform(Affine2D(k, 0, 0, k, 0, 0))
        big.stroke_width = shape.stroke_width * k
        big.stroke_dashoffset = shape.stroke_dashoffset * k
        if shape.stroke_dasharray != "none":
            big.stroke_dasharray = " ".join(
                f"{float(v) * k:g}" for v in re.split(r"[, ]", shape.stroke_dasharray) if v
            )
        down = Affine2D(1 / k, 0, 0, 1 / k, 0, 0)
        return tuple(p.apply_transform(down) for p in super()._stroke(big))


def _flat(text: str) -> _Flat:
    svg = _Flat.fromstring(text)
    svg.topicosvg(inplace=True)  # the non-inplace path clones into a plain SVG
    return svg


class Unreliable(Exception):
    """Skia pathops failed, or returned an answer that does not add up."""


def _op(a, b, kind):
    try:
        return pathops.op(a, b, kind, fix_winding=True, keep_starting_points=False)
    except pathops.PathOpsError as e:
        raise Unreliable(str(e)) from e


@dataclass
class _Item:
    fill: str  # "#RRGGBB" upper case, "url(#id)", or "" for a group
    alpha: float  # shape.opacity * shape.fill_opacity; a group: its own opacity attribute
    path: pathops.Path  # outline; simplified unless frozen
    cmds: list | None  # as parsed; written back while the path is untouched
    el: object | None  # a group's lxml element, written back as parsed
    frozen: bool  # geometry not trusted: never changed, never covers, blocks whatever its box reaches
    grad_opaque: bool = False  # a gradient fill whose every stop is opaque
    evenodd: bool = False  # the parsed cmds fill by evenodd
    dirty: bool = False
    grown: pathops.Path | None = field(default=None, repr=False)  # the path dilated by TOUCH, once asked for

    def reshape(self, path) -> None:
        self.path, self.dirty, self.grown = path, True, None

    @property
    def opaque(self) -> bool:
        return not self.frozen and self.alpha >= 1 and (self.fill.startswith("#") or self.grad_opaque)

    @property
    def solid(self) -> bool:
        return self.opaque and self.fill.startswith("#")


def _local(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _gradients(svg) -> dict[str, object]:
    return {
        el.get("id"): el
        for d in svg.svg_root
        if _local(d) == "defs"
        for el in d
        if _local(el).endswith("Gradient") and el.get("id")
    }


def _grad_opaque(el) -> bool:
    stops = [s for s in el if _local(s) == "stop"]
    return bool(stops) and all(float(s.get("stop-opacity", "1")) >= 1 for s in stops)


def _fill(value: str) -> tuple[str, bool]:
    """(fill as written, frozen)."""
    if value.startswith("url("):
        return value, False
    try:
        rgb = ImageColor.getrgb(value)
    except ValueError:
        return value, True
    if len(rgb) == 4 and rgb[3] < 255:
        return value, True
    return "#{:02X}{:02X}{:02X}".format(*rgb[:3]), False


def _shape_item(shape, grads) -> _Item:
    fill, frozen = _fill(shape.fill)
    cmds = list(shape.as_cmd_seq())
    raw = svg_pathops.skia_path(cmds, shape.fill_rule)
    try:
        path = _op(raw, pathops.Path(), PathOp.UNION)
    except Unreliable:
        path, frozen = raw, True
    m = _URL.fullmatch(fill)
    return _Item(
        fill=fill,
        alpha=shape.opacity * shape.fill_opacity,
        path=path,
        cmds=cmds,
        el=None,
        frozen=frozen,
        grad_opaque=bool(m and m.group(1) in grads and _grad_opaque(grads[m.group(1)])),
        evenodd=shape.fill_rule == "evenodd",
    )


def _items(svg) -> list[_Item]:
    """One item per drawn child of the root, in document order."""
    shapes = iter(svg.shapes())
    grads = _gradients(svg)
    items = []
    for child in svg.svg_root:
        tag = _local(child)
        if tag in ("", "defs"):
            continue
        if tag == "path":
            shape = next(shapes, None)
            if shape is None:
                raise ValueError("shape count")
            items.append(_shape_item(shape, grads))
        elif tag == "g":
            el = copy.deepcopy(child)
            path = pathops.Path()
            for p in el.iter():
                if not isinstance(p.tag, str):
                    continue
                p.tail = None
                p.attrib.pop("id", None)  # nothing points into a group
                if _local(p) != "path":
                    p.text = None
                    continue
                shape = next(shapes, None)
                if shape is None:
                    raise ValueError("shape count")
                cmds = list(shape.as_cmd_seq())
                p.set("d", _d(cmds))
                path.addPath(svg_pathops.skia_path(cmds, shape.fill_rule))
            el.text = None
            items.append(_Item("", float(child.get("opacity", "1")), path, None, el, True))
        else:
            raise ValueError("shape count")
    if next(shapes, None) is not None:
        raise ValueError("shape count")
    return items


def _area(p) -> float:
    return abs(p.area)


def _slack(area: float) -> float:
    return 0.02 + 0.005 * area


def _apart(a, b, gap: float = 0.0) -> bool:
    ax0, ay0, ax1, ay1 = a.bounds
    bx0, by0, bx1, by1 = b.bounds
    return ax0 > bx1 + gap or bx0 > ax1 + gap or ay0 > by1 + gap or by0 > ay1 + gap


def _split(a, b):
    """(a − b, a ∩ b), checked: the two parts must add up to a."""
    if _apart(a, b):
        return a, pathops.Path()
    d, i = _op(a, b, PathOp.DIFFERENCE), _op(a, b, PathOp.INTERSECTION)
    whole = _area(a)
    if abs(_area(d) + _area(i) - whole) > _slack(whole):
        raise Unreliable("difference and intersection do not add up")
    return d, i


def _union(a, b):
    """a ∪ b, checked against both intersections."""
    if _area(a) == 0:
        return b
    if _area(b) == 0:
        return a
    i, i2 = _split(a, b)[1], _split(b, a)[1]
    aa, ab, ai = _area(a), _area(b), _area(i)
    if abs(ai - _area(i2)) > _slack(min(aa, ab)):
        raise Unreliable("intersection depends on order")
    u = _op(a, b, PathOp.UNION)
    if abs(_area(u) - (aa + ab - ai)) > _slack(aa + ab):
        raise Unreliable("union does not add up")
    return u


def _dilate(p, w: float, join: str = "round"):
    """p grown by w on every side."""
    cmds = list(svg_pathops.stroke(list(svg_pathops.svg_commands(p)), "round", join, 2 * w, 4, 0.05))
    return _op(p, svg_pathops.skia_path(cmds, "nonzero"), PathOp.UNION)


def _under(a, b):
    """Where `a` may grow unseen under an opaque `b`: the part of b within LIP outside a,
    kept 2 * MARGIN clear of b's edge wherever a is not beside that edge."""
    g = _split(_split(_dilate(a, LIP, "miter"), a)[0], b)[1]
    if _area(g) <= SLIVER:
        return g
    outside = _split(_dilate(b, MARGIN), b)[0]  # a thin ring just outside b
    free = _split(outside, _dilate(a, 2 * MARGIN))[0]  # … except beside a
    if _area(free) > SLIVER:
        g = _split(g, _dilate(free, 2 * MARGIN))[0]
    return g


def _relation(lower: _Item, upper: _Item) -> str:
    """"apart", "frozen", "overlap" or "touch"."""
    if _apart(lower.path, upper.path, 2 * TOUCH):
        return "apart"
    if lower.frozen or upper.frozen:
        return "frozen"
    if _area(_split(lower.path, upper.path)[1]) > SLIVER:
        return "overlap"
    if lower.grown is None:
        lower.grown = _dilate(lower.path, TOUCH)
    if _area(_split(lower.grown, upper.path)[1]) > 1e-4:
        return "touch"
    return "apart"


def _count(stats: dict, key: str, n: int = 1) -> None:
    stats[key] = stats.get(key, 0) + n


def _drop_hidden(items: list[_Item], stats: dict) -> list[_Item]:
    """Drop the shapes that opaque shapes above them cover whole."""
    cover = pathops.Path()
    kept = []
    for it in reversed(items):
        if not it.frozen and it.el is None:
            try:
                if _area(_split(it.path, cover)[0]) < SLIVER:
                    _count(stats, "hidden")
                    continue
            except Unreliable:
                _count(stats, "unreliable")
        if it.opaque:
            try:
                cover = _union(cover, it.path)
            except Unreliable:
                _count(stats, "unreliable")
        kept.append(it)
    return kept[::-1]


def _merge(items: list[_Item], stats: dict) -> list[_Item]:
    """Fold each solid shape into the nearest same-colour shape below it that it overlaps or abuts,
    cutting it out of the opaque shapes between them."""
    out: list[_Item] = []
    for s in items:
        if not s.solid:
            out.append(s)
            continue
        target, cuts, refused = None, [], False
        try:
            for t in reversed(out):
                r = _relation(t, s)
                if r == "apart":
                    continue
                if t.solid and t.fill == s.fill:
                    target = t
                    break
                if r == "overlap" and t.opaque:
                    cuts.append(t)  # it loses the part s covers
                    continue
                refused = True  # frozen, glass, or another colour that only touches
                break
            if target is None or refused:
                if refused:
                    _count(stats, "blocked")
                out.append(s)
                continue
            u = _union(target.path, s.path)
            left = []
            for b in cuts:
                u = _union(u, _under(s.path, b.path))  # the lip keeps the cut seamless
                left.append(_split(b.path, s.path)[0])
        except Unreliable:
            _count(stats, "unreliable")
            out.append(s)
            continue
        for b, rest in zip(cuts, left):
            b.reshape(rest)
        target.reshape(u)
        _count(stats, "merged")
        if cuts:
            _count(stats, "cut")
            _count(stats, "cut_shapes", len(cuts))
    return out


def _heal(items: list[_Item], stats: dict) -> None:
    """Grow each solid shape under the opaque shapes above it that it abuts: no outline moves,
    and the background stops showing through the shared edge."""
    for i, a in enumerate(items):
        if not a.solid:
            continue
        grown = pathops.Path()
        for b in items[i + 1 :]:
            if not b.opaque:
                continue
            try:
                if _relation(a, b) != "touch":
                    continue
                g = _under(a.path, b.path)
                if _area(g) > 0.02:
                    grown = _union(grown, g)
            except Unreliable:
                _count(stats, "unreliable")
        if _area(grown) == 0:
            continue
        try:
            a.reshape(_union(a.path, grown))
        except Unreliable:
            _count(stats, "unreliable")
            continue
        _count(stats, "healed")


def _num(v: float, digits: int) -> str:
    s = f"{v:.{digits}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    if s in ("-0", ""):
        return "0"
    if s.startswith("0."):
        return s[1:]
    if s.startswith("-0."):
        return "-" + s[2:]
    return s


def _join(nums: list[str]) -> str:
    out = nums[0]
    for n in nums[1:]:
        out += n if n.startswith("-") else " " + n
    return out


def _d(cmds, digits: int = DIGITS) -> str:
    """Absolute M L C Q Z commands → the shortest plain path data, every coordinate rounded to `digits`."""
    out: list[tuple[str, list[str]]] = []
    cx = cy = sx = sy = 0.0
    first = True
    for cmd, args in cmds:
        if cmd == "Z":
            out.append(("z", []))
            cx, cy = sx, sy
            continue
        if cmd not in ("M", "L", "C", "Q"):
            raise ValueError(f"path command {cmd}")
        pts = [round(v, digits) for v in args]
        if cmd == "L":
            x, y = pts
            if x == cx and y == cy:
                continue
            if y == cy:
                cmd, pts, rel = "H", [x], [round(x - cx, digits)]
            elif x == cx:
                cmd, pts, rel = "V", [y], [round(y - cy, digits)]
            else:
                rel = [round(x - cx, digits), round(y - cy, digits)]
        else:
            rel = [round(v - (cx if i % 2 == 0 else cy), digits) for i, v in enumerate(pts)]
        a = [_num(v, digits) for v in pts]
        r = [_num(v, digits) for v in rel]
        la, lr = len(_join(a)), len(_join(r))
        if cmd == "M":
            use_rel = not first and lr < la
        else:
            use_rel = lr <= la
        out.append((cmd.lower(), r) if use_rel else (cmd, a))
        first = False
        if cmd == "H":
            cx = pts[0]
        elif cmd == "V":
            cy = pts[0]
        else:
            cx, cy = pts[-2], pts[-1]
        if cmd == "M":
            sx, sy = cx, cy
    text, prev = "", ""
    for letter, nums in out:
        if not nums:
            text += letter
        elif letter == prev and letter not in "Mm":
            body = _join(nums)
            text += body if body.startswith("-") else " " + body
        else:
            text += letter + _join(nums)
        prev = letter
    return text


def _xml(el) -> str:
    return _NS.sub("", etree.tostring(el, encoding="unicode"))


def _write(svg, items) -> str:
    vb = svg.view_box()
    groups = [_xml(it.el) for it in items if it.el is not None]
    used = {m for it in items if it.el is None for m in _URL.findall(it.fill)}
    used |= {m for g in groups for m in _URL.findall(g)}
    defs = [_xml(el) for gid, el in _gradients(svg).items() if gid in used]
    root = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb.x:g} {vb.y:g} {vb.w:g} {vb.h:g}">'
    body = []
    if defs:
        body.append("<defs>" + "".join(defs) + "</defs>")
    g = iter(groups)
    for it in items:
        if it.el is not None:
            body.append(next(g))
            continue
        attrs = f'fill="{it.fill}"'
        if it.alpha < 1:
            attrs += f' opacity="{it.alpha:g}"'
        if it.dirty:
            d = _d(list(svg_pathops.svg_commands(it.path)))
        else:
            d = _d(it.cmds)
            if it.evenodd:
                attrs += ' fill-rule="evenodd"'
        body.append(f'<path {attrs} d="{d}"/>')
    if any("xlink:" in b for b in body):
        root = root[:-1] + ' xmlns:xlink="http://www.w3.org/1999/xlink">'
    return "\n".join([root, *body, "</svg>"])


def _drawn(items) -> int:
    return sum(sum(1 for p in it.el.iter() if _local(p) == "path") if it.el is not None else 1 for it in items)


def _drop_slivers(items) -> list[_Item]:
    return [it for it in items if it.frozen or _area(it.path) >= SLIVER]


def optimize(text: str, level: str = LEVEL) -> tuple[str, dict[str, int]]:
    """Pure geometry, no rendering. stats always holds "in" and "out": drawn paths before and after, group children counted."""
    if level not in LEVELS:
        raise ValueError(f"unknown level {level!r}; known: {', '.join(LEVELS)}")
    svg = _flat(text)
    stats = {"in": len(svg.shapes())}
    items = _drop_slivers(_items(svg))
    if level != "flat":
        items = _drop_slivers(_merge(_drop_hidden(items, stats), stats))
    if level == "healed":
        _heal(items, stats)
    stats["out"] = _drawn(items)
    return _write(svg, items), stats


@dataclass(frozen=True)
class Delta:
    worst: int  # largest channel difference on any pixel once both 512 px renders are box-reduced to 128 px
    mean: float  # mean of the per-pixel largest channel difference at 512 px, 0..1
    blob: int  # 512 px pixels left after a 3x3 min filter over "difference > NOTICE": a change wider than half a unit

    @property
    def ok(self) -> bool:
        return self.blob == 0 and self.worst <= WORST and self.mean <= MEAN


def _raster(text: str):
    return fetch.rasterize(text, SIZE).convert("RGBa")


def _diff(a, b):
    """Per-pixel largest channel difference, one band."""
    bands = ImageChops.difference(a, b).split()
    out = bands[0]
    for band in bands[1:]:
        out = ImageChops.lighter(out, band)
    return out


def _delta(ref, after: str) -> Delta:
    b = _raster(after)
    diff = _diff(ref, b)
    hist = diff.histogram()
    blob = diff.point(lambda v: 255 if v > NOTICE else 0).filter(ImageFilter.MinFilter(3)).histogram()[255]
    small = _diff(ref.reduce(REDUCE), b.reduce(REDUCE)).histogram()
    worst = max((v for v, n in enumerate(small) if n), default=0)
    mean = sum(v * n for v, n in enumerate(hist)) / (SIZE * SIZE * 255)
    return Delta(worst, mean, blob)


def measure(before: str, after: str) -> Delta:
    return _delta(_raster(before), after)


@dataclass(frozen=True)
class Result:
    text: str
    level: str  # "raw" when nothing passed
    stats: dict[str, int]
    delta: Delta | None
    tried: dict[str, str]  # level → why it was rejected
    size: int  # length of the input text

    def row(self) -> dict:
        raw = self.level == "raw"
        return {
            "level": self.level,
            "shapes": [0, 0] if raw else [self.stats["in"], self.stats["out"]],
            "bytes": [self.size, len(self.text)],
            "worst": 0 if raw else self.delta.worst,
            "mean": 0 if raw else round(self.delta.mean, 5),
            "stats": self.stats,
            "tried": self.tried,
        }


def guarded(text: str, level: str = LEVEL) -> Result:
    """The highest level, from `level` down, whose output renders like the input; the input itself when none does."""
    ref = _raster(text)
    tried: dict[str, str] = {}
    for lv in reversed(LEVELS[: LEVELS.index(level) + 1]):
        try:
            out, stats = optimize(text, lv)
        except Exception as e:  # picosvg and pathops raise plain errors
            tried[lv] = f"{type(e).__name__}: {e}"
            continue
        if (err := fixups.picosvg_ok(out)) is not None:
            tried[lv] = err
            continue
        d = _delta(ref, out)
        if d.ok:
            return Result(out, lv, stats, d, tried, len(text))
        tried[lv] = f"worst {d.worst}, mean {d.mean:.4f}, blob {d.blob}"
    return Result(text, "raw", {}, None, tried, len(text))


ORDER = ("raw", *LEVELS)  # lowest first


def summary(rows: dict[str, dict]) -> str:
    """One line: files per level, shapes and bytes before → after."""
    counts = {lv: sum(1 for r in rows.values() if r["level"] == lv) for lv in reversed(ORDER)}
    levels = ", ".join(f"{n} {'unoptimized' if lv == 'raw' else lv}" for lv, n in counts.items() if n)
    shapes = [sum(r["shapes"][i] for r in rows.values()) for i in (0, 1)]
    size = [sum(r["bytes"][i] for r in rows.values()) for i in (0, 1)]
    return f"optimized: {levels}; shapes {shapes[0]} → {shapes[1]}; bytes {size[0]} → {size[1]}"


def report(rows: dict[str, dict], log=print) -> bool:
    """The summary, the passes' counts and every fallback; False when a file stayed unoptimized."""
    log(summary(rows))
    totals: dict[str, int] = {}
    for r in rows.values():
        for k, v in r["stats"].items():
            if k not in ("in", "out"):
                totals[k] = totals.get(k, 0) + v
    if totals:
        log(", ".join(f"{k} {totals[k]}" for k in sorted(totals)))
    top = max((ORDER.index(r["level"]) for r in rows.values()), default=0)
    fell = [
        f"  {rid}  {r['level']}  {lv}: {why}"
        for rid, r in sorted(rows.items())
        if ORDER.index(r["level"]) < top
        for lv, why in r["tried"].items()
    ]
    if fell:
        log("fell back:")
        for line in fell:
            log(line)
    return all(r["level"] != "raw" for r in rows.values())


def sheet(n: int = 40, size: int = 256) -> Path:
    """Before, after and their difference ×8 for the `n` derived files that changed most; returns the PNG."""
    import json

    from PIL import Image

    from . import recipes, redraw, trial
    from .emoji import by_key

    rows = json.loads((recipes.DERIVED / "optimize.json").read_text(encoding="utf-8"))
    book = recipes.load()
    keys = by_key()
    worst = sorted((rid for rid in rows if rid in book), key=lambda rid: (-rows[rid]["mean"], rid))[:n]
    grid = []
    for rid in worst:
        r, row = book[rid], rows[rid]
        before = fetch.rasterize(redraw.render(r), size)
        after = fetch.rasterize(recipes.svg_path(rid, r.draft).read_text(encoding="utf-8"), size)
        d = _diff(before.convert("RGBa"), after.convert("RGBa")).point(lambda v: min(255, v * 8))
        diff = Image.merge("RGBA", (d, d, d, Image.new("L", d.size, 255)))
        label = f"{keys[r.key].text} {rid}\n{row['level']}, worst {row['worst']}\n{row['shapes'][0]} → {row['shapes'][1]} shapes"
        grid.append((label, [("before", before), ("after", after), ("difference ×8", diff)]))
    out = trial.SHEETS / "optimize.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    trial.grid(grid, cell=size).save(out)
    return out


def code() -> str:
    """What an optimized file depends on: this module and its SVG libraries."""
    from importlib.metadata import version

    h = hashlib.sha1(Path(__file__).read_bytes())
    for dist in ("picosvg", "skia-pathops", "resvg-cli"):
        h.update(version(dist).encode())
    return h.hexdigest()
