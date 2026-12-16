"""What recipes exist and where their outputs live: the model and parser of art/recipes.toml.

A recipe takes one upstream master, the donor, through a set of ops (`Ops`) and
draws other masters on top (`Layer`); `redraw.py` is the engine that renders it.
art/derived/emoji_u<id>.svg is generated from each table; a table marked
`draft = true` lands in art/derived/draft/ instead, which materialize.py does
not read, until `steamer approve` clears the flag.
"""

import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import palette
from .emoji import ROOT, key_from_filename, toned
from .parts import Box

RECIPES = ROOT / "art" / "recipes.toml"
DERIVED = ROOT / "art" / "derived"
DRAFT = DERIVED / "draft"
DERIVED_PNG = DERIVED / "png"
FIXES = ROOT / "art" / "fixes"
PREVIEWS = (72, 144)  # px: contact sheets and the gallery's look-alike test; the gallery's 2x tiles

# Every key a recipe table ("table"), a layer ("layer") or both may hold, ops in the order the engine runs them.
KEYS: tuple[tuple[str, str, str], ...] = (
    ("from", "both", '"era:key" of the donor master'),
    ("part", "layer", "a name from art/parts.toml instead of `from`; `keep` then counts within the part"),
    ("why", "table", "what the art is, one lowercase sentence"),
    ("draft", "table", "true keeps the art in art/derived/draft/, out of the font, until `steamer approve`"),
    ("overflow", "table", "true says the art leaves the 128 canvas on purpose"),
    ("tones", "both", "a `[tones.*]` table: each skin-tone member takes the toned master and the table's recolor/fill"),
    ("retone", "both", "a `[tones.*]` table: each skin-tone member recolours this same master by the table"),
    ("untoned", "table", "`{ from = … }` plus ops: the untoned emoji is drawn from another master; needs `tones` or `retone`"),
    ("pair", "table", "the ZWJ spelling of a two-person drawing (or true): expands into its 25 tone pairs; needs `retone`"),
    ("second", "both", "in a `pair` table: this part follows the second person's tone"),
    ("strip", "both", "delete every element whose id contains one of these names"),
    ("subpath", "both", "keep only subpath N of each `<path>`"),
    ("keep", "both", "keep these shapes by index, `[0, 1, [45, 46]]`; every index counts the master's shapes as `steamer parts` numbers them, whatever earlier ops removed"),
    ("cut", "both", "delete the shapes, and `<use>` copies, whose box is one of `[[x, y, w, h], …]`"),
    ("clip", "both", "`[x, y, w, h]` in the master's coordinates: only what lies inside stays"),
    ("flatten", "both", "true: each gradient becomes its first stop; see-through shapes go, unless `paint`, `opacity` or `spare` names them"),
    ("spare", "both", "shapes `flatten` leaves exactly as drawn"),
    ("drop", "both", "delete elements with one of these fills, as they are after `flatten`"),
    ("recolor", "both", '`{ "#old" = colour }`: repaint fills, strokes and gradient stops'),
    ("paint", "both", "`{ index = colour }`: fill that shape solid"),
    ("opacity", "both", "`{ index = 0–1 }`: that shape's opacity"),
    ("fill", "both", "colour for shapes that have none and would default to black"),
    ("stroke", "both", "`{ color, width, on = [fills] }`: add a round-joined stroke, fills kept"),
    ("outline", "both", "`{ color, width, dash = [on, off] }`: draw the shapes as unfilled strokes"),
    ("trim", "both", "clip to the silhouette (the shapes of shape 0's fill) shrunk by this many units; on a table it also clips the layers"),
    ("scale", "both", "scale about the bounding-box centre"),
    ("at", "both", "`[x, y]`: put the bounding-box centre there"),
    ("rotate", "both", "degrees clockwise about the centre"),
    ("mirror", "both", "true flips horizontally"),
    ("add", "table", "`[[<key>.add]]` layers: other masters drawn on top in file order, each with its own ops"),
)
COLOURS = "A colour is `#rrggbb` or a name from art/palette.toml."
TABLE_KEYS = frozenset(k for k, where, _ in KEYS if where != "layer")
LAYER_KEYS = frozenset(k for k, where, _ in KEYS if where != "table")


@dataclass(frozen=True, kw_only=True)
class Ops:
    """What one master goes through: shared by a recipe's donor and every layer."""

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
    flatten: bool = False  # gradients become their first stop; translucent overlays go
    cut: tuple[Box, ...] = ()  # delete the shapes whose bounding box is one of these
    paint: dict[int, str] = field(default_factory=dict)  # fill shape N of the master
    stroke: "Stroke | None" = None  # add a stroke around the shapes, keeping their fill
    strip: tuple[str, ...] = ()  # delete the elements whose id contains one of these
    tones: str = ""  # a [tones.*] table: a skin-tone member takes the master's toned twin and the table's ops
    retone: str = ""  # a [tones.*] table: a skin-tone member recolours the same master by the table
    second: bool = False  # in a `pair` recipe: follows the second person's tone
    shared: frozenset = frozenset()  # recolor keys that came from a tones table, not from the recipe
    clip: tuple | None = None  # [x, y, w, h] in the master's own coordinates: only what lies inside stays
    spare: tuple[int, ...] = ()  # shapes `flatten` leaves as drawn, gradient and opacity included
    trim: float | None = None  # clip to the silhouette shrunk by this much (a recipe's trim clips its layers too)
    opacity: dict[int, float] = field(default_factory=dict)  # opacity of shape N of the master, 0 to 1


@dataclass(frozen=True)
class Layer(Ops):
    """A master, or a named part of one, drawn on top of the donor.

    `keep` selects shapes by index; with `part` set it selects among the part's
    own shapes instead, so `part = "eyes.wide", keep = [0]` is one lens.
    Placement puts the layer's bounding-box centre at `at` in the 128x128
    canvas, scaled, rotated and mirrored about that centre.
    """

    era: str = ""
    src: str = ""
    part: str = ""


@dataclass(frozen=True)
class Recipe(Ops):
    key: str
    era: str  # donor era id, from "era:key"
    src: str  # donor key
    why: str
    add: tuple[Layer, ...] = ()  # masters drawn on top, in order
    draft: bool = False  # keep out of the font until `steamer approve`
    overflow: bool = False  # drawn past the canvas on purpose; lint asks for it to be said
    family: str = ""  # the base key a skin-tone member was expanded from (the base carries its own)
    variant: str = ""  # one of several candidate drawings of `key`, from a `["key@name"]` table
    pair: str = ""  # two people: the ZWJ spelling whose first and last codepoints take the two tones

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


# ── parsing ──────────────────────────────────────────────────────────────────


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


def _ops(t: dict, key: str) -> dict:
    """The ops of one table or layer as `Ops` constructor arguments (all but `shared`)."""
    return dict(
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


def _layer(t: dict, key: str) -> Layer:
    era, _, src = t.get("from", "").partition(":")
    return Layer(era=era, src=src, part=t.get("part", ""), **_ops(t, key))


def _recipe(key: str, t: dict) -> Recipe:
    era, _, src = t.get("from", "").partition(":")
    return Recipe(
        key=key,
        era=era,
        src=src,
        why=t.get("why", ""),
        add=tuple(_layer(x, key) for x in t.get("add", ())),
        draft=t.get("draft", False),
        overflow=t.get("overflow", False),
        pair=key.partition("@")[0] if t.get("pair") is True else t.get("pair", ""),
        **_ops(t, key),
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


def _unknown(t: dict, allowed: frozenset, where: str) -> None:
    for k in t:
        if k not in allowed:
            raise ValueError(f"{where}: unknown key {k!r}")


def _check_keys(table: str, t: dict) -> None:
    """A misspelt key would be ignored silently; refuse it."""
    _unknown(t, TABLE_KEYS, f"recipes.toml [{table}]")
    if isinstance(t.get("untoned"), dict):
        _unknown(t["untoned"], TABLE_KEYS, f"recipes.toml [{table}] untoned")
    for n, layer in enumerate(t.get("add", ())):
        _unknown(layer, LAYER_KEYS, f"recipes.toml [{table}] add[{n}]")


def parse(text: str, tones: dict | None = None) -> dict[str, Recipe]:
    """Every recipe of a recipes.toml text by id; one with `tones`, `retone` or `pair` comes back as its whole skin-tone family.

    A table named `"key@name"` is a variant of `key`: its members are `key@name`,
    `<toned key>@name`, and all of them have `family = "key@name"` when toned.
    `tones` adds tone tables the text may name without defining them.
    """
    doc = tomllib.loads(text)
    tones = {**(tones or {}), **doc.pop("tones", {})}
    for name, entries in tones.items():
        for tone, ops in entries.items():
            if set(ops) - {"recolor", "fill"}:
                raise ValueError(f"recipes.toml tones.{name}.{tone}: only recolor and fill are allowed")
    out = {}
    for table, t in doc.items():
        _check_keys(table, t)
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


def load(path: Path | None = None) -> dict[str, Recipe]:
    """Every recipe in art/recipes.toml (or `path`) by id; `{}` when the file is missing."""
    path = RECIPES if path is None else path
    if not path.exists():
        return {}
    return parse(path.read_text(encoding="utf-8"))


# ── what ships ───────────────────────────────────────────────────────────────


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


def render_path(rid: str, size: int = 72) -> Path:
    """The preview of a recipe id (`key` or `key@variant`) or a fix."""
    return DERIVED_PNG / str(size) / f"{rid}.png"


def svg_path(rid: str, draft: bool) -> Path:
    return (DRAFT if draft else DERIVED) / f"emoji_u{rid}.svg"


# ── editing art/recipes.toml ─────────────────────────────────────────────────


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
