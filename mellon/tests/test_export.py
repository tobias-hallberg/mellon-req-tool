"""Tests for src/mellon/export.py — PDF export."""

from __future__ import annotations

import dataclasses
import io
import re
from pathlib import Path

import pytest
from pypdf import PdfReader

from tests.pdf_support import drawio_svg, plain_svg

from mellon import Table, TableCell, TableColumn, TableRow, __version__, set_table
from mellon import export
from mellon.export import ExportError, build_content, pdf, typeset, unrendered_figures
from mellon.loader import load_document
from mellon.schema import (
    Attribute,
    Document,
    Metadata,
    OutlineNode,
    RequirementObject,
)


def _pages(blob: bytes) -> list[str]:
    return [p.extract_text() for p in PdfReader(io.BytesIO(blob)).pages]


def _text(doc: Document, **kwargs) -> str:
    """The text of the pages after the cover and the contents, one space
    between words."""
    return " ".join(" ".join(_pages(pdf(doc, **kwargs))[2:]).split())


def _items(doc: Document, **kwargs) -> dict[str, dict]:
    return {i["id"]: i for i in build_content(doc, **kwargs)["items"]}


def _doc(
    *outline: OutlineNode, objects: tuple[RequirementObject, ...], **fields
) -> Document:
    return Document(**{
        "id": "DOC", "metadata": Metadata(title="A doc"), "parents": (),
        "attributes": (), "outline": outline,
        "objects": {o.id: o for o in objects}, "links": {}, **fields,
    })


def _req(obj_id: str, text: str, **attrs: str) -> RequirementObject:
    return RequirementObject(obj_id, {"type": "Requirement", **attrs}, text)


def _heading(obj_id: str, text: str) -> RequirementObject:
    return RequirementObject(obj_id, {"type": "Heading"}, text)


def test_pdf_shows_metadata_and_outline(doc_folder: Path):
    cover, contents, body = _pages(pdf(load_document(doc_folder)))
    for value in ("DOC", "Test doc", "tester", "2026-04-21"):
        assert value in cover.splitlines()
    # No rev passed: no revision field.
    assert "Rev" not in cover + body
    # DOC-0 is a heading at the top level: a numbered section title.
    assert re.search(r"^1 *Top heading", contents, re.M)
    assert re.search(r"^1\s*Top heading$", body, re.M)
    # DOC-1 is an entry headed by its ID.
    assert re.search(r"^DOC-1\nThe system shall do X\.$", body, re.M)


def test_rev_is_on_the_cover_and_in_the_headers(doc_folder: Path):
    cover, contents, body = _pages(pdf(load_document(doc_folder), rev="C.04"))
    assert "Revision\nC.04" in cover
    assert "Rev. C.04" in contents and "Rev. C.04" in body


def test_attribute_subset(doc_folder: Path):
    doc = load_document(doc_folder)
    # The default attributes don't include "rationale".
    assert "because" not in _text(doc)
    text = _text(doc, attrs=("type", "status", "rationale"))
    assert "rationale because" in text.lower()


def test_pdf_compiles_for_fixture_doc(doc_folder: Path):
    blob = pdf(load_document(doc_folder))
    assert blob.startswith(b"%PDF-")
    assert len(blob) > 1000


# --- objects ----------------------------------------------------------------


def test_pdf_srs_124_attributes_are_named_by_their_label():
    doc = _doc(
        OutlineNode("DOC-1"),
        objects=(_req("DOC-1", "Text.", **{"verification-method": "Test"}),),
        attributes=(
            Attribute("verification-method", "enum", False, ("Test",), "Verified by"),
        ),
    )
    text = _text(doc)
    assert "Verified by Test" in text
    assert "verification-method" not in text


def test_pdf_srs_123_blank_attribute_left_out():
    doc = _doc(OutlineNode("DOC-1"), objects=(_req("DOC-1", "Text.", status=" \n"),))
    assert "status" not in _text(doc).lower()


def test_long_attribute_values_keep_their_line_breaks():
    doc = _doc(
        OutlineNode("DOC-1"),
        objects=(_req("DOC-1", "Text.", rationale="first line\nsecond line"),),
    )
    page = _pages(pdf(doc, attrs=("rationale",)))[2]
    assert re.search(r"first line *\nsecond line", page)


def test_pdf_srs_121_no_type_is_called_a_requirement_but_its_own():
    note = RequirementObject("DOC-1", {"type": "Information"}, "Just so you know.")
    text = _text(_doc(OutlineNode("DOC-1"), objects=(note,)))
    assert "requirement" not in text.lower()


def test_pdf_srs_116_sub_objects_are_indented_under_objects_not_headings():
    doc = _doc(
        OutlineNode("DOC-0", (
            OutlineNode("DOC-1", (OutlineNode("DOC-2", (OutlineNode("DOC-3"),)),)),
            OutlineNode("DOC-4"),
        )),
        objects=(_heading("DOC-0", "H"), *(_req(f"DOC-{n}", f"Text {n}.") for n in (1, 2, 3, 4))),
    )
    assert [i.get("indent") for i in _items(doc).values()] == [None, 0, 1, 2, 0]
    xs = _x_of(pdf(doc), "Text ")
    assert xs["Text 1."] == xs["Text 4."] < xs["Text 2."] < xs["Text 3."]


def _x_of(blob: bytes, prefix: str) -> dict[str, float]:
    """Where each run of text starting with ``prefix`` starts, from the left."""
    out: dict[str, float] = {}

    def visit(text, cm, tm, _font, _size):
        if text.strip().startswith(prefix):
            out[text.strip()] = round(cm[0] * tm[4] + cm[4], 1)

    for page in PdfReader(io.BytesIO(blob)).pages:
        page.extract_text(visitor_text=visit)
    return out


def test_pdf_srs_138_line_breaks_and_empty_lines_are_kept():
    doc = _doc(OutlineNode("DOC-1"), objects=(_req("DOC-1", "One\nTwo\n\nThree"),))
    page = _pages(pdf(doc))[2]
    assert re.search(r"^One *\nTwo *\n", page, re.M)
    ys: dict[str, float] = {}

    def visit(text, cm, tm, _font, _size):
        for word in ("One", "Two", "Three"):
            if text.strip() == word:
                ys[word] = cm[3] * tm[5] + cm[5]

    PdfReader(io.BytesIO(pdf(doc))).pages[2].extract_text(visitor_text=visit)
    one_line = ys["One"] - ys["Two"]
    assert ys["Two"] - ys["Three"] == pytest.approx(2 * one_line, rel=0.05)


def test_text_that_looks_like_markup_prints_as_typed():
    """MELLON-PDF-SRS-178: text is placed as text, never read as Typst code."""
    text = (
        '#panic("x") #read("/etc/passwd") $x^2$ @ref <lab> *b* _i_ `c` [k] '
        "= not a heading // not a comment \\ #let #import"
    )
    doc = _doc(
        OutlineNode("DOC-0", (OutlineNode("DOC-1"),)),
        objects=(_heading("DOC-0", text), _req("DOC-1", text, status=text)),
        metadata=Metadata(title=text, author=text, date=text),
    )
    squash = lambda s: re.sub(r"\s", "", s)  # noqa: E731
    pages = _pages(pdf(doc, rev=text))
    assert squash(text) in squash(pages[0])
    # The heading, the description and the attribute.
    assert squash(pages[2]).count(squash(text)) >= 3


def test_pdf_srs_137_no_hyphen_is_added_at_a_line_break():
    words = "characterization internationalization straightforwardness " * 12
    doc = _doc(OutlineNode("DOC-1"), objects=(_req("DOC-1", words.strip()),))
    assert words.strip() in _text(doc)


def test_pdf_srs_139_word_longer_than_the_line_stays_on_the_page():
    """A word with no place to break, in a description and in a narrow table
    cell, is broken instead of running off the page. Nothing is added to it."""
    word = "FAULT_OVERTEMP_SENSOR" * 12
    row = TableRow(tuple(TableCell(f"FAULT_OVERTEMP_{c}") for c in range(9)))
    table = Table(tuple(TableColumn() for _ in range(9)), (row,))
    doc = _doc(
        OutlineNode("DOC-1"), OutlineNode("DOC-2"),
        objects=(_req("DOC-1", word), dataclasses.replace(_req("DOC-2", "T"), table=table)),
    )
    blob = pdf(doc)
    text = re.sub(r"\s", "", _pages(blob)[2])
    assert word in text
    assert text.count("FAULT_") == 12 + 9
    ends: list[float] = []

    def visit(run, cm, tm, _font, size):
        if run.strip():
            x = cm[0] * tm[4] + cm[4]
            # Capitals of this font are at most 0.9 of its size wide.
            ends.append(x + 0.5 * size * abs(cm[0]) * len(run.strip()))

    PdfReader(io.BytesIO(blob)).pages[2].extract_text(visitor_text=visit)
    assert max(ends) < 595


def test_pdf_srs_139_long_words_stay_apart_on_the_cover_and_in_the_header():
    """A long title, author, date, revision or parent ID with no place to
    break doesn't run into its neighbour or off the page."""
    long = "ABCDEFGHIJ" * 7
    doc = _doc(
        OutlineNode("DOC-0", (OutlineNode("DOC-1"),)),
        objects=(_heading("DOC-0", long * 2), _req("DOC-1", "x")),
        metadata=Metadata(title=long, author=long, date=long), parents=("P" * 80,),
    )
    blob = pdf(doc, rev=long, parents={})
    for page in PdfReader(io.BytesIO(blob)).pages:
        runs: list[tuple[float, float, float, str]] = []

        def visit(run, cm, tm, _font, size):
            if re.fullmatch(r"[A-Z]{5,}", run.strip()):
                size *= abs(cm[0] * tm[0])
                x = cm[0] * tm[4] + cm[4]
                y = round(cm[3] * tm[5] + cm[5])
                # These capitals are at least half their size wide.
                runs.append((y, x, x + 0.5 * size * len(run.strip()), run))

        page.extract_text(visitor_text=visit)
        assert max((end for _, _, end, _ in runs), default=0) < 595
        runs.sort()
        for (y, _, end, a), (y2, start, _, b) in zip(runs, runs[1:]):
            assert y != y2 or end <= start + 1, (a, b)


def test_pdf_srs_133_attributes_share_a_page_with_the_last_line():
    for n in range(50, 60):
        text = "\n".join(f"line {k}." for k in range(n))
        doc = _doc(OutlineNode("DOC-1"), objects=(_req("DOC-1", text, status="Draft"),))
        page = next(p for p in _pages(pdf(doc))[2:] if "Draft" in p)
        assert f"line {n - 1}." in page.split("Draft")[0], n


def test_pdf_srs_128_empty_attribute_list_shows_no_attribute():
    doc = _doc(OutlineNode("DOC-1"), objects=(_req("DOC-1", "Text.", status="Draft"),))
    text = _text(doc, attrs=())
    assert "Text." in text and "Requirement" not in text and "Draft" not in text


def test_object_ids_in_text_lead_to_the_object():
    """An ID that this PDF shows is a link to the object; another is text."""
    doc = _doc(
        OutlineNode("DOC-1"), OutlineNode("DOC-2"),
        objects=(_req("DOC-1", "See DOC-2, DOC-99 and XDOC-2."), _req("DOC-2", "Here.")),
    )
    assert _items(doc)["DOC-1"]["text"] == [
        "See ", {"ref": "DOC-2", "here": True}, ", ",
        {"ref": "DOC-99", "here": False}, " and XDOC-2.",
    ]
    page = PdfReader(io.BytesIO(pdf(doc))).pages[2]
    assert len(page.get("/Annots", [])) == 1


def test_long_objects_break_over_pages_and_lose_nothing():
    words = [f"word{n}" for n in range(3000)]
    doc = _doc(
        OutlineNode("DOC-1"), OutlineNode("DOC-2"),
        objects=(_req("DOC-1", " ".join(words)), _req("DOC-2", "\n".join(words[:200]))),
    )
    text = _text(doc).split()
    assert [w for w in text if w.startswith("word")] == words + words[:200]


def test_pdf_srs_112_empty_document():
    text = _text(_doc(objects=()))
    assert "This document has no objects." in text


# --- headings ---------------------------------------------------------------


def test_pdf_srs_115_every_heading_level_is_numbered():
    """A heading's number extends the number of the heading it is under,
    also when objects stand between them."""
    doc = _doc(
        OutlineNode("DOC-1", (
            OutlineNode("DOC-2", (
                OutlineNode("DOC-3", (OutlineNode("DOC-4"), OutlineNode("DOC-5"))),
            )),
            OutlineNode("DOC-6", (OutlineNode("DOC-7"),)),
        )),
        OutlineNode("DOC-8"),
        objects=(
            _heading("DOC-1", "Alpha"), _heading("DOC-2", "Beta"),
            _heading("DOC-3", "Gamma"), _heading("DOC-4", "Delta"),
            _heading("DOC-5", "Epsilon"), _req("DOC-6", "Not a heading."),
            _heading("DOC-7", "Zeta"), _heading("DOC-8", "Eta"),
        ),
    )
    body = _pages(pdf(doc))[2]
    for number, title in (
        ("1", "Alpha"), ("1.1", "Beta"), ("1.1.1", "Gamma"), ("1.1.1.1", "Delta"),
        ("1.1.1.2", "Epsilon"), ("1.2", "Zeta"), ("2", "Eta"),
    ):
        assert re.search(rf"^{re.escape(number)}\s*{title}$", body, re.M), title


def test_pdf_srs_117_heading_stays_with_what_follows():
    """However many lines come before it, a heading is never the last thing on
    a page."""
    for n in range(28, 48, 4):
        doc = _doc(
            OutlineNode("DOC-1"), OutlineNode("DOC-2", (OutlineNode("DOC-3"),)),
            objects=(
                _req("DOC-1", "\n".join(f"line {k}" for k in range(n))),
                _heading("DOC-2", "Sticky heading"), _req("DOC-3", "Follows it."),
            ),
        )
        for page in _pages(pdf(doc))[2:]:
            assert ("Sticky heading" in page) == ("Follows it." in page), n


# --- tables -----------------------------------------------------------------


def _table_item(*rows: TableRow, cols: int = 2) -> dict:
    return export._table_content(Table(tuple(TableColumn() for _ in range(cols)), rows))


def _row(*texts: str, header: bool = False) -> TableRow:
    return TableRow(tuple(TableCell(t) for t in texts), header=header)


def _cells(cells: list[dict]) -> list[str]:
    return ["".join(p for p in c["text"] if p) for c in cells]


def test_table_repeats_leading_header_rows():
    item = _table_item(
        TableRow((TableCell("Both", colspan=2),), header=True),
        _row("A", "B", header=True),
        _row("1", "2"),
    )
    assert _cells(item["head"]) == ["Both", "A", "B"]
    assert _cells(item["body"]) == ["1", "2"]


def test_table_repeats_leading_header_rows_before_a_later_header_row():
    item = _table_item(
        _row("A", "B", header=True), _row("1", "2"),
        _row("C", "D", header=True), _row("3", "4"),
    )
    assert _cells(item["head"]) == ["A", "B"]
    assert [c["header"] for c in item["body"]] == [False] * 2 + [True] * 2 + [False] * 2


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param((_row("1", "2"), _row("A", "B", header=True)), id="trailing"),
        pytest.param(
            (
                TableRow((TableCell("Tall", rowspan=2), TableCell("B")), header=True),
                TableRow((TableCell("2"),)),
                _row("3", "4"),
            ),
            id="rowspan-into-body",
        ),
        pytest.param((_row("1", "2"),), id="none"),
        pytest.param((_row("A", "B", header=True),), id="only-headers"),
    ],
)
def test_table_no_repeating_head(rows):
    item = _table_item(*rows)
    assert item["head"] == []
    assert len(item["body"]) == sum(len(r.cells) for r in rows)


def test_table_merged_cells_keep_their_span():
    item = _table_item(
        TableRow((TableCell("wide", colspan=2), TableCell("tall", rowspan=2))),
        _row("a", "b"),
        cols=3,
    )
    assert [(c["colspan"], c["rowspan"]) for c in item["body"]] == [
        (2, 1), (1, 2), (1, 1), (1, 1),
    ]


def test_table_spans_that_dont_fit_are_clamped():
    """The loader refuses such a table; one built in memory still exports."""
    table = Table(
        (TableColumn(), TableColumn("sideways")),
        (TableRow((TableCell("x", colspan=9, rowspan=9),)), TableRow(())),
    )
    obj = dataclasses.replace(_req("DOC-1", "T"), table=table)
    assert "x" in _text(_doc(OutlineNode("DOC-1"), objects=(obj,)))


def test_table_object_shows_id_caption_table_and_attributes(doc_folder: Path):
    set_table(
        doc_folder,
        "DOC-1",
        Table(
            columns=(TableColumn("left"), TableColumn("right")),
            rows=(_row("Signal", "Latency", header=True), _row("[1] 100% & rising_fast", "* 200")),
        ),
    )
    text = _text(load_document(doc_folder))
    assert re.search(
        r"DOC-1 Table 1: The system shall do X\. Signal Latency "
        r"\[1\] 100% & rising_fast \* 200 .*Draft",
        text,
    ), text


def test_pdf_srs_143_tables_are_numbered_in_order():
    table = Table((TableColumn(),), (_row("x"),))
    objs = [dataclasses.replace(_req(f"DOC-{n}", f"T{n}"), table=table) for n in (3, 1, 2)]
    text = _text(_doc(*(OutlineNode(o.id) for o in objs), objects=tuple(objs)))
    assert re.findall(r"Table \d+: T\d", text) == ["Table 1: T3", "Table 2: T1", "Table 3: T2"]


def test_pdf_srs_138_line_breaks_in_a_cell_are_kept():
    obj = dataclasses.replace(
        _req("DOC-1", "T"), table=Table((TableColumn(),), (_row("one\ntwo"),))
    )
    page = _pages(pdf(_doc(OutlineNode("DOC-1"), objects=(obj,))))[2]
    assert re.search(r"^one *\ntwo", page, re.M)


# --- one-line text: headings, captions, metadata ----------------------------


def _replace_in(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_newlines_in_headings_and_captions_are_collapsed(doc_folder: Path):
    _replace_in(
        doc_folder / "objects" / "DOC-0.xml", "Top heading", "Top\n\n   heading"
    )
    set_table(doc_folder, "DOC-1", Table((TableColumn(),), (_row("x"),)))
    _replace_in(
        doc_folder / "objects" / "DOC-1.xml",
        "The system shall do X.",
        "Caption\n\nline two",
    )
    items = _items(load_document(doc_folder))
    assert items["DOC-0"]["title"] == ["Top heading"]
    assert items["DOC-1"]["text"] == ["Caption line two"]


def test_newlines_in_metadata_are_collapsed(doc_folder: Path):
    manifest = doc_folder / "DOC.xml"
    _replace_in(manifest, "<title>Test doc</title>", "<title>Test\n\ndoc</title>")
    _replace_in(manifest, "<author>tester</author>", "<author>a\n\nb</author>")
    content = build_content(load_document(doc_folder), rev="A\n\n1")
    assert (content["title"], content["author"]) == ("Test doc", "a b")
    assert ("Revision", ["A 1"]) in content["fields"]


# --- figures ----------------------------------------------------------------


def _attach_figure(doc_folder: Path, obj_id: str, data: bytes | None = None) -> None:
    """Give the object a figure: a draw.io one, or ``data``."""
    figures = doc_folder / "figures"
    figures.mkdir(exist_ok=True)
    (figures / f"{obj_id}.svg").write_bytes(drawio_svg() if data is None else data)


def _figure_pdf(width: str = "4cm", height: str = "3cm") -> bytes:
    import typst

    return typst.compile(
        f"#set page(width: {width}, height: {height}, margin: 1mm)\nBig diagram".encode()
    )


def test_unrendered_figures_lists_exported_objects_with_figures(
    doc_folder: Path,
):
    assert unrendered_figures(load_document(doc_folder)) == []
    _attach_figure(doc_folder, "DOC-1")
    _attach_figure(doc_folder, "DOC-0")
    # A figure on an object outside the outline isn't exported, so it's
    # not reported either.
    (doc_folder / "objects" / "DOC-9.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<object id="DOC-9"><attr name="type">Information</attr>'
        "<description>orphan</description></object>\n",
        encoding="utf-8",
    )
    _attach_figure(doc_folder, "DOC-9")
    # Outline order.
    assert unrendered_figures(load_document(doc_folder)) == ["DOC-0", "DOC-1"]


def test_unrendered_figures_are_marked(doc_folder: Path):
    """Each attached figure leaves a visible placeholder, never silence."""
    assert "not rendered" not in _text(load_document(doc_folder))
    _attach_figure(doc_folder, "DOC-1")
    _attach_figure(doc_folder, "DOC-0")
    text = _text(load_document(doc_folder))
    note = "[Figure DOC-{}.svg not rendered in PDF export]".format
    assert re.search(
        rf"Top heading {re.escape(note(0))} DOC-1 .*{re.escape(note(1))}", text
    ), text


def test_figure_placeholder_on_table_object(doc_folder: Path):
    set_table(doc_folder, "DOC-1", Table((TableColumn(),), (_row("cell"),)))
    _attach_figure(doc_folder, "DOC-1")
    text = _text(load_document(doc_folder))
    assert text.index("cell") < text.index("[Figure DOC-1.svg not rendered")


def _with_figure(doc_folder: Path, monkeypatch, obj_id: str, figure: bytes | None = None) -> str:
    """The exported text with ``obj_id``'s figure drawn by a stand-in draw.io."""
    _attach_figure(doc_folder, obj_id)
    _fake_drawio(monkeypatch, {0}, figure or _figure_pdf())
    missing: list[str] = []
    text = _text(load_document(doc_folder), folder=doc_folder, unrendered=missing)
    assert missing == []
    assert text.count("Big diagram") == 1
    return text


def test_rendered_figure_takes_description_as_caption(doc_folder: Path, monkeypatch):
    text = _with_figure(doc_folder, monkeypatch, "DOC-1")
    assert re.search(r"Figure 1: The system shall do X\.", text)
    assert text.count("The system shall do X.") == 1


def test_rendered_figure_on_heading_has_bare_number(doc_folder: Path, monkeypatch):
    text = _with_figure(doc_folder, monkeypatch, "DOC-0")
    assert re.search(r"Top heading Big diagram Figure 1 DOC-1", text), text


def test_rendered_figure_on_table_has_bare_number(doc_folder: Path, monkeypatch):
    set_table(doc_folder, "DOC-1", Table((TableColumn(),), (_row("cell"),)))
    text = _with_figure(doc_folder, monkeypatch, "DOC-1")
    assert re.search(r"cell Big diagram Figure 1 (?!:)", text), text


def test_figure_caption_is_one_line(doc_folder: Path, monkeypatch):
    _replace_in(
        doc_folder / "objects" / "DOC-1.xml",
        "The system shall do X.",
        "Signal flow &amp; timing\n\n(100% load)",
    )
    text = _with_figure(doc_folder, monkeypatch, "DOC-1")
    assert "Figure 1: Signal flow & timing (100% load)" in text


def test_unrendered_figures_skips_rendered_ones(doc_folder: Path):
    _attach_figure(doc_folder, "DOC-1")
    _attach_figure(doc_folder, "DOC-0")
    doc = load_document(doc_folder)
    assert unrendered_figures(doc, {"DOC-1": "fig-1.pdf"}) == ["DOC-0"]


def _fake_drawio(
    monkeypatch, rendered: set[int], figure: bytes = b"%PDF-figure"
) -> list[list[Path]]:
    """draw.io "installed": renders the figures at the given indices."""
    calls: list[list[Path]] = []

    def fake_export(exe, svgs, out_dir):
        calls.append(list(svgs))
        out = {}
        for n in rendered:
            out[n] = Path(out_dir) / f"fig-{n}.pdf"
            out[n].write_bytes(figure)
        return out

    monkeypatch.setattr(export.drawio, "find_drawio", lambda *_a, **_k: "draw.io.exe")
    monkeypatch.setattr(export.drawio, "export_pdfs", fake_export)
    return calls


def _capture_typeset(monkeypatch) -> dict:
    seen: dict = {}

    def fake(content, assets=None):
        seen["items"] = {i["id"]: i for i in content["items"]}
        seen["trace"] = content["trace"]
        seen["assets"] = {n: Path(p).read_bytes() for n, p in (assets or {}).items()}
        return b"%PDF-doc"

    monkeypatch.setattr(export, "typeset", fake)
    return seen


def test_pdf_renders_figures_through_drawio(doc_folder: Path, monkeypatch):
    _attach_figure(doc_folder, "DOC-0")
    _attach_figure(doc_folder, "DOC-1")
    calls = _fake_drawio(monkeypatch, rendered={1})  # DOC-0's figure fails
    seen = _capture_typeset(monkeypatch)
    missing: list[str] = []

    pdf(load_document(doc_folder), folder=doc_folder, unrendered=missing)

    # One draw.io run over the exported figures, in outline order.
    assert calls == [[doc_folder / "figures" / "DOC-0.svg",
                      doc_folder / "figures" / "DOC-1.svg"]]
    assert seen["items"]["DOC-1"]["figure"] == "fig-1.pdf"
    assert seen["assets"] == {"fig-1.pdf": b"%PDF-figure"}
    assert "DOC-0.svg not rendered" in seen["items"]["DOC-0"]["note"]
    assert missing == ["DOC-0"]


def test_pdf_without_drawio_keeps_placeholders(doc_folder: Path, monkeypatch):
    _attach_figure(doc_folder, "DOC-1")
    monkeypatch.setattr(export.drawio, "find_drawio", lambda *_a, **_k: None)
    seen = _capture_typeset(monkeypatch)
    missing: list[str] = []

    pdf(load_document(doc_folder), folder=doc_folder, unrendered=missing)

    assert seen["items"]["DOC-1"]["figure"] is None
    assert seen["assets"] == {}
    assert missing == ["DOC-1"]


def test_plain_svg_is_drawn_without_drawio(doc_folder: Path, monkeypatch):
    """At 96 px to the inch, with draw.io drawing only its own figures."""
    _attach_figure(doc_folder, "DOC-0")
    _attach_figure(doc_folder, "DOC-1", plain_svg(200, 100))
    calls = _fake_drawio(monkeypatch, rendered=set())
    missing: list[str] = []
    blob = pdf(load_document(doc_folder), folder=doc_folder, unrendered=missing)
    assert missing == ["DOC-0"]
    assert calls == [[doc_folder / "figures" / "DOC-0.svg"]]
    page = PdfReader(io.BytesIO(blob)).pages[2]
    assert "Figure 1:" in page.extract_text()
    # The picture is one 200 by 100 px rectangle, the only wide thing drawn
    # with lines between points of its own coordinates.
    corners = []

    def visit(operator, args, cm, _tm):
        if operator in (b"m", b"l"):
            x, y = float(args[0]), float(args[1])
            corners.append((cm[0] * x + cm[2] * y + cm[4], cm[1] * x + cm[3] * y + cm[5]))

    page.extract_text(visitor_operand_before=visit)
    sides = {
        (round(abs(a[0] - b[0])), round(abs(a[1] - b[1])))
        for a, b in zip(corners, corners[2:])
    }
    assert (150, 75) in sides


@pytest.mark.parametrize(
    "inside",
    [
        '<image href="{path}" width="9" height="9"/>',
        '<image href="file://{path}" width="9" height="9"/>',
        '<image href="http://example.invalid/x.png" width="9" height="9"/>',
        "<g",
    ],
    ids=["path", "file-url", "address", "not-xml"],
)
def test_plain_svg_that_cannot_be_drawn_gets_a_placeholder(
    doc_folder: Path, tmp_path, monkeypatch, inside
):
    """Among them a figure that refers to a file or an address outside itself."""
    secret = tmp_path / "secret.svg"
    secret.write_bytes(plain_svg())
    _attach_figure(doc_folder, "DOC-1", (
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="10">'
        + inside.replace("{path}", secret.as_posix()) + "</svg>"
    ).encode())
    monkeypatch.setattr(export.drawio, "find_drawio", lambda *_a, **_k: None)
    missing: list[str] = []
    blob = pdf(load_document(doc_folder), folder=doc_folder, unrendered=missing)
    assert missing == ["DOC-1"]
    assert "DOC-1.svg not rendered" in " ".join(_pages(blob)[2].split())


def test_pdf_does_not_start_drawio_without_figures(doc_folder: Path, monkeypatch):
    calls = _fake_drawio(monkeypatch, rendered=set())
    _capture_typeset(monkeypatch)
    pdf(load_document(doc_folder), folder=doc_folder)
    assert calls == []


def test_pdf_survives_drawio_failing_to_run(doc_folder: Path, monkeypatch):
    _attach_figure(doc_folder, "DOC-1")
    monkeypatch.setattr(export.drawio, "find_drawio", lambda *_a, **_k: "bad.exe")

    def boom(exe, svgs, out_dir):
        raise export.drawio.DrawioError("could not run draw.io")

    monkeypatch.setattr(export.drawio, "export_pdfs", boom)
    seen = _capture_typeset(monkeypatch)
    missing: list[str] = []
    pdf(load_document(doc_folder), folder=doc_folder, unrendered=missing)
    assert seen["items"]["DOC-1"]["note"]
    assert missing == ["DOC-1"]


@pytest.mark.parametrize("size", [("40cm", "30cm"), ("10cm", "90cm")], ids=["wide", "tall"])
def test_pdf_scales_a_large_figure_down(doc_folder: Path, monkeypatch, size):
    """MELLON-PDF-SRS-154: a figure larger than the page is drawn smaller, in
    proportion, so nothing of it is cut off."""
    _with_figure(doc_folder, monkeypatch, "DOC-1", _figure_pdf(*size))
    w, h = (float(s[:-2]) for s in size)
    blob = pdf(load_document(doc_folder), folder=doc_folder)
    scales = []

    def visit(operator, _args, cm, _tm):
        if operator == b"Do":
            scales.append((cm[0], cm[3]))

    page = PdfReader(io.BytesIO(blob)).pages[2]
    page.extract_text(visitor_operand_before=visit)
    (sx, sy) = scales[-1]
    drawn_w, drawn_h = abs(sx), abs(sy)
    # An embedded page is placed with a unit square or with its own size.
    if drawn_w <= 1:
        drawn_w, drawn_h = drawn_w * w * 28.35, drawn_h * h * 28.35
    assert drawn_w <= 468 and drawn_h <= 680
    assert drawn_w / drawn_h == pytest.approx(w / h, rel=0.02)


# --- typesetting ------------------------------------------------------------


def test_typeset_failure_raises_export_error(doc_folder: Path, tmp_path: Path):
    """A figure file that isn't a PDF stops the export with the reason."""
    _attach_figure(doc_folder, "DOC-1")
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    content = build_content(load_document(doc_folder), figures={"DOC-1": "fig-0.pdf"})
    with pytest.raises(ExportError, match="could not be typeset"):
        typeset(content, {"fig-0.pdf": broken})


def test_typeset_crash_raises_export_error(monkeypatch, doc_folder: Path):
    """A crash inside Typst isn't an ``Exception``; it still ends the export
    with an error that the callers report."""
    import typst

    class PanicException(BaseException):
        pass

    def crash(*_a, **_k):
        raise PanicException("index out of bounds")

    monkeypatch.setattr(typst, "compile", crash)
    with pytest.raises(ExportError, match="index out of bounds"):
        pdf(load_document(doc_folder))


def test_typeset_lets_a_keyboard_interrupt_through(monkeypatch, doc_folder: Path):
    import typst

    def stop(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(typst, "compile", stop)
    with pytest.raises(KeyboardInterrupt):
        pdf(load_document(doc_folder))


def test_export_starts_no_program(doc_folder: Path, monkeypatch):
    """MELLON-PDF-SRS-67: an export without figures runs no program at all."""
    import subprocess

    def refuse(*args, **_k):
        raise AssertionError(f"started {args}")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    assert pdf(load_document(doc_folder), folder=doc_folder).startswith(b"%PDF-")


def test_pdf_srs_67_export_runs_no_program_of_the_repository(doc_folder: Path, tmp_path: Path, monkeypatch):
    """A draw.io program inside the document's repository isn't run, also when
    PATH names its folder: the figure gets a placeholder."""
    import os

    import pygit2

    repo = doc_folder.parent
    if not (repo / ".git").exists():
        pygit2.init_repository(str(repo))
    _attach_figure(doc_folder, "DOC-1")
    tools = repo / "tools"
    tools.mkdir()
    marker = tmp_path / "it-ran"
    for name in ("draw.io", "drawio"):
        if os.name == "nt":
            (tools / f"{name}.bat").write_text(f'@echo off\necho x> "{marker}"\n')
        else:
            (tools / name).write_text(f"#!/bin/sh\ntouch '{marker}'\n")
            (tools / name).chmod(0o755)
    monkeypatch.delenv("MELLON_DRAWIO", raising=False)
    monkeypatch.setenv("PATH", str(tools))
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "none"))
    missing: list[str] = []
    pdf(load_document(doc_folder), folder=doc_folder, unrendered=missing)
    assert missing == ["DOC-1"]
    assert not marker.exists()


def test_pdf_embeds_the_bundled_font(doc_folder: Path):
    """The PDF looks the same on every computer: it uses Mellon's own font,
    whatever the computer has."""
    reader = PdfReader(io.BytesIO(pdf(load_document(doc_folder), rev="1")))
    fonts = {
        str(f.get_object()["/BaseFont"]).split("+")[-1]
        for page in reader.pages
        for f in page["/Resources"].get("/Font", {}).values()
    }
    assert fonts and all(f.startswith("IBMPlexSans") for f in fonts), fonts


# --- cover page / running header --------------------------------------------


def _set_info(doc_folder: Path) -> None:
    manifest = doc_folder / "DOC.xml"
    _replace_in(
        manifest, "<title>Test doc</title>", "<title>Brake &amp; Steer åäö</title>"
    )
    _replace_in(manifest, "<author>tester</author>", "<author>T. Hällberg</author>")


def test_pdf_info_comes_from_the_metadata(doc_folder: Path):
    _set_info(doc_folder)
    info = PdfReader(io.BytesIO(pdf(load_document(doc_folder)))).metadata
    assert info.title == "Brake & Steer åäö"
    assert info.author == "T. Hällberg"


def test_pdf_srs_106_info_names_the_mellon_version(doc_folder: Path):
    info = PdfReader(io.BytesIO(pdf(load_document(doc_folder)))).metadata
    assert info["/Keywords"] == f"Mellon {__version__}"


def test_empty_title_is_left_out(doc_folder: Path):
    """MELLON-PDF-SRS-82: the document ID doesn't stand in for the title, on
    the cover or in the headers. Only the PDF's Title property is the ID."""
    _replace_in(doc_folder / "DOC.xml", "<title>Test doc</title>", "<title></title>")
    blob = pdf(load_document(doc_folder))
    cover, contents, _ = _pages(blob)
    assert cover.split().count("DOC") == 1
    assert contents.splitlines()[0].split()[0] == "DOC"
    assert PdfReader(io.BytesIO(blob)).metadata.title == "DOC"


def test_cover_without_metadata_shows_the_id_alone(doc_folder: Path):
    """MELLON-PDF-SRS-82, -83: no field, no label and no placeholder text."""
    doc = dataclasses.replace(
        load_document(doc_folder), parents=(),
        metadata=Metadata(title=" ", author="\n", date="\t"),
    )
    assert _pages(pdf(doc, rev=" "))[0].split() == ["DOC"]


def test_pdf_srs_81_cover_shows_each_field_once(doc_folder: Path):
    cover = _pages(pdf(load_document(doc_folder), rev="7"))[0]
    for value in ("DOC", "Test doc", "tester", "2026-04-21"):
        assert cover.splitlines().count(value) == 1, value
    assert "Date\n2026-04-21" in cover


# --- page numbers -----------------------------------------------------------


def _multipage_doc() -> Document:
    """Three headed sections of 25 requirement cards each: several pages
    per section, so each section starts on a page of its own."""
    objects: dict[str, RequirementObject] = {}
    outline = []
    for s in (1, 2, 3):
        heading = RequirementObject(f"DOC-{s}00", {"type": "Heading"}, f"Section {s}")
        objects[heading.id] = heading
        cards = []
        for n in range(1, 26):
            card = RequirementObject(
                f"DOC-{s}{n:02d}",
                {"type": "Requirement", "status": "Draft"},
                f"The system shall do thing {n} of section {s}. " * 3,
            )
            objects[card.id] = card
            cards.append(OutlineNode(card.id))
        outline.append(OutlineNode(heading.id, tuple(cards)))
    return Document(
        id="DOC",
        metadata=Metadata(title="Paging doc", author="tester", date="2026-04-21"),
        parents=(),
        attributes=(),
        outline=tuple(outline),
        objects=objects,
        links={},
    )


@pytest.fixture(scope="module")
def multipage_pdf_text() -> list[str]:
    """The text of each page of the exported `_multipage_doc`, in PDF order."""
    reader = PdfReader(io.BytesIO(pdf(_multipage_doc(), rev="1")))
    return [page.extract_text() for page in reader.pages]


_PAGE_NUMBER = re.compile(r"Page (\d+) of (\d+)")


def test_pdf_srs_104_pages_after_cover_show_their_number_and_the_total(
    multipage_pdf_text: list[str],
):
    """Page k of the PDF prints "Page k of N", N being the PDF's page count:
    the cover counts as page 1, so the table of contents is page 2."""
    total = len(multipage_pdf_text)
    assert total >= 6
    for k, text in enumerate(multipage_pdf_text[1:], start=2):
        assert _PAGE_NUMBER.findall(text) == [(str(k), str(total))], k
    # The cover may leave its number off, but a number it shows is right.
    assert set(_PAGE_NUMBER.findall(multipage_pdf_text[0])) <= {("1", str(total))}


def test_pdf_srs_104_contents_page_numbers_match_the_printed_page_numbers(
    multipage_pdf_text: list[str],
):
    """Each table-of-contents entry names the page its section heading is
    on, which is the number that page prints."""
    contents = multipage_pdf_text[1]
    entries = re.findall(
        r"^(\d+) (Section \d+)[ .]+?(\d+)$", contents, re.M
    )
    assert [(num, title) for num, title, _ in entries] == [
        ("1", "Section 1"), ("2", "Section 2"), ("3", "Section 3"),
    ]
    starts = []
    for num, title, listed in entries:
        heading = re.compile(rf"^{num}\s*{title}$", re.M)
        on = [
            k for k, text in enumerate(multipage_pdf_text, start=1)
            if heading.search(text)
        ]
        assert len(on) == 1, (title, on)
        assert int(listed) == on[0], title
        assert _PAGE_NUMBER.findall(multipage_pdf_text[on[0] - 1])[0][0] == listed
        starts.append(on[0])
    # The sections start on different pages, so the check isn't vacuous.
    assert starts[0] == 3 and starts[0] < starts[1] < starts[2]


# --- Traceability section ---------------------------------------------------


def _parent_doc(*objects: RequirementObject) -> Document:
    """PARENT, the doc_folder fixture's declared parent: a heading over
    ``objects``."""
    return Document(
        id="PARENT",
        metadata=Metadata(title="Parent doc"),
        parents=(),
        attributes=(),
        outline=(
            OutlineNode("PARENT-0", tuple(OutlineNode(o.id) for o in objects)),
        ),
        objects={o.id: o for o in (_heading("PARENT-0", "Parent heading"), *objects)},
        links={},
    )


def _trace_text(doc: Document, *parent_objects: RequirementObject) -> str:
    text = _text(doc, parents={"PARENT": _parent_doc(*parent_objects)})
    return text[text.index("Traceability"):]


def test_traceability_link_table_and_uncovered(doc_folder: Path):
    doc = load_document(doc_folder)  # DOC-1 links to PARENT-42
    trace = _trace_text(
        doc, _req("PARENT-42", "Covered."), _req("PARENT-43", "Not covered.")
    )
    assert "Links to PARENT Object Linked objects DOC-1 PARENT-42" in trace
    # No row for headings, no object text, no link state.
    assert "DOC-0" not in trace and "Top heading" not in trace
    assert "The system shall do X." not in trace
    assert "OK" not in trace and "suspect" not in trace.lower()
    # Only the unlinked parent requirement is uncovered; headings never are.
    uncovered = trace[trace.index("Uncovered objects in PARENT"):]
    assert "PARENT-43" in uncovered
    assert "Not covered." not in uncovered
    assert "PARENT-42" not in uncovered
    assert "PARENT-0" not in uncovered
    assert "1 of 1 objects link to a parent document." in trace
    assert "PARENT: 1 of 2 objects have a link from this document." in trace


def test_traceability_needs_parents(doc_folder: Path):
    """No ``parents`` passed, or a document without declared parents: the
    PDF has no Traceability section."""
    doc = load_document(doc_folder)
    assert "Traceability" not in _text(doc)
    orphan = dataclasses.replace(doc, parents=())
    assert "Traceability" not in _text(orphan, parents={})


def test_traceability_untraced_and_non_parent_links(doc_folder: Path):
    """A link to a document that isn't a declared parent doesn't count."""
    (doc_folder / "links" / "DOC-1.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<links source="DOC-1">\n'
        '  <link target-doc="OTHER" target-id="OTHER-1" type="refines"/>\n'
        "</links>\n",
        encoding="utf-8",
    )
    trace = _trace_text(load_document(doc_folder), _req("PARENT-42", "Covered."))
    assert "DOC-1 none" in trace
    assert "OTHER-1" not in trace
    assert "0 of 1 objects link to a parent document." in trace
    assert "PARENT-42" in trace  # now uncovered


def test_traceability_all_covered_and_missing_parent(doc_folder: Path):
    doc = load_document(doc_folder)
    covered = _trace_text(doc, _req("PARENT-42", "Covered."))
    assert "Every object in PARENT has a link from this document." in covered
    # A declared parent that isn't loaded is named, not dropped.
    missing = _text(doc, parents={})
    assert "PARENT could not be loaded" in missing
    assert "DOC-1 PARENT-42" in missing


def test_traceability_shows_ids_as_they_are(doc_folder: Path):
    doc = load_document(doc_folder)
    doc = dataclasses.replace(
        doc,
        objects={**doc.objects, "DOC_1": _req("DOC_1", "x")},
        outline=doc.outline + (OutlineNode("DOC_1"),),
    )
    trace = _trace_text(doc, _req("PARENT_9", "x"))
    assert "DOC_1 none" in trace
    assert "PARENT_9" in trace


def test_traceability_with_an_object_not_in_the_outline(doc_folder: Path):
    """A link from an object the PDF doesn't show counts as coverage, and
    leads nowhere: the export doesn't fail on it."""
    doc = load_document(doc_folder)
    doc = dataclasses.replace(doc, outline=())
    assert "1 of 1 objects have a link" in _trace_text(doc, _req("PARENT-42", "x"))


def test_pdf_passes_parents_through(doc_folder: Path, monkeypatch):
    seen = _capture_typeset(monkeypatch)
    pdf(
        load_document(doc_folder),
        parents={"PARENT": _parent_doc(_req("PARENT-42", "a"))},
    )
    assert seen["trace"]["parents"] == [["PARENT"]]


# MELLON-PDF-SRS blind tests
import collections  # noqa: E402

from tests.pdf_support import (  # noqa: E402
    FIGURES_WRITE_EMPTY_FILES,
    Pdf,
    _attrs_repo,
    _body,
    _broken_parent_repo,
    _check_default_attributes,
    _check_names_unloaded_parent,
    _figure_repo,
    _object_text,
    git_commit_all,
    heading,
    horizontal_rules,
    id_positions,
    make_program,
    mcp_calls,
    mcp_export,
    obj,
    short,
    squash,
    strip_page_numbers,
    write_doc,
)


A4_W, A4_H = 595.28, 841.89


def header_texts(pdf: Pdf, index: int) -> list[str]:
    """The text in the header of page `index`: above the topmost long rule in
    the top quarter of the page, or else within 30 pt of the topmost text."""
    frags = pdf.fragments(index)
    if not frags:
        return []
    height = float(pdf.pages[index].mediabox.height)
    rules = [r for r in horizontal_rules(pdf, index) if r[2] > 0.75 * height]
    limit = max(r[2] for r in rules) if rules else max(y for _, _, y in frags) - 30
    return [t.strip() for t, _, y in frags if y > limit]


def words(text: str) -> collections.Counter:
    return collections.Counter(text.split())


def test_pdf_srs_73_placeholder_when_the_figure_program_writes_an_empty_file(tmp_path):
    """MELLON-PDF-SRS-73 and -75 (test case of MELLON-PDF-SRS-58): a figure the
    figure program can't draw (it writes an empty figure PDF) is shown as a
    placeholder that names the figure's file and says it isn't drawn."""
    root = _figure_repo(tmp_path / "repo")
    env = {"MELLON_DRAWIO": str(make_program(tmp_path / "fig", "drawio", FIGURES_WRITE_EMPTY_FILES))}
    out = tmp_path / "out.pdf"
    res = mcp_export(root, "DOC", out, env=env)
    assert res["ok"], res
    text = Pdf(out).flat()
    match = re.search(r"DOC-1\.svg[^\]\n]{0,60}", text)
    assert match, "no placeholder names the figure's file"
    assert re.search(r"not\s+(rendered|drawn)", match.group(0), re.I), match.group(0)


# ==========================================================================
# Cover page
# ==========================================================================

COVER = dict(title="Kappa Cover Heading", author="Quinn Rhodes", date="2026-05-17")


COVER_REV = "R5.4"


@pytest.fixture(scope="module")
def cover_pdfs(tmp_path_factory):
    """One document exported with each cover field set, then with each of
    title, author, date and revision empty in turn: {case: page 1 text}."""
    root = tmp_path_factory.mktemp("cover") / "repo"
    objs = [obj("DOC-1", "Body text of the document.")]
    write_doc(root, "DOC", objs, **COVER)
    git_commit_all(root, "doc")
    cases = {
        "full": (COVER, COVER_REV),
        "title": ({**COVER, "title": ""}, COVER_REV),
        "author": ({**COVER, "author": ""}, COVER_REV),
        "date": ({**COVER, "date": ""}, COVER_REV),
        "revision": (COVER, None),
    }
    calls = []
    for case, (meta, rev) in cases.items():
        calls.append(lambda meta=meta: write_doc(root, "DOC", objs, **meta))
        calls.append(lambda: git_commit_all(root, "edit"))
        args = {"doc_id": "DOC", "out_path": str(root.parent / f"{case}.pdf")}
        if rev is not None:
            args["rev"] = rev
        calls.append(("export_document", args))
    results = mcp_calls(root, calls)
    assert all(r["ok"] for r in results), results
    # Without the commit's hash, which differs from case to case.
    return {
        case: re.sub(r"\b[0-9a-f]{10}\b", "", Pdf(root.parent / f"{case}.pdf").texts[0])
        for case in cases
    }


def test_pdf_srs_80_cover_shows_id_title_author_and_date(cover_pdfs):
    """MELLON-PDF-SRS-80: the first page is a cover page showing the document
    ID and the document's title, author and date."""
    page1 = cover_pdfs["full"]
    assert re.search(r"\bDOC\b(?!-)", page1), "no document ID on page 1"
    for field in ("title", "author", "date"):
        assert squash(COVER[field]) in squash(page1), f"page 1 doesn't show the {field}"


def _field_left_out(cover_pdfs, case: str, value: str, *, labelled: bool) -> None:
    full, empty = cover_pdfs["full"], cover_pdfs[case]
    added = words(empty) - words(full)
    assert not added, f"text shown only when the {case} is empty: {sorted(added)}"
    assert squash(value) not in squash(empty)
    if labelled:
        lines = [l.strip() for l in full.splitlines() if l.strip()]
        labels = [lines[i - 1] for i, l in enumerate(lines) if i and squash(l) == squash(value)]
        assert labels, "precondition: the field has a label line on the full cover"
        removed = words(full) - words(empty)
        for label in labels:
            for word in label.split():
                assert removed[word] >= 1, f"the {case} field's label {label!r} is still shown"


def test_pdf_srs_82_empty_title_left_out(cover_pdfs):
    """MELLON-PDF-SRS-82: when the title is empty, the cover leaves the field
    out, with no placeholder text: nothing takes the title's place."""
    _field_left_out(cover_pdfs, "title", COVER["title"], labelled=False)


def test_pdf_srs_82_empty_author_left_out(cover_pdfs):
    """MELLON-PDF-SRS-82: when the author is empty, the cover leaves out the
    author field, label and value, with no placeholder text."""
    _field_left_out(cover_pdfs, "author", COVER["author"], labelled=True)


def test_pdf_srs_82_empty_date_left_out(cover_pdfs):
    """MELLON-PDF-SRS-82: when the date is empty, the cover leaves out the date
    field, label and value, with no placeholder text."""
    _field_left_out(cover_pdfs, "date", COVER["date"], labelled=True)


def test_pdf_srs_82_empty_revision_left_out(cover_pdfs):
    """MELLON-PDF-SRS-82: when the revision to show is empty (no revision label,
    no issue), the cover leaves out the revision field, with no placeholder text."""
    _field_left_out(cover_pdfs, "revision", COVER_REV, labelled=True)


@pytest.fixture(scope="module")
def issue_cover(issue_repo, tmp_path_factory):
    out = tmp_path_factory.mktemp("issue-out") / "out.pdf"
    res = mcp_export(issue_repo, "DOC", out)
    assert res["ok"], res
    return Pdf(out).texts[0]


def test_pdf_srs_85_export_tool_without_label_shows_current_issue(issue_cover):
    """MELLON-PDF-SRS-85: with no revision label, the cover shows the
    document's current issue as the revision."""
    assert "4.2.10" in squash(issue_cover), f"current issue 4.2.10 not on the cover: {issue_cover!r}"


def test_pdf_srs_85_current_issue_is_the_highest_in_issue_order(issue_cover):
    """MELLON-PDF-SRS-85, boundary of current issue: 4.2.10 comes after 4.2.9 in
    issue order, so the cover doesn't show 4.2.9 as the revision."""
    assert not re.search(r"4\.2\.9(?![0-9])", issue_cover), issue_cover


def test_pdf_srs_85_unreachable_issue_isnt_the_current_issue(issue_cover):
    """MELLON-PDF-SRS-85, boundary of current issue: an issue tag on a commit
    the latest commit doesn't reach isn't shown."""
    assert "9.9.9" not in issue_cover, issue_cover


def test_pdf_srs_86_export_tool_shows_the_revision_label(issue_repo, tmp_path):
    """MELLON-PDF-SRS-86: given the revision label X.1, the cover shows X.1 beside
    the issue."""
    out = tmp_path / "out.pdf"
    res = mcp_export(issue_repo, "DOC", out, rev="X.1")
    assert res["ok"], res
    cover = squash(Pdf(out).texts[0])
    assert "RevisionX.1" in cover and "Issue4.2.10" in cover


# ==========================================================================
# Pages, order, headings, objects, Traceability: one structured document
# ==========================================================================

STRUCT_REV = "R7.3"


STRUCT_LONG = " ".join(f"pad{i}" for i in range(1, 1300))


STRUCT_MENTIONS = 40


STRUCT_SECTIONS = [
    ("1", "Alpha Section"),
    ("1.1", "Alpha Sub One"),
    ("1.2", "Alpha Sub Second"),
    ("2", "Beta Section"),
    ("2.1", "Beta Sub One"),
    ("2.2", "Beta Sub Second"),
    ("3", "Traceability"),
]


STRUCT_REQS = ["DOC-30", "DOC-11", "DOC-14", "DOC-5", "DOC-23", "DOC-40"]  # outline order


STRUCT_HEADINGS = ["DOC-10", "DOC-2", "DOC-12", "DOC-13", "DOC-1", "DOC-20", "DOC-22"]


@pytest.fixture(scope="module")
def struct_pdf(tmp_path_factory):
    """DOC: two level 1 headings, each with two level 2 headings, a level 3
    heading, requirements whose IDs aren't in outline order, a parent PAR whose
    outline isn't in ID order; exported with revision label R7.3."""
    root = tmp_path_factory.mktemp("struct") / "repo"
    write_doc(
        root,
        "PAR",
        [
            heading(
                "PAR-0",
                "Parent heading",
                *(obj(f"PAR-{n}", f"Parent {n} text.") for n in (6, 3, 1, 4, 2, 7)),
            )
        ],
    )
    ack = short(git_commit_all(root, "parent"))
    mentions = " ".join(f"see{i} DOC-11 and" for i in range(STRUCT_MENTIONS))
    write_doc(
        root,
        "DOC",
        [
            heading(
                "DOC-10",
                "Alpha Section",
                obj("DOC-30", "Alpha first requirement text.", links=[("PAR", "PAR-1", ack), ("PAR", "PAR-3", ack)]),
                heading("DOC-2", "Alpha Sub One", obj("DOC-11", "Alpha sub one requirement text.", links=[("PAR", "PAR-1", ack)])),
                heading("DOC-12", "Alpha Sub Second", heading("DOC-13", "Alpha Deep Third", obj("DOC-14", "Deep requirement text."))),
            ),
            heading(
                "DOC-1",
                "Beta Section",
                heading("DOC-20", "Beta Sub One", obj("DOC-5", STRUCT_LONG, links=[("PAR", "PAR-4", ack)])),
                heading(
                    "DOC-22",
                    "Beta Sub Second",
                    obj("DOC-23", "Beta sub second requirement text."),
                    obj("DOC-40", mentions),
                ),
            ),
        ],
        parents=("PAR",),
    )
    git_commit_all(root, "doc")
    out = root.parent / "struct.pdf"
    res = mcp_export(root, "DOC", out, rev=STRUCT_REV)
    assert res["ok"], res
    return Pdf(out)


def _section_line(num: str, title: str) -> re.Pattern:
    return re.compile(rf"^{re.escape(num)}\.?{re.escape(squash(title))}$")


def _section_page(pdf: Pdf, num: str, title: str) -> int | None:
    """1-based number of the first page after the contents whose text has the
    section's title line."""
    pattern = _section_line(num, title)
    for index in range(2, len(pdf.texts)):
        if any(pattern.match(squash(line)) for line in pdf.texts[index].splitlines()):
            return index + 1
    return None


def test_pdf_srs_98_pages_are_a4_portrait(struct_pdf):
    """MELLON-PDF-SRS-98: each page of the exported PDF is A4 portrait,
    595.28 by 841.89 points."""
    assert len(struct_pdf.pages) >= 3
    for index, page in enumerate(struct_pdf.pages, 1):
        width, height = float(page.mediabox.width), float(page.mediabox.height)
        if page.rotation % 180:
            width, height = height, width
        assert abs(width - A4_W) < 0.5 and abs(height - A4_H) < 0.5, f"page {index} is {width} x {height}"


def test_pdf_srs_99_contents_after_cover_lists_sections_with_pages(struct_pdf):
    """MELLON-PDF-SRS-99: after the cover page comes a table of contents that
    lists each numbered section of the top two levels, the Traceability section
    included, with the page the section starts on."""
    contents = [squash(line) for line in struct_pdf.texts[1].splitlines()]
    for num, title in STRUCT_SECTIONS:
        page = _section_page(struct_pdf, num, title)
        assert page is not None, f"precondition: section {num} {title} isn't in the body"
        entry = re.compile(rf"^{re.escape(num)}\.?{re.escape(squash(title))}\.*(\d+)$")
        found = [m for m in map(entry.match, contents) if m]
        assert found, f"the contents page doesn't list {num} {title}"
        assert int(found[0].group(1)) == page, f"{num} {title}: listed on page {found[0].group(1)}, starts on {page}"


def _bookmarks(pdf: Pdf):
    flat = []

    def walk(items):
        for item in items:
            if isinstance(item, list):
                walk(item)
            else:
                flat.append((item.title, pdf.reader.get_destination_page_number(item) + 1))

    walk(pdf.reader.outline)
    return flat


def test_pdf_srs_100_bookmark_for_each_contents_entry(struct_pdf):
    """MELLON-PDF-SRS-100: the exported PDF has a bookmark for each section the
    table of contents lists, opening the page the section starts on."""
    marks = [(re.sub(r"^[\d.]+", "", squash(t)), page) for t, page in _bookmarks(struct_pdf)]
    for num, title in STRUCT_SECTIONS:
        page = _section_page(struct_pdf, num, title)
        assert (squash(title), page) in marks, f"no bookmark for {num} {title} on page {page}: {marks}"


def test_pdf_srs_101_header_shows_id_title_revision_and_date(struct_pdf):
    """MELLON-PDF-SRS-101: each page after the cover shows in its header the
    document ID, the title, the revision the cover shows and the date."""
    assert STRUCT_REV in squash(struct_pdf.texts[0]), "precondition: the cover shows the revision"
    for index in range(1, len(struct_pdf.pages)):
        header = " ".join(header_texts(struct_pdf, index))
        assert re.search(r"\bDOC\b(?!-)", header), f"page {index + 1}: no document ID in {header!r}"
        assert squash("Blind Title").lower() in squash(header).lower(), f"page {index + 1}: no title in {header!r}"
        assert STRUCT_REV in squash(header), f"page {index + 1}: no revision in {header!r}"
        assert "2026-03-14" in header, f"page {index + 1}: no date in {header!r}"


def test_pdf_srs_105_search_finds_each_place_an_id_is_shown(struct_pdf):
    """MELLON-PDF-SRS-105: a search for an object ID finds each place the PDF
    shows it: DOC-11's own entry, its Traceability row, and the 40 places a
    description names it (some at a line end)."""
    text = " ".join(struct_pdf.texts)
    text = re.sub(r"\s+", " ", text)
    expected = STRUCT_MENTIONS + 2
    assert len(id_positions(text, "DOC-11")) == expected, (
        f"search finds DOC-11 {len(id_positions(text, 'DOC-11'))} times, the PDF shows it {expected} times"
    )


def test_pdf_srs_109_objects_in_outline_order(struct_pdf):
    """MELLON-PDF-SRS-109: the objects are shown in outline order, each object
    before its sub-objects, not in object ID order."""
    body = _body(struct_pdf)
    trace = body.find("Traceability")
    body = body[: trace if trace > 0 else len(body)]
    markers = [
        "AlphaSection",
        "DOC-30",
        "AlphaSubOne",
        "DOC-11",
        "AlphaSubSecond",
        "AlphaDeepThird",
        "DOC-14",
        "BetaSection",
        "BetaSubOne",
        "DOC-5",
        "BetaSubSecond",
        "DOC-23",
        "DOC-40",
    ]
    positions = []
    for m in markers:
        found = id_positions(body, m) if m.startswith("DOC-") else [body.find(m)]
        assert found and found[0] >= 0, f"{m} isn't shown"
        positions.append(found[0])
    assert positions == sorted(positions), [m for _, m in sorted(zip(positions, markers))]


GEN_WORDS = [
    "alder", "birch", "cedar", "hazel", "larch", "maple", "olive", "rowan", "sumac", "holly",
    "aspen", "elder", "pecan", "mango", "lemon", "guava", "acorn", "briar", "clove", "daisy",
]


def _generated_outline(seed: int):
    """A seeded random outline of headings (under headings only, up to level 3)
    and requirements (nested up to 2 deep), with shuffled object numbers.
    Returns (outline, markers in outline order, {heading title: number})."""
    import random

    rng = random.Random(seed)
    numbers = list(range(1, 201))
    rng.shuffle(numbers)
    headings = [0]
    words = iter(rng.sample(GEN_WORDS, len(GEN_WORDS)))
    markers: list[str] = []
    expected: dict[str, str] = {}

    def requirement(depth: int) -> dict:
        oid = f"DOC-{numbers.pop()}"
        markers.append(oid)
        kids = [requirement(depth + 1) for _ in range(rng.randint(0, 1))] if depth < 2 else []
        return obj(oid, f"Body text {len(markers)}.", children=tuple(kids))

    def section(level: int, number: str) -> dict:
        title = f"Part {next(words)}"
        oid = f"DOC-{numbers.pop()}"
        headings[0] += 1
        markers.append(squash(title))
        if level <= 2:
            expected[title] = number
        kids, sub = [], 0
        for _ in range(rng.randint(1, 3)):
            if level < 3 and rng.random() < 0.5 and headings[0] < 15:
                sub += 1
                kids.append(section(level + 1, f"{number}.{sub}"))
            else:
                kids.append(requirement(0))
        return heading(oid, title, *kids)

    outline = []
    top = 0
    for _ in range(3):
        if rng.random() < 0.25:
            outline.append(requirement(0))
        top += 1
        outline.append(section(1, str(top)))
    return outline, markers, expected


@pytest.fixture(scope="module", params=[11, 22, 33], ids=["seed11", "seed22", "seed33"])
def generated_pdf(request, tmp_path_factory):
    outline, markers, expected = _generated_outline(request.param)
    root = tmp_path_factory.mktemp(f"generated{request.param}") / "repo"
    write_doc(root, "DOC", outline)
    git_commit_all(root, "doc")
    out = root.parent / "generated.pdf"
    res = mcp_export(root, "DOC", out)
    assert res["ok"], res
    return Pdf(out), markers, expected


def test_pdf_srs_109_generated_outlines_shown_in_outline_order(generated_pdf):
    """MELLON-PDF-SRS-109 (T11): for seeded random outlines, with object numbers
    shuffled, each object is shown in outline order, before its sub-objects."""
    pdf, markers, _ = generated_pdf
    body = _body(pdf)
    positions = []
    for m in markers:
        found = id_positions(body, m) if m.startswith("DOC-") else [body.find(m)]
        assert found and found[0] >= 0, f"{m} isn't shown"
        positions.append(found[0])
    assert positions == sorted(positions), [m for _, m in sorted(zip(positions, markers))]


def test_pdf_srs_114_generated_outlines_number_top_two_heading_levels(generated_pdf):
    """MELLON-PDF-SRS-114 (T11): for seeded random outlines, the headings of the
    top two outline levels are numbered in outline order, 1, 2 at the top level
    and k.1, k.2 under heading k; objects that aren't headings take no number."""
    pdf, markers, expected = generated_pdf
    for title, number in expected.items():
        assert _section_page(pdf, number, title), f"heading {title!r} isn't numbered {number}"
    numbered = re.compile(r"^\d+(\.\d+)*\.?\s")
    for line in (l.strip() for t in pdf.texts[2:] for l in t.splitlines()):
        for oid in (m for m in markers if m.startswith("DOC-")):
            if id_positions(line, oid):
                assert not numbered.match(line), f"{oid} is numbered: {line!r}"


def test_pdf_srs_114_top_two_heading_levels_numbered(struct_pdf):
    """MELLON-PDF-SRS-114: the headings of the top two outline levels are
    numbered in outline order 1, 1.1, 1.2, 2, 2.1, 2.2."""
    for num, title in STRUCT_SECTIONS[:-1]:
        assert _section_page(struct_pdf, num, title), f"no heading {num} {title}"


def test_pdf_srs_114_objects_other_than_headings_have_no_number(struct_pdf):
    """MELLON-PDF-SRS-114: an object that isn't a heading gets no number."""
    numbered = re.compile(r"^\d+(\.\d+)*\.?\s")
    starts = {"DOC-30": "Alpha first", "DOC-11": "Alpha sub one", "DOC-14": "Deep requirement", "DOC-23": "Beta sub second"}
    lines = [l.strip() for t in struct_pdf.texts[2:] for l in t.splitlines()]
    trace = next(i for i, l in enumerate(lines) if squash(l).endswith("Traceability"))
    for line in lines[:trace]:
        for oid, start in starts.items():
            if id_positions(line, oid) or start in line:
                assert not numbered.match(line), f"{oid} is numbered: {line!r}"


def test_pdf_srs_119_object_id_above_description(struct_pdf):
    """MELLON-PDF-SRS-119: an object that isn't a heading is shown with its ID
    above its description."""
    for oid, start in (("DOC-30", "Alpha first"), ("DOC-23", "Beta sub second")):
        index = struct_pdf.page_of(start, 2)
        assert index is not None
        frags = struct_pdf.fragments(index)
        id_y = [y for t, _, y in frags if id_positions(t, oid)]
        desc_y = [y for t, _, y in frags if start in t]
        assert id_y and desc_y, f"{oid}: ID or description not found on page {index + 1}"
        assert max(id_y) > max(desc_y), f"{oid}: the ID isn't above the description"


def pdf_trace_section(pdf: Pdf) -> str:
    text = squash(strip_page_numbers("\n".join(pdf.texts[2:])))
    starts = [m.end() for m in re.finditer(r"3\.?Traceability", text)]
    assert starts, "no Traceability section"
    return text[starts[0] :]


def test_pdf_srs_161_traceability_last_numbered_section_on_a_new_page(struct_pdf):
    """MELLON-PDF-SRS-161: a document with a parent ends with a numbered
    Traceability section that starts on a new page."""
    page = _section_page(struct_pdf, "3", "Traceability")
    assert page is not None, "no numbered Traceability section"
    index = page - 1
    frags = struct_pdf.fragments(index)
    title_y = max(y for t, _, y in frags if "Traceability" in squash(t))
    header = set(header_texts(struct_pdf, index))
    above = [t.strip() for t, _, y in frags if y > title_y + 1 and t.strip() not in header]
    assert not [t for t in above if not re.fullmatch(r"3\.?", t)], f"text above the section title: {above}"
    after = pdf_trace_section(struct_pdf)
    for _, title in STRUCT_SECTIONS[:-1]:
        assert squash(title) not in after, f"section {title} comes after Traceability"
    for start in ("Alphafirst", "Deeprequirement", "Betasubsecond", "pad1pad2"):
        assert start not in after, f"object text {start} comes after Traceability"


def test_pdf_srs_167_rows_in_outline_order_with_each_parent_id(struct_pdf):
    """MELLON-PDF-SRS-167: the Traceability section lists each object other than
    a heading, in outline order, with the IDs of the parent objects it links
    to (both of two), or 'none'."""
    section = pdf_trace_section(struct_pdf)
    rows = [id_positions(section, oid) for oid in STRUCT_REQS]
    assert all(rows), f"objects missing from the list: {[o for o, r in zip(STRUCT_REQS, rows) if not r]}"
    starts = [r[0] for r in rows]
    assert starts == sorted(starts), "rows aren't in outline order"
    for oid in STRUCT_HEADINGS:
        assert not id_positions(section, oid), f"heading {oid} is listed"
    row = dict(zip(STRUCT_REQS, [section[a:b] for a, b in zip(starts, starts[1:] + [len(section)])]))
    assert id_positions(row["DOC-30"], "PAR-1") and id_positions(row["DOC-30"], "PAR-3"), row["DOC-30"]
    assert "none" in row["DOC-14"].lower(), row["DOC-14"]
    assert "none" in row["DOC-23"].lower(), row["DOC-23"]


def test_pdf_srs_170_uncovered_parent_objects_in_parent_outline_order(struct_pdf):
    """MELLON-PDF-SRS-170: the uncovered objects of the parent are listed in the
    parent's outline order (PAR-6, PAR-2, PAR-7), not in ID order."""
    section = pdf_trace_section(struct_pdf)
    found = {oid: id_positions(section, oid) for oid in ("PAR-6", "PAR-2", "PAR-7")}
    assert all(len(p) == 1 for p in found.values()), found
    order = sorted(found, key=lambda oid: found[oid][0])
    assert order == ["PAR-6", "PAR-2", "PAR-7"], order


@pytest.fixture(scope="module")
def attrs_pdfs(tmp_path_factory):
    """The attributes document exported with no attribute list and with ['rationale']."""
    root = _attrs_repo(tmp_path_factory.mktemp("attrs") / "repo")
    default, rationale = root.parent / "default.pdf", root.parent / "rationale.pdf"
    results = mcp_calls(
        root,
        [
            ("export_document", {"doc_id": "DOC", "out_path": str(default)}),
            ("export_document", {"doc_id": "DOC", "out_path": str(rationale), "attrs": ["rationale"]}),
        ],
    )
    assert all(r["ok"] for r in results), results
    return {"default": Pdf(default), "rationale": Pdf(rationale)}


def test_pdf_srs_125_export_tool_default_attributes(attrs_pdfs):
    """MELLON-PDF-SRS-125: with no attribute list, the export tool's PDF shows
    the attributes type, status, priority and verification-method, in that
    order, and no other (not rationale, not req-type)."""
    _check_default_attributes(attrs_pdfs["default"])


def test_pdf_srs_122_attribute_without_value_left_out(attrs_pdfs):
    """MELLON-PDF-SRS-122: below the description, the PDF shows each chosen
    attribute the object has a value for (type, status), and leaves out one it
    has no value for (priority, verification-method: no label, no empty value)."""
    pdf = attrs_pdfs["default"]
    part = _object_text(pdf, "DOC-2", None)
    desc = part.find("Secondobjectwords.")
    assert desc >= 0
    after = part[desc:]
    assert "Requirement" in after and "StatApproved" in after, f"type or status not shown below: {after!r}"
    assert "priority" not in part.lower(), "a priority label is shown for an object without a priority"
    assert "verification" not in part.lower(), "a verification-method label is shown without a value"
    index = pdf.page_of("Second object words.", 2)
    frags = pdf.fragments(index)
    desc_y = max(y for t, _, y in frags if "Second object" in t)
    status_y = [y for t, _, y in frags if "StatApproved" in t]
    assert status_y and max(status_y) < desc_y, "status isn't below the description"


def test_pdf_srs_126_export_tool_shows_only_the_listed_attributes(attrs_pdfs):
    """MELLON-PDF-SRS-126: given the list ['rationale'], the PDF shows rationale
    and none of the object's other attributes."""
    part = _object_text(attrs_pdfs["rationale"], "DOC-1", "DOC-2")
    assert "RatUnique" in part, "rationale isn't shown"
    for name, value in (("status", "StatDraft"), ("priority", "PrioHigh"), ("verification", "VmTest"), ("req-type", "RtFunctional")):
        assert value not in part and name not in part.lower(), f"{name} is shown"
    assert not re.search(r"type(?!-)", part.lower().replace("req-type", "")), "type is shown"


# ==========================================================================
# Text
# ==========================================================================

CHAR_CASES = {
    "abcd": "abcd",
    "efgh": "efgh",
    "ijkl": "ijkl",
    "mnop": "mnop",
    "qrst": "qrst",
    "uvwx": "uvwx",
    "yz": "yzyz",
    "ABCD": "ABCD",
    "EFGH": "EFGH",
    "IJKL": "IJKL",
    "MNOP": "MNOP",
    "QRST": "QRST",
    "UVWX": "UVWX",
    "YZ": "YZYZ",
    "digits-0123": "0123",
    "digits-4567": "4567",
    "digits-89": "8989",
    "underscore": "k_k",
    "less-than": "k<k",
    "greater-than": "k>k",
    "percent": "k%k",
    "ampersand": "k&k",
    "tilde": "k~k",
    "at": "k@k",
    "equals": "k=k",
    "open-paren": "k(k",
    "close-paren": "k)k",
    "slash": "k/k",
    "colon": "k:k",
    "semicolon": "k;k",
    "comma": "k,k",
    "full-stop": "k.k",
    "exclamation": "k!k",
    "single-hyphen": "k-k",
}


@pytest.fixture(scope="module")
def chars_text(tmp_path_factory):
    """Squashed text between the markers of a description holding each
    character of MELLON-PDF-SRS-135."""
    root = tmp_path_factory.mktemp("chars") / "repo"
    desc = "BEGINMARK " + " ".join(CHAR_CASES.values()) + " ENDMARK"
    write_doc(root, "DOC", [obj("DOC-1", desc)])
    git_commit_all(root, "doc")
    out = root.parent / "chars.pdf"
    res = mcp_export(root, "DOC", out)
    assert res["ok"], res
    text = squash(Pdf(out).text)
    start, end = text.find("BEGINMARK"), text.find("ENDMARK")
    assert 0 <= start < end, "the description's markers aren't shown"
    return text[start + len("BEGINMARK") : end]


@pytest.mark.parametrize("case", list(CHAR_CASES), ids=list(CHAR_CASES))
def test_pdf_srs_135_character_shown_as_held(chars_text, case):
    """MELLON-PDF-SRS-135: in a description, the PDF shows each ASCII letter and
    digit, each of _ < > % & ~ @ = ( ) / : ; , . ! and a single hyphen as the
    document holds the character."""
    token = CHAR_CASES[case]
    assert token in chars_text, f"{token!r} isn't shown as held: {chars_text!r}"


def test_pdf_srs_135_description_shown_character_for_character(chars_text):
    """MELLON-PDF-SRS-135: the whole description, whitespace aside, is shown
    character for character as held."""
    assert chars_text == squash(" ".join(CHAR_CASES.values()))


@pytest.mark.parametrize("start", ["[", "*"], ids=["bracket", "star"])
def test_pdf_srs_135_letters_after_a_line_starting_with_bracket_or_star(tmp_path, start):
    """MELLON-PDF-SRS-135 (rationale CF-P24): a description line that starts with
    [ or * after a line break still shows its letters and digits as held."""
    root = tmp_path / "repo"
    write_doc(root, "DOC", [obj("DOC-1", f"First line here\n{start}Second line 42 here\nThird line")])
    git_commit_all(root, "doc")
    out = tmp_path / "out.pdf"
    res = mcp_export(root, "DOC", out)
    assert res["ok"], res
    text = squash(Pdf(out).text)
    for part in ("Firstlinehere", "Secondline42here", "Thirdline"):
        assert part in text, f"{part!r} isn't shown"


# ==========================================================================
# Tables
# ==========================================================================

TABLE_HEADER_ROWS = [(True, ["HdrOneA", "HdrOneB"]), (True, ["HdrSecA", "HdrSecB"])]


TABLE_BODY_ROWS = [(False, [f"B{i:03d}a", f"B{i:03d}b"]) for i in range(1, 81)]


SPLIT_BODY_ROWS = [(False, [f"S{i:03d}a", f"S{i:03d}b"]) for i in range(1, 81)]


@pytest.fixture(scope="module")
def tables_pdf(tmp_path_factory):
    root = tmp_path_factory.mktemp("tables") / "repo"
    grid = [(False, [f"R{r}C{c}" for c in (1, 2, 3)]) for r in (1, 2, 3)]

    def one_column(align, digit):
        return {"cols": (align,), "rows": [(False, [digit]), (False, [digit * 8])]}

    write_doc(
        root,
        "DOC",
        [
            obj("DOC-1", "Grid caption", type="Table", table={"cols": ("left", "left", "left"), "rows": grid}),
            obj("DOC-2", "Left caption", type="Table", table=one_column("left", "1")),
            obj("DOC-3", "Centre caption", type="Table", table=one_column("center", "2")),
            obj("DOC-4", "Right caption", type="Table", table=one_column("right", "3")),
            obj("DOC-5", "Long caption", type="Table", table={"cols": ("left", "left"), "rows": TABLE_HEADER_ROWS + TABLE_BODY_ROWS}),
            obj(
                "DOC-6",
                "Split caption",
                type="Table",
                table={
                    "cols": ("left", "left"),
                    "rows": [(True, ["LeadA", "LeadB"]), (False, ["MidA", "MidB"]), (True, ["LaterA", "LaterB"])] + SPLIT_BODY_ROWS,
                },
            ),
        ],
    )
    git_commit_all(root, "doc")
    out = root.parent / "tables.pdf"
    res = mcp_export(root, "DOC", out)
    assert res["ok"], res
    return Pdf(out)


def test_pdf_srs_141_table_rows_and_cells_in_table_order(tables_pdf):
    """MELLON-PDF-SRS-141: an object's table is shown with each of its rows and
    cells, in the table's order (row by row)."""
    body = _body(tables_pdf)
    cells = [f"R{r}C{c}" for r in (1, 2, 3) for c in (1, 2, 3)]
    positions = [body.find(c) for c in cells]
    assert all(p >= 0 for p in positions), [c for c, p in zip(cells, positions) if p < 0]
    assert positions == sorted(positions), "the cells aren't in the table's order"


def _column_offset(pdf: Pdf, digit: str) -> float:
    """x of the one-digit cell minus x of the eight-digit cell of a one-column table."""
    for index in range(2, len(pdf.pages)):
        frags = pdf.fragments(index)
        narrow = [x for t, x, _ in frags if t.strip() == digit]
        wide = [x for t, x, _ in frags if t.strip() == digit * 8]
        if narrow and wide:
            return narrow[0] - wide[0]
    raise AssertionError(f"the {digit} table isn't shown")


def test_pdf_srs_146_cells_aligned_as_the_column_says(tables_pdf):
    """MELLON-PDF-SRS-146: cells are aligned as their column's alignment says.
    In one-column tables of a 1-digit and an 8-digit cell, the narrow cell starts
    where the wide one does (left), 3.5 digits in (centre), 7 digits in (right)."""
    left, centre, right = (_column_offset(tables_pdf, d) for d in "123")
    assert abs(left) < 0.5, f"left column: narrow cell starts {left:.1f} pt from the wide one"
    assert right > 5, f"right column: narrow cell starts {right:.1f} pt from the wide one"
    assert abs(centre / right - 0.5) < 0.1, f"centre column offset {centre:.1f} pt, right {right:.1f} pt"


def _continuation_pages(pdf: Pdf, body_prefix: str):
    """For each page after the first that shows body rows starting with
    `body_prefix`: (page index, fragments)."""
    pages = []
    for index in range(2, len(pdf.pages)):
        frags = pdf.fragments(index)
        if any(re.match(rf"{body_prefix}\d{{3}}a", t.strip()) for t, _, _ in frags):
            pages.append((index, frags))
    return pages[1:]


def test_pdf_srs_147_leading_header_rows_repeat_on_each_page(tables_pdf):
    """MELLON-PDF-SRS-147: a table's leading header rows are repeated at the top
    of each page the table continues onto (2 header rows, 80 body rows)."""
    pages = _continuation_pages(tables_pdf, "B")
    assert pages, "precondition: the table continues onto another page"
    for index, frags in pages:
        first_body = max(y for t, _, y in frags if re.match(r"B\d{3}a", t.strip()))
        for header in ("HdrOneA", "HdrSecA"):
            ys = [y for t, _, y in frags if header in squash(t)]
            assert ys and max(ys) > first_body, f"page {index + 1}: header row {header} isn't above the rows"


def test_pdf_srs_147_leading_header_row_repeats_when_a_body_row_follows_it(tables_pdf):
    """MELLON-PDF-SRS-147: with rows header, body, header, then 80 body rows, the
    leading header row is repeated at the top of each page the table continues
    onto."""
    pages = _continuation_pages(tables_pdf, "S")
    assert pages, "precondition: the table continues onto another page"
    for index, frags in pages:
        first_body = max(y for t, _, y in frags if re.match(r"S\d{3}a", t.strip()))
        ys = [y for t, _, y in frags if "LeadA" in squash(t)]
        assert ys and max(ys) > first_body, f"page {index + 1}: the leading header row isn't repeated"


# ==========================================================================
# Traceability section
# ==========================================================================


@pytest.fixture(scope="module")
def two_parents_section(tmp_path_factory):
    """DOC with parents UPA (3 objects) and UPB (5 objects): DOC-1 -> UPA-1,
    DOC-2 -> UPB-1, DOC-3 -> UPA-2 and UPB-1, DOC-4 none, DOC-0 a heading."""
    root = tmp_path_factory.mktemp("parents") / "repo"
    write_doc(root, "UPA", [obj(f"UPA-{n}", f"Upper a {n}.") for n in (1, 2, 3)])
    write_doc(root, "UPB", [obj(f"UPB-{n}", f"Upper b {n}.") for n in (1, 2, 3, 4, 5)])
    ack = short(git_commit_all(root, "parents"))
    write_doc(
        root,
        "DOC",
        [
            heading(
                "DOC-0",
                "Only Section",
                obj("DOC-1", "Links to a.", links=[("UPA", "UPA-1", ack)]),
                obj("DOC-2", "Links to b.", links=[("UPB", "UPB-1", ack)]),
                obj("DOC-3", "Links to both.", links=[("UPA", "UPA-2", ack), ("UPB", "UPB-1", ack)]),
                obj("DOC-4", "Links nowhere."),
            )
        ],
        parents=("UPA", "UPB"),
    )
    git_commit_all(root, "doc")
    out = root.parent / "parents.pdf"
    res = mcp_export(root, "DOC", out)
    assert res["ok"], res
    pdf = Pdf(out)
    lines = strip_page_numbers("\n".join(pdf.texts[2:])).splitlines()
    start = next(i for i, l in enumerate(lines) if squash(l).endswith("Traceability"))
    return lines[start:]


def test_pdf_srs_163_outgoing_coverage_counts_an_object_once(two_parents_section):
    """MELLON-PDF-SRS-163: the Traceability section states the direct outgoing
    coverage by the parents: 3 of the 4 counted objects (DOC-3, linked to both
    parents, counts once; the heading isn't counted)."""
    text = " ".join(two_parents_section)
    assert re.search(r"(?<![\d.])3 of 4(?![\d])", text), text
    assert not re.search(r"(?<![\d.])4 of [45](?![\d])", text), text


def test_pdf_srs_164_incoming_coverage_for_each_parent(two_parents_section):
    """MELLON-PDF-SRS-164: for each parent, the Traceability section states the
    parent's direct incoming coverage by the document: UPA 2 of 3, UPB 1 of 5."""
    for parent, count in (("UPA", "2 of 3"), ("UPB", "1 of 5")):
        lines = [l for l in two_parents_section if re.search(rf"\b{parent}\b(?!-)", l) and count in l]
        assert lines, f"no line states {parent}: {count}: {two_parents_section}"


def test_pdf_srs_172_export_tool_names_a_parent_that_didnt_load(tmp_path):
    """MELLON-PDF-SRS-172: if a parent document has a load error, the export
    succeeds and the Traceability section names the parent and states that it
    didn't load (export tool)."""
    root = _broken_parent_repo(tmp_path / "repo")
    out = tmp_path / "out.pdf"
    res = mcp_export(root, "DOC", out)
    assert res["ok"], res
    _check_names_unloaded_parent(Pdf(out))


# --- what the PDF says about the document's state -----------------------------


def _status(**fields) -> export.ExportStatus:
    return export.ExportStatus(**{"commit": "0123456789", **fields})


def test_cover_shows_issue_date_revision_and_commit(doc_folder: Path):
    doc = load_document(doc_folder)
    status = _status(issue="2.1", issue_date="2026-02-03")
    cover, _, body = _pages(pdf(doc, rev="Draft B", status=status))
    cover = " ".join(cover.split())
    assert "Issue 2.1 Issue date 2026-02-03 Revision Draft B" in cover
    assert "Commit 0123456789" in cover
    assert "Before you rely" not in cover  # nothing to say
    header = " ".join(body.split("\n")[:3])
    assert "Issue 2.1" in header and "Rev. Draft B" in header


def test_cover_says_when_there_is_no_issue_or_commit(doc_folder: Path):
    cover = _pages(pdf(load_document(doc_folder), status=export.ExportStatus()))[0]
    assert "No issue" in cover and "No commit" in cover
    assert "Issue date" not in cover


def test_cover_and_headers_mark_a_draft(doc_folder: Path):
    status = _status(
        issue="3", changed_since_issue=True, uncommitted=True,
        uncommitted_parents=("SYS", "HAZ"), validation_errors=1,
        link_states={
            ("DOC-1", "SYS", "SYS-1"): "suspect",
            ("DOC-1", "SYS", "SYS-2"): "suspect",
            ("DOC-2", "SYS", "SYS-9"): "broken",
        },
    )
    cover, contents, *rest = _pages(pdf(load_document(doc_folder), status=status))
    cover = " ".join(cover.split())
    for said in (
        "The document has changed since issue 3.",
        "This PDF includes uncommitted changes.",
        "The Traceability section includes uncommitted changes in SYS, HAZ.",
        "Outgoing links to review: 2 suspect, 1 broken, 0 unknown.",
        "The document has 1 validation error.",
    ):
        assert said in cover
    for page in (contents, *rest):
        assert "Changed since issue 3 · Includes uncommitted changes" in " ".join(page.split())


def test_cover_says_what_could_not_be_checked():
    unknown = _status(changed_since_issue=None, uncommitted=None, uncommitted_parents=None)
    assert export.cover_notes(unknown) == [
        "Mellon couldn't check whether the document has changed since its issue, "
        "or whether the document has uncommitted changes, "
        "or whether a parent document has uncommitted changes."
    ]


def test_cover_says_when_figures_are_missing_or_cut(tmp_path, monkeypatch):
    from mellon import drawio

    folder = tmp_path / "DOC"
    (folder / "figures").mkdir(parents=True)
    pages = {"DOC-1": 1, "DOC-2": 2, "DOC-3": 1}
    objects = []
    for obj_id, n in pages.items():
        content = "&lt;mxfile&gt;" + "&lt;diagram/&gt;" * n + "&lt;/mxfile&gt;"
        (folder / "figures" / f"{obj_id}.svg").write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" content="{content}"/>'
        )
        objects.append(dataclasses.replace(
            _req(obj_id, "Text."), figure_path=f"figures/{obj_id}.svg"
        ))
    doc = _doc(*(OutlineNode(o.id) for o in objects), objects=tuple(objects))
    drawn = tmp_path / "drawn.pdf"
    drawn.write_bytes(pdf(_doc(objects=())))
    monkeypatch.setattr(drawio, "find_drawio", lambda _root: "draw.io")
    monkeypatch.setattr(drawio, "export_pdfs", lambda *_a: {0: drawn, 1: drawn})
    undrawn: list[str] = []
    cut: list[str] = []
    cover = _pages(pdf(doc, folder=folder, unrendered=undrawn, cut=cut))[0]
    assert (undrawn, cut) == (["DOC-3"], ["DOC-2"])
    assert (
        "This PDF is incomplete: 1 figure isn't drawn, and 1 figure shows only "
        "one of several pages." in " ".join(cover.split())
    )


def test_traceability_marks_links_that_are_not_ok():
    from mellon.schema import Link

    child = _doc(
        OutlineNode("DOC-1"), objects=(_req("DOC-1", "Text."),), parents=("SYS",),
        links={"DOC-1": tuple(Link("SYS", f"SYS-{n}", "satisfies", None) for n in (1, 2, 3))},
    )
    parent = _doc(objects=(), id="SYS")
    status = _status(link_states={
        ("DOC-1", "SYS", "SYS-2"): "suspect", ("DOC-1", "SYS", "SYS-3"): "broken",
    })
    text = _text(child, parents={"SYS": parent}, status=status)
    assert "SYS-1, SYS-2 (suspect), SYS-3 (broken)" in text


@pytest.mark.parametrize("rev", ["HEAD", "HEAD~1", "DOC-issue-4.2.9", "side"])
def test_export_tool_refuses_a_label_that_names_a_commit(issue_repo, tmp_path, rev):
    out = tmp_path / "out.pdf"
    res = mcp_export(issue_repo, "DOC", out, rev=rev)
    assert not res["ok"]
    assert "names a commit" in res["error"]
    assert not out.exists()


def test_export_tool_returns_the_issue_and_the_cover_notes(issue_repo, tmp_path):
    res = mcp_export(issue_repo, "DOC", tmp_path / "out.pdf", rev="X.1")
    assert (res["issue"], res["rev"], res["cover_notes"]) == ("4.2.10", "X.1", [])
