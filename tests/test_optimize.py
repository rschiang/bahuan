import re

import pathops
from picosvg.svg import SVG

from steamer import fetch, optimize, parts, recipes, redraw
from steamer.optimize import _d, guarded, measure
from steamer.recipes import Recipe, Stroke

HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'


def _svg(*body: str) -> str:
    return HEAD + "".join(body) + "</svg>"


def _boxes(text: str) -> list[tuple]:
    return [tuple(round(v, 2) for v in b) for b in parts.shape_boxes(text)]


def _rects(*rects: str) -> str:
    """`"#F00 0,0,40,40"` per rect, bottom to top; anything after the box is copied as attributes."""
    out = []
    for r in rects:
        fill, box, *extra = r.split(" ")
        x, y, w, h = box.split(",")
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" {" ".join(extra)}/>')
    return _svg(*out)


def _merged(text: str, level: str = "merged") -> tuple[str, dict]:
    out, stats = optimize.optimize(text, level)
    assert measure(text, out).ok
    return out, stats


def test_residue_goes():
    text = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" id="Layer_1" x="0px" '
        'xml:space="preserve" style="enable-background:new 0 0 128 128">'
        '<i:aipgf xmlns:i="http://ns.adobe.com/AdobeIllustrator/10.0/">AAAA</i:aipgf>'
        '<defs><linearGradient id="unused"><stop offset="0" stop-color="#000"/></linearGradient></defs>'
        '<g id="hair_1_"><g transform="translate(10,0)">'
        '<rect id="XMLID_1_" width="10" height="10" style="fill:#aaaaaa"/></g></g>'
        '<path d="M50,50h10v10z" fill="none"/>'
        "</svg>"
    )
    out, _ = optimize.optimize(text, "flat")
    assert out.splitlines()[0] == HEAD
    for gone in ("id=", "<g", "aipgf", "Gradient", "style="):
        assert gone not in out
    assert out.count("<path") == 1 and 'fill="#AAAAAA"' in out
    assert _boxes(out) == [(10, 0, 10, 10)]


def test_path_data_is_short_and_rounded():
    assert _d([("M", (10, 10)), ("L", (20, 10)), ("L", (20, 20)), ("C", (20, 25, 15, 30, 10, 30)), ("Z", ())]) == (
        "M10 10h10v10c0 5-5 10-10 10z"
    )
    assert _d([("M", (0.004, 1.996)), ("L", (0.5, -0.25))]) == "M0 2L.5-.25"


def test_strokes_are_outlined_finely():
    text = _svg('<circle cx="64" cy="64" r="50" fill="none" stroke="#DB4437" stroke-width="10"/>')
    assert measure(text, optimize.optimize(text, "flat")[0]).worst <= 16
    assert measure(text, SVG.fromstring(text).topicosvg().tostring()).worst > 32  # the defect being fixed


def test_a_translucent_group_survives():
    text = _svg(
        '<g opacity="0.5"><rect x="0" y="0" width="40" height="40" fill="#F00"/>'
        '<rect x="20" y="20" width="40" height="40" fill="#F00"/></g>'
    )
    out, _ = optimize.optimize(text, "flat")
    assert '<g opacity="0.5">' in out and out.count("<path") == 2
    assert measure(text, out).ok


def test_the_gate_rejects_damage(monkeypatch):
    text = _svg(
        '<rect x="10" y="10" width="30" height="30" fill="#F00"/>',
        '<rect x="70" y="70" width="30" height="30" fill="#00F"/>',
    )
    flat, stats = optimize.optimize(text, "flat")
    damaged = re.sub(r"<path [^>]*/>(?!.*<path)", "", flat, flags=re.S)
    assert damaged.count("<path") == 1
    monkeypatch.setattr(optimize, "optimize", lambda t, level=optimize.LEVEL: (damaged, stats))
    res = guarded(text)
    assert res.level == "raw" and res.text == text
    assert "blob" in res.tried["flat"]


def test_overlap_becomes_one_path():
    out, _ = _merged(_rects("#F00 0,0,40,40", "#F00 20,20,40,40"))
    assert out.count("<path") == 1 and _boxes(out) == [(0, 0, 60, 60)]


def test_abutting_becomes_one_path():
    out, _ = _merged(_rects("#F00 0,0,40,40", "#F00 40,0,40,40"))
    assert out.count("<path") == 1 and _boxes(out) == [(0, 0, 80, 40)]


def test_apart_stays_two():
    out, _ = _merged(_rects("#F00 0,0,20,20", "#F00 60,60,20,20"))
    assert out.count("<path") == 2


def test_a_patch_is_cut_out_for_real():
    out, stats = _merged(_rects("#F00 0,0,100,100", "#00F 20,20,60,60", "#F00 40,40,20,20"))
    assert out.count("<path") == 2 and _boxes(out) == [(0, 0, 100, 100), (20, 20, 60, 60)]
    blue = re.search(r'fill="#0000FF" d="([^"]+)"', out).group(1)
    assert len(re.findall("[Mm]", blue)) == 2
    assert stats["cut"] == 1


def test_a_cut_with_no_base_underneath_gets_a_lip():
    out, _ = _merged(_rects("#F00 0,0,50,100", "#00F 40,0,60,100", "#F00 30,30,50,20"))
    assert out.count("<path") == 2
    assert _boxes(out) == [(0, 0, 84, 100), (40, 0, 60, 100)]  # the patch ends at 80; the lip reaches 4 under blue


def test_a_translucent_shape_is_neither_merged_across_nor_cut():
    out, _ = _merged(_rects("#F00 0,0,60,60", '#00F 20,20,60,60 opacity=".5"', "#F00 40,40,40,40"))
    assert out.count("<path") == 3


def test_hidden_goes_but_under_glass_stays():
    out, _ = _merged(_rects("#0F0 10,10,10,10", "#F00 0,0,40,40"))
    assert out.count("<path") == 1
    out, _ = _merged(_rects("#0F0 10,10,10,10", '#F00 0,0,40,40 opacity=".5"'))
    assert out.count("<path") == 2


def test_wrong_pathops_answers_are_refused(monkeypatch):
    real = optimize._op

    def lying(a, b, kind):
        if kind == pathops.PathOp.UNION and optimize._area(a) and optimize._area(b):
            return pathops.Path()
        return real(a, b, kind)

    monkeypatch.setattr(optimize, "_op", lying)
    out, stats = optimize.optimize(_rects("#F00 0,0,40,40", "#F00 20,20,40,40"), "merged")
    assert out.count("<path") == 2 and stats["unreliable"] >= 1


SEAM = ("#00F 0,0,50.5,100", "#F00 50.5,0,49.5,100")


def test_a_shape_grows_under_the_shape_it_abuts():
    merged, _ = _merged(_rects(*SEAM), "merged")
    healed, _ = _merged(_rects(*SEAM), "healed")
    assert _boxes(merged) == [(0, 0, 50.5, 100), (50.5, 0, 49.5, 100)]
    assert _boxes(healed) == [(0, 0, 54.5, 100), (50.5, 0, 49.5, 100)]


def test_the_seam_closes_at_emoji_sizes():
    merged, _ = optimize.optimize(_rects(*SEAM), "merged")
    healed, _ = optimize.optimize(_rects(*SEAM), "healed")
    assert fetch.rasterize(merged, 128).getpixel((50, 50))[3] == 191
    assert fetch.rasterize(healed, 128).getpixel((50, 50))[3] == 255
    assert fetch.rasterize(merged, 32).getpixel((12, 12))[3] < 255
    assert fetch.rasterize(healed, 32).getpixel((12, 12))[3] == 255


def test_nothing_grows_under_glass():
    out, _ = _merged(_rects(SEAM[0], SEAM[1] + ' opacity=".5"'), "healed")
    assert _boxes(out)[0] == (0, 0, 50.5, 100)


def test_a_fill_stays_inside_its_contour():
    text = _svg(
        '<circle cx="64" cy="64" r="30" fill="#FC0"/>',
        '<path fill="#333" fill-rule="evenodd" d="M64 30a34 34 0 1 0 0 68a34 34 0 1 0 0-68z'
        'M64 34a30 30 0 1 1 0 60a30 30 0 1 1 0-60z"/>',
    )
    out, _ = _merged(text, "healed")
    assert _boxes(out)[0] == (30.5, 30.5, 67, 67)  # 0.5 short of the ring's outside


def test_real_art_merges():
    res = guarded(redraw.render(recipes.load()["1f9cc"]), "merged")  # 🧌, whose doubled hair fools pathops
    assert res.level == "merged" and res.delta.blob == 0
    assert res.stats["out"] < res.stats["in"]


def test_a_real_recipe_flattens():
    r = Recipe("1f6ab", "android-7.1", "1f6ab", "w", keep=(1, 2), stroke=Stroke("#DB4437", 5.83), scale=0.9565, at=(64, 64))
    res = guarded(redraw.render(r), "flat")
    assert res.level == "flat" and res.delta.worst <= 8
    assert "stroke" not in res.text
