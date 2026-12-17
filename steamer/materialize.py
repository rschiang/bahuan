"""`steamer materialize`: copy what ships for each emoji into art/.

art/svg/ and art/png/ are generated (git-ignored). Approved recipe output in
art/derived/ wins over the upstream file. Old SVGs that picosvg rejects
get the automatic fixups in fixups.py; if that's not enough, the next vector
era in the chain is used and the run's notes say so.
"""

import functools
import hashlib
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import optimize, palette, recipes
from .emoji import ROOT
from .eras import catalog
from .fixups import apply, picosvg_ok
from .manifest import Manifest
from .resolve import Pick, Resolver

ART = ROOT / "art"
FLAGS_OUT = ROOT / "flags" / "out" / "svg"


def _prepare(job: tuple[str, str, str]) -> tuple[str, str, list[str], str | None]:
    """(key, era, src) → (key, era, fixups, error); runs in a worker."""
    key, era, src = job
    text, fixes = apply(Path(src).read_text(encoding="utf-8"))
    return key, era, fixes, picosvg_ok(text)


def _write(path: Path, data: bytes) -> None:
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)


def svg_source(key: str, era: str) -> Path:
    if catalog()[era].generator == "flags":
        return FLAGS_OUT / f"emoji_u{key}.svg"
    return catalog()[era].master(key)


def vector_candidates(r: Resolver, pick: Pick) -> list[str]:
    """Vector eras to try for a pick, best first."""
    first = pick.vector or pick.era
    rest = [e for e, _ in r.chain(r.keys[pick.key]) if e != first]
    return [e for e in [first, *rest] if e and has_svg(e, pick.key)]


def has_svg(era: str, key: str) -> bool:
    e = catalog()[era].index().get(key)
    return bool(e) and catalog()[era].vector and e["format"] == "svg"


def materialize(
    manifest: Manifest | None = None, jobs: int = 4, log=print, level: str = optimize.LEVEL
) -> dict[str, list[str]]:
    """Copy each pick's art into art/; era-pick masters are optimized up to `level` ("raw": as fixed)."""
    pal = palette.load()
    r = Resolver(manifest or Manifest.load())
    picks = r.resolve_all()
    for sub in ("svg", "png"):
        (ART / sub).mkdir(parents=True, exist_ok=True)

    # First pass: try each pick's preferred vector era.
    todo = {k: vector_candidates(r, p) for k, p in picks.items()}
    chosen: dict[str, tuple[str, list[str]]] = {}
    notes: dict[str, list[str]] = {}
    while todo:
        jobs_ = []
        for key, cands in list(todo.items()):
            if (recipes.DERIVED / f"emoji_u{key}.svg").exists():
                chosen[key] = ("derived", ["derived"])
                del todo[key]
            elif not cands:
                notes.setdefault("no_vector", []).append(key)
                del todo[key]
            elif catalog()[cands[0]].generator:
                chosen[key] = (cands[0], ["waveflag"])
                del todo[key]
            else:
                jobs_.append((key, cands[0], str(svg_source(key, cands[0]))))
        if not jobs_:
            break
        with ProcessPoolExecutor(jobs) as pool:
            for key, era, fixes, err in pool.map(_prepare, jobs_, chunksize=16):
                if err is None:
                    chosen[key] = (era, fixes)
                    del todo[key]
                else:
                    notes.setdefault("picosvg_rejected", []).append(f"{key}@{era}")
                    todo[key] = todo[key][1:]

    state = ART / "svg" / "optimize.json"
    old = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    rows: dict[str, dict] = {}
    queue: list[tuple[str, Path, str, str]] = []  # (key, dst, text, stamp)
    salt = f"{optimize.code()}:{level}:".encode()
    pngs = 0
    for key, pick in picks.items():
        dst = ART / "svg" / f"emoji_u{key}.svg"
        if key in chosen:
            era, fixes = chosen[key]
            if era == "derived":
                _write(dst, (recipes.DERIVED / dst.name).read_bytes())
            else:
                src = svg_source(key, era)
                text = src.read_text(encoding="utf-8")
                if fixes and fixes != ["waveflag"]:
                    text, _ = apply(text)
                if era == pal.era:
                    text = palette.apply(text, key, pal)
                if fixes == ["waveflag"] or level == "raw":  # flags stay as waveflag.py drew them
                    _write(dst, text.encode("utf-8"))
                else:
                    stamp = hashlib.sha1(salt + text.encode("utf-8")).hexdigest()
                    if old.get(key, {}).get("input") == stamp and dst.exists():
                        rows[key] = old[key]
                    else:
                        queue.append((key, dst, text, stamp))
                if era != pick.era:
                    notes.setdefault("vector_from", []).append(f"{key}@{era}")
        if pick.era and not catalog()[pick.era].vector:
            # Raster-only pick: keep the upstream PNG for the bitmap builds.
            _write(ART / "png" / f"emoji_u{key}.png", catalog()[pick.era].master(key).read_bytes())
            pngs += 1
    if queue:
        with ProcessPoolExecutor(jobs) as pool:
            done = pool.map(functools.partial(optimize.guarded, level=level), [q[2] for q in queue], chunksize=16)
            for (key, dst, _, stamp), res in zip(queue, done):
                _write(dst, res.text.encode("utf-8"))
                rows[key] = {**res.row(), "input": stamp}
    state.write_text(json.dumps(rows, indent=0, sort_keys=True) + "\n", encoding="utf-8")

    # Drop art no longer picked; unchanged files keep their mtime for ninja.
    keep = {f"emoji_u{k}.svg" for k in chosen} | {
        f"emoji_u{k}.png" for k, p in picks.items() if p.era and not catalog()[p.era].vector
    } | {"optimize.json"}
    for sub in ("svg", "png"):
        for f in (ART / sub).iterdir():
            if f.name not in keep:
                f.unlink()
    log(f"art/svg: {len(chosen)} SVGs; art/png: {pngs} PNGs")
    if rows:
        log("masters " + optimize.summary(rows) + f"; re-optimized {len(queue)}")
    for k, v in notes.items():
        log(f"{k}: {len(v)}: {' '.join(v[:20])}{' …' if len(v) > 20 else ''}")
    return notes
