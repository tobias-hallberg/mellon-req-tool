"""Work the GUI does off its own thread: `gui/background.py`, and the Project
Explorer opening a repository and scanning suspect links with it."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Qt, QTimer

from mellon import editor


# --- Job ----------------------------------------------------------------------


class _Receiver(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple] = []
        self.threads: set[int] = set()

    def progress(self, job, done, total) -> None:
        self.threads.add(threading.get_ident())
        self.events.append(("progress", done, total))

    def finished(self, job, result) -> None:
        self.threads.add(threading.get_ident())
        self.events.append(("finished", result))

    def failed(self, job, error) -> None:
        self.threads.add(threading.get_ident())
        self.events.append(("failed", type(error).__name__))


def _job(fn, receiver: _Receiver):
    from mellon.gui.background import Job

    job = Job(fn)
    job.signals.progress.connect(receiver.progress)
    job.signals.finished.connect(receiver.finished)
    job.signals.failed.connect(receiver.failed)
    return job


def test_a_job_reports_on_the_gui_thread(qtbot) -> None:
    r = _Receiver()
    worker: list[int] = []

    def fn(report):
        worker.append(threading.get_ident())
        report(1, 2)
        report(2, 2)
        return "done"

    job = _job(fn, r)
    job.start()
    qtbot.waitUntil(lambda: bool(r.events) and r.events[-1][0] == "finished", timeout=5000)
    assert r.events == [("progress", 1, 2), ("progress", 2, 2), ("finished", "done")]
    assert worker[0] != threading.get_ident()
    assert r.threads == {threading.get_ident()}


def test_a_failing_job_hands_its_error_over(qtbot) -> None:
    r = _Receiver()
    job = _job(lambda report: 1 / 0, r)
    job.start()
    qtbot.waitUntil(lambda: bool(r.events), timeout=5000)
    assert r.events == [("failed", "ZeroDivisionError")]


def test_a_cancelled_job_stops_and_sends_nothing_more(qtbot) -> None:
    r = _Receiver()
    gate = threading.Event()
    reached: list[int] = []

    def fn(report):
        report(0, 3)
        gate.wait(5)
        for i in range(1, 4):
            reached.append(i)
            report(i, 3)
        return "done"

    job = _job(fn, r)
    job.start()
    qtbot.waitUntil(lambda: bool(r.events), timeout=5000)
    job.cancel()
    gate.set()
    assert job.wait(5)
    qtbot.wait(50)
    assert reached == [1]  # stopped at its next report
    assert r.events == [("progress", 0, 3)]


# --- the Project Explorer -------------------------------------------------------


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@x", *args],
        check=True, capture_output=True,
    )


def _repo(root: Path, names: tuple[str, ...]) -> Path:
    """A committed repository: the first document is every other's parent,
    and each other document has an unreviewed (suspect) link to it."""
    root.mkdir()
    _git(root, "init", "-q")
    top = editor.create_document(root, names[0], title=names[0])
    editor.create_object(top, description="top")
    for name in names[1:]:
        d = editor.create_document(root, name, title=name, parents=[names[0]])
        editor.create_object(d, description="x")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "seed")
    for name in names[1:]:
        editor.add_link(root / name, f"{name}-0", names[0], f"{names[0]}-0", "satisfies")
    editor.set_description(top, f"{names[0]}-0", "top, revised")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "links")
    return root


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    return _repo(tmp_path / "a", ("A", "A1")), _repo(tmp_path / "b", ("B", "B1", "B2", "B3"))


def _explorer(qtbot):
    from mellon.gui.project_explorer_window import ProjectExplorerWindow

    w = ProjectExplorerWindow()
    qtbot.addWidget(w)
    w.resize(1100, 700)
    w.show()
    return w


def _settle(qtbot, w) -> None:
    qtbot.waitUntil(lambda: w.controller.opening is None and not w._scan_queue, timeout=20000)


class _Stalls:
    """The longest time the event loop went without running a 10 ms timer."""

    def __init__(self) -> None:
        self.longest = 0.0
        self._last = time.perf_counter()
        self._timer = QTimer()
        self._timer.timeout.connect(self._tick)
        self._timer.start(10)

    def _tick(self) -> None:
        now = time.perf_counter()
        self.longest = max(self.longest, now - self._last)
        self._last = now

    def stop(self) -> None:
        self._timer.stop()


@pytest.fixture
def slow_read(monkeypatch):
    """Reading each document takes 0.3 s, as a first read after a clone can."""
    import mellon.repo as repo_module

    real = repo_module.load_document

    def slow(folder, *a, **k):
        time.sleep(0.3)
        return real(folder, *a, **k)

    monkeypatch.setattr(repo_module, "load_document", slow)


@pytest.fixture
def slow_scan(monkeypatch):
    """Each suspect scan takes 0.6 s, as a first scan of a large document can."""
    import mellon.service.document as service_module

    real = service_module.scan_document

    def slow(*a, **k):
        time.sleep(0.6)
        return real(*a, **k)

    monkeypatch.setattr(service_module, "scan_document", slow)


def test_reading_documents_keeps_the_window_answering(qtbot, repos, slow_read) -> None:
    w = _explorer(qtbot)
    stalls = _Stalls()
    assert w.open_repo(repos[1], background=True)
    assert w.controller.opening == repos[1].resolve()
    assert w.map_pane.opening.isVisible()
    assert w.map_pane.opening.title_label.text() == "Opening b…"
    # A click is handled while the documents are read.
    qtbot.wait(100)
    fit = w.map_pane.fit_button
    qtbot.mouseClick(fit, Qt.MouseButton.LeftButton)
    assert not fit.isChecked() and w.controller.opening is not None
    qtbot.mouseClick(fit, Qt.MouseButton.LeftButton)
    _settle(qtbot, w)
    stalls.stop()
    assert stalls.longest < 0.4, f"the event loop stalled for {stalls.longest:.2f} s"
    assert w.controller.root == repos[1].resolve()
    assert not w.map_pane.opening.isVisible()
    assert set(w.map_pane.view.boxes) == {"B", "B1", "B2", "B3"}


def test_reading_shows_documents_read_of_found(qtbot, repos, slow_read) -> None:
    w = _explorer(qtbot)
    seen: list[str] = []
    w.controller.repo_load_progress.connect(lambda *_: seen.append(w.statusBar().currentMessage()))
    w.open_repo(repos[1], background=True)
    _settle(qtbot, w)
    root = repos[1].resolve()
    assert seen == [f"Opening {root}: read {i} of 4 document(s)…" for i in range(5)]
    assert w.map_pane.opening.bar.maximum() == 4
    assert w.map_pane.opening.count_label.text() == "4 of 4 documents read"


def test_cancel_keeps_the_repository_that_was_open(qtbot, repos, slow_read) -> None:
    a, b = repos
    w = _explorer(qtbot)
    assert w.open_repo(a)  # read at once, as before
    _settle(qtbot, w)
    w._open_document("A1")
    editor_window = w._editor_windows["A1"]
    w.open_repo(b, background=True)
    # The progress covers the map, and a map refresh meanwhile doesn't end it.
    assert w.map_pane.opening.isVisible() and not w.map_pane.details.isVisible()
    w._refresh_map()
    assert w.map_pane.opening.isVisible() and not w.map_pane.view.isVisible()
    qtbot.waitUntil(lambda: w.map_pane.opening.bar.value() >= 1, timeout=5000)
    qtbot.mouseClick(w.map_pane.opening.cancel_button, Qt.MouseButton.LeftButton)
    assert w.controller.opening is None
    assert not w.map_pane.opening.isVisible()
    assert w.statusBar().currentMessage() == f"Stopped opening {b.resolve()}; {a.resolve()} is still open."
    # The rest of the read comes to nothing.
    qtbot.wait(1500)
    assert w.controller.root == a.resolve()
    assert w._editor_windows.get("A1") is editor_window and editor_window.isVisible()
    assert set(w.map_pane.view.boxes) == {"A", "A1"}
    assert w.map_pane.view.isVisible() and w.map_pane.details.isVisible()


def test_cancel_with_no_repository_open_leaves_none(qtbot, repos, slow_read) -> None:
    w = _explorer(qtbot)
    w.open_repo(repos[1], background=True)
    assert w.controller.cancel_open()
    qtbot.wait(1500)
    assert w.controller.root is None
    assert w.map_pane.empty_label.text() == "Open a repository to see its document map."


def test_a_second_open_replaces_the_first(qtbot, repos, slow_read) -> None:
    a, b = repos
    w = _explorer(qtbot)
    w.open_repo(b, background=True)
    w.open_repo(a, background=True)
    _settle(qtbot, w)
    qtbot.wait(1500)  # b's read ends meanwhile, unused
    assert w.controller.root == a.resolve()


def test_a_failed_read_is_reported(qtbot, repos, monkeypatch) -> None:
    from mellon.gui import plain
    from mellon.service import ErrorCode, ServiceError
    from mellon.service.document import DocumentService

    def fail(self, **_k):
        raise ServiceError(ErrorCode.LOAD, "cannot read repo root")

    monkeypatch.setattr(DocumentService, "get_all_documents", fail)
    warnings: list[str] = []
    monkeypatch.setattr(plain, "warning", lambda _w, _t, text: warnings.append(text))
    w = _explorer(qtbot)
    w.open_repo(repos[1], background=True)
    qtbot.waitUntil(lambda: bool(warnings), timeout=5000)
    assert warnings == ["cannot read repo root"]
    assert w.controller.root is None and w.controller.opening is None
    assert not w.map_pane.opening.isVisible()


def test_suspect_scans_keep_the_window_answering(qtbot, repos, slow_scan) -> None:
    w = _explorer(qtbot)
    texts: set[str] = set()
    probe = QTimer()
    probe.timeout.connect(lambda: texts.add(w.map_pane.status_label.text()))
    probe.start(20)
    assert w.open_repo(repos[1])
    stalls = _Stalls()
    assert w._scan_queue  # B1-B3 have links; B has none, but is scanned too
    _settle(qtbot, w)
    stalls.stop()
    probe.stop()
    assert stalls.longest < 0.4, f"the event loop stalled for {stalls.longest:.2f} s"
    assert {"Checking suspect links… 1 of 4", "Checking suspect links… 3 of 4"} <= texts
    assert w.map_pane.status_label.text() == ""
    boxes = {d: item.box.suspect for d, item in w.map_pane.view.boxes.items()}
    assert boxes == {"B": 0, "B1": 1, "B2": 1, "B3": 1}
    # The results are kept for the Document Editors.
    assert w.controller.service.cached_suspect_scan("B2") is not None


def test_a_scan_from_an_earlier_map_is_dropped(qtbot, repos, slow_scan) -> None:
    w = _explorer(qtbot)
    w.open_repo(repos[1])
    first = w._scan_job
    assert first is not None
    w._refresh_map()  # e.g. a commit: the map is drawn again and rescanned
    assert first.cancelled
    _settle(qtbot, w)
    assert w.map_pane.view.boxes["B1"].box.suspect == 1
