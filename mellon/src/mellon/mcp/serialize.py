"""Dataclass -> JSON-serializable dict conversions for MCP tool outputs.

Every conversion here is one-way (model -> dict) and produces stable, explicit
keys. No nested unknowns, no tuples (they become lists), no enums (they become
their `.value`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..coverage import CoverageReport
from ..repo import DocLoadError
from ..schema import (
    Attribute,
    Document,
    Filter,
    FilterRule,
    Link,
    Metadata,
    OutlineNode,
    RequirementObject,
    Table,
    View,
)
from ..search import SearchHit
from ..suspects import LinkStatus
from ..trace import TraceEdge

# Field names accepted by `document_summary_to_dict.include`. Any other
# value is silently dropped (so callers can mix the actual field names with
# wildcards without crashing on typos). `*` and `all` are aliases for "the
# full fat shape" — handy when a caller knows they want everything.
SUMMARY_INCLUDE_FIELDS: frozenset[str] = frozenset(
    {"metadata", "parents", "attributes", "outline", "views", "filters"}
)
SUMMARY_INCLUDE_ALL: frozenset[str] = frozenset({"*", "all"})


def outline_node_to_dict(node: OutlineNode) -> dict:
    return {
        "id": node.ref_id,
        "children": [outline_node_to_dict(c) for c in node.children],
    }


def attribute_to_dict(attr: Attribute) -> dict:
    return {
        "name": attr.name,
        "label": attr.label,
        "kind": attr.kind,
        "required": attr.required,
        "options": list(attr.options),
    }


def view_to_dict(view: View) -> dict:
    return {
        "slug": view.slug,
        "name": view.name,
        "visible": list(view.visible),
    }


def filter_rule_to_dict(rule: FilterRule) -> dict:
    return {
        "kind": rule.kind,
        "attr": rule.attr,
        "op": rule.op,
        "value": rule.value,
    }


def filter_to_dict(filt: Filter) -> dict:
    return {
        "slug": filt.slug,
        "name": filt.name,
        "combinator": filt.combinator,
        "keep_ancestors": filt.keep_ancestors,
        "rules": [filter_rule_to_dict(r) for r in filt.rules],
    }


def metadata_to_dict(meta: Metadata) -> dict:
    return {
        "title": meta.title,
        "author": meta.author,
        "date": meta.date,
    }


def table_to_dict(table: Table) -> dict:
    """Serialize a Table to nested lists/dicts.

    Cells carry `colspan`/`rowspan` only when > 1, mirroring the on-disk shape
    and keeping the common (unmerged) case compact.
    """
    rows: list[dict] = []
    for row in table.rows:
        cells: list[dict] = []
        for cell in row.cells:
            c: dict = {"text": cell.text}
            if cell.colspan != 1:
                c["colspan"] = cell.colspan
            if cell.rowspan != 1:
                c["rowspan"] = cell.rowspan
            cells.append(c)
        rows.append({"header": row.header, "cells": cells})
    return {
        "columns": [{"align": col.align} for col in table.columns],
        "rows": rows,
    }


def object_to_dict(obj: RequirementObject) -> dict:
    return {
        "id": obj.id,
        "attrs": dict(obj.attrs),
        "description": obj.description,
        "figure": obj.figure_path,
        "table": table_to_dict(obj.table) if obj.table is not None else None,
    }


def link_to_dict(link: Link) -> dict:
    return {
        "target_doc": link.target_doc,
        "target_id": link.target_id,
        "type": link.type,
        "ack": link.ack,
    }


def link_status_to_dict(status: LinkStatus) -> dict:
    return {
        "source_id": status.source_id,
        "link": link_to_dict(status.link),
        "state": status.state.value,
        "current_hash": status.current_hash,
        "reason": status.reason,
    }


def suspect_to_dict(status: LinkStatus, doc_id: str) -> dict:
    """One item of the `suspects` tool: the link status plus the id of the
    document holding the link. MELLON-PDF-SRS-54: the export tool's
    `suspect_links` uses this form too."""
    return {**link_status_to_dict(status), "doc_id": doc_id}


def trace_edge_to_dict(edge: TraceEdge) -> dict:
    return {
        "link_type": edge.link_type,
        "target_doc": edge.target_doc,
        "target_id": edge.target_id,
        "children": [trace_edge_to_dict(c) for c in edge.children],
    }


# Requirements: MELLON-TRACE-SRS-197, MELLON-TRACE-SRS-198
def coverage_report_to_dict(
    report: CoverageReport, *, include_lists: bool = False
) -> dict:
    """Coverage report as JSON: header counts plus optional per-object lists.

    The `uncovered` and `covered_objects` lists are only included when
    `include_lists=True`; otherwise the response carries just the totals so
    agents asking "what's the coverage percentage" don't pay for hundreds of
    object dicts they don't need.
    """
    out: dict = {
        "source_doc": report.source_doc,
        "target_doc": report.target_doc,
        "direction": report.direction,
        "link_type": report.link_type,
        "transitive": report.transitive,
        "total": report.total,
        "covered": report.covered,
        "coverage_percent": report.coverage_percent,
    }
    if include_lists:
        out["uncovered"] = [
            {"obj_id": r.source_id, "title": r.title}
            for r in report.rows
            if not r.covered
        ]
        out["covered_objects"] = [
            {"obj_id": r.source_id, "title": r.title, "link_count": r.link_count}
            for r in report.rows
            if r.covered
        ]
    return out


# Requirements: MELLON-EDIT-SRS-55, MELLON-EDIT-SRS-56
def document_summary_to_dict(
    doc: Document,
    folder: str,
    *,
    current_issue: str = "",
    include: frozenset[str] | None = None,
) -> dict:
    """Manifest-level view: counts always, heavier fields opt-in via `include`.

    The compact default (`include=None`) carries only `doc_id`, `folder`,
    `object_count`, `link_count`, and `current_issue` — enough for an agent
    to decide which docs to drill into. Pass any subset of
    `{"metadata", "parents", "attributes", "outline", "views", "filters"}`
    to add those fields, or `{"*"}` / `{"all"}` for the full fat shape.

    `current_issue` is the doc's tag-tracked issue (resolved by the caller
    via `git_ops.current_issue` or service equivalents). Surfaced as a
    top-level field rather than inside `metadata` because it doesn't live
    in the manifest.
    """
    out: dict = {
        "doc_id": doc.id,
        "folder": folder,
        "current_issue": current_issue,
        "object_count": len(doc.objects),
        "link_count": sum(len(v) for v in doc.links.values()),
    }
    if include is None:
        return out

    if include & SUMMARY_INCLUDE_ALL:
        wanted: frozenset[str] = SUMMARY_INCLUDE_FIELDS
    else:
        wanted = include & SUMMARY_INCLUDE_FIELDS

    if "metadata" in wanted:
        out["metadata"] = metadata_to_dict(doc.metadata)
    if "parents" in wanted:
        out["parents"] = list(doc.parents)
    if "attributes" in wanted:
        out["attributes"] = [attribute_to_dict(a) for a in doc.attributes]
    if "outline" in wanted:
        out["outline"] = [outline_node_to_dict(n) for n in doc.outline]
    if "views" in wanted:
        out["views"] = [view_to_dict(v) for v in doc.views]
    if "filters" in wanted:
        out["filters"] = [filter_to_dict(f) for f in doc.filters]
    return out


# Requirements: MELLON-CHECK-SRS-90, MELLON-CHECK-SRS-102, MELLON-STORE-SRS-41
def load_error_to_dict(err: DocLoadError, root: Path) -> dict:
    """A document that failed to load; `file` is relative to `root`."""
    return {
        "doc_id": err.doc_id,
        "file": err.file.relative_to(root).as_posix() if err.file else None,
        "line": err.line,
        "message": err.message,
    }


def search_hit_to_dict(hit: SearchHit) -> dict:
    return {
        "doc_id": hit.doc_id,
        "obj_id": hit.obj_id,
        "snippet": hit.snippet,
        "score": hit.score,
        "match_fields": list(hit.match_fields),
    }


def _position_to_dict(pos) -> dict | None:
    if pos is None:
        return None
    return {"parent": pos.parent_id, "after": pos.after_id, "in_outline": pos.in_outline}


def _state_to_dict(state) -> dict:
    """An added or deleted object's fields at the version where it exists."""
    out: dict = {"error": state.error} if state.error else {}
    if state.obj is not None:
        out.update(object_to_dict(state.obj))
    out["figure"] = state.figure is not None
    out["links"] = [link_to_dict(link) for link in state.links]
    out["position"] = _position_to_dict(state.position)
    return out


def object_change_to_dict(change, labels) -> dict:
    """One row of a `DocumentDiff`, with only the keys that apply."""
    out: dict = {
        "obj_id": change.obj_id,
        "changes": [str(kind) for kind in change.kinds],
        "text": change.text,
    }
    err_a, err_b = change.errors
    # MELLON-VER-SRS-27: the object or links file that can't be read, at its
    # version; for an added or deleted object too, whose links would
    # otherwise read as none.
    if err_a or err_b:
        out["unreadable"] = {"from": err_a, "to": err_b}
    # MELLON-VER-SRS-50: an added or deleted object whole, at the version
    # where it exists.
    if change.before is None or change.after is None:
        state = change.after if change.before is None else change.before
        out["object"] = _state_to_dict(state)
        return out
    delta = change.delta
    # MELLON-VER-SRS-59: each changed field with its value at From and To
    # (a figure only as whether it is there).
    if delta is not None:
        if delta.attrs:
            out["attrs"] = [
                {"name": a.name, "label": labels(a.name), "from": a.value_a, "to": a.value_b}
                for a in delta.attrs
            ]
        if delta.description is not None:
            out["description"] = {
                "from": delta.description.text_a,
                "to": delta.description.text_b,
            }
        links: dict = {}
        if delta.links.added:
            links["added"] = [_link_change(l) for l in delta.links.added]
        if delta.links.removed:
            links["removed"] = [_link_change(l) for l in delta.links.removed]
        if delta.links.ack_changed:
            links["reviewed"] = [
                {
                    "target_doc": l.target_doc,
                    "target_id": l.target_id,
                    "type": l.type,
                    "ack_from": l.ack_a,
                    "ack_to": l.ack_b,
                }
                for l in delta.links.ack_changed
            ]
        if links:
            out["links"] = links
        if delta.table is not None:
            out["table"] = {
                "from": table_to_dict(delta.table.table_a) if delta.table.table_a else None,
                "to": table_to_dict(delta.table.table_b) if delta.table.table_b else None,
            }
        if delta.figure is not None:
            out["figure"] = {
                "from": delta.figure.svg_a is not None,
                "to": delta.figure.svg_b is not None,
            }
    # MELLON-VER-SRS-52: a moved object's parent and position at both.
    if "Moved" in out["changes"]:
        out["moved"] = {
            "from": _position_to_dict(change.before.position),
            "to": _position_to_dict(change.after.position),
        }
    return out


def _link_change(link) -> dict:
    return {
        "target_doc": link.target_doc,
        "target_id": link.target_id,
        "type": link.type,
        "ack": link.ack,
    }


def _version_to_dict(
    ref: str, short: str, commit: str | None, present: bool, outline_error: str | None
) -> dict:
    out: dict = {"ref": ref, "short": short, "present": present}
    # MELLON-VER-SRS-87: the full hash of the commit the version resolved to
    # (`short` is its first 7 digits, or "working copy", which has none).
    if commit is not None:
        out["commit"] = commit
    if outline_error:
        out["outline_error"] = outline_error
    return out


def document_diff_to_dict(diff, *, max_changes: int | None = None) -> dict:
    """A `diff.DocumentDiff` as the MCP `compare_document` tool returns it.

    `figure` entries say whether each side has a figure; the SVG itself is
    left out. `max_changes` caps the `changes` list (`truncated` says so).
    """
    changes = list(diff.changes)
    shown = changes if max_changes is None else changes[:max_changes]
    return {
        "doc_id": diff.doc_id,
        "from": _version_to_dict(
            diff.ref_a, diff.short_a, diff.commit_a, diff.present_a, diff.outline_error_a
        ),
        "to": _version_to_dict(
            diff.ref_b, diff.short_b, diff.commit_b, diff.present_b, diff.outline_error_b
        ),
        "counts": {str(kind): n for kind, n in diff.counts().items()},
        "total_changes": len(changes),
        "changes": [object_change_to_dict(c, diff.label) for c in shown],
        "truncated": len(shown) < len(changes),
    }


def _rounded(percent: float | None) -> float | None:
    return None if percent is None else round(percent, 1)


def document_map_to_dict(dmap) -> dict[str, Any]:
    """`docmap.DocumentMap` as the `document_map` tool returns it."""
    return {
        "rows": dmap.rows,
        "documents": [
            {
                "doc_id": b.doc_id,
                "title": b.title,
                "folder": b.folder,
                "date": b.date,
                "row": b.row,
                "parents": list(b.parents),
                "object_counts": dict(b.object_counts),
                "suspect_count": b.suspect,
                "error": b.error,
                # MELLON-TRACE-SRS-238: the combined coverage by the child
                # documents, null without child documents.
                "covered": b.covered,
                "total": b.total,
                "coverage_percent": _rounded(b.coverage_percent),
            }
            for b in dmap.boxes
        ],
        "lines": [
            {
                "child": ln.child,
                "parent": ln.parent,
                "link_types": list(ln.link_types),
                "link_count": ln.link_count,
                "covered": ln.covered,
                "total": ln.total,
                "coverage_percent": _rounded(ln.coverage_percent),
                "suspect_count": ln.suspect,
            }
            for ln in dmap.lines
        ],
    }
