import re

import pytest

from steamer import redraw
from steamer.fixups import picosvg_ok
from steamer.redraw import Layer, Outline, Recipe, _place, lint, render, transform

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


def _tmp_dirs(tmp_path, monkeypatch, recipes):
    monkeypatch.setattr(redraw, "RECIPES", recipes)
    monkeypatch.setattr(redraw, "DERIVED", tmp_path / "derived")
    monkeypatch.setattr(redraw, "DRAFT", tmp_path / "derived" / "draft")
    monkeypatch.setattr(redraw, "DERIVED_PNG", tmp_path / "derived" / "png")


def test_build_quarantines_drafts_from_the_font(tmp_path, monkeypatch):
    recipes = tmp_path / "recipes.toml"
    recipes.write_text(
        '[1f642]\nfrom = "android-7.1:1f642"\nwhy = "w"\ndraft = true\n'
        '[1f641]\nfrom = "android-7.1:1f641"\nwhy = "w"\n',
        encoding="utf-8",
    )
    _tmp_dirs(tmp_path, monkeypatch, recipes)
    redraw.build(log=lambda *_: None)
    assert (tmp_path / "derived" / "draft" / "emoji_u1f642.svg").exists()
    assert not (tmp_path / "derived" / "emoji_u1f642.svg").exists()
    assert (tmp_path / "derived" / "emoji_u1f641.svg").exists()


def test_build_moves_a_key_out_of_draft_once_it_is_approved(tmp_path, monkeypatch):
    recipes = tmp_path / "recipes.toml"
    recipes.write_text(
        '[1f642]\nfrom = "android-7.1:1f642"\nwhy = "w"\ndraft = true\n', encoding="utf-8"
    )
    _tmp_dirs(tmp_path, monkeypatch, recipes)
    redraw.build(log=lambda *_: None)
    redraw.approve(["1f642"], path=recipes)
    redraw.build(log=lambda *_: None)
    assert (tmp_path / "derived" / "emoji_u1f642.svg").exists()
    assert not (tmp_path / "derived" / "draft" / "emoji_u1f642.svg").exists()


def test_approve_refuses_a_key_that_is_not_a_draft(tmp_path):
    p = tmp_path / "recipes.toml"
    p.write_text('[1f642]\nfrom = "android-7.1:1f642"\nwhy = "w"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="1f642 is not a draft"):
        redraw.approve(["1f642"], path=p)


def test_approve_keeps_the_rest_of_the_file_intact(tmp_path):
    p = tmp_path / "recipes.toml"
    p.write_text(
        "# a comment worth keeping\n"
        '[1f642]\nfrom = "android-7.1:1f642"\ndraft = true\nwhy = "w"\n',
        encoding="utf-8",
    )
    redraw.approve(["1f642"], path=p)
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
    got = redraw.load(_toned(tmp_path))
    assert list(got) == ["1faf1", "1faf1_1f3ff"]
    dark = got["1faf1_1f3ff"]
    assert (dark.src, dark.family, dark.fill, dark.draft) == ("1faf1_1f3ff", "1faf1", "#35201A", True)
    # The line colour is only there if `fill` painted the unfilled paths.
    assert set(re.findall(r"#[0-9A-Fa-f]{6}", render(dark))) == {"#70534A", "#35201A"}


def test_lint_names_an_unknown_tones_table(tmp_path, monkeypatch):
    monkeypatch.setattr(redraw, "RECIPES", _toned(tmp_path, TONED.replace('tones = "t"', 'tones = "nope"')))
    assert lint() == ["recipes.toml [1faf1]: unknown tones 'nope'"]


def test_approving_the_base_approves_its_skin_tones(tmp_path):
    p = _toned(tmp_path)
    redraw.approve(["1faf1"], path=p)
    assert [r.draft for r in redraw.load(p).values()] == [False, False]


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


def test_ships_is_a_fix_or_an_approved_recipe():
    assert redraw.ships("2705", {"2705": Recipe("2705", "android-7.1", "274e", "w")}) == "derived"
    assert redraw.ships("2705", {"2705": Recipe("2705", "android-7.1", "274e", "w", draft=True)}) == ""
    assert redraw.ships("1faeb", {}) == "fix"
