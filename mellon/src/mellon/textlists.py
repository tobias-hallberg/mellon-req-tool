"""Bullet and numbered lists in a description.

A description stays plain text. A line is a list item when, after its
indentation, it starts with an item marker and a space:

    - text      bullet item (also `* text`)
    1. text     numbered item (also `1) text`; 1 to 9 digits)

Indentation nests items: an item takes the level of the nearest item above
it in the same list with no more leading spaces (a tab counts as two), or one
level more when that item has fewer, up to `MAX_LEVEL`; an item with no such
item above is at level 1. Consecutive list items form one list; a blank or
ordinary line ends it. Mellon writes two spaces per level.

This module has no Qt: `items` reads a description for the grid and the PDF,
and the functions below it are the text edits behind the Document Editor's
list keys and actions, each taking and returning the description's lines.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Literal

Kind = Literal["bullet", "numbered"]

BULLET: Kind = "bullet"
NUMBERED: Kind = "numbered"
MAX_LEVEL = 4
INDENT = "  "  # one level, as Mellon writes it

# The item marker and the list level are docs/definitions.md's.
_ITEM_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<marker>[-*]|(?P<number>\d{1,9})(?P<suffix>[.)])) (?P<text>.*)$")


@dataclass(frozen=True)
class ListItem:
    """One list item of a description, as one line holds it."""

    kind: Kind
    level: int  # 1 .. MAX_LEVEL; parse_line leaves it 0, items() sets it
    marker: str  # as typed: "-", "*", "3." or "3)"
    text: str  # after the marker and its space
    indent: str  # leading whitespace as typed

    @property
    def number(self) -> int | None:
        return int(self.marker[:-1]) if self.kind == NUMBERED else None


def width(indent: str) -> int:
    """Leading spaces, a tab counting as two."""
    return sum(2 if ch == "\t" else 1 for ch in indent)


def parse_line(line: str) -> ListItem | None:
    """The list item `line` holds, or None. Its level needs the lines above
    it, so it is left 0: `items` sets it."""
    m = _ITEM_RE.match(line)
    if m is None:
        return None
    kind = NUMBERED if m.group("number") is not None else BULLET
    return ListItem(kind, 0, m.group("marker"), m.group("text"), m.group("indent"))


def items(description: str) -> list[ListItem | str]:
    """Each line of `description`: a `ListItem` with its level, or the line
    itself as a str."""
    out: list[ListItem | str] = []
    # The items above that a later item can take its level from: each has
    # more leading spaces than the one before it (outermost first).
    chain: list[tuple[int, int]] = []  # (width, level)
    for line in description.split("\n"):
        item = parse_line(line)
        if item is None:
            out.append(line)
            chain.clear()
            continue
        w = width(item.indent)
        while chain and chain[-1][0] > w:
            chain.pop()
        if not chain:
            level = 1
        elif chain[-1][0] == w:
            level = chain.pop()[1]
        else:
            level = min(chain[-1][1] + 1, MAX_LEVEL)
        chain.append((w, level))
        out.append(replace(item, level=level))
    return out


def has_list(description: str) -> bool:
    """True when at least one line of `description` is a list item."""
    return any(_ITEM_RE.match(line) for line in description.split("\n"))


# --- Edits -------------------------------------------------------------------
# Each edit takes the description's lines and returns new lines; callers
# replace the text and place the cursor. They never touch a line outside the
# list they change.


def _write(indent: str, marker: str, text: str) -> str:
    return f"{indent}{marker} {text}"


def _levels(lines: list[str]) -> list[int]:
    """The clamped level of each line, 0 for a line that isn't a list item."""
    return [it.level if isinstance(it, ListItem) else 0 for it in items("\n".join(lines))]


def _canonical(lines: list[str], first: int, last: int) -> list[str]:
    """Lines `first`..`last` with each list item indented two spaces per level."""
    out = list(lines)
    levels = _levels(lines)
    for i in range(first, last + 1):
        item = parse_line(lines[i])
        if item is not None:
            out[i] = _write(INDENT * (levels[i] - 1), item.marker, item.text)
    return out


def list_span(lines: list[str], first: int, last: int) -> tuple[int, int]:
    """The lines of the lists that lines `first`..`last` touch, widened to
    each list's first and last item (inclusive)."""
    is_item = [parse_line(line) is not None for line in lines]
    while first > 0 and is_item[first - 1] and is_item[first]:
        first -= 1
    while last < len(lines) - 1 and is_item[last + 1] and is_item[last]:
        last += 1
    return first, last


# Requirements: MELLON-EDIT-SRS-390
def renumber(lines: list[str], first: int, last: int) -> list[str]:
    """Renumber the numbered items of the lists that lines `first`..`last`
    touch: at each level, consecutively from the first item's number.

    A bullet item or a line that isn't an item ends a numbered list at its
    level; a sub-list starts again from its own first item's number.
    """
    out = list(lines)
    if not lines:
        return out
    first, last = list_span(lines, first, min(last, len(lines) - 1))
    levels = _levels(lines)
    nxt: dict[int, int | None] = {}
    for i in range(first, last + 1):
        item = parse_line(lines[i])
        if item is None:
            nxt.clear()
            continue
        level = levels[i]
        for deeper in [lv for lv in nxt if lv > level]:
            del nxt[deeper]
        if item.kind != NUMBERED:
            nxt[level] = None
            continue
        number = nxt.get(level)
        if number is None:
            number = item.number or 0
        else:
            out[i] = _write(item.indent, f"{number}{item.marker[-1]}", item.text)
        nxt[level] = number + 1
    return out


# Requirements: MELLON-EDIT-SRS-382, MELLON-EDIT-SRS-383, MELLON-EDIT-SRS-384,
#   MELLON-EDIT-SRS-385, MELLON-EDIT-SRS-386, MELLON-EDIT-SRS-387, MELLON-EDIT-SRS-388,
#   MELLON-EDIT-SRS-391
def toggle(lines: list[str], first: int, last: int, kind: Kind) -> list[str]:
    """Bullets / Numbering: make lines `first`..`last` items of `kind`, or
    plain lines when each of them already is one.

    Blank lines in a selection stay blank, unless each selected line is blank:
    then each becomes an empty item, ready for typing.
    """
    out = list(lines)
    span = range(first, last + 1)
    targets = [i for i in span if lines[i].strip()] or list(span)
    parsed = {i: parse_line(lines[i]) for i in targets}
    if all(it is not None and it.kind == kind for it in parsed.values()):
        for i, it in parsed.items():
            assert it is not None
            out[i] = it.text
        return renumber(out, first, last)
    marker = "-" if kind == BULLET else "1."
    for i, it in parsed.items():
        if it is None:
            out[i] = _write("", marker, lines[i].lstrip(" \t"))
        else:
            out[i] = _write(it.indent, marker if kind == BULLET or it.kind != NUMBERED else it.marker, it.text)
    return renumber(out, first, last)


# Requirements: MELLON-EDIT-SRS-380, MELLON-EDIT-SRS-381, MELLON-EDIT-SRS-391
def shift(lines: list[str], first: int, last: int, delta: int) -> list[str] | None:
    """Tab / Shift+Tab: move each list item of lines `first`..`last` one
    level deeper (`delta` 1) or shallower (-1).

    An item stays where it is at level 1 or `MAX_LEVEL`, or when a deeper
    level would put it more than one level below the item before it.
    Returns None when no line of the range is a list item.
    """
    if not any(parse_line(lines[i]) for i in range(first, last + 1)):
        return None
    # Write each item of the lists touched with Mellon's two spaces per
    # level first, so the item moved lines up with its new siblings.
    out = _canonical(lines, *list_span(lines, first, last))
    for i in range(first, last + 1):
        item = parse_line(out[i])
        if item is None:
            continue
        level = _levels(out)[i]
        prev = _levels(out)[i - 1] if i > 0 else 0
        new = level + delta
        if new < 1 or new > MAX_LEVEL or new > prev + 1:
            continue
        # A numbered item starts its new level at 1; renumbering then
        # continues the count of an earlier item at that level, if any.
        marker = item.marker if item.kind == BULLET else f"1{item.marker[-1]}"
        out[i] = _write(INDENT * (new - 1), marker, item.text)
    return renumber(out, first, last)


# Requirements: MELLON-EDIT-SRS-378, MELLON-EDIT-SRS-379
def press_enter(lines: list[str], row: int, col: int) -> tuple[list[str], int, int] | None:
    """Enter at column `col` of line `row`.

    In a list item with text, the line splits there and the new line starts a
    list item of the same kind and level (the next number for a numbered
    item). In an empty list item, the marker goes and the line is left blank,
    ending the list. Returns the new lines and the cursor's new row and
    column, or None for an ordinary line break (not in an item, or the cursor
    before the item's text).
    """
    item = parse_line(lines[row])
    if item is None:
        return None
    start = len(lines[row]) - len(item.text)
    if col < start:
        return None
    out = list(lines)
    if not item.text.strip():
        out[row] = ""
        return renumber(out, row, row), row, 0
    marker = item.marker
    if item.number is not None:
        marker = f"{item.number + 1}{item.marker[-1]}"
    head, tail = lines[row][:col], lines[row][col:]
    new_line = _write(item.indent, marker, tail.lstrip(" "))
    out[row:row + 1] = [head.rstrip(" ") if tail.strip() else head, new_line]
    out = renumber(out, row, row + 1)
    return out, row + 1, len(out[row + 1]) - len(tail.lstrip(" "))
