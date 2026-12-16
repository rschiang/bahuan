"""`steamer gallery` and `steamer import-gallery`.

The gallery is a static app (gallery/index.html) with one page per Unicode
group, one section per subgroup, plus a page per set from
selection/groups.toml, and one sprite sheet per subgroup or set. Each row
carries a sameness tier per era (`s`: 1 same file, 2 same drawing as the era
before it) so unchanged art collapses into a line. Choices made in it come
back as JSON:

    {"subgroup": {"food-fruit": "android-12"}, "override": {"1f34a": null},
     "approve": ["1f973"]}

where null removes the entry and `approve` names draft recipes to ship.
`import-gallery` applies that to the manifest and art/recipes.toml.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import cache
from pathlib import Path

from PIL import Image, ImageChops

from .emoji import ROOT, by_key, cluster_key, subgroups
from . import sets
from .eras import catalog
from .manifest import MANIFEST, Manifest, drop_overrides, set_entry
from .recipes import approve as approve_recipes, fix_keys, load as load_recipes, render_path, ships
from .resolve import Resolver
from .sheets import derived_id, group_eras, load_groups, sheet_entries, sheet_eras, with_derived

GALLERY = ROOT / "gallery"
TEMPLATE = Path(__file__).with_name("gallery.html")
TILE = 144  # px per sprite cell: the page's largest tile (72 CSS px) at 2x; one of recipes.PREVIEWS
THUMB = 72  # px of the era renders that say an era has the emoji and that `tier` compares
FULL = 512  # px of the era renders a sprite cell is scaled down from
CHUNK = 100  # rows per sprite; WebP tops out at 16383px

SKELETON = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
    "</head><body>{}</body></html>\n"
)

NEAR = 32  # below this, two renders are the same drawing from different masters


@cache
def _distance(a: Path, b: Path) -> int:
    """98th-percentile channel difference of the two renders at 24px, premultiplied."""
    x, y = (Image.open(p).convert("RGBA").convert("RGBa").resize((24, 24), Image.Resampling.BOX) for p in (a, b))
    d = ImageChops.difference(x, y).tobytes()
    px = sorted(max(d[i:i + 4]) for i in range(0, len(d), 4))
    return px[int(len(px) * 0.98)]


def tier(sha_a: str, png_a: Path, sha_b: str, png_b: Path) -> int:
    """1: the same file; 2: looks the same; 0: a different drawing."""
    if sha_a == sha_b:
        return 1
    return 2 if _distance(png_a, png_b) < NEAR else 0


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower().replace("&", "and")).strip("-")


def _tile(p: Path) -> Image.Image:
    """A render as a sprite cell: an era's 512px render scaled down, a derived preview as it is."""
    im = Image.open(p).convert("RGBA")
    return im if im.size == (TILE, TILE) else im.resize((TILE, TILE), Image.Resampling.LANCZOS)


def build(out: Path = GALLERY, log=print) -> Path:
    recipes = load_recipes()
    fixes = fix_keys()
    m = Manifest.load()
    r = Resolver(m)
    picks = r.resolve_all()
    cat = catalog()
    (out / "sprites").mkdir(parents=True, exist_ok=True)

    data = {
        "eras": {
            e.id: {"title": e.title, "vector": e.vector, "avoid": e.avoid, "note": e.note}
            for e in cat.values()
        },
        "fallback": m.fallback,
        "subgroups": [],
    }
    data["eras"]["derived"] = {
        "title": "derived from art/recipes.toml, or drawn by hand in art/fixes/",
        "vector": True, "avoid": False,
        "note": "recipe or fix art; drafts are not in the font until approved",
    }
    for name in dict.fromkeys(rec.variant for rec in recipes.values() if rec.variant):
        data["eras"][f"derived@{name}"] = {
            "title": f"variant {name}: one of several draft drawings; approving it drops the others",
            "vector": True, "avoid": False, "note": "",
        }
    a11 = cat["android-11"].index()

    def page(name, group, rows, eras, sprite_stem, **extra) -> dict:
        sheets = [
            Image.new("RGBA", (TILE * len(eras), TILE * min(CHUNK, len(rows) - i)))
            for i in range(0, len(rows), CHUNK)
        ]
        out_rows = []
        for y, e in enumerate(rows):
            have, bordered, s = [], [], []
            cells: list[tuple[int, Path]] = []  # column → the render its tile is made from
            prev: tuple[str, Path] | None = None
            for x, era in enumerate(eras):
                if (rid := derived_id(era, e.key)) is not None:
                    src = render_path(rid, TILE)
                    ok = (rid in recipes or rid in fixes) and src.exists()
                    same = False
                    s.append(0)
                    prev = None
                else:
                    idx = cat[era].index()
                    p = cat[era].render_path(e.key, THUMB)
                    src = cat[era].render_path(e.key, FULL)
                    ok = e.key in idx and p.exists()
                    same = ok and era not in m.avoid and a11.get(e.key, {}).get("sha") == idx[e.key]["sha"]
                    if cat[era].generator:
                        s.append(0)
                        prev = None
                    else:
                        s.append(tier(*prev, idx[e.key]["sha"], p) if ok and prev else 0)
                        prev = (idx[e.key]["sha"], p) if ok else None
                have.append(1 if ok else 0)
                bordered.append(1 if same else 0)
                if ok:
                    cells.append((x, src))
            for (x, _), tile in zip(cells, pool.map(_tile, (src for _, src in cells))):
                sheets[y // CHUNK].alpha_composite(tile, (x * TILE, (y % CHUNK) * TILE))
            pk = picks[e.key]
            rec = recipes.get(e.key)
            vr = [era.partition("@")[2] for era in eras if era.startswith("derived@") and derived_id(era, e.key) in recipes]
            out_rows.append({
                "k": e.key, "t": e.text, "n": e.name, "v": e.version, "sg": e.subgroup,
                "have": have, "b": bordered, "s": s, "pick": pk.era, "why": pk.why,
                **({"cl": cl} if (cl := cluster_key(e.key)) != e.key else {}),
                **({"ov": m.override[e.key]} if e.key in m.override else {}),
                **({"dv": f"{rec.era}:{rec.src}"} if rec else {}),
                **({"dr": 1} if rec and rec.draft else {}),
                **({"fam": rec.family} if rec and rec.family not in ("", e.key) else {}),
                **({"fx": 1} if e.key in fixes else {}),
                **({"vr": vr} if vr else {}),
            })
        sprites = []
        for i, sheet in enumerate(sheets):
            sprites.append(f"sprites/{sprite_stem}{f'-{i + 1}' if len(sheets) > 1 else ''}.webp")
            saves.append(pool.submit(sheet.save, out / sprites[-1], "WEBP", quality=82, method=4))
        return {
            "name": name, "group": group, "eras": eras, "sprites": sprites, "chunk": CHUNK,
            "rows": out_rows, **extra,
        }

    # Sets first, so they head the rail; "set: " keeps `mail` apart from the subgroup.
    lookup = by_key()
    saves = []  # WebP encoding releases the GIL, so sprites encode while the next page is built
    with ThreadPoolExecutor() as pool:  # decoding and scaling the renders is most of a build
        for name, g in load_groups().items():
            rows = [lookup[k] for k in g["keys"]]
            data["subgroups"].append(page(
                f"set: {name}", "Sets", rows, group_eras(rows, recipes, fixes), f"set-{slug(name)}",
                manifest=None, total=len(rows), set=True, era=g.get("era"), why=g.get("why", ""),
            ))
        for sg, entries in subgroups().items():
            rows = sheet_entries(entries)
            data["subgroups"].append(page(
                sg, entries[0].group, rows, with_derived(rows, sheet_eras(sg), recipes, fixes), slug(sg),
                manifest=m.subgroup.get(sg), total=len(entries),
            ))
        for f in saves:
            f.result()

    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    (out / "page.html").write_text(page, encoding="utf-8")  # body only, for an Artifact
    (out / "index.html").write_text(SKELETON.format(page), encoding="utf-8")
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    log(f"gallery: {len(data['subgroups'])} subgroups, {size / 1e6:.1f} MB in {out.relative_to(ROOT)}/")
    return out


def import_choices(path: str | Path, manifest: Path = MANIFEST, recipes: Path | None = None) -> list[str]:
    """Apply gallery choices: era picks to the manifest (comments kept), approvals to the recipes.

    Nothing is written until every check passed. Era picks are cleaned first:
    an avoided era is relabelled to a later era holding the same file, and an
    override that a fix or recipe makes dead, or that changes no pick, is left out.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    keys, sgs, cat = by_key(), subgroups(), catalog()
    sub: dict[str, str | None] = dict(data.get("subgroup", {}))
    ov: dict[str, str | None] = dict(data.get("override", {}))
    approve: list[str] = list(data.get("approve", ()))

    for sg in sub:
        if sg not in sgs:
            raise ValueError(f"unknown subgroup {sg!r}")
    for key in (*ov, *(a.partition("@")[0] for a in approve)):
        if key not in keys:
            raise ValueError(f"unknown emoji key {key!r}")
    for era in (*sub.values(), *ov.values()):
        if era is not None and era not in cat:
            raise ValueError(f"unknown era {era!r}")
    all_recipes = load_recipes(recipes)
    for rid in approve:
        if rid not in all_recipes or not all_recipes[rid].draft:
            raise ValueError(f"{rid} has no draft recipe to approve")
    blocks = list(dict.fromkeys(all_recipes[k].family or k for k in approve))
    approving = list(dict.fromkeys(r.key for k, r in all_recipes.items() if (r.family or k) in blocks))

    m = Manifest.load(manifest)
    done = []
    for key, era in ov.items():
        # An avoided era is often picked for art a later era ships unchanged: name that era.
        if era in m.avoid and (sha := cat[era].index().get(key, {}).get("sha")):
            twin = next(
                (
                    e.id
                    for e in cat.values()
                    if e.id not in m.avoid and not e.generator and e.index().get(key, {}).get("sha") == sha
                ),
                None,
            )
            if twin:
                ov[key] = twin
                done.append(f"relabel {keys[key].text} {key}: {era} → {twin} (same file)")
    for key in [k for k, era in ov.items() if era is not None]:
        if key in approving or ships(key, all_recipes):
            del ov[key]
            done.append(f"skip {keys[key].text} {key}: a fix or recipe ships for it")

    # An override that moves no pick of its family is noise; each is judged with the earlier ones gone.
    r = Resolver(sets.apply_choices(m, {"subgroup": sub, "override": ov}))
    for key, era in list(ov.items()):
        if era is None:
            continue
        bare = Resolver(replace(r.m, override={k: v for k, v in r.m.override.items() if k != key}))
        root = r.root_of(key)
        without = bare.resolve_family(root)
        if all(without[k].era == p.era for k, p in r.resolve_family(root).items()):
            done.append(f"skip {keys[key].text} {key} = {era}: changes nothing")
            r = bare
            if key in m.override:
                ov[key] = None
            else:
                del ov[key]
    # What the manifest already says stays as written, hand-made comment included.
    ov = {k: era for k, era in ov.items() if era != m.override.get(k)}

    for sg, era in sub.items():
        done.append(("unset " if era is None else "set ") + set_entry(sg, era, path=manifest) + (f" = {era}" if era else ""))
    for key, era in ov.items():
        note = keys[key].text if era else None
        done.append(("unset " if era is None else "set ") + set_entry(key, era, note, path=manifest) + (f" = {era}" if era else ""))
    if blocks:
        approve_recipes(blocks, path=recipes)
        done += [f"approved {b}" for b in blocks]
        done += [f"unset override.{k}: its recipe ships now" for k in drop_overrides(approving, path=manifest)]
    return done
