"""Workflow Canvas (Phases 1–2): grid, pan, zoom, Fit, autosave, and synced file nodes.

Mapping only — never executes, automates, moves, renames, or modifies real files.
Built purely on PySide6 QGraphicsView / QGraphicsScene (LGPL-3.0, zero extra dependencies).
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDrag,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QFrame,
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.services.filesystem import open_in_coreldraw, open_in_default_app
from app.services.thumbnails import ThumbnailService
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import resolve_theme, theme_colors
from app.ui.visuals import pill_stylesheet, status_shape_pixmap, status_tooltip
from app.ui.workspace_pane import LABELIT_PATHS_MIME, extract_drop_paths

MIN_ZOOM = 0.15
MAX_ZOOM = 4.0
SCENE_RECT = QRectF(-4000.0, -3000.0, 8000.0, 6000.0)
NODE_W = 216.0
NODE_H = 74.0


def _current_palette_colors() -> tuple[str, dict[str, str]]:
    app = QApplication.instance()
    mode = "dark_modern"
    if isinstance(app, QApplication):
        bg = app.palette().window().color()
        mode = "light" if bg.lightness() > 140 else "dark_modern"
    eff = resolve_theme(mode)
    return eff, theme_colors(eff)


def _status_accent_hex(status: str, missing: bool) -> str:
    if missing:
        return "#F14C4C"
    st = (status or "unlabeled").lower()
    if st == "done":
        return "#73C991"
    if st == "in_progress":
        return "#CCA700"
    return "#3C3C3C"


def _can_accept_mime(mime: QMimeData | None) -> bool:
    return bool(mime is not None and (mime.hasFormat(LABELIT_PATHS_MIME) or mime.hasUrls()))


class _FileNodeItem(QGraphicsObject):
    """n8n-inspired rounded file node showing thumbnail, name, status dot, and port stubs."""

    position_changed = Signal(str, float, float)  # (node_id, x, y)
    context_menu_requested = Signal(str, object)  # (node_id, global_pos)

    def __init__(
        self,
        node_data: dict[str, Any],
        *,
        theme_eff: str = "dark",
        colors: dict[str, str] | None = None,
        parent: QGraphicsItem | None = None,
    ):
        super().__init__(parent)
        self.node_id = str(node_data["id"])
        self.ref_id = str(node_data.get("ref_id") or "")
        self._file_path: str = ""
        self._title: str = str(node_data.get("title") or "File")
        self._ext_label: str = ""
        self._status: str = "unlabeled"
        self._missing: bool = False
        self._pixmap: QPixmap | None = None
        self._theme_eff = theme_eff
        self._colors = colors or theme_colors("dark")
        self._suppress_pos_signal = True

        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self._hovered = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setZValue(1.0)
        self.setPos(float(node_data.get("x", 0.0) or 0.0), float(node_data.get("y", 0.0) or 0.0))
        self.update_from_record(node_data.get("file_record"), fallback_title=self._title)
        self._suppress_pos_signal = False

    def file_path(self) -> str:
        return self._file_path

    def title(self) -> str:
        return self._title

    def status(self) -> str:
        return self._status

    def is_missing(self) -> bool:
        return self._missing

    def apply_theme(self, theme_eff: str, colors: dict[str, str]) -> None:
        self._theme_eff = theme_eff
        self._colors = colors
        self.update()

    def update_from_record(
        self, rec: dict[str, Any] | None, *, fallback_title: str = ""
    ) -> None:
        if rec is None:
            self._missing = True
            self._title = fallback_title or self._title or "Missing file"
            self._ext_label = "FILE"
            self._status = "unlabeled"
            self._file_path = ""
            self.setToolTip(f"{self._title}\nMissing from database")
            self.update()
            return

        resolved = str(rec.get("resolved_path") or "")
        self._file_path = resolved
        self._title = str(rec.get("name") or fallback_title or Path(resolved).name or "File")
        ext = (Path(self._title).suffix or str(rec.get("ext") or "")).lstrip(".").upper()
        self._ext_label = ext[:5] if ext else "FILE"
        self._status = str(rec.get("status") or "unlabeled")
        exists = bool(resolved) and os.path.isfile(resolved)
        self._missing = not exists
        st_txt = "Missing file" if self._missing else status_tooltip(self._status)
        self.setToolTip(f"{self._title}\n{self._ext_label} · {st_txt}\n{resolved}" if resolved else self._title)
        self.update()

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-8.0, -4.0, NODE_W + 16.0, NODE_H + 8.0)

    def shape(self) -> QPainterPath:  # noqa: N802
        p = QPainterPath()
        p.addRoundedRect(QRectF(0.0, 0.0, NODE_W, NODE_H), 8.0, 8.0)
        return p

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: N802
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        card_rect = QRectF(0.0, 0.0, NODE_W, NODE_H)
        selected = self.isSelected()
        is_dark = self._theme_eff == "dark"

        bg = QColor("#252526" if is_dark else "#FFFFFF")
        tile_bg = QColor("#181818" if is_dark else "#EEF2F6")
        if selected:
            border_col = QColor(self._colors["primary"])
            border_w = 2.0
        elif self._hovered:
            border_col = QColor("#4FC1FF" if is_dark else "#0078D4")
            border_w = 1.4
        elif self._missing:
            border_col = QColor("#F14C4C")
            border_w = 1.2
        else:
            border_col = QColor("#3C3C3C" if is_dark else "#CBD5E1")
            border_w = 1.0

        # Subtle drop shadow
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 68 if is_dark else 26))
        painter.drawRoundedRect(card_rect.translated(0.0, 2.0), 8.0, 8.0)

        # Card body
        painter.setBrush(bg)
        painter.setPen(QPen(border_col, border_w))
        painter.drawRoundedRect(card_rect, 8.0, 8.0)

        # Clipped top status accent bar (matches mockup)
        accent_hex = _status_accent_hex(self._status, self._missing)
        if self._missing or self._status in ("done", "in_progress"):
            clip = QPainterPath()
            clip.addRoundedRect(card_rect, 8.0, 8.0)
            painter.save()
            painter.setClipPath(clip)
            painter.fillRect(QRectF(0.0, 0.0, NODE_W, 3.0), QColor(accent_hex))
            painter.restore()

        # Left thumbnail tile
        tile_rect = QRectF(12.0, 14.0, 48.0, 48.0)
        painter.setBrush(tile_bg)
        painter.setPen(QPen(QColor("#2F2F31" if is_dark else "#E2E8F0"), 1.0))
        painter.drawRoundedRect(tile_rect, 6.0, 6.0)
        if self._pixmap is not None and not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                QSize(42, 42),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            px_w = scaled.width() / max(1.0, scaled.devicePixelRatio())
            px_h = scaled.height() / max(1.0, scaled.devicePixelRatio())
            tx = tile_rect.x() + (tile_rect.width() - px_w) / 2.0
            ty = tile_rect.y() + (tile_rect.height() - px_h) / 2.0
            painter.drawPixmap(QPointF(tx, ty), scaled)
        else:
            f = QFont("Segoe UI", 7)
            f.setBold(True)
            painter.setFont(f)
            painter.setPen(QColor("#F14C4C" if self._missing else self._colors["muted"]))
            painter.drawText(tile_rect, Qt.AlignmentFlag.AlignCenter, "!" if self._missing else self._ext_label)

        # Top-left status shape badge overlaid on thumbnail corner (never colour alone)
        badge_pm = status_shape_pixmap(self._status, size=13, dpr=2.0)
        badge_bg_rect = QRectF(6.0, 8.0, 18.0, 18.0)
        painter.setBrush(QColor(24, 24, 24, 225) if is_dark else QColor(255, 255, 255, 235))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(badge_bg_rect)
        if self._missing:
            painter.setBrush(QColor("#F14C4C"))
            painter.drawEllipse(QRectF(9.0, 11.0, 12.0, 12.0))
            wf = QFont("Segoe UI", 7)
            wf.setBold(True)
            painter.setFont(wf)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(QRectF(9.0, 11.0, 12.0, 12.0), Qt.AlignmentFlag.AlignCenter, "!")
        else:
            painter.drawPixmap(QPointF(8.5, 10.5), badge_pm)

        # Title + subtitle
        text_x = 70.0
        text_w = NODE_W - text_x - 14.0
        title_font = QFont("Segoe UI", 9)
        title_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(self._colors["text_strong"] if selected else self._colors["text"]))
        elided_title = QFontMetrics(title_font).elidedText(self._title, Qt.TextElideMode.ElideMiddle, int(text_w))
        painter.drawText(QRectF(text_x, 18.0, text_w, 20.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_title)

        sub_font = QFont("Segoe UI", 7)
        painter.setFont(sub_font)
        if self._missing:
            sub_txt = f"{self._ext_label} · Missing file"
            painter.setPen(QColor("#F14C4C"))
        else:
            sub_txt = f"{self._ext_label} · {status_tooltip(self._status)}"
            painter.setPen(QColor(self._colors["muted"]))
        elided_sub = QFontMetrics(sub_font).elidedText(sub_txt, Qt.TextElideMode.ElideRight, int(text_w))
        painter.drawText(QRectF(text_x, 40.0, text_w, 16.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_sub)

        # Subtle input/output port stubs (Phase 3 turns these into draggable connectors)
        port_bg = QColor("#1F1F1F" if is_dark else "#F8FAFC")
        port_bd = QColor(self._colors["primary"] if selected else ("#6E727A" if is_dark else "#94A3B8"))
        painter.setBrush(port_bg)
        painter.setPen(QPen(port_bd, 1.5))
        painter.drawEllipse(QPointF(0.0, NODE_H / 2.0), 5.0, 5.0)
        painter.drawEllipse(QPointF(NODE_W, NODE_H / 2.0), 5.0, 5.0)

        painter.restore()

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: Any) -> Any:  # noqa: N802
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and not self._suppress_pos_signal:
            pos = value
            self.position_changed.emit(self.node_id, float(pos.x()), float(pos.y()))
        return super().itemChange(change, value)

    def hoverEnterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.context_menu_requested.emit(self.node_id, event.screenPos())
        event.accept()


class _DraggableSourceList(QListWidget):
    """Draggable file list inside Workflow Canvas Sources drawer (paths only)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._drag_start_pos: QPoint | None = None
        self._drag_press_item: QListWidgetItem | None = None
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setIconSize(QSize(26, 26))
        self.setUniformItemSizes(True)
        self.setSpacing(2)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            self._drag_start_pos = pos
            self._drag_press_item = self.itemAt(pos)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if (
            self._drag_start_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._drag_start_pos).manhattanLength() >= 8
        ):
            self._drag_start_pos = None
            self.startDrag(Qt.DropAction.CopyAction)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._drag_start_pos = None
        self._drag_press_item = None
        super().mouseReleaseEvent(event)

    def startDrag(self, _supported_actions) -> None:  # noqa: N802
        paths: list[str] = []
        seen: set[str] = set()
        items = list(self.selectedItems())
        if self._drag_press_item is not None and self._drag_press_item not in items:
            items.insert(0, self._drag_press_item)
        self._drag_press_item = None
        for item in items:
            p = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if p:
                key = os.path.normcase(os.path.normpath(p))
                if key not in seen:
                    seen.add(key)
                    paths.append(p)
        if not paths:
            return
        mime = QMimeData()
        mime.setData(LABELIT_PATHS_MIME, "\n".join(paths).encode("utf-8"))
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.LinkAction, Qt.DropAction.CopyAction)


class _WorkflowGraphicsView(QGraphicsView):
    """Crisp dot-grid QGraphicsView with smooth pan, wheel zoom, and file drag-and-drop."""

    viewport_changed = Signal()
    zoom_changed = Signal(float)
    files_dropped = Signal(list, object)  # (list[Path], QPointF scene_pos)

    def __init__(self, scene: QGraphicsScene, parent: QWidget | None = None):
        super().__init__(scene, parent)
        self._zoom: float = 1.0
        self._tool: str = "select"
        self._space_held = False
        self._mid_panning = False
        self._pan_start = QPoint()
        self._suppress_emit = False
        self._drop_active = False
        self._eff_theme = "dark"
        self._colors: dict[str, str] = theme_colors("dark")

        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setOptimizationFlag(QGraphicsView.OptimizationFlag.DontAdjustForAntialiasing, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

        self.horizontalScrollBar().valueChanged.connect(self._emit_viewport_changed)
        self.verticalScrollBar().valueChanged.connect(self._emit_viewport_changed)
        self._update_drag_mode()
        self.apply_theme()

    def apply_theme(self) -> None:
        self._eff_theme, self._colors = _current_palette_colors()
        self.setBackgroundBrush(QColor(self._colors["bg"]))
        self.viewport().update()

    def zoom_level(self) -> float:
        return self._zoom

    def set_tool(self, tool: str) -> None:
        self._tool = "select" if tool == "select" else "pan"
        self._update_drag_mode()

    def _update_drag_mode(self) -> None:
        if self._mid_panning or self._space_held or self._tool == "pan":
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            if not self._mid_panning:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def _emit_viewport_changed(self, *_args: Any) -> None:
        if not self._suppress_emit:
            self.viewport_changed.emit()

    def get_viewport_state(self) -> dict[str, float]:
        center: QPointF = self.mapToScene(self.viewport().rect().center())
        return {
            "zoom": round(float(self._zoom), 4),
            "cx": round(float(center.x()), 2),
            "cy": round(float(center.y()), 2),
        }

    def set_viewport_state(self, state: dict[str, Any] | None) -> None:
        vp = state or {}
        z = max(MIN_ZOOM, min(MAX_ZOOM, float(vp.get("zoom", 1.0) or 1.0)))
        cx = float(vp.get("cx", 0.0) or 0.0)
        cy = float(vp.get("cy", 0.0) or 0.0)
        self._suppress_emit = True
        try:
            self._zoom = z
            self.resetTransform()
            self.scale(z, z)
            self.centerOn(cx, cy)
        finally:
            self._suppress_emit = False
        self.zoom_changed.emit(self._zoom)

    def set_zoom(self, zoom: float, *, anchor_center: bool = False) -> float:
        clamped = max(MIN_ZOOM, min(MAX_ZOOM, float(zoom)))
        if abs(clamped - self._zoom) < 1e-4:
            return self._zoom
        prev_anchor = self.transformationAnchor()
        if anchor_center:
            self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self._suppress_emit = True
        try:
            factor = clamped / self._zoom
            self._zoom = clamped
            self.scale(factor, factor)
        finally:
            self._suppress_emit = False
            if anchor_center:
                self.setTransformationAnchor(prev_anchor)
        self.zoom_changed.emit(self._zoom)
        self.viewport_changed.emit()
        return self._zoom

    def fit_to_contents(self) -> None:
        items_rect = self.scene().itemsBoundingRect()
        if items_rect.isEmpty():
            self._suppress_emit = True
            try:
                self._zoom = 1.0
                self.resetTransform()
                self.centerOn(0.0, 0.0)
            finally:
                self._suppress_emit = False
            self.zoom_changed.emit(self._zoom)
            self.viewport_changed.emit()
            return
        padded = items_rect.adjusted(-80, -80, 80, 80)
        self._suppress_emit = True
        try:
            self.fitInView(padded, Qt.AspectRatioMode.KeepAspectRatio)
            sx = float(self.transform().m11())
            if sx > MAX_ZOOM or sx < MIN_ZOOM:
                clamped = max(MIN_ZOOM, min(MAX_ZOOM, sx))
                self.resetTransform()
                self.scale(clamped, clamped)
                self.centerOn(padded.center())
                sx = clamped
            self._zoom = sx
        finally:
            self._suppress_emit = False
        self.zoom_changed.emit(self._zoom)
        self.viewport_changed.emit()

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        bg_hex = self._colors.get("bg", "#1F1F1F")
        painter.fillRect(rect, QColor(bg_hex))

        step = 24.0
        effective_step = step if self._zoom >= 0.45 else (step * 2.0 if self._zoom >= 0.25 else step * 4.0)
        left = math.floor(rect.left() / effective_step) * effective_step
        top = math.floor(rect.top() / effective_step) * effective_step

        if self._eff_theme == "dark":
            minor_col = QColor("#32353B")
            major_col = QColor("#434852")
            origin_col = QColor(0, 120, 212, 70)
        else:
            minor_col = QColor("#CBD5E1")
            major_col = QColor("#94A3B8")
            origin_col = QColor(0, 120, 212, 60)

        painter.save()
        origin_pen = QPen(origin_col, 1.0 / max(0.3, self._zoom))
        origin_pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(origin_pen)
        painter.drawLine(QPointF(rect.left(), 0.0), QPointF(rect.right(), 0.0))
        painter.drawLine(QPointF(0.0, rect.top()), QPointF(0.0, rect.bottom()))

        minor_r = max(0.9, 1.15 / max(0.4, self._zoom))
        major_r = max(1.3, 1.65 / max(0.4, self._zoom))
        major_every = effective_step * 5.0

        painter.setPen(Qt.PenStyle.NoPen)
        y = top
        while y <= rect.bottom() + effective_step:
            is_maj_y = abs(round(y / major_every) * major_every - y) < 0.01
            x = left
            while x <= rect.right() + effective_step:
                is_maj = is_maj_y and abs(round(x / major_every) * major_every - x) < 0.01
                if is_maj:
                    painter.setBrush(major_col)
                    painter.drawEllipse(QPointF(x, y), major_r, major_r)
                else:
                    painter.setBrush(minor_col)
                    painter.drawEllipse(QPointF(x, y), minor_r, minor_r)
                x += effective_step
            y += effective_step
        painter.restore()

    def drawForeground(self, painter: QPainter, _rect: QRectF) -> None:  # noqa: N802
        if not self._drop_active:
            return
        painter.save()
        painter.resetTransform()
        vr = self.viewport().rect().adjusted(4, 4, -4, -4)
        pen = QPen(QColor("#0078D4"), 2.5, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(QColor(0, 120, 212, 24))
        painter.drawRoundedRect(vr, 8, 8)
        painter.restore()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if _can_accept_mime(event.mimeData()):
            self._drop_active = True
            self.viewport().update()
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        if _can_accept_mime(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        if self._drop_active:
            self._drop_active = False
            self.viewport().update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._drop_active = False
        self.viewport().update()
        paths = extract_drop_paths(event.mimeData())
        if paths:
            scene_pos = self.mapToScene(event.position().toPoint())
            self.files_dropped.emit(paths, scene_pos)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        dy = event.angleDelta().y()
        if dy == 0:
            dy = event.pixelDelta().y()
        if dy != 0:
            factor = 1.15 if dy > 0 else (1.0 / 1.15)
            self.set_zoom(self._zoom * factor, anchor_center=False)
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self._mid_panning = True
            self._pan_start = event.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._mid_panning:
            delta = event.pos() - self._pan_start
            self._pan_start = event.pos()
            hs = self.horizontalScrollBar()
            vs = self.verticalScrollBar()
            hs.setValue(hs.value() - delta.x())
            vs.setValue(vs.value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton and self._mid_panning:
            self._mid_panning = False
            self._update_drag_mode()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_held = True
            self._update_drag_mode()
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_held = False
            self._update_drag_mode()
            event.accept()
            return
        super().keyReleaseEvent(event)


class WorkflowCanvasPane(QWidget):
    """Embedded n8n-inspired Workflow Canvas panel (Phases 1–2: shell + synced file nodes)."""

    closed = Signal()
    status_hint = Signal(str)
    workflow_changed = Signal(str)  # workflow_id

    def __init__(
        self,
        store: DataStore,
        thumbnails: ThumbnailService | None = None,
        get_current_folder: Callable[[], str] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.thumbnails = thumbnails
        self._get_current_folder = get_current_folder
        self._workflow_id: str = ""
        self._workspace_id: str = ""
        self._workflow_name: str = "Main Workflow"
        self._viewport_dirty = False
        self._pending_positions: dict[str, tuple[float, float]] = {}
        self._nodes_by_id: dict[str, _FileNodeItem] = {}
        self._nodes_by_path: dict[str, list[_FileNodeItem]] = {}
        self._sources_open = True
        self._sources_mode = "workspace"  # "workspace" | "files"
        self._drawer_items_by_path: dict[str, list[QListWidgetItem]] = {}

        if self.thumbnails is not None:
            self.thumbnails.thumbnail_ready.connect(self._on_thumbnail_ready)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self.flush_save)

        self._build_ui()
        self.apply_theme()

    def set_store(self, store: DataStore) -> None:
        self.store = store

    def workflow_id(self) -> str:
        return self._workflow_id

    def workflow_name(self) -> str:
        return self._workflow_name

    def node_count(self) -> int:
        return len(self._nodes_by_id)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Top toolbar (flat, icons-first, single Back/Done button) ----
        self.top_bar = QFrame()
        self.top_bar.setObjectName("sidePanel")
        self.top_bar.setFixedHeight(42)
        tb = QHBoxLayout(self.top_bar)
        tb.setContentsMargins(10, 4, 10, 4)
        tb.setSpacing(6)

        self.drawer_toggle_btn = QPushButton()
        self.drawer_toggle_btn.setObjectName("iconBtn")
        self.drawer_toggle_btn.setCheckable(True)
        self.drawer_toggle_btn.setChecked(True)
        self.drawer_toggle_btn.setFixedSize(28, 28)
        self.drawer_toggle_btn.setToolTip("Show / hide file sources drawer (Workspace & Files)")
        self.drawer_toggle_btn.clicked.connect(self._toggle_sources_drawer)
        tb.addWidget(self.drawer_toggle_btn)

        self.wf_icon_lbl = QLabel()
        self.wf_icon_lbl.setFixedSize(20, 20)
        self.wf_icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tb.addWidget(self.wf_icon_lbl)

        self.wf_title_lbl = QLabel("Main Workflow")
        self.wf_title_lbl.setStyleSheet("font-size: 9.5pt; font-weight: 600;")
        tb.addWidget(self.wf_title_lbl)

        sep1 = QFrame()
        sep1.setFrameShape(QFrame.Shape.VLine)
        sep1.setFixedHeight(18)
        tb.addWidget(sep1)

        self.select_btn = QPushButton("Select")
        self.select_btn.setCheckable(True)
        self.select_btn.setChecked(True)
        self.select_btn.setFixedHeight(28)
        self.select_btn.setToolTip("Select & move nodes (V)")
        self.select_btn.clicked.connect(lambda: self._set_tool("select"))
        tb.addWidget(self.select_btn)

        self.pan_btn = QPushButton("Pan")
        self.pan_btn.setCheckable(True)
        self.pan_btn.setFixedHeight(28)
        self.pan_btn.setToolTip("Pan tool (H / Space / Middle-drag)")
        self.pan_btn.clicked.connect(lambda: self._set_tool("pan"))
        tb.addWidget(self.pan_btn)

        tb.addStretch(1)

        self.mapping_pill = QLabel("Mapping only")
        self.mapping_pill.setToolTip(
            "This canvas maps your production process only — it never executes or modifies real files."
        )
        tb.addWidget(self.mapping_pill)

        self.done_btn = QPushButton("Done")
        self.done_btn.setObjectName("primaryBtn")
        self.done_btn.setFixedHeight(28)
        self.done_btn.setToolTip("Back to workspace (Esc)")
        self.done_btn.clicked.connect(self.close_canvas)
        tb.addWidget(self.done_btn)

        root.addWidget(self.top_bar)

        # ---- Main body: slim Sources drawer + dot-grid canvas ----
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.sources_drawer = QFrame()
        self.sources_drawer.setObjectName("sidePanel")
        self.sources_drawer.setFixedWidth(220)
        sd_lay = QVBoxLayout(self.sources_drawer)
        sd_lay.setContentsMargins(8, 8, 8, 8)
        sd_lay.setSpacing(6)

        tab_row = QHBoxLayout()
        tab_row.setSpacing(4)
        self.tab_ws_btn = QPushButton("Workspace")
        self.tab_ws_btn.setCheckable(True)
        self.tab_ws_btn.setChecked(True)
        self.tab_ws_btn.setFixedHeight(26)
        self.tab_ws_btn.setToolTip("Drag files from the current workspace onto the canvas")
        self.tab_ws_btn.clicked.connect(lambda: self._set_sources_mode("workspace"))
        tab_row.addWidget(self.tab_ws_btn, 1)

        self.tab_files_btn = QPushButton("Files")
        self.tab_files_btn.setCheckable(True)
        self.tab_files_btn.setFixedHeight(26)
        self.tab_files_btn.setToolTip("Drag files from the current folder onto the canvas")
        self.tab_files_btn.clicked.connect(lambda: self._set_sources_mode("files"))
        tab_row.addWidget(self.tab_files_btn, 1)
        sd_lay.addLayout(tab_row)

        self.sources_stack = QStackedWidget()
        self.ws_source_list = _DraggableSourceList()
        self.ws_source_list.setToolTip("Drag to canvas or double-click to add")
        self.ws_source_list.itemDoubleClicked.connect(self._on_source_item_double_clicked)
        self.sources_stack.addWidget(self.ws_source_list)

        self.files_source_list = _DraggableSourceList()
        self.files_source_list.setToolTip("Drag to canvas or double-click to add")
        self.files_source_list.itemDoubleClicked.connect(self._on_source_item_double_clicked)
        self.sources_stack.addWidget(self.files_source_list)
        sd_lay.addWidget(self.sources_stack, 1)

        self.sources_empty_lbl = QLabel("No files here yet")
        self.sources_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sources_empty_lbl.setVisible(False)
        sd_lay.addWidget(self.sources_empty_lbl)

        self.browse_files_btn = QPushButton("Add Files…")
        self.browse_files_btn.setObjectName("iconBtn")
        self.browse_files_btn.setFixedHeight(28)
        self.browse_files_btn.setToolTip("Pick files from disk to add as canvas nodes (paths only)")
        self.browse_files_btn.clicked.connect(self._browse_add_files)
        sd_lay.addWidget(self.browse_files_btn)

        body.addWidget(self.sources_drawer)

        # ---- Canvas host with empty-state & bottom-left zoom pill ----
        self.canvas_host = QWidget()
        self.canvas_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        host_lay = QVBoxLayout(self.canvas_host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        host_lay.setSpacing(0)

        self.scene = QGraphicsScene(SCENE_RECT, self)
        self.view = _WorkflowGraphicsView(self.scene, self.canvas_host)
        self.view.viewport_changed.connect(self._on_viewport_changed)
        self.view.zoom_changed.connect(self._on_zoom_changed)
        self.view.files_dropped.connect(self._on_files_dropped)
        host_lay.addWidget(self.view, 1)

        self.empty_card = QFrame(self.canvas_host)
        self.empty_card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.empty_card.setFixedWidth(480)
        ec_lay = QVBoxLayout(self.empty_card)
        ec_lay.setContentsMargins(28, 22, 28, 22)
        ec_lay.setSpacing(8)
        ec_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.empty_icon = QLabel()
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ec_lay.addWidget(self.empty_icon)

        self.empty_title = QLabel("Empty workflow canvas")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ec_lay.addWidget(self.empty_title)

        self.empty_sub = QLabel(
            "Drag files from Workspace, Files, or Explorer — or press Ctrl+V\n"
            "Drag to pan (middle-mouse or Space) · Scroll to zoom"
        )
        self.empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub.setWordWrap(True)
        ec_lay.addWidget(self.empty_sub)

        # Floating bottom-left zoom pill
        self.zoom_pill = QFrame(self.canvas_host)
        self.zoom_pill.setFixedHeight(32)
        zp = QHBoxLayout(self.zoom_pill)
        zp.setContentsMargins(6, 2, 6, 2)
        zp.setSpacing(2)

        self.zoom_out_btn = QPushButton()
        self.zoom_out_btn.setObjectName("iconBtn")
        self.zoom_out_btn.setFixedSize(26, 26)
        self.zoom_out_btn.setToolTip("Zoom Out (Ctrl+-)")
        self.zoom_out_btn.clicked.connect(self.zoom_out)
        zp.addWidget(self.zoom_out_btn)

        self.zoom_pct_btn = QPushButton("100%")
        self.zoom_pct_btn.setObjectName("iconBtn")
        self.zoom_pct_btn.setFixedHeight(26)
        self.zoom_pct_btn.setMinimumWidth(48)
        self.zoom_pct_btn.setToolTip("Reset Zoom to 100%")
        self.zoom_pct_btn.clicked.connect(self.reset_zoom)
        zp.addWidget(self.zoom_pct_btn)

        self.zoom_in_btn = QPushButton()
        self.zoom_in_btn.setObjectName("iconBtn")
        self.zoom_in_btn.setFixedSize(26, 26)
        self.zoom_in_btn.setToolTip("Zoom In (Ctrl++)")
        self.zoom_in_btn.clicked.connect(self.zoom_in)
        zp.addWidget(self.zoom_in_btn)

        zp_sep = QFrame()
        zp_sep.setFrameShape(QFrame.Shape.VLine)
        zp_sep.setFixedHeight(16)
        zp.addWidget(zp_sep)

        self.fit_pill_btn = QPushButton("Fit")
        self.fit_pill_btn.setObjectName("iconBtn")
        self.fit_pill_btn.setFixedHeight(26)
        self.fit_pill_btn.setToolTip("Fit to View (Ctrl+0)")
        self.fit_pill_btn.clicked.connect(self.fit_to_view)
        zp.addWidget(self.fit_pill_btn)

        body.addWidget(self.canvas_host, 1)
        root.addLayout(body, 1)
        self.canvas_host.installEventFilter(self)

    def apply_theme(self) -> None:
        eff, c = _current_palette_colors()
        self.view.apply_theme()
        border = c["border"]
        side = c["side"]
        text = c["text"]
        muted = c["muted"]
        primary = c["primary"]
        sel_bg = c["sel_bg"]

        self.top_bar.setStyleSheet(
            f"QFrame#sidePanel {{ background-color: {side}; border-bottom: 1px solid {border}; }}"
        )
        self.sources_drawer.setStyleSheet(
            f"QFrame#sidePanel {{ background-color: {side}; border-right: 1px solid {border}; }}"
        )
        tool_btn_qss = (
            f"QPushButton {{ background: transparent; color: {text}; border: 1px solid transparent; "
            f"border-radius: 4px; padding: 2px 10px; font-size: 8.5pt; }}"
            f"QPushButton:hover {{ background: {c['hover_bg']}; }}"
            f"QPushButton:checked {{ background: {sel_bg}; border: 1px solid {primary}; color: {c['text_strong']}; }}"
        )
        self.select_btn.setStyleSheet(tool_btn_qss)
        self.pan_btn.setStyleSheet(tool_btn_qss)
        self.tab_ws_btn.setStyleSheet(tool_btn_qss)
        self.tab_files_btn.setStyleSheet(tool_btn_qss)

        list_qss = (
            f"QListWidget {{ background: transparent; border: none; color: {text}; font-size: 8.2pt; }}"
            f"QListWidget::item {{ padding: 4px 6px; border-radius: 4px; }}"
            f"QListWidget::item:hover {{ background: {c['hover_bg']}; }}"
            f"QListWidget::item:selected {{ background: {sel_bg}; color: {c['text_strong']}; }}"
        )
        self.ws_source_list.setStyleSheet(list_qss)
        self.files_source_list.setStyleSheet(list_qss)
        self.sources_empty_lbl.setStyleSheet(f"color: {muted}; font-size: 8pt; padding: 8px;")

        accent = "#4FC1FF" if eff == "dark" else "#0066CC"
        self.drawer_toggle_btn.setIcon(lucide_icon("panel-left", color=text, size=15))
        self.wf_icon_lbl.setPixmap(lucide_pixmap("workflow", color=accent, size=18))
        self.select_btn.setIcon(lucide_icon("mouse-pointer-2", color=text, size=14))
        self.pan_btn.setIcon(lucide_icon("hand", color=text, size=14))
        self.browse_files_btn.setIcon(lucide_icon("folder-plus", color=text, size=14))
        self.done_btn.setIcon(lucide_icon("arrow-left", color="#FFFFFF", size=14))

        self.mapping_pill.setStyleSheet(pill_stylesheet(muted, font_pt=7.5))

        card_bg = "rgba(24, 24, 24, 215)" if eff == "dark" else "rgba(255, 255, 255, 230)"
        self.empty_card.setStyleSheet(
            f"QFrame {{ background-color: {card_bg}; border: 1px dashed {c['chip_border']}; border-radius: 10px; }}"
            f"QLabel {{ background: transparent; border: none; }}"
        )
        self.empty_icon.setPixmap(lucide_pixmap("workflow", color=accent, size=34))
        self.empty_title.setStyleSheet(f"color: {text}; font-size: 11pt; font-weight: 600;")
        self.empty_sub.setStyleSheet(f"color: {muted}; font-size: 8.5pt;")

        pill_bg = "#181818" if eff == "dark" else "#FFFFFF"
        self.zoom_pill.setStyleSheet(
            f"QFrame {{ background-color: {pill_bg}; border: 1px solid {border}; border-radius: 6px; }}"
        )
        self.zoom_out_btn.setIcon(lucide_icon("minus", color=text, size=14))
        self.zoom_in_btn.setIcon(lucide_icon("plus", color=text, size=14))
        for item in self._nodes_by_id.values():
            item.apply_theme(eff, c)
        self._reposition_overlays()

    def _toggle_sources_drawer(self) -> None:
        self._sources_open = self.drawer_toggle_btn.isChecked()
        self.sources_drawer.setVisible(self._sources_open)
        self._reposition_overlays()

    def _set_sources_mode(self, mode: str) -> None:
        self._sources_mode = "files" if mode == "files" else "workspace"
        self.tab_ws_btn.setChecked(self._sources_mode == "workspace")
        self.tab_files_btn.setChecked(self._sources_mode == "files")
        self.sources_stack.setCurrentIndex(1 if self._sources_mode == "files" else 0)
        self.refresh_sources()

    def _reposition_overlays(self) -> None:
        w = self.canvas_host.width()
        h = self.canvas_host.height()
        if w <= 0 or h <= 0:
            return
        self.empty_card.adjustSize()
        ew = self.empty_card.width()
        eh = self.empty_card.height()
        self.empty_card.move(max(12, (w - ew) // 2), max(12, (h - eh) // 2))
        self.zoom_pill.adjustSize()
        self.zoom_pill.move(14, max(10, h - self.zoom_pill.height() - 14))
        self._sync_empty_visibility()

    def _sync_empty_visibility(self) -> None:
        self.empty_card.setVisible(len(self._nodes_by_id) == 0)

    def eventFilter(self, obj: QWidget, event: QEvent) -> bool:  # noqa: N802
        if obj is self.canvas_host and event.type() == QEvent.Type.Resize:
            self._reposition_overlays()
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # Loading, Nodes, Drag/Drop, Paste, Delete
    # ------------------------------------------------------------------

    def _clear_scene_nodes(self) -> None:
        self._nodes_by_id.clear()
        self._nodes_by_path.clear()
        self.scene.clear()

    def _register_node_item(self, item: _FileNodeItem) -> None:
        self._nodes_by_id[item.node_id] = item
        p_str = item.file_path()
        if p_str:
            norm = os.path.normcase(os.path.normpath(p_str))
            self._nodes_by_path.setdefault(norm, []).append(item)
            self._attach_node_thumbnail(item, Path(p_str))
        item.position_changed.connect(self._on_node_position_changed)
        item.context_menu_requested.connect(self._show_node_context_menu)
        self.scene.addItem(item)

    def _attach_node_thumbnail(self, item: _FileNodeItem, path: Path) -> None:
        if self.thumbnails is None or not path.is_file():
            return
        pm = self.thumbnails.cached_or_win_icon_pixmap(path, QSize(96, 96))
        if pm is not None and not pm.isNull():
            item.set_pixmap(pm)
        self.thumbnails.request_thumbnail(path, size=96)

    def _on_thumbnail_ready(self, path_str: str, _cdr_format: str, icon) -> None:
        norm = os.path.normcase(os.path.normpath(path_str))
        pm = icon.pixmap(QSize(96, 96))
        if pm.isNull():
            return
        for item in self._nodes_by_path.get(norm, []):
            try:
                item.set_pixmap(pm)
            except RuntimeError:
                pass
        for lw_item in self._drawer_items_by_path.get(norm, []):
            try:
                lw_item.setIcon(icon)
            except RuntimeError:
                pass

    def open_for_workspace(self, workspace_id: str, workspace_name: str | None = None) -> dict[str, Any]:
        """Load (or create) the default workflow for a workspace, its viewport, and all file nodes."""
        self.flush_save()
        wf = self.store.get_or_create_default_workflow(workspace_id, name=workspace_name)
        self._workspace_id = workspace_id
        self._workflow_id = str(wf["id"])
        display_name = (workspace_name or str(wf.get("name") or "") or "Main Workflow").strip()
        self._workflow_name = display_name
        self.wf_title_lbl.setText(display_name)

        eff, c = _current_palette_colors()
        self._clear_scene_nodes()
        for nd in self.store.list_workflow_nodes(self._workflow_id):
            item = _FileNodeItem(nd, theme_eff=eff, colors=c)
            self._register_node_item(item)

        self.view.set_viewport_state(wf.get("viewport") or {})
        self._viewport_dirty = False
        self._pending_positions.clear()
        self.refresh_sources()
        self._reposition_overlays()
        self.view.setFocus()
        self._emit_status_hint()
        self.workflow_changed.emit(self._workflow_id)
        return wf

    def sync_workspace_name(self, name: str) -> None:
        cleaned = (name or "").strip()
        if cleaned:
            self._workflow_name = cleaned
            self.wf_title_lbl.setText(cleaned)

    def refresh_sources(self) -> None:
        """Reload Workspace & current folder draggable file lists (read-only, fast)."""
        self._drawer_items_by_path.clear()

        def _fill(lw: QListWidget, entries: list[tuple[Path, str, str]]) -> None:
            lw.clear()
            for path, label, status in entries:
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, str(path))
                it.setToolTip(f"{label} · {status_tooltip(status)}\n{path}")
                if self.thumbnails is not None:
                    pm = self.thumbnails.cached_or_win_icon_pixmap(path, QSize(48, 48))
                    if pm is not None and not pm.isNull():
                        it.setIcon(lucide_icon("file", size=18) if pm.isNull() else self._qicon_from_pm_and_status(pm, status))
                    self.thumbnails.request_thumbnail(path, size=48)
                else:
                    it.setIcon(lucide_icon("file", size=16))
                norm = os.path.normcase(os.path.normpath(str(path)))
                self._drawer_items_by_path.setdefault(norm, []).append(it)
                lw.addItem(it)

        ws_entries: list[tuple[Path, str, str]] = []
        if self._workspace_id:
            try:
                for row in self.store.list_workspace_items(self._workspace_id):
                    if row.get("item_type") != "file":
                        continue
                    rec = row.get("record") or {}
                    p = Path(str(rec.get("resolved_path") or ""))
                    ws_entries.append((p, str(rec.get("name") or p.name), str(rec.get("status") or "unlabeled")))
            except Exception:
                pass
        _fill(self.ws_source_list, ws_entries)

        file_entries: list[tuple[Path, str, str]] = []
        folder_str = self._get_current_folder() if callable(self._get_current_folder) else ""
        if folder_str and os.path.isdir(folder_str):
            try:
                cand: list[Path] = []
                with os.scandir(folder_str) as it:
                    for e in it:
                        try:
                            if e.is_file(follow_symlinks=False):
                                cand.append(Path(e.path))
                        except OSError:
                            continue
                cand.sort(key=lambda p: p.name.lower())
                cand = cand[:200]
                statuses = self.store.get_statuses_for_paths(cand) if cand else {}
                for p in cand:
                    file_entries.append((p, p.name, statuses.get(str(p), "unlabeled")))
            except OSError:
                pass
        _fill(self.files_source_list, file_entries)

        active_list = self.files_source_list if self._sources_mode == "files" else self.ws_source_list
        empty = active_list.count() == 0
        self.sources_empty_lbl.setText(
            "No files in this folder" if self._sources_mode == "files" else "No files in workspace yet"
        )
        self.sources_empty_lbl.setVisible(empty)

    @staticmethod
    def _qicon_from_pm_and_status(pm: QPixmap, status: str):
        from PySide6.QtGui import QIcon

        base = QPixmap(32, 32)
        base.fill(Qt.GlobalColor.transparent)
        p = QPainter(base)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        sc = pm.scaled(QSize(28, 28), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        dx = (32 - sc.width() / max(1.0, sc.devicePixelRatio())) / 2.0
        dy = (32 - sc.height() / max(1.0, sc.devicePixelRatio())) / 2.0
        p.drawPixmap(QPointF(dx, dy), sc)
        dot = status_shape_pixmap(status, size=10, dpr=2.0)
        p.setBrush(QColor(24, 24, 24, 220))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(0, 0, 12, 12))
        p.drawPixmap(QPointF(1, 1), dot)
        p.end()
        return QIcon(base)

    def _on_source_item_double_clicked(self, item: QListWidgetItem) -> None:
        raw = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if raw:
            center = self.view.mapToScene(self.view.viewport().rect().center())
            self.add_files([Path(raw)], scene_pos=center)

    def _browse_add_files(self) -> None:
        start = self._get_current_folder() if callable(self._get_current_folder) else ""
        files, _ = QFileDialog.getOpenFileNames(self, "Add Files to Workflow Canvas (Paths Only)", start)
        if files:
            center = self.view.mapToScene(self.view.viewport().rect().center())
            self.add_files([Path(f) for f in files], scene_pos=center)

    def add_files(
        self, paths: list[Path], *, scene_pos: QPointF | None = None
    ) -> tuple[int, int]:
        """Add file nodes pointing at real paths (never copies/moves/modifies originals).

        Returns `(added_count, skipped_existing_count)`.
        """
        if not self._workflow_id or not paths:
            return 0, 0
        if scene_pos is None:
            scene_pos = self.view.mapToScene(self.view.viewport().rect().center())
        base_x = float(scene_pos.x()) - NODE_W / 2.0
        base_y = float(scene_pos.y()) - NODE_H / 2.0

        eff, c = _current_palette_colors()
        added = 0
        skipped = 0
        created_items: list[_FileNodeItem] = []
        for idx, p in enumerate(paths):
            if not p.is_file():
                continue
            col = idx % 3
            row = idx // 3
            nx = base_x + col * (NODE_W + 30.0)
            ny = base_y + row * (NODE_H + 24.0)
            nd, created = self.store.add_workflow_file_node(self._workflow_id, p, x=nx, y=ny)
            if not created:
                skipped += 1
                continue
            item = _FileNodeItem(nd, theme_eff=eff, colors=c)
            self._register_node_item(item)
            created_items.append(item)
            added += 1

        if created_items:
            self.scene.clearSelection()
            for it in created_items:
                it.setSelected(True)
            self._set_tool("select")
            self._sync_empty_visibility()
        self._emit_status_hint(
            extra=(
                f"Added {added} node(s)"
                + (f", {skipped} already on canvas" if skipped else "")
                if (added or skipped)
                else ""
            )
        )
        return added, skipped

    def _on_files_dropped(self, paths: list[Path], scene_pos: QPointF) -> None:
        self.add_files(paths, scene_pos=scene_pos)

    def paste_from_clipboard(self) -> int:
        """Paste file paths (even after Ctrl+X) as canvas nodes without moving or altering originals."""
        cb = QApplication.clipboard()
        mime = cb.mimeData() if cb is not None else None
        if mime is None:
            return 0
        paths = [p for p in extract_drop_paths(mime) if p.is_file()]
        if not paths:
            self._emit_status_hint(extra="Clipboard has no files to add")
            return 0
        center = self.view.mapToScene(self.view.viewport().rect().center())
        added, _skipped = self.add_files(paths, scene_pos=center)
        return added

    def delete_selected_nodes(self) -> int:
        """Remove selected node(s) from the canvas only (never deletes real files or labels)."""
        selected = [it for it in self.scene.selectedItems() if isinstance(it, _FileNodeItem)]
        if not selected:
            return 0
        for item in selected:
            self.store.delete_workflow_node(item.node_id)
            self._nodes_by_id.pop(item.node_id, None)
            self._pending_positions.pop(item.node_id, None)
            p_str = item.file_path()
            if p_str:
                norm = os.path.normcase(os.path.normpath(p_str))
                lst = self._nodes_by_path.get(norm)
                if lst and item in lst:
                    lst.remove(item)
            self.scene.removeItem(item)
        self._sync_empty_visibility()
        self._emit_status_hint(extra=f"Removed {len(selected)} node(s) from canvas")
        return len(selected)

    def _show_node_context_menu(self, node_id: str, global_pos) -> None:
        item = self._nodes_by_id.get(node_id)
        if item is None:
            return
        if not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        menu = QMenu(self)
        p_str = item.file_path()
        p = Path(p_str) if p_str else None
        a_corel = menu.addAction(lucide_icon("external-link", size=14), "Open in CorelDRAW")
        a_corel.setEnabled(bool(p and p.is_file()))
        a_def = menu.addAction(lucide_icon("file", size=14), "Open in Default App")
        a_def.setEnabled(bool(p and p.is_file()))
        menu.addSeparator()
        n_sel = len([it for it in self.scene.selectedItems() if isinstance(it, _FileNodeItem)])
        a_rem = menu.addAction(
            lucide_icon("trash", size=14),
            f"Remove {n_sel} Node{'s' if n_sel != 1 else ''} from Canvas" if n_sel > 1 else "Remove from Canvas",
        )
        chosen = menu.exec(global_pos)
        if chosen is a_corel and p is not None:
            _ok, msg = open_in_coreldraw(p)
            self.status_hint.emit(msg)
        elif chosen is a_def and p is not None:
            _ok, msg = open_in_default_app(p)
            self.status_hint.emit(msg)
        elif chosen is a_rem:
            self.delete_selected_nodes()

    def sync_all_nodes(self) -> None:
        """Re-read live file records (status, name, missing flag) and keep nodes synced with the app."""
        if not self._workflow_id or not self._nodes_by_id:
            self.refresh_sources()
            return
        self._nodes_by_path.clear()
        for item in self._nodes_by_id.values():
            rec = self.store.get_file_record(item.ref_id) if item.ref_id else None
            item.update_from_record(rec, fallback_title=item.title())
            p_str = item.file_path()
            if p_str:
                norm = os.path.normcase(os.path.normpath(p_str))
                self._nodes_by_path.setdefault(norm, []).append(item)
                self._attach_node_thumbnail(item, Path(p_str))
        self.refresh_sources()

    def _on_node_position_changed(self, node_id: str, x: float, y: float) -> None:
        self._pending_positions[node_id] = (x, y)
        self._save_timer.start()

    # ------------------------------------------------------------------
    # Tools, Zoom, Save, Close
    # ------------------------------------------------------------------

    def _set_tool(self, tool: str) -> None:
        is_pan = tool != "select"
        self.pan_btn.setChecked(is_pan)
        self.select_btn.setChecked(not is_pan)
        self.view.set_tool("pan" if is_pan else "select")
        self._emit_status_hint()

    def zoom_in(self) -> float:
        return self.view.set_zoom(self.view.zoom_level() * 1.2, anchor_center=True)

    def zoom_out(self) -> float:
        return self.view.set_zoom(self.view.zoom_level() / 1.2, anchor_center=True)

    def reset_zoom(self) -> float:
        return self.view.set_zoom(1.0, anchor_center=True)

    def fit_to_view(self) -> None:
        self.view.fit_to_contents()

    def _on_zoom_changed(self, zoom: float) -> None:
        self.zoom_pct_btn.setText(f"{int(round(zoom * 100))}%")
        self._emit_status_hint()

    def _on_viewport_changed(self) -> None:
        if not self._workflow_id:
            return
        self._viewport_dirty = True
        self._save_timer.start()

    def _emit_status_hint(self, extra: str = "") -> None:
        tool_name = "Pan" if self.pan_btn.isChecked() else "Select"
        pct = int(round(self.view.zoom_level() * 100))
        node_count = len(self._nodes_by_id)
        base = f"{tool_name} · {pct}% · {node_count} node(s) · Mapping only (no automation)"
        self.status_hint.emit(f"{extra}  ·  {base}" if extra else base)

    def flush_save(self) -> None:
        self._save_timer.stop()
        if self._viewport_dirty and self._workflow_id:
            try:
                self.store.save_workflow_viewport(self._workflow_id, self.view.get_viewport_state())
                self._viewport_dirty = False
            except Exception:
                pass
        if self._pending_positions:
            batch = dict(self._pending_positions)
            self._pending_positions.clear()
            try:
                self.store.update_workflow_node_positions(batch)
            except Exception:
                pass

    def close_canvas(self) -> None:
        self.flush_save()
        self.closed.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape:
            self.close_canvas()
            event.accept()
            return
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self.delete_selected_nodes() > 0:
                event.accept()
                return
        if (mods & Qt.KeyboardModifier.ControlModifier) and key == Qt.Key.Key_V:
            self.paste_from_clipboard()
            event.accept()
            return
        if not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            if key == Qt.Key.Key_H:
                self._set_tool("pan")
                event.accept()
                return
            if key == Qt.Key.Key_V:
                self._set_tool("select")
                event.accept()
                return
        super().keyPressEvent(event)
