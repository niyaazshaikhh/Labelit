"""Non-destructive Screenshot & Image Editor (CorelDRAW 2022 layout inside the app window).

Layout:
- Left: grouped vertical toolbar (Select/Pan/Zoom | Shapes | Pointers/Text/Measure | Blur/Crop)
- Top: single labelled options bar showing only what the active tool or selected mark needs
  (Colour swatch, Thickness line-preview dropdown, Fill & Opacity, Line/Arrow styles,
   Text size/Bold/Background, Undo/Redo/Dup/Delete, Clear Crop, Done (Esc))
- Centre: auto-fitted canvas with Zoom controls directly underneath
- Right: collapsible & resizable panel (Title, Note, Marks list with Lock/Hide/Reorder/Align/Group, Properties)

Original image files are NEVER modified; marks and crop stay editable in SQLite.
"""

from __future__ import annotations

import copy
import logging
import math
import uuid
from pathlib import Path
from typing import Any

from PySide6.QtCore import QBuffer, QEvent, QItemSelectionModel, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QNativeGestureEvent,
    QPainter,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.services.image_render import apply_pixelate_blur, draw_single_mark, mark_bounds
from app.ui.editor_controls import ColorSwatchButton, ThicknessDropdown
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import theme_colors
from app.ui.visuals import (
    element_badge_info,
    mark_kind_icon_and_color,
    pill_stylesheet,
)

TOOL_ICON_MAP = {
    "select": "mouse-pointer-2",
    "pan": "hand",
    "zoom": "zoom-in",
    "freehand": "pen-tool",
    "line": "minus",
    "arrow": "move-up-right",
    "rect": "square",
    "ellipse": "circle",
    "polygon": "pentagon",
    "highlighter": "highlighter",
    "pointer": "hash",
    "callout": "message-square",
    "text": "type",
    "measure": "ruler",
    "blur": "droplets",
    "crop": "crop",
}

TOOLS = (
    ("select", "Select"),
    ("pan", "Pan"),
    ("zoom", "Zoom"),
    ("freehand", "Freehand"),
    ("line", "Line"),
    ("arrow", "Arrow"),
    ("rect", "Rect"),
    ("ellipse", "Ellipse"),
    ("polygon", "Polygon"),
    ("highlighter", "Highlight"),
    ("pointer", "Pointer #"),
    ("callout", "Callout"),
    ("text", "Text"),
    ("measure", "Measure"),
    ("blur", "Blur"),
    ("crop", "Crop"),
)

# Visual grouping matching CorelDRAW 2022 toolbar layout
TOOL_GROUPS: tuple[tuple[str, ...], ...] = (
    ("select", "pan", "zoom"),
    ("freehand", "line", "arrow", "rect", "ellipse", "polygon", "highlighter"),
    ("pointer", "callout", "text", "measure"),
    ("blur", "crop"),
)

TOOL_SHORTCUT_IDS = {
    "select": "ed_tool_select",
    "pan": "ed_tool_pan",
    "zoom": "ed_tool_zoom",
    "freehand": "ed_tool_freehand",
    "line": "ed_tool_line",
    "arrow": "ed_tool_arrow",
    "rect": "ed_tool_rect",
    "ellipse": "ed_tool_ellipse",
    "polygon": "ed_tool_polygon",
    "highlighter": "ed_tool_highlighter",
    "pointer": "ed_tool_pointer",
    "callout": "ed_tool_callout",
    "text": "ed_tool_text",
    "measure": "ed_tool_measure",
    "blur": "ed_tool_blur",
    "crop": "ed_tool_crop",
}

TOOL_HINT_MAP = {
    "select": "Click to move/resize · Shift+Click multi-select · Arrows nudge · Right-click menu",
    "pan": "Drag to pan around the image",
    "zoom": "Click to zoom in · Shift+Click or Right-click to zoom out",
    "freehand": "Drag to sketch a freehand path",
    "line": "Drag for a line · Hold Shift for 0° / 45° / 90°",
    "arrow": "Drag for an arrow · Hold Shift for 0° / 45° / 90°",
    "rect": "Drag for a rectangle · Hold Shift for a perfect square",
    "ellipse": "Drag for an ellipse · Hold Shift for a perfect circle",
    "polygon": "Click points · Enter to finish · Esc to cancel",
    "highlighter": "Drag to highlight an area",
    "pointer": "Click to drop a numbered pointer",
    "callout": "Drag from point to text box (numbered pointer + label)",
    "text": "Click to place a text label",
    "measure": "Drag to measure distance in pixels · Hold Shift for straight line",
    "blur": "Drag over sensitive details to mosaic-blur",
    "crop": "Drag to set a non-destructive crop area",
}

_OPACITY_OPTIONS = (100, 80, 60, 40, 20)
_FONT_SIZE_OPTIONS = (10, 12, 14, 16, 20, 24, 32, 42)
_OVERLAY_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tif", ".tiff"}


def _constrain_rect_shift(x1: float, y1: float, x2: float, y2: float) -> tuple[float, float, float, float]:
    dx = x2 - x1
    dy = y2 - y1
    side = max(abs(dx), abs(dy))
    nx2 = x1 + (side if dx >= 0 else -side)
    ny2 = y1 + (side if dy >= 0 else -side)
    return min(x1, nx2), min(y1, ny2), side, side


def _constrain_line_shift(x1: float, y1: float, x2: float, y2: float) -> tuple[float, float]:
    dx = x2 - x1
    dy = y2 - y1
    dist = math.hypot(dx, dy)
    if dist < 1e-3:
        return x2, y2
    angle = math.atan2(dy, dx)
    snapped = round(angle / (math.pi / 4.0)) * (math.pi / 4.0)
    return x1 + math.cos(snapped) * dist, y1 + math.sin(snapped) * dist


def _translate_mark(mark: dict[str, Any], dx: float, dy: float) -> None:
    g = mark["geometry"]
    kind = mark.get("kind")
    if kind in ("rect", "ellipse", "blur", "pointer", "text", "image"):
        g["x"] = float(g.get("x", 0)) + dx
        g["y"] = float(g.get("y", 0)) + dy
    elif kind == "callout":
        g["px"] = float(g.get("px", 0)) + dx
        g["py"] = float(g.get("py", 0)) + dy
        g["tx"] = float(g.get("tx", 0)) + dx
        g["ty"] = float(g.get("ty", 0)) + dy
    elif kind in ("line", "arrow", "measure"):
        g["x1"] = float(g.get("x1", 0)) + dx
        g["y1"] = float(g.get("y1", 0)) + dy
        g["x2"] = float(g.get("x2", 0)) + dx
        g["y2"] = float(g.get("y2", 0)) + dy
    elif kind in ("polygon", "freehand", "highlighter"):
        pts = g.get("points") or []
        g["points"] = [[float(px) + dx, float(py) + dy] for px, py in pts]


def _resize_mark(mark: dict[str, Any], img_pt: QPointF, *, keep_ratio: bool = False) -> None:
    g = mark["geometry"]
    kind = mark.get("kind")
    if kind in ("rect", "ellipse", "blur"):
        x1 = float(g.get("x", 0))
        y1 = float(g.get("y", 0))
        if keep_ratio:
            side = max(4.0, max(img_pt.x() - x1, img_pt.y() - y1))
            g["w"] = side
            g["h"] = side
        else:
            g["w"] = max(4.0, img_pt.x() - x1)
            g["h"] = max(4.0, img_pt.y() - y1)
    elif kind in ("line", "arrow", "measure"):
        if keep_ratio:
            x2, y2 = _constrain_line_shift(float(g.get("x1", 0)), float(g.get("y1", 0)), img_pt.x(), img_pt.y())
            g["x2"], g["y2"] = x2, y2
        else:
            g["x2"] = img_pt.x()
            g["y2"] = img_pt.y()
    elif kind == "image":
        x1 = float(g.get("x", 0))
        y1 = float(g.get("y", 0))
        nw = max(16.0, img_pt.x() - x1)
        nh = max(16.0, img_pt.y() - y1)
        if not keep_ratio:
            ratio = float(g.get("natural_ratio") or 0.0)
            if ratio > 0.01:
                nh = max(16.0, nw / ratio)
        g["w"] = round(nw, 1)
        g["h"] = round(nh, 1)
    elif kind == "callout":
        g["tx"] = img_pt.x()
        g["ty"] = img_pt.y()


class _EditorCanvas(QWidget):
    """Custom zoomed/panned QWidget canvas painting image, blurs, crop, and vector marks."""

    state_committed = Signal()
    selection_changed = Signal(str)
    zoom_changed = Signal(float)

    def __init__(self, editor: "ScreenshotEditorPane", parent: QWidget | None = None):
        super().__init__(parent)
        self.editor = editor
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(220, 180)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

        self._image = QImage()
        self._zoom = 1.0
        self._auto_fit = True
        self._pan = QPointF(24, 24)
        self._active_tool = "select"
        self._color = "#FF3B30"
        self._fill_color = ""
        self._opacity = 100
        self._thickness = 3
        self._line_style = "solid"
        self._arrow_style = "end"
        self._font_size = 14
        self._bold = True
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")
        self._text_bg = self._colors["ed_text_bg_default"]

        self._selected_id: str = ""
        self._selected_ids: set[str] = set()
        self._dragging = False
        self._drag_mode = ""
        self._drag_start_view = QPointF()
        self._drag_start_img = QPointF()
        self._drag_start_pan = QPointF()
        self._move_snapshots: dict[str, dict[str, Any]] = {}
        self._resize_snapshot: dict[str, Any] | None = None
        self._crop_snapshot: dict[str, Any] | None = None
        self._drag_undo_marks: list[dict[str, Any]] | None = None
        self._drag_undo_crop: dict[str, float] | None = None
        self._temp_mark: dict[str, Any] | None = None
        self._polygon_pts: list[list[float]] = []
        self._marquee_rect_view: QRectF | None = None
        self._marquee_base_ids: set[str] = set()
        self._last_cursor_view: QPointF = QPointF()
        self._live_dim_text: str = ""

    def apply_theme(self, eff: str, colors: dict[str, str] | None = None) -> None:
        old_default_bg = self._colors.get("ed_text_bg_default", "#181818").upper()
        self._eff_theme = "light" if eff == "light" else "dark"
        self._colors = colors or theme_colors(self._eff_theme)
        if (self._text_bg or "").upper() == old_default_bg:
            self._text_bg = self._colors["ed_text_bg_default"]
        self.update()

    def _restore_tool_cursor(self) -> None:
        tool = self._active_tool
        if tool == "pan":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif tool == "zoom":
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        elif tool == "select":
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def _abort_active_drag(self) -> None:
        """Safely cancel any in-flight drag on focus loss/hide, restoring pre-drag geometry."""
        if not self._dragging and self._temp_mark is None:
            return
        mode = self._drag_mode
        if mode == "move" and self._move_snapshots:
            for mid, snap in self._move_snapshots.items():
                cur = self.editor.find_mark(mid)
                if cur is not None:
                    cur["geometry"] = copy.deepcopy(snap["geometry"])
        elif mode == "resize" and self._resize_snapshot is not None:
            cur = self.editor.find_mark(str(self._resize_snapshot.get("id") or ""))
            if cur is not None:
                cur["geometry"] = copy.deepcopy(self._resize_snapshot["geometry"])
        elif mode == "crop":
            self.editor._crop = copy.deepcopy(self._crop_snapshot)
        elif mode == "draw":
            self._temp_mark = None
        self._dragging = False
        self._drag_mode = ""
        self._move_snapshots.clear()
        self._resize_snapshot = None
        self._crop_snapshot = None
        self._drag_undo_marks = None
        self._drag_undo_crop = None
        self._marquee_rect_view = None
        self._marquee_base_ids.clear()
        self._live_dim_text = ""
        self._restore_tool_cursor()
        self.update()

    def set_image(self, image_path: Path) -> None:
        self._image = QImage(str(image_path)).convertToFormat(QImage.Format.Format_ARGB32)
        self._selected_id = ""
        self._selected_ids.clear()
        self._polygon_pts.clear()
        self._temp_mark = None
        self.fit_to_view()

    def fit_to_view(self) -> None:
        self._auto_fit = True
        if self._image.isNull() or self.width() < 20 or self.height() < 20:
            self._zoom = 1.0
            self._pan = QPointF(20, 20)
            self.update()
            return
        sx = (self.width() - 28) / max(1, self._image.width())
        sy = (self.height() - 28) / max(1, self._image.height())
        self._zoom = max(0.1, min(16.0, min(sx, sy)))
        dw = self._image.width() * self._zoom
        dh = self._image.height() * self._zoom
        self._pan = QPointF((self.width() - dw) / 2.0, (self.height() - dh) / 2.0)
        self.zoom_changed.emit(self._zoom)
        self.update()

    def set_zoom(self, factor: float, anchor_view: QPointF | None = None, *, manual: bool = True) -> None:
        if manual:
            self._auto_fit = False
        old_z = self._zoom
        new_z = max(0.1, min(16.0, factor))
        if anchor_view is None:
            anchor_view = QPointF(self.width() / 2.0, self.height() / 2.0)
        img_pt = self.to_img(anchor_view)
        self._zoom = new_z
        self._pan = QPointF(anchor_view.x() - img_pt.x() * new_z, anchor_view.y() - img_pt.y() * new_z)
        if old_z != new_z:
            self.zoom_changed.emit(new_z)
        self.update()

    def to_img(self, view_pt: QPointF) -> QPointF:
        return QPointF((view_pt.x() - self._pan.x()) / self._zoom, (view_pt.y() - self._pan.y()) / self._zoom)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._image.isNull() and self._auto_fit:
            QTimer.singleShot(0, self.fit_to_view)

    def resizeEvent(self, event) -> None:  # noqa: N802
        if not self._image.isNull() and self._auto_fit:
            self.fit_to_view()
        super().resizeEvent(event)

    def _hit_resize_handle(self, mark: dict[str, Any], img_pt: QPointF) -> bool:
        if (mark.get("style") or {}).get("locked"):
            return False
        kind = mark.get("kind")
        if kind in ("rect", "ellipse", "blur", "image"):
            handle = mark_bounds(mark).bottomRight()
        elif kind in ("line", "arrow", "measure"):
            g = mark.get("geometry") or {}
            handle = QPointF(float(g.get("x2", 0)), float(g.get("y2", 0)))
        elif kind == "callout":
            g = mark.get("geometry") or {}
            handle = QPointF(float(g.get("tx", 0)), float(g.get("ty", 0)))
        else:
            return False
        tol = 10.0 / max(0.2, self._zoom)
        return math.hypot(img_pt.x() - handle.x(), img_pt.y() - handle.y()) <= tol

    def _hit_mark(self, img_pt: QPointF) -> dict[str, Any] | None:
        tol = 7.0 / max(0.2, self._zoom)
        for m in reversed(self.editor._marks):
            if (m.get("style") or {}).get("hidden"):
                continue
            b = mark_bounds(m).adjusted(-tol, -tol, tol, tol)
            if b.contains(img_pt):
                return m
        return None

    def _select_with_group(self, mark: dict[str, Any] | None, *, additive: bool = False) -> None:
        if mark is None:
            if not additive:
                self._selected_id = ""
                self._selected_ids.clear()
                self.selection_changed.emit("")
            return
        gid = str((mark.get("style") or {}).get("group_id") or "")
        members = (
            {m["id"] for m in self.editor._marks if str((m.get("style") or {}).get("group_id") or "") == gid}
            if gid
            else {mark["id"]}
        )
        if additive:
            self._selected_ids.symmetric_difference_update(members)
            if mark["id"] in self._selected_ids:
                self._selected_id = mark["id"]
            else:
                self._selected_id = next(iter(self._selected_ids), "")
        else:
            self._selected_ids = set(members)
            self._selected_id = mark["id"]
        self.selection_changed.emit(self._selected_id)

    def paintEvent(self, event) -> None:  # noqa: N802
        c = self._colors
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(c["ed_canvas_bg"]))
        if self._image.isNull():
            p.setPen(QColor(c["ed_canvas_empty_fg"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No image loaded.")
            p.end()
            return

        p.save()
        p.translate(self._pan)
        p.scale(self._zoom, self._zoom)

        work = self._image
        visible_blurs = [
            m
            for m in self.editor._marks
            if m.get("kind") == "blur" and not (m.get("style") or {}).get("hidden")
        ]
        if visible_blurs:
            work = self._image.copy()
            for m in visible_blurs:
                g = m.get("geometry") or {}
                apply_pixelate_blur(
                    work,
                    QRectF(float(g.get("x", 0)), float(g.get("y", 0)), float(g.get("w", 0)), float(g.get("h", 0))).normalized(),
                )
        p.drawImage(0, 0, work)

        for m in self.editor._marks:
            draw_single_mark(p, m, selected=(m.get("id") in self._selected_ids))
        if self._temp_mark is not None:
            draw_single_mark(p, self._temp_mark, selected=False)

        if self._polygon_pts:
            pts = [QPointF(float(px), float(py)) for px, py in self._polygon_pts]
            p.setPen(QPen(QColor(self._color), float(self._thickness), Qt.PenStyle.DashLine))
            for i in range(len(pts) - 1):
                p.drawLine(pts[i], pts[i + 1])
            p.setBrush(QColor(self._color))
            for pt in pts:
                p.drawEllipse(pt, 4.0 / self._zoom, 4.0 / self._zoom)

        # Resize handle on single unlocked selection
        cur = self.editor.find_mark(self._selected_id)
        if cur and not (cur.get("style") or {}).get("locked") and not (cur.get("style") or {}).get("hidden"):
            kind = cur.get("kind")
            handle = None
            if kind in ("rect", "ellipse", "blur", "image"):
                handle = mark_bounds(cur).bottomRight()
            elif kind in ("line", "arrow", "measure"):
                g = cur.get("geometry") or {}
                handle = QPointF(float(g.get("x2", 0)), float(g.get("y2", 0)))
            elif kind == "callout":
                g = cur.get("geometry") or {}
                handle = QPointF(float(g.get("tx", 0)), float(g.get("ty", 0)))
            if handle is not None:
                sz = 8.0 / max(0.2, self._zoom)
                p.setBrush(QColor(c["ed_handle_bg"]))
                p.setPen(QPen(QColor(c["ed_handle_border"]), 1.6 / max(0.2, self._zoom)))
                p.drawRect(QRectF(handle.x() - sz / 2, handle.y() - sz / 2, sz, sz))

        crop = self.editor._crop
        if crop and float(crop.get("w", 0)) > 2 and float(crop.get("h", 0)) > 2:
            cr = QRectF(float(crop["x"]), float(crop["y"]), float(crop["w"]), float(crop["h"]))
            full = QRectF(0, 0, self._image.width(), self._image.height())
            dim = QColor(c["ed_crop_dim"])
            dim.setAlpha(145)
            p.fillRect(QRectF(full.left(), full.top(), full.width(), max(0, cr.top())), dim)
            p.fillRect(QRectF(full.left(), cr.bottom(), full.width(), max(0, full.bottom() - cr.bottom())), dim)
            p.fillRect(QRectF(full.left(), cr.top(), max(0, cr.left()), cr.height()), dim)
            p.fillRect(QRectF(cr.right(), cr.top(), max(0, full.right() - cr.right()), cr.height()), dim)
            p.setPen(QPen(QColor(c["ed_crop_border"]), max(2.0, 2.0 / self._zoom), Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(cr)
        p.restore()

        # Rubber-band marquee selection overlay (view coordinates)
        if self._marquee_rect_view is not None and (
            self._marquee_rect_view.width() >= 1 or self._marquee_rect_view.height() >= 1
        ):
            accent = QColor(c["ed_sel_accent"])
            fill = QColor(accent)
            fill.setAlpha(42)
            p.setPen(QPen(accent, 1.4, Qt.PenStyle.DashLine))
            p.setBrush(fill)
            p.drawRect(self._marquee_rect_view)

        # Live pixel dimension readout pill near cursor during box/crop/measure drag
        if self._live_dim_text:
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(self._live_dim_text)
            th = fm.height()
            pw, ph = tw + 14, th + 6
            px = min(max(6.0, self._last_cursor_view.x() + 14.0), max(6.0, self.width() - pw - 6.0))
            py = min(max(6.0, self._last_cursor_view.y() + 18.0), max(6.0, self.height() - ph - 6.0))
            pill_rect = QRectF(px, py, pw, ph)
            pill_bg = QColor(c["ed_preview_pill_bg"])
            pill_bg.setAlpha(235)
            p.setPen(QPen(QColor(c["ed_sel_accent"]), 1.0))
            p.setBrush(pill_bg)
            p.drawRoundedRect(pill_rect, 4.0, 4.0)
            p.setPen(QColor(c["ed_preview_pill_fg"]))
            p.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, self._live_dim_text)
        p.end()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and (mime.hasImage() or mime.hasUrls()):
            if mime.hasImage() or any(
                Path(u.toLocalFile()).suffix.lower() in _OVERLAY_IMAGE_EXTS
                for u in mime.urls()
                if u.isLocalFile()
            ):
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is None or self._image.isNull():
            event.ignore()
            return
        ipt = self.to_img(event.position())
        added = 0
        if mime.hasUrls():
            for u in mime.urls():
                if not u.isLocalFile():
                    continue
                p = Path(u.toLocalFile())
                if p.is_file() and p.suffix.lower() in _OVERLAY_IMAGE_EXTS:
                    if self.editor.import_image_file(p, center_img_pt=ipt):
                        ipt = QPointF(ipt.x() + 24, ipt.y() + 24)
                        added += 1
        elif mime.hasImage():
            qimg = mime.imageData()
            if isinstance(qimg, QImage) and not qimg.isNull():
                if self.editor.import_image_from_qimage(qimg, center_img_pt=ipt):
                    added += 1
        if added:
            event.acceptProposedAction()
        else:
            event.ignore()

    def _on_context_menu(self, pos) -> None:
        if self._active_tool == "zoom":
            return
        ipt = self.to_img(QPointF(pos))
        hit = self._hit_mark(ipt)
        if hit and hit["id"] not in self._selected_ids:
            self._select_with_group(hit, additive=False)
            self.update()
        self.editor.show_canvas_context_menu(self.mapToGlobal(pos))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.setFocus()
        vpt = event.position()
        ipt = self.to_img(vpt)

        if event.button() == Qt.MouseButton.MiddleButton or self._active_tool == "pan":
            self._dragging = True
            self._drag_mode = "pan"
            self._drag_start_view = vpt
            self._drag_start_pan = QPointF(self._pan)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return

        if self._active_tool == "zoom" and not self._image.isNull():
            if event.button() == Qt.MouseButton.RightButton or (
                event.button() == Qt.MouseButton.LeftButton
                and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            ):
                self.set_zoom(self._zoom / 1.35, vpt)
            elif event.button() == Qt.MouseButton.LeftButton:
                self.set_zoom(self._zoom * 1.35, vpt)
            if self.editor._zoom_oneshot:
                self.editor._zoom_oneshot = False
                self.editor.set_tool(self.editor._prev_tool or "select")
            return

        if event.button() != Qt.MouseButton.LeftButton or self._image.isNull():
            return

        tool = self._active_tool
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)

        if tool == "select":
            cur = self.editor.find_mark(self._selected_id)
            if cur and self._hit_resize_handle(cur, ipt):
                self.editor._flush_nudge_undo()
                self._drag_undo_marks = copy.deepcopy(self.editor._marks)
                self._drag_undo_crop = copy.deepcopy(self.editor._crop)
                self._dragging = True
                self._drag_mode = "resize"
                self._drag_start_img = ipt
                self._resize_snapshot = copy.deepcopy(cur)
                return
            hit = self._hit_mark(ipt)
            if hit:
                if shift:
                    self._select_with_group(hit, additive=True)
                elif hit["id"] not in self._selected_ids:
                    self._select_with_group(hit, additive=False)
                # Only start dragging unlocked selected marks
                unlocked = [
                    m for m in self.editor._marks
                    if m["id"] in self._selected_ids and not (m.get("style") or {}).get("locked")
                ]
                if unlocked and not shift:
                    self.editor._flush_nudge_undo()
                    self._drag_undo_marks = copy.deepcopy(self.editor._marks)
                    self._drag_undo_crop = copy.deepcopy(self.editor._crop)
                    self._dragging = True
                    self._drag_mode = "move"
                    self._drag_start_img = ipt
                    self._move_snapshots = {m["id"]: copy.deepcopy(m) for m in unlocked}
            else:
                self._dragging = True
                self._drag_mode = "marquee"
                self._drag_start_view = vpt
                self._drag_start_img = ipt
                self._marquee_base_ids = set(self._selected_ids) if shift else set()
                self._marquee_rect_view = QRectF(vpt, vpt)
            self.update()
            return

        if tool == "polygon":
            self._polygon_pts.append([ipt.x(), ipt.y()])
            self.update()
            return

        if tool == "pointer":
            self.editor.push_undo()
            mark = self.editor.new_mark_dict(
                "pointer",
                {"x": round(ipt.x(), 1), "y": round(ipt.y(), 1)},
                color=self._color,
                width=self._thickness,
            )
            self.editor._marks.append(mark)
            self._select_with_group(mark)
            self.state_committed.emit()
            self.update()
            return

        if tool == "text":
            from app.ui.dialog_base import ask_text

            txt, ok = ask_text(self, "Add Text Mark", "Text label", icon_name="type", confirm_text="Add")
            if not ok or not txt.strip():
                return
            self.editor.push_undo()
            mark = self.editor.new_mark_dict(
                "text",
                {"x": round(ipt.x(), 1), "y": round(ipt.y(), 1)},
                color=self._color,
                width=self._thickness,
                text_content=txt.strip(),
            )
            self.editor._marks.append(mark)
            self._select_with_group(mark)
            self.state_committed.emit()
            self.update()
            return

        if tool == "crop":
            self.editor._flush_nudge_undo()
            self._drag_undo_marks = copy.deepcopy(self.editor._marks)
            self._drag_undo_crop = copy.deepcopy(self.editor._crop)
            self._dragging = True
            self._drag_mode = "crop"
            self._drag_start_img = ipt
            self._crop_snapshot = copy.deepcopy(self.editor._crop)
            self.editor._crop = {"x": ipt.x(), "y": ipt.y(), "w": 1.0, "h": 1.0}
            self.update()
            return

        # Shape/stroke/callout/measure drag tools
        self._dragging = True
        self._drag_mode = "draw"
        self._drag_start_img = ipt
        if tool in ("rect", "ellipse", "blur"):
            geom = {"x": ipt.x(), "y": ipt.y(), "w": 1.0, "h": 1.0}
        elif tool in ("line", "arrow", "measure"):
            geom = {"x1": ipt.x(), "y1": ipt.y(), "x2": ipt.x(), "y2": ipt.y()}
        elif tool == "callout":
            geom = {"px": ipt.x(), "py": ipt.y(), "tx": ipt.x() + 48.0, "ty": ipt.y() - 28.0}
        else:  # freehand / highlighter
            geom = {"points": [[ipt.x(), ipt.y()]]}
        self._temp_mark = self.editor.new_mark_dict(
            tool,
            geom,
            color=self._color,
            width=self._thickness,
            text_content="Callout" if tool == "callout" else "",
            assign_number=False,
        )
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._dragging:
            return
        vpt = event.position()
        ipt = self.to_img(vpt)
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._last_cursor_view = vpt

        if self._drag_mode == "pan":
            self._auto_fit = False
            self._pan = self._drag_start_pan + (vpt - self._drag_start_view)
            self.update()
            return

        if self._drag_mode == "marquee":
            self._marquee_rect_view = QRectF(self._drag_start_view, vpt).normalized()
            self.update()
            return

        if self._drag_mode == "move" and self._move_snapshots:
            dx = ipt.x() - self._drag_start_img.x()
            dy = ipt.y() - self._drag_start_img.y()
            for mid, snap in self._move_snapshots.items():
                cur = self.editor.find_mark(mid)
                if cur:
                    cur["geometry"] = copy.deepcopy(snap["geometry"])
                    _translate_mark(cur, dx, dy)
            self.update()
            return

        if self._drag_mode == "resize":
            cur = self.editor.find_mark(self._selected_id)
            if cur:
                _resize_mark(cur, ipt, keep_ratio=shift)
                self.update()
            return

        if self._drag_mode == "crop":
            x1, y1 = self._drag_start_img.x(), self._drag_start_img.y()
            self.editor._crop = {
                "x": round(min(x1, ipt.x()), 1),
                "y": round(min(y1, ipt.y()), 1),
                "w": round(abs(ipt.x() - x1), 1),
                "h": round(abs(ipt.y() - y1), 1),
            }
            self._live_dim_text = _format_drag_dimension("crop", None, self.editor._crop)
            self.update()
            return

        if self._drag_mode == "draw" and self._temp_mark:
            kind = self._temp_mark["kind"]
            g = self._temp_mark["geometry"]
            if kind in ("rect", "ellipse", "blur"):
                x1, y1 = self._drag_start_img.x(), self._drag_start_img.y()
                if shift:
                    rx, ry, rw, rh = _constrain_rect_shift(x1, y1, ipt.x(), ipt.y())
                else:
                    rx, ry, rw, rh = min(x1, ipt.x()), min(y1, ipt.y()), abs(ipt.x() - x1), abs(ipt.y() - y1)
                g["x"], g["y"], g["w"], g["h"] = rx, ry, rw, rh
            elif kind in ("line", "arrow", "measure"):
                x2, y2 = (
                    _constrain_line_shift(g["x1"], g["y1"], ipt.x(), ipt.y())
                    if shift
                    else (ipt.x(), ipt.y())
                )
                g["x2"], g["y2"] = x2, y2
            elif kind == "callout":
                g["tx"] = ipt.x()
                g["ty"] = ipt.y()
            else:
                g["points"].append([ipt.x(), ipt.y()])
            self._live_dim_text = _format_drag_dimension("draw", self._temp_mark, None)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._dragging:
            return
        mode = self._drag_mode
        move_snaps = dict(self._move_snapshots)
        resize_snap = self._resize_snapshot
        crop_snap = self._crop_snapshot
        undo_marks = self._drag_undo_marks
        undo_crop = self._drag_undo_crop
        marquee_rect = self._marquee_rect_view
        marquee_base = set(self._marquee_base_ids)
        self._dragging = False
        self._drag_mode = ""
        self._move_snapshots.clear()
        self._resize_snapshot = None
        self._crop_snapshot = None
        self._drag_undo_marks = None
        self._drag_undo_crop = None
        self._marquee_rect_view = None
        self._marquee_base_ids.clear()
        self._live_dim_text = ""
        if mode == "pan":
            self._restore_tool_cursor()
            return
        if mode == "marquee":
            if marquee_rect is not None and (marquee_rect.width() >= 5 or marquee_rect.height() >= 5):
                img_rect = QRectF(
                    self.to_img(marquee_rect.topLeft()),
                    self.to_img(marquee_rect.bottomRight()),
                ).normalized()
                hit_ids = set(marquee_base)
                for m in self.editor._marks:
                    st = m.get("style") or {}
                    if st.get("locked") or st.get("hidden"):
                        continue
                    mb = mark_bounds(m).normalized()
                    # Pad zero-width/zero-height lines slightly so intersection succeeds cleanly
                    if mb.width() < 1.0 or mb.height() < 1.0:
                        mb = mb.adjusted(-0.5, -0.5, 0.5, 0.5)
                    if mb.intersects(img_rect):
                        hit_ids.add(m["id"])
                self._selected_ids = hit_ids
                self._selected_id = next(
                    (m["id"] for m in reversed(self.editor._marks) if m["id"] in hit_ids),
                    "",
                )
                self.selection_changed.emit(self._selected_id)
            elif not marquee_base:
                self._select_with_group(None)
            self.update()
            return
        if mode == "move":
            changed = any(
                (cur := self.editor.find_mark(mid)) is not None and cur.get("geometry") != snap.get("geometry")
                for mid, snap in move_snaps.items()
            )
            if changed and undo_marks is not None:
                self.editor._push_undo_entry(undo_marks, undo_crop)
                self.state_committed.emit()
            return
        if mode == "resize":
            cur = self.editor.find_mark(str(resize_snap.get("id") or "")) if resize_snap else None
            changed = bool(cur is not None and resize_snap is not None and cur.get("geometry") != resize_snap.get("geometry"))
            if changed and undo_marks is not None:
                self.editor._push_undo_entry(undo_marks, undo_crop)
                self.state_committed.emit()
            return
        if mode == "crop":
            c = self.editor._crop
            if c and (c["w"] < 6 or c["h"] < 6):
                # Tiny zero-drag click restores prior crop rather than pushing a no-op or erasing it
                self.editor._crop = copy.deepcopy(crop_snap)
            if self.editor._crop != crop_snap and undo_marks is not None:
                self.editor._push_undo_entry(undo_marks, undo_crop)
                self.state_committed.emit()
            self.editor._refresh_options_bar()
            self.update()
            return
        if mode == "draw" and self._temp_mark:
            mark = self._temp_mark
            self._temp_mark = None
            kind = mark["kind"]
            b = mark_bounds(mark)
            if kind == "callout":
                from app.ui.dialog_base import ask_text

                txt, ok = ask_text(self, "Callout Text", "Label for callout", icon_name="message-square", confirm_text="Add")
                if not ok or not txt.strip():
                    self.update()
                    return
                mark["text_content"] = txt.strip()
            if kind == "callout" or b.width() >= 4 or b.height() >= 4 or len((mark["geometry"].get("points") or [])) >= 2:
                self.editor.push_undo()
                mark["number_index"] = self.editor.next_number()
                self.editor._marks.append(mark)
                self._select_with_group(mark)
                self.state_committed.emit()
            self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._active_tool == "polygon" and len(self._polygon_pts) >= 3:
            self.finish_polygon()
            return
        if (
            self._active_tool == "select"
            and event.button() == Qt.MouseButton.LeftButton
            and not self._image.isNull()
        ):
            hit = self._hit_mark(self.to_img(event.position()))
            if hit and hit.get("kind") in ("text", "callout"):
                if not (hit.get("style") or {}).get("locked"):
                    self.editor.edit_mark_text(hit["id"])
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def finish_polygon(self) -> None:
        if len(self._polygon_pts) < 3:
            self._polygon_pts.clear()
            self.update()
            return
        pts = list(self._polygon_pts)
        self._polygon_pts.clear()
        self.editor.push_undo()
        mark = self.editor.new_mark_dict(
            "polygon",
            {"points": pts},
            color=self._color,
            width=self._thickness,
        )
        self.editor._marks.append(mark)
        self._select_with_group(mark)
        self.state_committed.emit()
        self.update()

    def event(self, ev: QEvent) -> bool:  # noqa: N802
        if ev.type() == QEvent.Type.NativeGesture and isinstance(ev, QNativeGestureEvent):
            if ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                self.set_zoom(self._zoom * (1.0 + float(ev.value())), ev.position())
                ev.accept()
                return True
        return super().event(ev)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            factor = 1.15 if delta > 0 else (1.0 / 1.15)
            self.set_zoom(self._zoom * factor, event.position())
            event.accept()
            return
        self._auto_fit = False
        pd = event.pixelDelta()
        if not pd.isNull():
            self._pan += QPointF(pd.x(), pd.y())
        else:
            ad = event.angleDelta()
            self._pan += QPointF(ad.x() / 4.0, ad.y() / 4.0)
        self.update()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        mods = event.modifiers()
        ctrl_only = bool(mods & Qt.KeyboardModifier.ControlModifier) and not (
            mods & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier)
        )
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._polygon_pts:
            self.finish_polygon()
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self.editor.handle_escape()
            event.accept()
            return
        if ctrl_only and key == Qt.Key.Key_A:
            self.editor.select_all_marks()
            event.accept()
            return
        if ctrl_only and key == Qt.Key.Key_S:
            self.editor.flush_all()
            event.accept()
            return
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and not (
            mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
        ):
            self.editor.delete_selected_mark()
            event.accept()
            return
        # Arrow keys nudge selected unlocked mark(s) (1 px, Shift+Arrow = 10 px)
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            step = 10.0 if (mods & Qt.KeyboardModifier.ShiftModifier) else 1.0
            dx = -step if key == Qt.Key.Key_Left else (step if key == Qt.Key.Key_Right else 0.0)
            dy = -step if key == Qt.Key.Key_Up else (step if key == Qt.Key.Key_Down else 0.0)
            if self.editor.nudge_selected(dx, dy):
                event.accept()
                return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._abort_active_drag()
        super().focusOutEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._abort_active_drag()
        super().hideEvent(event)


def _format_drag_dimension(
    mode: str,
    temp_mark: dict[str, Any] | None,
    crop: dict[str, float] | None,
) -> str:
    """Format exact image-pixel size/length readout for live drag pills."""
    if mode == "crop" and crop is not None:
        return f"{int(round(float(crop.get('w', 0))))} × {int(round(float(crop.get('h', 0))))} px"
    if mode == "draw" and temp_mark is not None:
        kind = temp_mark.get("kind")
        g = temp_mark.get("geometry") or {}
        if kind in ("rect", "ellipse", "blur"):
            return f"{int(round(float(g.get('w', 0))))} × {int(round(float(g.get('h', 0))))} px"
        if kind == "measure":
            dx = float(g.get("x2", 0)) - float(g.get("x1", 0))
            dy = float(g.get("y2", 0)) - float(g.get("y1", 0))
            return f"{int(round(math.hypot(dx, dy)))} px"
    return ""


def _v_sep(color_hex: str = "#2B2B2B") -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.VLine)
    f.setStyleSheet(f"color: {color_hex};")
    return f


def _h_sep(color_hex: str = "#2B2B2B") -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setStyleSheet(f"color: {color_hex};")
    return f


_log = logging.getLogger(__name__)


class _MarkRowWidget(QWidget):
    """Row widget whose decorative labels pass clicks/drags through while buttons remain clickable."""

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        event.ignore()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        event.ignore()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        event.ignore()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        event.ignore()


class _MarksListWidget(QListWidget):
    """Marks list supporting drag-to-reorder z-order with a 2px insertion line."""

    row_reordered = Signal(list, int)  # (dragged_mark_ids, insert_row)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._drop_insert_row = -1
        self._accent_color = theme_colors("dark")["ed_sel_accent"]
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)

    def set_accent_color(self, hex_color: str) -> None:
        self._accent_color = hex_color
        self.viewport().update()

    def _compute_insert_row(self, y: float) -> int:
        n = self.count()
        for i in range(n):
            r = self.visualItemRect(self.item(i))
            if y < r.center().y():
                return i
        return n

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.source() is not self:
            event.ignore()
            return
        self._drop_insert_row = self._compute_insert_row(event.position().y())
        self.viewport().update()
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._drop_insert_row = -1
        self.viewport().update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if event.source() is not self:
            self._drop_insert_row = -1
            self.viewport().update()
            event.ignore()
            return
        insert_row = self._compute_insert_row(event.position().y())
        dragged_ids = [
            str(it.data(Qt.ItemDataRole.UserRole))
            for it in sorted(self.selectedItems(), key=lambda x: self.row(x))
            if it.data(Qt.ItemDataRole.UserRole)
        ]
        if not dragged_ids and self.currentItem() is not None:
            mid = self.currentItem().data(Qt.ItemDataRole.UserRole)
            if mid:
                dragged_ids = [str(mid)]
        self._drop_insert_row = -1
        self.viewport().update()
        event.accept()
        if dragged_ids:
            self.row_reordered.emit(dragged_ids, insert_row)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if 0 <= self._drop_insert_row <= self.count() and self.count() > 0:
            if self._drop_insert_row < self.count():
                y = float(self.visualItemRect(self.item(self._drop_insert_row)).top())
            else:
                y = float(self.visualItemRect(self.item(self.count() - 1)).bottom())
            y = max(1.0, min(float(self.viewport().height() - 2), y))
            p = QPainter(self.viewport())
            p.setPen(QPen(QColor(self._accent_color), 2.0))
            p.drawLine(4, int(round(y)), max(4, self.viewport().width() - 4), int(round(y)))
            p.end()


class ScreenshotEditorPane(QWidget):
    """Non-destructive Screenshot & Image Editor inside the app window (CorelDRAW 2022 layout)."""

    closed = Signal()
    state_saved = Signal(str, str)
    save_state_changed = Signal(str, str)  # ("saving" | "saved" | "error", message)
    side_panel_state_changed = Signal(bool, int)
    status_hint = Signal(str)

    def __init__(
        self,
        store: DataStore,
        *,
        recent_colors: list[str] | None = None,
        media_dir: Path | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.media_dir: Path | None = Path(media_dir) if media_dir is not None else (
            Path(store.db_path).parent.parent / "media" if getattr(store, "db_path", None) else None
        )
        self._recent_colors = recent_colors if recent_colors is not None else []
        self._owner_kind = "screenshot"
        self._owner_id = ""
        self._source_path = Path()
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")
        self._seps: list[QFrame] = []
        self._quick_action_btns: list[tuple[str, QPushButton]] = []
        self._mark_action_btns: list[tuple[str, QPushButton]] = []
        self._zoom_btns: list[tuple[str, QPushButton]] = []
        self._marks: list[dict[str, Any]] = []
        self._crop: dict[str, float] | None = None
        self._undo_stack: list[tuple[list[dict[str, Any]], dict[str, float] | None]] = []
        self._redo_stack: list[tuple[list[dict[str, Any]], dict[str, float] | None]] = []
        self._redo_sel_stack: list[tuple[str, set[str]]] = []
        self._clipboard_mark: dict[str, Any] | None = None
        self._clipboard_marks: list[dict[str, Any]] = []
        self._loading_mark = False
        self._loading_item_meta = False
        self._item_meta_dirty = False
        self._marks_dirty = False
        self._save_state = "saved"
        self._save_error_msg = ""
        self._syncing_list_selection = False
        self._prev_tool = "rect"
        self._zoom_oneshot = False
        self._shortcut_overrides: dict[str, str] = {}
        self._meta_timer = QTimer(self)
        self._meta_timer.setSingleShot(True)
        self._meta_timer.setInterval(400)
        self._meta_timer.timeout.connect(self.flush_meta)
        self._nudge_burst_active = False
        self._nudge_timer = QTimer(self)
        self._nudge_timer.setSingleShot(True)
        self._nudge_timer.setInterval(450)
        self._nudge_timer.timeout.connect(self._flush_nudge_undo)

        self._build_ui()

    def set_store(self, store: DataStore) -> None:
        self.store = store

    def _tool_sc_text(self, tool_key: str) -> str:
        from app.ui.shortcuts import effective_shortcut

        sid = TOOL_SHORTCUT_IDS.get(tool_key, "")
        return effective_shortcut(sid, self._shortcut_overrides) if sid else ""

    def set_shortcut_labels(self, overrides: dict[str, str] | None = None) -> None:
        from app.ui.shortcuts import effective_shortcut

        self._shortcut_overrides = dict(overrides or {})
        labels_map = dict(TOOLS)
        for key, btn in self._tool_buttons.items():
            sc = self._tool_sc_text(key)
            tip_sc = f" ({sc})" if sc else ""
            hint = TOOL_HINT_MAP.get(key, "")
            btn.setToolTip(f"{labels_map.get(key, key)}{tip_sc}\n{hint}")
        fit_sc = effective_shortcut("ed_zoom_fit", self._shortcut_overrides)
        self.btn_z_fit.setText("")
        self.btn_z_fit.setToolTip(f"Fit whole image to canvas ({fit_sc or 'Ctrl+0'})")
        self._refresh_active_tool_badge()

    def _refresh_active_tool_badge(self) -> None:
        key = self.canvas._active_tool
        label = dict(TOOLS).get(key, key.title())
        sc = self._tool_sc_text(key)
        txt = f"{label} ({sc})" if sc else label
        self.active_tool_badge.setText("")
        self.active_tool_badge.setIcon(
            lucide_icon(TOOL_ICON_MAP.get(key, "square"), color=self._colors["ed_active_tool_fg"], size=15)
        )
        self.active_tool_badge.setFixedSize(30, 26)
        self.active_tool_badge.setToolTip(f"{txt}\n{TOOL_HINT_MAP.get(key, '')}\n(Space toggles Select / last tool)")
        short_hint = TOOL_HINT_MAP.get(key, "").split("·")[0].strip()
        self.status_hint.emit(f"{txt}  ·  {short_hint}  ·  {len(self._marks)}")

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- TOP SINGLE LABELLED OPTIONS BAR ----
        top_scroll = QScrollArea()
        top_scroll.setWidgetResizable(True)
        top_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        top_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        top_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        top_scroll.setFixedHeight(40)
        top_scroll.setMinimumWidth(0)
        top_holder = QWidget()
        top_holder.setObjectName("edOptionsBar")
        self.top_holder = top_holder
        top_bar = QHBoxLayout(top_holder)
        top_bar.setContentsMargins(8, 5, 8, 5)
        top_bar.setSpacing(6)

        self.active_tool_badge = QPushButton()
        self.active_tool_badge.setFixedSize(30, 26)
        self.active_tool_badge.setToolTip("Active tool (Space toggles Select / last tool)")
        self.active_tool_badge.clicked.connect(self.toggle_select_tool)
        top_bar.addWidget(self.active_tool_badge)

        # Colour swatch (icon label instead of word)
        self.color_lbl = QLabel()
        self.color_lbl.setToolTip("Stroke / mark colour")
        self.color_btn = ColorSwatchButton(
            "#FF3B30", allow_none=False, recent_colors=self._recent_colors
        )
        self.color_btn.set_tooltip_prefix("Stroke colour")
        self.color_btn.color_changed.connect(self._on_color_changed)
        top_bar.addWidget(self.color_lbl)
        top_bar.addWidget(self.color_btn)

        # Thickness line-preview dropdown (self-explanatory line preview — no label text needed)
        self.thickness_lbl = QLabel()
        self.thickness_lbl.setFixedWidth(0)
        self.thickness_lbl.setVisible(False)
        self.thickness_btn = ThicknessDropdown(3)
        self.thickness_btn.thickness_changed.connect(self._on_thickness_changed)
        top_bar.addWidget(self.thickness_btn)

        # Fill colour (icon label)
        self.fill_lbl = QLabel()
        self.fill_lbl.setToolTip("Fill colour (optional)")
        self.fill_btn = ColorSwatchButton(
            "", allow_none=True, recent_colors=self._recent_colors
        )
        self.fill_btn.set_tooltip_prefix("Fill colour")
        self.fill_btn.color_changed.connect(self._on_fill_changed)
        top_bar.addWidget(self.fill_lbl)
        top_bar.addWidget(self.fill_btn)

        # Opacity % (icon label)
        self.opacity_lbl = QLabel()
        self.opacity_lbl.setToolTip("Opacity")
        self.opacity_combo = QComboBox()
        for pct in _OPACITY_OPTIONS:
            self.opacity_combo.addItem(f"{pct}%", pct)
        self.opacity_combo.setCurrentIndex(0)
        self.opacity_combo.setFixedWidth(64)
        self.opacity_combo.setToolTip("Mark opacity (%)")
        self.opacity_combo.currentIndexChanged.connect(self._on_opacity_changed)
        top_bar.addWidget(self.opacity_lbl)
        top_bar.addWidget(self.opacity_combo)

        # Line style (visual dashed/solid glyphs — no "Line:" text needed)
        self.line_style_lbl = QLabel()
        self.line_style_lbl.setFixedWidth(0)
        self.line_style_lbl.setVisible(False)
        self.line_style_combo = QComboBox()
        self.line_style_combo.addItem("───", "solid")
        self.line_style_combo.addItem("- - -", "dashed")
        self.line_style_combo.addItem("···", "dotted")
        self.line_style_combo.setFixedWidth(62)
        self.line_style_combo.setToolTip("Line style (Solid / Dashed / Dotted)")
        self.line_style_combo.currentIndexChanged.connect(self._on_line_style_changed)
        top_bar.addWidget(self.line_style_combo)

        # Arrowhead style (visual arrows — no "Arrow:" text needed)
        self.arrow_style_lbl = QLabel()
        self.arrow_style_lbl.setFixedWidth(0)
        self.arrow_style_lbl.setVisible(False)
        self.arrow_style_combo = QComboBox()
        self.arrow_style_combo.addItem("→", "end")
        self.arrow_style_combo.addItem("↔", "both")
        self.arrow_style_combo.addItem("—", "none")
        self.arrow_style_combo.setFixedWidth(52)
        self.arrow_style_combo.setToolTip("Arrowhead style (End / Both / None)")
        self.arrow_style_combo.currentIndexChanged.connect(self._on_arrow_style_changed)
        top_bar.addWidget(self.arrow_style_combo)

        # Text / Callout options (icon labels)
        self.font_size_lbl = QLabel()
        self.font_size_lbl.setToolTip("Text size (pt)")
        self.font_size_combo = QComboBox()
        for fs in _FONT_SIZE_OPTIONS:
            self.font_size_combo.addItem(f"{fs} pt", fs)
        self.font_size_combo.setCurrentText("14 pt")
        self.font_size_combo.setFixedWidth(64)
        self.font_size_combo.setToolTip("Text size (pt)")
        self.font_size_combo.currentIndexChanged.connect(self._on_font_size_changed)
        self.bold_btn = QPushButton("B")
        self.bold_btn.setObjectName("iconBtn")
        self.bold_btn.setCheckable(True)
        self.bold_btn.setChecked(True)
        self.bold_btn.setFixedSize(26, 26)
        self.bold_btn.setStyleSheet("font-weight: 800;")
        self.bold_btn.setToolTip("Bold text")
        self.bold_btn.toggled.connect(self._on_bold_toggled)
        self.text_bg_lbl = QLabel()
        self.text_bg_lbl.setToolTip("Text background colour")
        self.text_bg_btn = ColorSwatchButton(
            self._colors["ed_text_bg_default"], allow_none=True, recent_colors=self._recent_colors
        )
        self.text_bg_btn.set_tooltip_prefix("Text background")
        self.text_bg_btn.color_changed.connect(self._on_text_bg_changed)
        top_bar.addWidget(self.font_size_lbl)
        top_bar.addWidget(self.font_size_combo)
        top_bar.addWidget(self.bold_btn)
        top_bar.addWidget(self.text_bg_lbl)
        top_bar.addWidget(self.text_bg_btn)

        # Image overlay transform actions (visible only when an image layer is selected)
        self.rotate_img_btn = QPushButton()
        self.rotate_img_btn.setObjectName("iconBtn")
        self.rotate_img_btn.setFixedSize(26, 26)
        self.rotate_img_btn.setToolTip("Rotate selected image 90°")
        self.rotate_img_btn.clicked.connect(self.rotate_selected_image)
        self.flip_h_btn = QPushButton("⇆")
        self.flip_h_btn.setObjectName("iconBtn")
        self.flip_h_btn.setFixedSize(26, 26)
        self.flip_h_btn.setToolTip("Flip selected image horizontally")
        self.flip_h_btn.clicked.connect(lambda: self.flip_selected_image(horizontal=True))
        self.flip_v_btn = QPushButton("⇅")
        self.flip_v_btn.setObjectName("iconBtn")
        self.flip_v_btn.setFixedSize(26, 26)
        self.flip_v_btn.setToolTip("Flip selected image vertically")
        self.flip_v_btn.clicked.connect(lambda: self.flip_selected_image(horizontal=False))
        top_bar.addWidget(self.rotate_img_btn)
        top_bar.addWidget(self.flip_h_btn)
        top_bar.addWidget(self.flip_v_btn)

        # Clear Crop button (explicit text so it never looks like Close or Delete)
        self.clear_crop_btn = QPushButton("Clear Crop")
        self.clear_crop_btn.setToolTip("Remove the non-destructive crop box (keeps the full original image)")
        self.clear_crop_btn.clicked.connect(self.clear_crop)
        top_bar.addWidget(self.clear_crop_btn)

        top_bar.addStretch()

        # Import & paste extra images into the canvas
        self.import_img_btn = QPushButton()
        self.import_img_btn.setObjectName("iconBtn")
        self.import_img_btn.setIcon(lucide_icon("image-plus", size=14))
        self.import_img_btn.setFixedSize(26, 26)
        self.import_img_btn.setToolTip("Import image onto canvas… (or drag & drop)")
        self.import_img_btn.clicked.connect(self.import_image_dialog)
        self._quick_action_btns.append(("image-plus", self.import_img_btn))
        top_bar.addWidget(self.import_img_btn)

        self.paste_img_btn = QPushButton()
        self.paste_img_btn.setObjectName("iconBtn")
        self.paste_img_btn.setIcon(lucide_icon("clipboard-paste", size=14))
        self.paste_img_btn.setFixedSize(26, 26)
        self.paste_img_btn.setToolTip("Paste image or mark (Ctrl+V)")
        self.paste_img_btn.clicked.connect(self.paste_mark)
        self._quick_action_btns.append(("clipboard-paste", self.paste_img_btn))
        top_bar.addWidget(self.paste_img_btn)

        # Quick edit icons
        for ico, tip, fn in (
            ("undo-2", "Undo (Ctrl+Z)", self.undo),
            ("redo-2", "Redo (Ctrl+Y / Ctrl+Shift+Z)", self.redo),
            ("copy-plus", "Duplicate selected mark (Ctrl+D)", self.duplicate_selected_mark),
            ("trash", "Delete selected mark (Del)", self.delete_selected_mark),
        ):
            b = QPushButton()
            b.setObjectName("iconBtn")
            b.setIcon(lucide_icon(ico, size=14))
            b.setToolTip(tip)
            b.setFixedSize(26, 26)
            b.clicked.connect(fn)
            self._quick_action_btns.append((ico, b))
            top_bar.addWidget(b)

        self.toggle_side_btn = QPushButton()
        self.toggle_side_btn.setObjectName("iconBtn")
        self.toggle_side_btn.setCheckable(True)
        self.toggle_side_btn.setChecked(True)
        self.toggle_side_btn.setFixedSize(26, 26)
        self.toggle_side_btn.setToolTip("Hide marks & properties panel")
        self.toggle_side_btn.clicked.connect(self.set_side_panel_visible)
        top_bar.addWidget(self.toggle_side_btn)

        self.done_btn = QPushButton("Done")
        self.done_btn.setToolTip("Return to home layout (Esc)")
        self.done_btn.setObjectName("primaryBtn")
        self.done_btn.clicked.connect(self.close_editor)
        top_bar.addWidget(self.done_btn)

        top_scroll.setWidget(top_holder)
        outer.addWidget(top_scroll)

        # ---- BODY: Grouped left vertical toolbar | Centre canvas + bottom zoom bar | Right panel ----
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        toolbox_scroll = QScrollArea()
        toolbox_scroll.setWidgetResizable(True)
        toolbox_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        toolbox_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        toolbox_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        toolbox_scroll.setFixedWidth(44)
        toolbox_holder = QWidget()
        toolbox_holder.setObjectName("edToolbox")
        self.toolbox_holder = toolbox_holder
        toolbox_lay = QVBoxLayout(toolbox_holder)
        toolbox_lay.setContentsMargins(6, 6, 6, 6)
        toolbox_lay.setSpacing(3)

        self._tool_buttons: dict[str, QPushButton] = {}
        self._tool_sc_labels: dict[str, QLabel] = {}
        labels_map = dict(TOOLS)
        for gi, group in enumerate(TOOL_GROUPS):
            if gi > 0:
                sp = _h_sep(self._colors["ed_border"])
                self._seps.append(sp)
                toolbox_lay.addWidget(sp)
            for key in group:
                btn = QPushButton()
                btn.setObjectName("iconBtn")
                btn.setFixedSize(32, 28)
                btn.setIcon(lucide_icon(TOOL_ICON_MAP.get(key, "square"), size=16))
                btn.setIconSize(QSize(16, 16))
                btn.setCheckable(True)
                btn.setChecked(key == "select")
                btn.setToolTip(f"{labels_map[key]}\n{TOOL_HINT_MAP.get(key, '')}")
                btn.clicked.connect(lambda _c=False, k=key: self.set_tool(k))
                self._tool_buttons[key] = btn
                toolbox_lay.addWidget(btn)
        toolbox_lay.addStretch()
        toolbox_scroll.setWidget(toolbox_holder)
        body.addWidget(toolbox_scroll)

        # Centre column: Canvas on top, Zoom bar at the BOTTOM
        center_col = QWidget()
        center_lay = QVBoxLayout(center_col)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(0)

        self.canvas = _EditorCanvas(self)
        self.canvas.state_committed.connect(self._on_canvas_committed)
        self.canvas.selection_changed.connect(self._on_mark_selected)
        self.canvas.zoom_changed.connect(self._on_zoom_changed)
        center_lay.addWidget(self.canvas, 1)

        zoom_bar = QWidget()
        zoom_bar.setObjectName("edZoomBar")
        self.zoom_bar = zoom_bar
        zoom_bar.setFixedHeight(30)
        zl = QHBoxLayout(zoom_bar)
        zl.setContentsMargins(8, 2, 8, 2)
        zl.setSpacing(5)
        self.title_label = QLabel("IMAGE EDITOR")
        self.title_label.setObjectName("mutedLabel")
        self.title_label.setStyleSheet("font-size: 8pt;")
        zl.addWidget(self.title_label)
        zl.addStretch()
        btn_z_out = QPushButton()
        btn_z_out.setObjectName("iconBtn")
        btn_z_out.setToolTip("Zoom Out (F3 / Ctrl+-)")
        btn_z_out.setFixedSize(24, 24)
        btn_z_out.clicked.connect(lambda: self.canvas.set_zoom(self.canvas._zoom / 1.2))
        self._zoom_btns.append(("zoom-out", btn_z_out))
        self.zoom_lbl = QLabel("100%")
        self.zoom_lbl.setObjectName("mutedLabel")
        self.zoom_lbl.setMinimumWidth(42)
        self.zoom_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn_z_in = QPushButton()
        btn_z_in.setObjectName("iconBtn")
        btn_z_in.setToolTip("Zoom In (Ctrl++)")
        btn_z_in.setFixedSize(24, 24)
        btn_z_in.clicked.connect(lambda: self.canvas.set_zoom(self.canvas._zoom * 1.2))
        self._zoom_btns.append(("zoom-in", btn_z_in))
        btn_z_100 = QPushButton("1:1")
        btn_z_100.setObjectName("iconBtn")
        btn_z_100.setFixedHeight(24)
        btn_z_100.setStyleSheet("font-size: 8pt; padding: 0 6px;")
        btn_z_100.setToolTip("Actual pixel size (100%)")
        btn_z_100.clicked.connect(lambda: self.canvas.set_zoom(1.0))
        self.btn_z_fit = QPushButton()
        self.btn_z_fit.setObjectName("iconBtn")
        self.btn_z_fit.setFixedSize(24, 24)
        self.btn_z_fit.setToolTip("Fit whole image to canvas (F4 / Ctrl+0)")
        self.btn_z_fit.clicked.connect(lambda: self.canvas.fit_to_view())
        self._zoom_btns.append(("maximize-2", self.btn_z_fit))
        zl.addWidget(btn_z_out)
        zl.addWidget(self.zoom_lbl)
        zl.addWidget(btn_z_in)
        zl.addWidget(btn_z_100)
        zl.addWidget(self.btn_z_fit)
        center_lay.addWidget(zoom_bar)

        # Splitter: Centre | Right collapsible panel
        self.editor_split = QSplitter(Qt.Orientation.Horizontal)
        self.editor_split.setChildrenCollapsible(False)
        self.setMinimumWidth(0)
        self.editor_split.addWidget(center_col)

        self.side_panel = QWidget()
        self.side_panel.setObjectName("edSidePanel")
        self.side_panel.setMinimumWidth(230)
        self.side_panel.setMaximumWidth(350)
        sl = QVBoxLayout(self.side_panel)
        sl.setContentsMargins(8, 7, 8, 7)
        sl.setSpacing(4)

        self.item_hdr_label = QLabel()
        self.item_hdr_label.setVisible(False)

        self.item_title_edit = QLineEdit()
        self.item_title_edit.setPlaceholderText("Title…")
        self.item_title_edit.setToolTip("Title (saved automatically)")
        self.item_title_edit.textChanged.connect(self._mark_item_meta_dirty)
        sl.addWidget(self.item_title_edit)

        self.item_note_edit = QPlainTextEdit()
        self.item_note_edit.setMaximumHeight(70)
        self.item_note_edit.setPlaceholderText("Image note…")
        self.item_note_edit.setToolTip("Overall note (saved automatically)")
        self.item_note_edit.textChanged.connect(self._mark_item_meta_dirty)
        sl.addWidget(self.item_note_edit)

        self.item_saved_label = QLabel("")
        self.item_saved_label.setVisible(False)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(6)
        hdr = QLabel("MARKS")
        hdr.setObjectName("sectionHdr")
        hdr_row.addWidget(hdr)
        self.marks_count_pill = QLabel("0")
        self.marks_count_pill.setStyleSheet(pill_stylesheet(self._colors["ed_count_pill_fg"], font_pt=7.0))
        self.marks_count_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.marks_count_pill.setFixedHeight(18)
        self.marks_count_pill.setMinimumWidth(20)
        hdr_row.addWidget(self.marks_count_pill)
        hdr_row.addStretch()
        self.save_status_btn = QPushButton("✓ Saved")
        self.save_status_btn.setObjectName("edSaveStatusPill")
        self.save_status_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.save_status_btn.setFixedHeight(20)
        self.save_status_btn.setCursor(Qt.CursorShape.ArrowCursor)
        self.save_status_btn.clicked.connect(self._on_save_status_clicked)
        hdr_row.addWidget(self.save_status_btn)
        sl.addLayout(hdr_row)

        # Compact mark action strip: pure icons with 1s tooltips
        act_row = QHBoxLayout()
        act_row.setSpacing(3)
        self.btn_lock_mark = QPushButton()
        self.btn_lock_mark.setObjectName("iconBtn")
        self.btn_lock_mark.setIcon(lucide_icon("lock", size=13))
        self.btn_lock_mark.setToolTip("Lock / Unlock selected mark")
        self.btn_lock_mark.setFixedSize(26, 24)
        self.btn_lock_mark.clicked.connect(self.toggle_lock_selected)

        self.btn_hide_mark = QPushButton()
        self.btn_hide_mark.setObjectName("iconBtn")
        self.btn_hide_mark.setIcon(lucide_icon("eye", size=13))
        self.btn_hide_mark.setToolTip("Hide / Show selected mark")
        self.btn_hide_mark.setFixedSize(26, 24)
        self.btn_hide_mark.clicked.connect(self.toggle_hide_selected)

        btn_up = QPushButton()
        btn_up.setObjectName("iconBtn")
        btn_up.setIcon(lucide_icon("arrow-up", size=13))
        btn_up.setToolTip("Bring mark forward")
        btn_up.setFixedSize(26, 24)
        btn_up.clicked.connect(lambda: self.reorder_selected(1))

        btn_dn = QPushButton()
        btn_dn.setObjectName("iconBtn")
        btn_dn.setIcon(lucide_icon("arrow-down", size=13))
        btn_dn.setToolTip("Send mark backward")
        btn_dn.setFixedSize(26, 24)
        btn_dn.clicked.connect(lambda: self.reorder_selected(-1))

        btn_align = QPushButton()
        btn_align.setObjectName("iconBtn")
        btn_align.setIcon(lucide_icon("sliders-horizontal", size=13))
        btn_align.setFixedSize(26, 24)
        btn_align.setToolTip("Align selected mark(s)")
        btn_align.clicked.connect(self._open_align_menu)

        self.btn_group = QPushButton()
        self.btn_group.setObjectName("iconBtn")
        self.btn_group.setIcon(lucide_icon("layers", size=13))
        self.btn_group.setFixedSize(26, 24)
        self.btn_group.setToolTip("Group / Ungroup Shift+selected marks")
        self.btn_group.clicked.connect(self.toggle_group_selected)

        for w in (self.btn_lock_mark, self.btn_hide_mark, btn_up, btn_dn, btn_align, self.btn_group):
            act_row.addWidget(w)
        self._mark_action_btns.extend([
            ("arrow-up", btn_up),
            ("arrow-down", btn_dn),
            ("sliders-horizontal", btn_align),
            ("layers", self.btn_group),
        ])
        act_row.addStretch()
        sl.addLayout(act_row)

        self.marks_list = _MarksListWidget()
        self.marks_list.setObjectName("marksList")
        self.marks_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.marks_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.marks_list.setUniformItemSizes(True)
        self.marks_list.itemSelectionChanged.connect(self._on_list_selection_changed)
        self.marks_list.row_reordered.connect(self._on_marks_list_reordered)
        sl.addWidget(self.marks_list, 1)

        el_hdr = QHBoxLayout()
        el_hdr.setSpacing(4)
        self.el_ico = QLabel()
        el_hdr.addWidget(self.el_ico)
        el_lbl = QLabel("Element")
        el_lbl.setObjectName("mutedLabel")
        el_lbl.setStyleSheet("font-size: 8pt; font-weight: 600;")
        el_hdr.addWidget(el_lbl)
        el_hdr.addStretch()
        sl.addLayout(el_hdr)
        self.elem_type_combo = QComboBox()
        self.elem_type_combo.setEditable(True)
        self.elem_type_combo.currentTextChanged.connect(self._on_mark_meta_edited)
        sl.addWidget(self.elem_type_combo)

        self.mark_text_section = QWidget()
        tx_sec_lay = QVBoxLayout(self.mark_text_section)
        tx_sec_lay.setContentsMargins(0, 0, 0, 0)
        tx_sec_lay.setSpacing(4)
        tx_hdr = QHBoxLayout()
        tx_hdr.setSpacing(4)
        self.tx_ico = QLabel()
        tx_hdr.addWidget(self.tx_ico)
        tx_lbl = QLabel("Text")
        tx_lbl.setObjectName("mutedLabel")
        tx_lbl.setStyleSheet("font-size: 8pt; font-weight: 600;")
        tx_hdr.addWidget(tx_lbl)
        tx_hdr.addStretch()
        tx_sec_lay.addLayout(tx_hdr)
        self.mark_text_edit = QLineEdit()
        self.mark_text_edit.setPlaceholderText("Text or callout…")
        self.mark_text_edit.textChanged.connect(self._on_mark_meta_edited)
        tx_sec_lay.addWidget(self.mark_text_edit)
        self.mark_text_section.setVisible(False)
        sl.addWidget(self.mark_text_section)

        mn_hdr = QHBoxLayout()
        mn_hdr.setSpacing(4)
        self.mn_ico = QLabel()
        mn_hdr.addWidget(self.mn_ico)
        mn_lbl = QLabel("Note")
        mn_lbl.setObjectName("mutedLabel")
        mn_lbl.setStyleSheet("font-size: 8pt; font-weight: 600;")
        mn_hdr.addWidget(mn_lbl)
        mn_hdr.addStretch()
        sl.addLayout(mn_hdr)
        self.mark_note_edit = QPlainTextEdit()
        self.mark_note_edit.setMaximumHeight(74)
        self.mark_note_edit.setPlaceholderText("Explain this mark…")
        self.mark_note_edit.textChanged.connect(self._on_mark_meta_edited)
        sl.addWidget(self.mark_note_edit)

        self.editor_split.addWidget(self.side_panel)
        self.editor_split.setStretchFactor(0, 1)
        self.editor_split.setStretchFactor(1, 0)
        self.editor_split.setSizes([1060, 268])
        self.editor_split.splitterMoved.connect(self._emit_side_state)
        body.addWidget(self.editor_split, 1)
        outer.addLayout(body, 1)

        self.set_shortcut_labels({})
        self.apply_theme("dark")
        self._refresh_options_bar()

    def apply_theme(self, eff: str) -> None:
        self._eff_theme = "light" if eff == "light" else "dark"
        c = theme_colors(self._eff_theme)
        self._colors = c

        self.top_holder.setStyleSheet(
            f"QWidget#edOptionsBar {{ background: {c['ed_options_bg']}; border-bottom: 1px solid {c['ed_border']}; }}"
        )
        self.toolbox_holder.setStyleSheet(
            f"QWidget#edToolbox {{ background: {c['ed_toolbar_bg']}; border-right: 1px solid {c['ed_border']}; }}"
        )
        self.zoom_bar.setStyleSheet(
            f"QWidget#edZoomBar {{ background: {c['ed_toolbar_bg']}; border-top: 1px solid {c['ed_border']}; }}"
        )
        self.side_panel.setStyleSheet(
            f"QWidget#edSidePanel {{ background: {c['ed_side_bg']}; border-left: 1px solid {c['ed_border']}; }}"
        )
        self.active_tool_badge.setStyleSheet(
            f"background-color: {c['ed_active_tool_bg']}; border: 1px solid {c['ed_active_tool_border']}; "
            f"color: {c['ed_active_tool_fg']}; font-weight: 600; padding: 2px; border-radius: 4px;"
        )
        self.marks_count_pill.setStyleSheet(pill_stylesheet(c["ed_count_pill_fg"], font_pt=7.0))
        self.marks_list.set_accent_color(c["ed_sel_accent"])
        self.marks_list.setStyleSheet(
            f"QListWidget {{ background: {c['ed_control_bg']}; border: 1px solid {c['ed_border']}; border-radius: 4px; }}"
            f"QListWidget::item {{ border-radius: 3px; }}"
            f"QListWidget::item:hover {{ background: {c['ed_mark_row_hover']}; }}"
            f"QListWidget::item:selected {{ background: {c['ed_mark_row_sel']}; }}"
        )
        self._apply_save_status_style()
        for sp in self._seps:
            sp.setStyleSheet(f"color: {c['ed_border']};")

        muted_ic = c["ed_icon_muted"]
        self.color_lbl.setPixmap(lucide_pixmap("pencil", color=muted_ic, size=13))
        self.fill_lbl.setPixmap(lucide_pixmap("palette", color=muted_ic, size=13))
        self.opacity_lbl.setPixmap(lucide_pixmap("droplets", color=muted_ic, size=13))
        self.font_size_lbl.setPixmap(lucide_pixmap("type", color=muted_ic, size=13))
        self.text_bg_lbl.setPixmap(lucide_pixmap("square", color=muted_ic, size=12))
        self.el_ico.setPixmap(lucide_pixmap("tag", color=muted_ic, size=12))
        self.tx_ico.setPixmap(lucide_pixmap("type", color=muted_ic, size=12))
        self.mn_ico.setPixmap(lucide_pixmap("file-text", color=muted_ic, size=12))

        for ico, btn in self._quick_action_btns:
            btn.setIcon(lucide_icon(ico, color=c["ed_text"], size=14))
        for ico, btn in self._mark_action_btns:
            btn.setIcon(lucide_icon(ico, color=c["ed_text"], size=13))
        sel_mark = self.find_mark(self.canvas._selected_id)
        sel_st = (sel_mark.get("style") or {}) if sel_mark else {}
        self.btn_lock_mark.setIcon(lucide_icon("unlock" if sel_st.get("locked") else "lock", color=c["ed_text"], size=13))
        self.btn_hide_mark.setIcon(lucide_icon("eye-off" if sel_st.get("hidden") else "eye", color=c["ed_text"], size=13))
        self.bold_btn.setStyleSheet(f"font-weight: 800; color: {c['ed_text']};")
        self.rotate_img_btn.setIcon(lucide_icon("rotate-ccw", color=c["ed_text"], size=14))
        self.flip_h_btn.setStyleSheet(f"font-weight: 700; color: {c['ed_text']};")
        self.flip_v_btn.setStyleSheet(f"font-weight: 700; color: {c['ed_text']};")
        for ico, btn in self._zoom_btns:
            btn.setIcon(lucide_icon(ico, color=c["ed_text"], size=14))
        for key, btn in self._tool_buttons.items():
            btn.setIcon(lucide_icon(TOOL_ICON_MAP.get(key, "square"), color=c["ed_text"], size=16))
        self.toggle_side_btn.setIcon(lucide_icon("panel-right", color=c["ed_text"], size=14))
        self.done_btn.setIcon(lucide_icon("check", color="#FFFFFF", size=14))

        self.color_btn.apply_theme(self._eff_theme, c)
        self.fill_btn.apply_theme(self._eff_theme, c)
        self.text_bg_btn.apply_theme(self._eff_theme, c)
        self.thickness_btn.apply_theme(self._eff_theme, c)
        self.canvas.apply_theme(self._eff_theme, c)
        self._refresh_active_tool_badge()
        self._refresh_marks_list()

    # ---------------- Contextual Top Options Bar ----------------
    def _refresh_options_bar(self) -> None:
        mark = self.find_mark(self.canvas._selected_id)
        eff_kind = mark.get("kind") if mark else self.canvas._active_tool

        show_color = eff_kind not in ("pan", "zoom", "crop", "blur", "image")
        show_thick = eff_kind not in ("pan", "zoom", "crop", "blur", "text", "image")
        show_fill = eff_kind in ("rect", "ellipse", "polygon")
        show_opacity = eff_kind in ("rect", "ellipse", "polygon", "highlighter", "line", "arrow", "freehand", "text", "callout", "image")
        show_line = eff_kind in ("rect", "ellipse", "polygon", "line", "arrow", "measure", "callout")
        show_arrow = eff_kind in ("line", "arrow")
        show_text = eff_kind in ("text", "callout")
        show_image_ops = eff_kind == "image"
        show_crop = self.canvas._active_tool == "crop" or self._crop is not None

        for w, vis in (
            (self.color_lbl, show_color),
            (self.color_btn, show_color),
            (self.thickness_btn, show_thick),
            (self.fill_lbl, show_fill),
            (self.fill_btn, show_fill),
            (self.opacity_lbl, show_opacity),
            (self.opacity_combo, show_opacity),
            (self.line_style_combo, show_line),
            (self.arrow_style_combo, show_arrow),
            (self.font_size_lbl, show_text),
            (self.font_size_combo, show_text),
            (self.bold_btn, show_text),
            (self.text_bg_lbl, show_text),
            (self.text_bg_btn, show_text),
            (self.rotate_img_btn, show_image_ops),
            (self.flip_h_btn, show_image_ops),
            (self.flip_v_btn, show_image_ops),
            (self.clear_crop_btn, show_crop),
        ):
            w.setVisible(vis)

    def _on_zoom_changed(self, z: float) -> None:
        self.zoom_lbl.setText(f"{int(round(z * 100))}%")
        self._refresh_active_tool_badge()

    def _emit_side_state(self, _pos: int = 0, _idx: int = 0) -> None:
        self.side_panel_state_changed.emit(self.side_panel.isVisible(), self.side_panel.width())

    def set_side_panel_visible(self, visible: bool) -> None:
        self.side_panel.setVisible(bool(visible))
        self.toggle_side_btn.setChecked(bool(visible))
        self.toggle_side_btn.setToolTip(
            "Hide marks & properties panel" if visible else "Show marks & properties panel"
        )
        self._emit_side_state()
        if self.canvas._auto_fit:
            QTimer.singleShot(0, self.canvas.fit_to_view)

    def set_side_panel_width(self, width: int) -> None:
        w = max(230, min(350, int(width or 268)))
        total = max(self.editor_split.width(), w + 420)
        self.editor_split.setSizes([max(300, total - w), w])

    def toggle_select_tool(self) -> None:
        if self.canvas._active_tool == "select":
            self.set_tool(self._prev_tool or "rect")
        else:
            self.set_tool("select")

    def activate_zoom_oneshot(self) -> None:
        if self.canvas._active_tool != "zoom":
            self._prev_tool = self.canvas._active_tool
        self._zoom_oneshot = True
        self.set_tool("zoom")

    # ---------------- Metadata Autosave & Honest Save Lifecycle ----------------
    def _apply_save_status_style(self) -> None:
        c = self._colors
        st = self._save_state
        if st == "error":
            self.save_status_btn.setText("Save failed — Retry")
            self.save_status_btn.setEnabled(True)
            self.save_status_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.save_status_btn.setToolTip(
                f"Save failed: {self._save_error_msg or 'Unknown error'}\nClick to retry saving."
            )
            self.save_status_btn.setStyleSheet(
                f"QPushButton#edSaveStatusPill {{ background: {c['dlg_danger_bg']}; color: {c['dlg_danger']}; "
                f"border: 1px solid {c['dlg_danger_border']}; border-radius: 9px; padding: 0 8px; "
                f"font-size: 7.5pt; font-weight: 600; }}"
            )
        elif st == "saving":
            self.save_status_btn.setText("Saving…")
            self.save_status_btn.setEnabled(False)
            self.save_status_btn.setCursor(Qt.CursorShape.ArrowCursor)
            self.save_status_btn.setToolTip("Saving changes…")
            self.save_status_btn.setStyleSheet(
                f"QPushButton#edSaveStatusPill {{ background: transparent; color: {c['ed_save_saving']}; "
                f"border: none; padding: 0 4px; font-size: 7.5pt; font-weight: 600; }}"
            )
        else:
            self.save_status_btn.setText("✓ Saved")
            self.save_status_btn.setEnabled(False)
            self.save_status_btn.setCursor(Qt.CursorShape.ArrowCursor)
            self.save_status_btn.setToolTip("All changes saved")
            self.save_status_btn.setStyleSheet(
                f"QPushButton#edSaveStatusPill {{ background: transparent; color: {c['ed_save_ok']}; "
                f"border: none; padding: 0 4px; font-size: 7.5pt; font-weight: 600; }}"
            )

    def set_save_state(self, state: str, message: str = "") -> None:
        self._save_state = state if state in ("saving", "saved", "error") else "saved"
        self._save_error_msg = message if self._save_state == "error" else ""
        if self._save_state == "saving":
            self.item_saved_label.setText("Saving…")
        elif self._save_state == "error":
            self.item_saved_label.setText("Save failed — Retry")
        else:
            self.item_saved_label.setText("Saved automatically")
        self._apply_save_status_style()
        self.save_state_changed.emit(self._save_state, self._save_error_msg)

    def _on_save_status_clicked(self) -> None:
        if self._save_state == "error":
            self.flush_all()

    def _mark_item_meta_dirty(self) -> None:
        if self._loading_item_meta or not self._owner_id:
            return
        self._item_meta_dirty = True
        self.set_save_state("saving")
        if self._owner_kind == "screenshot":
            self.title_label.setText(self.item_title_edit.text().strip() or "Screenshot")
        self._meta_timer.start()

    def flush_meta(self) -> bool:
        self._meta_timer.stop()
        if not self._item_meta_dirty or not self._owner_id:
            return True
        self.set_save_state("saving")
        try:
            if self._owner_kind == "screenshot":
                self.store.update_workspace_screenshot(
                    self._owner_id,
                    title=self.item_title_edit.text().strip() or "Screenshot",
                    note=self.item_note_edit.toPlainText(),
                )
            else:
                rec = self.store.get_file_record(self._owner_id)
                if rec is not None:
                    self.store.save_file_labels(
                        self._owner_id,
                        status=rec.get("status") or "unlabeled",
                        client_brand=rec.get("client_brand") or "",
                        product=rec.get("product") or "",
                        design_type=rec.get("design_type") or "",
                        production_type=rec.get("production_type") or "",
                        approval_status=rec.get("approval_status") or "",
                        style_tags_raw=rec.get("style_tags_raw") or "",
                        note=self.item_note_edit.toPlainText(),
                        custom_fields=rec.get("custom_fields") or {},
                    )
        except Exception as exc:
            _log.exception("Failed to save editor metadata for %s:%s", self._owner_kind, self._owner_id)
            self._item_meta_dirty = True
            self.set_save_state("error", str(exc))
            return False
        self._item_meta_dirty = False
        if not self._marks_dirty:
            self.set_save_state("saved")
        self.state_saved.emit(self._owner_kind, self._owner_id)
        return True

    def release_images(self) -> None:
        """Drop full-resolution canvas image & undo buffers after closing the editor."""
        self._nudge_timer.stop()
        self._nudge_burst_active = False
        self.canvas._image = QImage()
        self.canvas._temp_mark = None
        self.canvas.update()
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._redo_sel_stack.clear()
        self._marks.clear()
        self._crop = None
        self._marks_dirty = False
        self._item_meta_dirty = False
        self.set_save_state("saved")
        self._source_path = None

    def open_item(self, owner_kind: str, owner_id: str, image_path: Path, title: str) -> None:
        self._flush_nudge_undo()
        self.flush_meta()
        self._owner_kind = owner_kind
        self._owner_id = owner_id
        self._source_path = image_path
        self.title_label.setText(title)
        self._marks = self.store.get_image_marks(owner_kind, owner_id)
        self._crop = self.store.get_image_crop(owner_kind, owner_id)
        self._marks_dirty = False
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._redo_sel_stack.clear()
        self._reload_element_types()

        self._loading_item_meta = True
        self._item_meta_dirty = False
        try:
            if owner_kind == "screenshot":
                self.item_hdr_label.setText("SCREENSHOT")
                self.item_title_edit.setReadOnly(False)
                srec = self.store.get_workspace_screenshot(owner_id)
                self.item_title_edit.setText((srec or {}).get("title") or title)
                self.item_note_edit.setPlainText((srec or {}).get("note") or "")
            else:
                self.item_hdr_label.setText("IMAGE FILE")
                self.item_title_edit.setReadOnly(True)
                frec = self.store.get_file_record(owner_id)
                self.item_title_edit.setText((frec or {}).get("name") or title)
                self.item_note_edit.setPlainText((frec or {}).get("note") or "")
            self.set_save_state("saved")
        finally:
            self._loading_item_meta = False

        self.canvas.set_image(image_path)
        self._refresh_marks_list()
        self._on_mark_selected("")
        self._refresh_options_bar()
        QTimer.singleShot(0, self.canvas.fit_to_view)

    def _reload_element_types(self) -> None:
        self.elem_type_combo.blockSignals(True)
        self.elem_type_combo.clear()
        self.elem_type_combo.addItem("")
        for row in self.store.list_element_types():
            self.elem_type_combo.addItem(row["name"])
        self.elem_type_combo.blockSignals(False)

    def set_tool(self, tool_key: str) -> None:
        self._flush_nudge_undo()
        if tool_key not in ("select", "zoom") and tool_key != self.canvas._active_tool:
            self._prev_tool = tool_key
        elif self.canvas._active_tool != "select" and tool_key == "select":
            self._prev_tool = self.canvas._active_tool
        if tool_key != "zoom":
            self._zoom_oneshot = False
        self.canvas._active_tool = tool_key
        for key, btn in self._tool_buttons.items():
            btn.setChecked(key == tool_key)
        if tool_key == "pan":
            self.canvas.setCursor(Qt.CursorShape.OpenHandCursor)
        elif tool_key == "zoom":
            self.canvas.setCursor(Qt.CursorShape.SizeAllCursor)
        elif tool_key == "select":
            self.canvas.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.canvas.setCursor(Qt.CursorShape.CrossCursor)
        self._refresh_options_bar()
        self._refresh_active_tool_badge()

    # ---------------- Style Property Handlers ----------------
    def _apply_style_to_selected(self, **style_updates: Any) -> None:
        targets = [self.find_mark(mid) for mid in (self.canvas._selected_ids or {self.canvas._selected_id})]
        targets = [m for m in targets if m is not None and not (m.get("style") or {}).get("locked")]
        if not targets:
            return
        self.push_undo()
        for m in targets:
            m.setdefault("style", {}).update(style_updates)
        self._persist()
        self.canvas.update()

    def _on_color_changed(self, hex_c: str) -> None:
        if not hex_c:
            return
        self.canvas._color = hex_c
        self._apply_style_to_selected(color=hex_c)

    def _on_thickness_changed(self, px: int) -> None:
        self.canvas._thickness = int(px)
        self._apply_style_to_selected(width=int(px))

    def _on_fill_changed(self, hex_c: str) -> None:
        self.canvas._fill_color = hex_c
        self._apply_style_to_selected(fill_color=hex_c)

    def _on_opacity_changed(self, _idx: int) -> None:
        val = int(self.opacity_combo.currentData() or 100)
        self.canvas._opacity = val
        self._apply_style_to_selected(opacity=val)

    def _on_line_style_changed(self, _idx: int) -> None:
        val = str(self.line_style_combo.currentData() or "solid")
        self.canvas._line_style = val
        self._apply_style_to_selected(line_style=val)

    def _on_arrow_style_changed(self, _idx: int) -> None:
        val = str(self.arrow_style_combo.currentData() or "end")
        self.canvas._arrow_style = val
        self._apply_style_to_selected(arrow_style=val)

    def _on_font_size_changed(self, _idx: int) -> None:
        val = int(self.font_size_combo.currentData() or 14)
        self.canvas._font_size = val
        self._apply_style_to_selected(font_size=val)

    def _on_bold_toggled(self, checked: bool) -> None:
        self.canvas._bold = bool(checked)
        self._apply_style_to_selected(bold=bool(checked))

    def _on_text_bg_changed(self, hex_c: str) -> None:
        self.canvas._text_bg = hex_c
        self._apply_style_to_selected(text_bg=hex_c)

    # ---------------- Mark Creation, Lock, Hide, Reorder, Align, Group, Nudge ----------------
    def next_number(self) -> int:
        used = [int(m["number_index"]) for m in self._marks if m.get("number_index")]
        return (max(used) + 1) if used else 1

    def new_mark_dict(
        self,
        kind: str,
        geometry: dict[str, Any],
        *,
        color: str,
        width: int,
        text_content: str = "",
        assign_number: bool = True,
    ) -> dict[str, Any]:
        style: dict[str, Any] = {
            "color": color,
            "width": int(width),
            "opacity": 38 if kind == "highlighter" and self.canvas._opacity == 100 else self.canvas._opacity,
            "line_style": self.canvas._line_style,
        }
        if kind in ("rect", "ellipse", "polygon"):
            style["fill_color"] = self.canvas._fill_color
        if kind in ("line", "arrow"):
            style["arrow_style"] = self.canvas._arrow_style if kind == "arrow" else "none"
        if kind in ("text", "callout"):
            style["font_size"] = self.canvas._font_size
            style["bold"] = self.canvas._bold
            style["text_bg"] = self.canvas._text_bg
        return {
            "id": str(uuid.uuid4()),
            "kind": kind,
            "element_type": "",
            "number_index": self.next_number() if assign_number else None,
            "geometry": geometry,
            "style": style,
            "text_content": text_content,
            "note": "",
        }

    def find_mark(self, mark_id: str) -> dict[str, Any] | None:
        for m in self._marks:
            if m.get("id") == mark_id:
                return m
        return None

    def _flush_nudge_undo(self) -> None:
        self._nudge_timer.stop()
        self._nudge_burst_active = False

    def nudge_selected(self, dx: float, dy: float) -> bool:
        targets = [
            m for m in self._marks
            if m["id"] in self.canvas._selected_ids and not (m.get("style") or {}).get("locked")
        ]
        if not targets:
            return False
        if not self._nudge_burst_active:
            self._push_undo_entry(copy.deepcopy(self._marks), copy.deepcopy(self._crop))
            self._nudge_burst_active = True
        self._nudge_timer.start()
        for m in targets:
            _translate_mark(m, dx, dy)
        self._persist()
        self.canvas.update()
        return True

    def select_all_marks(self) -> int:
        """Select all visible, unlocked marks on the canvas."""
        self._flush_nudge_undo()
        eligible = [
            m for m in self._marks
            if not (m.get("style") or {}).get("locked") and not (m.get("style") or {}).get("hidden")
        ]
        self.canvas._selected_ids = {m["id"] for m in eligible}
        self.canvas._selected_id = eligible[-1]["id"] if eligible else ""
        self._on_mark_selected(self.canvas._selected_id)
        self.canvas.update()
        return len(eligible)

    def handle_escape(self) -> bool:
        """Layered Esc: polygon -> active drag -> clear selection -> close editor."""
        if self.canvas._polygon_pts:
            self.canvas._polygon_pts.clear()
            self.canvas.update()
            return True
        if self.canvas._dragging or self.canvas._temp_mark is not None:
            self.canvas._abort_active_drag()
            return True
        if self.canvas._selected_id or self.canvas._selected_ids:
            self.canvas._selected_id = ""
            self.canvas._selected_ids.clear()
            self._on_mark_selected("")
            self.canvas.update()
            return True
        self.close_editor()
        return True

    def flush_all(self) -> None:
        """Immediately flush pending nudges, metadata, and mark state (Ctrl+S)."""
        self._flush_nudge_undo()
        meta_ok = self.flush_meta()
        marks_ok = self._persist()
        if meta_ok and marks_ok:
            self.set_save_state("saved")
            self.item_saved_label.setText("Saved")

    def _toggle_mark_lock_by_id(self, mark_id: str) -> bool:
        mark = self.find_mark(mark_id)
        if not mark:
            return False
        self.push_undo()
        st = mark.setdefault("style", {})
        st["locked"] = not bool(st.get("locked"))
        self._persist()
        self._refresh_marks_list()
        self.canvas.update()
        return True

    def _toggle_mark_hide_by_id(self, mark_id: str) -> bool:
        mark = self.find_mark(mark_id)
        if not mark:
            return False
        self.push_undo()
        st = mark.setdefault("style", {})
        st["hidden"] = not bool(st.get("hidden"))
        self._persist()
        self._refresh_marks_list()
        self.canvas.update()
        return True

    def _on_marks_list_reordered(self, dragged_ids: list[str], insert_row: int) -> None:
        drag_set = set(dragged_ids)
        if not drag_set:
            return
        moving = [m for m in self._marks if m["id"] in drag_set]
        if not moving:
            return
        remaining = [m for m in self._marks if m["id"] not in drag_set]
        clamped = max(0, min(len(self._marks), int(insert_row)))
        removed_before = sum(1 for i, m in enumerate(self._marks) if i < clamped and m["id"] in drag_set)
        adj = max(0, min(len(remaining), clamped - removed_before))
        new_order = remaining[:adj] + moving + remaining[adj:]
        if [m["id"] for m in new_order] == [m["id"] for m in self._marks]:
            return
        self.push_undo()
        self._marks = new_order
        self._persist()
        self._refresh_marks_list()
        self.canvas.update()

    def _selected_marks_in_order(self) -> list[dict[str, Any]]:
        ids = set(self.canvas._selected_ids)
        if not ids and self.canvas._selected_id:
            ids.add(self.canvas._selected_id)
        return [m for m in self._marks if m.get("id") in ids]

    def edit_mark_text(self, mark_id: str) -> bool:
        """Open inline text dialog for an existing unlocked text/callout mark."""
        mark = self.find_mark(mark_id)
        if not mark or mark.get("kind") not in ("text", "callout"):
            return False
        if (mark.get("style") or {}).get("locked"):
            return False
        from app.ui.dialog_base import ask_text

        is_callout = mark.get("kind") == "callout"
        old_txt = str(mark.get("text_content") or "")
        txt, ok = ask_text(
            self,
            "Edit Callout Text" if is_callout else "Edit Text Mark",
            "Label for callout" if is_callout else "Text label",
            text=old_txt,
            icon_name="message-square" if is_callout else "type",
            confirm_text="Save",
        )
        new_txt = txt.strip() if ok else ""
        if not ok or not new_txt or new_txt == old_txt:
            return False
        self.push_undo()
        mark["text_content"] = new_txt
        self._persist()
        self._on_mark_selected(mark_id)
        self.canvas.update()
        return True

    def toggle_lock_selected(self) -> None:
        targets = self._selected_marks_in_order()
        if not targets:
            return
        should_lock = any(not (m.get("style") or {}).get("locked") for m in targets)
        self.push_undo()
        for m in targets:
            m.setdefault("style", {})["locked"] = should_lock
        self._persist()
        self._refresh_marks_list()
        self.canvas.update()

    def toggle_hide_selected(self) -> None:
        targets = self._selected_marks_in_order()
        if not targets:
            return
        should_hide = any(not (m.get("style") or {}).get("hidden") for m in targets)
        self.push_undo()
        for m in targets:
            m.setdefault("style", {})["hidden"] = should_hide
        self._persist()
        self._refresh_marks_list()
        self.canvas.update()

    def reorder_selected(self, delta: int) -> None:
        if delta == 0:
            return
        sel_ids = {m["id"] for m in self._selected_marks_in_order()}
        if not sel_ids or len(sel_ids) >= len(self._marks):
            return
        arr = list(self._marks)
        steps = abs(int(delta))
        for _ in range(steps):
            if delta > 0:
                moved = False
                for i in range(len(arr) - 2, -1, -1):
                    if arr[i]["id"] in sel_ids and arr[i + 1]["id"] not in sel_ids:
                        arr[i], arr[i + 1] = arr[i + 1], arr[i]
                        moved = True
                if not moved:
                    break
            else:
                moved = False
                for i in range(1, len(arr)):
                    if arr[i]["id"] in sel_ids and arr[i - 1]["id"] not in sel_ids:
                        arr[i], arr[i - 1] = arr[i - 1], arr[i]
                        moved = True
                if not moved:
                    break
        if [m["id"] for m in arr] == [m["id"] for m in self._marks]:
            return
        self.push_undo()
        self._marks = arr
        self._persist()
        self._refresh_marks_list()
        self.canvas.update()

    def align_selected(self, mode: str) -> None:
        targets = [
            m for m in self._marks
            if m["id"] in self.canvas._selected_ids and not (m.get("style") or {}).get("locked")
        ]
        if not targets or self.canvas._image.isNull():
            return
        # Align multiple marks to their combined bounds; align single mark to image bounds
        if len(targets) >= 2:
            ref = mark_bounds(targets[0])
            for m in targets[1:]:
                ref = ref.united(mark_bounds(m))
        else:
            ref = QRectF(0, 0, self.canvas._image.width(), self.canvas._image.height())
        self.push_undo()
        for m in targets:
            b = mark_bounds(m)
            dx = dy = 0.0
            if mode == "left":
                dx = ref.left() - b.left()
            elif mode == "center_h":
                dx = ref.center().x() - b.center().x()
            elif mode == "right":
                dx = ref.right() - b.right()
            elif mode == "top":
                dy = ref.top() - b.top()
            elif mode == "center_v":
                dy = ref.center().y() - b.center().y()
            elif mode == "bottom":
                dy = ref.bottom() - b.bottom()
            _translate_mark(m, dx, dy)
        self._persist()
        self.canvas.update()

    def _open_align_menu(self) -> None:
        menu = QMenu(self)
        for mode, lbl in (
            ("left", "Align Left"),
            ("center_h", "Align Center (Horizontal)"),
            ("right", "Align Right"),
            ("top", "Align Top"),
            ("center_v", "Align Middle (Vertical)"),
            ("bottom", "Align Bottom"),
        ):
            a = menu.addAction(lbl)
            a.triggered.connect(lambda _c=False, md=mode: self.align_selected(md))
        btn = self.sender()
        if isinstance(btn, QWidget):
            menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

    def toggle_group_selected(self) -> None:
        targets = self._selected_marks_in_order()
        if not targets:
            return
        gids = {str((m.get("style") or {}).get("group_id") or "") for m in targets}
        if len(gids) == 1 and next(iter(gids)):
            # Ungroup
            self.push_undo()
            for m in targets:
                m.setdefault("style", {}).pop("group_id", None)
        elif len(targets) >= 2:
            # Group (including mixed grouped + ungrouped selections) under a fresh group_id
            self.push_undo()
            new_gid = str(uuid.uuid4())[:8]
            for m in targets:
                m.setdefault("style", {})["group_id"] = new_gid
        else:
            return
        self._persist()
        self._refresh_marks_list()
        self.canvas.update()

    def build_canvas_context_menu(self) -> QMenu:
        menu = QMenu(self)
        targets = self._selected_marks_in_order()
        n = len(targets)
        has_sel = n > 0
        suffix = f" ({n})" if n > 1 else ""
        any_unlocked = any(not (m.get("style") or {}).get("locked") for m in targets)
        any_visible = any(not (m.get("style") or {}).get("hidden") for m in targets)
        all_locked = has_sel and not any_unlocked
        all_hidden = has_sel and not any_visible
        gids = {str((m.get("style") or {}).get("group_id") or "") for m in targets}
        is_single_group = len(gids) == 1 and bool(next(iter(gids), ""))
        can_group = is_single_group or n >= 2
        has_paste = bool(self._clipboard_marks or self._clipboard_mark)
        has_selectable = any(
            not (m.get("style") or {}).get("locked") and not (m.get("style") or {}).get("hidden")
            for m in self._marks
        )

        ic_col = self._colors["ed_text"]
        a_copy = menu.addAction(lucide_icon("copy", color=ic_col, size=14), f"Copy{suffix}\tCtrl+C")
        a_copy.setEnabled(has_sel)
        a_copy.triggered.connect(self.copy_selected_mark)
        a_paste = menu.addAction(lucide_icon("clipboard-paste", color=ic_col, size=14), "Paste\tCtrl+V")
        a_paste.setEnabled(has_paste)
        a_paste.triggered.connect(self.paste_mark)
        a_dup = menu.addAction(lucide_icon("copy-plus", color=ic_col, size=14), f"Duplicate{suffix}\tCtrl+D")
        a_dup.setEnabled(has_sel)
        a_dup.triggered.connect(self.duplicate_selected_mark)
        a_del = menu.addAction(lucide_icon("trash", color=ic_col, size=14), f"Delete{suffix}\tDel")
        a_del.setEnabled(any_unlocked)
        a_del.triggered.connect(self.delete_selected_mark)
        a_all = menu.addAction(lucide_icon("square-check", color=ic_col, size=14), "Select All\tCtrl+A")
        a_all.setEnabled(has_selectable)
        a_all.triggered.connect(self.select_all_marks)
        menu.addSeparator()
        a_lock = menu.addAction(
            lucide_icon("unlock" if all_locked else "lock", color=ic_col, size=14),
            f"{'Unlock' if all_locked else 'Lock'}{suffix}",
        )
        a_lock.setEnabled(has_sel)
        a_lock.triggered.connect(self.toggle_lock_selected)
        a_hide = menu.addAction(
            lucide_icon("eye" if all_hidden else "eye-off", color=ic_col, size=14),
            f"{'Show' if all_hidden else 'Hide'}{suffix}",
        )
        a_hide.setEnabled(has_sel)
        a_hide.triggered.connect(self.toggle_hide_selected)
        menu.addSeparator()
        a_fwd = menu.addAction(lucide_icon("arrow-up", color=ic_col, size=14), f"Bring Forward{suffix}")
        a_fwd.setEnabled(has_sel)
        a_fwd.triggered.connect(lambda: self.reorder_selected(1))
        a_bwd = menu.addAction(lucide_icon("arrow-down", color=ic_col, size=14), f"Send Backward{suffix}")
        a_bwd.setEnabled(has_sel)
        a_bwd.triggered.connect(lambda: self.reorder_selected(-1))
        align_menu = menu.addMenu(f"Align{suffix}")
        align_menu.setEnabled(any_unlocked)
        for mode, lbl in (
            ("left", "Left"),
            ("center_h", "Center (H)"),
            ("right", "Right"),
            ("top", "Top"),
            ("center_v", "Middle (V)"),
            ("bottom", "Bottom"),
        ):
            aa = align_menu.addAction(lbl)
            aa.triggered.connect(lambda _c=False, md=mode: self.align_selected(md))
        grp_label = f"{'Ungroup' if is_single_group else 'Group'}{suffix}\tCtrl+G"
        a_grp = menu.addAction(lucide_icon("layers", color=ic_col, size=14), grp_label)
        a_grp.setEnabled(can_group)
        a_grp.triggered.connect(self.toggle_group_selected)
        return menu

    def show_canvas_context_menu(self, global_pos) -> None:
        menu = self.build_canvas_context_menu()
        menu.exec(global_pos)

    # ---------------- Undo / Redo / Clipboard ----------------
    def _push_undo_entry(
        self, marks_snap: list[dict[str, Any]], crop_snap: dict[str, float] | None
    ) -> None:
        self._undo_stack.append((marks_snap, crop_snap))
        if len(self._undo_stack) > 50:
            del self._undo_stack[:-50]
        self._redo_stack.clear()
        self._redo_sel_stack.clear()

    def _prune_selection_and_sync(self) -> None:
        valid_ids = {str(m.get("id") or "") for m in self._marks}
        self.canvas._selected_ids = {mid for mid in self.canvas._selected_ids if mid in valid_ids}
        if self.canvas._selected_id not in self.canvas._selected_ids:
            self.canvas._selected_id = next(iter(self.canvas._selected_ids), "")
        self._on_mark_selected(self.canvas._selected_id)

    def push_undo(self) -> None:
        self._flush_nudge_undo()
        self._push_undo_entry(copy.deepcopy(self._marks), copy.deepcopy(self._crop))

    def undo(self) -> None:
        self._flush_nudge_undo()
        if not self._undo_stack:
            return
        self._redo_stack.append((copy.deepcopy(self._marks), copy.deepcopy(self._crop)))
        self._redo_sel_stack.append((self.canvas._selected_id, set(self.canvas._selected_ids)))
        self._marks, self._crop = self._undo_stack.pop()
        self._persist()
        self._prune_selection_and_sync()
        self.canvas.update()

    def redo(self) -> None:
        self._flush_nudge_undo()
        if not self._redo_stack:
            return
        self._undo_stack.append((copy.deepcopy(self._marks), copy.deepcopy(self._crop)))
        if len(self._undo_stack) > 50:
            del self._undo_stack[:-50]
        self._marks, self._crop = self._redo_stack.pop()
        if self._redo_sel_stack:
            sel_id, sel_ids = self._redo_sel_stack.pop()
            self.canvas._selected_id = sel_id
            self.canvas._selected_ids = set(sel_ids)
        self._persist()
        self._prune_selection_and_sync()
        self.canvas.update()

    def copy_selected_mark(self) -> None:
        targets = self._selected_marks_in_order()
        if not targets:
            return
        self._clipboard_marks = [copy.deepcopy(m) for m in targets]
        self._clipboard_mark = copy.deepcopy(targets[0])

    def _overlay_dir(self) -> Path:
        base = self.media_dir or (Path.home() / ".labelit_overlays")
        out = base / "editor_overlays"
        out.mkdir(parents=True, exist_ok=True)
        return out

    def _save_overlay_qimage(self, qimg: QImage) -> Path | None:
        if qimg.isNull():
            return None
        dest = self._overlay_dir() / f"{uuid.uuid4()}.png"
        if not qimg.save(str(dest), "PNG"):
            return None
        return dest

    def _add_overlay_mark(
        self,
        saved_path: Path,
        nat_w: int,
        nat_h: int,
        label: str,
        *,
        center_img_pt: QPointF | None = None,
    ) -> bool:
        if nat_w <= 0 or nat_h <= 0:
            return False
        base = self.canvas._image
        bw = max(200.0, float(base.width())) if not base.isNull() else 800.0
        bh = max(200.0, float(base.height())) if not base.isNull() else 600.0
        scale = min(1.0, (bw * 0.45) / nat_w, (bh * 0.45) / nat_h)
        w = max(48.0, round(nat_w * scale, 1))
        h = max(48.0, round(nat_h * scale, 1))
        cx = center_img_pt.x() if center_img_pt is not None else bw / 2.0
        cy = center_img_pt.y() if center_img_pt is not None else bh / 2.0
        x = max(0.0, round(cx - w / 2.0, 1))
        y = max(0.0, round(cy - h / 2.0, 1))

        self.push_undo()
        mark = self.new_mark_dict(
            "image",
            {
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "image_path": str(saved_path),
                "natural_ratio": round(float(nat_w) / float(nat_h), 5),
            },
            color="#0078D4",
            width=2,
            text_content=label,
        )
        mark["style"]["opacity"] = 100
        mark["style"]["rotation"] = 0
        mark["style"]["flip_h"] = False
        mark["style"]["flip_v"] = False
        self._marks.append(mark)
        self.canvas._selected_ids = {mark["id"]}
        self.canvas._selected_id = mark["id"]
        self.set_tool("select")
        self._persist()
        self._on_mark_selected(mark["id"])
        self._refresh_options_bar()
        self.canvas.update()
        return True

    def import_image_from_qimage(
        self,
        qimg: QImage,
        name: str = "Pasted Image",
        *,
        center_img_pt: QPointF | None = None,
    ) -> bool:
        dest = self._save_overlay_qimage(qimg)
        if dest is None:
            return False
        return self._add_overlay_mark(dest, qimg.width(), qimg.height(), name, center_img_pt=center_img_pt)

    def import_image_file(self, path: Path, *, center_img_pt: QPointF | None = None) -> bool:
        if not path.is_file():
            return False
        qimg = QImage(str(path))
        if qimg.isNull():
            return False
        dest = self._save_overlay_qimage(qimg)
        if dest is None:
            return False
        return self._add_overlay_mark(dest, qimg.width(), qimg.height(), path.name, center_img_pt=center_img_pt)

    def import_image_dialog(self) -> None:
        start = str(self._source_path.parent) if self._source_path and self._source_path.parent.is_dir() else str(Path.home())
        exts = " ".join(f"*{e}" for e in sorted(_OVERLAY_IMAGE_EXTS))
        files, _ = QFileDialog.getOpenFileNames(self, "Import Image onto Canvas", start, f"Images ({exts})")
        offset = 0.0
        for f in files:
            p = Path(f)
            base = self.canvas._image
            pt = QPointF(base.width() / 2.0 + offset, base.height() / 2.0 + offset) if not base.isNull() else None
            if self.import_image_file(p, center_img_pt=pt):
                offset += 24.0

    def rotate_selected_image(self) -> None:
        mark = self.find_mark(self.canvas._selected_id)
        if not mark or mark.get("kind") != "image" or (mark.get("style") or {}).get("locked"):
            return
        self.push_undo()
        st = mark.setdefault("style", {})
        st["rotation"] = (int(st.get("rotation", 0) or 0) + 90) % 360
        self._persist()
        self.canvas.update()

    def flip_selected_image(self, *, horizontal: bool = True) -> None:
        mark = self.find_mark(self.canvas._selected_id)
        if not mark or mark.get("kind") != "image" or (mark.get("style") or {}).get("locked"):
            return
        self.push_undo()
        st = mark.setdefault("style", {})
        key = "flip_h" if horizontal else "flip_v"
        st[key] = not bool(st.get(key, False))
        self._persist()
        self.canvas.update()

    def can_paste_anything(self) -> bool:
        if self._clipboard_mark is not None or bool(self._clipboard_marks):
            return True
        cb = QApplication.clipboard()
        mime = cb.mimeData() if cb is not None else None
        if mime is None:
            return False
        if mime.hasImage():
            return True
        if mime.hasUrls():
            return any(
                Path(u.toLocalFile()).suffix.lower() in _OVERLAY_IMAGE_EXTS
                for u in mime.urls()
                if u.isLocalFile()
            )
        return False

    def paste_mark(self) -> None:
        # Check OS clipboard for pasted images or image file URLs first
        cb = QApplication.clipboard()
        mime = cb.mimeData() if cb is not None else None
        if mime is not None and not self.canvas._image.isNull():
            if mime.hasUrls():
                img_paths = [
                    Path(u.toLocalFile())
                    for u in mime.urls()
                    if u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in _OVERLAY_IMAGE_EXTS
                ]
                if img_paths:
                    offset = 0.0
                    base = self.canvas._image
                    for p in img_paths:
                        pt = QPointF(base.width() / 2.0 + offset, base.height() / 2.0 + offset)
                        if self.import_image_file(p, center_img_pt=pt):
                            offset += 24.0
                    return
            if mime.hasImage():
                qimg = mime.imageData()
                if isinstance(qimg, QImage) and not qimg.isNull():
                    self.import_image_from_qimage(qimg)
                    return

        src = self._clipboard_marks if self._clipboard_marks else ([self._clipboard_mark] if self._clipboard_mark else [])
        if not src:
            return
        self.push_undo()
        group_map: dict[str, str] = {}
        new_ids: list[str] = []
        for orig in src:
            cloned = copy.deepcopy(orig)
            cloned["id"] = str(uuid.uuid4())
            cloned["number_index"] = self.next_number()
            st = cloned.setdefault("style", {})
            old_gid = str(st.get("group_id") or "")
            if old_gid:
                if old_gid not in group_map:
                    group_map[old_gid] = str(uuid.uuid4())[:8]
                st["group_id"] = group_map[old_gid]
            _translate_mark(cloned, 18.0, 18.0)
            self._marks.append(cloned)
            new_ids.append(cloned["id"])
        self.canvas._selected_ids = set(new_ids)
        self.canvas._selected_id = new_ids[-1]
        self._persist()
        self._on_mark_selected(self.canvas._selected_id)
        self.canvas.update()

    def duplicate_selected_mark(self) -> None:
        targets = self._selected_marks_in_order()
        if not targets:
            return
        self._clipboard_marks = [copy.deepcopy(m) for m in targets]
        self._clipboard_mark = copy.deepcopy(targets[0])
        self.paste_mark()

    def delete_selected_mark(self) -> None:
        to_del = {
            m["id"]
            for m in self._marks
            if m["id"] in self.canvas._selected_ids and not (m.get("style") or {}).get("locked")
        }
        if not to_del:
            return
        self.push_undo()
        self._marks = [m for m in self._marks if m.get("id") not in to_del]
        self.canvas._selected_id = ""
        self.canvas._selected_ids.clear()
        self._persist()
        self._refresh_marks_list()
        self._on_mark_selected("")
        self.canvas.update()

    def clear_crop(self) -> None:
        if self._crop is None:
            return
        self.push_undo()
        self._crop = None
        self._persist()
        self._refresh_options_bar()
        self.canvas.update()

    def _on_canvas_committed(self) -> None:
        self._persist()
        self._refresh_marks_list()
        self._refresh_active_tool_badge()

    def _refresh_marks_list(self) -> None:
        self._syncing_list_selection = True
        self.marks_list.blockSignals(True)
        try:
            self.marks_list.clear()
            self.marks_count_pill.setText(str(len(self._marks)))
            sel_row = -1
            ec = self._colors
            muted_hid = ec["ed_text_hidden"]
            for idx, m in enumerate(self._marks):
                mid = m["id"]
                st = m.get("style") or {}
                is_locked = bool(st.get("locked"))
                is_hidden = bool(st.get("hidden"))
                gid = str(st.get("group_id") or "")
                ic_name, ic_color = mark_kind_icon_and_color(m.get("kind", ""))
                note = (m.get("note") or m.get("text_content") or "").replace("\n", " ").strip()
                et_raw = str(m.get("element_type") or "").strip()
                badge_info = element_badge_info(et_raw) if et_raw else None

                item = QListWidgetItem()
                item.setSizeHint(QSize(0, 28))
                item.setData(Qt.ItemDataRole.UserRole, mid)
                num = m.get("number_index")
                tip_parts = [f"#{num}" if num else "", m.get("kind", ""), et_raw, note]
                if is_locked:
                    tip_parts.append("Locked")
                if is_hidden:
                    tip_parts.append("Hidden")
                if gid:
                    tip_parts.append(f"Group {gid[:3]}")
                item.setToolTip(" · ".join(p for p in tip_parts if p))

                row_w = _MarkRowWidget()
                row_w.setStyleSheet("background: transparent;")
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(6, 2, 4, 2)
                rl.setSpacing(4)

                k_ico = QLabel()
                k_ico.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                mark_color = str(st.get("color") or ic_color)
                k_ico.setPixmap(lucide_pixmap(ic_name, color=muted_hid if is_hidden else mark_color, size=13))
                k_ico.setFixedSize(16, 16)
                k_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
                rl.addWidget(k_ico)

                if num:
                    n_lbl = QLabel(f"#{num}")
                    n_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                    n_lbl.setStyleSheet(
                        f"color: {muted_hid if is_hidden else ec['ed_text_muted']}; font-size: 7.5pt; font-weight: 700;"
                    )
                    n_lbl.setMinimumWidth(16)
                    rl.addWidget(n_lbl)

                if badge_info is not None:
                    code, bcol = badge_info
                    b_lbl = QLabel(code)
                    b_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                    b_lbl.setStyleSheet(pill_stylesheet(muted_hid if is_hidden else bcol, font_pt=6.5))
                    rl.addWidget(b_lbl)

                display_txt = note or m.get("kind", "").title()
                t_lbl = QLabel(display_txt)
                t_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                t_lbl.setStyleSheet(
                    f"color: {muted_hid if is_hidden else ec['ed_text']}; font-size: 8.5pt;"
                )
                rl.addWidget(t_lbl, 1)

                if gid:
                    g_ico = QLabel()
                    g_ico.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                    g_ico.setPixmap(lucide_pixmap("layers", color=ec["ed_badge_group"], size=11))
                    rl.addWidget(g_ico)

                lock_btn = QPushButton()
                lock_btn.setObjectName("iconBtn")
                lock_btn.setProperty("markAction", "lock")
                lock_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                lock_btn.setFixedSize(18, 18)
                lock_btn.setIcon(
                    lucide_icon("lock" if is_locked else "unlock", color=ec["ed_badge_lock"] if is_locked else ec["ed_icon_muted"], size=11)
                )
                lock_btn.setToolTip("Unlock mark" if is_locked else "Lock mark")
                lock_btn.clicked.connect(lambda _c=False, mk_id=mid: self._toggle_mark_lock_by_id(mk_id))
                rl.addWidget(lock_btn)

                hide_btn = QPushButton()
                hide_btn.setObjectName("iconBtn")
                hide_btn.setProperty("markAction", "hide")
                hide_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                hide_btn.setFixedSize(18, 18)
                hide_btn.setIcon(
                    lucide_icon("eye-off" if is_hidden else "eye", color=ec["ed_badge_hide"] if is_hidden else ec["ed_icon_muted"], size=11)
                )
                hide_btn.setToolTip("Show mark" if is_hidden else "Hide mark")
                hide_btn.clicked.connect(lambda _c=False, mk_id=mid: self._toggle_mark_hide_by_id(mk_id))
                rl.addWidget(hide_btn)

                self.marks_list.addItem(item)
                self.marks_list.setItemWidget(item, row_w)
                if mid in self.canvas._selected_ids:
                    item.setSelected(True)
                if mid == self.canvas._selected_id:
                    sel_row = idx
            if sel_row >= 0:
                self.marks_list.setCurrentRow(sel_row, QItemSelectionModel.SelectionFlag.NoUpdate)
        finally:
            self.marks_list.blockSignals(False)
            self._syncing_list_selection = False

    def _on_list_selection_changed(self) -> None:
        if self._syncing_list_selection:
            return
        sel_items = self.marks_list.selectedItems()
        sel_ids = {
            str(it.data(Qt.ItemDataRole.UserRole))
            for it in sel_items
            if it.data(Qt.ItemDataRole.UserRole)
        }
        cur_item = self.marks_list.currentItem()
        cur_id = str(cur_item.data(Qt.ItemDataRole.UserRole)) if cur_item else ""
        if cur_id not in sel_ids:
            cur_id = next((m["id"] for m in reversed(self._marks) if m["id"] in sel_ids), "")
        self._syncing_list_selection = True
        try:
            self.canvas._selected_ids = sel_ids
            self.canvas._selected_id = cur_id
            self._on_mark_selected(cur_id, refresh_list=False)
            self.canvas.update()
        finally:
            self._syncing_list_selection = False

    def _on_list_row_changed(self, row: int) -> None:
        if self._syncing_list_selection or row < 0:
            return
        item = self.marks_list.item(row)
        if item:
            mid = str(item.data(Qt.ItemDataRole.UserRole))
            m = self.find_mark(mid)
            self.canvas._select_with_group(m, additive=False)
            self.canvas.update()

    def _on_mark_selected(self, mark_id: str, *, refresh_list: bool = True) -> None:
        mark = self.find_mark(mark_id)
        self._loading_mark = True
        try:
            enabled = mark is not None
            self.elem_type_combo.setEnabled(enabled)
            self.mark_note_edit.setEnabled(enabled)
            is_text_mark = bool(mark and mark.get("kind") in ("text", "callout"))
            self.mark_text_edit.setEnabled(is_text_mark)
            self.mark_text_section.setVisible(is_text_mark)
            self.btn_lock_mark.setEnabled(enabled)
            self.btn_hide_mark.setEnabled(enabled)
            if mark:
                st = mark.get("style") or {}
                self.elem_type_combo.setCurrentText(mark.get("element_type") or "")
                self.mark_note_edit.setPlainText(mark.get("note") or "")
                self.mark_text_edit.setText(mark.get("text_content") or "")
                self.btn_lock_mark.setIcon(
                    lucide_icon("unlock" if st.get("locked") else "lock", color=self._colors["ed_text"], size=13)
                )
                self.btn_hide_mark.setIcon(
                    lucide_icon("eye-off" if st.get("hidden") else "eye", color=self._colors["ed_text"], size=13)
                )
                # Sync top options bar to selected mark
                self.color_btn.set_color(st.get("color") or self.canvas._color)
                self.thickness_btn.set_value(int(st.get("width") or self.canvas._thickness))
                self.fill_btn.set_color(str(st.get("fill_color") or ""))
                idx_op = self.opacity_combo.findData(int(st.get("opacity", 100)))
                if idx_op >= 0:
                    self.opacity_combo.blockSignals(True)
                    self.opacity_combo.setCurrentIndex(idx_op)
                    self.opacity_combo.blockSignals(False)
                idx_ls = self.line_style_combo.findData(str(st.get("line_style") or "solid"))
                if idx_ls >= 0:
                    self.line_style_combo.blockSignals(True)
                    self.line_style_combo.setCurrentIndex(idx_ls)
                    self.line_style_combo.blockSignals(False)
                idx_as = self.arrow_style_combo.findData(str(st.get("arrow_style") or "end"))
                if idx_as >= 0:
                    self.arrow_style_combo.blockSignals(True)
                    self.arrow_style_combo.setCurrentIndex(idx_as)
                    self.arrow_style_combo.blockSignals(False)
                idx_fs = self.font_size_combo.findData(int(st.get("font_size") or 14))
                if idx_fs >= 0:
                    self.font_size_combo.blockSignals(True)
                    self.font_size_combo.setCurrentIndex(idx_fs)
                    self.font_size_combo.blockSignals(False)
                self.bold_btn.blockSignals(True)
                self.bold_btn.setChecked(bool(st.get("bold", True)))
                self.bold_btn.blockSignals(False)
                self.text_bg_btn.set_color(str(st.get("text_bg") if "text_bg" in st else self._colors["ed_text_bg_default"]))
            else:
                self.elem_type_combo.setCurrentText("")
                self.mark_note_edit.setPlainText("")
                self.mark_text_edit.setText("")
        finally:
            self._loading_mark = False
        if refresh_list:
            self._refresh_marks_list()
        self._refresh_options_bar()

    def _on_mark_meta_edited(self) -> None:
        if self._loading_mark:
            return
        mark = self.find_mark(self.canvas._selected_id)
        if not mark:
            return
        mark["element_type"] = self.elem_type_combo.currentText().strip()
        mark["note"] = self.mark_note_edit.toPlainText()
        if mark.get("kind") in ("text", "callout"):
            mark["text_content"] = self.mark_text_edit.text()
        self._persist()
        self._refresh_marks_list()
        self.canvas.update()

    def _persist(self) -> bool:
        self._marks_dirty = True
        if not self._owner_id:
            return False
        self.set_save_state("saving")
        try:
            self.store.replace_image_state(self._owner_kind, self._owner_id, self._marks, self._crop)
        except Exception as exc:
            _log.exception("Failed to save editor marks for %s:%s", self._owner_kind, self._owner_id)
            self._marks_dirty = True
            self.set_save_state("error", str(exc))
            return False
        self._marks_dirty = False
        if not self._item_meta_dirty:
            self.set_save_state("saved")
        self.state_saved.emit(self._owner_kind, self._owner_id)
        return True

    def close_editor(self) -> None:
        self._flush_nudge_undo()
        self.flush_meta()
        if self._marks_dirty:
            self._persist()
        self.closed.emit()
