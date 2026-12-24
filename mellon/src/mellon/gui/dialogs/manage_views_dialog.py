"""Modal dialog for renaming and deleting saved views.

The dialog mutates the document directly via the controller and closes when
the user clicks Close. Each Rename/Delete operation is committed-to-disk
immediately (callers commit to git via the standard commit dialog).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..controller import RepoController
from .. import plain


class ManageViewsDialog(QDialog):
    def __init__(
        self,
        controller: RepoController,
        doc_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._doc_id = doc_id
        self.setWindowTitle("Manage views")
        self.resize(360, 320)

        self._list = QListWidget()
        self._list.itemSelectionChanged.connect(self._update_buttons)

        self._rename_btn = QPushButton("Rename…")
        self._rename_btn.clicked.connect(self._rename_selected)
        self._delete_btn = QPushButton("Delete")
        self._delete_btn.clicked.connect(self._delete_selected)

        side = QVBoxLayout()
        side.addWidget(self._rename_btn)
        side.addWidget(self._delete_btn)
        side.addStretch(1)

        body = QHBoxLayout()
        body.addWidget(self._list, 1)
        body.addLayout(side)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)

        layout = QVBoxLayout(self)
        self._none = QLabel("This document has no saved views. Make one from the Views menu.")
        self._none.setStyleSheet("color: palette(mid);")
        self._none.setWordWrap(True)
        layout.addWidget(self._none)
        layout.addLayout(body)
        layout.addWidget(buttons)

        self._reload()

    def _reload(self) -> None:
        self._list.clear()
        doc = self._current_doc()
        if doc is None:
            self._update_buttons()
            return
        for view in doc.views:
            item = QListWidgetItem(view.name)
            item.setData(Qt.ItemDataRole.UserRole, view.slug)
            self._list.addItem(item)
        self._update_buttons()

    def _current_doc(self):
        return self._controller.document(self._doc_id)

    def _selected_slug(self) -> str | None:
        items = self._list.selectedItems()
        if not items:
            return None
        return items[0].data(Qt.ItemDataRole.UserRole)

    def _existing_names_excluding(self, slug: str | None) -> set[str]:
        doc = self._current_doc()
        if doc is None:
            return set()
        return {v.name for v in doc.views if v.slug != slug}

    def _update_buttons(self) -> None:
        self._none.setVisible(self._list.count() == 0)
        has_selection = self._selected_slug() is not None
        self._rename_btn.setEnabled(has_selection)
        self._delete_btn.setEnabled(has_selection)

    # Requirements: MELLON-EDIT-SRS-331
    def _rename_selected(self) -> None:
        slug = self._selected_slug()
        if slug is None:
            return
        doc = self._current_doc()
        if doc is None:
            return
        current = next((v.name for v in doc.views if v.slug == slug), "")
        new_name, accepted = QInputDialog.getText(
            self, "Rename view", "New name:", text=current
        )
        if not accepted:
            return
        new_name = new_name.strip()
        if not new_name:
            return
        existing = {n.casefold() for n in self._existing_names_excluding(slug)}
        if new_name.casefold() in existing:
            plain.warning(
                self, "Name in use",
                f"A view named {new_name!r} already exists.",
            )
            return
        try:
            self._controller.rename_view(self._doc_id, slug, new_name)
        except Exception as exc:  # surface editor errors as a dialog
            plain.warning(self, "Rename failed", str(exc))
            return
        self._reload()

    # Requirements: MELLON-EDIT-SRS-332
    def _delete_selected(self) -> None:
        slug = self._selected_slug()
        if slug is None:
            return
        doc = self._current_doc()
        view = next((v for v in (doc.views if doc else ()) if v.slug == slug), None)
        if view is None:
            return
        confirm = plain.question(
            self, "Delete view",
            f"Delete view {view.name!r}? This removes its XML file.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            self._controller.delete_view(self._doc_id, slug)
        except Exception as exc:
            plain.warning(self, "Delete failed", str(exc))
            return
        self._reload()
