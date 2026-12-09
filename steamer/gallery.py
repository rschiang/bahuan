"""`steamer gallery` and `steamer import-gallery`.

The gallery is a static page (gallery/index.html) with one sprite sheet per
subgroup. Choices made in it come back as JSON:

    {"subgroup": {"food-fruit": "android-12"}, "override": {"1f34a": null}}

where null removes the entry. `import-gallery` applies that with `steamer set`.
"""

import json
import re
from pathlib import Path

from PIL import Image

from .emoji import ROOT, by_key, subgroups
from . import redraw
from .eras import catalog
from .manifest import MANIFEST, Manifest, set_entry
from .resolve import Resolver
from .sheets import group_eras, load_groups, sheet_entries, sheet_eras, with_derived

GALLERY = ROOT / "gallery"
TEMPLATE = Path(__file__).with_name("gallery.html")
TILE = 72
CHUNK = 200  # rows per sprite; WebP tops out at 16383px

SKELETON = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
    "</head><body>{}</body></html>\n"
)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower().replace("&", "and")).strip("-")


def build(out: Path = GALLERY, log=print) -> Path:
    recipes = redraw.load()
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
        "title": "derived from art/recipes.toml",
        "vector": True, "avoid": False,
        "note": "recoloured and recombined upstream art; drafts are not in the font",
    }
    a11 = cat["android-11"].index()

    def page(name, group, rows, eras, sprite_stem, **extra) -> dict:
        sheets = [
            Image.new("RGBA", (TILE * len(eras), TILE * min(CHUNK, len(rows) - i)))
            for i in range(0, len(rows), CHUNK)
        ]
        out_rows = []
        for y, e in enumerate(rows):
            have, bordered = [], []
            for x, era in enumerate(eras):
                if era == "derived":
                    p = redraw.render_path(e.key, TILE)
                    ok = e.key in recipes and p.exists()
                    same = False
                else:
                    idx = cat[era].index()
                    p = cat[era].render_path(e.key, TILE)
                    ok = e.key in idx and p.exists()
                    same = ok and era not in m.avoid and a11.get(e.key, {}).get("sha") == idx[e.key]["sha"]
                have.append(1 if ok else 0)
                bordered.append(1 if same else 0)
                if ok:
                    tile = Image.open(p).convert("RGBA")
                    sheets[y // CHUNK].alpha_composite(tile, (x * TILE, (y % CHUNK) * TILE))
            pk = picks[e.key]
            out_rows.append({
                "k": e.key, "t": e.text, "n": e.name, "v": e.version, "sg": e.subgroup,
                "have": have, "b": bordered, "pick": pk.era, "why": pk.why,
                **({"ov": m.override[e.key]} if e.key in m.override else {}),
                **({"redraw": m.redraw[e.key]} if e.key in m.redraw else {}),
                **({"dv": f"{recipes[e.key].era}:{recipes[e.key].src}"} if e.key in recipes else {}),
                **({"dr": 1} if e.key in recipes and recipes[e.key].draft else {}),
            })
        sprites = []
        for i, sheet in enumerate(sheets):
            sprites.append(f"sprites/{sprite_stem}{f'-{i + 1}' if len(sheets) > 1 else ''}.webp")
            sheet.save(out / sprites[-1], "WEBP", quality=82, method=4)
        return {
            "name": name, "group": group, "eras": eras, "sprites": sprites, "chunk": CHUNK,
            "rows": out_rows, **extra,
        }

    # Sets first, so they head the rail; "set: " keeps `mail` apart from the subgroup.
    lookup = by_key()
    for name, g in load_groups().items():
        rows = [lookup[k] for k in g["keys"]]
        data["subgroups"].append(page(
            f"set: {name}", "Sets", rows, group_eras(rows), f"set-{slug(name)}",
            manifest=None, total=len(rows), set=True, era=g.get("era"), why=g.get("why", ""),
        ))
    for sg, entries in subgroups().items():
        rows = sheet_entries(entries)
        data["subgroups"].append(page(
            sg, entries[0].group, rows, with_derived(rows, sheet_eras(sg)), slug(sg),
            manifest=m.subgroup.get(sg), total=len(entries),
        ))

    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    (out / "page.html").write_text(page, encoding="utf-8")  # body only, for an Artifact
    (out / "index.html").write_text(SKELETON.format(page), encoding="utf-8")
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    log(f"gallery: {len(data['subgroups'])} subgroups, {size / 1e6:.1f} MB in {out.relative_to(ROOT)}/")
    return out


def import_choices(path: str | Path, manifest: Path = MANIFEST) -> list[str]:
    """Apply gallery choices to the manifest with comment-preserving edits."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    keys, sgs = by_key(), subgroups()
    done = []
    for sg, era in data.get("subgroup", {}).items():
        if sg not in sgs:
            raise ValueError(f"unknown subgroup {sg!r}")
        done.append(("unset " if era is None else "set ") + set_entry(sg, era, path=manifest) + (f" = {era}" if era else ""))
    for key, era in data.get("override", {}).items():
        if key not in keys:
            raise ValueError(f"unknown emoji key {key!r}")
        note = f"{keys[key].text} from the gallery" if era else None
        done.append(("unset " if era is None else "set ") + set_entry(key, era, note, path=manifest) + (f" = {era}" if era else ""))
    return done
