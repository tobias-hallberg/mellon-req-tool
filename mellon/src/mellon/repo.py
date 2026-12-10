"""Repository-wide operations across multiple documents.

A mellon repository is a git repo whose documents are folders, at the root or
inside grouping folders to any depth. This module discovers and loads all of
them so queries like "everything that links
to <doc>/<id>" can work across document boundaries.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .git_ops import GitError, discover_repo
from .loader import LoaderError, entry_problem, has_manifest, load_document
from .schema import Document, Link


@dataclass(frozen=True, slots=True)
class LoadedDoc:
    """A loaded document together with its on-disk folder."""

    folder: Path
    document: Document


# Requirements: MELLON-STORE-SRS-29
@dataclass(frozen=True, slots=True)
class DocLoadError:
    """A document folder that failed to load.

    `file` and `line` point at the offending file when the loader names one.
    `message` is the loader's text, with "(unresolved merge conflict?)"
    appended when that file contains git conflict markers.
    """

    doc_id: str
    folder: Path
    file: Path | None
    line: int | None
    message: str


# Requirements: MELLON-STORE-SRS-30
# Conflict markers (docs/definitions.md): a line starting with <<<<<<<, a
# later line starting with =======, and a later line starting with >>>>>>>.
_CONFLICT_MARKER = re.compile(rb"^<{7}.*?^={7}.*?^>{7}", re.MULTILINE | re.DOTALL)


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:  # can't be examined: no file to name
        return False


# Requirements: MELLON-STORE-SRS-30, MELLON-STORE-SRS-229, MELLON-STORE-SRS-241
def _error_file(err: LoaderError) -> Path | None:
    # The loader names the file in `err.file`; other messages start with
    # "<path>: ", or with other text ("Not a directory", or an attribute name
    # from the file, which can hold ": ", "..", an absolute path or a share).
    # Either way the file counts only when, as text, it names something inside
    # the document folder the load error comes from, with no ".." part, and no
    # folder or file on the way is a link: the message can't make Mellon look
    # at a path outside the document (MELLON-STORE-SRS-241). Callers also pass
    # lxml's XMLSyntaxError, which names neither.
    folder = getattr(err, "folder", None)
    if folder is None:
        return None
    named = getattr(err, "file", None)
    if named is not None:
        candidate = Path(named)
    else:
        head, sep, _rest = str(err).partition(": ")
        if not sep:
            return None
        candidate = Path(head)
    try:
        rel = candidate.relative_to(folder)
    except ValueError:
        return None
    if not rel.parts or ".." in rel.parts:
        return None
    path = folder
    for part in rel.parts:
        path = path / part
        if entry_problem(path) is not None:
            return None
    return path if _is_file(path) else None


# Requirements: MELLON-STORE-SRS-30
def _with_conflict_note(err: LoaderError, file: Path | None) -> str:
    message = str(err)
    if file is not None:
        try:
            if _CONFLICT_MARKER.search(file.read_bytes()):
                message += " (unresolved merge conflict?)"
        except OSError:
            pass
    return message


def load_error_message(err: LoaderError) -> str:
    """The loader's message as a `DocLoadError` gives it: with "(unresolved
    merge conflict?)" appended when the file it names holds git conflict
    markers (MELLON-STORE-SRS-30)."""
    return _with_conflict_note(err, _error_file(err))


# Requirements: MELLON-CHECK-SRS-90, MELLON-STORE-SRS-29
def _doc_load_error(folder: Path, err: LoaderError) -> DocLoadError:
    file = _error_file(err)
    # The loader names the line of the element the reason concerns, or the
    # line lxml's XMLSyntaxError (the cause of a parse failure) gives.
    line = getattr(err, "line", None)
    if line is None:
        line = getattr(err.__cause__, "lineno", None)
    return DocLoadError(
        doc_id=folder.name,
        folder=folder,
        file=file,
        line=line,
        message=_with_conflict_note(err, file),
    )


def _is_document_folder(path: Path) -> bool:
    # MELLON-STORE-SRS-18: <folder name>.xml, letter case included.
    return has_manifest(path)


def _walk_documents(repo_root: Path, *, strict: bool) -> list[Path]:
    """Document folders anywhere under `repo_root`, in path order.

    A folder `X` holding `X/X.xml`, letter case included (see
    `loader.has_manifest`), is a document, and is not searched further. Any
    other folder is a grouping folder and is searched, except folders
    starting with `.`, folders git ignores, nested git repositories and
    links or junctions (which could loop, and aren't followed). A folder
    Mellon may not examine is listed as a document, so loading it reports the
    load error. With `strict`, an unreadable `repo_root` raises `LoaderError`;
    unreadable grouping folders are skipped.
    """
    try:
        repo, git_root = discover_repo(repo_root)
        base = repo_root.resolve().relative_to(git_root).as_posix()
        prefix = "" if base in ("", ".") else base + "/"
    except (GitError, ValueError, OSError):
        repo, prefix = None, ""

    def ignored(rel: str) -> bool:
        if repo is None:
            return False
        try:
            return repo.path_is_ignored(f"{prefix}{rel}/")
        except Exception:  # noqa: BLE001 - an unanswerable check means "not ignored"
            return False

    out: list[Path] = []

    def walk(folder: Path, rel: str, top: bool) -> None:
        try:
            children = sorted(folder.iterdir())
        except OSError as e:
            if top and strict:
                raise LoaderError(f"cannot read repo root {repo_root}: {e}") from e
            return
        for child in children:
            name = child.name
            # MELLON-STORE-SRS-229: a link or junction isn't followed, so it
            # isn't found to be a document.
            if name.startswith(".") or entry_problem(child):
                continue
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            try:
                is_document = _is_document_folder(child)
            except OSError:
                # MELLON-STORE-SRS-27, -28: a folder Mellon may not examine is
                # listed, so loading it reports the load error, and it can't
                # hide the other documents.
                is_document = True
            if is_document:
                out.append(child)
                continue
            try:
                if (child / ".git").exists():
                    continue
            except OSError:
                continue
            child_rel = f"{rel}{name}"
            if ignored(child_rel):
                continue
            walk(child, child_rel + "/", False)

    walk(repo_root, "", True)
    _remember(repo_root, out)
    return out


# repo root -> {doc id: folder, or None when the id is in more than one folder}.
# Filled by every full walk; `find_document` trusts an entry while the folder
# still holds the manifest and walks again otherwise.
_folders: dict[Path, dict[str, Path | None]] = {}
_folders_lock = threading.Lock()


def _remember(repo_root: Path, folders: list[Path]) -> None:
    found: dict[str, Path | None] = {}
    for folder in folders:
        found[folder.name] = None if folder.name in found else folder
    try:
        key = repo_root.resolve()
    except OSError:
        return
    with _folders_lock:
        _folders[key] = found


# Requirements: MELLON-MCP-SRS-9, MELLON-STORE-SRS-13, MELLON-STORE-SRS-19
def discover_documents(repo_root: str | Path) -> list[Path]:
    """Return the paths of every document folder under `repo_root`.

    A folder qualifies when `<folder>/<folder_name>.xml` exists, at any depth;
    folders that aren't documents group documents and are searched in turn
    (see `_walk_documents` for the folders that are skipped). Nothing is
    parsed here, so a broken document is still discovered and its error
    surfaces when it is loaded (see `load_all`). The result is sorted by
    path within each folder, grouping folders and documents alike.
    """
    return _walk_documents(Path(repo_root), strict=True)


def find_document(repo_root: str | Path, doc_id: str) -> Path | None:
    """The folder of document `doc_id` under `repo_root`, at any depth.

    None when no folder holds it, or when more than one does (such a
    duplicate fails to load; see `load_all`). Answers are kept from the last
    walk of `repo_root` and checked against the disk, so this is cheap.
    """
    root = Path(repo_root)
    try:
        key = root.resolve()
    except OSError:
        return None
    with _folders_lock:
        known = _folders.get(key)
        hit = known.get(doc_id) if known is not None else None
    if hit is not None:
        try:
            if hit.name == doc_id and _is_document_folder(hit):
                return hit
        except OSError:
            pass
    _walk_documents(root, strict=False)
    with _folders_lock:
        return (_folders.get(key) or {}).get(doc_id)


def doc_folders(repo_root: str | Path) -> dict[str, Path]:
    """`{doc_id: folder}` for every document under `repo_root`, without
    parsing. An id held by more than one folder is left out."""
    folders = _walk_documents(Path(repo_root), strict=False)
    names = [f.name for f in folders]
    return {f.name: f for f in folders if names.count(f.name) == 1}


def doc_folder_names(repo_root: str | Path) -> frozenset[str]:
    """Paths of the document folders, relative to `repo_root` and with `/`
    separators, without parsing.

    The same rule as `discover_documents`; for a document at the root the
    path is its name. Cheap enough to call on every window activation.
    Returns an empty set when `repo_root` can't be read.
    """
    root = Path(repo_root)
    out: set[str] = set()
    for folder in _walk_documents(root, strict=False):
        try:
            out.add(folder.relative_to(root).as_posix())
        except ValueError:
            out.add(folder.name)
    return frozenset(out)


def folders_fingerprint(
    folders: Iterable[Path],
) -> frozenset[tuple[str, int, int]]:
    """Cheap change-detection fingerprint over a set of folders.

    One `(key, st_mtime_ns, st_size)` triple per file, where `key` is
    `<folder_name>/<relative_path>`. Comparing two fingerprints catches
    edits, additions, and deletions — committed or not — which is what the
    GUI needs to notice writes made by another process (e.g. the MCP
    server). Folders or files that vanish mid-walk are skipped.
    """
    out: set[tuple[str, int, int]] = set()
    for folder in folders:
        folder = Path(folder)
        stack = [(str(folder), f"{folder.name}/")]
        while stack:
            path, prefix = stack.pop()
            try:
                with os.scandir(path) as entries:
                    for entry in entries:
                        key = f"{prefix}{entry.name}"
                        try:
                            # Links aren't followed (MELLON-STORE-SRS-229).
                            if entry.is_symlink() or entry.is_junction():
                                st = entry.stat(follow_symlinks=False)
                                out.add((key, st.st_mtime_ns, st.st_size))
                            elif entry.is_dir(follow_symlinks=False):
                                stack.append((entry.path, f"{key}/"))
                            elif entry.is_file(follow_symlinks=False):
                                st = entry.stat(follow_symlinks=False)
                                out.add((key, st.st_mtime_ns, st.st_size))
                        except OSError:
                            continue
            except OSError:
                continue
    return frozenset(out)


# Requirements: MELLON-STORE-SRS-27, MELLON-STORE-SRS-28
def load_all(
    repo_root: str | Path,
    *,
    load_errors: list[DocLoadError] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, LoadedDoc]:
    """Load every document under `repo_root`, keyed by doc id.

    A document that fails to load is left out of the result. Pass a list as
    `load_errors` to have a `DocLoadError` appended for each such document.
    `progress(done, found)` is called once the documents are found and after
    each one is read; an exception it raises stops the load and propagates.
    """
    repo_root = Path(repo_root)
    out: dict[str, LoadedDoc] = {}
    folders = discover_documents(repo_root)
    by_name: dict[str, list[Path]] = {}
    for folder in folders:
        by_name.setdefault(folder.name, []).append(folder)
    if progress is not None:
        progress(0, len(folders))
    for done, folder in enumerate(folders, 1):
        _load_one(repo_root, folder, by_name, out, load_errors)
        if progress is not None:
            progress(done, len(folders))
    return out


def _load_one(
    repo_root: Path,
    folder: Path,
    by_name: dict[str, list[Path]],
    out: dict[str, LoadedDoc],
    load_errors: list[DocLoadError] | None,
) -> None:
    """Load the document in `folder` into `out`, or report why not."""
    twins = [f for f in by_name[folder.name] if f != folder]
    if twins:
        # A link names its target by id alone, so neither can be the one.
        if load_errors is not None:
            where = ", ".join(_rel_to(repo_root, f) for f in twins)
            load_errors.append(DocLoadError(
                doc_id=folder.name,
                folder=folder,
                file=folder / f"{folder.name}.xml",
                line=None,
                message=f"duplicate document id {folder.name!r}: also in {where}",
            ))
        return
    try:
        doc = load_document(folder)
    except LoaderError as e:
        if load_errors is not None:
            load_errors.append(_doc_load_error(folder, e))
        return
    out[doc.id] = LoadedDoc(folder=folder, document=doc)


def _rel_to(root: Path, folder: Path) -> str:
    try:
        return folder.relative_to(root).as_posix()
    except ValueError:
        return str(folder)


def load_sibling_docs(
    folder: Path,
    doc: Document,
    *,
    load_errors: list[DocLoadError] | None = None,
) -> dict[str, LoadedDoc]:
    """Find every doc the tool can see from `folder`, keyed by doc id.

    Tries (in order) the enclosing git repo, then `folder.parent`, and finally
    falls back to a dict containing just the given document. Useful for cross-
    doc operations (incoming links, trace, cascading deletes) that should work
    both inside and outside a git repo. `load_errors` collects the documents
    that failed to load under the root that was used (see `load_all`).
    """
    for root in _candidate_roots(folder):
        errors: list[DocLoadError] = []
        try:
            docs = load_all(root, load_errors=errors)
        except LoaderError:
            continue
        if doc.id in docs:
            if load_errors is not None:
                load_errors.extend(errors)
            return docs
    return {doc.id: LoadedDoc(folder=folder, document=doc)}


def _candidate_roots(folder: Path):
    try:
        _repo, repo_root = discover_repo(folder)
        yield repo_root
    except GitError:
        pass
    yield folder.resolve().parent


def all_objects(
    docs: dict[str, LoadedDoc],
) -> list[tuple[str, str, str]]:
    """Every object across every document, in outline pre-order.

    Returns `(doc_id, obj_id, title)` triples where `title` is the first line
    of the object's description (truncated to 200 characters). Documents are
    iterated in sorted id order; within each doc the outline order is used so
    headings precede their leaves — handy for list-picker UX.
    """
    out: list[tuple[str, str, str]] = []
    for doc_id in sorted(docs.keys()):
        doc = docs[doc_id].document
        for obj_id in doc.iter_outline_ids():
            obj = doc.objects.get(obj_id)
            title = ""
            if obj and obj.description:
                title = obj.description.splitlines()[0][:200]
            out.append((doc_id, obj_id, title))
    return out


def parent_doc_ids(docs: dict[str, LoadedDoc], doc_id: str) -> set[str]:
    """Distinct target documents reached by outgoing links from `doc_id`.

    A "parent" is any other document that any object in `doc_id` links up to.
    Returns an empty set when the doc is unknown or has no outgoing links.
    `doc_id` itself is excluded even if there are intra-document links.
    """
    loaded = docs.get(doc_id)
    if loaded is None:
        return set()
    out: set[str] = set()
    for link_list in loaded.document.links.values():
        for link in link_list:
            if link.target_doc and link.target_doc != doc_id:
                out.add(link.target_doc)
    return out


# Requirements: MELLON-TRACE-SRS-33
def incoming_links(
    docs: dict[str, LoadedDoc], target_doc: str, target_id: str
) -> list[tuple[str, str, Link]]:
    """All incoming links to (target_doc, target_id) across `docs`.

    Returns (source_doc_id, source_object_id, link) triples.
    """
    out: list[tuple[str, str, Link]] = []
    for src_doc_id, loaded in docs.items():
        for source_id, link_list in loaded.document.links.items():
            for link in link_list:
                if link.target_doc == target_doc and link.target_id == target_id:
                    out.append((src_doc_id, source_id, link))
    return out
