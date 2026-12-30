"""Workflow canvas graphics items, view, edge popup, and probe helpers."""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

_LOG = logging.getLogger(__name__)

from PySide6.QtCore import (
    QEvent,
    QMimeData,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDrag,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from app.services.win_nav import (
    get_network_drive_roots,
    is_network_or_unc_path,
    reveal_in_windows_explorer,
)
from app.ui.dialog_base import ask_confirm, ask_text, pick_color
from app.ui.inspector_pane import InspectorPane
from app.ui.shortcuts import effective_shortcut
from app.ui.widgets import FlowLayout
from app.ui.workflow_details import (
    WorkflowMentionNoteEdit,
    WorkflowProgressPill,
    find_relocated_file_for_record,
)
from app.ui.workflow_nav import (
    WorkflowMinimap,
    WorkflowSearchBar,
    compute_left_to_right_layout,
)
from app.ui.workflow_nodes import (
    GroupFrameItem,
    STEP_H,
    STEP_ORDER,
    STEP_SPECS,
    STEP_W,
    STICKY_H,
    STICKY_W,
    StepNodeItem,
    StickyNodeItem,
    parse_meta,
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
PORT_HIT_RADIUS = 14.0
PORT_SNAP_RADIUS = 28.0
GRID_SIZE = 24.0
MAX_UNDO = 60
COMMON_EDGE_LABELS = (
    "approved",
    "changes needed",
    "send to Dai",
    "send to Punch",
    "send to Sheet",
)


def _current_palette_colors() -> tuple[str, dict[str, str]]:
    app = QApplication.instance()
    mode = "dark_modern"
    if isinstance(app, QApplication):
        bg = app.palette().window().color()
        mode = "light" if bg.lightness() > 140 else "dark_modern"
    eff = resolve_theme(mode)
    return eff, theme_colors(eff)


def _status_accent_hex(status: str, missing: bool, colors: dict[str, str] | None = None) -> str:
    c = colors or theme_colors("dark")
    if missing:
        return c["wf_status_missing"]
    st = (status or "unlabeled").lower()
    if st == "done":
        return c["wf_status_done"]
    if st == "in_progress":
        return c["wf_status_in_progress"]
    return c["wf_status_unlabeled"]


def _can_accept_mime(mime: QMimeData | None) -> bool:
    return bool(mime is not None and (mime.hasFormat(LABELIT_PATHS_MIME) or mime.hasUrls()))


def _bezier_edge_geometry(
    p1: QPointF,
    p2: QPointF,
    *,
    rework_top_y: float | None = None,
    same_col_down: bool = False,
) -> tuple[QPainterPath, QPolygonF]:
    """Compute directional cubic Bezier path & arrowhead (with high arched rework loops)."""
    dx = p2.x() - p1.x()
    if same_col_down:
        # Clean solid drop-bend down to a stacked step in the same column (never misread as rework)
        mid_y = (p1.y() + p2.y()) / 2.0
        c1 = QPointF(p1.x() + 42.0, mid_y)
        c2 = QPointF(p2.x() - 42.0, mid_y)
    elif rework_top_y is not None or dx < -12.0:
        # Elevated arch cleanly ABOVE intermediate nodes so rework arrows never overlap forward edges/cards
        top_y = rework_top_y if rework_top_y is not None else (min(p1.y(), p2.y()) - 92.0)
        lift = max(84.0, max(p1.y(), p2.y()) - top_y)
        out_x = 56.0
        c1 = QPointF(p1.x() + out_x, top_y - lift * 0.25)
        c2 = QPointF(p2.x() - out_x, top_y - lift * 0.25)
    else:
        ctrl = max(56.0, min(220.0, abs(dx) * 0.5))
        c1 = QPointF(p1.x() + ctrl, p1.y())
        c2 = QPointF(p2.x() - ctrl, p2.y())

    path = QPainterPath(p1)
    path.cubicTo(c1, c2, p2)

    # Tangent at t=1 is (p2 - c2); fallback to chord if degenerate
    tx = p2.x() - c2.x()
    ty = p2.y() - c2.y()
    if math.hypot(tx, ty) < 1e-3:
        tx = p2.x() - p1.x()
        ty = p2.y() - p1.y()
    angle = math.atan2(ty, tx)
    arrow_len = 10.5
    arrow_half_w = 5.0
    # Seat tip cleanly against the outer rim of the 5.5px port circle (never overlaps the port)
    tip = QPointF(p2.x() - 6.0 * math.cos(angle), p2.y() - 6.0 * math.sin(angle))
    left = QPointF(
        tip.x() - arrow_len * math.cos(angle) + arrow_half_w * math.sin(angle),
        tip.y() - arrow_len * math.sin(angle) - arrow_half_w * math.cos(angle),
    )
    right = QPointF(
        tip.x() - arrow_len * math.cos(angle) - arrow_half_w * math.sin(angle),
        tip.y() - arrow_len * math.sin(angle) + arrow_half_w * math.cos(angle),
    )
    arrow = QPolygonF([tip, left, right])
    return path, arrow


def _default_file_probe(path_str: str) -> tuple[str, str]:
    """Read-only off-UI-thread existence probe distinguishing missing vs network/IO offline."""
    if not path_str:
        return "missing", "No path recorded"
    try:
        st = os.stat(path_str)
        import stat as _stat
        return ("ok", "") if _stat.S_ISREG(st.st_mode) else ("missing", "Path is not a regular file")
    except FileNotFoundError:
        return "missing", "File not found on disk"
    except NotADirectoryError:
        return "missing", "Parent folder no longer exists"
    except (PermissionError, OSError) as exc:
        # Windows unreachable SMB / network / disconnected drive error codes
        winerr = getattr(exc, "winerror", None)
        if winerr in (53, 55, 64, 67, 121, 1231, 1232, 1236, 1326, 2250, 3, 15, 21):
            if winerr == 3 and not is_network_or_unc_path(path_str):
                return "missing", "Parent folder not found"
            return "offline", f"Unreachable path ({exc.strerror or winerr})"
        if is_network_or_unc_path(path_str):
            return "offline", f"Network path unreachable ({exc.strerror or exc})"
        return "missing", str(exc.strerror or exc)


class _HealthBridge(QObject):
    """Thread-safe Qt signal relay for async file-health probes and SHA-256 relocation scans."""

    probe_done = Signal(int, int, str, str, str)  # (health_gen, node_probe_gen, node_id, state, reason)
    reloc_done = Signal(int, str, str)  # (reloc_gen, node_id, relocated_path)
    reloc_scan_finished = Signal(int, bool)  # (reloc_gen, cancelled_or_timed_out)
    export_progress = Signal(int, int, int, str)  # (export_gen, done, total, label)
    export_finished = Signal(int, object)  # (export_gen, WorkflowExportResult | Exception)


class _FnRunnable(QRunnable):
    """Tiny QRunnable wrapper for isolated QThreadPool execution."""

    def __init__(self, fn: Callable[[], None]):
        super().__init__()
        self.setAutoDelete(True)
        self._fn = fn

    def run(self) -> None:
        self._fn()


class _FileNodeItem(QGraphicsObject):
    """n8n-inspired rounded file node with thumbnail, status dot, and easy-to-grab ports."""

    position_changed = Signal(str, float, float)  # (node_id, x, y)
    geometry_changed = Signal(str)  # (node_id) — live wire follow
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
        self._health_state: str = "checking"  # "ok" | "checking" | "missing" | "offline"
        self._health_reason: str = ""
        self._missing: bool = False
        self._relocated_path: str = ""
        self._pixmap: QPixmap | None = None
        self._theme_eff = theme_eff
        self._colors = colors or theme_colors("dark")
        self._suppress_pos_signal = True
        self._hovered = False
        self._hovered_port: str | None = None
        self._snap_port: str | None = None

        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setZValue(2.0)
        self.setPos(float(node_data.get("x", 0.0) or 0.0), float(node_data.get("y", 0.0) or 0.0))
        self.update_from_record(node_data.get("file_record"), fallback_title=self._title)
        self._suppress_pos_signal = False

    def file_path(self) -> str:
        return self._file_path

    def title(self) -> str:
        return self._title

    def status(self) -> str:
        return self._status

    def health_state(self) -> str:
        return self._health_state

    def health_reason(self) -> str:
        return self._health_reason

    def is_offline(self) -> bool:
        return self._health_state == "offline"

    def is_missing(self) -> bool:
        return self._health_state == "missing"

    def _sync_health_tooltip(self) -> None:
        if self._health_state == "offline":
            why = self._health_reason or "Network drive may be disconnected or unreachable"
            self.setToolTip(f"{self._title}\nOffline / Unreachable — {why}\n{self._file_path}")
        elif self._health_state == "missing":
            if self._relocated_path:
                kind_lbl = "Renamed" if Path(self._relocated_path).parent == Path(self._file_path).parent else "Moved"
                self.setToolTip(
                    f"{self._title}\n{kind_lbl} → {self._relocated_path}\nClick to review and relink (never moves real files)"
                )
            else:
                why = self._health_reason or "Missing file on disk"
                self.setToolTip(f"{self._title}\n{why}\n{self._file_path}" if self._file_path else f"{self._title}\n{why}")
        elif self._health_state == "checking":
            self.setToolTip(f"{self._title}\nChecking file availability…\n{self._file_path}")
        else:
            st_txt = status_tooltip(self._status)
            self.setToolTip(f"{self._title}\n{self._ext_label} · {st_txt}\n{self._file_path}" if self._file_path else self._title)

    def set_health_state(self, state: str, reason: str = "") -> None:
        st = state if state in ("ok", "checking", "missing", "offline") else "missing"
        self._health_state = st
        self._health_reason = str(reason or "").strip()
        self._missing = st == "missing"
        if st != "missing":
            self._relocated_path = ""
        self._sync_health_tooltip()
        self.update()

    def relocated_path(self) -> str:
        return self._relocated_path

    def set_relocated_path(self, path_str: str) -> None:
        val = str(path_str or "")
        if val != self._relocated_path:
            self._relocated_path = val
            self._sync_health_tooltip()
            self.update()

    def port_local_pos(self, port: str) -> QPointF:
        return QPointF(NODE_W if port == "out" else 0.0, NODE_H / 2.0)

    def port_scene_pos(self, port: str) -> QPointF:
        return self.mapToScene(self.port_local_pos(port))

    def port_at(self, local_pos: QPointF) -> str | None:
        p_out = self.port_local_pos("out")
        if math.hypot(local_pos.x() - p_out.x(), local_pos.y() - p_out.y()) <= PORT_HIT_RADIUS:
            return "out"
        p_in = self.port_local_pos("in")
        if math.hypot(local_pos.x() - p_in.x(), local_pos.y() - p_in.y()) <= PORT_HIT_RADIUS:
            return "in"
        return None

    def set_snap_port(self, port: str | None) -> None:
        if self._snap_port != port:
            self._snap_port = port
            self.update()

    def apply_theme(self, theme_eff: str, colors: dict[str, str]) -> None:
        self._theme_eff = theme_eff
        self._colors = colors
        self.update()

    def update_from_record(
        self, rec: dict[str, Any] | None, *, fallback_title: str = ""
    ) -> None:
        if rec is None:
            self._title = fallback_title or self._title or "Missing file"
            self._ext_label = "FILE"
            self._status = "unlabeled"
            self._file_path = ""
            self.set_health_state("missing", "Missing from database")
            return

        resolved = str(rec.get("resolved_path") or "")
        path_changed = resolved != self._file_path
        self._file_path = resolved
        self._title = str(rec.get("name") or fallback_title or Path(resolved).name or "File")
        ext = (Path(self._title).suffix or str(rec.get("ext") or "")).lstrip(".").upper()
        self._ext_label = ext[:5] if ext else "FILE"
        self._status = str(rec.get("status") or "unlabeled")
        if not resolved:
            self.set_health_state("missing", "No path recorded")
        elif path_changed:
            self.set_health_state("checking")
        else:
            self._sync_health_tooltip()
            self.update()

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self.update()

    def card_size(self) -> tuple[float, float]:
        return NODE_W, NODE_H

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-16.0, -8.0, NODE_W + 32.0, NODE_H + 16.0)

    def shape(self) -> QPainterPath:  # noqa: N802
        p = QPainterPath()
        p.addRoundedRect(QRectF(0.0, 0.0, NODE_W, NODE_H), 8.0, 8.0)
        p.addEllipse(self.port_local_pos("in"), PORT_HIT_RADIUS, PORT_HIT_RADIUS)
        p.addEllipse(self.port_local_pos("out"), PORT_HIT_RADIUS, PORT_HIT_RADIUS)
        return p

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: N802
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        card_rect = QRectF(0.0, 0.0, NODE_W, NODE_H)
        selected = self.isSelected()
        is_dark = self._theme_eff == "dark"

        c = self._colors
        bg = QColor(c["wf_node_bg"])
        tile_bg = QColor(c["wf_node_tile_bg"])
        if selected:
            border_col = QColor(c["wf_node_sel_border"])
            border_w = 2.0
        elif self._hovered:
            border_col = QColor(c["wf_node_hover_border"])
            border_w = 1.4
        elif self._health_state == "offline":
            border_col = QColor(c["wf_minimap_node_unlabeled"])
            border_w = 1.4
        elif self._missing:
            border_col = QColor(c["wf_status_relocated"] if self._relocated_path else c["wf_status_missing"])
            border_w = 1.5
        else:
            border_col = QColor(c["wf_node_border"])
            border_w = 1.0

        shadow_col = QColor(c["wf_node_shadow"])
        shadow_col.setAlpha(68 if is_dark else 26)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow_col)
        painter.drawRoundedRect(card_rect.translated(0.0, 2.0), 8.0, 8.0)

        painter.setBrush(bg)
        painter.setPen(QPen(border_col, border_w))
        painter.drawRoundedRect(card_rect, 8.0, 8.0)

        accent_hex = (
            c["wf_minimap_node_unlabeled"]
            if self._health_state == "offline"
            else (
                c["wf_status_relocated"]
                if (self._missing and self._relocated_path)
                else _status_accent_hex(self._status, self._missing, c)
            )
        )
        if self._missing or self._health_state == "offline" or self._status in ("done", "in_progress"):
            clip = QPainterPath()
            clip.addRoundedRect(card_rect, 8.0, 8.0)
            painter.save()
            painter.setClipPath(clip)
            painter.fillRect(QRectF(0.0, 0.0, NODE_W, 3.0), QColor(accent_hex))
            painter.restore()

        tile_rect = QRectF(12.0, 14.0, 48.0, 48.0)
        painter.setBrush(tile_bg)
        painter.setPen(QPen(QColor(c["wf_node_tile_border"]), 1.0))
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
            painter.setPen(QColor(c["wf_status_missing"] if self._missing else c["muted"]))
            painter.drawText(tile_rect, Qt.AlignmentFlag.AlignCenter, "!" if self._missing else self._ext_label)

        badge_pm = status_shape_pixmap(self._status, size=13, dpr=2.0)
        badge_bg_rect = QRectF(6.0, 8.0, 18.0, 18.0)
        badge_ring = QColor(c["wf_node_badge_ring"])
        badge_ring.setAlpha(225 if is_dark else 235)
        painter.setBrush(badge_ring)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(badge_bg_rect)
        if self._health_state == "offline":
            badge_bg = QColor(c["wf_minimap_node_unlabeled"])
            painter.setBrush(badge_bg)
            painter.drawEllipse(QRectF(9.0, 11.0, 12.0, 12.0))
            wf = QFont("Segoe UI", 7)
            wf.setBold(True)
            painter.setFont(wf)
            painter.setPen(QColor(c["wf_node_badge_text"]))
            painter.drawText(QRectF(9.0, 11.0, 12.0, 12.0), Qt.AlignmentFlag.AlignCenter, "⊘")
        elif self._missing:
            is_ren = bool(self._relocated_path)
            badge_bg = QColor(c["wf_status_relocated"] if is_ren else c["wf_status_missing"])
            painter.setBrush(badge_bg)
            painter.drawEllipse(QRectF(9.0, 11.0, 12.0, 12.0))
            wf = QFont("Segoe UI", 7)
            wf.setBold(True)
            painter.setFont(wf)
            painter.setPen(QColor(c["wf_node_badge_text"]))
            painter.drawText(QRectF(9.0, 11.0, 12.0, 12.0), Qt.AlignmentFlag.AlignCenter, "⇄" if is_ren else "!")
        else:
            painter.drawPixmap(QPointF(8.5, 10.5), badge_pm)

        text_x = 70.0
        text_w = NODE_W - text_x - 14.0
        title_font = QFont("Segoe UI", 9)
        title_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(c["text_strong"] if selected else c["text"]))
        elided_title = QFontMetrics(title_font).elidedText(self._title, Qt.TextElideMode.ElideMiddle, int(text_w))
        painter.drawText(QRectF(text_x, 18.0, text_w, 20.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_title)

        sub_font = QFont("Segoe UI", 7)
        painter.setFont(sub_font)
        if self._health_state == "offline":
            sub_txt = f"{self._ext_label} · Offline (unreachable)"
            painter.setPen(QColor(c["wf_minimap_node_unlabeled"]))
        elif self._health_state == "checking":
            sub_txt = f"{self._ext_label} · Checking…"
            painter.setPen(QColor(c["muted"]))
        elif self._missing:
            if self._relocated_path:
                is_same_dir = Path(self._relocated_path).parent == Path(self._file_path).parent
                sub_txt = "Renamed · click to relink" if is_same_dir else "Moved · click to relink"
                painter.setPen(QColor(c["wf_status_relocated"]))
            else:
                sub_txt = f"{self._ext_label} · Missing file"
                painter.setPen(QColor(c["wf_status_missing"]))
        else:
            sub_txt = f"{self._ext_label} · {status_tooltip(self._status)}"
            painter.setPen(QColor(c["muted"]))
        elided_sub = QFontMetrics(sub_font).elidedText(sub_txt, Qt.TextElideMode.ElideRight, int(text_w))
        painter.drawText(QRectF(text_x, 40.0, text_w, 16.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_sub)

        # Easy-to-grab input/output ports with hover & snap glow highlight
        for port_name in ("in", "out"):
            pt = self.port_local_pos(port_name)
            hot = (self._hovered_port == port_name) or (self._snap_port == port_name)
            if hot:
                halo = QColor(c["wf_port_highlight"])
                halo.setAlpha(78)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(halo)
                painter.drawEllipse(pt, 12.0, 12.0)
                painter.setBrush(QColor(c["wf_port_highlight"]))
                painter.setPen(QPen(QColor(c["wf_port_snap"]), 2.0))
                painter.drawEllipse(pt, 7.0, 7.0)
            else:
                port_bg = QColor(c["wf_port_fill"])
                port_bd = QColor(
                    c["wf_port_highlight"] if (selected or self._hovered) else c["wf_port_border"]
                )
                painter.setBrush(port_bg)
                painter.setPen(QPen(port_bd, 1.8))
                painter.drawEllipse(pt, 5.5, 5.5)

        painter.restore()

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: Any) -> Any:  # noqa: N802
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.geometry_changed.emit(self.node_id)
            if not self._suppress_pos_signal:
                pos = value
                self.position_changed.emit(self.node_id, float(pos.x()), float(pos.y()))
        return super().itemChange(change, value)

    def hoverEnterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self._hovered_port = self.port_at(event.pos())
        self.setCursor(Qt.CursorShape.CrossCursor if self._hovered_port else Qt.CursorShape.OpenHandCursor)
        self.update()
        super().hoverEnterEvent(event)

    def hoverMoveEvent(self, event) -> None:  # noqa: N802
        np = self.port_at(event.pos())
        if np != self._hovered_port:
            self._hovered_port = np
            self.setCursor(Qt.CursorShape.CrossCursor if np else Qt.CursorShape.OpenHandCursor)
            self.update()
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._hovered_port = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.update()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self.setCursor(Qt.CursorShape.CrossCursor if self._hovered_port else Qt.CursorShape.OpenHandCursor)
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.context_menu_requested.emit(self.node_id, event.screenPos())
        event.accept()


class _EdgeLabelPopup(QFrame):
    """Floating inline edge-label editor shown on arrow double-click (Enter saves, Esc cancels)."""

    saved = Signal(str, str)  # (edge_id, new_label)
    cancelled = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.edge_id = ""
        self.setVisible(False)
        self.setFixedWidth(300)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(4)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("e.g. approved, send to Dai")
        self.edit.returnPressed.connect(self._commit)
        self.edit.installEventFilter(self)
        row.addWidget(self.edit, 1)

        self.save_btn = QPushButton()
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setFixedSize(26, 26)
        self.save_btn.setToolTip("Save label (Enter)")
        self.save_btn.clicked.connect(self._commit)
        row.addWidget(self.save_btn)

        self.cancel_btn = QPushButton()
        self.cancel_btn.setObjectName("iconBtn")
        self.cancel_btn.setFixedSize(26, 26)
        self.cancel_btn.setToolTip("Cancel (Esc)")
        self.cancel_btn.clicked.connect(self.cancel)
        row.addWidget(self.cancel_btn)
        lay.addLayout(row)

        self.chips_host = QWidget()
        self.chips_flow = FlowLayout(self.chips_host, margin=0, h_spacing=4, v_spacing=4)
        lay.addWidget(self.chips_host)

    def apply_theme(self, eff: str, c: dict[str, str]) -> None:
        self.setStyleSheet(
            f"QFrame {{ background-color: {c['wf_popup_bg']}; border: 1px solid {c['primary']}; border-radius: 7px; }}"
        )
        self.save_btn.setIcon(lucide_icon("check", color=c["wf_node_badge_text"], size=14))
        self.cancel_btn.setIcon(lucide_icon("x", color=c["text"], size=14))

    def open_for(self, edge_id: str, current_label: str, suggestions: list[str], anchor: QPoint, host_size: QSize) -> None:
        self.edge_id = edge_id
        self.edit.setText(current_label)
        self._rebuild_chips(suggestions)
        self.adjustSize()
        w = max(290, self.width())
        chips_h = self.chips_flow.heightForWidth(w - 16)
        if chips_h > 0:
            self.chips_host.setFixedHeight(chips_h)
        h = max(72, 16 + 28 + 6 + max(20, chips_h))
        x = max(10, min(host_size.width() - w - 10, anchor.x() - w // 2))
        y = max(10, min(host_size.height() - h - 10, anchor.y() - h // 2))
        self.setGeometry(x, y, w, h)
        self.setVisible(True)
        self.raise_()
        self.edit.setFocus()
        self.edit.selectAll()

    def _rebuild_chips(self, suggestions: list[str]) -> None:
        while self.chips_flow.count():
            ch = self.chips_flow.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        eff, c = _current_palette_colors()
        qss = (
            f"QPushButton {{ background: {c['chip_bg']}; color: {c['chip_fg']}; "
            f"border: 1px solid {c['chip_border']}; border-radius: 10px; padding: 1px 7px; font-size: 7.5pt; }}"
            f"QPushButton:hover {{ background: {c['sel_bg']}; border-color: {c['primary']}; color: {c['text_strong']}; }}"
        )
        for text in suggestions[:8]:
            b = QPushButton(text)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(qss)
            b.setToolTip(f"Use label '{text}'")
            b.clicked.connect(lambda _ck=False, t=text: self._pick_chip(t))
            self.chips_flow.addWidget(b)

    def _pick_chip(self, text: str) -> None:
        self.edit.setText(text)
        self.edit.setFocus()
        self.edit.setCursorPosition(len(text))

    def _commit(self) -> None:
        if not self.isVisible():
            return
        eid = self.edge_id
        txt = " ".join(self.edit.text().splitlines()).strip()
        self.setVisible(False)
        self.saved.emit(eid, txt)

    def cancel(self) -> None:
        if not self.isVisible():
            return
        self.setVisible(False)
        self.cancelled.emit()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.edit and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.cancel()
                return True
        return super().eventFilter(obj, event)


class _WorkflowEdgeItem(QGraphicsObject):
    """Curved directional Bezier connection with readable label pill, note icon, and reconnect handles."""

    context_menu_requested = Signal(str, object)  # (edge_id, global_pos)
    edit_label_requested = Signal(str)  # (edge_id)

    def __init__(
        self,
        edge_data: dict[str, Any],
        source_node: _FileNodeItem,
        target_node: _FileNodeItem,
        *,
        theme_eff: str = "dark",
        colors: dict[str, str] | None = None,
        parent: QGraphicsItem | None = None,
    ):
        super().__init__(parent)
        self.edge_id = str(edge_data["id"])
        self.source_node_id = str(source_node.node_id)
        self.target_node_id = str(target_node.node_id)
        self.source_port = str(edge_data.get("source_port") or "out")
        self.target_port = str(edge_data.get("target_port") or "in")
        self.label: str = str(edge_data.get("label") or "")
        self.note: str = str(edge_data.get("note") or "")
        self._source_node = source_node
        self._target_node = target_node
        self._theme_eff = theme_eff
        self._colors = colors or theme_colors("dark")
        self._hovered = False
        self._p1 = QPointF()
        self._p2 = QPointF()
        self._path = QPainterPath()
        self._arrow = QPolygonF()
        self._label_center: QPointF | None = None
        self._pill_scale: float = 1.0
        self._pill_rect = QRectF()
        self._rework_top_y: float | None = None
        self.is_rework: bool = False

        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setAcceptHoverEvents(True)
        self.setZValue(0.5)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_geometry()

    def has_badge(self) -> bool:
        return bool(self.label.strip() or self.note.strip())

    def set_meta(self, label: str, note: str) -> None:
        self.prepareGeometryChange()
        self.label = " ".join(str(label or "").splitlines()).strip()
        self.note = str(note or "")
        self._refresh_tooltip()
        self._recompute_pill_rect()
        self.update()

    def _refresh_tooltip(self) -> None:
        parts = []
        if self.label.strip():
            parts.append(self.label.strip())
        if self.note.strip():
            snippet = self.note.strip().replace("\n", " ")[:180]
            parts.append(f"Note: {snippet}")
        if not parts:
            parts.append("Double-click to add label")
        self.setToolTip("\n".join(parts))

    def set_endpoints(self, source_node: _FileNodeItem, target_node: _FileNodeItem) -> None:
        self._source_node = source_node
        self._target_node = target_node
        self.source_node_id = source_node.node_id
        self.target_node_id = target_node.node_id
        self.update_geometry()

    def apply_theme(self, theme_eff: str, colors: dict[str, str]) -> None:
        self._theme_eff = theme_eff
        self._colors = colors
        self.update()

    def midpoint_scene_pos(self) -> QPointF:
        return self._path.pointAtPercent(0.5)

    def estimate_pill_size(self, zoom: float) -> QSize:
        """Return pill dimensions in scene coords, keeping text readable at any zoom."""
        if not self.has_badge():
            return QSize(0, 0)
        scale = max(0.75, min(2.4, 1.0 / max(0.25, float(zoom or 1.0))))
        f = QFont("Segoe UI", 8)
        f.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        txt = self.label.strip()
        text_w = fm.horizontalAdvance(txt) if txt else 0
        icon_w = 15 if self.note.strip() else 0
        gap = 5 if (txt and icon_w) else 0
        raw_w = max(28, min(230, text_w + icon_w + gap + 24))
        raw_h = 22
        return QSize(int(math.ceil(raw_w * scale)), int(math.ceil(raw_h * scale)))

    def set_label_placement(self, center: QPointF | None, zoom: float) -> None:
        new_scale = max(0.75, min(2.4, 1.0 / max(0.25, float(zoom or 1.0))))
        if self._label_center == center and abs(self._pill_scale - new_scale) < 1e-3:
            return
        self.prepareGeometryChange()
        self._label_center = center
        self._pill_scale = new_scale
        self._recompute_pill_rect()
        self.update()

    def _recompute_pill_rect(self) -> None:
        if not self.has_badge():
            self._pill_rect = QRectF()
            return
        center = self._label_center if self._label_center is not None else self.midpoint_scene_pos()
        sz = self.estimate_pill_size(1.0 / max(0.25, self._pill_scale))
        self._pill_rect = QRectF(
            center.x() - sz.width() / 2.0,
            center.y() - sz.height() / 2.0,
            float(sz.width()),
            float(sz.height()),
        )

    def handle_scene_pos(self, end: str) -> QPointF:
        """Offset reconnect handle position along the curve so it never collides with node ports."""
        total = max(1.0, self._path.length())
        offset = min(0.22, 22.0 / total)
        t = offset if end == "source" else (1.0 - offset)
        return self._path.pointAtPercent(t)

    def endpoint_handle_at(self, scene_pos: QPointF) -> str | None:
        """Return 'source' or 'target' when clicking either draggable handle of a selected edge."""
        if not self.isSelected():
            return None
        hs = self.handle_scene_pos("source")
        if math.hypot(scene_pos.x() - hs.x(), scene_pos.y() - hs.y()) <= 11.0:
            return "source"
        ht = self.handle_scene_pos("target")
        if math.hypot(scene_pos.x() - ht.x(), scene_pos.y() - ht.y()) <= 11.0:
            return "target"
        return None

    def _is_same_col_down(self) -> bool:
        sx = self._source_node.pos().x()
        tx = self._target_node.pos().x()
        sy = self._source_node.pos().y()
        ty = self._target_node.pos().y()
        return abs(tx - sx) < 60.0 and ty > sy + 40.0

    def update_geometry(self, *, rework_top_y: float | None = None) -> None:
        self.prepareGeometryChange()
        self._p1 = self._source_node.port_scene_pos(self.source_port)
        self._p2 = self._target_node.port_scene_pos(self.target_port)
        same_col = self._is_same_col_down()
        self.is_rework = (not same_col) and (
            (self._target_node.pos().x() < self._source_node.pos().x() - 60.0)
            or (rework_top_y is not None)
        )
        if rework_top_y is not None and not same_col:
            self._rework_top_y = rework_top_y
        elif not self.is_rework:
            self._rework_top_y = None
        self._path, self._arrow = _bezier_edge_geometry(
            self._p1,
            self._p2,
            rework_top_y=(self._rework_top_y if self.is_rework else None),
            same_col_down=same_col,
        )
        self._refresh_tooltip()
        self._recompute_pill_rect()
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        r = self._path.boundingRect().united(self._arrow.boundingRect())
        if not self._pill_rect.isEmpty():
            r = r.united(self._pill_rect)
        return r.adjusted(-18.0, -18.0, 18.0, 18.0)

    def shape(self) -> QPainterPath:  # noqa: N802
        stroker = QPainterPathStroker()
        stroker.setWidth(14.0)
        p = stroker.createStroke(self._path)
        p.addPolygon(self._arrow)
        if not self._pill_rect.isEmpty():
            p.addRoundedRect(self._pill_rect.adjusted(-2, -2, 2, 2), 8, 8)
        if self.isSelected():
            p.addEllipse(self.handle_scene_pos("source"), 11.0, 11.0)
            p.addEllipse(self.handle_scene_pos("target"), 11.0, 11.0)
        return p

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: N802
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        is_dark = self._theme_eff == "dark"
        selected = self.isSelected()

        c = self._colors
        if selected:
            glow_col = QColor(c["wf_wire_selected"])
            glow_col.setAlpha(75)
            glow_pen = QPen(glow_col, 6.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(glow_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(self._path)
            stroke_col = QColor(c["wf_wire_selected"])
            stroke_w = 2.8
        elif self._hovered:
            stroke_col = QColor(c["wf_wire_hover"])
            stroke_w = 2.5
        elif self.is_rework:
            stroke_col = QColor(c["wf_wire_rework"])
            stroke_w = 2.1
        else:
            stroke_col = QColor(c["wf_wire_default"])
            stroke_w = 2.0

        pen_style = Qt.PenStyle.DashLine if self.is_rework else Qt.PenStyle.SolidLine
        pen = QPen(stroke_col, stroke_w, pen_style, Qt.PenCapStyle.RoundCap)
        if self.is_rework:
            pen.setDashPattern([6.0, 4.0])
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self._path)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(stroke_col)
        painter.drawPolygon(self._arrow)

        # Draw readable label pill + optional note icon (leader dash if nudged away from midpoint)
        if self.has_badge() and not self._pill_rect.isEmpty():
            mid = self.midpoint_scene_pos()
            pc = self._pill_rect.center()
            if math.hypot(pc.x() - mid.x(), pc.y() - mid.y()) > 18.0:
                lpen = QPen(stroke_col, 1.0, Qt.PenStyle.DotLine)
                lpen.setColor(QColor(stroke_col.red(), stroke_col.green(), stroke_col.blue(), 150))
                painter.setPen(lpen)
                painter.drawLine(mid, pc)

            painter.save()
            painter.translate(pc)
            painter.scale(self._pill_scale, self._pill_scale)
            raw_w = self._pill_rect.width() / max(0.01, self._pill_scale)
            raw_h = self._pill_rect.height() / max(0.01, self._pill_scale)
            local_r = QRectF(-raw_w / 2.0, -raw_h / 2.0, raw_w, raw_h)
            pill_bg = QColor(c["wf_edge_pill_bg"])
            pill_bg.setAlpha(242)
            pill_bd = stroke_col if (selected or self._hovered) else QColor(c["wf_edge_pill_border"])
            painter.setBrush(pill_bg)
            painter.setPen(QPen(pill_bd, 1.2))
            painter.drawRoundedRect(local_r, 9.0, 9.0)

            txt = self.label.strip()
            has_note = bool(self.note.strip())
            cur_x = local_r.x() + 7.0
            if txt:
                f = QFont("Segoe UI", 8)
                f.setWeight(QFont.Weight.DemiBold)
                painter.setFont(f)
                painter.setPen(QColor(c["wf_edge_pill_fg"]))
                avail_tx = raw_w - 14.0 - (18.0 if has_note else 0.0)
                elided = QFontMetrics(f).elidedText(txt, Qt.TextElideMode.ElideRight, int(max(12, avail_tx)))
                painter.drawText(
                    QRectF(cur_x, local_r.y(), max(12, avail_tx), raw_h),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    elided,
                )
                cur_x = local_r.right() - 18.0
            else:
                cur_x = local_r.center().x() - 6.0

            if has_note:
                pm = lucide_pixmap("file-text", color=c["wf_accent"], size=12, dpr=2.0)
                if not pm.isNull():
                    painter.drawPixmap(QPointF(cur_x, local_r.center().y() - 6.0), pm)
            painter.restore()

        if selected:
            painter.setBrush(QColor(c["wf_port_highlight"]))
            painter.setPen(QPen(QColor(c["wf_port_snap"]), 1.8))
            painter.drawEllipse(self.handle_scene_pos("source"), 5.5, 5.5)
            painter.drawEllipse(self.handle_scene_pos("target"), 5.5, 5.5)

        painter.restore()

    def hoverEnterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_label_requested.emit(self.edge_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.context_menu_requested.emit(self.edge_id, event.screenPos())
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
    """Crisp dot-grid QGraphicsView with smooth pan, zoom, drop, wire drag & reconnect."""

    viewport_changed = Signal()
    zoom_changed = Signal(float)
    files_dropped = Signal(list, object)  # (list[Path], QPointF scene_pos)
    files_dropped_on_step = Signal(str, list)  # (step_node_id, list[Path])
    connection_dropped = Signal(str, str, str, str, str)  # (fixed_node, fixed_port, target_node, target_port, reconnect_edge_id)
    connection_dropped_on_empty = Signal(str, str, object, object)  # (fixed_node_id, fixed_port, scene_pos, global_pos)
    canvas_context_menu_requested = Signal(object, object)  # (scene_pos, global_pos)
    move_drag_started = Signal()
    move_drag_finished = Signal()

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

        # Active wire drag state (new connection OR reconnecting an existing edge end)
        self._wire_active = False
        self._wire_fixed_node: Any = None
        self._wire_fixed_port: str = "out"
        self._wire_reconnect_edge_id: str = ""
        self._wire_cursor_scene = QPointF()
        self._wire_snap_target: tuple[Any, str] | None = None
        self._step_drop_target: StepNodeItem | None = None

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
        self.setBackgroundBrush(QColor(self._colors["wf_canvas_bg"]))
        self.viewport().update()

    def zoom_level(self) -> float:
        return self._zoom

    def set_tool(self, tool: str) -> None:
        self._tool = "select" if tool == "select" else "pan"
        self._update_drag_mode()

    def _update_drag_mode(self) -> None:
        if self._wire_active:
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if self._mid_panning or self._space_held or self._tool == "pan":
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            if not self._mid_panning:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
            self.setRubberBandSelectionMode(Qt.ItemSelectionMode.IntersectsItemShape)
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

    def _find_port_near(
        self,
        scene_pos: QPointF,
        *,
        radius: float,
        require_port: str | None = None,
        exclude_node_id: str = "",
    ) -> tuple[Any, str] | None:
        best: tuple[float, Any, str] | None = None
        ports = (require_port,) if require_port else ("out", "in")
        for it in self.scene().items():
            if not isinstance(it, (_FileNodeItem, StepNodeItem)):
                continue
            if exclude_node_id and it.node_id == exclude_node_id:
                continue
            for p_name in ports:
                pp = it.port_scene_pos(p_name)
                d = math.hypot(scene_pos.x() - pp.x(), scene_pos.y() - pp.y())
                if d <= radius and (best is None or d < best[0]):
                    best = (d, it, p_name)
        if best is None:
            return None
        return best[1], best[2]

    def _step_item_at_scene(self, scene_pos: QPointF) -> StepNodeItem | None:
        for it in self.scene().items(scene_pos):
            if isinstance(it, StepNodeItem):
                return it
        return None

    def _clear_snap_highlight(self) -> None:
        if self._wire_snap_target is not None:
            try:
                self._wire_snap_target[0].set_snap_port(None)
            except RuntimeError:
                pass
            self._wire_snap_target = None

    def _cancel_wire_drag(self) -> None:
        self._clear_snap_highlight()
        self._wire_active = False
        self._wire_fixed_node = None
        self._wire_reconnect_edge_id = ""
        self._update_drag_mode()
        self.viewport().update()

    def _clear_step_drop_target(self) -> None:
        if self._step_drop_target is not None:
            try:
                self._step_drop_target.set_drop_hover(False)
            except RuntimeError:
                pass
            self._step_drop_target = None

    def _clear_interaction_state(self) -> None:
        """Reset transient pan/wire/drop interaction state (safe on Alt-Tab, hide, or deleted items)."""
        self._space_held = False
        self._mid_panning = False
        self._drop_active = False
        self._clear_step_drop_target()
        self._cancel_wire_drag()

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        c = self._colors
        bg_hex = c.get("wf_canvas_bg", c.get("bg", "#1F1F1F"))
        painter.fillRect(rect, QColor(bg_hex))

        step = 24.0
        effective_step = step if self._zoom >= 0.45 else (step * 2.0 if self._zoom >= 0.25 else step * 4.0)
        left = math.floor(rect.left() / effective_step) * effective_step
        top = math.floor(rect.top() / effective_step) * effective_step

        minor_col = QColor(c["wf_grid_minor"])
        major_col = QColor(c["wf_grid_major"])
        origin_col = QColor(c["wf_origin_axis"])
        origin_col.setAlpha(70 if self._eff_theme == "dark" else 60)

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
        if self._wire_active and self._wire_fixed_node is not None:
            painter.save()
            fixed_pos = self._wire_fixed_node.port_scene_pos(self._wire_fixed_port)
            end_pos = (
                self._wire_snap_target[0].port_scene_pos(self._wire_snap_target[1])
                if self._wire_snap_target is not None
                else self._wire_cursor_scene
            )
            p1, p2 = (fixed_pos, end_pos) if self._wire_fixed_port == "out" else (end_pos, fixed_pos)
            path, arrow = _bezier_edge_geometry(p1, p2)
            col = QColor(self._colors["wf_wire_preview"])
            pen = QPen(col, 2.4, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(col)
            painter.drawPolygon(arrow)
            painter.restore()

        if self._drop_active:
            painter.save()
            painter.resetTransform()
            vr = self.viewport().rect().adjusted(4, 4, -4, -4)
            pen = QPen(QColor(self._colors["wf_drop_border"]), 2.5, Qt.PenStyle.DashLine)
            fill = QColor(self._colors["wf_drop_fill"])
            fill.setAlpha(24)
            painter.setPen(pen)
            painter.setBrush(fill)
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
            hit = self._step_item_at_scene(self.mapToScene(event.position().toPoint()))
            if self._step_drop_target is not None and self._step_drop_target is not hit:
                try:
                    self._step_drop_target.set_drop_hover(False)
                except RuntimeError:
                    pass
            self._step_drop_target = hit
            if hit is not None:
                hit.set_drop_hover(True)
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._clear_step_drop_target()
        if self._drop_active:
            self._drop_active = False
            self.viewport().update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._clear_step_drop_target()
        self._drop_active = False
        self.viewport().update()
        paths = extract_drop_paths(event.mimeData())
        if paths:
            scene_pos = self.mapToScene(event.position().toPoint())
            hit_step = self._step_item_at_scene(scene_pos)
            if hit_step is not None:
                self.files_dropped_on_step.emit(hit_step.node_id, paths)
            else:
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
        if event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self.mapToScene(event.pos())
            # 1) Check selected edge endpoint handles first (easy reconnect!)
            for it in self.scene().selectedItems():
                if isinstance(it, _WorkflowEdgeItem):
                    handle = it.endpoint_handle_at(scene_pos)
                    if handle is not None:
                        if handle == "target":
                            self._wire_fixed_node = it._source_node
                            self._wire_fixed_port = it.source_port
                        else:
                            self._wire_fixed_node = it._target_node
                            self._wire_fixed_port = it.target_port
                        self._wire_reconnect_edge_id = it.edge_id
                        self._wire_active = True
                        self._wire_cursor_scene = scene_pos
                        self._update_drag_mode()
                        self.viewport().update()
                        event.accept()
                        return
            # 2) Check node port hit (easy wire drag in BOTH Select & Pan modes!)
            hit = self._find_port_near(scene_pos, radius=PORT_HIT_RADIUS)
            if hit is not None:
                node, port = hit
                self._wire_active = True
                self._wire_fixed_node = node
                self._wire_fixed_port = port
                self._wire_reconnect_edge_id = ""
                self._wire_cursor_scene = scene_pos
                self._update_drag_mode()
                self.viewport().update()
                event.accept()
                return
            self.move_drag_started.emit()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._wire_active and self._wire_fixed_node is not None:
            scene_pos = self.mapToScene(event.pos())
            self._wire_cursor_scene = scene_pos
            want_port = "in" if self._wire_fixed_port == "out" else "out"
            snap = self._find_port_near(
                scene_pos,
                radius=PORT_SNAP_RADIUS,
                require_port=want_port,
                exclude_node_id=self._wire_fixed_node.node_id,
            )
            self._clear_snap_highlight()
            if snap is not None:
                self._wire_snap_target = snap
                snap[0].set_snap_port(snap[1])
            self.viewport().update()
            event.accept()
            return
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
        if self._wire_active and event.button() == Qt.MouseButton.LeftButton:
            fixed_node = self._wire_fixed_node
            fixed_port = self._wire_fixed_port
            reconnect_id = self._wire_reconnect_edge_id
            snap = self._wire_snap_target
            if snap is None and fixed_node is not None:
                want_port = "in" if fixed_port == "out" else "out"
                snap = self._find_port_near(
                    self.mapToScene(event.pos()),
                    radius=PORT_SNAP_RADIUS,
                    require_port=want_port,
                    exclude_node_id=fixed_node.node_id,
                )
            self._cancel_wire_drag()
            if fixed_node is not None and snap is not None:
                self.connection_dropped.emit(
                    fixed_node.node_id,
                    fixed_port,
                    snap[0].node_id,
                    snap[1],
                    reconnect_id,
                )
            elif fixed_node is not None and not reconnect_id:
                scene_pos = self.mapToScene(event.pos())
                self.connection_dropped_on_empty.emit(
                    fixed_node.node_id,
                    fixed_port,
                    scene_pos,
                    event.globalPosition().toPoint(),
                )
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton and self._mid_panning:
            self._mid_panning = False
            self._update_drag_mode()
            event.accept()
            return
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.move_drag_finished.emit()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        scene_pos = self.mapToScene(event.pos())
        if self.scene().itemAt(scene_pos, self.transform()) is None:
            self.canvas_context_menu_requested.emit(scene_pos, event.globalPos())
            event.accept()
            return
        super().contextMenuEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        mods = event.modifiers()
        has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        if key == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_held = True
            self._update_drag_mode()
            event.accept()
            return
        # Let WorkflowCanvasPane handle layered Esc, nudging, Enter quick action, Ctrl+S & zoom
        if key == Qt.Key.Key_Escape:
            event.ignore()
            return
        if (
            not has_ctrl
            and not has_alt
            and key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)
            and self.scene().selectedItems()
        ):
            event.ignore()
            return
        if (
            not has_ctrl
            and not has_alt
            and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and len(self.scene().selectedItems()) == 1
        ):
            event.ignore()
            return
        if has_ctrl and not has_alt and key in (
            Qt.Key.Key_Plus,
            Qt.Key.Key_Equal,
            Qt.Key.Key_Minus,
            Qt.Key.Key_0,
            Qt.Key.Key_S,
        ):
            event.ignore()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_held = False
            self._update_drag_mode()
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._clear_interaction_state()
        super().focusOutEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._clear_interaction_state()
        super().hideEvent(event)
