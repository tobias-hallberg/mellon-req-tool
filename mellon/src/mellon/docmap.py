"""The document map: every document as a tree that hangs downward.

`build_map` gathers what the map shows (one box per document, one line per
document and parent, with link types, coverage and suspect counts) from data
Mellon already has: `Document.parents`, `coverage_report` and suspect scans.
A document with child documents also gets their combined coverage of it.
`layout` places it: rows from the parents, an order in each row that keeps
lines from crossing, and line routes that pass between the boxes of the rows
they skip. Neither touches the disk or Qt, so the GUI, the MCP server and the
tests share them.

Rows: a document none of whose parents is in the repository sits in row 0;
every other document sits one row below whichever of its parents is lowest.
A document that fails to load has no known parents, so it sits in row 0. In
a parent cycle (an error the validator doesn't stop) the cycle is broken at
the first document met in id order, so rows stay defined.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from .coverage import coverage_report
from .repo import DocLoadError, LoadedDoc
from .suspects import LinkState, LinkStatus

# --- content ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MapBox:
    """One document on the map.

    `folder` is the folder holding the document folder, relative to the
    repository root with `/` separators ("" at the root). `object_counts`
    is `(type, count)` per object type, most common first. `suspect` is the
    number of suspect links going out of the document, None until its suspect
    scan is known. `error` is the loader's message for a document that fails
    to load (it then has no title, counts or parents).

    `covered`/`total` is the document's combined coverage: how many of its
    objects (headings left out) have a link from at least one of its child
    documents. Both are None when it has no child document on the map, or
    fails to load.
    """

    doc_id: str
    title: str
    folder: str
    date: str
    object_counts: tuple[tuple[str, int], ...]
    row: int
    parents: tuple[str, ...]
    suspect: int | None = None
    error: str | None = None
    covered: int | None = None
    total: int | None = None

    @property
    def failed(self) -> bool:
        return self.error is not None

    @property
    def coverage_percent(self) -> float | None:
        return _percent(self.covered, self.total)


@dataclass(frozen=True, slots=True)
class MapLine:
    """A line from a child document up to one of its parents.

    `covered`/`total` is the child's coverage of the parent: how many of the
    parent's objects (headings left out) have at least one link from the
    child (`coverage_report`). Both are None when the parent fails to load.
    `suspect` is the number of suspect links from the child to the parent,
    None until the child's suspect scan is known.
    """

    child: str
    parent: str
    link_types: tuple[str, ...]
    link_count: int
    covered: int | None
    total: int | None
    suspect: int | None = None

    @property
    def coverage_percent(self) -> float | None:
        return _percent(self.covered, self.total)


def _percent(covered: int | None, total: int | None) -> float | None:
    if total is None or covered is None:
        return None
    return covered / total * 100.0 if total else 0.0


@dataclass(frozen=True, slots=True)
class DocumentMap:
    boxes: tuple[MapBox, ...]  # sorted by doc id
    lines: tuple[MapLine, ...]  # sorted by (child, parent)
    _by_id: dict[str, MapBox] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        self._by_id.update({b.doc_id: b for b in self.boxes})

    @property
    def rows(self) -> int:
        return max((b.row for b in self.boxes), default=-1) + 1

    def box(self, doc_id: str) -> MapBox | None:
        return self._by_id.get(doc_id)

    def line(self, child: str, parent: str) -> MapLine | None:
        for ln in self.lines:
            if ln.child == child and ln.parent == parent:
                return ln
        return None

    def parent_lines(self, doc_id: str) -> list[MapLine]:
        return [ln for ln in self.lines if ln.child == doc_id]

    def child_lines(self, doc_id: str) -> list[MapLine]:
        return [ln for ln in self.lines if ln.parent == doc_id]

    def shares_parent(self, line: MapLine) -> bool:
        """Whether `line`'s parent has other child documents: the line's
        coverage is then only the child's share of the parent's, and the
        parent's box holds the figure to judge."""
        return sum(1 for ln in self.lines if ln.parent == line.parent) > 1

    def traces(self, doc_id: str) -> tuple[frozenset[str], frozenset[str]]:
        """`(up, down)`: every document `doc_id` traces up to, and every
        document that traces down to it, directly or through others."""
        graphs: tuple[dict[str, list[str]], dict[str, list[str]]] = ({}, {})
        for ln in self.lines:
            graphs[0].setdefault(ln.child, []).append(ln.parent)
            graphs[1].setdefault(ln.parent, []).append(ln.child)
        out = []
        for graph in graphs:
            stack, reached = [doc_id], set()
            while stack:
                for nxt in graph.get(stack.pop(), ()):
                    if nxt not in reached and nxt != doc_id:
                        reached.add(nxt)
                        stack.append(nxt)
            out.append(frozenset(reached))
        return out[0], out[1]

    def lineage(self, doc_id: str) -> frozenset[str]:
        """`doc_id` and every document in its `traces`."""
        up, down = self.traces(doc_id)
        return up | down | {doc_id}

    def lineage_lines(self, doc_id: str) -> frozenset[tuple[str, str]]:
        """`(child, parent)` of the lines on `doc_id`'s traces: those above
        it towards its ancestors and those below it from its descendants."""
        up, down = self.traces(doc_id)
        above, below = up | {doc_id}, down | {doc_id}
        return frozenset(
            (ln.child, ln.parent) for ln in self.lines
            if (ln.child in above and ln.parent in up)
            or (ln.child in down and ln.parent in below)
        )


def build_map(
    repo_root: str | Path,
    docs: Mapping[str, LoadedDoc],
    load_errors: Sequence[DocLoadError] = (),
    scans: Mapping[str, Sequence[LinkStatus]] | None = None,
) -> DocumentMap:
    """The map of a repository's documents.

    `docs` and `load_errors` are what `repo.load_all` gives. `scans` holds
    suspect scans per document id; a document without one gets None counts.
    """
    root = Path(repo_root)
    scans = scans or {}
    failed = {e.doc_id: e for e in load_errors}
    present = set(docs) | set(failed)

    parents_of: dict[str, tuple[str, ...]] = {}
    for doc_id, loaded in docs.items():
        parents_of[doc_id] = tuple(
            dict.fromkeys(
                p for p in loaded.document.parents if p in present and p != doc_id
            )
        )
    for doc_id in failed:
        parents_of.setdefault(doc_id, ())
    rows = _rows(parents_of)

    lines, combined = _lines(docs, parents_of, scans)

    boxes: list[MapBox] = []
    for doc_id in sorted(present):
        if doc_id in docs:
            loaded = docs[doc_id]
            doc = loaded.document
            counts: dict[str, int] = {}
            for obj in doc.objects.values():
                kind = obj.attrs.get("type") or "Object"
                counts[kind] = counts.get(kind, 0) + 1
            scan = scans.get(doc_id)
            covered, total = combined.get(doc_id, (None, None))
            boxes.append(MapBox(
                doc_id=doc_id,
                title=doc.metadata.title,
                folder=_folder_of(root, loaded.folder),
                date=doc.metadata.date,
                object_counts=tuple(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))),
                row=rows[doc_id],
                parents=parents_of[doc_id],
                suspect=None if scan is None else _suspects(scan),
                covered=covered,
                total=total,
            ))
        else:
            err = failed[doc_id]
            boxes.append(MapBox(
                doc_id=doc_id, title="", folder=_folder_of(root, err.folder),
                date="", object_counts=(), row=rows[doc_id], parents=(),
                error=err.message,
            ))

    return DocumentMap(boxes=tuple(boxes), lines=tuple(lines))


def _lines(
    docs: Mapping[str, LoadedDoc],
    parents_of: Mapping[str, Sequence[str]],
    scans: Mapping[str, Sequence[LinkStatus]],
) -> tuple[list[MapLine], dict[str, tuple[int, int]]]:
    """The lines, and `(covered, total)` of each loaded document's combined
    coverage by its child documents."""
    lines: list[MapLine] = []
    covered_by_any: dict[str, set[str]] = {}
    totals: dict[str, int] = {}
    for child in sorted(docs):
        doc = docs[child].document
        scan = scans.get(child)
        for parent in sorted(parents_of[child]):
            types: set[str] = set()
            count = 0
            for link_list in doc.links.values():
                for link in link_list:
                    if link.target_doc == parent:
                        types.add(link.type)
                        count += 1
            covered = total = None
            if parent in docs:
                report = coverage_report(docs, parent, child)
                covered, total = report.covered, report.total
                # MELLON-TRACE-SRS-240: an object counts once, whichever
                # child documents link to it.
                totals[parent] = report.total
                covered_by_any.setdefault(parent, set()).update(
                    row.source_id for row in report.rows if row.covered
                )
            lines.append(MapLine(
                child=child,
                parent=parent,
                link_types=tuple(sorted(types)),
                link_count=count,
                covered=covered,
                total=total,
                suspect=None if scan is None else _suspects(scan, parent),
            ))
    combined = {p: (len(covered_by_any[p]), totals[p]) for p in totals}
    return lines, combined


def _suspects(scan: Sequence[LinkStatus], target_doc: str | None = None) -> int:
    return sum(
        1 for s in scan
        if s.state is LinkState.SUSPECT
        and (target_doc is None or s.link.target_doc == target_doc)
    )


def _folder_of(root: Path, doc_folder: Path) -> str:
    try:
        rel = Path(doc_folder).resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return ""
    parent = rel.parent.as_posix()
    return "" if parent == "." else parent


def _rows(parents_of: Mapping[str, Sequence[str]]) -> dict[str, int]:
    rows: dict[str, int] = {}
    visiting: set[str] = set()

    def row(doc_id: str) -> int | None:
        if doc_id in rows:
            return rows[doc_id]
        if doc_id in visiting:
            return None  # a parent cycle: this parent doesn't count
        visiting.add(doc_id)
        r = 0
        for p in sorted(parents_of.get(doc_id, ())):
            pr = row(p)
            if pr is not None:
                r = max(r, pr + 1)
        visiting.discard(doc_id)
        rows[doc_id] = r
        return r

    for doc_id in sorted(parents_of):
        row(doc_id)
    return rows


# --- layout ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Geometry:
    """Sizes the layout works in (scene pixels)."""

    box_width: float = 200.0
    box_height: float = 100.0
    box_gap: float = 40.0  # between two boxes in a row
    lane_gap: float = 16.0  # between a passing line and its neighbours
    row_gap: float = 76.0
    margin: float = 24.0
    top: float = 34.0  # above row 0, for the row labels
    attach_step: float = 30.0  # between lines meeting one box edge


@dataclass(frozen=True, slots=True)
class PlacedBox:
    doc_id: str
    x: float  # left
    y: float  # top
    width: float
    height: float

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2


@dataclass(frozen=True, slots=True)
class PlacedLine:
    """The route of a line from `child` up to `parent`.

    `points` starts on the child's top edge and ends on the parent's bottom
    edge. Between them, each row the line skips adds two points at the same
    x: where the line enters that row at its bottom and leaves it at its top.
    So points 0-1, 2-3, ... cross the gaps between rows (drawn as curves) and
    points 1-2, 3-4, ... pass straight through skipped rows. A line in a
    parent cycle (the parent is not above the child) is just its two ends.
    `label_at` is the middle of the gap nearest the child.
    """

    child: str
    parent: str
    points: tuple[tuple[float, float], ...]
    label_at: tuple[float, float]


@dataclass(frozen=True, slots=True)
class MapLayout:
    boxes: dict[str, PlacedBox]
    lines: tuple[PlacedLine, ...]
    row_tops: tuple[float, ...]
    width: float
    height: float


@dataclass(slots=True, eq=False)
class _Node:
    key: str
    row: int
    width: float
    is_box: bool
    up: list[_Node] = field(default_factory=list)
    down: list[_Node] = field(default_factory=list)
    pos: int = 0
    x: float = 0.0


def layout(dmap: DocumentMap, geometry: Geometry | None = None) -> MapLayout:
    """Place the boxes and route the lines of `dmap`. The same map always
    gives the same layout."""
    g = geometry or Geometry()
    n_rows = max(dmap.rows, 1)
    rows: list[list[_Node]] = [[] for _ in range(n_rows)]
    nodes: dict[str, _Node] = {}
    for b in dmap.boxes:
        n = _Node(b.doc_id, b.row, g.box_width, True)
        nodes[b.doc_id] = n
        rows[b.row].append(n)

    chains: list[tuple[MapLine, list[_Node]]] = []
    back: list[MapLine] = []
    for ln in dmap.lines:
        child, parent = nodes[ln.child], nodes[ln.parent]
        if parent.row >= child.row:
            back.append(ln)
            continue
        chain = [child]
        prev = child
        for r in range(child.row - 1, parent.row, -1):
            lane = _Node(f"{ln.child}\x00{ln.parent}\x00{r}", r, 0.0, False)
            rows[r].append(lane)
            prev.up.append(lane)
            lane.down.append(prev)
            chain.append(lane)
            prev = lane
        prev.up.append(parent)
        parent.down.append(prev)
        chain.append(parent)
        chains.append((ln, chain))

    _order(rows)
    _place(rows, g)

    tops = tuple(g.top + r * (g.box_height + g.row_gap) for r in range(n_rows))
    left = min((n.x - n.width / 2 for row in rows for n in row), default=0.0)
    shift = g.margin - left
    for row in rows:
        for n in row:
            n.x += shift
    right = max((n.x + n.width / 2 for row in rows for n in row), default=0.0)

    boxes = {
        n.key: PlacedBox(n.key, n.x - n.width / 2, tops[n.row], n.width, g.box_height)
        for n in nodes.values()
    }

    def spread(n: _Node, others: list[_Node]) -> dict[str, float]:
        ordered = sorted(others, key=lambda o: (o.x, o.key))
        k = len(ordered)
        step = 0.0
        if n.is_box and k > 1:
            step = min(g.attach_step, (n.width - 40) / (k - 1))
        return {o.key: n.x + (i - (k - 1) / 2) * step for i, o in enumerate(ordered)}

    top_at = {n.key: spread(n, n.up) for n in nodes.values()}
    bottom_at = {n.key: spread(n, n.down) for n in nodes.values()}

    placed: list[PlacedLine] = []
    for ln, chain in chains:
        child = chain[0]
        pts = [(top_at[child.key][chain[1].key], tops[child.row])]
        for prev, n in pairwise(chain):
            bottom = tops[n.row] + g.box_height
            if n.is_box:
                pts.append((bottom_at[n.key][prev.key], bottom))
            else:
                pts.append((n.x, bottom))
                pts.append((n.x, tops[n.row]))
        (x0, y0), (x1, y1) = pts[0], pts[1]
        placed.append(PlacedLine(ln.child, ln.parent, tuple(pts), ((x0 + x1) / 2, (y0 + y1) / 2)))
    for ln in back:
        c, p = boxes[ln.child], boxes[ln.parent]
        a = (c.center_x, c.y)
        b = (p.center_x, p.y + p.height)
        placed.append(PlacedLine(ln.child, ln.parent, (a, b), ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)))
    placed.sort(key=lambda p: (p.child, p.parent))

    height = tops[-1] + g.box_height + g.margin
    width = right + g.margin if nodes else 2 * g.margin
    return MapLayout(boxes, tuple(placed), tops, width, height)


def _index(rows: list[list[_Node]]) -> None:
    for row in rows:
        for i, n in enumerate(row):
            n.pos = i


def _crossings(rows: list[list[_Node]]) -> int:
    total = 0
    for row in rows[1:]:
        pairs = [(up.pos, n.pos) for n in row for up in n.up]
        for i, (a1, b1) in enumerate(pairs):
            for a2, b2 in pairs[i + 1:]:
                if (a1 - a2) * (b1 - b2) < 0:
                    total += 1
    return total


def _order(rows: list[list[_Node]]) -> None:
    """Order each row. The start order puts every node right after the nodes
    above it (in a forest, that has no crossings); barycentre sweeps then
    try to remove crossings and are kept only when they lower the count."""
    rows[0].sort(key=lambda n: (not n.down, n.key))
    _index(rows)

    def by_up(n: _Node) -> tuple:
        ups = sorted(u.pos for u in n.up)
        return (ups[0] if ups else -1, sum(ups) / len(ups) if ups else -1, not n.is_box, n.key)

    for row in rows[1:]:
        row.sort(key=by_up)
        _index([row])

    best = [list(r) for r in rows]
    best_count = _crossings(rows)

    def bary(n: _Node, nbs: list[_Node]) -> float:
        return sum(m.pos for m in nbs) / len(nbs) if nbs else float(n.pos)

    for _ in range(4):
        if best_count == 0:
            break
        for row in rows[1:]:
            row.sort(key=lambda n: (bary(n, n.up), not n.is_box, n.key))
            _index([row])
        for row in reversed(rows[:-1]):
            row.sort(key=lambda n: (bary(n, n.down), not n.is_box, n.key))
            _index([row])
        count = _crossings(rows)
        if count < best_count:
            best, best_count = [list(r) for r in rows], count
    rows[:] = best
    _index(rows)


def _place(rows: list[list[_Node]], g: Geometry) -> None:
    """x of every node: under the mean of its parents (or above the mean of
    its children), never closer to its neighbours than the gaps allow."""

    def gap(a: _Node, b: _Node) -> float:
        return g.box_gap if a.is_box and b.is_box else g.lane_gap

    def place(row: list[_Node], wanted: list[float]) -> None:
        if not row:
            return
        xs: list[float] = []
        for i, n in enumerate(row):
            x = wanted[i]
            if i:
                prev = row[i - 1]
                x = max(x, xs[-1] + prev.width / 2 + gap(prev, n) + n.width / 2)
            xs.append(x)
        # Pushing right drifts the row: shift it back to the wanted centre.
        shift = (sum(wanted) - sum(xs)) / len(xs)
        for n, x in zip(row, xs):
            n.x = x + shift

    def mean(ns: list[_Node]) -> float:
        return sum(m.x for m in ns) / len(ns)

    place(rows[0], [i * (g.box_width + g.box_gap) for i in range(len(rows[0]))])
    for row in rows[1:]:
        place(row, [mean(n.up) if n.up else 0.0 for n in row])
    for _ in range(3):
        for row in reversed(rows[:-1]):
            place(row, [mean(n.down) if n.down else n.x for n in row])
        for row in rows[1:]:
            place(row, [mean(n.up) if n.up else n.x for n in row])
