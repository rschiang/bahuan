"""`steamer explain` and `steamer report`."""

from collections import Counter, defaultdict

from .emoji import by_key, cps_of, key_of
from .eras import catalog
from .manifest import Manifest
from . import sets
from .redraw import load as load_recipes
from .redraw import ships
from .resolve import Pick, Resolver

PEOPLE = {0x1F468, 0x1F469}  # man, woman → person, to group professions
PERSON = 0x1F9D1


def explain(key: str, manifest: Manifest | None = None) -> str:
    m = manifest or Manifest.load()
    r = Resolver(m)
    e = r.keys[key]
    pick = r.resolve_all()[key]
    recipes = load_recipes()
    rec = recipes.get(key)
    lines = [f"{e.text}  {key}  {e.name}  (E{e.version}, {e.group} / {e.subgroup})"]
    match ships(key, recipes):
        case "fix":
            lines.append(f"→ ships art/fixes/emoji_u{key}.svg; the era pick below is not used")
        case "derived":
            lines.append(f"→ ships its approved recipe ({rec.era}:{rec.src}); the era pick below is not used")
    lines.append(f"→ {pick.era or 'none'} ({pick.why})")
    if key in m.override:
        lines.append(f"  override: {m.override[key]}")
    if e.subgroup in m.subgroup:
        lines.append(f"  subgroup {e.subgroup}: {m.subgroup[e.subgroup]}")
    root = r.root_of(key)
    if root != key:
        lines.append(f"  family of {root} ({r.keys[root].name}); follows its era")
    lines += [f"  {s}" for s in pick.trail]
    if pick.vector:
        lines.append(f"  raster-only pick; vector formats use {pick.vector}")
    if pick.source:
        lines.append(f"  source: {pick.source}")
    if rec is not None and rec.draft:
        lines.append(f"  draft recipe waiting: {rec.era}:{rec.src} — {rec.why}")
    if names := [r.variant for r in recipes.values() if r.key == key and r.variant]:
        lines.append("  draft variants waiting: " + " ".join(f"@{n}" for n in names))
    return "\n".join(lines)


def dead_overrides(m: Manifest, recipes=None) -> list[str]:
    """Overrides nothing follows: the key and every family member that would follow it ship a fix or an approved recipe."""
    recipes = load_recipes() if recipes is None else recipes
    fam = Resolver(m).families
    return [
        k
        for k in m.override
        if all(ships(f, recipes) for f in {k} | {x for x in fam.get(k, ()) if x not in m.override})
    ]


def kin(key: str) -> str:
    """Group key for style checks: drop tones, fold man/woman into person."""
    cps = [cp for cp in cps_of(key) if not 0x1F3FB <= cp <= 0x1F3FF]
    cps = [PERSON if cp in PEOPLE and len(cps) > 1 else cp for cp in cps]
    if len(cps) == 3 and cps[1] == 0x200D and cps[2] in (0x2640, 0x2642):
        cps = cps[:1]
    return key_of(cps)


def bordered(pick: Pick) -> bool:
    """Picked art identical to the bordered android-11 file."""
    if not pick.era or pick.era == "android-11":
        return pick.era == "android-11"
    a = catalog()["android-11"].index().get(pick.key)
    b = catalog()[pick.era].index().get(pick.key)
    return bool(a and b and a["sha"] == b["sha"])


def report(picks: dict[str, Pick]) -> str:
    keys = by_key()
    recipes = load_recipes()
    out = []

    def section(title):
        out.extend(["", f"## {title}"])

    eras = [e for e in catalog() if any(p.era == e for p in picks.values())]
    out.append(f"# Bahuan selection report — {len(picks)} emoji")

    section("Coverage by Emoji version")
    out.append("| version | total | " + " | ".join(eras) + " | none |")
    out.append("|---" * (len(eras) + 3) + "|")
    byver = defaultdict(Counter)
    for p in picks.values():
        byver[keys[p.key].version][p.era or "none"] += 1
    for v in sorted(byver, key=lambda s: tuple(map(int, s.split(".")))):
        c = byver[v]
        out.append(f"| {v} | {sum(c.values())} | " + " | ".join(str(c[e] or "") for e in eras) + f" | {c['none'] or ''} |")

    section("Why")
    why = Counter(p.why for p in picks.values())
    out.append(", ".join(f"{w}: {n}" for w, n in why.most_common()))

    section("Fallbacks by subgroup")
    fb = defaultdict(Counter)
    for p in picks.values():
        if p.why == "fallback":
            fb[keys[p.key].subgroup][p.era] += 1
    for sg, c in fb.items():
        out.append(f"- {sg}: " + ", ".join(f"{e} ×{n}" for e, n in c.most_common()))

    section("Avoided eras used")
    av = [p for p in picks.values() if p.why == "avoid"]
    out += [f"- {keys[p.key].text} {p.key} {keys[p.key].name}: {p.era}" for p in av] or ["none"]

    section("Mixed styles inside a family")
    groups = defaultdict(set)
    for p in picks.values():
        groups[kin(p.key)].add(p.era)
    mixed = {k: v for k, v in groups.items() if len(v) > 1}
    for k, v in mixed.items():
        label = keys[k].name if k in keys else k
        out.append(f"- {k} ({label}): {', '.join(sorted(e or 'none' for e in v))}")
    if not mixed:
        out.append("none")

    section("Raster-only picks")
    ro = [p for p in picks.values() if p.era and not catalog()[p.era].vector]
    no_vec = [p for p in ro if not p.vector]
    out.append(f"{len(ro)} picks from PNG-only eras; vector formats use the era shown.")
    c = Counter((p.era, p.vector or "NONE") for p in ro)
    out += [f"- {a} → {b}: {n}" for (a, b), n in c.most_common()]
    if no_vec:
        out.append(f"No vector master at all: {' '.join(p.key for p in no_vec)}")

    section("Derived art")
    tones = Counter(r.family for k, r in recipes.items() if r.family and r.family != k)
    out += [
        f"{k}  {keys[r.key].name}  ← {r.era}:{r.src}"
        + ("  (draft)" if r.draft else "")
        + (f"  (+{tones[k]} skin tones)" if tones[k] else "")
        for k, r in recipes.items()
        if not r.family or r.family == k
    ] or ["none"]

    section("Sets")
    out += sets.lines(sets.check(picks))

    section("Backlog")
    bd = [p for p in picks.values() if bordered(p) and not ships(p.key, recipes)]
    avoided = sum(1 for p in bd if p.why == "avoid")
    fallback = [p for p in bd if p.why == "fallback"]
    out.append(f'Picked from an avoided era: {avoided} (see "Avoided eras used")')
    out.append(f"Unchanged since android-11, reached by fallback: {len(fallback)}")
    out += [f"- {keys[p.key].text} {p.key} {keys[p.key].name}: {p.era}" for p in fallback]
    out.append(
        f"Unchanged since android-11, pinned by a subgroup or override: {len(bd) - avoided - len(fallback)}"
    )
    return "\n".join(out) + "\n"
