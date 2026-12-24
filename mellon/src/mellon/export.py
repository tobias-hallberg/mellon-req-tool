"""PDF export.

``pdf`` turns a ``Document`` into the bytes of a PDF: ``build_content``
collects what the PDF shows as plain data, and ``typeset`` hands that data to
the Typst template in ``mellon/templates/document/``. Typst runs inside this
process (the ``typst`` package), so an export starts no program apart from
draw.io, for the figures, and needs no network.

The data reaches the template as JSON and is placed as strings. Text from a
document is therefore never read as markup or code, and nothing here escapes
anything.
"""

from __future__ import annotations

import functools
import json
import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.resources import files as _resource_files
from pathlib import Path, PurePosixPath
from typing import Any

from . import drawio
from .schema import (
    Document,
    OutlineNode,
    RequirementObject,
    Table,
    attribute_display_name,
)

# Requirements: MELLON-PDF-SRS-125
_DEFAULT_ATTRS: tuple[str, ...] = (
    "type",
    "status",
    "priority",
    "verification-method",
)

# An object is kept on one page while it is estimated to take at most this many
# lines. A longer one may break: kept whole, it could run off the page.
_WHOLE_LINES = 24
_CHARS_PER_LINE = 85

# A longer word than this may not fit on a line, so it may break.
_LONGEST_WORD = 60

# A text attribute at most this long prints on the line the other attributes
# share; a longer one gets a paragraph of its own.
_SHORT_VALUE = 60


def _one_line(s: str) -> str:
    """Collapse all whitespace runs (newlines included) to single spaces.

    For text that is set as one line of text: headings, captions, cover
    metadata.
    """
    return " ".join(s.split())


# Requirements: MELLON-PDF-SRS-137, MELLON-PDF-SRS-139
def _breakable(s: str, longest: int) -> list[Any]:
    """``s`` with a ``None`` wherever a word longer than ``longest`` may break.

    A word wider than its line would otherwise run off the page, or into the
    next table cell. The template breaks there without printing a hyphen.
    """
    out: list[Any] = []
    at = 0
    for m in re.finditer(rf"\S{{{longest + 1},}}", s):
        # After a separator first; inside what is still too long between them.
        for piece in re.finditer(r"[^_/\\.,;:=]*[_/\\.,;:=]*", m.group()):
            for i in range(piece.start(), piece.end(), longest):
                if i:
                    out += [s[at:m.start() + i], None]
                    at = m.start() + i
    out.append(s[at:])
    return out


def _lines(s: str) -> int:
    """About how many printed lines ``s`` takes across the page."""
    return sum(1 + len(line) // _CHARS_PER_LINE for line in s.split("\n"))


# Requirements: MELLON-PDF-SRS-141, MELLON-PDF-SRS-145, MELLON-PDF-SRS-146, MELLON-PDF-SRS-147
def _table_content(table: Table) -> dict[str, Any]:
    """Template input for a table: column alignments, and cells in reading order.

    ``head`` holds the cells of the leading header rows (those before the
    first body row), which repeat at the top of each page the table continues
    onto. It is empty when no body row follows them, or when a merged cell
    reaches from them into the rows below; those rows then come first in
    ``body``. Spans are clamped to the table, so that a table built in memory
    can't stop an export (the loader and the editor refuse such a table).
    """
    ncols = len(table.columns)
    nrows = len(table.rows)
    # The capitals that fit in a column's equal share of the page, 467 pt wide
    # with 13 pt of each column as padding.
    longest = max(int((467 / max(ncols, 1) - 13) / 6), 4)
    lead = next((i for i, row in enumerate(table.rows) if not row.header), nrows)
    repeats = 0 < lead < nrows
    cells: list[list[dict[str, Any]]] = []
    covered = [0] * ncols  # rows each column is still covered by a cell above
    for r, row in enumerate(table.rows):
        out: list[dict[str, Any]] = []
        texts = iter(row.cells)
        c = 0
        while c < ncols:
            if covered[c]:
                covered[c] -= 1
                c += 1
                continue
            cell = next(texts, None)
            free = 1
            while c + free < ncols and not covered[c + free]:
                free += 1
            width = min(max(cell.colspan, 1), free) if cell else 1
            height = min(max(cell.rowspan, 1), nrows - r) if cell else 1
            if r < lead < r + height:
                repeats = False
            out.append({
                "text": _breakable(cell.text if cell else "", longest * width),
                "colspan": width,
                "rowspan": height,
                "header": row.header,
            })
            for k in range(c, c + width):
                covered[k] = height - 1
            c += width
        cells.append(out)
    head = cells[:lead] if repeats else []
    body = cells[lead:] if repeats else cells
    return {
        "columns": [
            c.align if c.align in ("left", "center", "right") else "left"
            for c in table.columns
        ],
        "head": [cell for row in head for cell in row],
        "body": [cell for row in body for cell in row],
    }


def _table_lines(table: Table) -> int:
    """About how many printed lines ``table`` takes, padding included."""
    width = max(_CHARS_PER_LINE // max(len(table.columns), 1), 1)
    return sum(
        1.6 + max(
            (
                sum(len(line) // (width * max(c.colspan, 1)) for line in c.text.split("\n"))
                + c.text.count("\n")
                for c in row.cells
            ),
            default=0,
        )
        for row in table.rows
    ).__ceil__()


# Requirements: MELLON-PDF-SRS-109
def _flatten_outline(
    nodes: tuple[OutlineNode, ...], depth: int = 1
) -> list[tuple[int, str]]:
    """Pre-order flatten the outline tree to ``(depth, ref_id)`` pairs."""
    out: list[tuple[int, str]] = []
    for node in nodes:
        out.append((depth, node.ref_id))
        out.extend(_flatten_outline(node.children, depth + 1))
    return out


def outline_ids(doc: Document) -> list[str]:
    """The ids of the objects in the outline, in outline order."""
    return [ref_id for _, ref_id in _flatten_outline(doc.outline)]


# Requirements: MELLON-PDF-SRS-75
def _figure_note(obj: RequirementObject) -> str:
    """Placeholder line printed where an attached figure couldn't be rendered.

    A visible marker beats silently dropping the figure. Empty when the
    object has no figure.
    """
    if not obj.figure_path:
        return ""
    name = PurePosixPath(obj.figure_path).name
    return f"[Figure {name} not rendered in PDF export]"


# Requirements: MELLON-PDF-SRS-58
def unrendered_figures(
    doc: Document, figures: Mapping[str, str] | None = None
) -> list[str]:
    """Ids of exported objects whose attached figure the PDF leaves out.

    ``figures`` is the obj_id → rendered-file map handed to
    ``build_content``; ``None`` means nothing was rendered. Outline order,
    without duplicates; objects outside the outline aren't exported, so
    they're not listed. Empty means nothing is missing — the GUI/MCP export
    can warn when it isn't.
    """
    rendered = figures or {}
    ids = [
        ref_id
        for _, ref_id in _flatten_outline(doc.outline)
        if (obj := doc.objects.get(ref_id)) is not None
        and _figure_note(obj)
        and ref_id not in rendered
    ]
    return list(dict.fromkeys(ids))


def _is_heading(obj: RequirementObject) -> bool:
    return obj.attrs.get("type") == "Heading"


class _Ids:
    """Finds the object IDs that a text names, and which of them this PDF shows."""

    def __init__(self, doc: Document) -> None:
        self.shown = {
            ref_id for _, ref_id in _flatten_outline(doc.outline)
            if ref_id in doc.objects
        }
        targets = {link.target_doc for links in doc.links.values() for link in links}
        docs = sorted({doc.id, *doc.parents, *targets}, key=len, reverse=True)
        names = "|".join(map(re.escape, docs))
        self._pattern = re.compile(rf"(?<![\w-])(?:{names})-\d+(?![\w-])")

    def ref(self, obj_id: str) -> dict[str, Any]:
        return {"ref": obj_id, "here": obj_id in self.shown}

    # Requirements: MELLON-PDF-SRS-105
    def run(self, text: str) -> list[Any]:
        """``text`` as strings with a ``{"ref", "here"}`` part for each object ID.

        The template keeps an ID on one line, so that a search finds it, and
        links it to the object when the PDF shows the object.
        """
        out: list[Any] = []
        at = 0
        for m in self._pattern.finditer(text):
            if m.start() > at:
                out += _breakable(text[at:m.start()], _LONGEST_WORD)
            out.append(self.ref(m.group()))
            at = m.end()
        if at < len(text):
            out += _breakable(text[at:], _LONGEST_WORD)
        return out


# Requirements: MELLON-PDF-SRS-109, MELLON-PDF-SRS-114, MELLON-PDF-SRS-115, MELLON-PDF-SRS-116,
#   MELLON-PDF-SRS-122, MELLON-PDF-SRS-123, MELLON-PDF-SRS-124, MELLON-PDF-SRS-143
def _build_items(
    doc: Document,
    attrs: tuple[str, ...],
    figures: Mapping[str, str],
    ids: _Ids,
) -> list[dict[str, Any]]:
    """The objects in outline order, as the template takes them.

    A heading's ``level`` is one more than the number of headings it is under,
    so its number extends the number of the heading above it. ``indent`` counts
    the objects other than headings that an object is under.
    """
    schema = {a.name: a for a in doc.attributes}
    items: list[dict[str, Any]] = []
    tables = 0
    # Ancestors as (level, indent) for the children of each outline depth.
    under: list[tuple[int, int]] = [(1, 0)]
    for depth, ref_id in _flatten_outline(doc.outline):
        del under[depth:]
        level, indent = under[-1]
        obj = doc.objects.get(ref_id)
        if obj is None:
            under.append((level, indent))
            continue
        figure = figures.get(ref_id) if obj.figure_path else None
        item: dict[str, Any] = {
            "id": ref_id,
            "figure": figure,
            "note": "" if figure else _figure_note(obj),
        }
        items.append(item)
        if _is_heading(obj):
            item |= {
                "kind": "heading",
                "level": level,
                "title": _breakable(_one_line(obj.description), 40),
            }
            under.append((level + 1, indent))
            continue
        under.append((level, indent + 1))
        short: list[tuple[str, str]] = []
        long: list[tuple[str, list[Any]]] = []
        lines = _lines(obj.description)
        for name in attrs:
            value = obj.attrs.get(name, "").strip()
            if not value:
                continue
            known = schema.get(name)
            label = attribute_display_name(name, known)
            if len(value) <= _SHORT_VALUE and "\n" not in value:
                short.append((label, value))
            else:
                long.append((label, ids.run(value)))
                lines += _lines(value)
        table = None
        text = obj.description
        if obj.table is not None and obj.table.columns:
            tables += 1
            table = _table_content(obj.table) | {"number": tables}
            lines += _table_lines(obj.table)
            text = _one_line(text)
        elif figure:
            text = _one_line(text)
        item |= {
            "kind": "object",
            "indent": min(indent, 6),
            "text": ids.run(text),
            "short": short,
            "long": long,
            "table": table,
            "whole": lines <= (_WHOLE_LINES if not figure else 6),
        }
    return items


@dataclass(frozen=True)
class ExportStatus:
    """What state a document is in when it is exported, as its PDF states it.

    `DocumentService.export_status` works it out. ``None`` in a field that
    can be ``None`` means that Mellon couldn't check it, never that all is
    well.
    """

    issue: str = ""  # the current issue; "" when there is none
    issue_date: str = ""
    changed_since_issue: bool | None = False
    commit: str = ""  # the latest commit; "" in a repository without one
    uncommitted: bool | None = False
    uncommitted_parents: tuple[str, ...] | None = ()
    # The outgoing links that aren't OK: (source id, target doc, target id) →
    # "suspect", "broken" or "unknown".
    link_states: Mapping[tuple[str, str, str], str] = field(default_factory=dict)
    validation_errors: int = 0

    def link_counts(self) -> dict[str, int]:
        """How many outgoing links are suspect, broken and unknown."""
        states = list(self.link_states.values())
        return {s: states.count(s) for s in ("suspect", "broken", "unknown")}


def _count(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


# Requirements: MELLON-PDF-SRS-89, MELLON-PDF-SRS-90, MELLON-PDF-SRS-91, MELLON-PDF-SRS-92,
#   MELLON-PDF-SRS-94, MELLON-PDF-SRS-95, MELLON-PDF-SRS-96
def cover_notes(
    status: ExportStatus | None, *, undrawn: int = 0, cut: int = 0
) -> list[str]:
    """What the cover page says a reader must know before relying on the PDF.

    ``undrawn`` figures are left out, and ``cut`` ones show one of several
    pages. Empty for a document with nothing to say.
    """
    notes: list[str] = []
    if status is not None:
        unchecked: list[str] = []
        if status.changed_since_issue:
            notes.append(f"The document has changed since issue {status.issue}.")
        elif status.changed_since_issue is None:
            unchecked.append("whether the document has changed since its issue")
        if status.uncommitted:
            notes.append("This PDF includes uncommitted changes.")
        elif status.uncommitted is None:
            unchecked.append("whether the document has uncommitted changes")
        if status.uncommitted_parents:
            notes.append(
                "The Traceability section includes uncommitted changes in "
                + ", ".join(status.uncommitted_parents) + "."
            )
        elif status.uncommitted_parents is None:
            unchecked.append("whether a parent document has uncommitted changes")
        if unchecked:
            notes.append("Mellon couldn't check " + ", or ".join(unchecked) + ".")
        if status.link_states:
            counts = status.link_counts()
            notes.append(
                "Outgoing links to review: "
                + ", ".join(f"{n} {state}" for state, n in counts.items()) + "."
            )
        if status.validation_errors:
            notes.append(f"The document has {_count(status.validation_errors, 'validation error')}.")
    missing = []
    if undrawn:
        missing.append(_count(undrawn, "figure isn't drawn", "figures aren't drawn"))
    if cut:
        missing.append(_count(cut, "figure shows", "figures show") + " only one of several pages")
    if missing:
        notes.append("This PDF is incomplete: " + ", and ".join(missing) + ".")
    return notes


# Requirements: MELLON-PDF-SRS-102, MELLON-PDF-SRS-103
def _page_notes(status: ExportStatus | None) -> str:
    """What each page header says about the state, as pages are passed on
    without the cover."""
    if status is None:
        return ""
    return "  ·  ".join(filter(None, [
        f"Changed since issue {status.issue}" if status.changed_since_issue else "",
        "Includes uncommitted changes" if status.uncommitted else "",
    ]))


# Requirements: MELLON-PDF-SRS-163, MELLON-PDF-SRS-164, MELLON-PDF-SRS-167, MELLON-PDF-SRS-170,
#   MELLON-PDF-SRS-169, MELLON-PDF-SRS-172
def _build_trace(
    doc: Document,
    parents: Mapping[str, Document],
    ids: _Ids,
    link_states: Mapping[tuple[str, str, str], str],
) -> dict[str, Any]:
    """Template inputs for the Traceability section.

    ``rows`` has one ``{"id", "targets"}`` per non-heading object in outline
    order, ``targets`` being the ids its links point at in declared parent
    documents, each with its link state when that isn't OK. ``uncovered`` has one entry per declared parent: the ids of
    its non-heading objects that no object of ``doc`` links to (as
    ``coverage_report`` counts them), or ``missing`` when the parent isn't
    in ``parents``. ``summary`` is a few plain-text lines of counts.
    """
    rows: list[dict[str, Any]] = []
    n_objects = n_traced = 0
    for _, ref_id in _flatten_outline(doc.outline):
        obj = doc.objects.get(ref_id)
        if obj is None or _is_heading(obj):
            continue
        targets = [
            {
                **(
                    ids.ref(link.target_id) if link.target_doc == doc.id
                    else {"ref": link.target_id, "here": False}
                ),
                "state": link_states.get((ref_id, link.target_doc, link.target_id), ""),
            }
            for link in doc.links.get(ref_id, ())
            if link.target_doc in doc.parents
        ]
        n_objects += 1
        n_traced += bool(targets)
        rows.append({"id": ids.ref(ref_id), "targets": targets})
    # Coverage counts every link into a parent, outlined source or not.
    linked = {
        (link.target_doc, link.target_id)
        for link_list in doc.links.values()
        for link in link_list
    }

    uncovered: list[dict[str, Any]] = []
    summary = [f"{n_traced} of {n_objects} objects link to a parent document."]
    for pid in doc.parents:
        parent = parents.get(pid)
        if parent is None:
            uncovered.append(
                {"id": pid, "name": _breakable(pid, 30), "missing": True, "ids": []}
            )
            continue
        candidates = [
            obj
            for ref_id in dict.fromkeys(
                ref_id for _, ref_id in _flatten_outline(parent.outline)
            )
            if (obj := parent.objects.get(ref_id)) is not None
            and not _is_heading(obj)
        ]
        missing = [obj for obj in candidates if (pid, obj.id) not in linked]
        uncovered.append({
            "id": pid,
            "name": _breakable(pid, 30),
            "missing": False,
            "ids": [obj.id for obj in missing],
        })
        summary.append(
            f"{pid}: {len(candidates) - len(missing)} of {len(candidates)} "
            "objects have a link from this document."
        )
    longest = max(
        (len(i) for row in rows for i in (row["id"]["ref"], *(t["ref"] for t in row["targets"]))),
        default=0,
    )
    return {
        "parents": [_breakable(pid, 30) for pid in doc.parents],
        "rows": rows,
        "uncovered": uncovered,
        "summary": summary,
        # Two columns of rows when the IDs are short enough for it.
        "wide": longest > 24,
    }


_TEMPLATE_DIR = "templates/document"
_TEMPLATE_FILE = "document.typ"


# Requirements: MELLON-PDF-SRS-80, MELLON-PDF-SRS-81, MELLON-PDF-SRS-82, MELLON-PDF-SRS-83,
#   MELLON-PDF-SRS-85, MELLON-PDF-SRS-86, MELLON-PDF-SRS-88, MELLON-PDF-SRS-93,
#   MELLON-PDF-SRS-101, MELLON-PDF-SRS-106, MELLON-PDF-SRS-161, MELLON-PDF-SRS-162
def build_content(
    doc: Document,
    *,
    attrs: tuple[str, ...] = _DEFAULT_ATTRS,
    rev: str | None = None,
    figures: Mapping[str, str] | None = None,
    parents: Mapping[str, Document] | None = None,
    status: ExportStatus | None = None,
    cut: int = 0,
) -> dict[str, Any]:
    """Everything the PDF of ``doc`` shows, as JSON-serializable data.

    ``attrs`` selects which attributes appear under each object that isn't a
    heading. Defaults to a small DOORS-style subset.

    ``rev`` is a revision label for the cover page and the page headers,
    beside the issue. ``None`` (the default) shows none.

    ``status`` (`DocumentService.export_status`) adds the issue, the commit
    and what a reader must know about the document's state. ``None`` says
    nothing about them. ``cut`` counts the figures that show only one of
    several pages.

    ``figures`` maps obj_id → the file name of its rendered figure, which
    ``typeset`` gets as an asset. Those print as numbered figures; any other
    attached figure prints a placeholder. The caption is the object's
    description, except on headings and tables, whose description already
    prints as the heading or the table caption.

    ``parents`` (parent doc id → its ``Document``) ends the document with a
    Traceability section when ``doc`` declares parents: a link table, one
    row per non-heading object with the parent objects it links to, then per
    parent the objects nothing links to. A declared parent missing from
    ``parents`` is named as not loaded. ``None`` leaves the section out.
    """
    from . import __version__

    ids = _Ids(doc)
    title = _one_line(doc.metadata.title)
    revision = _one_line(rev or "")
    author = _one_line(doc.metadata.author)
    date = _one_line(doc.metadata.date)
    fields = [
        *([
            ("Issue", status.issue or "No issue"),
            ("Issue date", status.issue_date),
        ] if status else []),
        ("Revision", revision),
        ("Date", date),
        ("Author", author),
        ("Parent documents" if len(doc.parents) > 1 else "Parent document",
         ", ".join(doc.parents)),
        *([("Commit", status.commit or "No commit")] if status else []),
    ]
    issue = "" if status is None else f"Issue {status.issue}" if status.issue else "No issue"
    issued = "  ·  ".join(
        filter(None, [issue, f"Rev. {revision}" if revision else "", date])
    )
    figures = figures or {}
    return {
        "mellon": __version__,
        "id": doc.id,
        "title": title,
        # The same title, with places to break a word too long for its line.
        "cover-title": _breakable(title, 20),
        "header-title": _breakable(title, 40),
        "author": author,
        "fields": [(name, _breakable(value, 12)) for name, value in fields if value],
        "notes": [
            _breakable(note, 40)
            for note in cover_notes(
                status, undrawn=len(unrendered_figures(doc, figures)), cut=cut
            )
        ],
        "issued": {"text": _breakable(issued, 30), "wide": len(issued) > 50},
        "page-notes": _breakable(_page_notes(status), 30),
        "items": _build_items(doc, attrs, figures, ids),
        "trace": (
            _build_trace(doc, parents, ids, status.link_states if status else {})
            if parents is not None and doc.parents
            else None
        ),
    }


class ExportError(RuntimeError):
    """Raised when the PDF can't be made."""


@functools.cache
def _fonts() -> Any:
    """The fonts an export may use: Mellon's own, then the computer's.

    The template names only the bundled font, so a PDF looks the same wherever
    it is made. The others are used for characters the bundled font lacks.
    Reading the computer's fonts takes a moment, so it's done once.
    """
    import typst

    return typst.Fonts(font_paths=[str(_template_dir() / "fonts")])


def _template_dir() -> Path:
    return Path(str(_resource_files("mellon") / _TEMPLATE_DIR))


# Requirements: MELLON-PDF-SRS-65, MELLON-PDF-SRS-69, MELLON-PDF-SRS-177, MELLON-PDF-SRS-178
def typeset(content: Mapping[str, Any], assets: Mapping[str, Path] | None = None) -> bytes:
    """Typeset ``build_content``'s result to PDF bytes.

    ``assets`` maps a figure's file name in ``content`` to the file to draw.
    Typst reads files under a temporary folder that holds the template and the
    assets, and no others.

    Raises ``ExportError`` when the PDF can't be made.
    """
    # Imported here: the package is large, and only an export needs it.
    import typst

    with tempfile.TemporaryDirectory(prefix="mellon-export-") as tmp:
        root = Path(tmp)
        for name, src in (assets or {}).items():
            shutil.copyfile(src, root / name)
        main = root / _TEMPLATE_FILE
        shutil.copyfile(_template_dir() / _TEMPLATE_FILE, main)
        try:
            return typst.compile(
                str(main),
                root=str(root),
                font_paths=_fonts(),
                sys_inputs={"document": json.dumps(content, ensure_ascii=False)},
            )
        except typst.TypstError as e:
            raise ExportError(f"the PDF could not be typeset: {e.message}") from e
        except BaseException as e:
            # A crash in Typst arrives as a PanicException, which isn't an
            # Exception, so callers that report errors would miss it.
            if type(e).__name__ != "PanicException":
                raise
            raise ExportError(f"the PDF could not be typeset: {e}") from e


_PROBE = "figure.svg"


# Requirements: MELLON-PDF-SRS-183
def _draws_itself(svg: Path, probe: Path) -> bool:
    """True when the typesetter can draw ``svg``, tried out in the folder
    ``probe``, where it finds no other file.

    draw.io's own figures go to draw.io: their labels are HTML, which only it
    draws. A figure that refers to a file or an address outside itself can't
    be drawn here, because the typesetter refuses to read those.
    """
    import typst

    try:
        data = svg.read_bytes()
        if drawio.is_drawio_svg(data) or b"foreignObject" in data:
            return False
        (probe / _PROBE).write_bytes(data)
        (probe / "main.typ").write_text(f'#image("{_PROBE}")', encoding="utf-8")
        typst.compile(str(probe / "main.typ"), root=str(probe), font_paths=_fonts())
    except (OSError, typst.TypstError):
        return False
    except BaseException as e:  # a crash in Typst: see `typeset`
        if type(e).__name__ != "PanicException":
            raise
        return False
    return True


# Requirements: MELLON-PDF-SRS-73, MELLON-PDF-SRS-149
def _render_figures(
    doc: Document, folder: Path, out_dir: Path
) -> tuple[dict[str, str], dict[str, Path]]:
    """The files that draw the exported objects' figures.

    Returns ``(figures, assets)``: obj_id → file name for ``build_content``,
    and file name → file for ``typeset``. A plain SVG is used as it is; the
    others are rendered to PDF by draw.io, which isn't started when there are
    none. A figure that can't be drawn (draw.io isn't installed, can't run or
    draws nothing) is left out, so it falls back to the placeholder line.
    """
    ids = list(dict.fromkeys(
        ref_id
        for _, ref_id in _flatten_outline(doc.outline)
        if (obj := doc.objects.get(ref_id)) is not None and obj.figure_path
    ))
    figures: dict[str, str] = {}
    assets: dict[str, Path] = {}
    probe = out_dir / "probe"
    probe.mkdir()
    for n, obj_id in enumerate(ids):
        svg = folder / doc.objects[obj_id].figure_path
        if _draws_itself(svg, probe):
            figures[obj_id] = f"plain-{n}.svg"
            assets[figures[obj_id]] = svg
    ids = [obj_id for obj_id in ids if obj_id not in figures]
    if not ids:
        return figures, assets
    exe = drawio.find_drawio(folder.parent)
    if exe is None:
        return figures, assets
    svgs = [folder / doc.objects[obj_id].figure_path for obj_id in ids]
    try:
        pdfs = drawio.export_pdfs(exe, svgs, out_dir)
    except drawio.DrawioError:
        return figures, assets
    for n, obj_id in enumerate(ids):
        if n in pdfs:
            figures[obj_id] = pdfs[n].name
            assets[pdfs[n].name] = pdfs[n]
    return figures, assets


# Requirements: MELLON-PDF-SRS-5, MELLON-PDF-SRS-177, MELLON-PDF-SRS-179
def pdf(
    doc: Document,
    *,
    folder: Path | None = None,
    attrs: tuple[str, ...] = _DEFAULT_ATTRS,
    rev: str | None = None,
    unrendered: list[str] | None = None,
    cut: list[str] | None = None,
    parents: Mapping[str, Document] | None = None,
    status: ExportStatus | None = None,
) -> bytes:
    """Render ``doc`` to PDF bytes.

    With ``folder`` (the document's folder on disk), attached figures print as
    numbered figures, draw.io's own ones drawn by draw.io desktop. Without
    it, or for a figure that can't be drawn, the figure prints as a
    placeholder. ``unrendered``, when given, is extended with the ids of the
    objects whose figure the PDF leaves out (see ``unrendered_figures``).
    ``cut`` is extended with the ids of those whose figure has several pages,
    of which the PDF draws one. ``parents`` adds the Traceability section, and
    ``status`` what the cover says about the document's state (see
    ``build_content``).
    """
    with tempfile.TemporaryDirectory(prefix="mellon-figures-") as tmp:
        if folder is not None:
            figures, assets = _render_figures(doc, Path(folder), Path(tmp))
        else:
            figures, assets = {}, {}
        if unrendered is not None:
            unrendered.extend(unrendered_figures(doc, figures))
        several = [
            obj_id for obj_id in figures
            if drawio.page_count(Path(folder) / doc.objects[obj_id].figure_path) > 1
        ]
        if cut is not None:
            cut.extend(several)
        content = build_content(
            doc, attrs=attrs, rev=rev, figures=figures, parents=parents,
            status=status, cut=len(several),
        )
        return typeset(content, assets)
