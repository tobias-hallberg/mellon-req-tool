"""History tab: git log for the currently-selected object.

Listens to the same `controller.object_selected` signal as the inspector and
re-fetches the commit list whenever the selection changes. Each row shows
short hash, date, author, and the first line of the commit message. The
"View at this commit…" button opens a read-only `ObjectAtCommitDialog` for
the selected commit; "Compare with latest…" asks the window (through
`compare_requested`) to compare the whole document there with the latest
commit.

History is read on a thread of its own: in a large repository the first
object's takes seconds. Later ones are quick, as `git_ops` remembers what
each commit changed.

History is per-file: there's no fall-through to document-level commits when
no object is selected — the panel just shows its empty-state label.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStackedWidget,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...service import ServiceError
from ..background import Job
from ..controller import RepoController
from ..dialogs.object_at_commit import ObjectAtCommitDialog
from .. import plain


_HASH_ROLE = Qt.ItemDataRole.UserRole + 1
# How long to wait for the history before showing LOADING_MESSAGE. Most
# histories are read well within it, so the table doesn't flicker.
_GRACE_S = 0.1


class _WrappedText(QStyledItemDelegate):
    """Cells as high as their wrapped text. Qt's own hint leaves out the style
    sheet's padding when it wraps, and so cuts the last line."""

    _PADDING = 24  # both sides, with the style's own margins

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        width = max(option.rect.width() - self._PADDING, 1)
        text = option.fontMetrics.boundingRect(
            QRect(0, 0, width, 10_000), Qt.TextFlag.TextWordWrap, index.data() or ""
        )
        size.setHeight(max(size.height(), text.height() + 10))
        return size


# Requirements: MELLON-VER-SRS-220
class HistoryTab(QWidget):
    # A commit's short hash: compare the document there with the latest commit.
    compare_requested = Signal(str)

    EMPTY_MESSAGE = "Select a requirement to view its history."
    LOADING_MESSAGE = "Reading history…"

    COLUMNS = ("Message", "Date", "Author", "Issue", "Hash")

    # Requirements: MELLON-VER-SRS-228
    def __init__(self, controller: RepoController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._current_doc_id: str | None = None
        self._current_obj_id: str | None = None
        self._load_on_show = False
        # The read in progress. There is at most one: a selection made
        # meanwhile is read when it ends.
        self._job: Job | None = None
        self._read_again = False

        self._empty = QLabel(self.EMPTY_MESSAGE)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setStyleSheet("color: palette(mid); padding: 24px;")

        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.clicked.connect(self.refresh)
        self._view_button = QPushButton("View at this commit…")
        self._view_button.clicked.connect(self._view_at_commit)
        self._view_button.setEnabled(False)
        self._compare_button = QPushButton("Compare with latest…")
        self._compare_button.setToolTip(
            "Compare the whole document at this commit with the latest commit"
        )
        self._compare_button.clicked.connect(self._compare_with_latest)
        self._compare_button.setEnabled(False)

        self._table = QTableWidget(0, len(self.COLUMNS))
        self._table.setHorizontalHeaderLabels(list(self.COLUMNS))
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSortingEnabled(False)
        self._table.setItemDelegate(_WrappedText(self._table))
        self._table.itemDoubleClicked.connect(self._on_row_double_clicked)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        header = self._table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        # The pane is narrow, so a message takes the lines it needs.
        # Rows are fitted once the columns have their new widths.
        self._fit_rows = QTimer(self)
        self._fit_rows.setSingleShot(True)
        self._fit_rows.timeout.connect(self._table.resizeRowsToContents)
        header.sectionResized.connect(lambda *_: self._fit_rows.start(0))
        header.setSectionResizeMode(
            self.COLUMNS.index("Message"), QHeaderView.ResizeMode.Stretch
        )

        self._error_label = QLabel()
        self._error_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._error_label.setStyleSheet("color: palette(mid); padding: 24px;")
        self._error_label.setWordWrap(True)

        self._content = QWidget()
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.addWidget(self._view_button)
        toolbar.addWidget(self._compare_button)
        toolbar.addStretch(1)
        toolbar.addWidget(self._refresh_button)
        content_layout.addLayout(toolbar)
        content_layout.addWidget(self._table)

        self._loading = QLabel(self.LOADING_MESSAGE)
        self._loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._loading.setStyleSheet("color: palette(mid); padding: 24px;")

        self._stack = QStackedWidget()
        self._stack.addWidget(self._empty)        # 0
        self._stack.addWidget(self._content)      # 1
        self._stack.addWidget(self._error_label)  # 2
        self._stack.addWidget(self._loading)      # 3

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self._stack)

        self._stack.setCurrentWidget(self._empty)

        controller.repo_loaded.connect(self._on_repo_loaded)
        controller.object_selected.connect(self._on_selection)
        controller.committed.connect(self._on_committed)

    # --- controller signals -----------------------------------------------

    def _on_repo_loaded(self, *_args) -> None:
        self._read_again = self._job is not None
        self._current_doc_id = None
        self._current_obj_id = None
        self._table.setRowCount(0)
        self._stack.setCurrentWidget(self._empty)
        self._view_button.setEnabled(False)
        self._compare_button.setEnabled(False)

    def _on_selection(self, doc_id: str, obj_id: str) -> None:
        self._current_doc_id = doc_id
        self._current_obj_id = obj_id
        self.refresh()

    def _on_committed(self, *_args) -> None:
        # New commit just landed — pull the updated log so the new row shows.
        self.refresh()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._load_on_show:
            self.refresh()

    # --- table ------------------------------------------------------------

    def refresh(self) -> None:
        """Re-read the shown object's history. An edit can't change it, so this
        is for a new selection and a new commit, from here or a git client.

        Walking history is slow on a large repo and selecting an object is
        frequent, so while the tab is hidden this waits until it is shown.
        """
        self._read_again = self._job is not None
        if not self.isVisible():
            self._load_on_show = True
            return
        self._load_on_show = False
        if self._current_doc_id is None or self._current_obj_id is None:
            self._table.setRowCount(0)
            self._stack.setCurrentWidget(self._empty)
            self._view_button.setEnabled(False)
            self._compare_button.setEnabled(False)
            return

        if self._job is None:
            self._start_reading()
        if self._job is not None:
            self._stack.setCurrentWidget(self._loading)
            self._view_button.setEnabled(False)
            self._compare_button.setEnabled(False)

    def _start_reading(self) -> None:
        doc_id, obj_id = self._current_doc_id, self._current_obj_id
        try:
            folder = self._controller.folder(doc_id)
        except (ServiceError, KeyError):
            self._show([])
            return
        controller = self._controller
        box: list[list[dict]] = []

        def read(_report) -> list[dict]:
            commits = controller.object_history(doc_id, obj_id, folder=folder)
            box.append(commits)
            return commits

        job = Job(read)
        job.signals.finished.connect(self._on_read)
        job.signals.failed.connect(self._on_read_failed)
        self._job = job
        job.start()
        if job.wait(_GRACE_S) and box:
            job.cancel()  # its signal is on the way, and no longer needed
            self._job = None
            self._show(box[0])

    def _on_read(self, job: Job, commits: list[dict]) -> None:
        if job is not self._job:
            return
        self._job = None
        if self._read_again:  # another object, or a new commit
            self.refresh()
        else:
            self._show(commits)

    def _on_read_failed(self, job: Job, error: Exception) -> None:
        if job is not self._job:
            return
        self._job = None
        self._show([])
        raise error  # for the error log, as any unexpected error

    def _show(self, commits: list[dict]) -> None:
        if not commits:
            self._table.setRowCount(0)
            self._error_label.setText(
                "No history available — this object isn't tracked in a git repo "
                "or has no commits yet."
            )
            self._stack.setCurrentWidget(self._error_label)
            self._view_button.setEnabled(False)
            self._compare_button.setEnabled(False)
            return

        self._populate_table(commits)
        self._stack.setCurrentWidget(self._content)

    # Requirements: MELLON-VER-SRS-220
    def _populate_table(self, commits: list[dict]) -> None:
        self._table.setRowCount(len(commits))
        cols = self.COLUMNS
        for row, commit in enumerate(commits):
            short_hash = commit.get("short_hash", "")
            ts = commit.get("timestamp")
            when = (
                datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
                if isinstance(ts, (int, float))
                else ""
            )
            cells = {
                "Message": commit.get("message", ""),
                "Date": when,
                "Author": commit.get("author", ""),
                "Issue": commit.get("issue", ""),
                "Hash": short_hash,
            }
            for col, name in enumerate(cols):
                text = cells[name]
                # The pane is narrow: the time of day is in the tooltip.
                item = QTableWidgetItem(text[:10] if name == "Date" else text)
                item.setData(_HASH_ROLE, short_hash)
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                item.setToolTip(plain.text(text))
                self._table.setItem(row, col, item)
        self._table.resizeColumnToContents(cols.index("Hash"))
        self._table.resizeColumnToContents(cols.index("Issue"))
        self._table.resizeColumnToContents(cols.index("Date"))
        self._table.resizeColumnToContents(cols.index("Author"))
        # The message gets the room: no column for issues when no listed commit
        # is one, and a long name is cut (its tooltip has all of it).
        self._table.setColumnHidden(
            cols.index("Issue"), not any(c.get("issue") for c in commits)
        )
        author = cols.index("Author")
        self._table.setColumnWidth(author, min(self._table.columnWidth(author), 90))
        self._fit_rows.start(0)

    # --- row interactions -------------------------------------------------

    def _on_selection_changed(self) -> None:
        selected = self._selected_hash() is not None
        self._view_button.setEnabled(selected)
        self._compare_button.setEnabled(selected)

    def _compare_with_latest(self) -> None:
        # MELLON-VER-SRS-4: Compare with latest… asks for the selected commit
        # as From; the window sets To to the latest commit.
        short_hash = self._selected_hash()
        if short_hash is not None:
            self.compare_requested.emit(short_hash)

    def _on_row_double_clicked(self, item: QTableWidgetItem) -> None:
        short_hash = item.data(_HASH_ROLE)
        if not isinstance(short_hash, str) or not short_hash:
            return
        QGuiApplication.clipboard().setText(short_hash)

    def _selected_hash(self) -> str | None:
        items = self._table.selectedItems()
        if not items:
            return None
        short_hash = items[0].data(_HASH_ROLE)
        return short_hash if isinstance(short_hash, str) and short_hash else None

    # Requirements: MELLON-VER-SRS-228
    def _view_at_commit(self) -> None:
        if self._current_doc_id is None or self._current_obj_id is None:
            return
        short_hash = self._selected_hash()
        if short_hash is None:
            return
        try:
            snapshot = self._controller.object_at_commit(
                self._current_doc_id, self._current_obj_id, short_hash
            )
        except ServiceError as e:
            plain.warning(
                self,
                "Cannot show object at commit",
                f"{short_hash}: {e}",
            )
            return
        dialog = ObjectAtCommitDialog(snapshot, self)
        dialog.exec()
