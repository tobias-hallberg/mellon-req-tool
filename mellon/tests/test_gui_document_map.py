"""The document map pane of the Project Explorer (gui/widgets/document_map.py)."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from mellon import editor


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@x", *args],
        check=True, capture_output=True, text=True,
    ).stdout


@pytest.fixture
def map_repo(tmp_path: Path) -> Path:
    """SYS (4 Information + a heading) <- SW (in Software/, 2 links, never
    reviewed, so suspect) <- TEST (no links); NOTES alone. Committed."""
    _git(tmp_path, "init", "-q")
    sys_ = editor.create_document(tmp_path, "SYS", title="System")
    editor.set_metadata(sys_, "date", "2026-03-01")
    for text in ("Heading", "one", "two", "three", "four"):
        editor.create_object(sys_, description=text)
    editor.set_attribute(sys_, "SYS-0", "type", "Heading")
    for i in (1, 2, 3, 4):
        editor.set_attribute(sys_, f"SYS-{i}", "type", "Information")
    sw = editor.create_document(tmp_path, "SW", title="Software", parents=["SYS"], folder="Software")
    editor.create_object(sw, description="a")
    editor.set_attribute(sw, "SW-0", "type", "Information")
    test = editor.create_document(tmp_path, "TEST", title="Tests", parents=["SW"], folder="Software")
    editor.create_object(test, description="t")
    editor.set_attribute(test, "TEST-0", "type", "Note")
    editor.create_document(tmp_path, "NOTES", title="Notes")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "seed")
    editor.add_link(sw, "SW-0", "SYS", "SYS-1", "satisfies")
    editor.add_link(sw, "SW-0", "SYS", "SYS-2", "refines")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "links")
    # Revising both targets makes SW's links suspect.
    editor.set_description(sys_, "SYS-1", "one, revised")
    editor.set_description(sys_, "SYS-2", "two, revised")
    _git(tmp_path, "commit", "-qam", "revise")
    return tmp_path


def _explorer(qtbot, root: Path, *, settle: bool = True):
    from mellon.gui.project_explorer_window import ProjectExplorerWindow

    w = ProjectExplorerWindow()
    qtbot.addWidget(w)
    w.resize(1200, 800)
    w.show()
    assert w.open_repo(root)
    if settle:
        _settle(qtbot, w)
    return w


def _settle(qtbot, w) -> None:
    """Wait for the background suspect scans to finish."""
    qtbot.waitUntil(lambda: not w._scan_queue, timeout=10000)
    qtbot.wait(10)


def _view(w):
    return w.map_pane.view


def _click(qtbot, w, doc_id: str, *, double: bool = False) -> None:
    view = _view(w)
    item = view.boxes[doc_id]
    pos = view.mapFromScene(item.mapToScene(item.boundingRect().center()))
    if double:
        QTest.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    else:
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=pos)


def _current_list_doc(w):
    from mellon.gui.models.project_tree import ProjectTreeModel

    return ProjectTreeModel.doc_id_from_index(w._project_view.currentIndex())


# --- showing the map ----------------------------------------------------------


def test_map_is_shown_beside_the_documents_list(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    pane = w.map_pane
    assert pane.isVisible() and _view(w).isVisible()
    assert w._map_splitter.indexOf(pane) == 1
    assert set(_view(w).boxes) == {"SYS", "SW", "TEST", "NOTES"}
    sys_box = _view(w).boxes["SYS"].box
    assert (sys_box.title, sys_box.object_counts) == (
        "System", (("Information", 4), ("Heading", 1))
    )
    rows = {d: item.box.row for d, item in _view(w).boxes.items()}
    assert rows == {"SYS": 0, "NOTES": 0, "SW": 1, "TEST": 2}
    # Placed on their rows, top to bottom.
    ys = {d: item.pos().y() for d, item in _view(w).boxes.items()}
    assert ys["SYS"] == ys["NOTES"] < ys["SW"] < ys["TEST"]
    assert set(_view(w).lines) == {("SW", "SYS"), ("TEST", "SW")}


def test_clicking_a_box_selects_it_in_the_list_and_back(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    _click(qtbot, w, "SW")
    assert _current_list_doc(w) == "SW"
    assert w.map_pane.selected() == "SW"
    w._project_view.setCurrentIndex(w._project_model.index_of_doc("NOTES"))
    assert w.map_pane.selected() == "NOTES"


def test_double_click_opens_the_document_once(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    _click(qtbot, w, "SYS", double=True)
    assert set(w._editor_windows) == {"SYS"}
    first = w._editor_windows["SYS"]
    w.activateWindow()
    _click(qtbot, w, "SYS", double=True)
    assert w._editor_windows["SYS"] is first and w._open_list.count() == 1
    # The box shows the document is open, until its window closes.
    assert "SYS" in _view(w).open_ids
    first.close()
    assert "SYS" not in _view(w).open_ids


def test_fit_scales_down_to_seventy_percent_and_no_further(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    view = _view(w)
    assert view.scale_factor() == pytest.approx(1.0)  # the map fits as it is
    w.resize(500, 330)
    qtbot.wait(20)
    assert view.scale_factor() == pytest.approx(0.7)
    assert view.verticalScrollBar().maximum() > 0  # scrolls beyond 70 %
    w.map_pane.fit_button.setChecked(False)
    assert view.scale_factor() == pytest.approx(1.0)


def test_map_is_redrawn_on_reload_create_and_parent_change(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    editor.create_document(map_repo, "EXT", title="External", parents=["SYS"])
    w._refresh_documents()  # F5
    assert "EXT" in _view(w).boxes
    # A parent added through the service (as the properties dialog does).
    w.controller.require_service().add_parent("NOTES", "TEST")
    qtbot.waitUntil(lambda: ("NOTES", "TEST") in _view(w).lines, timeout=3000)
    assert _view(w).boxes["NOTES"].box.row == 3


def test_new_document_appears_on_the_map(qtbot, map_repo: Path, monkeypatch) -> None:
    from mellon.gui.dialogs import new_document

    w = _explorer(qtbot, map_repo)

    class _Accept:
        def __init__(self, *a, **k): ...
        def exec(self): return new_document.QDialog.DialogCode.Accepted
        def doc_id(self): return "NEW"
        def title(self): return "New one"
        def folder(self): return ""

    monkeypatch.setattr("mellon.gui.project_explorer_window.NewDocumentDialog", _Accept)
    monkeypatch.setattr(w, "_open_document", lambda doc_id: None)
    w._new_document()
    assert "NEW" in _view(w).boxes


def test_a_failed_document_is_in_the_top_row(qtbot, map_repo: Path) -> None:
    (map_repo / "Software" / "SW" / "SW.xml").write_text("<broken", encoding="utf-8")
    w = _explorer(qtbot, map_repo)
    item = _view(w).boxes["SW"]
    assert item.box.failed and item.box.row == 0
    assert "SW.xml" in item.toolTip()
    w._open_document = lambda doc_id: pytest.fail("a failed document must not open")
    shown = []
    w._show_load_error = lambda doc_id, details: shown.append(doc_id)
    w.map_pane.document_activated.emit("SW")
    assert shown == ["SW"]


def test_empty_repository_offers_to_create_a_document(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    opened = []

    class _Dialog:
        def __init__(self, *a, **k):
            opened.append(True)

        def exec(self):
            return 0  # cancelled

    monkeypatch.setattr("mellon.gui.project_explorer_window.NewDocumentDialog", _Dialog)
    _git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("empty\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "start")
    w = _explorer(qtbot, tmp_path)
    pane = w.map_pane
    assert pane.stack.currentWidget() is pane.empty
    assert "no documents" in pane.empty_label.text()
    assert pane.create_button.isVisible()
    with qtbot.waitSignal(pane.create_requested, timeout=1000):
        pane.create_button.click()
    assert opened == [True]  # the New Document dialog


# --- coverage and suspect links -----------------------------------------------


def test_coverage_level_colours() -> None:
    from mellon.gui.widgets.document_map import coverage_level

    assert [coverage_level(p) for p in (100, 90, 89.9, 50, 49.9, 0)] == [
        "ok", "ok", "warn", "warn", "err", "err",
    ]


def test_line_labels_show_types_coverage_and_suspects(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    view = _view(w)
    label = view.labels[("SW", "SYS")]
    assert label.coverage_text() == "refines, satisfies  50 %  ·  2 suspect"
    assert label.toolTip() == (
        "2 of 4 SYS objects (headings left out) have a link from SW · 2 link(s) · 2 suspect"
    )
    assert view.labels[("TEST", "SW")].coverage_text() == "No links"
    # Suspect lines are dashed, in the suspect colour.
    assert view.lines[("SW", "SYS")].suspect
    assert not view.lines[("TEST", "SW")].suspect
    # The box counts its outgoing suspect links.
    assert view.boxes["SW"].box.suspect == 2
    assert view.boxes["SYS"].box.suspect == 0


def _add_second_child(root: Path) -> None:
    """HW, a second child document of SYS, covers SYS-2, SYS-3 and SYS-4."""
    hw = editor.create_document(root, "HW", title="Hardware", parents=["SYS"])
    editor.create_object(hw, description="h")
    for target in ("SYS-2", "SYS-3", "SYS-4"):
        editor.add_link(hw, "HW-0", "SYS", target, "satisfies")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "hardware")


def _label_tokens(label) -> dict[str, str]:
    return {text: token for text, token, _bold in label._parts}


def test_an_only_child_line_is_coloured_like_the_combined_coverage(qtbot, map_repo: Path) -> None:
    from mellon.gui.widgets.document_map import coverage_level

    w = _explorer(qtbot, map_repo)
    view = _view(w)
    sys_ = view.boxes["SYS"].box
    assert (sys_.covered, sys_.total) == (2, 4)
    assert _label_tokens(view.labels[("SW", "SYS")])["50 %"] == coverage_level(50) == "warn"


def test_a_parent_with_several_children_is_judged_on_their_combined_coverage(
    qtbot, map_repo: Path,
) -> None:
    _add_second_child(map_repo)
    w = _explorer(qtbot, map_repo)
    view = _view(w)
    # SW covers 50 % and HW 75 % of SYS: together, all of it.
    sys_ = view.boxes["SYS"].box
    assert (sys_.covered, sys_.total, sys_.coverage_percent) == (4, 4, 100.0)
    assert "4 of 4 objects (headings left out) have a link from a child document" in (
        view.boxes["SYS"].toolTip()
    )
    # Each line shows the child's share in the text colour, not as a verdict.
    assert _label_tokens(view.labels[("SW", "SYS")])["50 %"] == "fg_0"
    assert _label_tokens(view.labels[("HW", "SYS")])["75 %"] == "fg_0"
    assert "4 of 4 with SYS's other child documents (100 %)" in view.labels[("SW", "SYS")].toolTip()
    # The line from SW's only child is still judged.
    assert _label_tokens(view.labels[("TEST", "SW")]) == {"No links": "fg_2"}

    # The details area gives the combined figure and the shares.
    pane = w.map_pane
    _click(qtbot, w, "SYS")
    text = pane.details_text()
    t = view.tokens
    assert "Covered by its child documents:" in text
    assert f"<b style='color:{t['ok']}'>100 %</b> (4/4)" in text
    assert f"<b style='color:{t['fg_0']}'>50 %</b>" in text
    assert f"<b style='color:{t['fg_0']}'>75 %</b>" in text
    _click(qtbot, w, "NOTES")
    assert "Covered by its child documents" not in pane.details_text()


def test_the_coverage_control_hides_the_combined_coverage(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    view = _view(w)
    w.map_pane.select(None)
    rect = _scene_rect(view.boxes["SYS"])
    shown = _snapshot(view, rect)
    w.map_pane.coverage_button.setChecked(False)
    hidden = _snapshot(view, rect)
    assert hidden != shown
    w.map_pane.coverage_button.setChecked(True)
    assert _snapshot(view, rect) == shown
    # A box without child documents has nothing to hide.
    rect = _scene_rect(view.boxes["NOTES"])
    shown = _snapshot(view, rect)
    w.map_pane.coverage_button.setChecked(False)
    assert _snapshot(view, rect) == shown


def test_coverage_control_keeps_suspect_counts(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    w.map_pane.coverage_button.setChecked(False)
    view = _view(w)
    assert view.labels[("SW", "SYS")].coverage_text() == "2 suspect"
    assert view.labels[("SW", "SYS")].isVisible()
    assert not view.labels[("TEST", "SW")].isVisible()
    w.map_pane.coverage_button.setChecked(True)
    assert view.labels[("TEST", "SW")].isVisible()


def test_map_is_drawn_before_the_suspect_scan_finishes(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo, settle=False)
    view = _view(w)
    assert set(view.boxes) == {"SYS", "SW", "TEST", "NOTES"}
    assert view.boxes["SW"].box.suspect is None  # not scanned yet
    assert w._scan_queue
    assert w.map_pane.status_label.text() == "Checking suspect links… 0 of 4"
    _settle(qtbot, w)
    assert view.boxes["SW"].box.suspect == 2
    assert w.map_pane.status_label.text() == ""


def test_map_and_editors_share_one_suspect_scan(qtbot, map_repo: Path, monkeypatch) -> None:
    import mellon.service.document as service_module

    w = _explorer(qtbot, map_repo)
    calls = []
    real = service_module.scan_document
    monkeypatch.setattr(
        service_module, "scan_document",
        lambda doc, *a, **k: calls.append(doc.id) or real(doc, *a, **k),
    )
    w._open_document("SW")
    assert w._editor_windows["SW"].controller.suspect_count("SW") == 2
    assert calls == []


def test_a_commit_redraws_the_suspect_marks(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    svc = w.controller.require_service()
    svc.ack_all("SW", svc.scan_suspects("SW")["SW"])
    svc.commit("review")
    w._check_map_freshness()  # as on coming back to the window
    _settle(qtbot, w)
    assert _view(w).boxes["SW"].box.suspect == 0


@pytest.mark.parametrize("points", [None, 16], ids=["usual-font", "large-font"])
@pytest.mark.parametrize(
    "counts",
    [
        "Requirement 1234 · Heading 123",
        "Requirement 1234 · Heading 123 · Information 1234 · Test Case 1234 · Rationale 12",
    ],
    ids=["two-types", "five-types"],
)
def test_box_has_room_for_the_counts_beside_the_coverage(
    qtbot, map_repo: Path, monkeypatch, points, counts
) -> None:
    """MELLON-TRACE-SRS-204, -240: the counts were cut off when the coverage
    percentage was shown beside them, or when the font was taller."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QFont, QFontMetricsF

    from mellon.gui.widgets import document_map

    w = _explorer(qtbot, map_repo)
    view = _view(w)
    monkeypatch.setattr(document_map, "_counts_text", lambda _box: counts)
    if points:
        font = QFont(view.font())
        font.setPointSizeF(points)
        view.setFont(font)
    view.set_map(view.dmap)
    item = next(i for i in view.boxes.values() if i.box.coverage_percent is not None)
    areas = []

    class Painter:
        def __init__(self, painter):
            self._p = painter

        def __getattr__(self, name):
            return getattr(self._p, name)

        def drawText(self, rect, flags, text):
            if text == counts:
                areas.append(QRectF(rect))
            self._p.drawText(rect, flags, text)

    from PySide6.QtGui import QImage, QPainter

    image = QImage(400, 300, QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    item.paint(Painter(painter), None)
    painter.end()
    font = QFont(view.font())
    font.setPointSizeF(max(font.pointSizeF() - 1, 7))
    needed = QFontMetricsF(font).boundingRect(
        areas[0], int(Qt.TextFlag.TextWordWrap), counts
    )
    assert needed.height() <= areas[0].height() + 1


# --- tracing a document --------------------------------------------------------


def _snapshot(view, rect):
    """The scene's pixels in `rect` (scene coordinates), as drawn now."""
    from PySide6.QtGui import QImage, QPainter

    img = QImage(int(rect.width()), int(rect.height()), QImage.Format.Format_ARGB32)
    img.fill(0)
    painter = QPainter(img)
    view.scene().render(painter, img.rect().toRectF(), rect)
    painter.end()
    return img


def _scene_rect(item):
    return item.mapRectToScene(item.boundingRect()).adjusted(-4, -4, 4, 4)


def test_hover_and_focus_highlight_the_traces(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    view = _view(w)
    view.set_hovered("SW")
    assert view.highlight_docs == {"SYS", "SW", "TEST"}
    assert view.highlight_lines == {("SW", "SYS"), ("TEST", "SW")}
    view.set_hovered(None)
    assert view.highlight_docs == frozenset()
    # Keyboard focus does the same.
    view.setFocus()
    view.boxes["TEST"].setFocus()
    assert view.traced == "TEST"
    assert view.highlight_docs == {"SYS", "SW", "TEST"}


def test_hover_leaves_the_other_documents_as_they_are(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    view = _view(w)
    w.map_pane.select(None)
    items = [view.boxes[d] for d in view.boxes] + list(view.lines.values()) + list(view.labels.values())
    notes = _scene_rect(view.boxes["NOTES"])
    sw = _scene_rect(view.boxes["SW"])
    line = view.lines[("SW", "SYS")].boundingRect()
    before = {"NOTES": _snapshot(view, notes), "SW": _snapshot(view, sw), "line": _snapshot(view, line)}

    view.set_hovered("SW")
    # Nothing is faded, and NOTES, outside SW's traces, is drawn as before.
    assert {item.opacity() for item in items} == {1.0}
    assert _snapshot(view, notes) == before["NOTES"]
    # The traced box and line stand out.
    assert _snapshot(view, sw) != before["SW"]
    assert _snapshot(view, line) != before["line"]

    # Tracing NOTES, which has no lines, leaves every line as it was.
    view.set_hovered("NOTES")
    assert _snapshot(view, line) == before["line"]
    assert _snapshot(view, sw) == before["SW"]
    view.set_hovered(None)
    assert _snapshot(view, notes) == before["NOTES"]


def test_keyboard_opens_the_focused_box(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    view = _view(w)
    view.setFocus()
    view.boxes["TEST"].setFocus()
    with qtbot.waitSignal(view.box_activated, timeout=1000) as sig:
        QTest.keyClick(view.viewport(), Qt.Key.Key_Return)
    assert sig.args == ["TEST"]


def test_details_area_describes_the_selected_document(qtbot, map_repo: Path) -> None:
    w = _explorer(qtbot, map_repo)
    pane = w.map_pane
    assert "Select a document" in pane.details_text()
    assert not pane.open_button.isEnabled()
    _click(qtbot, w, "SW")
    text = pane.details_text()
    for part in ("SW", "Software", "In Software/", "Information 1",
                 "Traces up to", "SYS", "50 %", "2/4", "2 suspect",
                 "Traced from", "TEST", "0 %", "0/1", "0 suspect"):
        assert part in text, part
    _click(qtbot, w, "SYS")
    assert "Top-level document" in pane.details_text()
    assert "dated 2026-03-01" in pane.details_text()
    pane.open_button.click()
    assert "SYS" in w._editor_windows
    assert pane.open_button.text() == "Show Editor"


# --- general -------------------------------------------------------------------


def test_showing_the_map_changes_nothing(qtbot, map_repo: Path) -> None:
    def state():
        return (
            _git(map_repo, "status", "--porcelain", "--ignored"),
            (map_repo / ".git" / "index").read_bytes(),
            _git(map_repo, "show-ref", "--head"),
        )

    before = state()
    w = _explorer(qtbot, map_repo)
    _click(qtbot, w, "SW")
    _view(w).set_hovered("SW")
    w._refresh_documents()
    _settle(qtbot, w)
    assert state() == before


def test_fifty_documents_are_placed_and_drawn_within_a_second(qtbot, tmp_path: Path) -> None:
    from mellon.gui.widgets.document_map import DocumentMapPane
    from mellon.service import DocumentService

    for i in range(50):
        parents = [f"D{(i - 1) // 2:02d}"] if i else []
        if i > 6 and i % 5 == 0:
            parents.append(f"D{i - 7:02d}")
        editor.create_document(tmp_path, f"D{i:02d}", title=f"Document {i}", parents=parents)
    svc = DocumentService(tmp_path, cache=True)
    dmap = svc.document_map(scan=False)
    pane = DocumentMapPane()
    qtbot.addWidget(pane)
    pane.resize(1200, 800)
    pane.show()
    start = time.perf_counter()
    pane.set_map(svc.document_map(scan=False))
    pane.view.viewport().repaint()
    assert time.perf_counter() - start < 1.0
    assert len(pane.view.boxes) == len(dmap.boxes) == 50


def test_map_follows_the_theme(qtbot, map_repo: Path) -> None:
    from mellon.gui.theme import ThemeManager

    w = _explorer(qtbot, map_repo)
    tm = ThemeManager.instance()
    try:
        for name in ("light", "dark"):
            tm.apply(name, persist=False)
            tokens = tm.current_tokens()
            assert _view(w).tokens == tokens
            assert _view(w).backgroundBrush().color().name() == tokens["bg_1"]
    finally:
        tm.apply("dark", persist=False)


def test_box_center_is_inside_the_view(qtbot, map_repo: Path) -> None:
    """Selecting a document from the list scrolls its box into view."""
    w = _explorer(qtbot, map_repo)
    w.map_pane.fit_button.setChecked(False)
    w.resize(500, 330)
    qtbot.wait(20)
    w._project_view.setCurrentIndex(w._project_model.index_of_doc("TEST"))
    view = _view(w)
    item = view.boxes["TEST"]
    centre = view.mapFromScene(item.mapToScene(item.boundingRect().center()))
    assert view.viewport().rect().contains(centre)


def test_the_suspect_scan_does_not_widen_the_explorer(qtbot, map_repo):
    """While "Checking suspect links…" shows, the explorer can still be made as narrow as before.

    A minimum width raised by the label held a window resized during the scan
    wider than asked (seen on Windows, where the scan is slower).
    """
    w = _explorer(qtbot, map_repo)
    w.map_pane.set_scanning(False)
    w.map_pane.select(None)
    qtbot.wait(10)
    idle = w.minimumSizeHint().width()
    w.map_pane.set_scanning(True)
    qtbot.wait(10)
    assert w.minimumSizeHint().width() == idle
    w.map_pane.set_scanning(False)


def test_a_narrow_size_saved_before_the_map_is_widened_once(qtbot, tmp_path):
    """A Project Explorer size saved before the map existed is widened once to
    make room for the map; a narrow size the user sets later is kept
    (MELLON-GUI-SRS-137)."""
    from PySide6.QtCore import QRect

    from mellon.gui import project_explorer_window as pew
    from mellon.gui.project_explorer_window import ProjectExplorerWindow
    from mellon.gui.settings import make_settings

    old = ProjectExplorerWindow()
    qtbot.addWidget(old)
    old.setGeometry(QRect(40, 60, 600, 400))
    make_settings().setValue(pew._GEOMETRY_KEY, old.saveGeometry())
    make_settings().remove(pew._MAP_WIDENED_KEY)

    first = ProjectExplorerWindow()
    qtbot.addWidget(first)
    assert first.width() == 1180

    first.resize(600, first.height())
    make_settings().setValue(pew._GEOMETRY_KEY, first.saveGeometry())
    again = ProjectExplorerWindow()
    qtbot.addWidget(again)
    assert again.width() == 600
