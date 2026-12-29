"""Workflow Canvas (Phase 1 shell): grid, pan, zoom, Fit, empty state, and autosaved viewport.

Mapping only — never executes, automates, moves, renames, or modifies real files.
Built purely on PySide6 QGraphicsView / QGraphicsScene (LGPL-3.0, zero extra dependencies).
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QMouseEvent,
    QPainter,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import resolve_theme, theme_colors
from app.ui.visuals import pill_stylesheet

MIN_ZOOM = 0.15
MAX_ZOOM = 4.0
SCENE_RECT = QRectF(-4000.0, -3000.0, 8000.0, 6000.0)


def _current_palette_colors() -> tuple[str, dict[str, str]]:
    app = QApplication.instance()
    mode = "dark_modern"
    if isinstance(app, QApplication):
        bg = app.palette().window().color()
        mode = "light" if bg.lightness() > 140 else "dark_modern"
    eff = resolve_theme(mode)
    return eff, theme_colors(eff)


class _WorkflowGraphicsView(QGraphicsView):
    """Crisp dot-grid QGraphicsView with smooth pan (middle-drag, Space+drag, hand tool) and wheel zoom."""

    viewport_changed = Signal()
    zoom_changed = Signal(float)

    def __init__(self, scene: QGraphicsScene, parent: QWidget | None = None):
        super().__init__(scene, parent)
        self._zoom: float = 1.0
        self._tool: str = "pan"  # Phase 1 default so dragging immediately pans smoothly
        self._space_held = False
        self._mid_panning = False
        self._pan_start = QPoint()
        self._suppress_emit = False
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
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        self.horizontalScrollBar().valueChanged.connect(self._emit_viewport_changed)
        self.verticalScrollBar().valueChanged.connect(self._emit_viewport_changed)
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
        # Keep dots crisp & fast even when zoomed far out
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
        # Subtle origin crosshairs so users always have a spatial anchor when panning an empty canvas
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
    """Embedded n8n-inspired Workflow Canvas panel (Phase 1: shell, grid, pan, zoom, Fit, autosave)."""

    closed = Signal()
    status_hint = Signal(str)
    workflow_changed = Signal(str)  # workflow_id

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._workflow_id: str = ""
        self._workspace_id: str = ""
        self._workflow_name: str = "Main Workflow"
        self._dirty = False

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
        self.select_btn.setFixedHeight(28)
        self.select_btn.setToolTip("Select tool (V) — Ready for file & step nodes in Phase 2")
        self.select_btn.clicked.connect(lambda: self._set_tool("select"))
        tb.addWidget(self.select_btn)

        self.pan_btn = QPushButton("Pan")
        self.pan_btn.setCheckable(True)
        self.pan_btn.setChecked(True)
        self.pan_btn.setFixedHeight(28)
        self.pan_btn.setToolTip("Pan tool (H / Space / Middle-drag) — Drag to move around the canvas")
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

        # ---- Canvas body with transparent empty-state & bottom-left zoom pill ----
        self.canvas_host = QWidget()
        self.canvas_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        host_lay = QVBoxLayout(self.canvas_host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        host_lay.setSpacing(0)

        self.scene = QGraphicsScene(SCENE_RECT, self)
        self.view = _WorkflowGraphicsView(self.scene, self.canvas_host)
        self.view.viewport_changed.connect(self._on_viewport_changed)
        self.view.zoom_changed.connect(self._on_zoom_changed)
        host_lay.addWidget(self.view, 1)

        # Empty-state overlay (mouse-transparent so panning & zooming work anywhere!)
        self.empty_card = QFrame(self.canvas_host)
        self.empty_card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.empty_card.setFixedWidth(430)
        ec_lay = QVBoxLayout(self.empty_card)
        ec_lay.setContentsMargins(28, 22, 28, 22)
        ec_lay.setSpacing(8)
        ec_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.empty_icon = QLabel()
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ec_lay.addWidget(self.empty_icon)

        self.empty_title = QLabel("Empty workflow canvas")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title.setStyleSheet("font-size: 11pt; font-weight: 600;")
        ec_lay.addWidget(self.empty_title)

        self.empty_sub = QLabel(
            "Drag to pan · Scroll to zoom · Autosaves per workspace\n"
            "File nodes & connections arrive in Phases 2–3."
        )
        self.empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub.setWordWrap(True)
        ec_lay.addWidget(self.empty_sub)

        # Floating bottom-left zoom pill (matching approved layout mockup)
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

        root.addWidget(self.canvas_host, 1)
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
        tool_btn_qss = (
            f"QPushButton {{ background: transparent; color: {text}; border: 1px solid transparent; "
            f"border-radius: 4px; padding: 2px 10px; font-size: 8.5pt; }}"
            f"QPushButton:hover {{ background: {c['hover_bg']}; }}"
            f"QPushButton:checked {{ background: {sel_bg}; border: 1px solid {primary}; color: {c['text_strong']}; }}"
        )
        self.select_btn.setStyleSheet(tool_btn_qss)
        self.pan_btn.setStyleSheet(tool_btn_qss)

        accent = "#4FC1FF" if eff == "dark" else "#0066CC"
        self.wf_icon_lbl.setPixmap(lucide_pixmap("workflow", color=accent, size=18))
        self.select_btn.setIcon(lucide_icon("mouse-pointer-2", color=text, size=14))
        self.pan_btn.setIcon(lucide_icon("hand", color=text, size=14))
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
        self._reposition_overlays()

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
        self.empty_card.setVisible(len(self.scene.items()) == 0)

    def eventFilter(self, obj: QWidget, event: QEvent) -> bool:  # noqa: N802
        if obj is self.canvas_host and event.type() == QEvent.Type.Resize:
            self._reposition_overlays()
        return super().eventFilter(obj, event)

    def open_for_workspace(self, workspace_id: str, workspace_name: str | None = None) -> dict[str, Any]:
        """Load (or create) the default workflow for a workspace and restore its saved viewport."""
        self.flush_save()
        wf = self.store.get_or_create_default_workflow(workspace_id, name=workspace_name)
        self._workspace_id = workspace_id
        self._workflow_id = str(wf["id"])
        # Always display current workspace name if caller provided it, keeping title bar in sync
        display_name = (workspace_name or str(wf.get("name") or "") or "Main Workflow").strip()
        self._workflow_name = display_name
        self.wf_title_lbl.setText(display_name)
        self.view.set_viewport_state(wf.get("viewport") or {})
        self._dirty = False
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
        self._dirty = True
        self._save_timer.start()

    def _emit_status_hint(self) -> None:
        tool_name = "Pan" if self.pan_btn.isChecked() else "Select"
        pct = int(round(self.view.zoom_level() * 100))
        node_count = len(self.scene.items())
        self.status_hint.emit(
            f"{tool_name} · {pct}% · {node_count} node(s) · Mapping only (no automation)"
        )

    def flush_save(self) -> None:
        self._save_timer.stop()
        if not self._dirty or not self._workflow_id:
            return
        try:
            self.store.save_workflow_viewport(self._workflow_id, self.view.get_viewport_state())
            self._dirty = False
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
