from __future__ import annotations

import os
import sys
from pathlib import Path

import pygit2
import pytest

import mellon.mcp.server as mcp_server
from mellon import (
    LinkState,
    discover_documents,
    load_all,
    repo_incoming_links,
    scan_repo,
)
from mellon.loader import LoaderError, load_document
from mellon.repo import (
    DocLoadError,
    doc_folder_names,
    folders_fingerprint,
    parent_doc_ids,
)
from tests.test_suspects import (
    DOC_MANIFEST,
    DOC_OBJ,
    PARENT_MANIFEST,
    PARENT_OBJ_V1,
    _commit_all,
    _link_xml,
)
from tests.store_support import (  # MELLON-STORE-SRS blind tests
    CONFLICTED_DOC_1,
    CONFLICT_HINT,
    DECL,
    links_xml,
    load_with_errors,
    make_doc,
    manifest_xml,
    object_xml,
    write,
)


@pytest.fixture
def two_doc_repo(tmp_path: Path):
    """Build a repo with PARENT + DOC, DOC-1 satisfies PARENT-42."""
    parent = tmp_path / "PARENT"
    (parent / "objects").mkdir(parents=True)
    (parent / "PARENT.xml").write_text(PARENT_MANIFEST, encoding="utf-8")
    (parent / "objects" / "PARENT-42.xml").write_text(PARENT_OBJ_V1, encoding="utf-8")

    doc = tmp_path / "DOC"
    (doc / "objects").mkdir(parents=True)
    (doc / "links").mkdir()
    (doc / "DOC.xml").write_text(DOC_MANIFEST, encoding="utf-8")
    (doc / "objects" / "DOC-1.xml").write_text(DOC_OBJ, encoding="utf-8")

    repo = pygit2.init_repository(str(tmp_path))
    (doc / "links" / "DOC-1.xml").write_text(_link_xml("0000000"), encoding="utf-8")
    c1 = _commit_all(repo, "init")
    (doc / "links" / "DOC-1.xml").write_text(_link_xml(c1), encoding="utf-8")
    _commit_all(repo, "ack")
    return tmp_path, parent, doc, c1


def test_discover_documents(two_doc_repo):
    root, parent, doc, _c1 = two_doc_repo
    # Sprinkle some noise the discoverer should skip.
    (root / ".hidden").mkdir()
    (root / "not-a-doc").mkdir()
    (root / "not-a-doc" / "README.txt").write_text("hi", encoding="utf-8")

    found = discover_documents(root)
    assert sorted(p.name for p in found) == ["DOC", "PARENT"]


def test_load_all_returns_keyed_docs(two_doc_repo):
    root, _parent, _doc, _c1 = two_doc_repo
    docs = load_all(root)
    assert set(docs) == {"DOC", "PARENT"}
    assert docs["DOC"].document.id == "DOC"
    assert "DOC-1" in docs["DOC"].document.objects


def test_parent_doc_ids(two_doc_repo):
    root, _parent, _doc, _c1 = two_doc_repo
    docs = load_all(root)
    # DOC links up to PARENT (DOC-1 satisfies PARENT-42).
    assert parent_doc_ids(docs, "DOC") == {"PARENT"}
    # PARENT has no outgoing links — no parents.
    assert parent_doc_ids(docs, "PARENT") == set()
    # Unknown doc → empty set, no exception.
    assert parent_doc_ids(docs, "NOPE") == set()


def test_repo_incoming_links(two_doc_repo):
    root, _parent, _doc, _c1 = two_doc_repo
    docs = load_all(root)
    hits = repo_incoming_links(docs, "PARENT", "PARENT-42")
    assert len(hits) == 1
    src_doc, src_id, link = hits[0]
    assert (src_doc, src_id) == ("DOC", "DOC-1")
    assert link.type == "satisfies"

    assert repo_incoming_links(docs, "PARENT", "PARENT-99") == []


def test_scan_repo_covers_every_doc(two_doc_repo):
    root, _parent, _doc, _c1 = two_doc_repo
    result = scan_repo(root)
    assert set(result) == {"DOC", "PARENT"}
    assert result["PARENT"] == []  # no outgoing links
    assert len(result["DOC"]) == 1
    assert result["DOC"][0].state is LinkState.OK


def test_folders_fingerprint_stable(two_doc_repo):
    _root, parent, doc, _c1 = two_doc_repo
    assert folders_fingerprint([parent, doc]) == folders_fingerprint([parent, doc])


def test_folders_fingerprint_detects_edit(two_doc_repo):
    import os

    _root, parent, doc, _c1 = two_doc_repo
    before = folders_fingerprint([doc])
    target = doc / "objects" / "DOC-1.xml"
    # mtime-only change (same content/size) must be enough on its own.
    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert folders_fingerprint([doc]) != before


def test_folders_fingerprint_detects_add_and_delete(two_doc_repo):
    _root, _parent, doc, _c1 = two_doc_repo
    before = folders_fingerprint([doc])
    extra = doc / "objects" / "DOC-2.xml"
    extra.write_text("<object id='DOC-2'/>", encoding="utf-8")
    with_add = folders_fingerprint([doc])
    assert with_add != before
    extra.unlink()
    # Same content/mtimes as before the add → back to the original.
    assert folders_fingerprint([doc]) == before


def test_folders_fingerprint_is_union_over_folders(two_doc_repo):
    _root, parent, doc, _c1 = two_doc_repo
    both = folders_fingerprint([parent, doc])
    assert folders_fingerprint([parent]) | folders_fingerprint([doc]) == both


def test_folders_fingerprint_skips_missing_folder(two_doc_repo):
    _root, parent, doc, _c1 = two_doc_repo
    ghost = doc.parent / "GHOST"
    assert folders_fingerprint([parent, ghost]) == folders_fingerprint([parent])


def test_doc_folder_names(two_doc_repo):
    root, _parent, _doc, _c1 = two_doc_repo
    (root / ".hidden").mkdir()
    (root / "not-a-doc").mkdir()
    (root / "not-a-doc" / "README.txt").write_text("hi", encoding="utf-8")
    assert doc_folder_names(root) == {"DOC", "PARENT"}


def test_doc_folder_names_missing_root_is_empty(tmp_path):
    assert doc_folder_names(tmp_path / "nope") == frozenset()


def test_discover_documents_missing_root_raises_loader_error(tmp_path):
    from mellon.loader import LoaderError

    with pytest.raises(LoaderError, match="cannot read repo root"):
        discover_documents(tmp_path / "nope")
    with pytest.raises(LoaderError, match="cannot read repo root"):
        load_all(tmp_path / "nope")


def _write_merge_conflict(path: Path) -> None:
    """Rewrite object file `path` the way a conflicted `git merge` leaves it."""
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<object id="{path.stem}">\n'
        "<<<<<<< HEAD\n"
        "  <description>ours</description>\n"
        "=======\n"
        "  <description>theirs</description>\n"
        ">>>>>>> feature\n"
        "</object>\n",
        encoding="utf-8",
    )


def test_discover_documents_keeps_a_document_that_fails_to_load(two_doc_repo):
    root, _parent, doc, _c1 = two_doc_repo
    _write_merge_conflict(doc / "objects" / "DOC-1.xml")
    assert [p.name for p in discover_documents(root)] == ["DOC", "PARENT"]


def test_load_all_reports_each_document_read(two_doc_repo):
    root = two_doc_repo[0]
    (root / "BROKEN").mkdir()
    (root / "BROKEN" / "BROKEN.xml").write_text("<broken", encoding="utf-8")
    calls: list[tuple[int, int]] = []
    errors: list = []
    docs = load_all(root, load_errors=errors, progress=lambda d, n: calls.append((d, n)))
    # Found first, then one call per document, a failed one included.
    assert calls == [(0, 3), (1, 3), (2, 3), (3, 3)]
    assert len(docs) == 2 and len(errors) == 1


def test_load_all_stops_when_progress_raises(two_doc_repo):
    class Stop(Exception):
        pass

    def progress(done: int, _found: int) -> None:
        if done == 1:
            raise Stop

    with pytest.raises(Stop):
        load_all(two_doc_repo[0], progress=progress)


def test_load_all_parses_each_document_once(two_doc_repo, monkeypatch):
    import mellon.repo as repo_mod

    root, _parent, _doc, _c1 = two_doc_repo
    loaded: list[str] = []
    real_load = repo_mod.load_document

    def counting_load(folder):
        loaded.append(Path(folder).name)
        return real_load(folder)

    monkeypatch.setattr(repo_mod, "load_document", counting_load)
    load_all(root)
    assert sorted(loaded) == ["DOC", "PARENT"]


def test_load_all_records_merge_conflict_as_load_error(two_doc_repo):
    root, _parent, doc, _c1 = two_doc_repo
    bad = doc / "objects" / "DOC-1.xml"
    _write_merge_conflict(bad)

    errors: list[DocLoadError] = []
    docs = load_all(root, load_errors=errors)
    assert set(docs) == {"PARENT"}
    (err,) = errors
    assert (err.doc_id, err.folder, err.file, err.line) == ("DOC", doc, bad, 3)
    assert "XML parse error" in err.message
    assert err.message.endswith("(unresolved merge conflict?)")
    # Without a list the failed document is still left out, as before.
    assert set(load_all(root)) == {"PARENT"}


def test_load_all_records_semantic_load_error_without_hint(two_doc_repo):
    root, _parent, doc, _c1 = two_doc_repo
    bad = doc / "objects" / "DOC-1.xml"
    bad.write_text('<object id="DOC-2"/>\n', encoding="utf-8")

    errors: list[DocLoadError] = []
    load_all(root, load_errors=errors)
    (err,) = errors
    # MELLON-STORE-SRS-29: the line of the <object> element (CV-STORE-02).
    assert (err.doc_id, err.file, err.line) == ("DOC", bad, 1)
    assert "does not match @id='DOC-2'" in err.message
    assert "merge conflict" not in err.message


def test_doc_load_error_is_exported_next_to_load_all():
    import mellon

    assert mellon.DocLoadError is DocLoadError
    assert "DocLoadError" in mellon.__all__


def test_load_all_records_unreadable_file_as_load_error(two_doc_repo):
    root, _parent, doc, _c1 = two_doc_repo
    # A path lxml can't read raises OSError; it used to abort the whole load.
    (doc / "objects" / "DOC-9.xml").mkdir()

    errors: list[DocLoadError] = []
    docs = load_all(root, load_errors=errors)
    assert set(docs) == {"PARENT"}
    (err,) = errors
    assert err.doc_id == "DOC"
    assert "cannot read file" in err.message


def test_scan_repo_detects_suspect_after_parent_revision(two_doc_repo):
    root, parent, _doc, _c1 = two_doc_repo
    target = parent / "objects" / "PARENT-42.xml"
    target.write_text(
        target.read_text(encoding="utf-8").replace("original", "revised"),
        encoding="utf-8",
    )
    _commit_all(pygit2.Repository(str(root)), "revise")

    result = scan_repo(root)
    assert result["PARENT"] == []
    (status,) = result["DOC"]
    assert status.state is LinkState.SUSPECT
    assert status.source_id == "DOC-1"
    assert status.link.target_doc == "PARENT"
    assert status.link.target_id == "PARENT-42"


def test_folders_fingerprint_keys_and_values(two_doc_repo):
    """Every file below the folder, with its posix path, modified time and size."""
    _root, parent, _doc, _c1 = two_doc_repo
    nested = parent / "figures" / "deep"
    nested.mkdir(parents=True)
    (nested / "x.svg").write_text("<svg/>", encoding="utf-8")
    expected = set()
    for f in parent.rglob("*"):
        if f.is_file():
            st = f.stat()
            expected.add(
                (f"{parent.name}/{f.relative_to(parent).as_posix()}", st.st_mtime_ns, st.st_size)
            )
    assert folders_fingerprint([parent]) == expected
    assert any(key.endswith("/figures/deep/x.svg") for key, _, _ in expected)


def test_folders_fingerprint_sees_a_same_size_replace(two_doc_repo):
    """A rewrite through a temp file, which is how the editor writes, must show
    in the directory listing's metadata."""
    _root, doc, _other, _c1 = two_doc_repo
    path = next((doc / "objects").glob("*.xml"))
    before = folders_fingerprint([doc])
    tmp = path.with_name("x.tmp")
    tmp.write_bytes(path.read_bytes())
    stamp = path.stat().st_mtime_ns + 5_000_000_000
    os.utime(tmp, ns=(stamp, stamp))
    os.replace(tmp, path)
    assert folders_fingerprint([doc]) != before


# --- documents in grouping folders ---------------------------------------------


@pytest.fixture
def nested_repo(two_doc_repo):
    """two_doc_repo with PARENT moved to System/ and DOC to Software/Code/,
    committed. Returns (root, parent_folder, doc_folder)."""
    import shutil

    root, parent, doc, _c1 = two_doc_repo
    (root / "System").mkdir()
    (root / "Software" / "Code").mkdir(parents=True)
    shutil.move(str(parent), str(root / "System" / "PARENT"))
    shutil.move(str(doc), str(root / "Software" / "Code" / "DOC"))
    import subprocess

    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    repo = pygit2.Repository(str(root))
    index = repo.index
    index.read()
    sig = pygit2.Signature("Test", "test@example.com")
    repo.create_commit(
        "HEAD", sig, sig, "move into folders", index.write_tree(), [repo.head.target]
    )
    return root, root / "System" / "PARENT", root / "Software" / "Code" / "DOC"


def _doc_at(folder: Path) -> None:
    folder.mkdir(parents=True)
    (folder / f"{folder.name}.xml").write_text(
        PARENT_MANIFEST.replace('id="PARENT"', f'id="{folder.name}"'), encoding="utf-8"
    )


def test_discover_documents_finds_documents_in_grouping_folders(nested_repo):
    root, parent, doc = nested_repo
    assert discover_documents(root) == [doc, parent]


def test_discover_documents_skips_dot_ignored_and_nested_repo_folders(nested_repo):
    root, parent, doc = nested_repo
    _doc_at(root / ".tools" / "HIDDEN")
    (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    _doc_at(root / "build" / "out" / "BUILT")
    _doc_at(root / "vendor" / "lib" / "VENDORED")
    pygit2.init_repository(str(root / "vendor"))
    assert discover_documents(root) == [doc, parent]


def test_discover_documents_does_not_search_inside_a_document(nested_repo):
    root, parent, doc = nested_repo
    _doc_at(doc / "extra" / "INNER")
    assert discover_documents(root) == [doc, parent]


def test_load_all_reports_both_documents_with_a_duplicate_id(nested_repo):
    import shutil

    root, _parent, doc = nested_repo
    shutil.copytree(doc, root / "Hardware" / "DOC")
    errors: list[DocLoadError] = []
    docs = load_all(root, load_errors=errors)
    assert set(docs) == {"PARENT"}
    by_folder = {e.folder: e for e in errors}
    assert set(by_folder) == {doc, root / "Hardware" / "DOC"}
    assert "also in Hardware/DOC" in by_folder[doc].message
    assert "also in Software/Code/DOC" in by_folder[root / "Hardware" / "DOC"].message
    assert all(e.doc_id == "DOC" for e in errors)


def test_find_document_and_doc_folders_reach_any_depth(nested_repo):
    from mellon.repo import doc_folders, find_document

    root, parent, doc = nested_repo
    assert find_document(root, "DOC") == doc
    assert find_document(root, "PARENT") == parent
    assert find_document(root, "NOPE") is None
    assert doc_folders(root) == {"DOC": doc, "PARENT": parent}
    # A document moved since the last walk is found where it is now.
    import shutil

    shutil.move(str(doc), str(root / "DOC"))
    assert find_document(root, "DOC") == root / "DOC"


def test_doc_folder_names_gives_paths_relative_to_the_root(nested_repo):
    root, _parent, _doc = nested_repo
    assert doc_folder_names(root) == frozenset({"System/PARENT", "Software/Code/DOC"})


# MELLON-STORE-SRS blind tests


@pytest.fixture
def discovery_repo(tmp_path):
    root = tmp_path / "disc"
    make_doc(root, "DOC")
    write(root / ".archive" / ".archive.xml", manifest_xml(".archive"))
    write(root / "DOC2" / "doc2.xml", manifest_xml("DOC2"))
    write(root / "build" / "build.xml", DECL + '<project name="build">\n  <target name="all"/>\n</project>\n')
    return root


def test_store_srs_18_dot_folder_isnt_a_document(discovery_repo):
    """MELLON-STORE-SRS-18: a folder whose name starts with a dot isn't a
    document, even holding a valid manifest .archive/.archive.xml: it is neither
    loaded nor listed with a load error."""
    docs, errors = load_with_errors(discovery_repo)
    assert ".archive" not in docs and ".archive" not in errors, (list(docs), list(errors))


def test_store_srs_18_manifest_name_letter_case_counts(discovery_repo):
    """MELLON-STORE-SRS-18: a document's folder holds a file named <folder
    name>.xml, letter case included. DOC2/doc2.xml doesn't make DOC2 a document
    that loads, on a case-insensitive file system as on Linux."""
    docs, _ = load_with_errors(discovery_repo)
    assert "DOC2" not in docs, "DOC2 loaded from doc2.xml"


def test_store_srs_18_matching_non_document_is_listed_with_load_error(discovery_repo, mcp_at):
    """MELLON-STORE-SRS-18: a folder that matches but isn't a valid document,
    build/build.xml with another root element, is listed with a load error (by
    the library and by list_documents)."""
    docs, errors = load_with_errors(discovery_repo)
    assert "build" in errors and "build" not in docs, (list(docs), list(errors))
    mcp_at(discovery_repo)
    listed = {d["doc_id"]: d for d in mcp_server.list_documents()}
    assert "load_error" in listed.get("build", {}), listed
    assert ".archive" not in listed, listed


def test_store_srs_18_valid_document_beside_them_loads(discovery_repo):
    """MELLON-STORE-SRS-18: the valid document DOC beside these folders is a
    document and loads without a load error."""
    docs, errors = load_with_errors(discovery_repo)
    assert "DOC" in docs and "DOC" not in errors
    assert set(docs["DOC"].document.objects) == {"DOC-1", "DOC-2"}


def test_store_srs_25_document_with_manifest_only(tmp_path):
    """MELLON-STORE-SRS-25: Mellon shall read a document whose folder holds only
    the manifest: no objects, links, figures, views or filters folder and no
    rules file."""
    root = tmp_path / "r"
    write(root / "DOC" / "DOC.xml", manifest_xml("DOC"))
    assert [p.name for p in (root / "DOC").iterdir()] == ["DOC.xml"], "precondition"
    docs, errors = load_with_errors(root)
    assert errors == {}, errors
    doc = docs["DOC"].document
    assert doc.objects == {} and doc.links == {}
    assert doc.rules == () and doc.views == () and doc.filters == ()
    assert doc.outline == ()


@pytest.fixture
def conflict_repo(tmp_path):
    root = tmp_path / "c"
    for d in ("CTRL", "NOEND"):
        make_doc(root, d, n=1)
    write(root / "CTRL" / "objects" / "CTRL-1.xml",
          CONFLICTED_DOC_1.replace("DOC-1", "CTRL-1"))
    write(root / "NOEND" / "objects" / "NOEND-1.xml",
          DECL + '<object id="NOEND-1">\n  <attr name="type">Requirement</attr>\n'
          "  <description>No end tag</description>\n")
    docs, errors = load_with_errors(root)
    assert CONFLICT_HINT.search(errors["CTRL"].message), (
        "precondition: a file with all three markers is called a merge conflict"
    )
    return errors


def test_store_srs_30_missing_end_tag_isnt_called_a_merge_conflict(conflict_repo):
    """MELLON-STORE-SRS-30: the conflict note is for files holding conflict
    markers (definitions: all three lines). An object file without its end tag
    and no marker is a load error that doesn't say merge conflict."""
    err = conflict_repo["NOEND"]
    assert err.file is not None and err.file.name == "NOEND-1.xml", err
    assert not CONFLICT_HINT.search(err.message), err.message


def _assert_whole_document_refused(root: Path, doc_id: str, bad_name: str):
    docs, errors = load_with_errors(root)
    assert doc_id in errors, f"{doc_id} has no load error"
    assert errors[doc_id].file is not None and errors[doc_id].file.name == bad_name, errors[doc_id]
    assert doc_id not in docs, "the document was read in part"
    with pytest.raises(LoaderError):
        load_document(root / doc_id)


def test_store_srs_31_truncated_object_file_is_load_error(tmp_path):
    """MELLON-STORE-SRS-31: a data file that isn't well-formed XML is a load error
    for its document, and the parser doesn't recover: an object file cut in half
    inside an element fails, and no object of the document is read."""
    root = tmp_path / "t"
    folder = make_doc(root, n=2)
    full = object_xml("DOC-1", description="The system shall keep each requirement whole on disk. " * 6)
    cut = len(full) // 2
    start = full.index("<description>") + len("<description>")
    assert start < cut < full.index("</description>"), "precondition: cut inside an element"
    write(folder / "objects" / "DOC-1.xml", full[:cut])
    _assert_whole_document_refused(root, "DOC", "DOC-1.xml")


def test_store_srs_31_zero_filled_object_file_is_load_error(tmp_path):
    """MELLON-STORE-SRS-31: an object file of 512 zero bytes is a load error for
    its document, and no object of the document is read."""
    root = tmp_path / "z"
    folder = make_doc(root, n=2)
    write(folder / "objects" / "DOC-2.xml", b"\x00" * 512)
    _assert_whole_document_refused(root, "DOC", "DOC-2.xml")


def test_store_srs_85_duplicate_attr_name_is_load_error(tmp_path):
    """MELLON-STORE-SRS-85: if an object file holds two attr elements with the
    same name (status Draft and Approved), Mellon shall report a load error,
    naming the object file."""
    root = tmp_path / "r"
    folder = make_doc(root)
    write(folder / "objects" / "DOC-1.xml",
          object_xml("DOC-1", attrs=(("type", "Requirement"), ("status", "Draft"), ("status", "Approved"))))
    docs, errors = load_with_errors(root)
    assert "DOC" in errors and "DOC" not in docs
    assert errors["DOC"].file is not None and errors["DOC"].file.name == "DOC-1.xml", errors["DOC"]


@pytest.mark.parametrize(
    "table_xml",
    [
        '<columns><col/><col/></columns><row><cell colspan="3">wide</cell></row>',
        '<columns><col/><col/></columns><row><cell>a</cell><cell>b</cell><cell>c</cell></row>',
        '<columns><col/></columns><row><cell rowspan="3">tall</cell></row>',
        '<columns><col/><col/></columns><row><cell rowspan="2">a</cell><cell>b</cell></row>'
        '<row><cell>c</cell><cell>d</cell></row>',
    ],
    ids=["colspan-past-last-column", "too-many-cells", "rowspan-past-last-row", "covered-twice"],
)
def test_store_srs_113_table_that_doesnt_tile_is_load_error(tmp_path, table_xml):
    """MELLON-STORE-SRS-113: if a table's cells don't cover each grid position
    exactly once, or a cell spans past the last column or row, Mellon shall
    report a load error."""
    root = tmp_path / "r"
    folder = make_doc(root)
    write(folder / "objects" / "DOC-1.xml", object_xml("DOC-1", table=table_xml))
    docs, errors = load_with_errors(root)
    assert "DOC" in errors and "DOC" not in docs, "table that doesn't tile was read"


def test_store_srs_119_links_source_must_match_file_name(tmp_path):
    """MELLON-STORE-SRS-119: if a links file's name without .xml differs from its
    source attribute, Mellon shall report a load error. links/DOC-1.xml with
    source DOC-2 (both objects exist) is a load error naming the links file, so
    no link is read from either object."""
    root = tmp_path / "r"
    folder = make_doc(root, n=3)
    write(folder / "links" / "DOC-1.xml", links_xml("DOC-2", [("DOC", "DOC-3", "refines")]))
    docs, errors = load_with_errors(root)
    assert "DOC" in errors and "DOC" not in docs
    err = errors["DOC"]
    assert err.file is not None and err.file.parent.name == "links" and err.file.name == "DOC-1.xml", err


# MELLON-TRACE-SRS blind tests
import random  # noqa: E402

from mellon.service.document import DocumentService  # noqa: E402
from tests.trace_support import EXPECTED_INCOMING_PARENT_1, Repo, _three_document_repo  # noqa: E402


@pytest.mark.parametrize("layer", ["library", "service"])
def test_trace_srs_33_incoming_links_found_in_each_document(tmp_path, mcp, layer):
    """MELLON-TRACE-SRS-33: Mellon shall find an object's incoming links in each document of the
    repository. Condition: PARENT-1 is the target of PARENT-2 (same document), CHILD-1 and SIB-1
    (two other documents); other links go to PARENT-3. Expected: exactly those three, with source
    documents and link types."""
    r = _three_document_repo(tmp_path)
    if layer == "library":
        got = [(d, s, lk.type) for d, s, lk in repo_incoming_links(load_all(r.root), "PARENT", "PARENT-1")]
    elif layer == "service":
        got = [(d, s, lk.type) for d, s, lk in DocumentService(r.root).incoming_links("PARENT", "PARENT-1")]
    else:
        got = [(e["source_doc"], e["source_id"], e["link_type"])
               for e in mcp.serve(r.root).incoming_links("PARENT", "PARENT-1")]
    assert sorted(got) == EXPECTED_INCOMING_PARENT_1


def test_trace_srs_33_incoming_links_match_generated_link_sets(tmp_path):
    """MELLON-TRACE-SRS-33: Mellon shall find an object's incoming links in each document of the
    repository. Condition (T11): 25 generated repositories of three documents with random links.
    Expected: each object's incoming links are exactly the links that name it, from any document."""
    rng = random.Random(33)
    for n in range(25):
        root = tmp_path / f"r{n}"
        r = Repo(root, git=False)
        docs = {"TOP": [], "MID": ["TOP"], "LOW": ["MID", "TOP"]}
        ids = {d: [f"{d}-{i}" for i in range(1, rng.randint(2, 6))] for d in docs}
        for d, parents in docs.items():
            r.add_doc(d, {o: o.lower() for o in ids[d]}, parents=parents)
        expected = {}
        for d, parents in docs.items():
            for src in ids[d]:
                pool = [(t, o) for t in [d, *parents] for o in ids[t] if o != src]
                chosen = rng.sample(pool, rng.randint(0, min(4, len(pool))))
                items = [(t, o, rng.choice(["satisfies", "verifies", "refines"]), None) for t, o in chosen]
                r.set_links(d, src, items)
                for t, o, typ, _ in items:
                    expected.setdefault((t, o), []).append((d, src, typ))
        loaded = load_all(root)
        for d in docs:
            for o in ids[d]:
                got = sorted((sd, ss, lk.type) for sd, ss, lk in repo_incoming_links(loaded, d, o))
                assert got == sorted(expected.get((d, o), [])), f"repository {n}, object {o}"


# --- code view findings (CV-STORE-*) ---

_CV_STORE_LOAD_ERRORS = {
    # name: (path in the document folder, content, line the reason concerns)
    "enum-without-option": ("DOC.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<document id="DOC">\n  <attributes>\n'
        '    <attribute name="type" kind="enum"/>\n  </attributes>\n</document>\n'), 4),
    "parent-without-doc": ("DOC.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<document id="DOC">\n  <parents>\n'
        "    <parent/>\n  </parents>\n</document>\n"), 4),
    "attribute-without-kind": ("DOC.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<document id="DOC">\n  <attributes>\n'
        '    <attribute name="type"/>\n  </attributes>\n</document>\n'), 4),
    "ref-without-id": ("DOC.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<document id="DOC">\n  <outline>\n'
        '    <ref id="DOC-1">\n      <ref/>\n    </ref>\n  </outline>\n</document>\n'), 5),
    "duplicate-attr": ("objects/DOC-1.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<object id="DOC-1">\n'
        '  <attr name="type">A</attr>\n  <attr name="type">B</attr>\n</object>\n'), 4),
    "id-mismatch": ("objects/DOC-1.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<object id="DOC-9">\n</object>\n'), 2),
    "bad-span": ("objects/DOC-1.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<object id="DOC-1">\n  <table>\n'
        '    <row>\n      <cell colspan="0">a</cell>\n    </row>\n  </table>\n'
        "</object>\n"), 5),
    "link-without-type": ("links/DOC-1.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<links source="DOC-1">\n'
        '  <link target-doc="PARENT" target-id="PARENT-42"/>\n</links>\n'), 3),
    "syntax-error": ("objects/DOC-1.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n<object id="DOC-1">\n  <attr\n'), 4),
}


@pytest.mark.parametrize("case", sorted(_CV_STORE_LOAD_ERRORS))
def test_store_srs_29_load_error_names_file_and_line(two_doc_repo, case):
    """CV-STORE-02, MELLON-STORE-SRS-29: each load error names the document, the file
    and the line where the reason concerns one line, whatever the loader rejected."""
    root, _parent, doc, _c1 = two_doc_repo
    rel, content, line = _CV_STORE_LOAD_ERRORS[case]
    (doc / rel).write_text(content, encoding="utf-8")
    errors: list[DocLoadError] = []
    load_all(root, load_errors=errors)
    (err,) = errors
    assert (err.doc_id, err.file, err.line) == ("DOC", doc / rel, line), err.message


@pytest.mark.parametrize("markers", [
    pytest.param("<<<<<<< HEAD\n", id="opening-line-only"),
    pytest.param(">>>>>>> other\n=======\n<<<<<<< HEAD\n", id="out-of-order"),
])
def test_store_srs_30_only_three_markers_in_order_are_a_merge_conflict(two_doc_repo,
                                                                        markers):
    """CV-STORE-20, MELLON-STORE-SRS-30 with the definition of conflict markers (a
    <<<<<<< line, a later ======= line and a later >>>>>>> line): a load error for a
    file holding only some of them, or in another order, doesn't say merge conflict."""
    root, _parent, doc, _c1 = two_doc_repo
    bad = doc / "objects" / "DOC-1.xml"
    bad.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<object id="DOC-1">\n'
                   + markers, encoding="utf-8")
    errors: list[DocLoadError] = []
    load_all(root, load_errors=errors)
    (err,) = errors
    assert err.file == bad
    assert "merge conflict" not in err.message, err.message


def test_store_srs_28_folder_that_cant_be_examined_doesnt_hide_the_others(two_doc_repo,
                                                                           monkeypatch):
    """CV-STORE-14, MELLON-STORE-SRS-27 and -28: a folder at the root whose manifest
    Mellon may not examine (another account's build folder, an ACL; simulated, since the
    tests may run as root) is listed with a load error, and the other documents load."""
    import errno

    root, _parent, _doc, _c1 = two_doc_repo
    build = root / "build"
    build.mkdir()
    (build / "build.xml").write_text("<x/>", encoding="utf-8")
    real_is_file = Path.is_file
    real_listdir = os.listdir

    def is_file(self, *a, **k):
        if self.parent.name == "build":
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_is_file(self, *a, **k)

    def listdir(path="."):
        if Path(path).name == "build":
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_listdir(path)

    monkeypatch.setattr(Path, "is_file", is_file)
    monkeypatch.setattr(os, "listdir", listdir)
    errors: list[DocLoadError] = []
    docs = load_all(root, load_errors=errors)
    assert set(docs) == {"PARENT", "DOC"}
    assert [e.doc_id for e in errors] == ["build"], errors


# MELLON-STORE-SRS-229, MELLON-TRACE-SRS-79 (CV-TRACE-07): a link at the
# repository root isn't followed, so another project's document behind it
# shows nowhere.
from tests.trace_support import dir_link, linked_document_repo  # noqa: E402
from tests.trace_support import manifest_xml as trace_manifest_xml  # noqa: E402


def test_store_srs_229_linked_folder_at_the_root_is_not_a_document(tmp_path: Path) -> None:
    r = linked_document_repo(tmp_path)
    assert [p.name for p in discover_documents(r.root)] == ["A", "CHILD"]
    assert doc_folder_names(r.root) == {"A", "CHILD"}
    errors: list = []
    assert set(load_all(r.root, load_errors=errors)) == {"A", "CHILD"}
    assert errors == []


def test_trace_srs_79_incoming_links_leave_out_a_linked_folder(tmp_path: Path) -> None:
    r = linked_document_repo(tmp_path)
    docs = load_all(r.root)
    assert repo_incoming_links(docs, "A", "A-0") == []


def test_store_srs_229_change_detection_doesnt_walk_into_a_link(tmp_path: Path) -> None:
    r = linked_document_repo(tmp_path)
    dir_link(r.root / "A" / "extra", tmp_path / "other-project" / "EVIL")
    keys = {key for key, _mtime, _size in folders_fingerprint([r.root / "A"])}
    assert "A/extra" in keys
    assert not any(k.startswith("A/extra/") for k in keys), sorted(keys)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows folds '..' out of a path it can't find")
def test_store_srs_30_conflict_note_reads_no_file_outside_the_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MELLON-STORE-SRS-30: the conflict note looks only at the file the load
    error names; an attribute name in the message can't make it name and read
    a file outside the repository."""
    outside = tmp_path / "outside.txt"
    outside.write_text("<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> b\n", encoding="utf-8")
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    root = tmp_path / "repo"
    (root / "D" / "objects").mkdir(parents=True)
    (root / "D" / "D.xml").write_text(
        trace_manifest_xml("D", []).replace(
            "<attributes>",
            '<attributes><attribute name="a/../../outside.txt: x" kind="nonsense"/>',
            1,
        ),
        encoding="utf-8",
    )
    errors: list = []
    load_all(root, load_errors=errors)
    assert len(errors) == 1, errors
    # MELLON-STORE-SRS-29: the error names the manifest it concerns, inside
    # the document, not the path the attribute name spells.
    assert errors[0].file == root / "D" / "D.xml", errors[0].file
    assert "merge conflict" not in errors[0].message, errors[0].message



# MELLON-STORE-SRS-241: a load error's merge-conflict note looks only at a file
# inside the document's folder. An attribute name at the start of the message
# can't make Mellon look up a path in a folder above or in the start folder.
from tests.trace_support import recorded_paths  # noqa: E402

_CONFLICTED = "<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> b\n"


@pytest.mark.parametrize(
    "name",
    ["a/../../outside.txt: x", "outside.txt: x", "a\\..\\..\\outside.txt: x"],
    ids=["folder-above", "start-folder", "folder-above-backslash"],
)
def test_store_srs_241_a_load_errors_note_accesses_nothing_outside_the_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    (tmp_path / "outside.txt").write_text(_CONFLICTED, encoding="utf-8")
    start = tmp_path / "start"
    start.mkdir()
    (start / "outside.txt").write_text(_CONFLICTED, encoding="utf-8")
    monkeypatch.chdir(start)
    root = tmp_path / "repo"
    (root / "D" / "objects").mkdir(parents=True)
    (root / "D" / "D.xml").write_text(
        trace_manifest_xml("D", []).replace(
            "<attributes>", f'<attributes><attribute name="{name}" kind="nonsense"/>', 1
        ),
        encoding="utf-8",
    )
    errors: list = []
    with recorded_paths(root) as (_seen, outside):
        load_all(root, load_errors=errors)
        try:
            DocumentService(root).get_document("D")
        except Exception as e:  # the service's load error
            service_message = str(e)
        else:
            service_message = ""
    assert outside == [], f"the note looked outside the document: {outside}"
    assert len(errors) == 1, errors
    # MELLON-STORE-SRS-29: the error names the manifest it concerns, inside
    # the document, not the path the attribute name spells.
    assert errors[0].file == root / "D" / "D.xml", errors[0].file
    assert "merge conflict" not in errors[0].message, errors[0].message
    assert "unsupported kind" in service_message, service_message
    assert "merge conflict" not in service_message, service_message


def test_store_srs_241_the_note_still_names_a_conflicted_file_in_the_document(
    tmp_path: Path,
) -> None:
    """MELLON-STORE-SRS-30 still holds inside the document: an object file
    with conflict markers gets the note, and is named."""
    root = tmp_path / "repo"
    (root / "D" / "objects").mkdir(parents=True)
    (root / "D" / "D.xml").write_text(trace_manifest_xml("D", ["D-1"]), encoding="utf-8")
    conflicted = root / "D" / "objects" / "D-1.xml"
    conflicted.write_text('<object id="D-1">\n' + _CONFLICTED + "</object>\n", encoding="utf-8")
    errors: list = []
    with recorded_paths(root) as (_seen, outside):
        load_all(root, load_errors=errors)
    assert outside == []
    assert len(errors) == 1, errors
    assert errors[0].file == conflicted
    assert "(unresolved merge conflict?)" in errors[0].message
