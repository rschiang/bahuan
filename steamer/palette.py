"""`steamer palette`: the colours of one era, named in art/palette.toml.

A name is a hex value in a scope. `[classic]` and `[material]` names hold
everywhere; a `[tone.<slot>]` entry holds only in masters of that skin tone
(`base`: People & Body masters without one) and wins there over the others, so
`hair.1f3fd` and `brown-600` can be the same hex and still be told apart.

Recipes paint with the names (`resolve`). `[use]` redraws a name in a new
colour; it reaches art only through `redraw.transform` and `materialize`.
"""

import math
import re
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET

from .emoji import ROOT, by_key
from .eras import catalog
from .fixups import PAINT, recolor, style

PALETTE = ROOT / "art" / "palette.toml"
TONE_IDS = ("1f3fb", "1f3fc", "1f3fd", "1f3fe", "1f3ff")
PEOPLE = "People & Body"

HEX = re.compile(r"#[0-9A-Fa-f]{6}")
SHORT_HEX = re.compile(r"#([0-9A-Fa-f])([0-9A-Fa-f])([0-9A-Fa-f])")


@dataclass(frozen=True)
class Palette:
    era: str
    names: dict[str, str]  # name → its colour, upper-case hex; tone names are "skin.1f3fd"
    owners: dict[str, dict[str, str]]  # level → {HEX: name}; levels: "global", "base", the five tone ids
    use: dict[str, str]  # name → replacement hex


def _flat(table: dict, prefix: str = "") -> dict[str, object]:
    """`skin.1f3fd = …` is a nested table to TOML; here it is the name `skin.1f3fd` again."""
    out: dict[str, object] = {}
    for k, v in table.items():
        if isinstance(v, dict):
            out.update(_flat(v, f"{prefix}{k}."))
        else:
            out[prefix + k] = v
    return out


@lru_cache(maxsize=None)
def _load(path: Path, mtime_ns: int) -> tuple[Palette, tuple[str, ...]]:
    """The palette and what is wrong with the file; bad entries are left out."""
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    errs: list[str] = []
    names: dict[str, str] = {}
    owners: dict[str, dict[str, str]] = {}

    def add(section: str, name: str, level: str, value) -> None:
        for v in value if isinstance(value, list) else [value]:
            if not (isinstance(v, str) and HEX.fullmatch(v)):
                errs.append(f"palette.toml {section}.{name.rpartition('.')[2]}: bad colour {v!r} (want #rrggbb)")
                continue
            h = v.upper()
            names.setdefault(name, h)
            held = owners.setdefault(level, {})
            if h in held:
                errs.append(f"palette.toml: {h} is both {held[h]} and {name} in {level}")
            else:
                held[h] = name

    for section in ("classic", "material"):
        for name, value in doc.get(section, {}).items():
            if name in names:
                errs.append(f"palette.toml: {name} is defined twice")
            else:
                add(section, name, "global", value)
    for slot, entries in doc.get("tone", {}).items():
        for tone, value in entries.items():
            if tone != "base" and tone not in TONE_IDS:
                errs.append(f"palette.toml tone.{slot}: unknown tone {tone!r}")
            else:
                add(f"tone.{slot}", f"{slot}.{tone}", tone, value)

    use: dict[str, str] = {}
    for name, v in _flat(doc.get("use", {})).items():
        if name not in names:
            errs.append(f"palette.toml [use]: unknown name {name!r}")
        elif not (isinstance(v, str) and HEX.fullmatch(v)):
            errs.append(f"palette.toml use.{name}: bad colour {v!r} (want #rrggbb)")
        else:
            use[name] = v
    era = doc.get("era", "")
    if era not in catalog():
        errs.append(f"palette.toml: unknown era {era!r}")
    return Palette(era, names, owners, use), tuple(errs)


def _cached(path: Path | None) -> tuple[Palette, tuple[str, ...]]:
    path = PALETTE if path is None else path
    return _load(path, path.stat().st_mtime_ns)


def load(path: Path | None = None) -> Palette:
    return _cached(path)[0]


def lint(path: Path | None = None) -> list[str]:
    return list(_cached(path)[1])


def resolve(token: str, p: Palette | None = None) -> str:
    """A recipe colour: '#rrggbb' as it is, a palette name as the colour it names."""
    if token.startswith("#"):
        return token
    p = p or load()
    if token not in p.names:
        raise ValueError(f"unknown colour name {token!r}")
    return p.names[token]


def levels(key: str) -> tuple[str, ...]:
    """Where to look a colour up for this emoji, most specific first."""
    tones = {c for c in key.split("_") if c in TONE_IDS}
    if len(tones) == 1:
        return (tones.pop(), "global")
    e = by_key().get(key)
    if not tones and e is not None and e.group == PEOPLE:
        return ("base", "global")
    return ("global",)


def name_of(colour: str, key: str, p: Palette | None = None) -> str | None:
    p = p or load()
    return next((n for lv in levels(key) if (n := p.owners.get(lv, {}).get(colour.upper()))), None)


def swaps(key: str, p: Palette | None = None) -> dict[str, str]:
    """HEX → replacement for this emoji; empty while [use] is empty."""
    p = p or load()
    if not p.use:
        return {}
    owner: dict[str, str] = {}
    for lv in reversed(levels(key)):  # the most specific level is written last and wins
        owner.update(p.owners.get(lv, {}))
    return {h: p.use[n] for h, n in owner.items() if n in p.use}


def lab(colour: str) -> tuple[float, float, float]:
    """`#rrggbb` (sRGB) as CIE L*a*b* under D65."""
    h = colour.lstrip("#")

    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(int(h[i:i + 2], 16) / 255) for i in (0, 2, 4))
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > (6 / 29) ** 3 else t / (3 * (6 / 29) ** 2) + 4 / 29

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def delta_e(a: str, b: str) -> float:
    """CIE76 colour difference: about 2.3 is just noticeable."""
    return math.dist(lab(a), lab(b))


def nearest(colour: str, n: int = 3, p: Palette | None = None) -> list[tuple[str, str, float]]:
    """(name, hex, ΔE) of the n global names closest to the colour, nearest first, ties in file order."""
    p = p or load()
    held = p.owners.get("global", {})
    names = [(name, h) for name, h in p.names.items() if held.get(h) == name]
    return sorted(((name, h, delta_e(colour, h)) for name, h in names), key=lambda t: t[2])[:n]


SNAP = 8.0  # ΔE within which an off-palette colour is the named one, mis-spelt


def snap(colours, key: str = "", p: Palette | None = None, limit: float = SNAP) -> dict[str, str]:
    """HEX → name for the colours that snap to a palette name.

    Colours the palette already names hold their names first; the rest go nearest
    first, each taking its nearest name when that is within `limit` and still free,
    so two shades of one hue stay two.
    """
    p = p or load()
    claimed: set[str] = set()
    rest = []
    for c in dict.fromkeys(c.upper() for c in colours):
        if name := name_of(c, key, p):
            claimed.add(name)
        else:
            rest.append((c, *nearest(c, 1, p)[0]))
    out = {}
    for c, name, _, d in sorted(rest, key=lambda t: t[3]):
        if d <= limit and name not in claimed:
            out[c] = name
            claimed.add(name)
    return out


def apply(svg: str, key: str, p: Palette | None = None) -> str:
    """The SVG with [use] applied; the very same string when nothing was recoloured."""
    m = swaps(key, p)
    if not m:
        return svg
    root = ET.fromstring(svg)
    return ET.tostring(root, encoding="unicode") if recolor(root, m) else svg


def colours(svg: str) -> Counter[str]:
    """Paint uses per colour (#RRGGBB) of everything not under `display:none`."""
    out: Counter[str] = Counter()

    def walk(el) -> None:
        decls = style(el)
        if decls.get("display", el.get("display")) == "none":
            return
        for attr in PAINT:
            for v in (el.get(attr), decls.get(attr)):
                if not v:
                    continue
                if m := SHORT_HEX.fullmatch(v):
                    v = "#" + "".join(c * 2 for c in m.groups())
                if HEX.fullmatch(v):
                    out[v.upper()] += 1
        for c in el:
            walk(c)

    walk(ET.fromstring(svg))
    return out


# ── the census ───────────────────────────────────────────────────────────────


@dataclass
class Seen:
    """One colour across the era's masters."""

    names: Counter[str] = field(default_factory=Counter)  # palette name → masters it resolved to there
    masters: int = 0
    shipped: int = 0  # masters whose emoji resolves to this era
    uses: int = 0
    subgroups: Counter[str] = field(default_factory=Counter)


@dataclass
class Census:
    colours: dict[str, Seen]
    masters: int
    undrawn: list[tuple[str, str]]  # (name, HEX) the palette lists but no master of its level draws


def census(p: Palette | None = None) -> Census:
    from .parts import master_text
    from .resolve import resolve as picks

    p = p or load()
    keys = by_key()
    shipped = {k for k, pick in picks().items() if pick.era == p.era}
    seen: dict[str, Seen] = {}
    drawn: dict[str, set[str]] = {}
    masters = 0
    for key, entry in catalog()[p.era].index().items():
        if entry["format"] != "svg":
            continue
        masters += 1
        used = colours(master_text(p.era, key))
        for lv in levels(key):
            drawn.setdefault(lv, set()).update(used)
        for h, n in used.items():
            s = seen.setdefault(h, Seen())
            s.masters += 1
            s.shipped += key in shipped
            s.uses += n
            if name := name_of(h, key, p):
                s.names[name] += 1
            if key in keys:
                s.subgroups[keys[key].subgroup] += 1
    undrawn = [
        (name, h)
        for level, held in p.owners.items()
        for h, name in held.items()
        if h not in drawn.get(level, ())
    ]
    return Census(seen, masters, undrawn)


def report(p: Palette | None = None, log=print) -> bool:
    """Write sheets/palette-<era>.tsv; False when the palette lists a colour the era does not draw."""
    from .parts import SHEETS, _tsv

    p = p or load()
    c = census(p)
    rows = [
        [
            h,
            "|".join(n for n, _ in s.names.most_common()),
            str(s.masters),
            str(s.shipped),
            str(s.uses),
            ",".join(f"{sg}:{n}" for sg, n in s.subgroups.most_common(3)),
        ]
        for h, s in sorted(c.colours.items(), key=lambda kv: (-kv[1].masters, kv[0]))
    ]
    out = _tsv(SHEETS / f"palette-{p.era}.tsv", ["hex", "names", "masters", "shipped", "uses", "subgroups"], rows)
    named = sum(1 for s in c.colours.values() if s.names)
    log(
        f"palette {p.era}: {len(c.colours)} colours in {c.masters} masters; "
        f"{named} named, {len(c.colours) - named} hex-only"
    )
    log(f"wrote {out.relative_to(ROOT)}")
    for name, h in c.undrawn:
        log(f"listed but not drawn: {name} {h}")
    return not c.undrawn
