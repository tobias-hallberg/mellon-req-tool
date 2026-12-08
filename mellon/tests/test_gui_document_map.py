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
    assert w.map_pane.status_label.text() == "Checking suspect links…"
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


# --- tracing a document --------------------------------------------------------


def test_hover_and_focus_highlight_the_traces(qtbot, map_repo: Path) -> None:
    from mellon.gui.widgets.document_map import DIMMED

    w = _explorer(qtbot, map_repo)
    view = _view(w)
    view.set_hovered("SW")
    opacity = {d: item.opacity() for d, item in view.boxes.items()}
    assert opacity == {"SYS": 1.0, "SW": 1.0, "TEST": 1.0, "NOTES": DIMMED}
    assert view.highlight_lines == {("SW", "SYS"), ("TEST", "SW")}
    view.set_hovered(None)
    assert {item.opacity() for item in view.boxes.values()} == {1.0}
    # Keyboard focus does the same.
    view.setFocus()
    view.boxes["NOTES"].setFocus()
    assert view.traced == "NOTES"
    assert view.boxes["SYS"].opacity() == DIMMED
    assert view.lines[("SW", "SYS")].opacity() == DIMMED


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
