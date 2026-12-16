"""`steamer try` and `steamer parts --only`: review images that touch nothing in art/.

`run` renders a scratch file's recipe tables beside what ships now and their
donors, lints them and lists their off-palette colours, so a round can be
judged before `steamer put` lands anything.
"""

import tomllib
from pathlib import Path

from PIL import Image, ImageDraw

from . import palette, recipes, redraw
from .emoji import ROOT, by_key, toned
from .eras import catalog
from .fetch import rasterize
from .parts import master_text
from .recipes import Recipe
from .sheets import _font

SHEETS = ROOT / "sheets"
LABEL_W = 170  # px of the label column
GAP = 8
CAPTION = 14  # px above each cell: an 11px caption


def grid(rows, cell: int = 144, dark: bool = False) -> Image.Image:
    """`rows = [(label, [(caption, image | None), …])]` as one sheet; None is an empty outlined cell."""
    bg, fg, zebra, line = ("#1E1E1E", "#E6E6E6", "#282828", "#5A5A5A") if dark else ("#FFFFFF", "#202020", "#F2F2F2", "#BBBBBB")
    cols = max((len(cells) for _, cells in rows), default=0)
    row_h = CAPTION + cell + GAP
    im = Image.new("RGB", (LABEL_W + cols * (cell + GAP) + GAP, GAP + len(rows) * row_h), bg)
    d = ImageDraw.Draw(im)
    small, big = _font(11), _font(13)
    for r, (label, cells) in enumerate(rows):
        y = GAP + r * row_h
        if r % 2:
            d.rectangle([0, y - GAP // 2, im.width, y + row_h - GAP // 2 - 1], fill=zebra)
        d.multiline_text((GAP, y + CAPTION), label, fill=fg, font=big, spacing=4)
        for c, (caption, art) in enumerate(cells):
            x = LABEL_W + c * (cell + GAP)
            d.text((x, y), caption, fill=fg, font=small)
            if art is None:
                d.rectangle([x, y + CAPTION, x + cell - 1, y + CAPTION + cell - 1], outline=line)
                continue
            if art.size != (cell, cell):
                art = art.resize((cell, cell), Image.Resampling.LANCZOS)
            im.paste(art, (x, y + CAPTION), art)
    return im


def era_image(era: str, key: str, size: int) -> Image.Image | None:
    """The era's fetched 512px render of key, scaled down; None when the era lacks it."""
    e = catalog().get(era)
    if e is None or key not in e.index():
        return None
    p = e.render_path(key, 512)
    if not p.exists():
        return None
    return Image.open(p).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)


def ships_image(key: str, size: int, shipped: dict[str, Recipe], picks) -> Image.Image | None:
    """What the font draws for key now: its fix, its approved recipe, else its era pick."""
    fix = recipes.FIXES / f"emoji_u{key}.svg"
    if fix.exists():
        return rasterize(fix.read_text(encoding="utf-8"), size)
    r = shipped.get(key)
    if r is not None and not r.draft:
        return rasterize(redraw.render(r), size)
    pick = picks.get(key)
    if pick is None or not pick.era:
        return None
    return era_image(pick.era if catalog()[pick.era].vector else pick.vector, key, size)


def _short(era: str) -> str:
    return era.replace("android-", "a", 1)


def _rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(ROOT))
    except ValueError:
        return str(p)


def run(path, refs=(), tones=(), size: int = 144, dark: bool = False, out: Path | None = None, log=print) -> bool:
    """Render every table of a scratch file beside what ships; True when none has a problem."""
    from .resolve import resolve

    path = Path(path)
    file_tones = tomllib.loads(recipes.RECIPES.read_text(encoding="utf-8")).get("tones", {})
    try:
        cand = recipes.parse(path.read_text(encoding="utf-8"), tones=file_tones)
    except ValueError as e:
        log(str(e))
        return False
    shipped, picks, keys = recipes.load(), resolve(), by_key()
    tables: dict[str, list[str]] = {}  # emoji key → its tables, in scratch order
    for rid, r in cand.items():
        table = r.family or rid
        ids = tables.setdefault(table.partition("@")[0], [])
        if table not in ids:
            ids.append(table)

    rows, problems, svgs = [], {}, {}
    for key, ids in tables.items():
        pick = picks.get(key)
        emoji = keys[key].text if key in keys else "?"
        cells = [("ships", ships_image(key, size, shipped, picks))]
        donors = dict.fromkeys((cand[t].era, cand[t].src) for t in ids if t in cand)
        cells += [(f"{_short(era)}:{src}", era_image(era, src, size)) for era, src in donors]
        cells += [(_short(era), era_image(era, key, size)) for era in refs]
        for table in ids:
            name = table.partition("@")[2] or "new"
            errs = problems[table] = redraw.lint(cand, only={table}, landed=False)
            at = table[len(key):]
            for caption, rid in [(name, table), *((f"{name} {t}", toned(key, t) + at) for t in tones)]:
                if rid not in cand:
                    continue
                try:  # a broken table gets an empty cell; lint has usually said why
                    svgs[rid] = redraw.render(cand[rid])
                    art = rasterize(svgs[rid], size)
                except Exception as e:
                    art = None
                    if not any(str(e) in m for m in errs):
                        errs.append(f"recipes.toml [{rid}]: {e}")
                cells.append((caption, art))
        rows.append((f"{emoji} {key}\npick {pick.era if pick and pick.era else '-'}", cells))

    for key, ids in tables.items():
        for table in ids:
            errs = problems[table]
            log(f"[{table}] ok" if not errs else f"[{table}] {len(errs)} problems")
            for e in errs:
                log(f"  {e}")
            if table not in svgs:
                continue
            used = list(palette.colours(svgs[table]))
            off = [c for c in used if not palette.name_of(c, key)]
            if off:
                snaps = palette.snap(used, key)
                log("  off-palette: " + " · ".join(
                    f"{c} → {name} ΔE {d:.1f}" + (" (snaps)" if c in snaps else "")
                    for c in off
                    for name, _, d in palette.nearest(c, 1)
                ))
    out = out or SHEETS / f"try-{path.stem}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    grid(rows, size, dark).save(out, optimize=True)
    log(f"wrote {_rel(out)} ({len(tables)} emoji, {sum(len(v) for v in tables.values())} tables)")
    return not any(problems.values())


def _keep(spec: str) -> tuple:
    """`0`, `4,5,6,11`, `7-10` → a `keep` list."""
    out = []
    for part in spec.split(","):
        first, dash, last = part.strip().partition("-")
        out.append([int(first), int(last)] if dash else int(first))
    return tuple(out)


def only(era: str, key: str, specs, size: int = 144) -> Path:
    """One row: the whole master, then the master cut down to each spec's shapes."""
    whole = era_image(era, key, size) or rasterize(master_text(era, key), size)
    cells = [("all", whole)]
    for spec in specs:
        cells.append((spec, rasterize(redraw.render(Recipe(key, era, key, "", keep=_keep(spec))), size)))
    out = SHEETS / "parts-only" / f"{era}-{key}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    grid([(f"{era}:{key}", cells)], size).save(out, optimize=True)
    return out
