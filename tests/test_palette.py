import pytest

from steamer import palette, recipes
from steamer.palette import apply, levels, lint, name_of, resolve
from steamer.recipes import Recipe
from steamer.redraw import render

TEMP = """
era = "android-7.1"

[use]
ink = "#101010"
skin.1f3fd = "#AA7755"

[classic]
ink = ["#2F2F2F", "#333333"]

[tone.skin]
1f3fd = "#BF8F68"
"""

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
<path d="M0,0h10v10z" fill="#2f2f2f"/>
<path d="M20,0h10v10z" style="fill:#BF8F68"/>
<path d="M40,0h10v10z" fill="#333333"/>
</svg>"""


def temp(tmp_path, text=TEMP):
    p = tmp_path / "palette.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_a_name_resolves_to_its_colour_and_hex_to_itself():
    assert resolve("ink") == "#2F2F2F"
    assert resolve("skin.1f3fd") == "#BF8F68"
    assert resolve("#abcdef") == "#abcdef"
    with pytest.raises(ValueError, match="unknown colour name 'inkk'"):
        resolve("inkk")


def test_the_palette_file_is_well_formed():
    assert lint() == []


def test_levels_are_tone_then_people_then_global():
    assert levels("1f44b_1f3fd") == ("1f3fd", "global")
    assert levels("1f468") == ("base", "global")
    assert levels("1f600") == ("global",)
    assert levels("1faf1_1f3fb_200d_1faf2_1f3fc") == ("global",)  # two tones: neither scope fits


def test_a_hex_is_named_by_the_most_specific_level():
    assert name_of("#6d4c41", "1f468") == "hair.base"
    assert name_of("#6D4C41", "1f3d2") == "brown-600"
    assert name_of("#FCC21B", "1f468") == "skin.base"
    assert name_of("#FCC21B", "1f600") == "yellow"


def test_an_empty_use_table_leaves_the_svg_alone():
    assert apply(SVG, "1f600") is SVG


def test_use_recolours_a_name_with_its_spellings_only_in_its_scope(tmp_path):
    p = palette.load(temp(tmp_path))
    toned = apply(SVG, "1f44b_1f3fd", p)
    assert toned.count("#101010") == 2 and toned.count("#AA7755") == 1
    assert "#BF8F68" not in toned
    other = apply(SVG, "1f44b_1f3fb", p)
    assert other.count("#101010") == 2 and "#BF8F68" in other


def test_lint_names_a_hex_listed_under_two_names(tmp_path):
    p = temp(tmp_path, 'era = "android-7.1"\n[classic]\nink = "#2F2F2F"\ncoal = ["#303030", "#2f2f2f"]\n')
    assert lint(p) == ["palette.toml: #2F2F2F is both ink and coal in global"]


def test_lint_rejects_an_unknown_name_in_use(tmp_path):
    p = temp(tmp_path, 'era = "android-7.1"\n[use]\nnope = "#000000"\n[classic]\nink = "#2F2F2F"\n')
    assert lint(p) == ["palette.toml [use]: unknown name 'nope'"]


def test_nearest_names_an_exact_colour_first():
    assert palette.nearest("#FCC21B")[0] == ("yellow", "#FCC21B", 0.0)


def test_snap_keeps_two_shades_two_and_never_takes_a_held_name():
    # Both are nearest to yellow; only the nearer one takes it.
    assert palette.snap(["#FDC21D", "#FDC31B"]) == {"#FDC31B": "yellow"}
    assert palette.snap(["#FCC21B", "#FDC31B"]) == {}


def test_a_recipe_paints_with_a_name(tmp_path):
    p = tmp_path / "recipes.toml"
    p.write_text(
        '[2764]\nfrom = "android-7.1:1f49b"\nrecolor = { "#FBB817" = "red" }\nwhy = "w"\n',
        encoding="utf-8",
    )
    assert recipes.load(p)["2764"].recolor == {"#FBB817": "#DB4437"}


def test_a_recipe_with_an_unknown_name_does_not_load(tmp_path):
    p = tmp_path / "recipes.toml"
    p.write_text('[2764]\nfrom = "android-7.1:1f49b"\nfill = "inkk"\nwhy = "w"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"^recipes\.toml \[2764\]: unknown colour name 'inkk'$"):
        recipes.load(p)


def test_use_reaches_recipe_output(tmp_path, monkeypatch):
    monkeypatch.setattr(palette, "PALETTE", temp(tmp_path))
    out = render(Recipe("1f642", "android-7.1", "1f642", "w"))
    assert "#101010" in out and "#2F2F2F" not in out.upper()
