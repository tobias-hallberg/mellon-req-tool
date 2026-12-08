"""Project-tree model: the documents in the current repo, in their folders.

A `QStandardItemModel` with one item per doc, nested under one item per
grouping folder (a folder that holds documents but isn't one). In a repo
without grouping folders the list is flat. Each document item stores its
doc_id in `DOC_ID_ROLE` so the view can retrieve it on click; a folder item
stores its path relative to the repo root (`/` separators) in `FOLDER_ROLE`
and shows how many documents are under it. Documents that failed to load
are listed too, under their folder (greyed, with a warning icon and the load
error as tooltip), and carry their `DocLoadError` in `LOAD_ERROR_ROLE`.
Within a folder, folders come first, then documents, each in name order.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPalette, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QApplication, QStyle

from ...repo import DocLoadError
from .. import plain
from ..controller import RepoController, describe_load_error


DOC_ID_ROLE = Qt.ItemDataRole.UserRole + 1
LOAD_ERROR_ROLE = Qt.ItemDataRole.UserRole + 2
FOLDER_ROLE = Qt.ItemDataRole.UserRole + 3


class _Folder:
    def __init__(self, path: str) -> None:
        self.path = path
        self.folders: dict[str, _Folder] = {}
        self.docs: list[tuple[str, QStandardItem]] = []

    def count(self) -> int:
        return len(self.docs) + sum(f.count() for f in self.folders.values())


class ProjectTreeModel(QStandardItemModel):
    # After every rebuild, so the view can restore which folders are collapsed.
    rebuilt = Signal()

    def __init__(self, controller: RepoController) -> None:
        super().__init__()
        self._controller = controller
        self._has_folders = False
        self.setHorizontalHeaderLabels(["Documents"])
        controller.repo_loaded.connect(self._rebuild)
        self._rebuild()

    def _group_parts(self, folder: Path) -> tuple[str, ...]:
        """The grouping folders above a document folder, root first."""
        root = self._controller.root
        if root is None:
            return ()
        try:
            rel = Path(folder).resolve().relative_to(Path(root).resolve())
        except (ValueError, OSError):
            return ()
        return rel.parts[:-1]

    # Requirements: MELLON-GUI-SRS-33, MELLON-STORE-SRS-27, MELLON-STORE-SRS-35
    def _rebuild(self, *_args) -> None:
        self.removeRows(0, self.rowCount())
        tree = _Folder("")

        def place(folder: Path, doc_id: str, item: QStandardItem) -> None:
            node = tree
            for part in self._group_parts(folder):
                if part not in node.folders:
                    path = f"{node.path}/{part}" if node.path else part
                    node.folders[part] = _Folder(path)
                node = node.folders[part]
            node.docs.append((doc_id, item))

        for doc_id, loaded in self._controller.docs().items():
            label = loaded.document.metadata.title or doc_id
            item = QStandardItem(f"{doc_id} — {label}" if label != doc_id else doc_id)
            item.setData(doc_id, DOC_ID_ROLE)
            item.setEditable(False)
            place(loaded.folder, doc_id, item)
        for err in self._controller.load_errors():
            item = QStandardItem(f"{err.doc_id} — failed to load")
            item.setData(err.doc_id, DOC_ID_ROLE)
            item.setData(err, LOAD_ERROR_ROLE)
            item.setToolTip(plain.text(describe_load_error(err)))
            item.setEditable(False)
            place(err.folder, err.doc_id, item)

        self._has_folders = bool(tree.folders)
        self._fill(self.invisibleRootItem(), tree)
        self.rebuilt.emit()

    def _fill(self, parent: QStandardItem, node: _Folder) -> None:
        for name in sorted(node.folders, key=lambda n: (n.casefold(), n)):
            sub = node.folders[name]
            item = QStandardItem(f"{name} ({sub.count()})")
            item.setData(sub.path, FOLDER_ROLE)
            item.setToolTip(f"{sub.path}/ — {sub.count()} document(s)")
            item.setEditable(False)
            self._fill(item, sub)
            parent.appendRow(item)
        for _doc_id, item in sorted(node.docs, key=lambda r: r[0]):
            parent.appendRow(item)

    def has_folders(self) -> bool:
        """True when any document sits in a grouping folder."""
        return self._has_folders

    def folder_indexes(self) -> list:
        """The index of every folder item, parents before children."""
        out = []

        def walk(parent) -> None:
            for row in range(self.rowCount(parent)):
                idx = self.index(row, 0, parent)
                if idx.data(FOLDER_ROLE) is not None:
                    out.append(idx)
                    walk(idx)

        walk(self.index(-1, -1))
        return out

    def index_of_doc(self, doc_id: str):
        """The index of `doc_id`'s item, or an invalid index."""
        matches = self.match(
            self.index(0, 0), DOC_ID_ROLE, doc_id, 1,
            Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive,
        )
        return matches[0] if matches else self.index(-1, -1)

    # Requirements: MELLON-STORE-SRS-34
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DecorationRole and super().data(index, FOLDER_ROLE) is not None:
            return QApplication.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        # Colour and icon for failed documents are resolved at paint time so
        # they follow theme switches.
        if role in (Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.DecorationRole):
            if super().data(index, LOAD_ERROR_ROLE) is not None:
                if role == Qt.ItemDataRole.DecorationRole:
                    return QApplication.style().standardIcon(
                        QStyle.StandardPixmap.SP_MessageBoxWarning
                    )
                return QApplication.palette().color(
                    QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text
                )
        return super().data(index, role)

    def refresh(self) -> None:
        """Re-read documents from the controller. Call after creating/deleting a doc."""
        self._rebuild()

    @staticmethod
    def doc_id_from_index(index) -> str | None:
        if not index.isValid():
            return None
        return index.data(DOC_ID_ROLE)

    def folder_paths(self) -> list[str]:
        """Every grouping folder's path, in list order."""
        return [i.data(FOLDER_ROLE) for i in self.folder_indexes()]

    @staticmethod
    def folder_path_of(index) -> str | None:
        """A folder item's path; None for anything else."""
        return index.data(FOLDER_ROLE) if index.isValid() else None

    @staticmethod
    def folder_from_index(index) -> str | None:
        """The folder an index stands for: a folder item's own path, the
        grouping folder holding a document ("" at the root), or None."""
        if not index.isValid():
            return None
        path = index.data(FOLDER_ROLE)
        if path is not None:
            return path
        parent = index.parent()
        return parent.data(FOLDER_ROLE) if parent.isValid() else ""

    @staticmethod
    def load_error_from_index(index) -> DocLoadError | None:
        """The load error of a document that failed to load, else None."""
        if not index.isValid():
            return None
        return index.data(LOAD_ERROR_ROLE)
