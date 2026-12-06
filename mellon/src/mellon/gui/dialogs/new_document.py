"""Modal dialog for creating a new document.

Collects a document id (validated against the same regex as
`mellon.editor._DOC_ID_RE`), an optional title and the grouping folder to
create it in: prefilled from the documents list's selection, chosen from the
existing folders, or typed (a folder that doesn't exist yet is created). The dialog does not touch
the service itself — the caller invokes `DocumentService.create_document()`
after the dialog accepts so error dialogs surface on the main window.
"""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from ...editor import _FOLDER_PART_RE
from ..controller import RepoController


_DOC_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ROOT_LABEL = "Repository root"


class NewDocumentDialog(QDialog):
    def __init__(
        self,
        controller: RepoController,
        parent: QWidget | None = None,
        *,
        folder: str = "",
        folders: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self.setWindowTitle("New document")
        self.resize(420, 170)

        self._folder_combo = QComboBox()
        self._folder_combo.setEditable(True)
        self._folder_combo.addItem("")
        for path in folders or []:
            self._folder_combo.addItem(path)
        self._folder_combo.lineEdit().setPlaceholderText(_ROOT_LABEL)
        self._folder_combo.setEditText(folder)
        self._folder_combo.setToolTip(
            "The folder to create the document in, relative to the repository "
            "root, e.g. Hardware/Specs. Leave empty for the root. A folder that "
            "doesn't exist yet is created."
        )
        # Folders that are documents: a new document can't go inside one.
        self._doc_folders = self._document_folder_paths()

        self._id_edit = QLineEdit()
        self._id_edit.setPlaceholderText("e.g. VCU3-SRS")

        self._title_edit = QLineEdit()
        self._title_edit.setPlaceholderText("Optional")

        self._hint = QLabel("")
        self._hint.setStyleSheet("color: palette(mid); font-size: 10pt;")
        self._hint.setTextFormat(Qt.TextFormat.PlainText)

        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._buttons.accepted.connect(self.accept)
        self._buttons.rejected.connect(self.reject)
        self._ok_button = self._buttons.button(QDialogButtonBox.StandardButton.Ok)

        form = QFormLayout()
        form.addRow("Document ID:", self._id_edit)
        form.addRow("Title:", self._title_edit)
        form.addRow("Folder:", self._folder_combo)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self._hint)
        layout.addWidget(self._buttons)

        self._id_edit.textChanged.connect(self._revalidate)
        self._folder_combo.editTextChanged.connect(self._revalidate)
        self._revalidate()
        self._id_edit.setFocus()

    def _revalidate(self) -> None:
        text = self._id_edit.text().strip()
        if not text:
            self._hint.setText("")
            self._ok_button.setEnabled(False)
            return
        if not _DOC_ID_RE.match(text):
            self._hint.setText("Use letters, digits, hyphens, underscores only.")
            self._ok_button.setEnabled(False)
            return
        if text in self._controller.docs() or any(
            e.doc_id == text for e in self._controller.load_errors()
        ):
            self._hint.setText(f"A document named {text!r} already exists.")
            self._ok_button.setEnabled(False)
            return
        problem = self._folder_problem(self.folder())
        if problem:
            self._hint.setText(problem)
            self._ok_button.setEnabled(False)
            return
        self._hint.setText("")
        self._ok_button.setEnabled(True)

    def _document_folder_paths(self) -> set[str]:
        root = self._controller.root
        if root is None:
            return set()
        out: set[str] = set()
        folders = [d.folder for d in self._controller.docs().values()]
        folders += [e.folder for e in self._controller.load_errors()]
        for f in folders:
            try:
                out.add(Path(f).resolve().relative_to(Path(root).resolve()).as_posix())
            except (ValueError, OSError):
                continue
        return out

    def _folder_problem(self, folder: str) -> str:
        parts = [p for p in folder.split("/") if p]
        for i, part in enumerate(parts):
            if not _FOLDER_PART_RE.match(part):
                return (
                    f"Folder {part!r}: use letters, digits, spaces, dots, hyphens "
                    "or underscores, and don't start with a dot."
                )
            if "/".join(parts[: i + 1]) in self._doc_folders:
                return f"{'/'.join(parts[: i + 1])} is a document; pick a folder outside it."
        return ""

    def doc_id(self) -> str:
        return self._id_edit.text().strip()

    def title(self) -> str:
        return self._title_edit.text().strip()

    def folder(self) -> str:
        """The folder to create the document in, relative to the repo root
        with `/` separators; "" for the root."""
        text = self._folder_combo.currentText().replace("\\", "/").strip()
        return "/".join(p.strip() for p in text.split("/") if p.strip())
