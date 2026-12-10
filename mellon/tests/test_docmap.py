"""Tests for `mellon.docmap`: what the document map shows and where."""

from __future__ import annotations

import random
import time
from itertools import pairwise
from pathlib import Path

import pytest

from mellon import editor
from mellon.docmap import (
    DocumentMap,
    Geometry,
    MapBox,
    MapLine,
    build_map,
    layout,
)
from mellon.repo import load_all
from mellon.schema import Link
from mellon.suspects import LinkState, LinkStatus

# --- helpers ------------------------------------------------------------------


def _map(parents: dict[str, tuple[str, ...]]) -> DocumentMap:
    """A map from `{doc: parents}` alone, rows computed as build_map does."""
    from mellon.docmap import _rows

    rows = _rows(parents)
    boxes = tuple(
        MapBox(d, d, "", "", (), rows[d], tuple(parents[d])) for d in sorted(parents)
    )
    lines = tuple(
        MapLine(c, p, (), 0, 0, 0) for c in sorted(parents) for p in sorted(parents[c])
    )
    return DocumentMap(boxes=boxes, lines=lines)


def _gap_segments(lay):
    """(upper row, line, x at the lower end, x at the upper end) for every
    piece of line that crosses the gap between two rows."""
    tops = lay.row_tops
    out = []
    for ln in lay.lines:
        pts = ln.points
        for i in range(0, len(pts) - 1, 2):
            (x0, y0), (x1, _y1) = pts[i], pts[i + 1]
            row = tops.index(y0)
            out.append((row - 1, ln, x0, x1))
    return out


def _crossings(lay) -> int:
    segs = _gap_segments(lay)
    n = 0
    for i, (r1, _l1, a1, b1) in enumerate(segs):
        for r2, _l2, a2, b2 in segs[i + 1:]:
            if r1 == r2 and (a1 - a2) * (b1 - b2) < 0:
                n += 1
    return n


def _random_forest(seed: int, n: int = 40) -> dict[str, tuple[str, ...]]:
    rng = random.Random(seed)
    parents: dict[str, tuple[str, ...]] = {}
    for i in range(n):
        doc = f"D{i:02d}"
        earlier = list(parents)
        parents[doc] = (rng.choice(earlier),) if earlier and rng.random() < 0.8 else ()
    return parents


def _random_dag(seed: int, n: int = 50) -> dict[str, tuple[str, ...]]:
    rng = random.Random(seed)
    parents: dict[str, tuple[str, ...]] = {}
    for i in range(n):
        doc = f"D{i:02d}"
        earlier = list(parents)
        k = rng.choice([0, 1, 1, 1, 2, 3]) if earlier else 0
        parents[doc] = tuple(sorted(rng.sample(earlier, min(k, len(earlier)))))
    return parents


@pytest.fixture
def map_repo(tmp_path: Path) -> Path:
    """SYS <- SW <- TEST, SYS <- HW (in a folder), plus a lone NOTES."""
    root = tmp_path
    sys_ = editor.create_document(root, "SYS", title="System")
    for text in ("Heading", "one", "two", "three", "four"):
        editor.create_object(sys_, description=text)
    editor.set_attribute(sys_, "SYS-0", "type", "Heading")
    for i in (1, 2, 3, 4):
        editor.set_attribute(sys_, f"SYS-{i}", "type", "Information")
    sw = editor.create_document(root, "SW", title="Software", parents=["SYS"])
    for text in ("a", "b"):
        editor.create_object(sw, description=text)
        editor.set_attribute(sw, f"SW-{'ab'.index(text)}", "type", "Information")
    editor.add_link(sw, "SW-0", "SYS", "SYS-1", "satisfies")
    editor.add_link(sw, "SW-0", "SYS", "SYS-2", "satisfies")
    editor.add_link(sw, "SW-1", "SYS", "SYS-2", "refines")
    test = editor.create_document(root, "TEST", title="Tests", parents=["SW", "NOPE"])
    editor.create_object(test, description="t")
    editor.set_attribute(test, "TEST-0", "type", "Note")
    editor.create_document(root, "HW", title="Hardware", parents=["SYS"], folder="Boards/Main")
    editor.create_document(root, "NOTES", title="Notes")
    return root


def _status(target_doc: str, state: LinkState) -> LinkStatus:
    link = Link(type="satisfies", target_doc=target_doc, target_id=f"{target_doc}-1", ack=None)
    return LinkStatus("X-0", link, state, "abc1234", "")


# --- content ------------------------------------------------------------------


def test_build_map_has_a_box_per_document_with_counts(map_repo: Path):
    m = build_map(map_repo, load_all(map_repo))
    assert [b.doc_id for b in m.boxes] == ["HW", "NOTES", "SW", "SYS", "TEST"]
    sys_ = m.box("SYS")
    assert sys_.title == "System"
    assert sys_.object_counts == (("Information", 4), ("Heading", 1))
    assert m.box("HW").folder == "Boards/Main"
    assert m.box("SYS").folder == ""
    assert sys_.suspect is None  # no scan given


def test_rows_follow_the_lowest_parent(map_repo: Path):
    m = build_map(map_repo, load_all(map_repo))
    rows = {b.doc_id: b.row for b in m.boxes}
    assert rows == {"SYS": 0, "NOTES": 0, "SW": 1, "HW": 1, "TEST": 2}
    # A parent missing from the repository is no parent on the map.
    assert m.box("TEST").parents == ("SW",)
    assert m.rows == 3


def test_a_document_below_two_parents_sits_under_the_lower_one():
    m = _map({"A": (), "B": ("A",), "C": ("B",), "D": ("A", "C")})
    assert {b.doc_id: b.row for b in m.boxes} == {"A": 0, "B": 1, "C": 2, "D": 3}


def test_parent_cycles_still_get_rows():
    m = _map({"A": ("B",), "B": ("A",), "C": ("A",)})
    assert {b.doc_id: b.row for b in m.boxes} == {"A": 1, "B": 0, "C": 2}
    lay = layout(m)  # the line closing the cycle is drawn straight
    assert {(ln.child, ln.parent) for ln in lay.lines} == {("A", "B"), ("B", "A"), ("C", "A")}


def test_lines_carry_link_types_and_coverage(map_repo: Path):
    m = build_map(map_repo, load_all(map_repo))
    assert [(ln.child, ln.parent) for ln in m.lines] == [
        ("HW", "SYS"), ("SW", "SYS"), ("TEST", "SW"),
    ]
    sw = m.line("SW", "SYS")
    assert sw.link_types == ("refines", "satisfies")
    assert sw.link_count == 3
    # Two of SYS's four non-heading objects have a link from SW.
    assert (sw.covered, sw.total, sw.coverage_percent) == (2, 4, 50.0)
    hw = m.line("HW", "SYS")
    assert (hw.link_types, hw.link_count, hw.covered, hw.total) == ((), 0, 0, 4)


def test_combined_coverage_counts_each_parent_object_once(map_repo: Path):
    # SW covers SYS-1 and SYS-2, a new FW covers SYS-2 and SYS-3, HW none.
    fw = editor.create_document(map_repo, "FW", title="Firmware", parents=["SYS"])
    editor.create_object(fw, description="f")
    editor.add_link(fw, "FW-0", "SYS", "SYS-2", "satisfies")
    editor.add_link(fw, "FW-0", "SYS", "SYS-3", "satisfies")
    m = build_map(map_repo, load_all(map_repo))
    assert [(ln.child, ln.covered, ln.total) for ln in m.child_lines("SYS")] == [
        ("FW", 2, 4), ("HW", 0, 4), ("SW", 2, 4),
    ]
    sys_ = m.box("SYS")
    assert (sys_.covered, sys_.total, sys_.coverage_percent) == (3, 4, 75.0)
    # One child document: its line and the combined figure agree.
    sw, test = m.box("SW"), m.line("TEST", "SW")
    assert (sw.covered, sw.total) == (test.covered, test.total) == (0, 2)
    # No child document: no combined figure.
    assert m.box("TEST").coverage_percent is None
    assert m.box("NOTES").covered is None


def test_a_line_shares_its_parent_when_the_parent_has_other_children(map_repo: Path):
    m = build_map(map_repo, load_all(map_repo))
    assert m.shares_parent(m.line("SW", "SYS"))
    assert m.shares_parent(m.line("HW", "SYS"))
    assert not m.shares_parent(m.line("TEST", "SW"))


def test_a_failed_document_is_in_the_top_row_with_its_message(map_repo: Path):
    (map_repo / "SW" / "SW.xml").write_text("<broken", encoding="utf-8")
    errors = []
    m = build_map(map_repo, load_all(map_repo, load_errors=errors), errors)
    sw = m.box("SW")
    assert sw.failed and sw.row == 0 and sw.parents == ()
    assert "SW.xml" in sw.error
    # Its child still points at it; coverage of a failed parent is unknown.
    line = m.line("TEST", "SW")
    assert line.covered is None and line.coverage_percent is None
    assert m.box("TEST").row == 1


def test_suspect_counts_come_from_the_scans(map_repo: Path):
    scans = {
        "SW": [
            _status("SYS", LinkState.SUSPECT),
            _status("SYS", LinkState.SUSPECT),
            _status("SYS", LinkState.OK),
            _status("SYS", LinkState.BROKEN),
        ],
        "TEST": [],
    }
    m = build_map(map_repo, load_all(map_repo), scans=scans)
    assert m.box("SW").suspect == 2
    assert m.line("SW", "SYS").suspect == 2
    assert m.box("TEST").suspect == 0
    assert m.line("TEST", "SW").suspect == 0
    assert m.box("HW").suspect is None  # not scanned yet
    assert m.line("HW", "SYS").suspect is None


def test_lineage_follows_lines_both_ways():
    m = _map({"A": (), "B": ("A",), "C": ("B",), "D": ("A",), "E": ()})
    assert m.lineage("B") == {"A", "B", "C"}
    assert m.lineage("A") == {"A", "B", "C", "D"}
    assert m.lineage("E") == {"E"}


def test_lineage_lines_leave_out_side_branches():
    # D hangs below both B and A: from B, D->B is on the trace but D->A is
    # not (A is reached through B, D only through B).
    m = _map({"A": (), "B": ("A",), "D": ("A", "B"), "C": ("A",)})
    assert m.lineage_lines("B") == {("B", "A"), ("D", "B")}
    assert m.lineage_lines("A") == {("B", "A"), ("D", "A"), ("D", "B"), ("C", "A")}


# --- layout -------------------------------------------------------------------


def test_boxes_sit_on_their_rows_without_overlapping():
    m = _map(_random_dag(3))
    g = Geometry()
    lay = layout(m, g)
    for b in m.boxes:
        assert lay.boxes[b.doc_id].y == lay.row_tops[b.row]
    by_row: dict[int, list] = {}
    for b in m.boxes:
        by_row.setdefault(b.row, []).append(lay.boxes[b.doc_id])
    for placed in by_row.values():
        placed.sort(key=lambda p: p.x)
        for a, b in pairwise(placed):
            # A line passing between two boxes may bring them closer.
            assert b.x >= a.x + a.width + 2 * g.lane_gap - 1e-6
    assert all(0 <= p.x and p.x + p.width <= lay.width for p in lay.boxes.values())


def test_lines_run_from_child_top_to_parent_bottom():
    m = _map({"A": (), "B": ("A",), "C": ("A",)})
    lay = layout(m)
    for ln in lay.lines:
        child, parent = lay.boxes[ln.child], lay.boxes[ln.parent]
        (x0, y0), (x1, y1) = ln.points[0], ln.points[-1]
        assert y0 == child.y and child.x <= x0 <= child.x + child.width
        assert y1 == parent.y + parent.height and parent.x <= x1 <= parent.x + parent.width


@pytest.mark.parametrize("seed", range(5))
def test_skipping_lines_pass_between_boxes(seed: int):
    m = _map(_random_dag(seed))
    lay = layout(m)
    row_of = {b.doc_id: b.row for b in m.boxes}
    tops = lay.row_tops
    for ln in lay.lines:
        pts = ln.points
        for i in range(1, len(pts) - 1, 2):
            (x, _ya), (x2, yb) = pts[i], pts[i + 1]
            assert x == x2
            row = tops.index(yb)
            for doc, placed in lay.boxes.items():
                if row_of[doc] == row:
                    assert not (placed.x - 1 < x < placed.x + placed.width + 1), (
                        f"{ln.child}->{ln.parent} runs through {doc}"
                    )


@pytest.mark.parametrize("seed", range(10))
def test_no_crossings_when_each_document_has_at_most_one_parent(seed: int):
    assert _crossings(layout(_map(_random_forest(seed)))) == 0


def test_the_same_repository_is_placed_the_same_way_every_time():
    parents = _random_dag(7)
    first = layout(_map(parents))
    shuffled = dict(sorted(parents.items(), key=lambda kv: random.Random(1).random()))
    again = layout(_map(shuffled))
    assert first == again
    assert first == layout(_map(parents))


def test_layout_of_fifty_documents_is_fast():
    m = _map(_random_dag(11, n=50))
    start = time.perf_counter()
    layout(m)
    assert time.perf_counter() - start < 0.5


def test_empty_map_has_a_layout():
    lay = layout(DocumentMap(boxes=(), lines=()))
    assert lay.boxes == {} and lay.lines == ()
    assert lay.width > 0 and lay.height > 0
