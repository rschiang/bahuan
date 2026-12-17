import re

from picosvg.svg import SVG

from steamer import optimize, parts, redraw
from steamer.optimize import _d, guarded, measure
from steamer.recipes import Recipe, Stroke

HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'


def _svg(*body: str) -> str:
    return HEAD + "".join(body) + "</svg>"


def _boxes(text: str) -> list[tuple]:
    return [tuple(round(v, 2) for v in b) for b in parts.shape_boxes(text)]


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


def test_a_real_recipe_flattens():
    r = Recipe("1f6ab", "android-7.1", "1f6ab", "w", keep=(1, 2), stroke=Stroke("#DB4437", 5.83), scale=0.9565, at=(64, 64))
    res = guarded(redraw.render(r), "flat")
    assert res.level == "flat" and res.delta.worst <= 8
    assert "stroke" not in res.text
