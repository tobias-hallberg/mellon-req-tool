"""Thin pygit2 wrapper for the operations mellon needs.

Scope:
    - Discover the repo that contains a document folder.
    - For a given repo-relative path, find the short hash of the most recent
      commit that changed it (equivalent of `git log -1 --format=%h -- <path>`).
    - Stage + commit changes (used by the MCP `commit_changes` tool and the
      GUI's save/commit button).
    - Restore a document folder to HEAD (the GUI's discard action).
    - Fetch file content at a historical commit and list commits that changed
      a given path (used by the MCP `review_suspect_link` tool).
    - Manage per-document issue tags (`<doc-id>-issue-<n>`) — the source of
      truth for a doc's release version.
    - Create the free-named tags of the commit dialog's Tag field (annotated,
      repo-wide).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Mapping

import pygit2


# Requirements: MELLON-GUI-SRS-115, MELLON-STORE-SRS-122, MELLON-VER-SRS-67, MELLON-VER-SRS-176
SHORT_HASH_LEN = 7
# Requirements: MELLON-VER-SRS-243
_ISSUE_RE = re.compile(r"^\d+(\.\d+)*$")
_ISSUE_TAG_INFIX = "-issue-"

# libgit2 only caches trees up to 4 KB by default. A document's objects/ tree
# soon outgrows that, and suspect scans re-inflated it at every history step
# (measured 33x slower on a large repo).
pygit2.settings.cache_object_limit(pygit2.GIT_OBJECT_TREE, 1 << 20)


class GitError(Exception):
    """Raised for git-related failures (no repo, no commits, etc.)."""


def discover_repo(path: str | Path) -> tuple[pygit2.Repository, Path]:
    """Return (repo, repo_root) for the repository containing `path`.

    repo_root is the working-tree root (parent of `.git`).
    """
    found = pygit2.discover_repository(str(path))
    if found is None:
        raise GitError(f"No git repository found at or above {path}")
    repo = pygit2.Repository(found)
    # `found` is the path to the `.git` directory (or file for worktrees);
    # the working tree root is one level up.
    root = Path(found).resolve().parent
    # When opened from inside `.git/`, workdir is more reliable:
    if repo.workdir:
        root = Path(repo.workdir).resolve()
    return repo, root


def last_commit_for_path(repo: pygit2.Repository, rel_path: str) -> str | None:
    """Short hash of the last commit on HEAD's history that changed `rel_path`.

    Returns None if the path doesn't exist at HEAD or the repo has no commits.
    Same rule as `last_commit_for_paths`.
    """
    try:
        head = repo.head.peel(pygit2.Commit)
    except (pygit2.GitError, KeyError):
        return None
    if _entry_id(head.tree, rel_path) is None:
        return None
    return last_commit_for_paths(repo, [rel_path])


# Requirements: MELLON-TRACE-SRS-59, MELLON-TRACE-SRS-60
def last_commit_for_paths(
    repo: pygit2.Repository, paths: Iterable[str]
) -> str | None:
    """Short hash of the most recent commit on HEAD that changed any of `paths`.

    Matches `git log -1 --format=%h -- <paths>`: starting at HEAD, a commit
    whose `paths` are identical in some parent (TREESAME) didn't change them,
    so the walk moves to the first such parent. The first commit that differs
    from every parent is the answer, so a merge counts as a change only when
    its result is new text. A root commit counts when any path exists in it.
    Used by suspect-link detection (and `add_link`'s ack) to treat an
    object's XML and its figure SVG as one logical unit: editing either
    bumps the target's hash.

    Returns None if none of the paths exist anywhere in HEAD's history (or
    the repo has no commits).
    """
    paths_list = list(paths)
    if not paths_list:
        return None
    try:
        commit = repo.head.peel(pygit2.Commit)
    except (pygit2.GitError, KeyError):
        return None

    ids = [_entry_id(commit.tree, rel) for rel in paths_list]
    while True:
        if not commit.parents:
            present = any(i is not None for i in ids)
            return _short(commit.id) if present else None
        for parent in commit.parents:
            if ids == [_entry_id(parent.tree, rel) for rel in paths_list]:
                commit = parent
                break
        else:
            return _short(commit.id)


def _entry_id(tree: pygit2.Tree, rel: str) -> pygit2.Oid | None:
    try:
        return tree[rel].id
    except KeyError:
        return None


def subtree_id(tree: pygit2.Tree, rel: str) -> pygit2.Oid | None:
    """The id of the folder at `rel`, without reading it. None if there is no
    such folder: no path below it can exist, so it counts as empty."""
    try:
        entry = tree[rel]
    except KeyError:
        return None
    return entry.id if isinstance(entry, pygit2.Tree) else None


# What differs between two folders, by their ids, per git directory. An id names
# its contents, so an answer holds for good. Bounded by the names it holds.
_CHANGED_NAMES_LIMIT = 500_000
_Changes = dict[tuple[pygit2.Oid | None, pygit2.Oid | None], frozenset[str]]
_changed_names: dict[str, _Changes] = {}
_changed_names_held = 0
_changed_names_lock = threading.Lock()

# The first history in a large repository takes seconds, so its answers are
# also kept in the git directory, for the next process.
_CHANGES_FILE = "mellon-changes.json"
_CHANGES_VERSION = 1
# Fewer new answers are quick to work out again, and not worth a disk write.
_SAVE_AFTER_CHANGES = 200
# An import changes thousands of names in one commit. There are few of those,
# so they are worked out again instead of making the file large.
_SAVED_NAMES_LIMIT = 500
_changes_saved: dict[str, int] = {}  # git directory → answers on disk


def _load_changes(gitdir: str) -> None:
    """Read the kept answers, once per process. Anything unusable is skipped:
    it only costs the time to work it out again."""
    global _changed_names_held
    with _changed_names_lock:
        if gitdir in _changes_saved:
            return
        _changes_saved[gitdir] = 0
        known = _changed_names.setdefault(gitdir, {})
        try:
            data = json.loads((Path(gitdir) / _CHANGES_FILE).read_bytes())
            if data["version"] != _CHANGES_VERSION:
                return
            for old, new, names in data["changes"]:
                if not all(isinstance(name, str) for name in names):
                    continue
                key = (
                    pygit2.Oid(hex=old) if old else None,
                    pygit2.Oid(hex=new) if new else None,
                )
                if key not in known:
                    known[key] = frozenset(names)
                    _changed_names_held += len(names) + 1
        except (OSError, ValueError, KeyError, TypeError):
            return
        _changes_saved[gitdir] = len(known)


def _save_changes(gitdir: str) -> None:
    """Write the answers when there are enough new ones. A failure only costs
    the next process the time to work them out."""
    with _changed_names_lock:
        known = dict(_changed_names.get(gitdir, {}))
        if len(known) - _changes_saved.get(gitdir, 0) < _SAVE_AFTER_CHANGES:
            return
        _changes_saved[gitdir] = len(known)
    changes = [
        (str(old) if old else None, str(new) if new else None, sorted(names))
        for (old, new), names in known.items()
        if len(names) <= _SAVED_NAMES_LIMIT
    ]
    data = json.dumps({"version": _CHANGES_VERSION, "changes": changes})
    with contextlib.suppress(OSError):
        _replace_file(Path(gitdir) / _CHANGES_FILE, data.encode("utf-8"))


def forget_changes() -> None:
    """Drop what this process knows about past commits, so that the next
    question reads git. For the CI gate, which shouldn't trust kept answers."""
    global _changed_names_held
    with _changed_names_lock:
        _changed_names.clear()
        _changes_saved.clear()
        _changed_names_held = 0


# Requirements: MELLON-TRACE-SRS-58, MELLON-TRACE-SRS-61
def changed_names(
    repo: pygit2.Repository, old: pygit2.Oid | None, new: pygit2.Oid | None
) -> frozenset[str]:
    """Names of the entries that differ between two folders, given by id.

    Equal ids mean no folder is read. Compares contents only, like
    `last_commit_for_paths`, so a mode change doesn't count, and without rename
    detection, so a rename changes both names.
    """
    global _changed_names_held
    if old == new:
        return frozenset()
    key = (old, new)
    with _changed_names_lock:
        names = _changed_names.get(repo.path, {}).get(key)
    if names is not None:
        return names
    if old is None:
        diff = repo[new].diff_to_tree(swap=True)
    elif new is None:
        diff = repo[old].diff_to_tree()
    else:
        diff = repo[old].diff_to_tree(repo[new])
    # A diff recurses, so a change inside a folder named like an object shows
    # up as a path below that name.
    names = frozenset(
        delta.new_file.path.split("/", 1)[0]
        for delta in diff.deltas
        if delta.old_file.id != delta.new_file.id
    )
    with _changed_names_lock:
        if _changed_names_held > _CHANGED_NAMES_LIMIT:
            _changed_names.clear()
            _changes_saved.update(dict.fromkeys(_changes_saved, 0))
            _changed_names_held = 0
        known = _changed_names.setdefault(repo.path, {})
        if key not in known:
            known[key] = names
            _changed_names_held += len(names) + 1
    return names


def _differs(
    repo: pygit2.Repository, old: pygit2.Tree | None, new: pygit2.Tree, rel: str
) -> bool:
    """Whether the file at `rel` differs between two commits' trees (`old` is
    None before the first commit).

    A document's object and figure folders are large, and reading them at every
    commit made one object's history take seconds. So for those, what changed
    between two versions of the folder is worked out once for all its files.
    """
    folder, _, name = rel.rpartition("/")
    if folder.rpartition("/")[2] not in ("objects", "figures"):
        return (_entry_id(old, rel) if old is not None else None) != _entry_id(new, rel)
    before = subtree_id(old, folder) if old is not None else None
    return name in changed_names(repo, before, subtree_id(new, folder))


def _short(oid: pygit2.Oid) -> str:
    return str(oid)[:SHORT_HASH_LEN]


def git_user_name(repo: pygit2.Repository) -> str | None:
    """`user.name` from the repo's git config, or None if not set."""
    try:
        return repo.config["user.name"]
    except KeyError:
        return None


# Requirements: MELLON-VER-SRS-112, MELLON-VER-SRS-113, MELLON-VER-SRS-115
def _resolve_signature(repo: pygit2.Repository) -> pygit2.Signature:
    """Signature from `user.name` / `user.email` in the git config.

    Raises GitError when either is unset: like the git CLI, mellon won't
    commit under a made-up identity (it would end up in the audit trail).
    """
    name = git_user_name(repo)
    try:
        email = repo.config["user.email"]
    except KeyError:
        email = None
    if not name or not email:
        raise GitError(
            "git user.name and user.email are not configured; set them with "
            "`git config --global user.name \"Your Name\"` and "
            "`git config --global user.email you@example.com`"
        )
    return pygit2.Signature(name, email)


def _sequencer_in_progress(repo: pygit2.Repository) -> bool:
    """True while git's sequencer has a cherry-pick or revert to finish.

    MELLON-VER-SRS-118: `git cherry-pick --no-commit A..B` stopped on a
    conflict leaves `sequencer/todo` and no CHERRY_PICK_HEAD, which libgit2
    doesn't count as a state. `git status` (wt_status) does, from the todo
    list's first command; the same rule is used here.
    """
    try:
        todo = (Path(repo.path) / "sequencer" / "todo").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return False
    words = todo.split(None, 1)
    return bool(words) and words[0] in ("pick", "p", "revert")


def operation_in_progress(repo: pygit2.Repository) -> bool:
    """True while a merge (or rebase, cherry-pick, ...) is unfinished."""
    return (
        repo.state() != pygit2.GIT_REPOSITORY_STATE_NONE
        or repo.index.conflicts is not None
        or _sequencer_in_progress(repo)
    )


# Requirements: MELLON-VER-SRS-117, MELLON-VER-SRS-118, MELLON-VER-SRS-120
def _refuse_during_merge(repo: pygit2.Repository, then: str) -> None:
    """Raise GitError while a merge (or rebase, cherry-pick, ...) is unfinished."""
    if operation_in_progress(repo):
        raise GitError(
            "a merge (or another git operation) is in progress; "
            f"finish the merge in your git client, then {then}"
        )


# Requirements: MELLON-VER-SRS-121
def _refuse_while_index_locked(repo: pygit2.Repository, then: str) -> None:
    """Raise GitError while another git program holds the index lock."""
    if (Path(repo.path) / "index.lock").exists():
        raise GitError(
            "the git index is locked by another git program (index.lock); "
            f"wait for it to finish or close it, then {then}"
        )


# Requirements: MELLON-MCP-SRS-81, MELLON-VER-SRS-91, MELLON-VER-SRS-92, MELLON-VER-SRS-93,
#   MELLON-VER-SRS-94, MELLON-VER-SRS-105, MELLON-VER-SRS-115, MELLON-VER-SRS-117,
#   MELLON-VER-SRS-121, MELLON-VER-SRS-123, MELLON-VER-SRS-125, MELLON-VER-SRS-131,
#   MELLON-VER-SRS-374
def commit(
    repo_root: str | Path,
    message: str,
    paths: Iterable[str] | None = None,
    *,
    signature: pygit2.Signature | None = None,
) -> str:
    """Commit working-tree changes on HEAD. Returns the short hash.

    The commit's tree is HEAD's tree plus only the selected paths, never the
    whole on-disk index, so changes someone else staged stay out of it. The
    real index is updated for just those paths (before the commit), so
    `git status` is clean for them.

    Args:
        repo_root: any path inside the target repo (resolved via discover_repo).
        message: full commit message.
        paths: optional list of repo-relative paths to commit. If None, every
            uncommitted change (`dirty_paths_under`) is committed. Each path
            is committed with its work-tree content, or as a delete when it
            is gone. Paths use forward slashes regardless of OS.
        signature: author + committer. If None, built from the repo's
            `user.name` / `user.email`.

    Raises GitError if there's nothing to commit (no-op commits are
    rejected), a merge or other git operation is in progress, another git
    program holds the index lock or commits meanwhile, or no git identity
    is configured. A GitError always means nothing was committed.
    """
    repo, root = discover_repo(repo_root)
    try:
        _refuse_during_merge(repo, "commit again")
        _refuse_while_index_locked(repo, "commit again")
        sig = signature if signature is not None else _resolve_signature(repo)

        if paths is None:
            paths = dirty_paths_under(repo, "")

        # HEAD is read once: the tree is built on it and it is the parent, so
        # a commit landing meanwhile (the MCP server and the GUI on one repo)
        # makes create_commit refuse instead of this commit reverting it.
        head = None if repo.head_is_unborn else repo.head.peel(pygit2.Commit)
        index = repo.index
        tree_index = pygit2.Index()
        if head is not None:
            tree_index.read_tree(head.tree)
        for p_posix in _selected_files(repo, root, head, paths):
            if (root / p_posix).exists():
                index.add(p_posix)
                tree_index.add(index[p_posix])
            else:
                # Treated as a delete; ignore if it wasn't tracked.
                for idx in (index, tree_index):
                    try:
                        idx.remove(p_posix)
                    except (KeyError, OSError, pygit2.GitError):
                        pass
        tree_oid = tree_index.write_tree(repo)
        if head is not None and tree_oid == head.tree.id:
            raise GitError("nothing to commit (no changes staged)")
        parents = [head.id] if head is not None else []

        # The index goes first: when another git program holds its lock this
        # fails before anything is committed. If the commit then fails, the
        # paths are only left staged (with their work-tree content).
        index.write()
        try:
            oid = repo.create_commit("HEAD", sig, sig, message, tree_oid, parents)
        except (pygit2.GitError, OSError) as e:
            # The tip moved since HEAD was read ("current tip is not the first
            # parent"), or another program holds the branch's lock (OSError).
            raise GitError(
                f"{e}. Another git program changed the branch while "
                "committing, so nothing was committed: commit again"
            ) from e
    except pygit2.GitError as e:
        raise GitError(str(e)) from e
    return _short(oid)


# Requirements: MELLON-MCP-SRS-115, MELLON-VER-SRS-92
# Requirements: MELLON-MCP-SRS-112
def _leaves_repo(rel: str) -> bool:
    """Whether a path given relative to the repository root (posix-style)
    could name something outside it: absolute, a share, a drive, or a `..`
    part. Checked before the path reaches the disk."""
    return (
        rel.startswith("/")
        or re.match(r"[A-Za-z]:", rel) is not None
        or ".." in rel.split("/")
    )


def _selected_files(
    repo: pygit2.Repository,
    root: Path,
    head: pygit2.Commit | None,
    paths: Iterable[str],
) -> list[str]:
    """The files `commit` takes from `paths`, posix-style.

    MELLON-VER-SRS-91/-92 (term Selected path): a folder selects each file
    under it, in the work tree and at HEAD, so a folder deleted since HEAD
    selects each file HEAD holds there. Only files that differ from HEAD
    matter to the tree, so a folder is expanded to its uncommitted paths.
    Editor side files are never selected, even when named.
    """
    out: list[str] = []
    for p in paths:
        rel = str(p).replace("\\", "/").rstrip("/")
        if rel == ".":
            rel = ""
        if _leaves_repo(rel):
            raise GitError(f"path is outside the repository: {p!r}")
        target = root / rel
        is_dir = target.is_dir() and not target.is_symlink()
        if not is_dir and head is not None and rel and not os.path.lexists(target):
            try:
                is_dir = head.tree[rel].filemode == pygit2.GIT_FILEMODE_TREE
            except KeyError:
                pass
        if is_dir:
            out.extend(dirty_paths_under(repo, rel))
        elif not is_side_file(rel):
            out.append(rel)
    return out


_REGULAR_FILEMODES = (pygit2.GIT_FILEMODE_BLOB, pygit2.GIT_FILEMODE_BLOB_EXECUTABLE)


def _special_entry_under(
    repo: pygit2.Repository, tree: pygit2.Tree, rel: str
) -> str | None:
    """The first entry at or under `rel` in `tree` that is neither a folder
    nor a plain file (a symlink, or a submodule's gitlink), or None."""
    try:
        stack = [(rel, tree[rel])]
    except KeyError:
        return None
    while stack:
        path, entry = stack.pop()
        if entry.filemode == pygit2.GIT_FILEMODE_TREE:
            stack.extend((f"{path}/{e.name}", e) for e in repo[entry.id])
        elif entry.filemode not in _REGULAR_FILEMODES:
            return path
    return None


# Requirements: MELLON-VER-SRS-190, MELLON-VER-SRS-191, MELLON-VER-SRS-193, MELLON-VER-SRS-194,
#   MELLON-VER-SRS-205, MELLON-VER-SRS-208, MELLON-VER-SRS-211
def discard_paths(repo: pygit2.Repository, paths: Iterable[str]) -> list[str]:
    """Put everything under `paths` back to HEAD, in the work tree and index.

    Like `git restore --source=HEAD --staged --worktree -- <paths>` followed
    by `git clean -f -- <paths>`: modified and deleted files get HEAD's
    content back, staged changes are unstaged, and files HEAD doesn't have
    (untracked or staged-new) are removed. Ignored files and everything
    outside `paths` are left alone. `paths` are repo-relative files or
    folders (forward slashes); each must exist in HEAD. Restored files get
    the committed bytes as they are (no CRLF conversion), like mellon's own
    LF writes, through a temp file, so a symlink in the way is replaced, not
    written through.

    Everything is checked before any file is touched, and the index is
    written before the work tree: if a file write fails after that, running
    the discard again finishes the job.

    Returns the repo-relative paths that changed, sorted. Raises GitError
    when a merge is in progress, another git program holds the index lock,
    a path isn't in HEAD (never committed, so there's nothing to restore it
    to), or something under `paths` isn't a plain file (a nested git
    repository, a folder where HEAD has a file, a symlink or submodule in
    HEAD): those are left for the user to sort out with git.
    """
    rels = [str(p).replace("\\", "/").strip("/") for p in paths]
    try:
        _refuse_during_merge(repo, "discard again")
        _refuse_while_index_locked(repo, "discard again")
        head_tree = (
            None if repo.head_is_unborn else repo.head.peel(pygit2.Commit).tree
        )
        for rel in rels:
            if head_tree is None or not rel or _entry_id(head_tree, rel) is None:
                raise GitError(
                    f"{rel!r} is not in the last commit, so there is nothing "
                    "to restore it to"
                )
            # MELLON-VER-SRS-209: refused when HEAD holds a symlink or
            # submodule anywhere under the path, changed or not.
            special = _special_entry_under(repo, head_tree, rel)
            if special is not None:
                raise GitError(
                    f"{special!r} is a symlink or submodule in the last "
                    "commit, which Mellon doesn't restore; discard with git"
                )
        root = Path(repo.workdir)
        prefixes = tuple(f"{rel}/" for rel in rels)
        changed = sorted(
            p
            for p in (k.replace("\\", "/") for k in repo.status())
            if p in rels or p.startswith(prefixes)
        )
        # (rel, HEAD entry to restore, or None to delete)
        plan: list[tuple[str, pygit2.Object | None]] = []
        for rel in changed:
            target = root / rel
            if rel.endswith("/") or (target.is_dir() and not target.is_symlink()):
                raise GitError(
                    f"{rel.rstrip('/')!r} is a folder git does not track as "
                    "files here (for example a nested git repository); move "
                    "or delete it yourself, then discard again"
                )
            try:
                entry = head_tree[rel]
            except KeyError:
                entry = None
            if entry is not None and entry.filemode == pygit2.GIT_FILEMODE_TREE:
                entry = None  # a file where HEAD has a folder: delete it
            if entry is not None and entry.filemode not in _REGULAR_FILEMODES:
                raise GitError(
                    f"{rel!r} is a symlink or submodule in the last commit; "
                    "restore it with git"
                )
            plan.append((rel, entry))

        index = repo.index
        for rel, entry in plan:
            if entry is None:
                if rel in index:
                    index.remove(rel)
            else:
                index.add(pygit2.IndexEntry(rel, entry.id, entry.filemode))
        index.write()
        for rel, entry in plan:
            target = root / rel
            if entry is None:
                # New since HEAD (unlink removes a symlink, not its target).
                target.unlink(missing_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            _replace_file(
                target,
                repo[entry.id].data,
                executable=entry.filemode == pygit2.GIT_FILEMODE_BLOB_EXECUTABLE,
            )
    except pygit2.GitError as e:
        raise GitError(str(e)) from e
    return changed


_REPLACE_ATTEMPTS = 5
_REPLACE_RETRY_DELAY = 0.05  # seconds


# Requirements: MELLON-STORE-SRS-167, MELLON-STORE-SRS-171
def _replace_file(path: Path, data: bytes, *, executable: bool = False) -> None:
    """Write `data` to a temp sibling and `os.replace` it over `path`.

    Same pattern as `editor._write_tree` (which imports this module, so it
    can't be shared from there): no truncated file on failure, and a
    symlink at `path` is replaced rather than followed.
    """
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        if executable:
            os.chmod(tmp, os.stat(tmp).st_mode | 0o111)
        # Windows refuses to replace a file another process holds open
        # without FILE_SHARE_DELETE; those holds are brief, so retry.
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_RETRY_DELAY)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


# Requirements: MELLON-CHECK-SRS-117, MELLON-MCP-SRS-8, MELLON-MCP-SRS-10, MELLON-STORE-SRS-5,
#   MELLON-STORE-SRS-6, MELLON-STORE-SRS-7, MELLON-STORE-SRS-8, MELLON-STORE-SRS-12,
#   MELLON-STORE-SRS-14, MELLON-STORE-SRS-15
def check_repo_root(root: str | Path) -> str | None:
    """Why `root` can't be used as a mellon repo root, or None when it can.

    Git paths are built as `<doc-id>/...` from the git work-tree root, so the
    documents must sit directly in it; and suspect detection needs full
    history (in a shallow clone every link would read SUSPECT).
    """
    try:
        repo, git_root = discover_repo(root)
    except GitError:
        return f"{root} is not inside a git repository (run `git init` there)"
    except pygit2.GitError as e:
        # Found but unopenable: corrupt, unsupported format, or not owned
        # by the current user.
        return f"{root}: cannot open git repository: {e}"
    # MELLON-STORE-SRS-9: libgit2 opens a .git folder whose HEAD git can't
    # read, which git itself calls "not a git repository". Git's rule: HEAD
    # holds a commit hash, or names a ref under refs/ (born or not).
    try:
        head = repo.lookup_reference("HEAD")
    except (pygit2.GitError, KeyError) as e:
        return f"{root}: cannot open git repository: {e}"
    if isinstance(head.target, str) and not head.target.startswith("refs/"):
        return (
            f"{root}: cannot open git repository: HEAD names {head.target!r}, "
            f"not a ref under refs/"
        )
    # MELLON-STORE-SRS-12: a bare repository has no work tree at all, so it
    # isn't a subfolder of one either.
    if repo.is_bare:
        return (
            f"{root} is not inside a git work tree: it is a bare repository "
            f"(clone it with your git client and open the clone)"
        )
    if Path(root).resolve() != git_root:
        return (
            f"{root} is not the root of its git work tree ({git_root}); "
            f"mellon documents must sit directly under the git root"
        )
    if repo.is_shallow:
        return (
            f"{git_root} is a shallow clone; suspect-link detection needs "
            f"full history (run `git fetch --unshallow`)"
        )
    return None


def show_blob_at(
    repo: pygit2.Repository, rel_path: str, commit_ref: str
) -> str:
    """Return the UTF-8 content of `rel_path` as it was at `commit_ref`.

    commit_ref may be a short or full hash, a branch name, or any other ref
    that `git rev-parse` would accept.

    Raises GitError if the ref can't be resolved or the path isn't present
    in that commit's tree.
    """
    try:
        obj = repo.revparse_single(commit_ref)
    except (pygit2.GitError, KeyError) as e:
        raise GitError(f"cannot resolve {commit_ref!r}: {e}") from e
    commit_obj = obj.peel(pygit2.Commit)
    try:
        entry = commit_obj.tree[rel_path]
    except KeyError as e:
        raise GitError(
            f"{rel_path!r} not present at {commit_ref}"
        ) from e
    blob = repo[entry.id]
    return blob.data.decode("utf-8")


def blob_id_at(
    repo: pygit2.Repository, rel_path: str, commit_ref: str
) -> pygit2.Oid | None:
    """Blob id of `rel_path` at `commit_ref`, or None if it isn't there.

    Raises GitError if the ref can't be resolved to a commit.
    """
    try:
        commit_obj = repo.revparse_single(commit_ref).peel(pygit2.Commit)
    except (pygit2.GitError, KeyError, ValueError) as e:
        raise GitError(f"cannot resolve {commit_ref!r}: {e}") from e
    return _entry_id(commit_obj.tree, rel_path)


def list_tree_filenames(
    repo: pygit2.Repository, rel_dir: str, commit_ref: str
) -> list[str]:
    """Names of blobs directly under `rel_dir` at `commit_ref`, sorted.

    Non-recursive: subdirectories are skipped, only file blobs at the immediate
    level of `rel_dir` are returned. Empty list when `rel_dir` doesn't exist
    at that ref. Pass `rel_dir=""` to list the top of the tree.

    Raises GitError if the ref itself can't be resolved.
    """
    try:
        obj = repo.revparse_single(commit_ref)
    except (pygit2.GitError, KeyError) as e:
        raise GitError(f"cannot resolve {commit_ref!r}: {e}") from e
    commit_obj = obj.peel(pygit2.Commit)
    rel_dir = rel_dir.replace("\\", "/").strip("/")
    if rel_dir == "":
        tree = commit_obj.tree
    else:
        try:
            entry = commit_obj.tree[rel_dir]
        except KeyError:
            return []
        sub = repo[entry.id]
        if not isinstance(sub, pygit2.Tree):
            return []
        tree = sub
    return sorted(
        e.name for e in tree if e.filemode != pygit2.GIT_FILEMODE_TREE
    )


def head_doc_folder_names(
    repo: pygit2.Repository, rel_dir: str = ""
) -> frozenset[str]:
    """Paths of the document folders under `rel_dir` in HEAD, relative to
    `rel_dir` with `/` separators.

    The same rule as `repo.doc_folder_names` on the work tree: a folder
    qualifies when HEAD has `<folder>/<folder_name>.xml`, at any depth, and
    isn't searched further; dot-folders are skipped. Empty for an unborn
    HEAD or a `rel_dir` HEAD doesn't have.
    """
    if repo.head_is_unborn:
        return frozenset()
    tree = repo.head.peel(pygit2.Commit).tree
    rel_dir = rel_dir.replace("\\", "/").strip("/")
    if rel_dir not in ("", "."):
        try:
            tree = repo[tree[rel_dir].id]
        except KeyError:
            return frozenset()
        if not isinstance(tree, pygit2.Tree):
            return frozenset()
    return frozenset(tree_doc_folders(repo, tree))


def tree_doc_folders(repo: pygit2.Repository, tree: pygit2.Tree) -> list[str]:
    """Paths (relative to `tree`, `/` separators) of the document folders in
    `tree`, at any depth: the rule `repo.discover_documents` applies to the
    work tree. Dot-folders are skipped, and document folders aren't searched
    further."""
    out: list[str] = []

    def walk(t: pygit2.Tree, prefix: str) -> None:
        for entry in t:
            if entry.filemode != pygit2.GIT_FILEMODE_TREE or entry.name.startswith("."):
                continue
            sub = repo[entry.id]
            try:
                manifest = sub[f"{entry.name}.xml"]
            except KeyError:
                manifest = None
            if manifest is not None and manifest.filemode in _REGULAR_FILEMODES:
                out.append(f"{prefix}{entry.name}")
            else:
                walk(sub, f"{prefix}{entry.name}/")

    walk(tree, "")
    return out


def tree_doc_folder(
    repo: pygit2.Repository, tree: pygit2.Tree, doc_id: str
) -> str | None:
    """Path of document `doc_id`'s folder in `tree` (see `tree_doc_folders`);
    None when no folder, or more than one, holds it. A document at the root
    is returned without searching the rest of the tree."""
    try:
        entry = tree[doc_id]
        if (
            entry.filemode == pygit2.GIT_FILEMODE_TREE
            and repo[entry.id][f"{doc_id}.xml"].filemode in _REGULAR_FILEMODES
        ):
            return doc_id
    except KeyError:
        pass
    hits = [p for p in tree_doc_folders(repo, tree) if p.rsplit("/", 1)[-1] == doc_id]
    return hits[0] if len(hits) == 1 else None


# Requirements: MELLON-VER-SRS-375
def head_summary(repo: pygit2.Repository) -> tuple[str | None, str | None]:
    """Return `(branch_name, short_hash)` for the repository's current HEAD.

    `branch_name` is None when HEAD is detached; `short_hash` is None when the
    repo has no commits yet. Both are strings otherwise.
    """
    try:
        head_ref = repo.head
    except (pygit2.GitError, KeyError):
        return None, None

    try:
        short = _short(head_ref.target)
    except (pygit2.GitError, KeyError):
        short = None

    branch: str | None = None
    if not repo.head_is_detached:
        name = head_ref.shorthand
        if name:
            branch = name
    return branch, short


# A path differs from HEAD in the work tree or in the index (staged, e.g. by
# another git client): either way its change is not committed yet.
_UNCOMMITTED_MASK = (
    pygit2.GIT_STATUS_WT_NEW
    | pygit2.GIT_STATUS_WT_MODIFIED
    | pygit2.GIT_STATUS_WT_DELETED
    | pygit2.GIT_STATUS_WT_TYPECHANGE
    | pygit2.GIT_STATUS_WT_RENAMED
    | pygit2.GIT_STATUS_INDEX_NEW
    | pygit2.GIT_STATUS_INDEX_MODIFIED
    | pygit2.GIT_STATUS_INDEX_DELETED
    | pygit2.GIT_STATUS_INDEX_TYPECHANGE
    | pygit2.GIT_STATUS_INDEX_RENAMED
)


# Editor side files written next to the file being edited: draw.io keeps a
# `.$<name>.bkp` backup (and `.$<name>.dtmp` drafts) beside every figure it
# saves, Office a `~$<name>` lock file. They are never Mellon content.
_SIDE_FILE_PREFIXES = (".$", "~$")


# Requirements: MELLON-VER-SRS-184
def is_side_file(path: str) -> bool:
    """True for an editor side file (`.$*` / `~$*`), judged by its name."""
    return path.replace("\\", "/").rsplit("/", 1)[-1].startswith(_SIDE_FILE_PREFIXES)


# Requirements: MELLON-GUI-SRS-117, MELLON-VER-SRS-146, MELLON-VER-SRS-184
def dirty_paths_under(
    repo: pygit2.Repository, folder_rel: str
) -> list[str]:
    """Uncommitted paths under `folder_rel`, posix-style, sorted.

    Filters `repo.status()` to entries whose path starts with `folder_rel/`
    (or equals it). Returns repo-relative posix paths suitable for passing
    straight to `commit(paths=...)`. Matches what `git status --short` would
    list: new, modified, deleted, typechange, renamed, in the work tree or
    staged (ignored files are not listed). An empty `folder_rel` means the
    whole repo.
    A staged file must be listed: `commit` builds the tree from HEAD plus
    the listed paths, so a file left out would be left out of the commit.
    Editor side files (`.$*`, `~$*`, e.g. draw.io's `.$<fig>.svg.bkp`) are
    skipped so a commit never sweeps them in.
    """
    folder_rel = folder_rel.replace("\\", "/").rstrip("/")
    prefix = folder_rel + "/" if folder_rel else ""
    out: list[str] = []
    for path, flags in repo.status().items():
        if not (flags & _UNCOMMITTED_MASK):
            continue
        norm = path.replace("\\", "/")
        if prefix and norm != folder_rel and not norm.startswith(prefix):
            continue
        if is_side_file(norm):
            continue
        out.append(norm)
    out.sort()
    return out


# The files the on-disk format defines, by their path in a document's folder.
_DOCUMENT_FILE_RE = re.compile(
    r"(?:objects|links|views|filters)/[^/]+\.xml|figures/[^/]+\.svg"
)
_DOCUMENT_DIRS = ("", "objects/", "links/", "views/", "filters/", "figures/")


# Requirements: MELLON-PDF-SRS-90, MELLON-PDF-SRS-91
def uncommitted_documents(
    repo: pygit2.Repository, folders: Mapping[str, str]
) -> set[str]:
    """The documents of `folders` (id → repo-relative folder) that have an
    uncommitted document file.

    Unlike `dirty_paths_under`, only files that the on-disk format defines
    count, so a backup or a PDF in the folder doesn't, and such a file counts
    even when git ignores it: no commit holds it.
    """
    out: set[str] = set()
    for path, flags in repo.status(ignored=True).items():
        ignored = bool(flags & pygit2.GIT_STATUS_IGNORED)
        if not (ignored or flags & _UNCOMMITTED_MASK) or is_side_file(path):
            continue
        for doc_id, folder in folders.items():
            if ignored and path.endswith("/"):  # a whole folder, not listed further
                hit = path in {f"{folder}/{d}" for d in _DOCUMENT_DIRS} or (
                    f"{folder}/".startswith(path)
                )
            else:
                name = path[len(folder) + 1:] if path.startswith(f"{folder}/") else ""
                hit = name in (f"{doc_id}.xml", f"{doc_id}.rules.xml") or bool(
                    _DOCUMENT_FILE_RE.fullmatch(name)
                )
            if hit:
                out.add(doc_id)
    return out


# Requirements: MELLON-TRACE-SRS-117, MELLON-VER-SRS-62, MELLON-VER-SRS-217, MELLON-VER-SRS-222
def log_for_path(
    repo: pygit2.Repository,
    rel_path: str | Iterable[str],
    max_entries: int = 10,
    since_commit: str | None = None,
) -> list[dict]:
    """Commits on HEAD's history that changed `rel_path`, newest first.

    Matches `git log -- <rel_path>` for linear histories: emits a commit iff
    the blob at `rel_path` differs from every parent's blob at the same path
    (so unrelated commits, and merges that only bring in one side's change,
    are filtered out; the commit that made the change is listed instead).

    `rel_path` may be several paths taken as one unit — an object's XML plus
    its figure, as `last_commit_for_paths` does: a commit is listed when the
    set of blobs differs from every parent's, like `git log -- <p1> <p2>`.

    Args:
        max_entries: stop after this many matches.
        since_commit: if given, leave out this commit and everything it
            contains, like `git log <since_commit>..HEAD`. Useful for "what
            changed on this file since ack X?", including on branches merged
            in later, and when X is no longer on HEAD's history.

    Returns a list of `{commit_oid, short_hash, message, author, email,
    timestamp}` dicts. `commit_oid` is the full hex; `timestamp` is the
    author's unix timestamp (seconds since epoch).
    """
    stop_oid = None
    if since_commit is not None:
        try:
            stop_oid = repo.revparse_single(since_commit).peel(pygit2.Commit).id
        except (pygit2.GitError, KeyError) as e:
            raise GitError(f"cannot resolve since_commit={since_commit!r}: {e}") from e

    try:
        head_oid = repo.head.target
    except (pygit2.GitError, KeyError):
        return []

    paths = [rel_path] if isinstance(rel_path, str) else list(rel_path)
    _load_changes(repo.path)
    results: list[dict] = []
    walker = repo.walk(head_oid, pygit2.GIT_SORT_TOPOLOGICAL)
    if stop_oid is not None:
        walker.hide(stop_oid)
    for commit_obj in walker:
        before = [parent.tree for parent in commit_obj.parents] or [None]
        if all(
            any(_differs(repo, tree, commit_obj.tree, p) for p in paths)
            for tree in before
        ):
            results.append(
                {
                    "commit_oid": str(commit_obj.id),
                    "short_hash": _short(commit_obj.id),
                    "message": (commit_obj.message or "").splitlines()[0],
                    "author": commit_obj.author.name,
                    "email": commit_obj.author.email,
                    "timestamp": commit_obj.author.time,
                }
            )
            if len(results) >= max_entries:
                break

    _save_changes(repo.path)
    return results


# --- issue tags -----------------------------------------------------------


# Requirements: MELLON-VER-SRS-243
def validate_issue(value: str) -> None:
    """Raise `GitError` if `value` isn't a non-empty dot-separated numeric
    sequence. Accepts '1', '1.2', '12.23.54'; rejects '', 'draft', '1.2.x'."""
    if not _ISSUE_RE.match(value):
        raise GitError(
            f"issue {value!r} must be a dot-separated numeric sequence "
            f"(e.g. '1', '1.2', '12.23.54')"
        )


def increment_issue(current: str) -> str:
    """'1' -> '2'; '12.23.54' -> '12.23.55'; '' -> '1'.

    Returns '' if `current` is non-empty and doesn't match the numeric-dot
    pattern — callers can detect that and prompt for a manual value.
    """
    if not current:
        return "1"
    if not _ISSUE_RE.match(current):
        return ""
    head, _, tail = current.rpartition(".")
    bumped = str(int(tail) + 1)
    return f"{head}.{bumped}" if head else bumped


def _issue_key(issue: str) -> tuple[int, ...]:
    return tuple(int(p) for p in issue.split("."))


# Requirements: MELLON-VER-SRS-239
def _issue_tag_ref(doc_id: str, issue: str) -> str:
    return f"refs/tags/{doc_id}{_ISSUE_TAG_INFIX}{issue}"


def _is_ancestor(
    repo: pygit2.Repository,
    ancestor_oid: pygit2.Oid,
    descendant_oid: pygit2.Oid,
) -> bool:
    """True if `ancestor_oid` is reachable from `descendant_oid`."""
    if ancestor_oid == descendant_oid:
        return True
    try:
        base = repo.merge_base(ancestor_oid, descendant_oid)
    except (pygit2.GitError, KeyError):
        return False
    return base == ancestor_oid


# Requirements: MELLON-CHECK-SRS-105, MELLON-VER-SRS-250
def current_issue(repo: pygit2.Repository, doc_id: str) -> str:
    """Highest issue tag for `doc_id` reachable from HEAD.

    Scans `refs/tags/<doc_id>-issue-*`, filters to those whose target commit
    is an ancestor of HEAD (so cross-branch tags don't pollute the value),
    and returns the highest version-sorted issue. Empty string when no such
    tag exists or HEAD is unborn.
    """
    try:
        head_oid = repo.head.target
    except (pygit2.GitError, KeyError):
        return ""
    prefix = f"refs/tags/{doc_id}{_ISSUE_TAG_INFIX}"
    candidates: list[tuple[tuple[int, ...], str]] = []
    for ref_name in repo.references:
        if not ref_name.startswith(prefix):
            continue
        issue_str = ref_name[len(prefix):]
        if not _ISSUE_RE.match(issue_str):
            continue
        try:
            target_commit = repo.references[ref_name].peel(pygit2.Commit)
        except (pygit2.GitError, KeyError):
            continue
        if not _is_ancestor(repo, target_commit.id, head_oid):
            continue
        candidates.append((_issue_key(issue_str), issue_str))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][1]


def issue_tags(
    repo: pygit2.Repository, doc_id: str, *, reachable_only: bool = False
) -> list[tuple[str, str, pygit2.Oid]]:
    """Every `<doc_id>-issue-*` tag as `(issue, tag_name, commit_oid)`,
    highest issue first.

    `reachable_only` keeps the tags whose commit is an ancestor of HEAD, as
    `current_issue` does (none when HEAD is unborn).
    """
    head_oid = None
    if reachable_only:
        try:
            head_oid = repo.head.target
        except (pygit2.GitError, KeyError):
            return []
    prefix = f"refs/tags/{doc_id}{_ISSUE_TAG_INFIX}"
    out: list[tuple[tuple[int, ...], str, str, pygit2.Oid]] = []
    for ref_name in repo.references:
        if not ref_name.startswith(prefix):
            continue
        issue_str = ref_name[len(prefix):]
        if not _ISSUE_RE.match(issue_str):
            continue
        try:
            target_commit = repo.references[ref_name].peel(pygit2.Commit)
        except (pygit2.GitError, KeyError):
            continue
        if head_oid is not None and not _is_ancestor(repo, target_commit.id, head_oid):
            continue
        tag_name = ref_name[len("refs/tags/"):]
        out.append((_issue_key(issue_str), issue_str, tag_name, target_commit.id))
    out.sort(key=lambda t: t[0], reverse=True)
    return [(issue, name, oid) for _key, issue, name, oid in out]


# Requirements: MELLON-PDF-SRS-88
def commit_date(repo: pygit2.Repository, oid: pygit2.Oid) -> str:
    """The committer date of `oid` as YYYY-MM-DD, in the committer's own time
    zone, so that it reads the same on every computer."""
    who = repo[oid].peel(pygit2.Commit).committer
    zone = timezone(timedelta(minutes=who.offset))
    return datetime.fromtimestamp(who.time, zone).strftime("%Y-%m-%d")


# Requirements: MELLON-PDF-SRS-89
def document_changed_since(
    repo: pygit2.Repository, doc_id: str, oid: pygit2.Oid
) -> bool:
    """True when a file in `doc_id`'s folder differs between the commit `oid`
    and HEAD. Moving the folder changes no file in it."""
    trees = (repo[oid].peel(pygit2.Commit).tree, repo.head.peel(pygit2.Commit).tree)
    if trees[0].id == trees[1].id:
        return False
    folders = [tree_doc_folder(repo, tree, doc_id) for tree in trees]
    before, after = (
        subtree_id(tree, folder) if folder else None
        for tree, folder in zip(trees, folders)
    )
    return before is None or before != after


# Requirements: MELLON-PDF-SRS-87
def names_a_commit(repo: pygit2.Repository, text: str) -> bool:
    """True when git's revision syntax resolves `text` to a commit."""
    try:
        repo.revparse_single(text).peel(pygit2.Commit)
    except (pygit2.GitError, KeyError, ValueError):
        return False
    return True


def issue_tags_by_commit(repo: pygit2.Repository, doc_id: str) -> dict[str, str]:
    """Map full commit-oid hex -> issue string for every `<doc_id>-issue-*` tag.

    When multiple tags point to the same commit, the highest version wins.
    No reachability filtering: tags from other branches are included, since
    the caller looks up specific commits by oid.
    """
    prefix = f"refs/tags/{doc_id}{_ISSUE_TAG_INFIX}"
    by_commit: dict[str, tuple[tuple[int, ...], str]] = {}
    for ref_name in repo.references:
        if not ref_name.startswith(prefix):
            continue
        issue_str = ref_name[len(prefix):]
        if not _ISSUE_RE.match(issue_str):
            continue
        try:
            target_commit = repo.references[ref_name].peel(pygit2.Commit)
        except (pygit2.GitError, KeyError):
            continue
        key = _issue_key(issue_str)
        oid_hex = str(target_commit.id)
        existing = by_commit.get(oid_hex)
        if existing is None or key > existing[0]:
            by_commit[oid_hex] = (key, issue_str)
    return {oid: pair[1] for oid, pair in by_commit.items()}


# Requirements: MELLON-VER-SRS-239, MELLON-VER-SRS-245, MELLON-VER-SRS-247, MELLON-VER-SRS-290,
#   MELLON-VER-SRS-374
def create_issue_tag(
    repo: pygit2.Repository,
    doc_id: str,
    issue: str,
    oid: pygit2.Oid,
) -> str:
    """Create a lightweight `refs/tags/<doc_id>-issue-<issue>` ref at `oid`.

    Validates the issue format, refuses an issue that isn't higher than the
    document's current one (so '2' after '3', or '03' after '3', can't
    create a confusing second tag), and refuses to overwrite an existing tag.
    Returns the bare tag name (without the `refs/tags/` prefix).
    """
    validate_issue(issue)
    ref_name = _issue_tag_ref(doc_id, issue)
    if ref_name in repo.references:
        raise GitError(f"tag {ref_name[len('refs/tags/'):]!r} already exists")
    current = current_issue(repo, doc_id)
    if current and _issue_key(issue) <= _issue_key(current):
        raise GitError(
            f"issue {issue!r} must be higher than the current issue {current!r}"
        )
    try:
        repo.references.create(ref_name, oid)
    except (pygit2.GitError, ValueError) as e:
        raise GitError(f"failed to create tag {ref_name!r}: {e}") from e
    return f"{doc_id}{_ISSUE_TAG_INFIX}{issue}"


# --- free-named tags ------------------------------------------------------

# `<anything>-issue-<n>` belongs to the issue tags: `current_issue` would read
# such a tag as an issue of a document with that id.
_ISSUE_FORM_RE = re.compile(
    r"^.+" + re.escape(_ISSUE_TAG_INFIX) + r"\d+(\.\d+)*$"
)


def tag_names(repo: pygit2.Repository) -> tuple[str, ...]:
    """Every tag's name (without `refs/tags/`), sorted."""
    prefix = "refs/tags/"
    return tuple(
        sorted(r[len(prefix):] for r in repo.references if r.startswith(prefix))
    )


# Requirements: MELLON-VER-SRS-273, MELLON-VER-SRS-274, MELLON-VER-SRS-275
def tag_name_error(name: str, existing: Iterable[str]) -> str:
    """Why `name` can't be a new tag, or "" when it can.

    Pure (no repo access), so the commit dialog checks as the user types:
    `existing` is the repo's tag names (`tag_names`). Refuses names git
    won't take (spaces, `~^:?*[\\`, `..`, a leading `-`, ...), names already
    taken, and the `<doc-id>-issue-<n>` form reserved for issue tags.
    """
    if not name:
        return "Tag name must not be empty."
    if name.startswith("-") or not pygit2.reference_is_valid_name(
        f"refs/tags/{name}"
    ):
        return (
            f"{name!r} is not a valid tag name (no spaces or any of "
            "~ ^ : ? * [ \\, no '..', and it must not start with '-')."
        )
    if name in set(existing):
        return f"Tag {name!r} already exists."
    if _ISSUE_FORM_RE.match(name):
        return (
            f"{name!r} has the form of an issue tag (<doc-id>-issue-<n>); "
            "raise the issue for that instead."
        )
    return ""


# Requirements: MELLON-VER-SRS-272, MELLON-VER-SRS-290
def create_tag(
    repo: pygit2.Repository,
    name: str,
    oid: pygit2.Oid,
    message: str = "",
) -> str:
    """Create an annotated tag `name` at commit `oid`. Returns `name`.

    Annotated, unlike the issue tags: it records who tagged and when, and
    `git push --follow-tags` publishes it. The tagger is the git identity
    (as for commits); an empty `message` becomes the tag name. Raises
    `GitError` for any name `tag_name_error` refuses.
    """
    error = tag_name_error(name, tag_names(repo))
    if error:
        raise GitError(error)
    tagger = _resolve_signature(repo)
    try:
        repo.create_tag(
            name, oid, pygit2.GIT_OBJECT_COMMIT, tagger, message or name
        )
    except (pygit2.GitError, ValueError) as e:
        raise GitError(f"failed to create tag {name!r}: {e}") from e
    return name
