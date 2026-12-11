"""Bullet and numbered lists in a description: reading them and the text edits
behind the Document Editor's list keys and actions (MELLON-EDIT-SRS-373 to -393)."""
from __future__ import annotations

import pytest

from mellon import textlists
from mellon.textlists import BULLET, NUMBERED, ListItem


def _levels(text: str) -> list[int]:
    return [it.level if isinstance(it, ListItem) else 0 for it in textlists.items(text)]


# --- Reading -----------------------------------------------------------------


@pytest.mark.parametrize(
    "line, kind, marker, text",
    [
        ("- alpha", BULLET, "-", "alpha"),
        ("* alpha", BULLET, "*", "alpha"),
        ("1. alpha", NUMBERED, "1.", "alpha"),
        ("12) alpha", NUMBERED, "12)", "alpha"),
        ("123456789. alpha", NUMBERED, "123456789.", "alpha"),
        ("  - alpha", BULLET, "-", "alpha"),
        ("\t3. alpha", NUMBERED, "3.", "alpha"),
        ("- ", BULLET, "-", ""),
        ("-  two spaces", BULLET, "-", " two spaces"),
    ],
)
def test_list_item_is_read(line, kind, marker, text):
    """A line with an item marker and a space after it is a list item."""
    item = textlists.parse_line(line)
    assert item is not None
    assert (item.kind, item.marker, item.text) == (kind, marker, text)


@pytest.mark.parametrize(
    "line",
    ["", "alpha", "-alpha", "-", "*bold", "--- rule", "1.5 V is the limit", "1.", "1234567890. ten digits",
     "a. letter", "(1) parenthesised", "x - not at the start"],
)
def test_line_without_an_item_marker_is_not_a_list_item(line):
    """Each other line stays an ordinary line."""
    assert textlists.parse_line(line) is None
    assert textlists.items(line) == [line]


def test_has_list():
    assert textlists.has_list("Intro\n- alpha")
    assert not textlists.has_list("Intro\n-alpha\n1.5 V")


def test_list_level_follows_two_spaces_per_level():
    assert _levels("- a\n  - b\n    - c\n      - d") == [1, 2, 3, 4]


def test_list_level_is_at_most_4():
    assert _levels("- a\n  - b\n    - c\n      - d\n        - e") == [1, 2, 3, 4, 4]


def test_list_level_of_an_indented_first_item_is_1():
    assert _levels("    - a\n    - b") == [1, 1]


def test_list_level_is_at_most_one_more_than_the_item_above():
    """Deeper indentation nests one level, however deep it is."""
    assert _levels("- a\n        - b") == [1, 2]


def test_siblings_with_the_same_indentation_share_a_level():
    """Four-space nesting, as Markdown writes it, reads the same as two."""
    assert _levels("- a\n    - b\n    - c\n- d") == [1, 2, 2, 1]
    assert _levels("  - x\n    1) a\n    2) b") == [1, 2, 2]


def test_less_indentation_returns_to_the_nearest_shallower_item():
    assert _levels("- a\n  - b\n    - c\n  - d\n- e") == [1, 2, 3, 2, 1]
    assert _levels("- a\n    - b\n  - c") == [1, 2, 2]


def test_tab_counts_as_two_spaces():
    assert _levels("- a\n\t- b\n  - c") == [1, 2, 2]


def test_an_ordinary_line_ends_the_list():
    assert _levels("- a\n  - b\ntext\n  - c") == [1, 2, 0, 1]
    assert _levels("- a\n\n  - b") == [1, 0, 1]


# --- Renumbering (MELLON-EDIT-SRS-390) ---------------------------------------


def test_renumber_counts_each_run_from_its_first_number():
    lines = ["3. a", "7. b", "  1. c", "  9. d", "1. e"]
    assert textlists.renumber(lines, 0, 4) == ["3. a", "4. b", "  1. c", "  2. d", "5. e"]


def test_renumber_keeps_the_marker_suffix():
    assert textlists.renumber(["1) a", "1) b"], 0, 1) == ["1) a", "2) b"]


def test_renumber_starts_a_new_run_after_a_bullet_at_the_same_level():
    assert textlists.renumber(["1. a", "2. b", "- x", "5. c", "9. d"], 0, 4) == [
        "1. a", "2. b", "- x", "5. c", "6. d"]


def test_renumber_leaves_other_lists_alone():
    lines = ["1. a", "1. b", "", "4. c", "4. d"]
    assert textlists.renumber(lines, 0, 0) == ["1. a", "2. b", "", "4. c", "4. d"]


def test_renumber_from_the_middle_of_a_list_takes_the_whole_list():
    assert textlists.renumber(["1. a", "1. b", "1. c"], 2, 2) == ["1. a", "2. b", "3. c"]


# --- Enter (MELLON-EDIT-SRS-378, -379) ----------------------------------------


def test_enter_at_the_end_of_a_bullet_item_starts_a_bullet_item():
    lines, row, col = textlists.press_enter(["- alpha"], 0, 7)
    assert lines == ["- alpha", "- "] and (row, col) == (1, 2)


def test_enter_keeps_the_items_level():
    lines, row, col = textlists.press_enter(["- a", "  * alpha"], 1, 9)
    assert lines == ["- a", "  * alpha", "  * "] and (row, col) == (2, 4)


def test_enter_in_the_middle_moves_the_rest_to_a_new_item():
    lines, row, col = textlists.press_enter(["- alpha beta"], 0, 8)
    assert lines == ["- alpha", "- beta"] and (row, col) == (1, 2)


def test_enter_after_a_numbered_item_numbers_the_next_and_renumbers_the_rest():
    lines, row, col = textlists.press_enter(["1) a", "2) b"], 0, 4)
    assert lines == ["1) a", "2) ", "3) b"] and (row, col) == (1, 3)


def test_enter_in_an_empty_item_ends_the_list():
    lines, row, col = textlists.press_enter(["- a", "- "], 1, 2)
    assert lines == ["- a", ""] and (row, col) == (1, 0)


def test_enter_in_an_item_of_only_spaces_ends_the_list():
    lines, _, _ = textlists.press_enter(["1. a", "2.    "], 1, 6)
    assert lines == ["1. a", ""]


def test_enter_before_the_item_text_is_an_ordinary_line_break():
    assert textlists.press_enter(["- alpha"], 0, 0) is None
    assert textlists.press_enter(["  - alpha"], 0, 3) is None


def test_enter_outside_a_list_is_an_ordinary_line_break():
    assert textlists.press_enter(["alpha"], 0, 5) is None


# --- Tab and Shift+Tab (MELLON-EDIT-SRS-380, -381, -391) ---------------------


def test_tab_nests_an_item_and_starts_its_numbering_at_1():
    assert textlists.shift(["1. a", "2. b", "3. c"], 1, 1, 1) == ["1. a", "  1. b", "2. c"]


def test_tab_continues_a_run_at_the_new_level():
    assert textlists.shift(["1. a", "  1. b", "2. c"], 2, 2, 1) == ["1. a", "  1. b", "  2. c"]


def test_tab_on_the_first_item_changes_nothing():
    assert textlists.shift(["- a", "- b"], 0, 0, 1) == ["- a", "- b"]


def test_tab_goes_at_most_one_level_below_the_item_above():
    assert textlists.shift(["- a", "  - b"], 1, 1, 1) == ["- a", "  - b"]


def test_tab_stops_at_level_4():
    lines = ["- a", "  - b", "    - c", "      - d", "      - e"]
    assert textlists.shift(lines, 4, 4, 1) == lines


def test_tab_lines_up_with_siblings_indented_four_spaces():
    """The list is written two spaces per level, so the moved item lands at
    the level it shows."""
    out = textlists.shift(["- a", "    - b", "    - c"], 2, 2, 1)
    assert out == ["- a", "  - b", "    - c"]
    assert _levels("\n".join(out)) == [1, 2, 3]


def test_shift_tab_lowers_an_item_and_renumbers():
    assert textlists.shift(["1. a", "  1. b", "2. c"], 1, 1, -1) == ["1. a", "2. b", "3. c"]


def test_shift_tab_at_level_1_changes_nothing():
    assert textlists.shift(["- a"], 0, 0, -1) == ["- a"]


def test_tab_on_a_selection_moves_each_item():
    assert textlists.shift(["- a", "- b", "- c"], 1, 2, 1) == ["- a", "  - b", "  - c"]


def test_tab_outside_a_list_is_not_handled():
    assert textlists.shift(["alpha", "beta"], 0, 1, 1) is None


# --- Bullets and Numbering (MELLON-EDIT-SRS-382 to -388, -391) ---------------


def test_bullets_turns_lines_into_bullet_items():
    assert textlists.toggle(["alpha", "beta"], 0, 1, BULLET) == ["- alpha", "- beta"]


def test_numbering_turns_lines_into_numbered_items():
    assert textlists.toggle(["alpha", "beta"], 0, 1, NUMBERED) == ["1. alpha", "2. beta"]


def test_numbering_continues_the_run_above():
    assert textlists.toggle(["1. a", "2. b", "c"], 2, 2, NUMBERED) == ["1. a", "2. b", "3. c"]


def test_a_plain_line_drops_its_leading_spaces():
    assert textlists.toggle(["   alpha\t"], 0, 0, BULLET) == ["- alpha\t"]


def test_switching_kind_keeps_level_and_item_text():
    lines = ["- a", "  - b", "  - c"]
    assert textlists.toggle(lines, 1, 2, NUMBERED) == ["- a", "  1. b", "  2. c"]
    assert textlists.toggle(["1. a", "  2) b"], 0, 1, BULLET) == ["- a", "  - b"]


def test_mixed_lines_all_become_items_of_the_kind():
    assert textlists.toggle(["- a", "b"], 0, 1, BULLET) == ["- a", "- b"]


def test_bullets_on_bullet_items_turns_them_back_into_lines():
    assert textlists.toggle(["- a", "  * b"], 0, 1, BULLET) == ["a", "b"]


def test_numbering_on_numbered_items_turns_them_back_into_lines():
    assert textlists.toggle(["1. a", "2. b"], 0, 1, NUMBERED) == ["a", "b"]


def test_blank_lines_in_a_selection_stay_blank():
    assert textlists.toggle(["a", "", "b"], 0, 2, BULLET) == ["- a", "", "- b"]


def test_only_blank_lines_become_empty_items():
    assert textlists.toggle([""], 0, 0, BULLET) == ["- "]
    assert textlists.toggle(["", "  "], 0, 1, NUMBERED) == ["1. ", "2. "]


def test_toggle_leaves_lines_outside_the_selection_alone():
    assert textlists.toggle(["x", "a", "y"], 1, 1, BULLET) == ["x", "- a", "y"]
