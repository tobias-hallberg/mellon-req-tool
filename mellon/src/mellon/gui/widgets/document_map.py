"""The document map pane of the Project Explorer.

`DocumentMapPane` shows a `docmap.DocumentMap` as boxes and lines on a
`QGraphicsView`, placed by `docmap.layout`: a Fit and a Coverage control
above it and a details area for the selected document below it. It only
displays; the Project Explorer builds the map, keeps the selection in step
with its documents list and opens documents (`document_selected`,
`document_activated`, `create_requested`).
"""

from __future__ import annotations

import html
import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QStyleOptionGraphicsItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...docmap import (
    DocumentMap,
    Geometry,
    MapBox,
    MapLayout,
    MapLine,
    PlacedLine,
    layout,
)
from .. import plain
from ..theme import ThemeManager

MIN_FIT_SCALE = 0.7


def coverage_level(percent: float) -> str:
    """The theme token for a coverage figure: ok from 90 %, warn from 50 %,
    err below."""
    if percent >= 90:
        return "ok"
    if percent >= 50:
        return "warn"
    return "err"


def _combined_text(box: MapBox) -> str:
    return f"{box.coverage_percent:.0f} % covered"


def _counts_text(box: MapBox) -> str:
    return " · ".join(f"{kind} {n}" for kind, n in box.object_counts) or "No objects"


# --- items --------------------------------------------------------------------

_PAD = 10.0  # between a box's border and its text


def _box_fonts(base: QFont) -> tuple[QFont, QFont]:
    """The fonts of a box's ID and of its small text, for the map's font."""
    bold = QFont(base)
    bold.setBold(True)
    small = QFont(base)
    small.setPointSizeF(max(base.pointSizeF() - 1, 7))
    return bold, small


def _counts_top(base: QFont) -> float:
    """Where a box's object counts start: below its ID and its title."""
    bold, _small = _box_fonts(base)
    return _PAD + QFontMetricsF(bold).height() + 2 + QFontMetricsF(base).height() + 3


# Requirements: MELLON-TRACE-SRS-204, MELLON-TRACE-SRS-240
def _box_height(dmap: DocumentMap, base: QFont) -> float:
    """The height that shows every box's counts whole, above its coverage."""
    standard = Geometry()
    fm = QFontMetricsF(_box_fonts(base)[1])
    room = QRectF(0, 0, standard.box_width - 2 * _PAD, 10_000)
    height = standard.box_height
    for box in dmap.boxes:
        if box.failed:
            continue
        counts = fm.boundingRect(room, int(Qt.TextFlag.TextWordWrap), _counts_text(box))
        below = 4 if box.coverage_percent is None else fm.height() + 1 + _PAD
        height = max(height, _counts_top(base) + counts.height() + below)
    return math.ceil(height)


class BoxItem(QGraphicsObject):
    """One document's box."""

    def __init__(self, view: MapView, box: MapBox, rect: QRectF) -> None:
        super().__init__()
        self._view = view
        self.box = box
        self._rect = QRectF(0, 0, rect.width(), rect.height())
        self.setPos(rect.topLeft())
        self.setAcceptHoverEvents(True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsFocusable, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(2)
        if box.failed:
            self.setToolTip(f"{box.doc_id} failed to load:\n{box.error}")
        else:
            where = f"In {box.folder}/" if box.folder else "At the repository root"
            tip = f"{box.doc_id} — {box.title}\n{where}" if box.title else f"{box.doc_id}\n{where}"
            if box.coverage_percent is not None:
                tip += (
                    f"\n{box.covered} of {box.total} objects (headings left out) "
                    "have a link from a child document"
                )
            if box.suspect:
                tip += f"\n{box.suspect} suspect outgoing link(s)"
            self.setToolTip(tip + "\nDouble-click to open")

    def boundingRect(self) -> QRectF:
        return self._rect.adjusted(-2, -2, 2, 2)

    def paint(self, p: QPainter, _opt: QStyleOptionGraphicsItem, _w=None) -> None:
        t = self._view.tokens
        box = self.box
        selected = self._view.selected == box.doc_id
        is_open = box.doc_id in self._view.open_ids
        # MELLON-TRACE-SRS-230, -239: a traced document stands out by its
        # border; the other boxes keep their look.
        traced = box.doc_id in self._view.highlight_docs
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if selected or (traced and not box.failed):
            border = QColor(t["accent"])
        else:
            border = QColor(t["err"] if box.failed else t["border_2"])
        pen = QPen(border, 2 if selected or traced or self.hasFocus() else 1)
        if box.failed:
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(QColor(t["accent_bg"] if selected else t["bg_2"]))
        p.drawRoundedRect(self._rect.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        if self.hasFocus():
            p.setPen(QPen(QColor(t["accent"]), 1, Qt.PenStyle.DotLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(self._rect.adjusted(-3, -3, 3, 3), 8, 8)

        pad = _PAD
        w = self._rect.width() - 2 * pad
        base = QFont(self._view.font())
        bold, small = _box_fonts(base)

        # Top line: id, then OPEN tag and suspect badge on the right.
        right = self._rect.width() - pad
        tags: list[tuple[str, str]] = []
        if box.suspect:
            tags.append((f"⚠ {box.suspect}", "suspect_mark"))
        if is_open:
            tags.append(("OPEN", "accent"))
        fm_small = QFontMetricsF(small)
        p.setFont(small)
        for text, token in tags:
            tw = fm_small.horizontalAdvance(text) + 8
            r = QRectF(right - tw, pad - 1, tw, fm_small.height() + 2)
            p.setPen(Qt.PenStyle.NoPen)
            c = QColor(t[token])
            c.setAlpha(40)
            p.setBrush(c)
            p.drawRoundedRect(r, 3, 3)
            p.setPen(QColor(t[token]))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
            right -= tw + 4
        p.setFont(bold)
        p.setPen(QColor(t["fg_0"]))
        fm_bold = QFontMetricsF(bold)
        id_w = right - pad - 4
        p.drawText(
            QRectF(pad, pad - 1, id_w, fm_bold.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            fm_bold.elidedText(box.doc_id, Qt.TextElideMode.ElideRight, id_w),
        )
        y = pad + fm_bold.height() + 2

        fm = QFontMetricsF(base)
        p.setFont(base)
        if box.failed:
            p.setPen(QColor(t["err"]))
            p.drawText(QRectF(pad, y, w, fm.height()), Qt.AlignmentFlag.AlignLeft, "Failed to load")
            return
        p.setPen(QColor(t["fg_1"]))
        p.drawText(
            QRectF(pad, y, w, fm.height()),
            Qt.AlignmentFlag.AlignLeft,
            fm.elidedText(box.title or "(no title)", Qt.TextElideMode.ElideRight, w),
        )
        y = _counts_top(base)
        p.setFont(small)
        # MELLON-TRACE-SRS-240, -222: the combined coverage by the child
        # documents, in the bottom right corner.
        pct = box.coverage_percent
        bottom = self._rect.height() - 4
        if self._view.show_coverage and pct is not None:
            text = _combined_text(box)
            tw = fm_small.horizontalAdvance(text) + 8
            r = QRectF(self._rect.width() - pad - tw,
                       self._rect.height() - pad - fm_small.height() - 1,
                       tw, fm_small.height() + 2)
            token = coverage_level(pct)
            c = QColor(t[token])
            c.setAlpha(40)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(r, 3, 3)
            p.setPen(QColor(t[token]))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
            # On the last line, below the counts' first one.
            bottom = r.top()
        p.setPen(QColor(t["fg_2"]))
        p.drawText(
            QRectF(pad, y, w, bottom - y),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
            _counts_text(box),
        )

    # --- interaction ----------------------------------------------------------

    def hoverEnterEvent(self, event) -> None:
        self._view.set_hovered(self.box.doc_id)
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._view.set_hovered(None)
        super().hoverLeaveEvent(event)

    def focusInEvent(self, event) -> None:
        self._view.set_focused(self.box.doc_id)
        self._view.ensureVisible(self, 16, 16)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self._view.set_focused(None)
        super().focusOutEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._view.box_clicked.emit(self.box.doc_id)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._view.box_activated.emit(self.box.doc_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._view.box_activated.emit(self.box.doc_id)
        elif key == Qt.Key.Key_Space:
            self._view.box_clicked.emit(self.box.doc_id)
        else:
            super().keyPressEvent(event)


class LineItem(QGraphicsItem):
    """A line from a child up to a parent, with an arrowhead at the parent."""

    def __init__(self, view: MapView, line: MapLine, placed: PlacedLine) -> None:
        super().__init__()
        self._view = view
        self.line = line
        self.path = _route(placed)
        end = QPointF(*placed.points[-1])
        before = QPointF(*placed.points[-2])
        self._arrow = _arrowhead(end, before)
        self._bounds = self.path.boundingRect().united(self._arrow.boundingRect()).adjusted(-3, -3, 3, 3)
        self.setZValue(1)

    @property
    def suspect(self) -> bool:
        return bool(self.line.suspect)

    def boundingRect(self) -> QRectF:
        return self._bounds

    def shape(self) -> QPainterPath:
        return QPainterPath()  # never takes the mouse from the boxes

    def paint(self, p: QPainter, _opt: QStyleOptionGraphicsItem, _w=None) -> None:
        t = self._view.tokens
        highlighted = (self.line.child, self.line.parent) in self._view.highlight_lines
        if self.suspect:
            colour = QColor(t["suspect_mark"])
        elif highlighted:
            colour = QColor(t["accent"])
        else:
            colour = QColor(t["fg_3"])
        pen = QPen(colour, 2.2 if highlighted else 1.4)
        if self.suspect:
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self.path)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour)
        p.drawPolygon(self._arrow)


class LabelItem(QGraphicsObject):
    """A line's label: link types and coverage, and the suspect count."""

    def __init__(self, view: MapView, line: MapLine, at: tuple[float, float]) -> None:
        super().__init__()
        self._view = view
        self.line = line
        self.anchor = QPointF(*at)
        self.setZValue(3)
        self._parts: list[tuple[str, str, bool]] = []
        self._rect = QRectF()
        tip = []
        if line.covered is None:
            tip.append(f"{line.parent} failed to load: coverage unknown")
        elif line.link_count:
            tip.append(
                f"{line.covered} of {line.total} {line.parent} objects (headings "
                f"left out) have a link from {line.child}"
            )
            parent = view.dmap.box(line.parent) if view.dmap is not None else None
            if view.dmap is not None and view.dmap.shares_parent(line) and parent is not None \
                    and parent.coverage_percent is not None:
                tip.append(
                    f"{parent.covered} of {parent.total} with {line.parent}'s "
                    f"other child documents ({parent.coverage_percent:.0f} %)"
                )
        else:
            tip.append(f"No links from {line.child} to {line.parent} yet")
        tip.append(f"{line.link_count} link(s)")
        if line.suspect:
            tip.append(f"{line.suspect} suspect")
        self.setToolTip(" · ".join(tip))
        self.refresh()

    def coverage_text(self) -> str:
        return "".join(text for text, _t, _b in self._parts)

    def refresh(self) -> None:
        """Rebuild the text for the current Coverage setting; hide when
        there is nothing to show."""
        line = self.line
        parts: list[tuple[str, str, bool]] = []
        if self._view.show_coverage:
            if not line.link_count:
                parts.append(("No links", "fg_2", False))
            else:
                parts.append((", ".join(line.link_types) + "  ", "fg_1", False))
                pct = line.coverage_percent
                if pct is None:
                    parts.append(("? %", "fg_2", True))
                else:
                    parts.append((f"{pct:.0f} %", self._view.line_level(line), True))
        if line.suspect:
            if parts:
                parts.append(("  ·  ", "fg_3", False))
            parts.append((f"{line.suspect} suspect", "suspect_mark", True))
        self.prepareGeometryChange()
        self._parts = parts
        fm = QFontMetricsF(self._font(True))
        width = sum(fm.horizontalAdvance(text) for text, _t, _b in parts) + 12
        self._rect = QRectF(-width / 2, -fm.height() / 2 - 3, width, fm.height() + 6)
        self.setVisible(bool(parts))
        self.setPos(self.anchor)

    def _font(self, bold: bool) -> QFont:
        f = QFont(self._view.font())
        f.setPointSizeF(max(f.pointSizeF() - 1, 7))
        f.setBold(bold)
        return f

    def boundingRect(self) -> QRectF:
        return self._rect

    def paint(self, p: QPainter, _opt: QStyleOptionGraphicsItem, _w=None) -> None:
        t = self._view.tokens
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        border = t["suspect_mark"] if self.line.suspect else t["border_2"]
        p.setPen(QPen(QColor(border), 1))
        p.setBrush(QColor(t["bg_1"]))
        p.drawRoundedRect(self._rect.adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        x = self._rect.left() + 6
        for text, token, bold in self._parts:
            font = self._font(bold)
            p.setFont(font)
            p.setPen(QColor(t[token]))
            w = QFontMetricsF(font).horizontalAdvance(text)
            p.drawText(QRectF(x, self._rect.top(), w + 1, self._rect.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
            x += w


def _route(placed: PlacedLine) -> QPainterPath:
    pts = [QPointF(*xy) for xy in placed.points]
    path = QPainterPath(pts[0])
    if len(pts) == 2 and pts[0].y() <= pts[1].y():  # a parent cycle
        path.lineTo(pts[1])
        return path
    for i in range(0, len(pts) - 1, 2):
        a, b = pts[i], pts[i + 1]
        mid = (a.y() + b.y()) / 2
        if i:
            path.lineTo(a)
        path.cubicTo(QPointF(a.x(), mid), QPointF(b.x(), mid), b)
    return path


def _arrowhead(tip: QPointF, before: QPointF) -> QPolygonF:
    # Lines arrive at a parent's bottom edge going up.
    size = 7.0
    up = -1.0 if before.y() >= tip.y() else 1.0
    return QPolygonF([
        tip,
        QPointF(tip.x() - size / 2, tip.y() - up * size),
        QPointF(tip.x() + size / 2, tip.y() - up * size),
    ])


# --- view ---------------------------------------------------------------------


class MapView(QGraphicsView):
    box_clicked = Signal(str)
    box_activated = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.tokens = ThemeManager.instance().current_tokens()
        self.dmap: DocumentMap | None = None
        self.placed: MapLayout | None = None
        self.selected: str | None = None
        self.open_ids: frozenset[str] = frozenset()
        self.show_coverage = True
        self.fit = True
        self.highlight_docs: frozenset[str] = frozenset()
        self.highlight_lines: frozenset[tuple[str, str]] = frozenset()
        self._hovered: str | None = None
        self._focused: str | None = None
        self.boxes: dict[str, BoxItem] = {}
        self.lines: dict[tuple[str, str], LineItem] = {}
        self.labels: dict[tuple[str, str], LabelItem] = {}

    # --- content --------------------------------------------------------------

    def set_map(self, dmap: DocumentMap) -> None:
        focused = self._focused
        self.dmap = dmap
        self.placed = layout(dmap, Geometry(box_height=_box_height(dmap, self.font())))
        scene = self.scene()
        self.boxes, self.lines, self.labels = {}, {}, {}
        self._hovered = self._focused = None
        scene.clear()
        lay = self.placed
        scene.setSceneRect(QRectF(0, 0, lay.width, lay.height))
        self.setBackgroundBrush(QBrush(QColor(self.tokens["bg_1"])))

        names = ["Top level"] + [f"Level {r}" for r in range(1, len(lay.row_tops))]
        for name, top in zip(names, lay.row_tops):
            label = QGraphicsSimpleTextItem(name.upper())
            font = QFont(self.font())
            font.setPointSizeF(max(font.pointSizeF() - 2, 7))
            font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 108)
            label.setFont(font)
            label.setBrush(QColor(self.tokens["fg_3"]))
            label.setPos(8, top - QFontMetricsF(font).height() - 6)
            scene.addItem(label)

        by_id = {b.doc_id: b for b in dmap.boxes}
        # Added in reading order, which is also the Tab order.
        for doc_id, pb in sorted(lay.boxes.items(), key=lambda kv: (kv[1].y, kv[1].x)):
            item = BoxItem(self, by_id[doc_id], QRectF(pb.x, pb.y, pb.width, pb.height))
            scene.addItem(item)
            self.boxes[doc_id] = item
        for pl in lay.lines:
            ln = dmap.line(pl.child, pl.parent)
            if ln is None:
                continue
            key = (pl.child, pl.parent)
            self.lines[key] = LineItem(self, ln, pl)
            scene.addItem(self.lines[key])
            self.labels[key] = LabelItem(self, ln, pl.label_at)
            scene.addItem(self.labels[key])
        self._spread_labels()
        if self.selected not in self.boxes:
            self.selected = None
        if focused in self.boxes and self.hasFocus():
            self.boxes[focused].setFocus()
        self._update_highlight()
        self.apply_fit()

    def clear_map(self) -> None:
        self.dmap = self.placed = None
        self.boxes, self.lines, self.labels = {}, {}, {}
        self.scene().clear()

    def _spread_labels(self) -> None:
        """Move labels that would overlap up or down, left to right."""
        placed: list[QRectF] = []
        for item in sorted(self.labels.values(), key=lambda i: (i.anchor.x(), i.anchor.y())):
            if not item.isVisible():
                continue
            item.setPos(item.anchor)
            rect = item.mapRectToScene(item.boundingRect())
            for attempt in range(8):
                hit = next((r for r in placed if r.adjusted(-4, -3, 4, 3).intersects(rect)), None)
                if hit is None:
                    break
                dy = (hit.top() - rect.bottom() - 4) if attempt % 2 == 0 else (hit.bottom() - rect.top() + 4)
                item.moveBy(0, dy)
                rect = item.mapRectToScene(item.boundingRect())
            placed.append(rect)

    def line_level(self, line: MapLine) -> str:
        """The theme token for a line's coverage figure.

        MELLON-TRACE-SRS-241: the line from a parent's only child is judged
        like the parent's combined coverage, which it equals.
        MELLON-TRACE-SRS-242: with two or more child documents the figure is
        one child's share, shown in the text colour.
        """
        if self.dmap is not None and self.dmap.shares_parent(line):
            return "fg_0"
        pct = line.coverage_percent
        return "fg_2" if pct is None else coverage_level(pct)

    def set_show_coverage(self, on: bool) -> None:
        self.show_coverage = on
        for item in self.labels.values():
            item.refresh()
        for box in self.boxes.values():
            box.update()
        self._spread_labels()

    def set_open_ids(self, ids) -> None:
        self.open_ids = frozenset(ids)
        for item in self.boxes.values():
            item.update()

    def set_selected(self, doc_id: str | None) -> None:
        self.selected = doc_id if doc_id in self.boxes else None
        for item in self.boxes.values():
            item.update()
        if self.selected is not None:
            self.ensureVisible(self.boxes[self.selected], 16, 16)

    def set_tokens(self, tokens: dict) -> None:
        self.tokens = tokens
        if self.dmap is not None:
            self.set_map(self.dmap)

    # --- tracing --------------------------------------------------------------

    def set_hovered(self, doc_id: str | None) -> None:
        self._hovered = doc_id
        self._update_highlight()

    def set_focused(self, doc_id: str | None) -> None:
        self._focused = doc_id
        self._update_highlight()

    @property
    def traced(self) -> str | None:
        """The document whose traces are highlighted: hovered, else focused."""
        return self._hovered or self._focused

    def _update_highlight(self) -> None:
        doc_id = self.traced
        if doc_id is None or self.dmap is None:
            self.highlight_docs = frozenset()
            self.highlight_lines = frozenset()
        else:
            self.highlight_docs = self.dmap.lineage(doc_id)
            self.highlight_lines = self.dmap.lineage_lines(doc_id)
        # MELLON-TRACE-SRS-239: nothing is faded; the traced boxes and lines
        # are drawn with the accent, the rest as they are.
        for item in self.boxes.values():
            item.update()
        for key, item in self.lines.items():
            item.setZValue(1.5 if key in self.highlight_lines else 1)
            item.update()

    # --- scale ----------------------------------------------------------------

    def set_fit(self, on: bool) -> None:
        self.fit = on
        self.apply_fit()

    def scale_factor(self) -> float:
        return self.transform().m11()

    def apply_fit(self) -> None:
        scale = 1.0
        if self.fit and self.placed is not None:
            area = self.viewport().size()
            sx = area.width() / max(self.placed.width, 1)
            sy = area.height() / max(self.placed.height, 1)
            scale = max(MIN_FIT_SCALE, min(1.0, sx, sy))
        self.resetTransform()
        self.scale(scale, scale)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.apply_fit()


# --- pane ---------------------------------------------------------------------


class OpeningPage(QWidget):
    """Shown in place of the map while a repository opens: its name, a
    progress bar, the documents read of those found, and Cancel."""

    # Requirements: MELLON-GUI-SRS-241, MELLON-GUI-SRS-242
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.title_label = plain.label()  # a folder name is anyone's text
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedSize(320, 6)
        self.bar.setAccessibleName("Documents read")
        self.count_label = QLabel()
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setToolTip("Stop opening the repository")
        self.cancel_button.setMinimumWidth(88)

        centre = Qt.AlignmentFlag.AlignHCenter
        layout_ = QVBoxLayout(self)
        layout_.setSpacing(0)
        layout_.addStretch(1)
        layout_.addWidget(self.title_label, 0, centre)
        layout_.addSpacing(14)
        layout_.addWidget(self.bar, 0, centre)
        layout_.addSpacing(8)
        layout_.addWidget(self.count_label, 0, centre)
        layout_.addSpacing(18)
        layout_.addWidget(self.cancel_button, 0, centre)
        layout_.addStretch(2)

    def start(self, name: str) -> None:
        self.title_label.setText(f"Opening {name}…")
        self.count_label.setText("Finding documents…")
        self.bar.setRange(0, 0)  # busy until the documents are found

    def set_progress(self, done: int, found: int) -> None:
        self.bar.setRange(0, max(found, 1))
        self.bar.setValue(done)
        self.count_label.setText(f"{done} of {found} documents read")

    def set_tokens(self, tokens: dict) -> None:
        self.title_label.setStyleSheet(
            f"color: {tokens['fg_0']}; font-size: 12pt; font-weight: 600;"
        )
        self.count_label.setStyleSheet(f"color: {tokens['fg_2']};")
        self.bar.setStyleSheet(
            f"QProgressBar {{ background: {tokens['bg_3']}; border: 0; border-radius: 3px; }}"
            f"QProgressBar::chunk {{ background: {tokens['accent']}; border-radius: 3px; }}"
        )


class DocumentMapPane(QWidget):
    """The map with its Fit and Coverage controls and the details area."""

    document_selected = Signal(str)
    document_activated = Signal(str)
    create_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        header = QWidget()
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 6, 0)
        header_layout.setSpacing(4)
        title = QLabel("DOCUMENT MAP")
        title.setObjectName("PaneHeader")
        header_layout.addWidget(title, 1)
        self.status_label = QLabel()
        self.status_label.setStyleSheet("color: palette(mid); padding: 0 6px;")
        # "Checking suspect links…" shows for as long as the scan runs; it is
        # cut short in a narrow window rather than widening the window.
        self.status_label.setMinimumWidth(20)
        title.setMinimumWidth(20)
        header_layout.addWidget(self.status_label)
        self.fit_button = self._toggle(
            "Fit", "Scale the map down to fit (not below 70 %); off: full size"
        )
        self.coverage_button = self._toggle(
            "Coverage", "Show link types and coverage on the lines"
        )
        header_layout.addWidget(self.fit_button)
        header_layout.addWidget(self.coverage_button)

        self.view = MapView()
        self.view.box_clicked.connect(self._on_box_clicked)
        self.view.box_activated.connect(self.document_activated.emit)
        self.fit_button.toggled.connect(self.view.set_fit)
        self.coverage_button.toggled.connect(self.view.set_show_coverage)

        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.addStretch(1)
        self.empty_label = QLabel()
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        empty_layout.addWidget(self.empty_label)
        self.create_button = QPushButton("New Document…")
        self.create_button.clicked.connect(self.create_requested.emit)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.create_button)
        row.addStretch(1)
        empty_layout.addLayout(row)
        empty_layout.addStretch(2)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.empty)
        # While a repository opens, its page covers the map or the empty page
        # (`_content`), which comes back if the open is cancelled.
        self.opening = OpeningPage()
        self.opening.cancel_button.clicked.connect(self.cancel_requested.emit)
        self.stack.addWidget(self.opening)
        self._content: QWidget = self.empty
        self._is_opening = False

        self.details = QFrame()
        self.details.setObjectName("MapDetails")
        details_layout = QHBoxLayout(self.details)
        details_layout.setContentsMargins(12, 8, 12, 8)
        self.details_label = QLabel()
        self.details_label.setTextFormat(Qt.TextFormat.RichText)
        self.details_label.setWordWrap(True)
        # A long word or a table row in the details would otherwise set the
        # explorer's minimum width, so a narrow window could not be restored.
        self.details_label.setMinimumWidth(200)
        self.details_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.details_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        details_layout.addWidget(self.details_label, 1)
        self.open_button = QPushButton("Open")
        self.open_button.setToolTip("Open the document in a Document Editor window")
        self.open_button.clicked.connect(self._open_selected)
        details_layout.addWidget(self.open_button, 0, Qt.AlignmentFlag.AlignTop)

        layout_ = QVBoxLayout(self)
        layout_.setContentsMargins(0, 0, 0, 0)
        layout_.setSpacing(0)
        layout_.addWidget(header)
        layout_.addWidget(self.stack, 1)
        layout_.addWidget(self.details)

        ThemeManager.instance().theme_changed.connect(self._apply_tokens)
        self._apply_tokens(ThemeManager.instance().current_tokens())
        self.clear()

    def _toggle(self, text: str, tip: str) -> QToolButton:
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.setCheckable(True)
        b.setChecked(True)
        b.setAutoRaise(True)
        return b

    # --- content --------------------------------------------------------------

    @property
    def dmap(self) -> DocumentMap | None:
        return self.view.dmap

    def clear(self) -> None:
        """No repository open."""
        self.view.clear_map()
        self.empty_label.setText("Open a repository to see its document map.")
        self.create_button.setVisible(False)
        self._show_content(self.empty)
        self.set_scanning(False)

    def _show_content(self, page: QWidget) -> None:
        """Show the map or the empty page, or keep it for when the open that
        covers it ends."""
        self._content = page
        self._update_page()

    def _update_page(self) -> None:
        self.stack.setCurrentWidget(self.opening if self._is_opening else self._content)
        self.details.setVisible(not self._is_opening and self._content is self.view)

    # Requirements: MELLON-GUI-SRS-241, MELLON-GUI-SRS-242
    def start_opening(self, name: str) -> None:
        """Cover the map with the progress of opening repository `name`."""
        self.opening.start(name)
        self._is_opening = True
        self._update_page()

    # Requirements: MELLON-GUI-SRS-243
    def end_opening(self) -> None:
        """Show what the opening page covered."""
        self._is_opening = False
        self._update_page()

    def set_map(self, dmap: DocumentMap) -> None:
        if not dmap.boxes:
            self.view.clear_map()
            self.empty_label.setText("This repository has no documents yet.")
            self.create_button.setVisible(True)
            self._show_content(self.empty)
            return
        self._show_content(self.view)
        self.view.set_map(dmap)
        self._show_details()

    def set_open_documents(self, ids) -> None:
        self.view.set_open_ids(ids)
        self._show_details()

    def select(self, doc_id: str | None) -> None:
        """Select a box (from the documents list); no signal."""
        if doc_id == self.view.selected:
            return
        self.view.set_selected(doc_id)
        self._show_details()

    def selected(self) -> str | None:
        return self.view.selected

    # Requirements: MELLON-TRACE-SRS-228, MELLON-TRACE-SRS-245
    def set_scanning(self, on: bool, done: int = 0, total: int = 0) -> None:
        """Say that link states are being worked out: for `done` of `total`
        documents so far, when `total` is given."""
        if not on:
            text = ""
        elif total:
            text = f"Checking suspect links… {done} of {total}"
        else:
            text = "Checking suspect links…"
        self.status_label.setText(text)

    def _on_box_clicked(self, doc_id: str) -> None:
        self.view.set_selected(doc_id)
        self._show_details()
        self.document_selected.emit(doc_id)

    def _open_selected(self) -> None:
        if self.view.selected is not None:
            self.document_activated.emit(self.view.selected)

    # --- details --------------------------------------------------------------

    def details_text(self) -> str:
        return self.details_label.text()

    def _show_details(self) -> None:
        dmap, doc_id = self.view.dmap, self.view.selected
        box = dmap.box(doc_id) if dmap is not None and doc_id else None
        t = self.view.tokens
        self.open_button.setEnabled(box is not None)
        if box is None:
            self.details_label.setText(
                f"<span style='color:{t['fg_2']}'>Select a document to see how it traces.</span>"
            )
            self.open_button.setText("Open")
            return
        self.open_button.setText(
            "Show Editor" if box.doc_id in self.view.open_ids else "Open"
        )
        esc = html.escape
        muted = f"color:{t['fg_2']}"
        head = f"<b>{esc(box.doc_id)}</b>"
        if box.failed:
            self.details_label.setText(
                f"{head} <span style='color:{t['err']}'>failed to load</span><br>"
                f"<span style='{muted}'>{esc(box.error or '')}</span>"
            )
            return
        where = f"In {esc(box.folder)}/" if box.folder else "At the repository root"
        dated = f" · dated {esc(box.date)}" if box.date else ""
        parts = [(
            f"{head} — {esc(box.title or '(no title)')}<br>"
            f"<span style='{muted}'>{where}{dated}</span><br>"
            f"<span style='{muted}'>Objects:</span> {esc(_counts_text(box))}"
        )]
        pct = box.coverage_percent
        if pct is not None:
            # MELLON-TRACE-SRS-243: the combined coverage by the child documents.
            parts.append(
                f"<br><span style='{muted}'>Covered by its child documents:</span> "
                f"<b style='color:{t[coverage_level(pct)]}'>{pct:.0f} %</b> "
                f"({box.covered}/{box.total})"
            )
        rows = []
        for label, lines, other in (
            ("Traces up to", dmap.parent_lines(box.doc_id), lambda ln: ln.parent),
            ("Traced from", dmap.child_lines(box.doc_id), lambda ln: ln.child),
        ):
            if not lines:
                rows.append(
                    f"<tr><td style='{muted}; padding-right:10px'>{label}</td>"
                    f"<td style='{muted}'>{'Top-level document' if label == 'Traces up to' else 'No child documents'}</td></tr>"
                )
                continue
            for i, ln in enumerate(lines):
                rows.append(
                    f"<tr><td style='{muted}; padding-right:10px'>{label if i == 0 else ''}</td>"
                    f"<td style='padding-right:10px'><b>{esc(other(ln))}</b></td>"
                    f"{self._figures(ln)}</tr>"
                )
        parts.append("<table cellspacing='0' style='margin-top:6px'>" + "".join(rows) + "</table>")
        self.details_label.setText("".join(parts))

    def _figures(self, ln: MapLine) -> str:
        t = self.view.tokens
        cell = "<td style='padding-right:10px'>{}</td>"
        pct = ln.coverage_percent
        if pct is None:
            cov = cell.format(f"<span style='color:{t['fg_2']}'>coverage unknown</span>") + cell.format("")
        else:
            cov = cell.format(
                f"<b style='color:{t[self.view.line_level(ln)]}'>{pct:.0f} %</b>"
            ) + cell.format(f"{ln.covered}/{ln.total}")
        if ln.suspect is None:
            sus = f"<span style='color:{t['fg_2']}'>checking…</span>"
        elif ln.suspect:
            sus = f"<b style='color:{t['suspect_mark']}'>{ln.suspect} suspect</b>"
        else:
            sus = f"<span style='color:{t['fg_2']}'>0 suspect</span>"
        return cov + cell.format(sus)

    def _apply_tokens(self, tokens: dict) -> None:
        self.details.setStyleSheet(
            f"QFrame#MapDetails {{ background: {tokens['bg_2']}; "
            f"border-top: 1px solid {tokens['border_1']}; }}"
        )
        self.view.set_tokens(tokens)
        self.opening.set_tokens(tokens)
        self._show_details()
