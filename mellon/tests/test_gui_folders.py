"""The Project Explorer's documents list with documents in grouping folders."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from mellon.editor import create_document


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@x", *args],
        check=True, capture_output=True,
    )


@pytest.fixture
def folder_repo(tmp_path: Path) -> Path:
    """GLOSS at the root; SYS in System/; SRS in Software/; STS in
    Software/Verification/; all committed."""
    _git(tmp_path, "init", "-q")
    create_document(tmp_path, "GLOSS", title="Glossary")
    create_document(tmp_path, "SYS", title="System", folder="System")
    create_document(tmp_path, "SRS", title="Software", parents=["SYS"], folder="Software")
    create_document(tmp_path, "STS", title="Tests", parents=["SRS"], folder="Software/Verification")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "seed")
    return tmp_path


def _explorer(qtbot, root: Path):
    from mellon.gui.project_explorer_window import ProjectExplorerWindow

    w = ProjectExplorerWindow()
    qtbot.addWidget(w)
    assert w.open_repo(root)
    return w


def _rows(w) -> list[str]:
    """The list as indented text, folders marked [-] expanded or [+] collapsed."""
    from mellon.gui.models.project_tree import ProjectTreeModel

    m, v, out = w._project_model, w._project_view, []

    def walk(parent, depth: int) -> None:
        for r in range(m.rowCount(parent)):
            i = m.index(r, 0, parent)
            mark = ""
            if ProjectTreeModel.folder_path_of(i) is not None:
                mark = "[-] " if v.isExpanded(i) else "[+] "
            out.append("  " * depth + mark + i.data())
            walk(i, depth + 1)

    walk(m.index(-1, -1), 0)
    return out


def _folder_index(w, path: str):
    from mellon.gui.models.project_tree import ProjectTreeModel

    return next(
        i for i in w._project_model.folder_indexes()
        if ProjectTreeModel.folder_path_of(i) == path
    )


def test_documents_list_mirrors_the_folders(qtbot, folder_repo: Path) -> None:
    w = _explorer(qtbot, folder_repo)
    assert _rows(w) == [
        "[-] Software (2)",
        "  [-] Verification (1)",
        "    STS — Tests",
        "  SRS — Software",
        "[-] System (1)",
        "  SYS — System",
        "GLOSS — Glossary",
    ]
    assert w._project_view.rootIsDecorated()


def test_a_repo_without_folders_stays_a_flat_list(qtbot, folder_repo: Path) -> None:
    for rel in ("System/SYS", "Software/SRS", "Software/Verification/STS"):
        shutil.move(str(folder_repo / rel), str(folder_repo / Path(rel).name))
    w = _explorer(qtbot, folder_repo)
    assert _rows(w) == ["GLOSS — Glossary", "SRS — Software", "STS — Tests", "SYS — System"]
    assert not w._project_view.rootIsDecorated()


def test_a_document_that_fails_to_load_is_listed_in_its_folder(qtbot, folder_repo: Path) -> None:
    (folder_repo / "Software" / "SRS" / "SRS.xml").write_text("<<<<<<< broken", encoding="utf-8")
    w = _explorer(qtbot, folder_repo)
    assert "  SRS — failed to load" in _rows(w)


def test_collapsed_folders_stay_collapsed_after_refresh(qtbot, folder_repo: Path) -> None:
    w = _explorer(qtbot, folder_repo)
    w._project_view.collapse(_folder_index(w, "Software"))
    w._refresh_documents()
    assert _rows(w)[0] == "[+] Software (2)"
    assert _rows(w)[4] == "[-] System (1)"
    # A repository opened afresh starts with every folder expanded.
    other = folder_repo.parent / "other"
    shutil.copytree(folder_repo, other)
    assert w.open_repo(other)
    assert _rows(w)[0] == "[-] Software (2)"


def test_list_notices_a_document_moved_into_another_folder(qtbot, folder_repo: Path) -> None:
    w = _explorer(qtbot, folder_repo)
    shutil.move(str(folder_repo / "GLOSS"), str(folder_repo / "System" / "GLOSS"))
    w._check_doc_list_freshness()
    assert "[-] System (2)" in _rows(w)
    assert "GLOSS — Glossary" not in _rows(w)


def test_new_document_starts_in_the_selected_folder(qtbot, folder_repo: Path, monkeypatch) -> None:
    from PySide6.QtWidgets import QDialog

    from mellon.gui.dialogs import new_document

    w = _explorer(qtbot, folder_repo)
    w._project_view.setCurrentIndex(w._project_model.index_of_doc("STS"))
    seen = {}

    def fake_exec(dlg):
        seen["folder"] = dlg.folder()
        dlg._id_edit.setText("STS2")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(new_document.NewDocumentDialog, "exec", fake_exec)
    monkeypatch.setattr(w, "_open_document", lambda doc_id: None)
    w._new_document()
    assert seen["folder"] == "Software/Verification"
    assert (folder_repo / "Software" / "Verification" / "STS2" / "STS2.xml").is_file()
    assert "    STS2" in _rows(w)


def test_new_document_dialog_checks_the_folder(qtbot, folder_repo: Path) -> None:
    from mellon.gui.dialogs.new_document import NewDocumentDialog

    w = _explorer(qtbot, folder_repo)
    dlg = NewDocumentDialog(w.controller, w, folder="", folders=w._project_model.folder_paths())
    qtbot.addWidget(dlg)
    dlg._id_edit.setText("NEW")
    assert dlg._ok_button.isEnabled() and dlg.folder() == ""
    dlg._folder_combo.setEditText("Hardware\\Boards")  # new folders are fine
    assert dlg._ok_button.isEnabled() and dlg.folder() == "Hardware/Boards"
    dlg._folder_combo.setEditText("Software/SRS/inside")
    assert not dlg._ok_button.isEnabled()
    assert "Software/SRS is a document" in dlg._hint.text()
    dlg._folder_combo.setEditText(".hidden")
    assert not dlg._ok_button.isEnabled()
    dlg._folder_combo.setEditText("System")
    dlg._id_edit.setText("SRS")  # used in another folder
    assert not dlg._ok_button.isEnabled()


def test_folders_without_documents_are_not_shown(qtbot, folder_repo: Path) -> None:
    (folder_repo / "Empty" / "Deeper").mkdir(parents=True)
    (folder_repo / "Notes").mkdir()
    (folder_repo / "Notes" / "readme.txt").write_text("not a document", encoding="utf-8")
    w = _explorer(qtbot, folder_repo)
    assert not any("Empty" in r or "Notes" in r for r in _rows(w))
