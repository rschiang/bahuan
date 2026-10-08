"""`steamer parts`: what shapes each face master is made of, and the part catalog.

A *shape index* is the position of a shape element in document order of a
fixed-up master (`fixups.apply`, so Illustrator class styles are already
inline). `art/parts.toml` and the `keep` op in `art/recipes.toml` both select by
that index, so the indexing lives here and `redraw.py` imports it.

Outputs, all under sheets/:
  parts-<era>.tsv        one row per shape of every face master
  parts-map/<era>/*.png  the master with each shape's index drawn on it
  face-parts-match.tsv   which blob face holds a part of a missing face
"""

import tempfile
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from xml.etree import ElementTree as ET

from .emoji import ROOT, subgroups
from .eras import catalog
from .fixups import SVG_NS, apply, own_fill

PARTS = ROOT / "art" / "parts.toml"
SHEETS = ROOT / "sheets"
BLOB_ERA = "android-7.1"
MATCH_ERAS = ("android-16", "latest")
MATCH_TOP = 10  # donors listed per missing master
BBOX_TOLERANCE = 0.5  # how far a parts.toml bbox may drift before lint complains
GRID = 24  # silhouette sampling grid for the normalized shape signature
MATCH_IOU = 0.75  # silhouette overlap at which two shapes count as the same component;
# a component redrawn in another era lands in the 0.75-0.99 band, below it is a different thing

SHAPES = {
    f"{{{SVG_NS}}}{t}" for t in ("path", "circle", "ellipse", "polygon", "polyline", "rect", "line")
}
HIDDEN = {
    f"{{{SVG_NS}}}{t}" for t in ("defs", "clipPath", "mask", "symbol", "marker", "pattern")
}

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


def _paths(text: str):
    """(element, SVGPath in user units) per shape, ancestor transforms baked in."""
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
                out.append((c, p.apply_transform(t) if t != Affine2D.identity() else p))
            walk(c, t)

    root = ET.fromstring(text)
    start = Affine2D.identity()
    if raw := root.get("transform"):
        start = Affine2D.fromstring(raw)
    walk(root, start)
    return out


def shape_boxes(text: str) -> list[Box]:
    """(x, y, w, h) per shape, in the same order as `shapes()`."""
    boxes = []
    for _, p in _paths(text):
        b = p.bounding_box()
        boxes.append((b.x, b.y, b.w, b.h))
    return boxes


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


def signatures(text: str) -> list[tuple[str, str]]:
    """(exact, normalized) signature per shape.

    `exact` is the path data as drawn, so it only matches art copied between
    masters. `normalized` is the shape's silhouette: scaled by its longer side
    into a GRID x GRID box, centred, and sampled at cell centres. Scaling each
    axis separately would make every round thing match every other round thing,
    eyes included, so aspect ratio is kept.
    """
    from picosvg.svg_pathops import skia_path
    from picosvg.svg_transform import Affine2D

    out = []
    for _, p in _paths(text):
        b = p.bounding_box()
        side = max(b.w, b.h)
        s = GRID / side if side > 1e-6 else 1.0
        dx, dy = (GRID - b.w * s) / 2, (GRID - b.h * s) / 2
        norm = p.apply_transform(Affine2D(s, 0, 0, s, -b.x * s + dx, -b.y * s + dy))
        sk = skia_path(norm.as_cmd_seq(), norm.fill_rule)
        sk.simplify(fix_winding=True)
        bits = "".join(
            "1" if sk.contains((x + 0.5, y + 0.5)) else "0"
            for y in range(GRID)
            for x in range(GRID)
        )
        out.append((p.d, bits))
    return out


def face_keys(era: str) -> list[str]:
    """Face-subgroup keys with a vector master in this era, in emoji-test order."""
    idx, sg = catalog()[era].index(), subgroups()
    return [
        e.key
        for name in FACE_SUBGROUPS
        for e in sg[name]
        if idx.get(e.key, {}).get("format") == "svg" and "alias_of" not in idx.get(e.key, {})
    ]


def gap_keys(era: str = BLOB_ERA) -> list[str]:
    """Face keys this era has no master for — the faces that need composing."""
    idx = catalog()[era].index()
    sg = subgroups()
    return [e.key for name in FACE_SUBGROUPS for e in sg[name] if e.key not in idx]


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


def iou(a: int, b: int) -> float:
    """Silhouette overlap of two normalized signatures, 0..1."""
    union = (a | b).bit_count()
    return (a & b).bit_count() / union if union else 0.0


def _dup_groups(sigs: dict[str, list[tuple[str, str]]]) -> dict[str, dict[int, int]]:
    """Shapes whose path data is identical: art copied between masters."""
    buckets: dict[str, list[tuple[str, int]]] = {}
    for key, rows in sigs.items():
        for i, (d, _) in enumerate(rows):
            buckets.setdefault(d, []).append((key, i))
    out: dict[str, dict[int, int]] = {}
    for gid, members in enumerate((m for m in buckets.values() if len(m) > 1), 1):
        for key, i in members:
            out.setdefault(key, {})[i] = gid
    return out


def _norm_groups(sigs: dict[str, list[tuple[str, str]]]) -> dict[str, dict[int, int]]:
    """Shapes with the same silhouette: the same component, redrawn or resized."""
    reps: list[tuple[int, int]] = []  # (signature, group id), first member wins
    seen: dict[str, dict[int, int]] = {}
    counts: dict[int, int] = {}
    for key, rows in sigs.items():
        for i, (_, bits) in enumerate(rows):
            m = int(bits, 2)
            gid = next((g for mask, g in reps if iou(m, mask) >= MATCH_IOU), 0)
            if not gid:
                gid = len(reps) + 1
                reps.append((m, gid))
            seen.setdefault(key, {})[i] = gid
            counts[gid] = counts.get(gid, 0) + 1
    return {
        key: {i: gid for i, gid in rows.items() if counts[gid] > 1} for key, rows in seen.items()
    }


def inventory(era: str, keys: list[str] | None = None) -> list[list[str]]:
    rows = []
    wanted = keys or face_keys(era)
    sigs = {k: signatures(master_text(era, k)) for k in wanted}
    dup, norm = _dup_groups(sigs), _norm_groups(sigs)
    for key in wanted:
        text = master_text(era, key)
        for i, (el, box) in enumerate(zip(shapes(text), shape_boxes(text))):
            x, y, w, h = box
            rows.append([
                key, str(i), own_fill(el) or "-",
                f"{x:.1f}", f"{y:.1f}", f"{w:.1f}", f"{h:.1f}", f"{w * h:.0f}",
                str(dup.get(key, {}).get(i, "")) or "-",
                str(norm.get(key, {}).get(i, "")) or "-",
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
        ["key", "index", "fill", "x", "y", "w", "h", "area", "dup_group", "norm_group"],
        rows,
    )
    log(f"{p.relative_to(ROOT)}: {len(rows)} shapes")
    return p


def match(gaps: list[str] | None = None, donor_era: str = BLOB_ERA) -> list[list[str]]:
    """Per shape of a face the blob era lacks, the blob shapes that could play it.

    Ranking whole masters is useless here — a plain round head matches thirty
    blob faces equally well — so each row names one shape of the missing master
    and one blob shape that fits it: `donor` is the face to take it from and
    `donor_index` the index to `keep`.
    """
    donors = {k: signatures(master_text(donor_era, k)) for k in face_keys(donor_era)}
    flat = [
        (k, i, d, int(n, 2)) for k, sigs in donors.items() for i, (d, n) in enumerate(sigs)
    ]

    rows = []
    for key in gaps if gaps is not None else gap_keys(donor_era):
        for era in MATCH_ERAS:
            if catalog()[era].index().get(key, {}).get("format") != "svg":
                continue
            text = master_text(era, key)
            els, boxes = shapes(text), shape_boxes(text)
            for i, ((d, n), el, box) in enumerate(zip(signatures(text), els, boxes)):
                mine = int(n, 2)
                scored = [
                    (iou(mine, mask), dk, di, dd == d)
                    for dk, di, dd, mask in flat
                    if iou(mine, mask) >= MATCH_IOU
                ]
                # Best overlap first; on a tie prefer the donor that is least
                # art to dig the part out of.
                hits = sorted(scored, key=lambda h: (-h[0], len(donors[h[1]]), h[1], h[2]))[:MATCH_TOP]
                head = [key, era, str(i), own_fill(el) or "-", *(f"{v:.1f}" for v in box)]
                if not hits:
                    rows.append([*head, "0", "-", "-", "0.00", "-"])
                for rank, (score, dk, di, same) in enumerate(hits, 1):
                    rows.append(
                        [*head, str(rank), dk, str(di), f"{score:.2f}", "dup" if same else "-"]
                    )
    return rows


def match_tsv(out_dir: Path = SHEETS, log=print) -> Path:
    rows = match()
    p = _tsv(
        out_dir / "face-parts-match.tsv",
        ["key", "era", "index", "fill", "x", "y", "w", "h",
         "rank", "donor", "donor_index", "iou", "same_path"],
        rows,
    )
    log(f"{p.relative_to(ROOT)}: {len(set(r[0] for r in rows))} missing faces, {len(rows)} rows")
    return p


def _viewbox(text: str) -> Box:
    vb = ET.fromstring(text).get("viewBox", "0 0 128 128").replace(",", " ").split()
    return tuple(float(v) for v in vb[:4])  # type: ignore[return-value]


def map_png(era: str, key: str, out: Path, size: int = 384) -> Path:
    """The master at `size` px with every shape's index drawn at its box centre."""
    from PIL import Image, ImageDraw

    from .fetch import render_one
    from .sheets import _font

    text = master_text(era, key)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        svg = Path(tmp) / f"emoji_u{key}.svg"
        png = Path(tmp) / "out.png"
        svg.write_text(text, encoding="utf-8")
        render_one(svg, "svg", png, size)
        art = Image.open(png).convert("RGBA")
    im = Image.new("RGBA", art.size, "white")
    im.alpha_composite(art)
    d = ImageDraw.Draw(im)
    vx, vy, vw, vh = _viewbox(text)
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
