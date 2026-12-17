"""steamer command line."""

import argparse
import sys
from pathlib import Path


def cmd_fetch(a):
    from .fetch import fetch

    fetch(a.eras or None, jobs=a.jobs)


def cmd_sheets(a):
    from .sheets import build, build_group, load_groups

    groups = load_groups()
    if unknown := [g for g in a.group if g not in groups]:
        sys.exit(f"unknown group {' '.join(unknown)}; known: {' '.join(groups)}")
    for g in a.group:
        build_group(g, groups[g]["keys"])
    if a.subgroups or not a.group:
        build(only=a.subgroups or None)


def _manifest():
    from .manifest import Manifest

    m = Manifest.load()
    if errs := m.lint():
        sys.exit("selection.toml:\n  " + "\n  ".join(errs))
    return m


def cmd_lint(a):
    from . import palette, parts, sets
    from .redraw import lint
    from .report import dead_overrides

    m = _manifest()
    errs = palette.lint() + parts.lint() + lint() + sets.lint()
    if not errs:  # judged against recipes that load
        errs = [
            f"selection.toml override.{k}: dead, an approved recipe ships for it (remove the override)"
            for k in dead_overrides(m)
        ]
    if errs:
        sys.exit("lint:\n  " + "\n  ".join(errs))
    print("selection.toml, palette.toml, parts.toml, recipes.toml, groups.toml: ok")


def cmd_palette(a):
    from . import palette

    if a.nearest:
        for c in a.nearest:
            if not palette.HEX.fullmatch(c):
                sys.exit(f"steamer palette: bad colour {c!r} (want #rrggbb)")
            hits = palette.nearest(c)
            print(f"{c.upper()}  " + " · ".join(f"{name} {h} ΔE {d:.1f}" for name, h, d in hits))
        return
    if not palette.report():
        sys.exit(1)


def cmd_redraw(a):
    from . import optimize
    from .redraw import build

    build(force=a.force, level="raw" if a.no_optimize else optimize.LEVEL)


def cmd_optimize(a):
    import json

    from . import optimize, recipes

    if not a.files:
        from .materialize import ART

        state = recipes.DERIVED / "optimize.json"
        rows = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
        if not rows:
            sys.exit("steamer optimize: nothing optimized yet; run steamer redraw")
        ok = optimize.report(rows)
        masters = ART / "svg" / "optimize.json"
        rows = json.loads(masters.read_text(encoding="utf-8")) if masters.exists() else {}
        if rows:
            print("masters:")
            ok &= optimize.report(rows)
        if a.sheet:
            print(f"wrote {optimize.sheet(a.sheet).relative_to(recipes.ROOT)}")
        if not ok:
            sys.exit(1)
        return
    out = Path(a.out) if a.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    raw = False
    for f in map(Path, a.files):
        res = optimize.guarded(f.read_text(encoding="utf-8"), a.level)
        row = res.row()
        print(
            f"{f.name}: {res.level}, shapes {row['shapes'][0]} → {row['shapes'][1]}, "
            f"bytes {row['bytes'][0]} → {row['bytes'][1]}, worst {row['worst']}, mean {row['mean'] * 100:.2f}%"
        )
        for lv, why in res.tried.items():
            print(f"  {lv}: {why}")
        if out:
            (out / f.name).write_text(res.text, encoding="utf-8")
        raw |= res.level == "raw"
    if raw:
        sys.exit(1)


def cmd_ops(a):
    from .recipes import COLOURS, KEYS

    wk = max(len(k) for k, _, _ in KEYS)
    ww = max(len(w) for _, w, _ in KEYS)
    for k, where, what in KEYS:
        print(f"{k:<{wk}}  {where:<{ww}}  {what}")
    print(COLOURS)


def _master(text: str, era: str) -> tuple[str, str]:
    """`era:key` or a bare key or emoji (taking `era`) → (era, key)."""
    from .emoji import key_from_text
    from .eras import catalog

    if ":" in text:
        era, _, text = text.partition(":")
    if era not in catalog():
        sys.exit(f"unknown era {era!r}")
    return era, key_from_text(text)


def cmd_parts(a):
    from .emoji import ROOT
    from .parts import SHEETS, describe, inventory_tsv, map_png, maps, master_text

    masters = [_master(m, a.era) for m in a.masters]
    if not masters:
        if a.only:
            sys.exit("steamer parts: --only needs a master")
        if a.map:
            maps(a.era)
        else:
            inventory_tsv(a.era)
        return
    for era, key in masters:
        try:
            text = master_text(era, key)
        except ValueError as e:
            sys.exit(f"steamer parts: {e}")
        print("\n".join(describe(text, f"{era}:{key}", key)))
        if a.map:
            p = map_png(era, key, SHEETS / "parts-map" / era / f"{key}.png")
            print(f"wrote {p.relative_to(ROOT)}")
        if a.only:
            from .trial import only

            try:
                p = only(era, key, a.only)
            except ValueError as e:
                sys.exit(f"steamer parts: {e}")
            print(f"wrote {p.relative_to(ROOT)}")


def cmd_try(a):
    from .eras import catalog
    from .palette import TONE_IDS
    from .trial import run

    if bad := [e for e in a.ref if e not in catalog()]:
        sys.exit(f"unknown era {' '.join(bad)}")
    if bad := [t for t in a.tone if t not in TONE_IDS]:
        sys.exit(f"unknown tone {' '.join(bad)}; known: {' '.join(TONE_IDS)}")
    out = Path(a.out) if a.out else None
    if not run(a.file, refs=a.ref, tones=a.tone, size=a.size, dark=a.dark, out=out):
        sys.exit(1)


def _rid(text: str) -> str:
    """A recipe id from the command line: `1f64d@blob` and `🙍@blob` name a variant."""
    from .emoji import key_from_text

    k, at, variant = text.partition("@")
    return key_from_text(k) + at + variant


def cmd_put(a):
    from . import recipes
    from .redraw import lint

    try:
        new, done = recipes.overlay(
            recipes.RECIPES.read_text(encoding="utf-8"), Path(a.file).read_text(encoding="utf-8"), a.banner
        )
        errs = lint(recipes.parse(new), only=set(done))
    except ValueError as e:
        errs = [str(e)]
    if errs:
        sys.exit("steamer put: nothing written\n  " + "\n  ".join(errs))
    recipes.RECIPES.write_text(new, encoding="utf-8")
    for rid, what in done.items():
        print(f"{what} [{rid}]")
    print("next: steamer redraw")


def cmd_drop(a):
    from .recipes import drop_tables

    try:
        gone = drop_tables([_rid(k) for k in a.keys])
    except ValueError as e:
        sys.exit(f"steamer drop: {e}")
    for rid in gone:
        print(f"dropped [{rid}]")
    print("next: steamer redraw")


def cmd_approve(a):
    from .manifest import drop_overrides
    from .recipes import approve, drafts_in, load
    from .sheets import load_groups

    groups = load_groups()
    if unknown := [g for g in a.group if g not in groups]:
        sys.exit(f"unknown group {' '.join(unknown)}; known: {' '.join(groups)}")
    recipes = load()
    named = (_rid(k) for k in a.keys)
    # A recipe block is approved whole: a skin tone stands for its family.
    blocks = list(dict.fromkeys([
        *(recipes[k].family or k if k in recipes else k for k in named),
        *drafts_in(k for g in a.group for k in groups[g]["keys"]),
    ]))
    if not blocks:
        sys.exit("steamer approve: nothing to approve (name emoji, or a --group that has drafts)")
    try:
        approved = approve(blocks)
    except ValueError as e:
        sys.exit(str(e))
    for block in blocks:
        print(f"approved {block}: no longer a draft")
    for k in drop_overrides([r.key for r in load().values() if (r.family or r.id) in approved]):
        print(f"removed override {k}: its recipe ships now")
    print("next: steamer redraw && steamer resolve")


def cmd_sets(a):
    from . import sets
    from .resolve import resolve

    m = _manifest()
    base = resolve(m)
    if a.choices:
        m2 = sets.with_choices(m, a.choices)
        if errs := m2.lint():
            sys.exit(f"{a.choices}:\n  " + "\n  ".join(errs))
        result = sets.check(resolve(m2), baseline=base)
    else:
        result = sets.check(base)
    print("\n".join(sets.lines(result)))


def cmd_resolve(a):
    from .resolve import RESOLVED, resolve, to_tsv

    text = to_tsv(resolve(_manifest()))
    if a.check:
        if not RESOLVED.exists() or RESOLVED.read_text(encoding="utf-8") != text:
            sys.exit("resolved.tsv is out of date; run `steamer resolve`")
        print("resolved.tsv: up to date")
        return
    RESOLVED.write_text(text, encoding="utf-8")
    print(f"wrote {RESOLVED.name}: {text.count(chr(10)) - 1} emoji")


def cmd_explain(a):
    from .emoji import by_key, key_from_text
    from .report import explain

    key = key_from_text(a.emoji)
    if key not in by_key():
        sys.exit(f"{a.emoji!r} is not a fully-qualified emoji")
    print(explain(key, _manifest()))


def cmd_set(a):
    from .manifest import set_entry

    try:
        where = set_entry(a.target, None if a.unset else a.era, a.message)
    except ValueError as e:
        sys.exit(str(e))
    print(f"{'removed' if a.unset else 'set'} {where}")


def cmd_report(a):
    from .report import report
    from .resolve import resolve

    print(report(resolve(_manifest())), end="")


def cmd_materialize(a):
    from . import optimize
    from .materialize import materialize

    materialize(level="raw" if a.no_optimize else optimize.LEVEL)


def cmd_gallery(a):
    from .gallery import build

    build()


def cmd_import_gallery(a):
    from .gallery import import_choices

    try:
        lines = import_choices(a.choices)
    except ValueError as e:
        sys.exit(f"steamer import-gallery: {e}")
    print("\n".join([*lines, "next: steamer resolve && steamer redraw"]))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="steamer", description="Pick Bahuan's emoji eras.")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("fetch", help="check out and render each era from upstream")
    s.add_argument("eras", nargs="*", help="era IDs (default: all)")
    s.add_argument("-j", "--jobs", type=int, default=8)
    s.set_defaults(func=cmd_fetch)

    s = sub.add_parser("sheets", help="contact sheets per subgroup, eras as columns")
    s.add_argument("subgroups", nargs="*")
    s.add_argument("--group", action="append", default=[], metavar="NAME", help="named key group from selection/groups.toml (repeatable)")
    s.set_defaults(func=cmd_sheets)

    s = sub.add_parser("lint", help="check selection.toml, parts, recipes and groups")
    s.set_defaults(func=cmd_lint)

    s = sub.add_parser("resolve", help="write selection/resolved.tsv")
    s.add_argument("--check", action="store_true", help="fail if resolved.tsv is stale")
    s.set_defaults(func=cmd_resolve)

    s = sub.add_parser("explain", help="show the decision chain for one emoji")
    s.add_argument("emoji", help="emoji, key (1f34a) or U+1F34A")
    s.set_defaults(func=cmd_explain)

    s = sub.add_parser("set", help="set a subgroup or emoji era, keeping comments")
    s.add_argument("target", help="subgroup name, emoji or key")
    s.add_argument("era", nargs="?")
    s.add_argument("-m", "--message", help="inline comment")
    s.add_argument("--unset", action="store_true", help="remove the entry")
    s.set_defaults(func=cmd_set)

    s = sub.add_parser("report", help="coverage, fallbacks, avoided eras, backlog")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("materialize", help="copy resolved art into art/")
    s.add_argument("--no-optimize", action="store_true", help="copy era-pick masters as fixed, without optimizing them")
    s.set_defaults(func=cmd_materialize)

    s = sub.add_parser("gallery", help="build the static comparison gallery")
    s.set_defaults(func=cmd_gallery)

    s = sub.add_parser("palette", help="list every colour of the palette's era against its names")
    s.add_argument("--nearest", nargs="+", metavar="HEX", help="the three palette names nearest each colour (CIE76 ΔE)")
    s.set_defaults(func=cmd_palette)

    s = sub.add_parser("redraw", help="derive art/derived/ from art/recipes.toml")
    s.add_argument("--force", action="store_true", help="render every recipe, not only those whose inputs changed")
    s.add_argument("--no-optimize", action="store_true", help="write the art as the recipes drew it")
    s.set_defaults(func=cmd_redraw)

    from .optimize import LEVEL, LEVELS

    s = sub.add_parser("optimize", help="flatten SVGs to plain paths, merge what only looks merged, and report what changed")
    s.add_argument("files", nargs="*", metavar="FILE", help="SVGs to optimize (default: report on art/derived/)")
    s.add_argument("--level", choices=LEVELS, default=LEVEL, help=f"highest level to try (default: {LEVEL})")
    s.add_argument("-o", "--out", metavar="DIR", help="write the optimized files here")
    s.add_argument("--sheet", nargs="?", const=40, type=int, metavar="N", help="draw the N files that changed most to sheets/optimize.png (default: 40)")
    s.set_defaults(func=cmd_optimize)

    s = sub.add_parser("ops", help="list every key a recipe table may hold, in engine order")
    s.set_defaults(func=cmd_ops)

    s = sub.add_parser("parts", help="print a master's shapes and what flatten does to them, or inventory the face masters")
    s.add_argument("masters", nargs="*", metavar="MASTER", help="era:key, or a key or emoji in --era; none: write the face inventory TSV")
    s.add_argument("--era", default="android-7.1", help="era of bare keys and of the inventory (default: android-7.1)")
    s.add_argument("--map", action="store_true", help="render each master with its shape indices")
    s.add_argument("--only", action="append", default=[], metavar="SPEC", help="render only these shapes (0, 4,5,6,11 or 7-10; repeatable)")
    s.set_defaults(func=cmd_parts)

    s = sub.add_parser("approve", help="clear `draft` on recipes, letting them into the font")
    s.add_argument("keys", nargs="*", help="emoji or keys")
    s.add_argument("--group", action="append", default=[], metavar="NAME", help="every draft in this group of selection/groups.toml (repeatable)")
    s.set_defaults(func=cmd_approve)

    s = sub.add_parser("try", help="render a scratch file's tables beside what ships, without landing them")
    s.add_argument("file", help="scratch TOML file of recipe tables")
    s.add_argument("--ref", action="append", default=[], metavar="ERA", help="also show the emoji as this era draws it (repeatable)")
    s.add_argument("--tone", action="append", default=[], metavar="ID", help="also render this skin-tone member, e.g. 1f3fd (repeatable)")
    s.add_argument("--size", type=int, default=144, help="px per cell (default: 144)")
    s.add_argument("--dark", action="store_true", help="dark background")
    s.add_argument("-o", "--out", metavar="PNG", help="where to write the sheet (default: sheets/try-<file>.png)")
    s.set_defaults(func=cmd_try)

    s = sub.add_parser("put", help="land a scratch file's tables in art/recipes.toml")
    s.add_argument("file", help="scratch TOML file of recipe tables")
    s.add_argument("--banner", default="", metavar="TEXT", help="a `# ──` banner above the tables that are new")
    s.set_defaults(func=cmd_put)

    s = sub.add_parser("drop", help="delete recipe tables; the emoji go back to their era pick")
    s.add_argument("keys", nargs="+", help="emoji or keys; `key@name` deletes one variant")
    s.set_defaults(func=cmd_drop)

    s = sub.add_parser("sets", help="list set members that left their set's era")
    s.add_argument("--choices", metavar="FILE", help="as if these gallery choices were imported")
    s.set_defaults(func=cmd_sets)

    s = sub.add_parser("import-gallery", help="apply choices exported from the gallery")
    s.add_argument("choices", help="choices JSON file")
    s.set_defaults(func=cmd_import_gallery)

    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    if a.cmd == "set" and not a.unset and not a.era:
        sys.exit("steamer set: era required (or --unset)")
    return a.func(a) or 0


if __name__ == "__main__":
    sys.exit(main())
