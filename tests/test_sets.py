import json

from steamer.manifest import Manifest
from steamer.recipes import Recipe
from steamer.resolve import Pick
from steamer.sets import Stray, check, lines, lint, with_choices

GROUPS = {"g": {"keys": ["2705", "274e"], "era": "android-7.1"}}


def picks(**eras):
    return {k.removeprefix("k"): Pick(k.removeprefix("k"), era, "subgroup") for k, era in eras.items()}


def test_a_set_on_its_era_has_no_strays():
    got = check(picks(k2705="android-7.1", k274e="android-7.1"), groups=GROUPS, recipes={})
    assert got == {"g": (2, [])}


def test_a_member_on_another_era_is_a_stray():
    got = check(picks(k2705="android-7.1", k274e="android-12"), groups=GROUPS, recipes={})
    assert got == {"g": (2, [Stray("274e", "android-12", False, False)])}


def test_a_stray_that_the_baseline_did_not_have_is_blamed_on_the_choices():
    base = picks(k2705="android-7.1", k274e="android-7.1")
    now = picks(k2705="android-7.1", k274e="android-12")
    got = check(now, baseline=base, groups=GROUPS, recipes={})
    assert got["g"][1] == [Stray("274e", "android-12", False, True)]
    assert lines(got, GROUPS) == ["g (android-7.1): 1/2", "  ❎ 274e  android-12  from choices"]


def test_an_approved_recipe_keeps_its_member_in_step_and_a_draft_does_not():
    now = picks(k2705="android-12", k274e="android-7.1")
    approved = {"2705": Recipe("2705", "android-7.1", "274e", "w")}
    draft = {"2705": Recipe("2705", "android-7.1", "274e", "w", draft=True)}
    assert check(now, groups=GROUPS, recipes=approved) == {"g": (2, [])}
    assert check(now, groups=GROUPS, recipes=draft)["g"][1] == [
        Stray("2705", "android-12", True, False)
    ]


def test_a_group_without_an_era_is_not_a_set():
    groups = {**GROUPS, "view": {"keys": ["2705"]}}
    got = check(picks(k2705="android-12", k274e="android-7.1"), groups=groups, recipes={})
    assert list(got) == ["g"]


def test_with_choices_applies_sets_and_removals_without_touching_the_manifest(tmp_path):
    m = Manifest(fallback=["android-7.1"], avoid=[], override={"1f52b": "android-12"})
    p = tmp_path / "choices.json"
    p.write_text(
        json.dumps(
            {"subgroup": {"time": "android-16"}, "override": {"1f52b": None, "274e": "android-12"}}
        ),
        encoding="utf-8",
    )
    m2 = with_choices(m, p)
    assert m2.override == {"274e": "android-12"} and m2.subgroup == {"time": "android-16"}
    assert m.override == {"1f52b": "android-12"} and m.subgroup == {}


def test_lint_names_an_unknown_key_and_an_unknown_era():
    errs = lint({"g": {"keys": ["zzzz"], "era": "nope"}})
    assert errs == [
        "groups.toml [g]: unknown emoji key 'zzzz'",
        "groups.toml [g]: unknown era 'nope'",
    ]


def test_waiting_drafts_fold_into_one_line():
    draft = {k: Recipe(k, "android-7.1", "274e", "w", draft=True) for k in GROUPS["g"]["keys"]}
    got = check(picks(k2705="android-12", k274e="android-12"), groups=GROUPS, recipes=draft)
    assert lines(got, GROUPS) == ["g (android-7.1): 0/2", "  2 draft recipes waiting: ✅ ❎"]
