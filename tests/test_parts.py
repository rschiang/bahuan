import pytest

from steamer.parts import (
    Part,
    expand_keep,
    iou,
    lint,
    load_parts,
    shape_boxes,
    shapes,
    signatures,
    union_box,
)

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
<defs><path id="clip" d="M0,0h128v128z"/></defs>
<path d="M10,10h20v20z" fill="#AAAAAA"/>
<g><circle cx="80" cy="40" r="10" fill="#2F2F2F"/></g>
<rect x="0" y="100" width="40" height="8" fill="#2F2F2F"/>
</svg>"""


def test_shapes_skip_defs_so_indices_match_what_is_drawn():
    assert [el.tag.rpartition("}")[2] for el in shapes(SVG)] == ["path", "circle", "rect"]


def test_shape_boxes_cover_every_shape_type():
    boxes = [tuple(round(v, 1) for v in b) for b in shape_boxes(SVG)]
    assert boxes == [(10.0, 10.0, 20.0, 20.0), (70.0, 30.0, 20.0, 20.0), (0.0, 100.0, 40.0, 8.0)]


def test_shape_boxes_apply_ancestor_transforms():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg"><g transform="translate(10,20)">'
        '<rect width="4" height="6" fill="#000000"/></g></svg>'
    )
    assert [tuple(round(v, 1) for v in b) for b in shape_boxes(svg)] == [(10.0, 20.0, 4.0, 6.0)]


def test_union_box_spans_every_box():
    assert union_box([(0, 0, 10, 10), (20, 5, 10, 10)]) == (0, 0, 30, 15)


def test_expand_keep_takes_ints_and_inclusive_ranges():
    assert expand_keep([0, [2, 4], 2], 6) == [0, 2, 3, 4]


def test_expand_keep_rejects_an_index_past_the_end():
    with pytest.raises(ValueError, match="keep index 6 but master has 6 shapes"):
        expand_keep([6], 6)


def test_expand_keep_rejects_junk():
    with pytest.raises(ValueError, match=r"bad keep entry"):
        expand_keep(["0"], 6)


def test_signature_matches_the_same_shape_at_another_size_and_place():
    small = '<svg xmlns="http://www.w3.org/2000/svg"><circle cx="10" cy="10" r="5"/></svg>'
    big = '<svg xmlns="http://www.w3.org/2000/svg"><circle cx="90" cy="60" r="30"/></svg>'
    assert iou(int(signatures(small)[0][1], 2), int(signatures(big)[0][1], 2)) > 0.95


def test_signature_separates_a_circle_from_a_bar():
    circle = '<svg xmlns="http://www.w3.org/2000/svg"><circle cx="10" cy="10" r="5"/></svg>'
    bar = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="60" height="6"/></svg>'
    assert iou(int(signatures(circle)[0][1], 2), int(signatures(bar)[0][1], 2)) < 0.4


def test_lint_catches_a_bbox_that_no_longer_matches_the_shapes():
    good = load_parts()["eyes.dot"]
    moved = Part(good.name, good.era, good.src, good.keep, (0.0, 0.0, 1.0, 1.0), good.why)
    errs = lint({"eyes.dot": moved})
    assert len(errs) == 1 and "eyes.dot" in errs[0] and "shapes moved" in errs[0]


def test_lint_passes_the_shipped_catalog():
    assert lint() == []
