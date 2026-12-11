"""Lists in descriptions in the Document Editor: the grid shows them as lists,
and the description editors continue, nest and number them
(MELLON-EDIT-SRS-373 to -393).

Runs on Qt's offscreen platform against a copy of the committed `req-test/`
fixture, driving the windows as a user does.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QContextMenuEvent, QFont, QTextCursor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu, QTextEdit  # noqa: E402

from tests.gui_support import SRS, _description  # noqa: E402

REQ_TEST = (Path(__file__).resolve().parents[2] / "req-test").resolve()

pytestmark = pytest.mark.skipif(
    not (REQ_TEST / ".git").exists(),
    reason="req-test fixture not available",
)

@pytest.fixture(autouse=True)
def _app(qapp):
    """Fonts and text layouts need the application."""
    return qapp


OID = "VCU3-SRS-2"
CTRL = Qt.KeyboardModifier.ControlModifier


# --- helpers -----------------------------------------------------------------


def _layout(text: str, width: int = 400):
    """The grid's layout of a description (what its cell paints)."""
    from mellon.gui import delegates

    font = QFont()
    font.setPointSize(10)
    doc = delegates._description_document(text, font, width)
    doc.size()  # lay it out
    return doc


def _blocks(doc):
    b = doc.begin()
    while b.isValid():
        yield b
        b = b.next()


def _text_x(block) -> float:
    """Where the item text starts on the block's first line: past the label
    and its tab for a list item."""
    line = block.layout().lineAt(0)
    tab = block.text().find("\t")
    x, _ = line.cursorToX(tab + 1 if tab >= 0 else 0)
    return x


def _editor(gui_gui, ed, text: str, *, at: tuple[int, int] | None = None) -> QTextEdit:
    """Open the grid's description editor on OID holding `text`, the cursor
    at (line, column) `at`, or at the end."""
    editor = gui_gui.open_cell_editor(ed, OID, "Description")
    assert isinstance(editor, QTextEdit), f"no description editor, focus is {type(editor)}"
    _set(editor, text, at=at)
    return editor


def _set(editor: QTextEdit, text: str, *, at: tuple[int, int] | None = None) -> None:
    editor.setPlainText(text)
    cur = editor.textCursor()
    if at is None:
        cur.movePosition(QTextCursor.MoveOperation.End)
    else:
        lines = text.split("\n")
        cur.setPosition(sum(len(line) + 1 for line in lines[: at[0]]) + at[1])
    editor.setTextCursor(cur)


def _select_lines(editor: QTextEdit, first: int, last: int) -> None:
    lines = editor.toPlainText().split("\n")
    cur = editor.textCursor()
    cur.setPosition(sum(len(line) + 1 for line in lines[:first]))
    cur.setPosition(sum(len(line) + 1 for line in lines[:last]) + len(lines[last]), QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cur)


def _save(gui_gui, editor) -> None:
    QTest.keyClick(editor, Qt.Key.Key_Return, CTRL)
    gui_gui.app.processEvents()


def _opened(gui_gui, repo):
    pe = gui_gui.explorer(repo)
    return gui_gui.open_doc(pe, SRS, editing=True)


# --- The grid shows lists (MELLON-EDIT-SRS-374 to -377) ----------------------


def test_edit_srs_374_item_text_hangs_past_the_label():
    """MELLON-EDIT-SRS-374: each wrapped line of an item's text starts where
    the item text's first line starts, past the item label."""
    long = "word " * 40
    doc = _layout(f"Intro\n- {long}\n12. {long}", width=300)
    blocks = list(_blocks(doc))
    for block in blocks[1:]:
        lay = block.layout()
        assert lay.lineCount() > 1, "precondition: the item wraps"
        label_x = lay.lineAt(0).x()
        text_x = _text_x(block)
        assert text_x > label_x, "the item text isn't past the label"
        for i in range(1, lay.lineCount()):
            assert lay.lineAt(i).x() == pytest.approx(text_x, abs=0.5), f"wrapped line {i} doesn't line up"


def test_edit_srs_375_bullet_label_in_place_of_the_marker():
    """MELLON-EDIT-SRS-375: a bullet item shows a bullet in place of its item marker."""
    shown = _layout("- alpha\n* beta").toPlainText().split("\n")
    assert shown == ["•\talpha", "•\tbeta"]


def test_edit_srs_376_number_shown_as_held():
    """MELLON-EDIT-SRS-376: a numbered item shows its item marker as the description holds it."""
    shown = _layout("3. alpha\n7) beta\n10. gamma").toPlainText().split("\n")
    assert shown == ["3.\talpha", "7)\tbeta", "10.\tgamma"]


def test_edit_srs_377_each_level_indents_further():
    """MELLON-EDIT-SRS-377: an item of list level n+1 is indented further than one of level n."""
    doc = _layout("- a\n  - b\n    - c\n      - d")
    label_x = [b.layout().lineAt(0).x() for b in _blocks(doc)]
    text_x = [_text_x(b) for b in _blocks(doc)]
    assert label_x == sorted(set(label_x)) and len(set(label_x)) == 4
    assert text_x == sorted(set(text_x)) and len(set(text_x)) == 4


def test_ordinary_text_is_laid_out_as_plain_text():
    """A description without a list item is shown exactly as typed."""
    text = "-not a list\n1.5 V\n  indented"
    assert _layout(text).toPlainText() == text


def test_grid_paints_a_description_with_a_list_as_a_list(gui_gui, repo, monkeypatch):
    """MELLON-EDIT-SRS-374: the grid cell paints and measures the list layout."""
    from mellon.gui import text_lists

    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "Steps:\n- one\n- two")
    _save(gui_gui, editor)
    seen = []
    real = text_lists.list_document
    monkeypatch.setattr(text_lists, "list_document", lambda text, *a: seen.append(text) or real(text, *a))
    tv = gui_gui.table(ed)
    tv.viewport().grab()
    assert "Steps:\n- one\n- two" in seen
    # The row is tall enough for the three lines.
    rect = gui_gui.cell_rect(ed, OID, "Description")
    line = tv.fontMetrics().lineSpacing()
    assert rect.height() >= 3 * line


# --- Enter, Tab and Shift+Tab (MELLON-EDIT-SRS-378 to -381, -390 to -392) ----


def test_edit_srs_378_enter_continues_a_bullet_list(gui_gui, repo):
    """MELLON-EDIT-SRS-378: Enter at the end of an item starts an item of the same kind and level."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "")
    QTest.keyClicks(editor, "- alpha")
    QTest.keyClick(editor, Qt.Key.Key_Return)
    QTest.keyClicks(editor, "beta")
    _save(gui_gui, editor)
    assert _description(repo, SRS, OID) == "- alpha\n- beta"


def test_edit_srs_378_enter_moves_the_rest_of_the_item_to_a_new_item(gui_gui, repo):
    """MELLON-EDIT-SRS-378: the text after the cursor moves to the new item."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "  * alpha beta", at=(0, 10))
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert editor.toPlainText() == "  * alpha\n  * beta"


def test_edit_srs_378_enter_keeps_shift_enter_and_ctrl_enter(gui_gui, repo):
    """MELLON-EDIT-SRS-378: only Enter without a modifier continues a list;
    Ctrl+Enter still saves (MELLON-GUI-SRS-165)."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "- alpha")
    _save(gui_gui, editor)
    assert _description(repo, SRS, OID) == "- alpha"


def test_edit_srs_378_enter_before_the_item_text_is_a_line_break(gui_gui, repo):
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "- alpha", at=(0, 0))
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert editor.toPlainText() == "\n- alpha"


def test_edit_srs_379_enter_in_an_empty_item_ends_the_list(gui_gui, repo):
    """MELLON-EDIT-SRS-379: Enter in an item with no item text leaves an empty line."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "")
    QTest.keyClicks(editor, "- alpha")
    QTest.keyClick(editor, Qt.Key.Key_Return)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    QTest.keyClicks(editor, "After.")
    _save(gui_gui, editor)
    assert _description(repo, SRS, OID) == "- alpha\nAfter."


def test_edit_srs_390_enter_renumbers_the_items_below(gui_gui, repo):
    """MELLON-EDIT-SRS-378, -390: the new item takes the next number and the
    items below it move up one."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "1. a\n2. b\n3. c", at=(0, 4))
    QTest.keyClick(editor, Qt.Key.Key_Return)
    QTest.keyClicks(editor, "new")
    _save(gui_gui, editor)
    assert _description(repo, SRS, OID) == "1. a\n2. new\n3. b\n4. c"


def test_edit_srs_380_tab_nests_an_item(gui_gui, repo):
    """MELLON-EDIT-SRS-380, -391: Tab raises the item's list level by 1, and a
    numbered item starting a new run is numbered 1."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "1. a\n2. b\n3. c", at=(1, 4))
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    assert editor.toPlainText() == "1. a\n  1. b\n2. c"
    assert QApplication.focusWidget() is editor, "Tab in a list item left the editor"
    _save(gui_gui, editor)
    assert _description(repo, SRS, OID) == "1. a\n  1. b\n2. c"


def test_edit_srs_380_tab_goes_no_deeper_than_one_below_the_item_above(gui_gui, repo):
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "- a\n  - b", at=(1, 5))
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    assert editor.toPlainText() == "- a\n  - b"


def test_edit_srs_380_tab_stops_at_level_4(gui_gui, repo):
    ed = _opened(gui_gui, repo)
    text = "- a\n  - b\n    - c\n      - d\n      - e"
    editor = _editor(gui_gui, ed, text, at=(4, 9))
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    assert editor.toPlainText() == text


def test_edit_srs_381_shift_tab_lowers_an_item(gui_gui, repo):
    """MELLON-EDIT-SRS-381, -390: Shift+Tab lowers the list level by 1 and renumbers."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "1. a\n  1. b\n2. c", at=(1, 6))
    QTest.keyClick(editor, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert editor.toPlainText() == "1. a\n2. b\n3. c"


def test_edit_srs_380_tab_on_selected_items_moves_each(gui_gui, repo):
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "- a\n- b\n- c")
    _select_lines(editor, 1, 2)
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    assert editor.toPlainText() == "- a\n  - b\n  - c"


def test_tab_outside_a_list_still_leaves_the_editor(gui_gui, repo):
    """Tab on a line that isn't a list item keeps its meaning: it leaves the editor."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "Plain text.")
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    gui_gui.app.processEvents()
    assert QApplication.focusWidget() is not editor
    assert _description(repo, SRS, OID) == "Plain text."


def test_edit_srs_392_undo_takes_back_a_list_key_in_one_step(gui_gui, repo):
    """MELLON-EDIT-SRS-392: one undo restores the text from before an Enter that renumbered."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "1. a\n2. b\n3. c", at=(0, 4))
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert editor.toPlainText() == "1. a\n2. \n3. b\n4. c"
    QTest.keyClick(editor, Qt.Key.Key_Z, CTRL)
    assert editor.toPlainText() == "1. a\n2. b\n3. c"


def test_inspector_continues_and_nests_lists(gui_gui, repo):
    """MELLON-EDIT-SRS-378, -380: the Inspector's description field is a
    description editor too."""
    ed = _opened(gui_gui, repo)
    gui_gui.select(ed, OID)
    field = ed.right_pane.inspector._description
    field.setFocus()
    gui_gui.app.processEvents()
    _set(field, "- alpha")
    QTest.keyClick(field, Qt.Key.Key_Return)
    QTest.keyClicks(field, "beta")
    QTest.keyClick(field, Qt.Key.Key_Tab)
    assert field.toPlainText() == "- alpha\n  - beta"
    gui_gui.select(ed, "VCU3-SRS-1")  # leaving the field saves it
    gui_gui.app.processEvents()
    assert _description(repo, SRS, OID) == "- alpha\n  - beta"


# --- Bullets and Numbering (MELLON-EDIT-SRS-382 to -389, -393) ---------------


def test_edit_srs_389_list_actions_follow_the_description_editor(gui_gui, repo):
    """MELLON-EDIT-SRS-389: Bullets and Numbering are enabled only while a
    description editor has the focus, outside read-only mode."""
    pe = gui_gui.explorer(repo)
    ed = gui_gui.open_doc(pe, SRS)
    bullets = gui_gui.toolbar_button(ed, "Bullets")
    numbering = gui_gui.toolbar_button(ed, "Numbering")
    field = ed.right_pane.inspector._description
    gui_gui.select(ed, OID)
    field.setFocus()
    gui_gui.app.processEvents()
    assert not bullets.isEnabled() and not numbering.isEnabled(), "enabled in read-only mode"
    gui_gui.enable_editing(ed)
    gui_gui.select(ed, OID)
    assert not bullets.isEnabled() and not numbering.isEnabled(), "enabled with the grid focused"
    editor = _editor(gui_gui, ed, "x")
    assert bullets.isEnabled() and numbering.isEnabled(), "disabled in the grid's description editor"
    _save(gui_gui, editor)
    field.setFocus()
    gui_gui.app.processEvents()
    assert bullets.isEnabled() and numbering.isEnabled(), "disabled in the Inspector's description field"


def test_edit_srs_382_bullets_button_turns_lines_into_bullet_items(gui_gui, repo):
    """MELLON-EDIT-SRS-382, -385: the toolbar's Bullets turns the selected
    lines into bullet items at level 1, leading spaces dropped, and the editor
    stays open."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "Intro\nalpha\n   beta")
    _select_lines(editor, 1, 2)
    QTest.mouseClick(gui_gui.toolbar_button(ed, "Bullets"), Qt.MouseButton.LeftButton)
    assert QApplication.focusWidget() is editor, "the button took the focus from the editor"
    assert editor.toPlainText() == "Intro\n- alpha\n- beta"
    _save(gui_gui, editor)
    assert _description(repo, SRS, OID) == "Intro\n- alpha\n- beta"


def test_edit_srs_383_numbering_button_numbers_the_lines(gui_gui, repo):
    """MELLON-EDIT-SRS-383, -390: Numbering turns the lines into numbered items, numbered in order."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "alpha\nbeta\ngamma")
    _select_lines(editor, 0, 2)
    QTest.mouseClick(gui_gui.toolbar_button(ed, "Numbering"), Qt.MouseButton.LeftButton)
    assert editor.toPlainText() == "1. alpha\n2. beta\n3. gamma"


def test_edit_srs_383_numbering_on_the_cursor_line_alone(gui_gui, repo):
    """MELLON-EDIT-SRS-383: with no selection, the line the cursor is on is the one turned."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "alpha\nbeta", at=(1, 2))
    QTest.mouseClick(gui_gui.toolbar_button(ed, "Numbering"), Qt.MouseButton.LeftButton)
    assert editor.toPlainText() == "alpha\n1. beta"


def test_edit_srs_384_switching_kind_keeps_level_and_text(gui_gui, repo):
    """MELLON-EDIT-SRS-384: Numbering on bullet items keeps their level and item text."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "- a\n  - b\n  - c")
    _select_lines(editor, 1, 2)
    QTest.mouseClick(gui_gui.toolbar_button(ed, "Numbering"), Qt.MouseButton.LeftButton)
    assert editor.toPlainText() == "- a\n  1. b\n  2. c"


def test_edit_srs_386_bullets_on_bullet_items_removes_the_markers(gui_gui, repo):
    """MELLON-EDIT-SRS-386: Bullets on lines that are each a bullet item leaves their item text."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "- a\n  * b")
    _select_lines(editor, 0, 1)
    QTest.mouseClick(gui_gui.toolbar_button(ed, "Bullets"), Qt.MouseButton.LeftButton)
    assert editor.toPlainText() == "a\nb"


def test_edit_srs_387_numbering_on_numbered_items_removes_the_markers(gui_gui, repo):
    """MELLON-EDIT-SRS-387: Numbering on lines that are each a numbered item leaves their item text."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "1. a\n2) b")
    _select_lines(editor, 0, 1)
    QTest.mouseClick(gui_gui.toolbar_button(ed, "Numbering"), Qt.MouseButton.LeftButton)
    assert editor.toPlainText() == "a\nb"


def test_edit_srs_388_list_action_on_an_empty_line_starts_an_item(gui_gui, repo):
    """MELLON-EDIT-SRS-388: on an empty line, the action leaves an item with no item text to type into."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "Intro\n")
    QTest.mouseClick(gui_gui.toolbar_button(ed, "Bullets"), Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor, "first")
    assert editor.toPlainText() == "Intro\n- first"


def test_edit_srs_392_undo_takes_back_a_list_action_in_one_step(gui_gui, repo):
    """MELLON-EDIT-SRS-392: one undo restores the text from before Numbering."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "alpha\nbeta")
    _select_lines(editor, 0, 1)
    QTest.mouseClick(gui_gui.toolbar_button(ed, "Numbering"), Qt.MouseButton.LeftButton)
    QTest.keyClick(editor, Qt.Key.Key_Z, CTRL)
    assert editor.toPlainText() == "alpha\nbeta"


def _on_menu(handle) -> list:
    """Call `handle(menu)` on the next popup menu once it is shown, then close
    it; returns a list that holds the menu's action texts once it was shown."""
    seen: list[list[str]] = []

    def poll(tries=200):
        menu = QApplication.activePopupWidget()
        if isinstance(menu, QMenu):
            seen.append([a.text() for a in menu.actions()])
            handle(menu)
            menu.close()
        elif tries:
            QTimer.singleShot(10, lambda: poll(tries - 1))

    QTimer.singleShot(0, poll)
    return seen


def _right_click(editor: QTextEdit) -> None:
    pos = QPoint(5, 5)
    QApplication.sendEvent(
        editor.viewport(),
        QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, editor.viewport().mapToGlobal(pos)),
    )


def test_edit_srs_393_list_actions_in_the_context_menus(gui_gui, repo):
    """MELLON-EDIT-SRS-393: Bullets and Numbering are in each description editor's context menu."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "alpha")
    seen = _on_menu(lambda menu: None)
    _right_click(editor)
    assert seen and "Bullets" in seen[0] and "Numbering" in seen[0], seen
    _save(gui_gui, editor)
    field = ed.right_pane.inspector._description
    seen = _on_menu(lambda menu: None)
    _right_click(field)
    assert seen and "Bullets" in seen[0] and "Numbering" in seen[0], seen


def test_edit_srs_382_context_menu_bullets_acts_on_the_editor(gui_gui, repo):
    """MELLON-EDIT-SRS-382, -393: Bullets from the context menu changes the editor's text."""
    ed = _opened(gui_gui, repo)
    editor = _editor(gui_gui, ed, "alpha")
    seen = _on_menu(lambda menu: [a for a in menu.actions() if a.text() == "Bullets"][0].trigger())
    _right_click(editor)
    assert seen, "no context menu was shown"
    assert editor.toPlainText() == "- alpha"
