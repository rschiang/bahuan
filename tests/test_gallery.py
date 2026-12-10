import random

import pytest
from PIL import Image, ImageDraw

from steamer.emoji import cluster_key
from steamer.gallery import tier


@pytest.mark.parametrize("key, want", [
    ("1f64d_200d_2642", "1f64d"),
    ("1f64d", "1f64d"),
    ("1f469_200d_1f52c", "p:1f52c"),
    ("1f9d1_200d_1f52c", "p:1f52c"),
    ("1f468_200d_2695", "p:2695"),
    ("1f468_200d_1f469_200d_1f466", "1f468_200d_1f469_200d_1f466"),
    ("1f9d1_200d_1f91d_200d_1f9d1", "1f9d1_200d_1f91d_200d_1f9d1"),
    ("1f469_200d_2764_200d_1f468", "1f469_200d_2764_200d_1f468"),
])
def test_cluster_key(key, want):
    assert cluster_key(key) == want


def _disc(fill) -> Image.Image:
    im = Image.new("RGBA", (72, 72))
    ImageDraw.Draw(im).ellipse((8, 8, 64, 64), fill=fill)
    return im


def test_tier_same_file(tmp_path):
    assert tier("abc", tmp_path / "missing-a.png", "abc", tmp_path / "missing-b.png") == 1


def test_tier_same_drawing_resaved(tmp_path):
    a = _disc((220, 40, 40, 255))
    b = a.copy()
    rng = random.Random(1)
    px = b.load()
    for y in range(72):
        for x in range(72):
            r, g, bl, al = px[x, y]
            if al:
                d = rng.choice((-1, 1))
                px[x, y] = (r + d, g + d, bl + d, al)
    a.save(tmp_path / "a.png")
    b.save(tmp_path / "b.png")
    assert tier("sha-a", tmp_path / "a.png", "sha-b", tmp_path / "b.png") == 2


def test_tier_different_drawing(tmp_path):
    _disc((220, 40, 40, 255)).save(tmp_path / "a.png")
    sq = Image.new("RGBA", (72, 72))
    ImageDraw.Draw(sq).rectangle((4, 4, 68, 68), fill=(40, 40, 220, 255))
    sq.save(tmp_path / "b.png")
    assert tier("sha-a", tmp_path / "a.png", "sha-b", tmp_path / "b.png") == 0
