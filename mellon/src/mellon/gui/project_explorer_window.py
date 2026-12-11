"""ProjectExplorerWindow — the main/primary window of the application.

One instance per repo. Closing it quits the app. Double-clicking a document
opens (or focuses) a DocumentEditorWindow for that document.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStatusBar,
    QToolBar,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from .. import merge
from ..git_ops import GitError, discover_repo, head_summary
from ..repo import doc_folder_names
from ..service import ErrorCode, ServiceError
from . import branding, icons
from .background import Job
from .controller import RepoController, describe_load_error
from .dialogs.about_dialog import show_about
from .dialogs.merge_dialog import MergeDialog
from .dialogs.new_document import NewDocumentDialog
from .main_window import DocumentEditorWindow
from .models.project_tree import ProjectTreeModel
from .settings import make_settings
from .theme import ThemeManager, build_theme_menu
from . import plain
from .widgets.document_map import DocumentMapPane

_DOC_ID_ROLE = Qt.ItemDataRole.UserRole + 1
_GEOMETRY_KEY = "project_explorer/geometry"
_SPLITTER_KEY = "project_explorer/map_splitter"
# Below this the restored window predates the map: widen it.
_MIN_WIDTH_WITH_MAP = 900
# Set once the Project Explorer has been shown with the map.
_MAP_WIDENED_KEY = "project_explorer/map_widened"


class MergeBanner(QWidget):
    """Amber banner while a git merge is in progress: how many files still
    conflict, and a button to resolve them (`resolve_clicked`)."""

    resolve_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Same scoped-stylesheet pattern as the editor's banners.
        self.setObjectName("MergeBanner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._label = QLabel()
        self._label.setObjectName("MergeBannerLabel")
        self._label.setWordWrap(True)
        self._button = QPushButton("Resolve merge…")
        self._button.clicked.connect(self.resolve_clicked.emit)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(8)
        layout.addWidget(self._label, 1)
        layout.addWidget(self._button)
        self._apply_theme_tokens(ThemeManager.instance().current_tokens())
        ThemeManager.instance().theme_changed.connect(self._apply_theme_tokens)
        self.setVisible(False)

    # Requirements: MELLON-VER-SRS-296, MELLON-VER-SRS-300, MELLON-VER-SRS-302, MELLON-VER-SRS-303
    def show_state(self, conflicts: tuple[str, ...] | None) -> None:
        """`merge.pending`'s answer: None hides the banner."""
        if conflicts is None:
            self.setVisible(False)
            return
        if conflicts:
            self._label.setText(
                f"<b>Merge in progress.</b> {len(conflicts)} file(s) conflict."
            )
        else:
            self._label.setText(
                "<b>Merge in progress.</b> No conflicts left: make the merge "
                "commit in your git client."
            )
        self._button.setVisible(bool(conflicts))
        self.setVisible(True)

    def _apply_theme_tokens(self, tokens: dict) -> None:
        self.setStyleSheet(
            f"QWidget#MergeBanner {{ background: {tokens['warn_bg']}; "
            f"border: 1px solid {tokens['warn']}; border-radius: 3px; }}"
            f"QLabel#MergeBannerLabel {{ background: transparent; "
            f"border: none; color: {tokens['fg_0']}; font-size: 12px; }}"
        )


class ProjectExplorerWindow(QMainWindow):
    # Requirements: MELLON-GUI-SRS-137
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Project Explorer — Mellon")
        self.setWindowIcon(branding.window_icon())
        self.resize(1180, 820)

        self.controller = RepoController(self)
        self._editor_windows: dict[str, DocumentEditorWindow] = {}
        # Doc-folder paths seen at the last load/refresh; compared on window
        # activation to pick up docs created, deleted or moved externally.
        self._known_doc_folders: frozenset[str] | None = None
        # Grouping folders the user collapsed, for the repo in
        # `_collapsed_root`; kept across refreshes, cleared for another repo.
        self._collapsed: set[str] = set()
        self._collapsed_root: Path | None = None
        self._applying_folder_state = False
        # Document map: suspect scans still to take, the first one running on
        # another thread (`_scan_job`), for map generation `_map_generation`,
        # out of `_scan_total`; the HEAD the map was built at.
        self._scan_queue: list[str] = []
        self._scan_total = 0
        self._scan_job: Job | None = None
        self._map_generation = 0
        self._map_head: str | None = None
        self._listened_service = None
        self._syncing_selection = False
        self._map_timer = QTimer(self)
        self._map_timer.setSingleShot(True)
        self._map_timer.setInterval(300)
        self._map_timer.timeout.connect(self._refresh_map)

        # --- Documents section ------------------------------------------
        self._project_model = ProjectTreeModel(self.controller)
        self._project_view = QTreeView()
        self._project_view.setModel(self._project_model)
        self._project_view.setHeaderHidden(True)
        self._project_view.setRootIsDecorated(False)
        self._project_view.setEditTriggers(QTreeView.EditTrigger.NoEditTriggers)
        self._project_view.activated.connect(self._on_doc_activated)
        self._project_view.collapsed.connect(lambda i: self._on_folder_toggled(i, False))
        self._project_view.expanded.connect(lambda i: self._on_folder_toggled(i, True))
        self._project_model.rebuilt.connect(self._apply_folder_state)
        self._apply_folder_state()

        docs_widget = QWidget()
        docs_layout = QVBoxLayout(docs_widget)
        docs_layout.setContentsMargins(0, 0, 0, 0)
        docs_layout.setSpacing(0)
        docs_label = QLabel("DOCUMENTS")
        docs_label.setObjectName("PaneHeader")
        docs_layout.addWidget(docs_label)
        docs_layout.addWidget(self._project_view)

        # --- Open section -----------------------------------------------
        self._open_list = QListWidget()
        self._open_list.activated.connect(self._on_open_item_activated)

        open_widget = QWidget()
        open_layout = QVBoxLayout(open_widget)
        open_layout.setContentsMargins(0, 0, 0, 0)
        open_layout.setSpacing(0)
        open_label = QLabel("OPEN")
        open_label.setObjectName("PaneHeader")
        open_layout.addWidget(open_label)
        open_layout.addWidget(self._open_list)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(docs_widget)
        splitter.addWidget(open_widget)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)

        # --- Document map -----------------------------------------------
        self.map_pane = DocumentMapPane()
        self.map_pane.document_selected.connect(self._on_map_selected)
        self.map_pane.document_activated.connect(self._activate_document)
        self.map_pane.create_requested.connect(self._new_document)
        self._project_view.selectionModel().currentChanged.connect(
            self._on_list_current_changed
        )
        self._map_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._map_splitter.addWidget(splitter)
        self._map_splitter.addWidget(self.map_pane)
        self._map_splitter.setStretchFactor(0, 0)
        self._map_splitter.setStretchFactor(1, 1)
        self._map_splitter.setSizes([300, 880])

        self.merge_banner = MergeBanner(self)
        self.merge_banner.resolve_clicked.connect(self._resolve_merge)
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self.merge_banner)
        central_layout.addWidget(self._map_splitter, 1)
        self.setCentralWidget(central)

        # --- Status bar -------------------------------------------------
        self._status = QStatusBar(self)
        self.setStatusBar(self._status)
        self._status.showMessage("Open a repository to get started — File → Open Repo…")
        # MELLON-GUI-SRS-241, -242: how far an open has come, and Cancel.
        self._open_progress = QWidget()
        progress_layout = QHBoxLayout(self._open_progress)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(4)
        self._open_bar = QProgressBar()
        self._open_bar.setMaximumWidth(160)
        self._open_bar.setMaximumHeight(14)
        self._open_bar.setTextVisible(False)
        progress_layout.addWidget(self._open_bar)
        # A tool button sized to its text: a push button's native minimum
        # (75 x 23 on Windows) is taller than the status bar, which clipped
        # it, and it stretched to fill the space. theme.py styles it compact.
        self._cancel_open_button = QToolButton()
        self._cancel_open_button.setText("Cancel")
        self._cancel_open_button.setAutoRaise(True)
        self._cancel_open_button.setToolTip("Stop opening the repository")
        self._cancel_open_button.clicked.connect(self.controller.cancel_open)
        progress_layout.addWidget(self._cancel_open_button)
        for part in (self._open_bar, self._cancel_open_button, self._open_progress):
            part.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._open_progress.setVisible(False)
        self._status.addPermanentWidget(self._open_progress)
        self._git_cell = plain.label()  # MELLON-VER-SRS-380: a branch name is anyone's text
        self._git_cell.setStyleSheet("padding: 0 6px; color: palette(mid);")
        self._status.addPermanentWidget(self._git_cell)

        # --- Menu + Toolbar --------------------------------------------
        self._main_menu = self._build_menus()
        self._build_toolbar()
        self._install_hamburger()

        # --- Controller wiring ------------------------------------------
        self.controller.repo_load_started.connect(self._on_repo_load_started)
        self.controller.repo_load_progress.connect(self._on_repo_load_progress)
        self.controller.repo_load_cancelled.connect(self._on_repo_load_cancelled)
        self.controller.repo_loaded.connect(self._on_repo_loaded)
        self.controller.repo_load_failed.connect(self._on_repo_load_failed)
        self.controller.repo_loaded.connect(lambda *_: self._refresh_git_cell())
        self.controller.repo_loaded.connect(lambda *_: self._act_new_document.setEnabled(True))
        # A refused folder can leave the previous repo open.
        self.controller.repo_load_failed.connect(
            lambda *_: self._act_new_document.setEnabled(self.controller.service is not None)
        )

        # --- Restore last geometry --------------------------------------
        settings = make_settings()
        geom = settings.value(_GEOMETRY_KEY)
        if isinstance(geom, (bytes, bytearray, QByteArray)):
            self.restoreGeometry(geom)
            # A size saved before the map existed is widened once, to make
            # room for it; after that the window keeps the size the user
            # gave it (MELLON-GUI-SRS-137).
            widened = settings.value(_MAP_WIDENED_KEY, False, type=bool)
            if not widened and self.width() < _MIN_WIDTH_WITH_MAP:
                self.resize(1180, self.height())
        settings.setValue(_MAP_WIDENED_KEY, True)
        sizes = make_settings().value(_SPLITTER_KEY)
        if isinstance(sizes, (bytes, bytearray, QByteArray)):
            self._map_splitter.restoreState(sizes)

    # --- toolbar --------------------------------------------------------

    # Requirements: MELLON-GUI-SRS-146
    def _build_toolbar(self) -> None:
        tb = QToolBar("Project", self)
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        tb.setIconSize(QSize(24, 24))
        self.addToolBar(tb)
        self._toolbar = tb

        self._act_new_document = QAction(icons.icon("new_document"), "Document", self)
        self._act_new_document.setShortcut(QKeySequence("Ctrl+N"))
        self._act_new_document.setToolTip("New document (Ctrl+N)")
        self._act_new_document.triggered.connect(self._new_document)
        self._act_new_document.setEnabled(False)
        tb.addAction(self._act_new_document)

        ThemeManager.instance().theme_changed.connect(self._reapply_toolbar_icons)

    def _reapply_toolbar_icons(self, *_args) -> None:
        self._act_new_document.setIcon(icons.icon("new_document"))
        if hasattr(self, "_hamburger_btn"):
            self._hamburger_btn.setIcon(icons.icon("menu"))

    # --- menu -----------------------------------------------------------

    # Requirements: MELLON-GUI-SRS-4, MELLON-GUI-SRS-13, MELLON-GUI-SRS-140, MELLON-GUI-SRS-145,
    #   MELLON-GUI-SRS-147, MELLON-VER-SRS-297
    def _build_menus(self) -> QMenu:
        menu = QMenu(self)
        menu.setMinimumWidth(260)

        open_act = QAction("&Open Repository…", self)
        open_act.setShortcut(QKeySequence.StandardKey.Open)
        open_act.triggered.connect(self._prompt_open_repo)
        # Window-rooted action so the shortcut fires without a menu bar.
        self.addAction(open_act)
        menu.addAction(open_act)

        quit_act = QAction("&Quit", self)
        quit_act.setShortcut(QKeySequence.StandardKey.Quit)
        quit_act.triggered.connect(self.close)
        self.addAction(quit_act)
        menu.addAction(quit_act)

        menu.addSection("View")
        self._refresh_act = QAction("&Refresh", self)
        self._refresh_act.setShortcut(QKeySequence(Qt.Key.Key_F5))
        self._refresh_act.setToolTip("Re-read every document from disk")
        self._refresh_act.triggered.connect(self._refresh_documents)
        self.addAction(self._refresh_act)
        menu.addAction(self._refresh_act)

        menu.addSeparator()
        self._theme_actions = build_theme_menu(menu, self)

        menu.addSection("Help")
        about_act = QAction("&About Mellon…", self)
        about_act.triggered.connect(lambda: show_about(self))
        menu.addAction(about_act)

        return menu

    def _install_hamburger(self) -> None:
        tb = self._toolbar
        ham = QToolButton(self)
        ham.setText("Menu")
        ham.setIcon(icons.icon("menu"))
        ham.setToolTip("Menu")
        # MenuButtonPopup matches the Views/Filters buttons: Qt's split-button
        # chevron sits beside the icon instead of being overlaid on top of it.
        ham.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        ham.setMenu(self._main_menu)
        ham.clicked.connect(ham.showMenu)
        ham.setToolButtonStyle(tb.toolButtonStyle())
        ham.setAutoRaise(True)
        existing = tb.actions()
        if existing:
            first = existing[0]
            tb.insertWidget(first, ham)
            tb.insertSeparator(first)
        else:
            tb.addWidget(ham)
            tb.addSeparator()
        self._hamburger_btn = ham

    # --- disk freshness ---------------------------------------------------

    # Requirements: MELLON-GUI-SRS-40, MELLON-VER-SRS-297
    def event(self, e: QEvent) -> bool:  # type: ignore[override]
        # Coming back to the explorer: pick up documents another process
        # created or deleted, and refresh the git status cell.
        if (
            e.type() == QEvent.Type.WindowActivate
            and getattr(self, "controller", None) is not None
        ):
            self._check_doc_list_freshness()
            self._refresh_git_cell()
            self._refresh_merge_banner()
            self._check_map_freshness()
        return super().event(e)

    # --- merges -----------------------------------------------------------

    # Requirements: MELLON-VER-SRS-296
    def _refresh_merge_banner(self) -> None:
        root = self.controller.root
        self.merge_banner.show_state(merge.pending(root) if root else None)

    # Requirements: MELLON-VER-SRS-302
    def _resolve_merge(self) -> None:
        root = self.controller.root
        if root is None:
            return
        try:
            plan = merge.plan(root)
        except merge.MergeError as e:
            self._refresh_merge_banner()
            plain.warning(self, "Resolve merge", str(e))
            return
        dlg = MergeDialog(root, plan, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._refresh_documents()
        self._status.showMessage(
            f"Resolved {len(dlg.resolved())} file(s). Make the merge commit "
            "in your git client.",
            10000,
        )

    # --- folders in the documents list -----------------------------------

    def _on_folder_toggled(self, index, expanded: bool) -> None:
        if self._applying_folder_state:
            return
        path = ProjectTreeModel.folder_path_of(index)
        if path is None:
            return
        (self._collapsed.discard if expanded else self._collapsed.add)(path)

    def _apply_folder_state(self) -> None:
        """After the list is rebuilt: arrows only when there are folders,
        every folder expanded except those the user collapsed in this repo."""
        model = self._project_model
        self._project_view.setRootIsDecorated(model.has_folders())
        root = self.controller.root
        if root != self._collapsed_root:
            self._collapsed = set()
            self._collapsed_root = root
        self._applying_folder_state = True
        try:
            for idx in model.folder_indexes():
                path = ProjectTreeModel.folder_path_of(idx)
                self._project_view.setExpanded(idx, path not in self._collapsed)
        finally:
            self._applying_folder_state = False

    # Requirements: MELLON-GUI-SRS-40
    def _check_doc_list_freshness(self) -> None:
        root = self.controller.root
        if root is None or self._known_doc_folders is None:
            return
        fresh = doc_folder_names(root)
        if fresh == self._known_doc_folders:
            return
        svc = self.controller.service
        if svc is not None and svc.cache is not None:
            svc.cache.invalidate_all()
        self._project_model.refresh()
        self._known_doc_folders = fresh
        self._refresh_map()
        self._status.showMessage("Document list refreshed.", 4000)

    # Requirements: MELLON-GUI-SRS-39
    def _refresh_documents(self) -> None:
        """F5: drop the shared cache and re-list every document from disk,
        e.g. after a pull, or to re-check documents that failed to load."""
        root = self.controller.root
        svc = self.controller.service
        if root is None or svc is None:
            return
        if svc.cache is not None:
            svc.cache.invalidate_all()
        self._project_model.refresh()
        self._known_doc_folders = doc_folder_names(root)
        self._refresh_git_cell()
        self._refresh_merge_banner()
        self._refresh_map()
        self._status.showMessage(
            f"Refreshed: {self._load_summary()}.", 6000
        )

    def _load_summary(self) -> str:
        text = f"{len(self.controller.docs())} document(s)"
        failed = len(self.controller.load_errors())
        if failed:
            text += f", {failed} failed to load"
        return text

    # --- document map ---------------------------------------------------

    def _listen_to_service(self) -> None:
        """Redraw the map after edits made through this repo's service (in
        any Document Editor window): parents, links and objects change it."""
        svc = self.controller.service
        if svc is self._listened_service:
            return
        if self._listened_service is not None:
            self._listened_service.remove_change_listener(self._on_service_change)
        self._listened_service = svc
        if svc is not None:
            svc.add_change_listener(self._on_service_change)

    def _on_service_change(self, *_args) -> None:
        self._map_timer.start()

    def _refresh_map(self) -> None:
        """Draw the map from what is loaded and cached now, then take the
        missing suspect scans on another thread, one at a time, and redraw."""
        self._map_timer.stop()
        svc = self.controller.service
        self._map_generation += 1
        self._stop_scans()
        if svc is None or self.controller.root is None:
            self.map_pane.clear()
            return
        self._map_head = self._head()
        try:
            dmap = svc.document_map(scan=False)
        except ServiceError as e:
            self.map_pane.clear()
            self._status.showMessage(f"Document map: {e}", 6000)
            return
        self.map_pane.set_map(dmap)
        self.map_pane.set_open_documents(self._editor_windows)
        self.map_pane.select(self._current_list_doc())
        self._scan_queue = [b.doc_id for b in dmap.boxes if not b.failed and b.suspect is None]
        self._scan_total = len(self._scan_queue)
        if self._scan_queue:
            self._scan_next()
        else:
            self.map_pane.set_scanning(False)

    def _stop_scans(self) -> None:
        self._scan_queue = []
        self._scan_total = 0
        if self._scan_job is not None:
            self._scan_job.cancel()
            self._scan_job = None

    # Requirements: MELLON-TRACE-SRS-244, MELLON-TRACE-SRS-245
    def _scan_next(self) -> None:
        """Start the next scan the cache doesn't hold yet, or redraw the map
        when none is left. The scan runs on another thread, so the window
        keeps answering however long a first scan of a large document takes;
        it reads only the document as loaded and git, and its result is kept
        here, on the GUI thread."""
        svc = self.controller.service
        while self._scan_queue and svc is not None:
            done = self._scan_total - len(self._scan_queue)
            self.map_pane.set_scanning(True, done, self._scan_total)
            doc_id = self._scan_queue[0]
            try:
                scan = svc.suspect_scan_job(doc_id)
            except ServiceError:
                scan = None  # gone or failing since the map was drawn
            if scan is None:
                self._scan_queue.pop(0)
                continue
            job = Job(lambda _report, run=scan.run: run(), data=(self._map_generation, scan))
            job.signals.finished.connect(self._on_scan_finished)
            job.signals.failed.connect(self._on_scan_failed)
            self._scan_job = job
            job.start()
            return
        self._scan_queue = []
        self._scan_job = None
        self.map_pane.set_scanning(False)
        if svc is not None:
            try:
                self.map_pane.set_map(svc.document_map(scan=False))
            except ServiceError:
                pass

    def _scan_ended(self, job: Job) -> bool:
        """Whether `job` is the scan running now; it then leaves the queue."""
        if job is not self._scan_job or job.data[0] != self._map_generation:
            return False
        self._scan_job = None
        if self._scan_queue:
            self._scan_queue.pop(0)
        return True

    def _on_scan_finished(self, job: Job, statuses) -> None:
        if not self._scan_ended(job):
            return
        svc = self.controller.service
        if svc is not None:
            svc.store_suspect_scan(job.data[1], statuses)
        self._scan_next()

    def _on_scan_failed(self, job: Job, error: BaseException) -> None:
        if not self._scan_ended(job):
            return
        if isinstance(error, ServiceError) and error.code is ErrorCode.GIT:
            self._scan_queue = []  # no git: no suspect marks at all
        # Any other failure leaves that document's marks unknown.
        self._scan_next()

    def _check_map_freshness(self) -> None:
        """A commit (from an editor or a git client) changes suspect links:
        redraw when HEAD moved since the map was drawn."""
        if self.controller.service is None or self.controller.root is None:
            return
        if self._head() != self._map_head:
            self._refresh_map()

    def _head(self) -> str | None:
        svc = self.controller.service
        try:
            return svc.git_head()[1] if svc is not None else None
        except ServiceError:
            return None  # not a git repo: no suspect links to go stale

    def _current_list_doc(self) -> str | None:
        return ProjectTreeModel.doc_id_from_index(self._project_view.currentIndex())

    def _on_map_selected(self, doc_id: str) -> None:
        index = self._project_model.index_of_doc(doc_id)
        if not index.isValid():
            return
        self._syncing_selection = True
        try:
            self._project_view.setCurrentIndex(index)
            self._project_view.scrollTo(index)
        finally:
            self._syncing_selection = False

    def _on_list_current_changed(self, current, _previous) -> None:
        if self._syncing_selection:
            return
        self.map_pane.select(ProjectTreeModel.doc_id_from_index(current))

    # --- close ----------------------------------------------------------

    # Requirements: MELLON-GUI-SRS-14
    def closeEvent(self, event: QCloseEvent) -> None:
        make_settings().setValue(_GEOMETRY_KEY, self.saveGeometry())
        make_settings().setValue(_SPLITTER_KEY, self._map_splitter.saveState())
        self.controller.cancel_open(quiet=True)
        self._stop_scans()
        for w in list(self._editor_windows.values()):
            w.close()
        event.accept()

    # --- public API -----------------------------------------------------

    def open_repo(self, path: Path, *, background: bool = False) -> bool:
        """Open `path` as the repository. With `background`, the documents
        are read on another thread while the window shows how far it has
        come and offers Cancel (`RepoController.open_repo`)."""
        return self.controller.open_repo(path, background=background)

    # --- document opening -----------------------------------------------

    # Requirements: MELLON-GUI-SRS-36, MELLON-GUI-SRS-37, MELLON-GUI-SRS-38, MELLON-STORE-SRS-36
    def _open_document(self, doc_id: str) -> None:
        if doc_id in self._editor_windows:
            w = self._editor_windows[doc_id]
            w.raise_()
            w.activateWindow()
            return

        service = self.controller.require_service()
        try:
            service.get_document(doc_id)
        except ServiceError as e:
            # Broke on disk since the list was built (e.g. a pull with a
            # conflict): re-list from disk, so the document shows as failed
            # instead of vanishing, and report it instead of opening an editor.
            if service.cache is not None:
                service.cache.invalidate_all()
            err = self.controller.load_error(doc_id)
            self._project_model.refresh()
            self._show_load_error(
                doc_id, describe_load_error(err) if err is not None else str(e)
            )
            return
        w = DocumentEditorWindow(doc_id, service)
        w.window_closed.connect(self._on_editor_closed)
        w.controller.set_jump_handler(self._show_object)
        self._editor_windows[doc_id] = w
        w.show()

        doc = self.controller.document(doc_id)
        label = doc.metadata.title or doc_id
        display = f"{doc_id} — {label}" if label != doc_id else doc_id
        item = QListWidgetItem(display)
        item.setData(_DOC_ID_ROLE, doc_id)
        self._open_list.addItem(item)
        self.map_pane.set_open_documents(self._editor_windows)

    def _show_object(self, doc_id: str, obj_id: str) -> None:
        """MELLON-TRACE-SRS-100: show an object selected in its own
        document's Document Editor, opening the editor if it isn't open. The
        window the jump started from stays as it was."""
        self._open_document(doc_id)
        w = self._editor_windows.get(doc_id)
        if w is None:
            return  # the document doesn't load; `_open_document` said so
        w.controller.select_object(doc_id, obj_id)
        w.raise_()
        w.activateWindow()

    # Requirements: MELLON-GUI-SRS-38
    def _on_editor_closed(self, doc_id: str) -> None:
        self._editor_windows.pop(doc_id, None)
        self.map_pane.set_open_documents(self._editor_windows)
        for i in range(self._open_list.count()):
            item = self._open_list.item(i)
            if item is not None and item.data(_DOC_ID_ROLE) == doc_id:
                self._open_list.takeItem(i)
                break

    # --- view event handlers --------------------------------------------

    # Requirements: MELLON-STORE-SRS-36
    def _on_doc_activated(self, index) -> None:
        doc_id = ProjectTreeModel.doc_id_from_index(index)
        if doc_id is None:
            return  # a folder: the view expands it (double-click, arrow keys)
        self._activate_document(doc_id)

    def _activate_document(self, doc_id: str) -> None:
        """Open `doc_id` (or bring its editor to the front); for a document
        that fails to load, say why instead."""
        err = self.controller.load_error(doc_id)
        if err is not None:
            self._show_load_error(doc_id, describe_load_error(err))
            return
        self._open_document(doc_id)

    def _show_load_error(self, doc_id: str, details: str) -> None:
        plain.warning(
            self,
            "Document failed to load",
            f"{doc_id} could not be loaded:\n\n{details}\n\n"
            "Fix the file (for a merge conflict, use Resolve merge… on the "
            "banner, or your git client), then press F5 to refresh.",
        )

    def _on_open_item_activated(self, index) -> None:
        item = self._open_list.item(index.row())
        if item is None:
            return
        doc_id = item.data(_DOC_ID_ROLE)
        if doc_id in self._editor_windows:
            w = self._editor_windows[doc_id]
            w.raise_()
            w.activateWindow()

    # Requirements: MELLON-EDIT-SRS-18
    def _new_document(self) -> None:
        if self.controller.service is None:
            return
        folder = ProjectTreeModel.folder_from_index(self._project_view.currentIndex()) or ""
        dlg = NewDocumentDialog(
            self.controller, self, folder=folder,
            folders=self._project_model.folder_paths(),
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        doc_id = dlg.doc_id()
        try:
            self.controller.require_service().create_document(
                doc_id, title=dlg.title(), folder=dlg.folder()
            )
        except ServiceError as e:
            plain.warning(self, "Create document failed", str(e))
            return
        self._project_model.refresh()
        if self.controller.root is not None:
            self._known_doc_folders = doc_folder_names(self.controller.root)
        self._refresh_map()
        index = self._project_model.index_of_doc(doc_id)
        if index.isValid():
            self._project_view.setCurrentIndex(index)
        where = f" in {dlg.folder()}" if dlg.folder() else ""
        self._status.showMessage(f"Created document {doc_id}{where}", 3000)
        self._open_document(doc_id)

    # Requirements: MELLON-GUI-SRS-4
    def _prompt_open_repo(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            "Open mellon repository",
            str(self.controller.root or Path.cwd()),
        )
        if path:
            self.open_repo(Path(path), background=True)

    # --- controller handlers --------------------------------------------

    # Requirements: MELLON-GUI-SRS-240, MELLON-GUI-SRS-241, MELLON-GUI-SRS-242
    def _on_repo_load_started(self, root: str) -> None:
        self._open_bar.setRange(0, 0)  # busy until the documents are found
        self._open_progress.setVisible(True)
        self._status.showMessage(f"Opening {root}: finding documents…")
        if self.controller.service is None:
            self.map_pane.show_message(f"Opening {Path(root).name}…")

    def _on_repo_load_progress(self, done: int, found: int) -> None:
        root = self.controller.opening
        self._open_bar.setRange(0, max(found, 1))
        self._open_bar.setValue(done)
        self._status.showMessage(f"Opening {root}: read {done} of {found} document(s)…")

    def _end_open_progress(self) -> None:
        self._open_progress.setVisible(False)

    # Requirements: MELLON-GUI-SRS-243
    def _on_repo_load_cancelled(self, root: str) -> None:
        self._end_open_progress()
        current = self.controller.root
        if current is not None:
            self._status.showMessage(f"Stopped opening {root}; {current} is still open.")
        else:
            self.map_pane.clear()
            self._status.showMessage(f"Stopped opening {root}.")

    # Requirements: MELLON-GUI-SRS-6, MELLON-VER-SRS-297
    def _on_repo_loaded(self, root: str) -> None:
        self._end_open_progress()
        # Editors keep the service they were opened with, so a window from
        # the previous repo would edit and commit there. Close those (each
        # close also drops its OPEN entry) so the doc id isn't reused.
        for w in list(self._editor_windows.values()):
            if w.controller.root != Path(root):
                w.close()
        self._known_doc_folders = doc_folder_names(root)
        self._listen_to_service()
        self._refresh_map()
        self.setWindowTitle(f"{Path(root).name} — Project Explorer — Mellon")
        self._status.showMessage(f"Loaded {self._load_summary()} from {root}")
        self._refresh_merge_banner()

    def _on_repo_load_failed(self, root: str, message: str) -> None:
        self._end_open_progress()
        current = self.controller.root
        if current is not None:
            # Refused before loading (e.g. a subfolder of the clone was
            # picked): the repo that was open stays open.
            self._status.showMessage(f"Did not open {root}; {current} is still open.")
        else:
            self.setWindowTitle("Project Explorer — Mellon")
            # No repo is open now; don't keep listing the previous one's docs.
            self._project_model.refresh()
            self._stop_scans()
            self.map_pane.clear()
            self._status.showMessage(f"Failed to open {root}")
        plain.warning(self, "Could not open repository", message)

    # Requirements: MELLON-GUI-SRS-115, MELLON-VER-SRS-182, MELLON-VER-SRS-375
    def _refresh_git_cell(self) -> None:
        root = self.controller.root
        if root is None:
            self._git_cell.setText("")
            self._git_cell.setToolTip("")
            return
        try:
            repo, _ = discover_repo(root)
        except GitError:
            self._git_cell.setText("")
            self._git_cell.setToolTip("not inside a git repo")
            return
        branch, short = head_summary(repo)
        if short is None:
            text = "(no commits)"
        elif branch is None:
            text = f"detached @ {short}"
        else:
            text = f"{branch} @ {short}"
        try:
            n = len(self.controller.service.uncommitted_document_paths())
        except Exception:  # noqa: BLE001
            n = 0
        if n:
            text += f" · {n} dirty"
        self._git_cell.setText(text)
        self._git_cell.setToolTip(
            "HEAD is detached. Commits made here won't be on any branch."
            if branch is None and short is not None
            else f"{n} document file(s) with uncommitted changes"
            if n
            else "no uncommitted document changes"
        )
