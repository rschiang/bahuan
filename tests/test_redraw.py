import json
import re
from dataclasses import fields

import pytest

from steamer import optimize, recipes, redraw
from steamer.fixups import picosvg_ok
from steamer.recipes import KEYS, Layer, Ops, Outline, Recipe, pair_key
from steamer.redraw import _place, lint, render, transform

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
<path id="a" d="M0,0h10v10z" style="fill:#AAAAAA"/>
<path id="b" d="M20,0h10v10z" fill="#aaaaaa"/>
<path id="c" d="M40,0h10v10z" style="fill:#123456"/>
<path id="d" d="M60,0h10v10z"/>
<g fill="#00FF00"><path id="e" d="M80,0h10v10z"/></g>
<path id="f" d="M100,0h10v10z" fill="#FFFFFF"/>
</svg>"""


def test_recolor_style_and_attribute_case_insensitive():
    out = transform(SVG, Recipe("x", "e", "s", "w", recolor={"#aaaaaa": "#FF0000"}))
    assert out.count("#FF0000") == 2
    assert "#AAAAAA" not in out.upper().replace("#FF0000", "")  # nothing left to map
    assert "#123456" in out  # colour absent from the map is untouched


def test_drop_removes_matching_elements():
    out = transform(SVG, Recipe("x", "e", "s", "w", drop=("#ffffff",)))
    assert 'id="f"' not in out and 'id="a"' in out


def test_fill_only_paints_unfilled_shapes():
    out = transform(SVG, Recipe("x", "e", "s", "w", fill="#1976D2"))
    d = re.search(r'<path[^>]*id="d"[^>]*>', out).group(0)
    e = re.search(r'<path[^>]*id="e"[^>]*>', out).group(0)
    f = re.search(r'<path[^>]*id="f"[^>]*>', out).group(0)
    assert "#1976D2" in d
    assert "#1976D2" not in e  # inherits the group's fill
    assert "#1976D2" not in f and "#FFFFFF" in f


def test_real_donor_recipe_is_valid():
    out = render(Recipe("2764", "android-7.1", "1f49b", "w", recolor={"#FBB817": "#F44336"}))
    assert set(re.findall(r"#[0-9A-Fa-f]{6}", out)) == {"#F44336"}
    assert picosvg_ok(out) is None


def test_lint_reports_unknown_donor_and_bad_colour():
    errs = lint(
        {
            "2764": Recipe("2764", "android-7.1", "ffffff", "w"),
            "1f7e0": Recipe("1f7e0", "android-7.1", "1f534", "w", recolor={"#DB4437": "orange"}),
        }
    )
    assert any("donor android-7.1:ffffff" in e for e in errs)
    assert any("bad colour 'orange'" in e for e in errs)


def test_subpath_keeps_only_the_named_subpath():
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0,0h10v10z M20,0h10v10z"/></svg>'
    out = transform(svg, Recipe("x", "e", "s", "w", subpath=0, fill="#000000"))
    assert 'd="M0,0h10v10z"' in out


def test_add_layer_draws_a_second_master_on_top_scaled():
    base = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"><rect width="128" height="128" fill="#7CB342"/></svg>'
    r = Recipe(
        "2705",
        "android-7.1",
        "274e",
        "w",
        add=(Layer("android-7.1", "2705", recolor={"#E0E0E0": "#FFFFFF"}, drop=("#757F3F",), scale=0.5),),
    )
    out = transform(base, r)
    # Scaling is about the layer's own centre, so the tick stays where it was.
    assert 'transform="translate(63.999,64.006) scale(0.5,0.5) translate(-63.999,-64.006)"' in out
    assert "#FFFFFF" in out and "#757F3F" not in out  # layer painted, its stray path gone


def test_keep_selects_shapes_by_index_and_range():
    out = transform(SVG, Recipe("x", "e", "s", "w", keep=(0, [2, 3])))
    assert re.findall(r'id="(\w)"', out) == ["a", "c", "d"]


def test_keep_drops_the_group_it_empties():
    out = transform(SVG, Recipe("x", "e", "s", "w", keep=(0,)))
    assert "<g" not in out


def test_keep_index_past_the_end_names_the_master_size():
    with pytest.raises(ValueError, match="keep index 9 but master has 6 shapes"):
        transform(SVG, Recipe("x", "e", "s", "w", keep=(9,)))


def test_place_puts_the_box_centre_at_the_target():
    tf = _place([(0, 0, 10, 10)], Layer(at=(64, 64), scale=0.5, rotate=90, mirror=True))
    assert tf == "translate(64,64) rotate(90) scale(-0.5,0.5) translate(-5,-5)"


def test_place_is_empty_when_nothing_moves():
    assert _place([(0, 0, 10, 10)], Layer(era="e", src="s")) == ""


def test_a_part_layer_resolves_to_its_master_and_shapes():
    base = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"/>'
    out = transform(base, Recipe("x", "", "", "w", add=(Layer(part="cloud"),)))
    assert set(re.findall(r"#[0-9A-Fa-f]{6}", out)) == {"#B9CDD2", "#E3EBEE"}  # nothing but ☁️


def test_a_part_layer_keep_reindexes_within_the_part():
    base = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"/>'
    out = transform(base, Recipe("x", "", "", "w", add=(Layer(part="cloud", keep=(1,)),)))
    assert "#B9CDD2" in out and "#E3EBEE" not in out


def test_lint_rejects_a_layer_with_both_part_and_from():
    errs = lint({"2764": Recipe("2764", "android-7.1", "1f49b", "w",
                                add=(Layer(era="android-7.1", src="1f642", part="cloud"),))})
    assert any("has both part and from" in e for e in errs)


def test_lint_rejects_an_unknown_part():
    errs = lint({"2764": Recipe("2764", "android-7.1", "1f49b", "w", add=(Layer(part="nope"),))})
    assert any("unknown part 'nope'" in e for e in errs)


def test_lint_rejects_a_non_bool_draft():
    errs = lint({"2764": Recipe("2764", "android-7.1", "1f49b", "w", draft="yes")})
    assert any("draft must be true or false" in e for e in errs)


def _tmp_dirs(tmp_path, monkeypatch, path):
    monkeypatch.setattr(recipes, "RECIPES", path)
    monkeypatch.setattr(recipes, "DERIVED", tmp_path / "derived")
    monkeypatch.setattr(recipes, "DRAFT", tmp_path / "derived" / "draft")
    monkeypatch.setattr(recipes, "DERIVED_PNG", tmp_path / "derived" / "png")


def test_build_quarantines_drafts_from_the_font(tmp_path, monkeypatch):
    p = tmp_path / "recipes.toml"
    p.write_text(
        '[1f642]\nfrom = "android-7.1:1f642"\nwhy = "w"\ndraft = true\n'
        '[1f641]\nfrom = "android-7.1:1f641"\nwhy = "w"\n',
        encoding="utf-8",
    )
    _tmp_dirs(tmp_path, monkeypatch, p)
    redraw.build(log=lambda *_: None)
    assert (tmp_path / "derived" / "draft" / "emoji_u1f642.svg").exists()
    assert not (tmp_path / "derived" / "emoji_u1f642.svg").exists()
    assert (tmp_path / "derived" / "emoji_u1f641.svg").exists()


def test_build_moves_a_key_out_of_draft_once_it_is_approved(tmp_path, monkeypatch):
    p = tmp_path / "recipes.toml"
    p.write_text(
        '[1f642]\nfrom = "android-7.1:1f642"\nwhy = "w"\ndraft = true\n', encoding="utf-8"
    )
    _tmp_dirs(tmp_path, monkeypatch, p)
    redraw.build(log=lambda *_: None)
    recipes.approve(["1f642"], path=p)
    redraw.build(log=lambda *_: None)
    assert (tmp_path / "derived" / "emoji_u1f642.svg").exists()
    assert not (tmp_path / "derived" / "draft" / "emoji_u1f642.svg").exists()


def test_build_renders_only_what_changed(tmp_path, monkeypatch):
    p = tmp_path / "recipes.toml"
    p.write_text('[1f642]\nfrom = "android-7.1:1f642"\nwhy = "w"\n[1f641]\nfrom = "android-7.1:1f641"\nwhy = "w"\n', encoding="utf-8")
    _tmp_dirs(tmp_path, monkeypatch, p)
    quiet = dict(log=lambda *_: None)
    assert redraw.build(**quiet) == ["1f642", "1f641"]
    assert redraw.build(**quiet) == []
    p.write_text(p.read_text(encoding="utf-8").replace('why = "w"\n', 'recolor = { "#FCC21B" = "#FFFFFF" }\nwhy = "w"\n', 1), encoding="utf-8")
    assert redraw.build(**quiet) == ["1f642"]
    p.write_text(p.read_text(encoding="utf-8").replace('why = "w"', 'why = "smile"'), encoding="utf-8")
    assert redraw.build(**quiet) == []
    assert redraw.build(force=True, **quiet) == ["1f642", "1f641"]


def test_build_optimizes_unless_told_not_to(tmp_path, monkeypatch):
    p = tmp_path / "recipes.toml"
    p.write_text('[1f642]\nfrom = "android-7.1:1f642"\nwhy = "w"\n', encoding="utf-8")
    _tmp_dirs(tmp_path, monkeypatch, p)
    quiet = dict(log=lambda *_: None)
    out = tmp_path / "derived" / "emoji_u1f642.svg"
    raw = render(recipes.load(p)["1f642"])
    redraw.build(**quiet)
    assert out.read_text(encoding="utf-8") != raw and "<g" not in out.read_text(encoding="utf-8")
    rows = json.loads((tmp_path / "derived" / "optimize.json").read_text(encoding="utf-8"))
    assert rows["1f642"]["level"] == optimize.LEVEL
    assert redraw.build(level="raw", **quiet) == ["1f642"]
    assert out.read_text(encoding="utf-8") == raw
    assert redraw.build(level="raw", **quiet) == []


def test_approve_refuses_a_key_that_is_not_a_draft(tmp_path):
    p = tmp_path / "recipes.toml"
    p.write_text('[1f642]\nfrom = "android-7.1:1f642"\nwhy = "w"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="1f642 is not a draft"):
        recipes.approve(["1f642"], path=p)


def test_approve_keeps_the_rest_of_the_file_intact(tmp_path):
    p = tmp_path / "recipes.toml"
    p.write_text(
        "# a comment worth keeping\n"
        '[1f642]\nfrom = "android-7.1:1f642"\ndraft = true\nwhy = "w"\n',
        encoding="utf-8",
    )
    recipes.approve(["1f642"], path=p)
    text = p.read_text(encoding="utf-8")
    assert "# a comment worth keeping" in text and "draft" not in text


def test_layers_from_masters_sharing_ids_keep_them_apart():
    r = Recipe(
        "x", "android-7.1", "1f642", "w", keep=(0,),
        add=(
            Layer("android-16", "1f975", keep=([4, 5],)),
            Layer("android-16", "1f975", keep=([11, 21],)),
        ),
    )
    ids = re.findall(r'\bid="([^"]+)"', render(r))  # render raises if picosvg sees a clash
    assert ids and len(ids) == len(set(ids))


def test_outline_draws_shapes_as_dashed_strokes():
    out = transform(SVG, Recipe("x", "e", "s", "w", outline=Outline("#112233", 4, (9, 7))))
    paths = re.findall(r"<path[^>]*>", out)
    assert len(paths) == 6
    for p in paths:
        assert 'fill="none"' in p and 'stroke="#112233"' in p and 'stroke-dasharray="9 7"' in p
    assert "#AAAAAA" not in out.upper()


def test_lint_checks_gradient_recolor_keys_against_the_donor():
    def errs(key):
        return lint({"1f970": Recipe("1f970", "android-16", "1f970", "w", recolor={key: "#FCC21B"})})

    assert errs("url(#SVGID_1_)") == []
    assert errs("url(#nope)") == ["recipes.toml [1f970]: recolor key url(#nope) not in android-16:1f970"]


def test_lint_rejects_a_bad_outline():
    errs = lint({"2764": Recipe("2764", "android-7.1", "1f49b", "w", outline=Outline("red", 4))})
    assert any("bad outline" in e for e in errs)


TONED = """
[tones.t]
base = { recolor = { "#FFCA28" = "#FAC036" } }
1f3ff = { recolor = { "#58382B" = "#70534A" }, fill = "#35201A" }

[1faf1]
from = "android-16:1faf1"
tones = "t"
draft = true
why = "w"
"""


def _toned(tmp_path, text=TONED):
    p = tmp_path / "recipes.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_tones_expand_a_recipe_into_its_skin_tone_family(tmp_path):
    got = recipes.load(_toned(tmp_path))
    assert list(got) == ["1faf1", "1faf1_1f3ff"]
    dark = got["1faf1_1f3ff"]
    assert (dark.src, dark.family, dark.fill, dark.draft) == ("1faf1_1f3ff", "1faf1", "#35201A", True)
    # The line colour is only there if `fill` painted the unfilled paths.
    assert set(re.findall(r"#[0-9A-Fa-f]{6}", render(dark))) == {"#70534A", "#35201A"}


def test_lint_names_an_unknown_tones_table(tmp_path, monkeypatch):
    monkeypatch.setattr(recipes, "RECIPES", _toned(tmp_path, TONED.replace('tones = "t"', 'tones = "nope"')))
    assert lint() == ["recipes.toml [1faf1]: unknown tones 'nope'"]


def test_approving_the_base_approves_its_skin_tones(tmp_path):
    p = _toned(tmp_path)
    recipes.approve(["1faf1"], path=p)
    assert [r.draft for r in recipes.load(p).values()] == [False, False]


def test_lint_rejects_a_recolor_key_the_donor_does_not_draw():
    errs = lint({"2764": Recipe("2764", "android-7.1", "1f49b", "w", recolor={"#123456": "#F44336"})})
    assert errs == ["recipes.toml [2764]: recolor key #123456 not in android-7.1:1f49b"]


def test_lint_wants_art_outside_the_canvas_to_say_so():
    burst = (Layer(part="burst", scale=0.6, at=(64, 14)),)
    assert lint({"1f92f": Recipe("1f92f", "android-7.1", "1f632", "w", add=burst)}) == [
        "recipes.toml [1f92f]: draws outside the canvas (top 23); move it in or set overflow = true"
    ]
    assert lint({"1f92f": Recipe("1f92f", "android-7.1", "1f632", "w", add=burst, overflow=True)}) == []
    assert lint({"2764": Recipe("2764", "android-7.1", "1f49b", "w", overflow=True)}) == [
        "recipes.toml [2764]: overflow = true but the art fits the canvas"
    ]


def test_ships_is_an_approved_recipe():
    assert recipes.ships("2705", {"2705": Recipe("2705", "android-7.1", "274e", "w")}) is True
    assert recipes.ships("2705", {"2705": Recipe("2705", "android-7.1", "274e", "w", draft=True)}) is False


def _shape(out, fill):
    """The box of the one shape filled `fill` in a transform() result."""
    from steamer.fixups import own_fill
    from steamer.parts import shape_boxes, shapes

    hits = [b for el, b in zip(shapes(out), shape_boxes(out)) if (own_fill(el) or "").upper() == fill]
    assert len(hits) <= 1
    return tuple(round(v, 1) for v in hits[0]) if hits else None


def test_cull_drops_shapes_off_the_canvas_before_placing():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
        '<path d="M0,0h10v10z" fill="#111111"/><path d="M300,0h10v10z" fill="#222222"/></svg>'
    )
    out = transform(svg, Recipe("x", "e", "s", "w", at=(64, 64)))
    assert "#222222" not in out
    assert 'transform="translate(64,64) translate(-5,-5)"' in out


def test_cut_deletes_the_shape_with_that_box():
    out = transform(SVG, Recipe("x", "e", "s", "w", cut=((20, 0, 10, 10),)))
    assert 'id="b"' not in out and 'id="a"' in out and 'id="c"' in out
    with pytest.raises(ValueError, match=r"cut box \(5, 5, 1, 1\) matches no shape"):
        transform(SVG, Recipe("x", "e", "s", "w", cut=((5, 5, 1, 1),)))


def test_cut_deletes_a_use_by_its_box():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 128 128">'
        '<defs><path id="eye" d="M20,0h10v10z"/></defs>'
        '<use xlink:href="#eye" style="fill:#FFFFFF"/><path d="M0,0h10v10z" fill="#111111"/></svg>'
    )
    out = transform(svg, Recipe("x", "e", "s", "w", keep=(0,), cut=((20, 0, 10, 10),)))
    assert "<use" not in out and "#111111" in out


GRADIENTS = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 128 128">
<defs>
<linearGradient id="g1"><stop offset="0" stop-color="#112233"/><stop offset="1" style="stop-color:#445566"/></linearGradient>
<linearGradient id="g2" xlink:href="#g1"/>
<radialGradient id="g3"><stop offset="0" style="stop-color:#FFFFFF;stop-opacity:0"/><stop offset="1" stop-color="#FFFFFF"/></radialGradient>
</defs>
<path id="p1" d="M0,0h10v10z" fill="url(#g2)"/>
<path id="p2" d="M20,0h10v10z" style="fill:url(#g3)"/>
<path id="p3" d="M40,0h10v10z" fill="#00FF00" opacity="0.5"/>
<path id="p4" d="M60,0h10v10z" fill="#0000FF"/>
</svg>"""


def test_flat_says_what_flatten_leaves_of_each_shape():
    from xml.etree import ElementTree as ET

    from steamer.parts import flat, shape_elements

    root = ET.fromstring(GRADIENTS)
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    got = [flat(el, by_id) for el in shape_elements(root)]
    # opaque gradient → first stop; see-through gradient → most opaque stop at its mean opacity
    assert got == [("#112233", 1.0), ("#FFFFFF", 0.5), ("#00FF00", 0.5), ("#0000FF", 1.0)]


def test_describe_lists_a_use_copy_with_its_box():
    from steamer.parts import describe

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 128 128">'
        '<defs><path id="eye" d="M20,0h10v10z"/></defs>'
        '<use xlink:href="#eye" style="fill:#FFFFFF"/><path d="M0,0h10v10z" fill="#111111"/></svg>'
    )
    lines = describe(svg, "t:x")
    assert lines[0] == "t:x  1 shapes, 1 <use>"
    assert lines[2].split()[:3] == ["u0", "use", "#FFFFFF"] and "[20.0, 0.0, 10.0, 10.0]" in lines[2]


def test_flatten_resolves_opaque_gradients_and_drops_see_through_overlays():
    out = transform(GRADIENTS, Recipe("x", "e", "s", "w", flatten=True))
    assert re.search(r'id="p1"[^>]*fill="#112233"', out)
    assert 'id="p2"' not in out and 'id="p3"' not in out and 'id="p4"' in out
    assert "Gradient" not in out


def test_paint_fills_one_shape_by_its_master_index():
    out = transform(SVG, Recipe("x", "e", "s", "w", keep=([2, 3],), paint={2: "#FF0000"}))
    assert re.search(r'id="c"[^>]*fill:#FF0000', out)
    assert out.count("#FF0000") == 1
    with pytest.raises(ValueError, match="paint index 0 names a shape an earlier step removed"):
        transform(SVG, Recipe("x", "e", "s", "w", keep=([2, 3],), paint={0: "#FF0000"}))


def test_stroke_adds_a_line_only_on_the_named_fills():
    out = transform(SVG, Recipe("x", "e", "s", "w", stroke=recipes.Stroke("#FF0000", 4, ("#123456",))))
    assert out.count('stroke="#FF0000"') == 1
    assert re.search(r'id="c"[^>]*fill:#123456[^>]*stroke="#FF0000"', out)
    assert picosvg_ok(out) is None


TRIM = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
<rect x="0" y="0" width="100" height="100" fill="#FFCA28"/>
<rect x="0" y="0" width="100" height="1" fill="#111111"/>
<rect x="-10" y="49" width="120" height="2" fill="#222222"/>
</svg>"""


def test_trim_clips_to_the_shrunk_silhouette():
    out = transform(TRIM, Recipe("x", "e", "s", "w", trim=2))
    assert _shape(out, "#111111") is None  # a contour line along the edge is gone
    assert _shape(out, "#222222") == (2.0, 49.0, 96.0, 2.0)  # a crease is shortened
    assert _shape(out, "#FFCA28") == (0.0, 0.0, 100.0, 100.0)


def test_trim_zero_clips_an_overhang_to_the_silhouette():
    out = transform(TRIM, Recipe("x", "e", "s", "w", trim=0))
    assert _shape(out, "#222222") == (0.0, 49.0, 100.0, 2.0)


PERSON = """
[tones.t]
base = {}
1f3fb = {}

[1f64d]
from = "android-7.1:1f64d_200d_2640"
tones = "t"
draft = true
why = "w"
"""


def test_tones_put_the_tone_after_the_first_codepoint(tmp_path):
    got = recipes.load(_toned(tmp_path, PERSON))
    assert got["1f64d_1f3fb"].src == "1f64d_1f3fb_200d_2640"
    assert got["1f64d"].src == "1f64d_200d_2640"


def test_untoned_draws_the_base_from_another_master(tmp_path):
    got = recipes.load(_toned(tmp_path, PERSON + 'untoned = { from = "android-7.1:1f642" }\n'))
    assert (got["1f64d"].era, got["1f64d"].src, got["1f64d"].family) == ("android-7.1", "1f642", "1f64d")
    assert got["1f64d"].draft and got["1f64d"].why == "w"
    assert got["1f64d_1f3fb"].src == "1f64d_1f3fb_200d_2640"


VARIANTS = """
["1faf1@a"]
from = "android-7.1:1f91a"
draft = true
why = "a"

["1faf1@b"]
from = "android-7.1:270b"
draft = true
why = "b"
[["1faf1@b".add]]
from = "android-7.1:1f642"
keep = [0]
scale = 0.3
"""


def test_variants_load_by_id_and_lint_clean(tmp_path, monkeypatch):
    p = _toned(tmp_path, VARIANTS)
    got = recipes.load(p)
    assert list(got) == ["1faf1@a", "1faf1@b"]
    assert [(r.key, r.variant, r.id, r.draft) for r in got.values()] == [
        ("1faf1", "a", "1faf1@a", True),
        ("1faf1", "b", "1faf1@b", True),
    ]
    monkeypatch.setattr(recipes, "RECIPES", p)
    assert lint() == []


def test_a_toned_variant_names_its_members_by_id(tmp_path):
    got = recipes.load(_toned(tmp_path, TONED.replace("[1faf1]", '["1faf1@a"]')))
    assert list(got) == ["1faf1@a", "1faf1_1f3ff@a"]
    assert {r.family for r in got.values()} == {"1faf1@a"}


def test_lint_rejects_a_plain_table_beside_variants(tmp_path, monkeypatch):
    monkeypatch.setattr(recipes, "RECIPES", _toned(tmp_path, VARIANTS + '[1faf1]\nfrom = "android-7.1:1f91a"\nwhy = "w"\n'))
    assert "recipes.toml [1faf1]: has variants; name this table 1faf1@<name>" in lint()


def test_lint_rejects_a_variant_that_is_not_a_draft(tmp_path, monkeypatch):
    monkeypatch.setattr(recipes, "RECIPES", _toned(tmp_path, VARIANTS.replace("draft = true\n", "", 1)))
    assert lint() == ["recipes.toml [1faf1@a]: a variant is always a draft; approve promotes it"]


def test_approving_a_variant_promotes_it_and_drops_the_others(tmp_path):
    p = _toned(tmp_path, "# keep me\n" + VARIANTS)
    assert recipes.approve(["1faf1@b"], path=p) == ["1faf1"]
    text = p.read_text(encoding="utf-8")
    assert "@" not in text and "draft" not in text and "# keep me" in text
    got = recipes.load(p)
    assert list(got) == ["1faf1"]
    assert (got["1faf1"].src, got["1faf1"].add[0].src, got["1faf1"].add[0].keep) == ("270b", "1f642", (0,))


def test_an_embedded_svg_font_is_drawn_as_paths():
    from steamer.fixups import apply

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"><defs>'
        '<font horiz-adv-x="1000"><font-face font-family="Sans" units-per-em="1000"/>'
        '<glyph unicode="A" d="M0,0L500,700L1000,0z"/></font></defs>'
        "<text style=\"fill:#2F2F2F; font-family:'Sans'; font-size:20px;\" transform=\"matrix(1 0 0 1 10 90)\">A</text>"
        "</svg>"
    )
    out, applied = apply(svg)
    assert applied == ["outline_svg_fonts", "drop_unsupported"]
    assert '<path d="M0,0L500,700L1000,0z" transform="translate(0,0) scale(0.02,-0.02)" fill="#2F2F2F"' in out
    assert "<text" not in out and "<font" not in out
    assert picosvg_ok(out) is None


def test_cull_drops_a_use_of_an_off_canvas_shape():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 128 128">'
        '<defs><path id="far" d="M300,0h10v10z"/></defs>'
        '<use xlink:href="#far" style="fill:#222222"/><path d="M0,0h10v10z" fill="#111111"/></svg>'
    )
    assert "<use" not in transform(svg, Recipe("x", "e", "s", "w"))


IDS = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
<g id="eyebrows_1_"><path d="M0,0h10v10z" fill="#111111"/></g>
<path id="nose" d="M20,0h10v10z" fill="#222222"/>
<path id="veil" d="M40,0h10v10z" fill="#333333" opacity="0.5"/>
<path id="mist" d="M60,0h10v10z" style="fill:#444444;opacity:0.5"/>
</svg>"""


def test_strip_deletes_every_element_whose_id_contains_the_name():
    out = transform(IDS, Recipe("x", "e", "s", "w", strip=("eyebrow",)))
    assert "#111111" not in out and "#222222" in out


def test_strip_that_matches_no_id_is_an_error():
    with pytest.raises(ValueError, match=r"strip \['hat'\] matches no id"):
        transform(IDS, Recipe("x", "e", "s", "w", strip=("hat",)))


def test_paint_keeps_a_translucent_shape_through_flatten_as_a_solid():
    out = transform(IDS, Recipe("x", "e", "s", "w", flatten=True, paint={2: "#ABCDEF", 3: "#FEDCBA"}))
    assert "#ABCDEF" in out and "#FEDCBA" in out and "opacity" not in out
    assert 'id="veil"' not in transform(IDS, Recipe("x", "e", "s", "w", flatten=True))


def test_opacity_sets_one_shape_and_holds_it_through_flatten():
    out = transform(IDS, Recipe("x", "e", "s", "w", flatten=True, opacity={2: 0.3}))
    assert 'id="veil"' in out and 'opacity="0.3"' in out and 'id="mist"' not in out
    with pytest.raises(ValueError, match="opacity index 2 names a shape an earlier step removed"):
        transform(IDS, Recipe("x", "e", "s", "w", keep=(0,), opacity={2: 0.3}))


LAYERED = """
[tones.t]
base = {}
1f3fb = { recolor = { "#FAC036" = "#101010" } }

[1faf1]
from = "android-7.1:1f91a"
tones = "t"
why = "w"
[[1faf1.add]]
from = "android-7.1:270b"
tones = "t"
[[1faf1.add]]
from = "android-7.1:1f44d"
retone = "t"
"""


def test_a_layer_with_tones_takes_the_toned_master_and_the_table(tmp_path):
    light = recipes.load(_toned(tmp_path, LAYERED))["1faf1_1f3fb"]
    assert (light.src, light.add[0].src, light.add[1].src) == ("1f91a_1f3fb", "270b_1f3fb", "1f44d")
    assert light.add[1].recolor == {"#FAC036": "#101010"}  # retone: the untoned master, recoloured


def test_a_layer_with_tones_needs_the_recipe_to_have_them(tmp_path):
    text = LAYERED.replace('from = "android-7.1:1f91a"\ntones = "t"', 'from = "android-7.1:1f91a"')
    with pytest.raises(ValueError, match="a layer has tones or retone but the recipe has neither"):
        recipes.load(_toned(tmp_path, text))


def test_retone_draws_every_tone_from_the_untoned_master(tmp_path):
    text = '[tones.t]\nbase = {}\n1f3ff = { recolor = { "#FCC21B" = "#70534A" } }\n[1f3c7]\nfrom = "android-7.1:1f3c7"\nretone = "t"\nwhy = "w"\n'
    got = recipes.load(_toned(tmp_path, text))
    assert list(got) == ["1f3c7", "1f3c7_1f3ff"]
    assert (got["1f3c7_1f3ff"].src, got["1f3c7_1f3ff"].family) == ("1f3c7", "1f3c7")
    assert got["1f3c7_1f3ff"].recolor == {"#FCC21B": "#70534A"}


def test_lint_lets_a_tones_table_name_a_colour_one_donor_lacks(tmp_path, monkeypatch):
    text = '[tones.t]\nbase = { recolor = { "#123456" = "#654321" } }\n[1f3c7]\nfrom = "android-7.1:1f3c7"\nretone = "t"\nwhy = "w"\n'
    monkeypatch.setattr(recipes, "RECIPES", _toned(tmp_path, text))
    assert lint() == []


def test_pair_key_spells_both_tones_or_the_short_form():
    hold = "1f469_200d_1f91d_200d_1f468"
    assert pair_key("1f46b", hold, "1f3fb", "1f3fb") == "1f46b_1f3fb"
    assert pair_key("1f46b", hold, "1f3fb", "1f3ff") == "1f469_1f3fb_200d_1f91d_200d_1f468_1f3ff"
    assert pair_key("1f46f_200d_2642", "1f468_200d_1f430_200d_1f468", "1f3fc", "1f3fc") == "1f46f_1f3fc_200d_2642"
    kiss = "1f469_200d_2764_200d_1f48b_200d_1f468"
    assert pair_key(kiss, kiss, "1f3fd", "1f3fd") == "1f469_1f3fd_200d_2764_200d_1f48b_200d_1f468_1f3fd"


PAIR = """
[tones.t]
base = {}
1f3fb = { recolor = { "#FCC21B" = "#FADCBC" } }
1f3ff = { recolor = { "#FCC21B" = "#70534A" } }

[1f46b]
from = "android-7.1:1f46b"
keep = [[51, 79]]
retone = "t"
pair = "1f469_200d_1f91d_200d_1f468"
why = "w"
[[1f46b.add]]
from = "android-7.1:1f46b"
keep = [[80, 100]]
retone = "t"
second = true
"""


def test_pair_gives_each_person_their_own_tone(tmp_path):
    got = recipes.load(_toned(tmp_path, PAIR))
    assert len(got) == 26 and all(r.family == "1f46b" for r in got.values())
    mixed = got["1f469_1f3fb_200d_1f91d_200d_1f468_1f3ff"]
    assert mixed.recolor == {"#FCC21B": "#FADCBC"} and mixed.add[0].recolor == {"#FCC21B": "#70534A"}
    assert got["1f46b"].recolor == {} and mixed.src == "1f46b"


def test_second_needs_a_pair(tmp_path):
    with pytest.raises(ValueError, match="second needs pair"):
        recipes.load(_toned(tmp_path, PAIR.replace('pair = "1f469_200d_1f91d_200d_1f468"\n', "")))


def test_clip_keeps_only_what_lies_inside_the_box():
    out = transform(SVG, Recipe("x", "e", "s", "w", clip=(0, 0, 25, 128)))
    assert 'id="a"' in out and 'id="b"' in out and 'id="c"' not in out
    x, _, w, _ = redraw.ink_box(out)
    assert (round(x), round(x + w)) == (0, 25)  # b reached x = 30 before the cut


def test_spare_holds_a_shape_back_from_flatten():
    out = transform(IDS, Recipe("x", "e", "s", "w", flatten=True, spare=(2,)))
    assert 'id="veil"' in out and "opacity" in out and 'id="mist"' not in out


GROUPED = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
<g opacity="0.6"><path id="lens" d="M0,0h10v10z" fill="#333333"/></g>
<path id="rim" d="M20,0h10v10z" fill="#222222"/>
</svg>"""


def test_paint_keeps_the_translucent_group_around_a_painted_shape():
    out = transform(GROUPED, Recipe("x", "e", "s", "w", flatten=True, paint={0: "#EEEEEE"}))
    assert "#EEEEEE" in out and 'opacity="0.6"' in out
    assert 'id="lens"' not in transform(GROUPED, Recipe("x", "e", "s", "w", flatten=True))


def test_trim_on_a_layer_clips_its_lines_to_its_own_silhouette():
    hand = dict(era="android-16", src="1f92d", keep=(7, 8), recolor={"url(#prop-2_1_)": "#E48C15", "#EB8F00": "#B55E19"})

    def bottom(**more):
        out = transform(SVG, Recipe("x", "e", "s", "w", keep=(0,), add=(Layer(**hand, **more),)))
        assert "#B55E19" in out  # the lines between the fingers stay either way
        _, y, _, h = redraw.ink_box(out)
        return y + h

    # The contour line runs 1.4 below the hand's fill; trimmed, nothing reaches past the fill.
    assert bottom(trim=3.0) < bottom() - 1


SHIPPED = """# header

# the smile, as shipped
[1f642]
from = "android-7.1:1f642"
why = "old"

[1f641]
from = "android-7.1:1f641"
draft = true
why = "frown"
"""


def test_put_replaces_a_shipped_table_in_place_and_it_keeps_shipping():
    scratch = '[1f642]\nfrom = "android-7.1:1f642"\nrecolor = { "#FCC21B" = "#FFFFFF" }\ndraft = true\nwhy = "new"\n'
    text, done = recipes.overlay(SHIPPED, scratch)
    assert done == {"1f642": "replaced, ships"}
    assert "# the smile, as shipped\n[1f642]\nfrom" in text and 'why = "new"' in text and 'why = "old"' not in text
    assert text.index("[1f642]") < text.index("[1f641]") and text.count("draft") == 1


def test_put_lands_a_new_table_as_a_draft_before_why_and_a_draft_stays_one():
    scratch = '[2764]\nfrom = "android-7.1:1f49b"\nwhy = "red"\n\n[1f641]\nfrom = "android-7.1:1f641"\nwhy = "f"\n'
    text, done = recipes.overlay(SHIPPED, scratch)
    assert done == {"2764": "added, draft", "1f641": "replaced, draft"}
    assert '[2764]\nfrom = "android-7.1:1f49b"\ndraft = true\nwhy = "red"\n' in text
    assert '[1f641]\nfrom = "android-7.1:1f641"\ndraft = true\nwhy = "f"\n' in text
    assert recipes.parse(text)["1f642"].draft is False


def test_put_refuses_a_layer_header_naming_another_table():
    scratch = '[2764]\nfrom = "android-7.1:1f49b"\nwhy = "w"\n[[1f642.add]]\nfrom = "android-7.1:1f642"\n'
    with pytest.raises(ValueError, match="2764: layer header '\\[\\[1f642.add\\]\\]' belongs to another table"):
        recipes.overlay(SHIPPED, scratch)


def test_put_writes_the_banner_once_before_the_first_new_table():
    scratch = '[2764]\nfrom = "android-7.1:1f49b"\nwhy = "a"\n[1f642]\nfrom = "android-7.1:1f642"\nwhy = "b"\n[1f49b]\nfrom = "android-7.1:1f49b"\nwhy = "c"\n'
    text, _ = recipes.overlay(SHIPPED, scratch, banner="Round 10")
    assert text.count("# ── Round 10 ") == 1
    assert text.index("Round 10") < text.index("[2764]") < text.index("[1f49b]")
    assert text.index("[1f642]") < text.index("Round 10")
    assert len(next(line for line in text.splitlines() if "Round 10" in line)) == 78


def test_drop_tables_removes_a_key_and_its_variants_and_nothing_else(tmp_path):
    p = _toned(tmp_path, TONED.replace("[1faf1]\nfrom", "[1f642]\nfrom") + VARIANTS)
    assert recipes.drop_tables(["1faf1"], path=p) == ["1faf1@a", "1faf1@b"]
    text = p.read_text(encoding="utf-8")
    assert "1faf1@" not in text and "[tones.t]" in text and "[1f642]" in text
    assert list(recipes.load(p)) == ["1f642", "1f642_1f3ff"]
    with pytest.raises(ValueError, match="no recipe for '1faf1'"):
        recipes.drop_tables(["1faf1"], path=p)


def test_lint_only_looks_at_the_named_tables():
    book = {
        "x": Recipe("2764", "android-7.1", "1f49b", "w"),
        "y": Recipe("2764", "android-7.1", "ffffff", "w"),
    }
    assert lint(book, only={"x"}) == []
    assert lint(book, only={"y"}) != []


def test_every_op_is_a_documented_key():
    assert {f.name for f in fields(Ops)} - {"shared"} <= {k for k, _, _ in KEYS}


def test_an_unknown_key_is_refused():
    with pytest.raises(ValueError, match=r"recipes\.toml \[1f642\]: unknown key 'recolour'"):
        recipes.parse('[1f642]\nfrom = "android-7.1:1f642"\nrecolour = {}\n')
    with pytest.raises(ValueError, match=r"recipes\.toml \[1f642\] add\[0\]: unknown key 'why'"):
        recipes.parse('[1f642]\nfrom = "android-7.1:1f642"\n[[1f642.add]]\nfrom = "android-7.1:1f642"\nwhy = "w"\n')


def test_clip_spare_and_layer_trim_load_from_toml(tmp_path):
    text = '[1faf1]\nfrom = "android-7.1:1f91a"\nflatten = true\nspare = [1]\nclip = [0, 0, 64, 128]\nwhy = "w"\n[[1faf1.add]]\nfrom = "android-7.1:270b"\ntrim = 3\n'
    r = recipes.load(_toned(tmp_path, text))["1faf1"]
    assert (r.spare, r.clip, r.add[0].trim) == ((1,), (0, 0, 64, 128), 3.0)


def test_a_stencil_layer_cuts_what_lies_under_it_to_its_shape():
    base = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"><rect width="128" height="128" fill="#7CB342"/></svg>'
    out = transform(base, Recipe("x", "e", "s", "w", add=(Layer(era="android-7.1", src="1f642", keep=(0,), stencil=True),)))
    assert "#FCC21B" not in out  # the stencil draws nothing
    assert "#7CB342" in out
    assert tuple(round(v) for v in redraw.ink_box(out)) == (0, 10, 128, 109)  # the 7.1 blob's box


def test_lint_refuses_colour_ops_on_a_stencil():
    stencil = Layer(era="latest", src="1faeb", keep=(20,), stencil=True, fill="#000000")
    assert lint({"1faeb": Recipe("1faeb", "android-7.1", "1f642", "w", add=(stencil,))}) == [
        "recipes.toml [1faeb] add[0]: a stencil draws nothing; fill has no effect"
    ]


def test_stencil_loads_from_toml_and_is_refused_on_a_table(tmp_path):
    text = '[1faeb]\nfrom = "android-7.1:1f642"\nwhy = "w"\n[[1faeb.add]]\nfrom = "latest:1faeb"\nkeep = [20]\nstencil = true\n'
    assert recipes.load(_toned(tmp_path, text))["1faeb"].add[0].stencil is True
    with pytest.raises(ValueError, match="unknown key 'stencil'"):
        recipes.load(_toned(tmp_path, '[1faeb]\nfrom = "android-7.1:1f642"\nstencil = true\nwhy = "w"\n'))


def test_lint_wants_spare_to_come_with_flatten_and_clip_to_be_a_box():
    errs = lint({"2764": Recipe("2764", "android-7.1", "1f49b", "w", spare=(0,), clip=(0, 0, 10))})
    assert errs == [
        "recipes.toml [2764]: spare only holds shapes back from flatten; add flatten = true or drop it",
        "recipes.toml [2764]: clip (0, 0, 10) is not [x, y, w, h]",
    ]
    assert lint({"2764": Recipe("2764", "android-7.1", "1f49b", "w", flatten=True, spare=(9,))}) == [
        "recipes.toml [2764]: spare index 9 but master has 1 shapes"
    ]
