"""Bullet and numbered lists in the Document Editor.

Two halves, both on top of `mellon.textlists` (which reads and edits the
plain text):

- `fill_document` lays a description out in a `QTextDocument` with each list
  item hanging past its label, for the grid to measure and paint. Text goes in
  through `insertText`, never as markup (MELLON-GUI-SRS-122).
- `handle_key`, `toggle_list` and `add_list_actions` are the editing glue for
  a description editor (the grid's in-cell editor and the Inspector's field):
  Enter continues a list, Tab and Shift+Tab change an item's level, and the
  Bullets and Numbering actions turn the selected lines into list items.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import (
    QFont,
    QFontMetrics,
    QTextBlockFormat,
    QTextCursor,
    QTextDocument,
    QTextOption,
)
from PySide6.QtWidgets import QMenu, QTextEdit, QWidget

from .. import textlists
from ..textlists import BULLET, NUMBERED, Kind, ListItem

# A bullet item's label per level; the PDF uses the same four.
_BULLETS = ("•", "–", "∗", "·")  # • – ∗ ·

_PROPERTY = "mellonDescriptionEditor"


# --- Showing lists -----------------------------------------------------------


def label(item: ListItem) -> str:
    """What the grid shows in place of the item's marker."""
    if item.kind == BULLET:
        return _BULLETS[item.level - 1]
    return item.marker


# Requirements: MELLON-EDIT-SRS-374, MELLON-EDIT-SRS-375, MELLON-EDIT-SRS-376,
#   MELLON-EDIT-SRS-377
def fill_document(doc: QTextDocument, text: str, font: QFont) -> None:
    """Replace `doc`'s content with `text`, list items laid out as lists.

    Each list item is one block: its label sits at the level's indent and
    its text starts at a tab stop past the label, with each wrapped line
    starting there too (a hanging indent). Other lines are plain blocks.
    """
    doc.clear()
    doc.setDefaultFont(font)
    fm = QFontMetrics(font)
    gap = fm.horizontalAdvance("  ")
    step = fm.horizontalAdvance("00.") + gap  # one level of indent
    cursor = QTextCursor(doc)
    first = True
    for line in textlists.items(text):
        fmt = QTextBlockFormat()
        if isinstance(line, ListItem):
            shown = label(line)
            label_x = (line.level - 1) * step
            text_x = label_x + max(step, fm.horizontalAdvance(shown) + gap)
            fmt.setLeftMargin(text_x)
            fmt.setTextIndent(label_x - text_x)
            # Qt measures a tab stop from the line's start, here the label.
            fmt.setTabPositions([QTextOption.Tab(text_x - label_x, QTextOption.TabType.LeftTab)])
            content = f"{shown}\t{line.text}"
        else:
            content = line
        if first:
            cursor.setBlockFormat(fmt)
            first = False
        else:
            cursor.insertBlock(fmt)
        cursor.insertText(content)


def list_document(text: str, font: QFont, width: int) -> QTextDocument:
    """A `QTextDocument` of `text` laid out by `fill_document` at `width`."""
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    fill_document(doc, text, font)
    doc.setTextWidth(width)
    return doc


# --- Editing lists -----------------------------------------------------------


def mark_description_editor(edit: QTextEdit) -> None:
    """Flag `edit` as a description editor, for the Bullets and Numbering
    actions to find through the focus."""
    edit.setProperty(_PROPERTY, True)


def description_editor(widget: QWidget | None) -> QTextEdit | None:
    """`widget` when it is a writable description editor, else None."""
    if isinstance(widget, QTextEdit) and widget.property(_PROPERTY) and not widget.isReadOnly():
        return widget
    return None


def _row_col(lines: list[str], pos: int) -> tuple[int, int]:
    for row, line in enumerate(lines):
        if pos <= len(line):
            return row, pos
        pos -= len(line) + 1
    return len(lines) - 1, len(lines[-1])


def _pos(lines: list[str], row: int, col: int) -> int:
    return sum(len(line) + 1 for line in lines[:row]) + col


def _selected_rows(edit: QTextEdit, lines: list[str]) -> tuple[int, int]:
    cur = edit.textCursor()
    first, _ = _row_col(lines, cur.selectionStart())
    last, last_col = _row_col(lines, cur.selectionEnd())
    if last > first and last_col == 0:
        last -= 1  # a selection of whole lines ends at the next line's start
    return first, last


# MELLON-EDIT-SRS-392: the whole change is one edit block, so one undo step.
def _replace(edit: QTextEdit, new_lines: list[str], *, select: tuple[int, int] | None = None,
             cursor_at: tuple[int, int] | None = None) -> None:
    """Put `new_lines` in `edit` as one undo step, then select rows
    `select` or place the cursor at (row, column) `cursor_at`."""
    cur = edit.textCursor()
    cur.beginEditBlock()
    cur.select(QTextCursor.SelectionType.Document)
    cur.insertText("\n".join(new_lines))
    cur.endEditBlock()
    if select is not None:
        first, last = select
        cur.setPosition(_pos(new_lines, first, 0))
        cur.setPosition(_pos(new_lines, last, len(new_lines[last])), QTextCursor.MoveMode.KeepAnchor)
    elif cursor_at is not None:
        cur.setPosition(_pos(new_lines, *cursor_at))
    edit.setTextCursor(cur)
    edit.ensureCursorVisible()


# Requirements: MELLON-EDIT-SRS-378, MELLON-EDIT-SRS-379, MELLON-EDIT-SRS-380,
#   MELLON-EDIT-SRS-381, MELLON-EDIT-SRS-392
def handle_key(edit: QTextEdit, event: QEvent) -> bool:
    """Handle a list key pressed in description editor `edit`.

    Returns True when the key was handled here; the caller then stops the
    event. Enter without modifiers in a list item continues or ends the
    list; Tab and Shift+Tab with the cursor or selection on a list item
    change the item's level. Each other key, and these keys outside a list,
    keep their usual meaning.
    """
    if event.type() != QEvent.Type.KeyPress or description_editor(edit) is None:
        return False
    key = event.key()
    mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    lines = edit.toPlainText().split("\n")
    if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and mods == Qt.KeyboardModifier.NoModifier:
        cur = edit.textCursor()
        if cur.hasSelection():
            return False
        row, col = _row_col(lines, cur.position())
        result = textlists.press_enter(lines, row, col)
        if result is None:
            return False
        new_lines, new_row, new_col = result
        _replace(edit, new_lines, cursor_at=(new_row, new_col))
        return True
    if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and not mods & (
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
    ):
        delta = -1 if key == Qt.Key.Key_Backtab or mods & Qt.KeyboardModifier.ShiftModifier else 1
        cur = edit.textCursor()
        first, last = _selected_rows(edit, lines)
        new_lines = textlists.shift(lines, first, last, delta)
        if new_lines is None:
            return False
        if cur.hasSelection():
            _replace(edit, new_lines, select=(first, last))
        else:
            # Keep the cursor at the same place in the item's text.
            row, col = _row_col(lines, cur.position())
            moved = len(new_lines[row]) - len(lines[row])
            _replace(edit, new_lines, cursor_at=(row, max(col + moved, 0)))
        return True
    return False


# Requirements: MELLON-EDIT-SRS-382, MELLON-EDIT-SRS-383, MELLON-EDIT-SRS-388,
#   MELLON-EDIT-SRS-392
def toggle_list(edit: QTextEdit, kind: Kind) -> bool:
    """Bullets (`kind` BULLET) or Numbering (NUMBERED) on the lines that
    `edit`'s selection or cursor touches. Returns False when `edit` isn't a
    writable description editor."""
    if description_editor(edit) is None:
        return False
    lines = edit.toPlainText().split("\n")
    first, last = _selected_rows(edit, lines)
    new_lines = textlists.toggle(lines, first, last, kind)
    if first == last and not edit.textCursor().hasSelection():
        _replace(edit, new_lines, cursor_at=(first, len(new_lines[first])))
    else:
        _replace(edit, new_lines, select=(first, last))
    return True


# Requirements: MELLON-EDIT-SRS-393
def add_list_actions(menu: QMenu, edit: QTextEdit) -> None:
    """Add Bullets and Numbering to `edit`'s context menu."""
    menu.addSeparator()
    writable = description_editor(edit) is not None
    for text, kind in (("Bullets", BULLET), ("Numbering", NUMBERED)):
        act = menu.addAction(text)
        act.setEnabled(writable)
        act.triggered.connect(lambda _checked=False, k=kind: toggle_list(edit, k))
