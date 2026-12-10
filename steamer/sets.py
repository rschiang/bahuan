"""`steamer sets`: do the emoji that must match still come from one place?

A group in selection/groups.toml that names an `era` is a set. A member is in
step when its shipped art is an art/fixes/ file or an approved recipe (both
drawn to match on purpose), or when its pick is the set's era. The check is
advisory: nothing in resolve, materialize or the build reads it.
"""

import json
from dataclasses import dataclass, replace
from pathlib import Path

from .emoji import by_key
from .eras import catalog
from .manifest import Manifest
from .redraw import load as load_recipes
from .redraw import ships
from .resolve import Pick
from .sheets import load_groups


@dataclass(frozen=True)
class Stray:
    key: str
    source: str  # era id, or "none"
    draft: bool  # a draft recipe exists for it
    from_choices: bool  # its pick differs from the baseline


def source(key: str, picks: dict[str, Pick], recipes) -> str:
    """What ships for key: "fixes", "derived", or the picked era."""
    return {"fix": "fixes", "derived": "derived"}.get(ships(key, recipes)) or picks[key].era or "none"


def check(picks, baseline=None, groups=None, recipes=None) -> dict[str, tuple[int, list[Stray]]]:
    """Per set (group with `era`): (member count, strays), in file order."""
    groups = load_groups() if groups is None else groups
    recipes = load_recipes() if recipes is None else recipes
    waiting = {r.key for r in recipes.values() if r.draft}  # a plain draft or any variant
    out = {}
    for name, g in groups.items():
        if "era" not in g:
            continue
        strays = [
            Stray(
                k,
                src,
                k in waiting,
                baseline is not None and baseline[k].era != picks[k].era,
            )
            for k in g["keys"]
            if (src := source(k, picks, recipes)) not in ("fixes", "derived", g["era"])
        ]
        out[name] = (len(g["keys"]), strays)
    return out


def lines(result, groups=None) -> list[str]:
    groups = load_groups() if groups is None else groups
    keys = by_key()
    out = []
    for name, (total, strays) in result.items():
        out.append(f"{name} ({groups[name]['era']}): {total - len(strays)}/{total}")
        waiting = []  # drafts are the expected state of a set in progress: one line, not one each
        for s in strays:
            if s.draft and not s.from_choices:
                waiting.append(keys[s.key].text)
                continue
            notes = [
                n
                for n, on in (("draft recipe waiting", s.draft), ("from choices", s.from_choices))
                if on
            ]
            out.append(
                f"  {keys[s.key].text} {s.key}  {s.source}"
                + ("  " + ", ".join(notes) if notes else "")
            )
        if waiting:
            out.append(
                f"  {len(waiting)} draft recipe{'' if len(waiting) == 1 else 's'} waiting: {' '.join(waiting)}"
            )
    return out


def apply_choices(m: Manifest, data: dict) -> Manifest:
    """The manifest with gallery era choices applied (null removes an entry); nothing is written."""
    sub, ov = dict(m.subgroup), dict(m.override)
    for table, src in ((sub, data.get("subgroup", {})), (ov, data.get("override", {}))):
        for k, era in src.items():
            if era is None:
                table.pop(k, None)
            else:
                table[k] = era
    return replace(m, subgroup=sub, override=ov)


def with_choices(m: Manifest, path: str | Path) -> Manifest:
    """The manifest with the era choices of a gallery export applied; nothing is written."""
    return apply_choices(m, json.loads(Path(path).read_text(encoding="utf-8")))


def lint(groups=None) -> list[str]:
    groups = load_groups() if groups is None else groups
    keys, eras = by_key(), catalog()
    errs = []
    for name, g in groups.items():
        errs += [
            f"groups.toml [{name}]: unknown emoji key {k!r}"
            for k in g.get("keys", [])
            if k not in keys
        ]
        if "era" in g and g["era"] not in eras:
            errs.append(f"groups.toml [{name}]: unknown era {g['era']!r}")
    return errs
