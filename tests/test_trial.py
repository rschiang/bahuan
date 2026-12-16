from steamer import recipes
from steamer.trial import run

SCRATCH = """[2764]
from = "android-7.1:1f49b"
recolor = { "#FBB817" = "#F44336" }

["2764@b"]
from = "android-7.1:1f49b"
recolor = { "#FBB817" = "red" }
"""


def test_try_renders_candidates_without_touching_the_recipes(tmp_path):
    scratch = tmp_path / "scratch.toml"
    scratch.write_text(SCRATCH, encoding="utf-8")
    before = recipes.RECIPES.read_bytes()
    out, lines = tmp_path / "out.png", []
    assert run(scratch, out=out, log=lines.append) is True
    assert out.exists()
    assert "[2764] ok" in lines and "[2764@b] ok" in lines
    assert recipes.RECIPES.read_bytes() == before


def test_try_fails_on_a_shape_index_the_donor_lacks(tmp_path):
    scratch = tmp_path / "scratch.toml"
    scratch.write_text('[2764]\nfrom = "android-7.1:1f49b"\nkeep = [99]\n', encoding="utf-8")
    lines = []
    assert run(scratch, out=tmp_path / "out.png", log=lines.append) is False
    assert any("keep index 99" in line for line in lines)
