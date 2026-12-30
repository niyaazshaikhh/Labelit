"""Workflow Canvas (Phases 1–3): grid, pan, zoom, Fit, autosave, file nodes, and connections.

Mapping only — never executes, automates, moves, renames, or modifies real files.
Built purely on PySide6 QGraphicsView / QGraphicsScene (LGPL-3.0, zero extra dependencies).
"""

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


class WorkflowCanvasPane(QWidget):
    """Embedded n8n-inspired Workflow Canvas panel (Phases 1–3: shell, file nodes, connections)."""

    closed = Signal()
    status_hint = Signal(str)
    workflow_changed = Signal(str)  # workflow_id
    minimap_toggled = Signal(bool)
    file_data_changed = Signal(str)  # file_id — keeps Explorer/Workspace synced when edited or relinked
    open_job_requested = Signal(str)  # job_id — jumps straight to linked Job in Job Board
    save_state_changed = Signal(str, str)  # (state: "saving"|"saved"|"error", message)

    def __init__(
        self,
        store: DataStore,
        thumbnails: ThumbnailService | None = None,
        get_current_folder: Callable[[], str] | None = None,
        get_shortcut_overrides: Callable[[], dict[str, str]] | None = None,
        on_open_shortcuts: Callable[[], None] | None = None,
        get_export_dir: Callable[[], str] | None = None,
        on_export_dir_used: Callable[[str], None] | None = None,
        open_file_preview: Callable[[Path], None] | None = None,
        minimap_visible: bool = True,
        media_dir: Path | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.thumbnails = thumbnails
        self.media_dir: Path | None = Path(media_dir) if media_dir is not None else (
            Path(store.db_path).parent.parent / "media" if getattr(store, "db_path", None) else None
        )
        self._get_current_folder = get_current_folder
        self._get_shortcut_overrides = get_shortcut_overrides
        self._on_open_shortcuts = on_open_shortcuts
        self._get_export_dir = get_export_dir
        self._on_export_dir_used = on_export_dir_used
        self._open_file_preview = open_file_preview
        self._minimap_visible = bool(minimap_visible)
        self._batching_layout = False
        self._workflow_id: str = ""
        self._workspace_id: str = ""
        self._workflow_name: str = "Main Workflow"
        self._viewport_dirty = False
        self._pending_positions: dict[str, tuple[float, float]] = {}
        self._nodes_by_id: dict[str, Any] = {}
        self._nodes_by_path: dict[str, list[_FileNodeItem]] = {}
        self._groups_by_id: dict[str, GroupFrameItem] = {}
        self._edges_by_id: dict[str, _WorkflowEdgeItem] = {}
        self._edges_by_node: dict[str, list[_WorkflowEdgeItem]] = {}
        self._undo_stack: list[dict[str, Any]] = []
        self._redo_stack: list[dict[str, Any]] = []
        self._canvas_clipboard: dict[str, Any] | None = None
        self._drag_before_positions: dict[str, tuple[str, float, float]] | None = None
        self._moving_group_members = False
        self._snap_enabled = False
        self._pending_group_positions: dict[str, tuple[float, float]] = {}
        self._deleted_workflow_stack: list[dict[str, Any]] = []
        self._loading_wf_combo = False
        self._linked_job_id: str = ""
        self._sources_open = True
        self._sources_mode = "workspace"
        self._drawer_items_by_path: dict[str, list[QListWidgetItem]] = {}
        self._editing_edge_id: str = ""
        self._editing_node_id: str = ""
        self._editing_file_node_id: str = ""
        self._editing_group_id: str = ""
        self._loading_edge_panel = False
        self._loading_node_panel = False
        self._loading_group_panel = False
        self._pending_edge_meta: dict[str, tuple[str, str, str, str]] = {}  # id -> (old_l, old_n, new_l, new_n)
        self._pending_node_meta: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self._save_state: str = "saved"
        self._save_error_msg: str = ""

        if self.thumbnails is not None:
            self.thumbnails.thumbnail_ready.connect(self._on_thumbnail_ready)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self.flush_save)

        self._minimap_timer = QTimer(self)
        self._minimap_timer.setSingleShot(True)
        self._minimap_timer.setInterval(30)
        self._minimap_timer.timeout.connect(self._refresh_minimap)

        self._nudge_undo_before: dict[str, tuple[str, float, float]] | None = None
        self._nudge_undo_timer = QTimer(self)
        self._nudge_undo_timer.setSingleShot(True)
        self._nudge_undo_timer.setInterval(450)
        self._nudge_undo_timer.timeout.connect(self._commit_nudge_undo)

        # Isolated async file-health pools & bounded SHA-256 relocation scanner (Phase 3)
        self._health_bridge = _HealthBridge(self)
        self._health_bridge.probe_done.connect(self._on_probe_done)
        self._health_bridge.reloc_done.connect(self._on_reloc_done)
        self._health_bridge.reloc_scan_finished.connect(self._on_reloc_scan_finished)
        self._health_bridge.export_progress.connect(self._on_export_progress)
        self._health_bridge.export_finished.connect(self._on_export_finished)

        self._health_local_pool = QThreadPool(self)
        self._health_local_pool.setMaxThreadCount(2)
        self._health_net_pool = QThreadPool(self)
        self._health_net_pool.setMaxThreadCount(1)
        self._reloc_pool = QThreadPool(self)
        self._reloc_pool.setMaxThreadCount(1)
        self._export_pool = QThreadPool(self)
        self._export_pool.setMaxThreadCount(1)
        self._export_gen = 0
        self._export_cancel_event = threading.Event()
        self._export_running = False
        self._export_bundle_name = ""
        self._last_export_dir: Path | None = None

        self._local_probe_timeout_ms = 3000
        self._net_probe_timeout_ms = 6000
        self._reloc_timeout_s = 15.0
        self._health_gen = 0
        self._reloc_gen = 0
        self._node_probe_gen: dict[str, int] = {}
        self._probe_timers: dict[str, QTimer] = {}
        self._health_cancel_event = threading.Event()
        self._reloc_cancel_event = threading.Event()
        self._reloc_scanning = False
        self._reloc_pending = False
        self._shutting_down = False
        self._net_roots: set[str] = get_network_drive_roots()
        self._probe_fn: Callable[[str], tuple[str, str]] = _default_file_probe

        self._build_ui()
        self.apply_theme()
        self.apply_shortcuts()

    def set_store(self, store: DataStore) -> None:
        self.store = store
        if getattr(self, "file_inspector", None) is not None:
            self.file_inspector.set_store(store)

    def workflow_id(self) -> str:
        return self._workflow_id

    def workflow_name(self) -> str:
        return self._workflow_name

    def node_count(self) -> int:
        return len(self._nodes_by_id)

    def edge_count(self) -> int:
        return len(self._edges_by_id)

    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    def can_redo(self) -> bool:
        return bool(self._redo_stack)

    def group_count(self) -> int:
        return len(self._groups_by_id)

    def has_selection(self) -> bool:
        return bool(self.scene.selectedItems())

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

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

        self.wf_combo = QComboBox()
        self.wf_combo.setMinimumWidth(155)
        self.wf_combo.setMaximumWidth(260)
        self.wf_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.wf_combo.setFixedHeight(28)
        self.wf_combo.setToolTip("Switch between workflows in this workspace")
        self.wf_combo.currentIndexChanged.connect(self._on_wf_combo_changed)
        tb.addWidget(self.wf_combo)

        self.wf_menu_btn = QPushButton()
        self.wf_menu_btn.setObjectName("iconBtn")
        self.wf_menu_btn.setFixedSize(26, 26)
        self.wf_menu_btn.setToolTip("Workflow actions: New, Template, Rename, Duplicate, Link Job, Delete")
        self.wf_menu_btn.clicked.connect(self._show_workflow_actions_menu)
        tb.addWidget(self.wf_menu_btn)

        self.job_pill_btn = QPushButton()
        self.job_pill_btn.setObjectName("iconBtn")
        self.job_pill_btn.setFixedHeight(24)
        self.job_pill_btn.setVisible(False)
        self.job_pill_btn.setToolTip("Open linked Job")
        self.job_pill_btn.clicked.connect(self._on_job_pill_clicked)
        tb.addWidget(self.job_pill_btn)

        # Compatibility label kept hidden so existing references never fail
        self.wf_title_lbl = QLabel("Main Workflow")
        self.wf_title_lbl.setVisible(False)

        sep1 = QFrame()
        sep1.setFrameShape(QFrame.Shape.VLine)
        sep1.setFixedHeight(18)
        tb.addWidget(sep1)

        self.select_btn = QPushButton()
        self.select_btn.setCheckable(True)
        self.select_btn.setChecked(True)
        self.select_btn.setFixedSize(28, 28)
        self.select_btn.setToolTip("Select & move nodes / connections (V)")
        self.select_btn.clicked.connect(lambda: self._set_tool("select"))
        tb.addWidget(self.select_btn)

        self.pan_btn = QPushButton()
        self.pan_btn.setCheckable(True)
        self.pan_btn.setFixedSize(28, 28)
        self.pan_btn.setToolTip("Pan tool (H / Space / Middle-drag)")
        self.pan_btn.clicked.connect(lambda: self._set_tool("pan"))
        tb.addWidget(self.pan_btn)

        self.add_btn = QPushButton()
        self.add_btn.setObjectName("iconBtn")
        self.add_btn.setFixedSize(28, 28)
        self.add_btn.setToolTip("Add step (Design, Approval, Dai, Punch, Sheet, Custom) or Sticky Note")
        self.add_btn.clicked.connect(self._show_top_add_menu)
        tb.addWidget(self.add_btn)

        self.arrange_btn = QPushButton()
        self.arrange_btn.setObjectName("iconBtn")
        self.arrange_btn.setFixedSize(28, 28)
        self.arrange_btn.setToolTip("Align, space evenly, or group selected items (Ctrl+G)")
        self.arrange_btn.clicked.connect(self._show_arrange_menu)
        tb.addWidget(self.arrange_btn)

        self.snap_btn = QPushButton()
        self.snap_btn.setObjectName("iconBtn")
        self.snap_btn.setCheckable(True)
        self.snap_btn.setFixedSize(28, 28)
        self.snap_btn.setToolTip("Snap moved items to the 24 px grid")
        self.snap_btn.toggled.connect(self._on_snap_toggled)
        tb.addWidget(self.snap_btn)

        self.auto_arrange_btn = QPushButton()
        self.auto_arrange_btn.setObjectName("iconBtn")
        self.auto_arrange_btn.setFixedSize(28, 28)
        self.auto_arrange_btn.setToolTip("Auto-Arrange left to right (Ctrl+Shift+L)")
        self.auto_arrange_btn.clicked.connect(self.auto_arrange)
        tb.addWidget(self.auto_arrange_btn)

        self.search_btn = QPushButton()
        self.search_btn.setObjectName("iconBtn")
        self.search_btn.setCheckable(True)
        self.search_btn.setFixedSize(28, 28)
        self.search_btn.setToolTip("Search files, steps, labels, and notes (Ctrl+F)")
        self.search_btn.clicked.connect(self.toggle_search)
        tb.addWidget(self.search_btn)

        tb.addStretch(1)

        self.progress_pill = WorkflowProgressPill()
        tb.addWidget(self.progress_pill)

        self.wf_save_pill = QPushButton("✓ Saved")
        self.wf_save_pill.setObjectName("wfSavePill")
        self.wf_save_pill.setFlat(True)
        self.wf_save_pill.setFixedHeight(24)
        self.wf_save_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wf_save_pill.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.wf_save_pill.setToolTip("All workflow changes saved (click to flush save)")
        self.wf_save_pill.clicked.connect(self.flush_save)
        self.wf_save_pill.setVisible(False)
        tb.addWidget(self.wf_save_pill)

        self.mapping_pill = QLabel("Mapping only")
        self.mapping_pill.setVisible(False)
        tb.addWidget(self.mapping_pill)

        self.export_btn = QPushButton()
        self.export_btn.setObjectName("iconBtn")
        self.export_btn.setFixedSize(28, 28)
        self.export_btn.setToolTip("Export workflow as PNG, PDF, workflow.json, prompt.md & labels.jsonl")
        self.export_btn.clicked.connect(self.export_workflow_dialog)
        tb.addWidget(self.export_btn)

        self.done_btn = QPushButton("Done")
        self.done_btn.setObjectName("primaryBtn")
        self.done_btn.setFixedHeight(28)
        self.done_btn.setToolTip("Back to workspace (Esc)")
        self.done_btn.clicked.connect(self.close_canvas)
        tb.addWidget(self.done_btn)

        root.addWidget(self.top_bar)

        # Compact inline async export progress/completion bar (Phase 5)
        self.wf_export_bar = QFrame()
        self.wf_export_bar.setObjectName("wfExportBar")
        self.wf_export_bar.setVisible(False)
        self.wf_export_bar.setFixedHeight(32)
        eb_lay = QHBoxLayout(self.wf_export_bar)
        eb_lay.setContentsMargins(10, 4, 10, 4)
        eb_lay.setSpacing(8)
        self.wf_export_msg_lbl = QLabel("")
        self.wf_export_msg_lbl.setStyleSheet("font-size: 8pt; font-weight: 600; background: transparent; border: none;")
        eb_lay.addWidget(self.wf_export_msg_lbl, 1)
        self.wf_export_progress = QProgressBar()
        self.wf_export_progress.setFixedWidth(150)
        self.wf_export_progress.setFixedHeight(6)
        self.wf_export_progress.setTextVisible(False)
        self.wf_export_progress.setVisible(False)
        eb_lay.addWidget(self.wf_export_progress)
        self.wf_export_open_btn = QPushButton("Open Folder")
        self.wf_export_open_btn.setFixedHeight(22)
        self.wf_export_open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wf_export_open_btn.setToolTip("Open exported workflow bundle folder in Windows Explorer")
        self.wf_export_open_btn.clicked.connect(self._open_last_export_folder)
        self.wf_export_open_btn.setVisible(False)
        eb_lay.addWidget(self.wf_export_open_btn)
        self.wf_export_cancel_btn = QPushButton("Cancel")
        self.wf_export_cancel_btn.setFixedHeight(22)
        self.wf_export_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wf_export_cancel_btn.setToolTip("Cancel background export (originals remain untouched)")
        self.wf_export_cancel_btn.clicked.connect(self.cancel_active_export)
        self.wf_export_cancel_btn.setVisible(False)
        eb_lay.addWidget(self.wf_export_cancel_btn)
        self.wf_export_close_btn = QPushButton("×")
        self.wf_export_close_btn.setObjectName("iconBtn")
        self.wf_export_close_btn.setFixedSize(22, 22)
        self.wf_export_close_btn.setToolTip("Dismiss export status bar")
        self.wf_export_close_btn.clicked.connect(lambda: self.wf_export_bar.setVisible(False))
        eb_lay.addWidget(self.wf_export_close_btn)
        root.addWidget(self.wf_export_bar)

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

        self.canvas_host = QWidget()
        self.canvas_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        host_lay = QVBoxLayout(self.canvas_host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        host_lay.setSpacing(0)

        self.scene = QGraphicsScene(SCENE_RECT, self)
        self.scene.selectionChanged.connect(self._on_scene_selection_changed)
        self.view = _WorkflowGraphicsView(self.scene, self.canvas_host)
        self.view.viewport_changed.connect(self._on_viewport_changed)
        self.view.zoom_changed.connect(self._on_zoom_changed)
        self.view.files_dropped.connect(self._on_files_dropped)
        self.view.files_dropped_on_step.connect(self._on_files_dropped_on_step)
        self.view.connection_dropped.connect(self._on_connection_dropped)
        self.view.connection_dropped_on_empty.connect(self._on_connection_dropped_on_empty)
        self.view.canvas_context_menu_requested.connect(self._show_canvas_context_menu)
        self.view.move_drag_started.connect(self._on_move_drag_started)
        self.view.move_drag_finished.connect(self._on_move_drag_finished)
        host_lay.addWidget(self.view, 1)

        # Inline floating popup for double-clicking an arrow
        self.label_popup = _EdgeLabelPopup(self.canvas_host)
        self.label_popup.saved.connect(self._on_inline_label_saved)
        self.label_popup.cancelled.connect(lambda: self.view.setFocus())

        self.empty_card = QFrame(self.canvas_host)
        self.empty_card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.empty_card.setFixedWidth(340)
        ec_lay = QVBoxLayout(self.empty_card)
        ec_lay.setContentsMargins(24, 20, 24, 20)
        ec_lay.setSpacing(6)
        ec_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.empty_icon = QLabel()
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ec_lay.addWidget(self.empty_icon)

        self.empty_title = QLabel("Empty canvas")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ec_lay.addWidget(self.empty_title)

        self.empty_sub = QLabel("Drag items here or press Ctrl+V")
        self.empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub.setWordWrap(True)
        ec_lay.addWidget(self.empty_sub)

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
        self.fit_pill_btn.setToolTip("Fit to View (F)")
        self.fit_pill_btn.clicked.connect(self.fit_to_view)
        zp.addWidget(self.fit_pill_btn)

        self.minimap_toggle_btn = QPushButton()
        self.minimap_toggle_btn.setObjectName("iconBtn")
        self.minimap_toggle_btn.setCheckable(True)
        self.minimap_toggle_btn.setChecked(self._minimap_visible)
        self.minimap_toggle_btn.setFixedSize(26, 26)
        self.minimap_toggle_btn.setToolTip("Show / hide minimap (M)")
        self.minimap_toggle_btn.clicked.connect(self.toggle_minimap)
        zp.addWidget(self.minimap_toggle_btn)

        # Floating hideable Minimap & Search overlay (Phase 7)
        self.minimap = WorkflowMinimap(self.canvas_host)
        self.minimap.setVisible(self._minimap_visible)
        self.minimap.jump_requested.connect(self._jump_to_scene_point)
        self.minimap.hide_requested.connect(lambda: self.set_minimap_visible(False))

        self.search_bar = WorkflowSearchBar(self.canvas_host)
        self.search_bar.set_search_provider(self.search_items)
        self.search_bar.result_activated.connect(self._on_search_result_activated)
        self.search_bar.closed.connect(self._on_search_bar_closed)
        self._search_outside_installed = False

        body.addWidget(self.canvas_host, 1)

        # ---- ONE Unified Floating Right Details Panel (File, Step, Sticky, Arrow, or Group) ----
        self.details_panel = QFrame(self.canvas_host)
        self.details_panel.setObjectName("sidePanel")
        self.details_panel.setFixedWidth(300)
        self.details_panel.setVisible(False)
        dp_lay = QVBoxLayout(self.details_panel)
        dp_lay.setContentsMargins(0, 0, 0, 0)
        dp_lay.setSpacing(0)
        self.details_stack = QStackedWidget(self.details_panel)
        dp_lay.addWidget(self.details_stack, 1)

        # Page 0: File Details (reuses existing InspectorPane + Missing/Renamed relink banner)
        self.file_panel = QWidget()
        fp_lay = QVBoxLayout(self.file_panel)
        fp_lay.setContentsMargins(10, 10, 10, 8)
        fp_lay.setSpacing(6)
        fp_hdr = QHBoxLayout()
        fp_hdr.setSpacing(6)
        self.fp_ico = QLabel()
        self.fp_ico.setFixedSize(16, 16)
        fp_hdr.addWidget(self.fp_ico)
        fp_title = QLabel("FILE DETAILS")
        fp_title.setObjectName("sectionHdr")
        fp_hdr.addWidget(fp_title, 1)
        self.fp_close_btn = QPushButton()
        self.fp_close_btn.setObjectName("iconBtn")
        self.fp_close_btn.setFixedSize(22, 22)
        self.fp_close_btn.setToolTip("Hide details panel")
        self.fp_close_btn.clicked.connect(lambda: self.details_panel.setVisible(False))
        fp_hdr.addWidget(self.fp_close_btn)
        fp_lay.addLayout(fp_hdr)

        self.relink_banner = QFrame()
        self.relink_banner.setObjectName("relinkBanner")
        self.relink_banner.setVisible(False)
        rb_lay = QVBoxLayout(self.relink_banner)
        rb_lay.setContentsMargins(8, 7, 8, 7)
        rb_lay.setSpacing(5)
        self.relink_msg_lbl = QLabel("")
        self.relink_msg_lbl.setWordWrap(True)
        self.relink_msg_lbl.setStyleSheet("font-size: 8pt;")
        rb_lay.addWidget(self.relink_msg_lbl)
        rb_btns = QHBoxLayout()
        rb_btns.setSpacing(5)
        self.relink_confirm_btn = QPushButton("Relink Match…")
        self.relink_confirm_btn.setObjectName("primaryBtn")
        self.relink_confirm_btn.setFixedHeight(24)
        self.relink_confirm_btn.setToolTip("Confirm updating this record to point at the renamed/moved file")
        self.relink_confirm_btn.clicked.connect(self._confirm_relink_detected)
        rb_btns.addWidget(self.relink_confirm_btn)
        self.relink_locate_btn = QPushButton("Locate…")
        self.relink_locate_btn.setFixedHeight(24)
        self.relink_locate_btn.setToolTip("Browse for this missing file without moving or editing originals")
        self.relink_locate_btn.clicked.connect(self._locate_missing_file_dialog)
        rb_btns.addWidget(self.relink_locate_btn)
        self.relink_retry_btn = QPushButton("Retry")
        self.relink_retry_btn.setFixedHeight(24)
        self.relink_retry_btn.setToolTip("Re-check whether this file or network drive is reachable")
        self.relink_retry_btn.clicked.connect(self._retry_active_file_probe)
        self.relink_retry_btn.setVisible(False)
        rb_btns.addWidget(self.relink_retry_btn)
        self.relink_rescan_btn = QPushButton("Rescan")
        self.relink_rescan_btn.setFixedHeight(24)
        self.relink_rescan_btn.setToolTip("Scan library folder read-only for moved or renamed matches")
        self.relink_rescan_btn.clicked.connect(self._scan_missing_file_relocations)
        self.relink_rescan_btn.setVisible(False)
        rb_btns.addWidget(self.relink_rescan_btn)
        self.relink_cancel_scan_btn = QPushButton("Cancel Scan")
        self.relink_cancel_scan_btn.setFixedHeight(24)
        self.relink_cancel_scan_btn.setToolTip("Stop the background relocation scan")
        self.relink_cancel_scan_btn.clicked.connect(self._cancel_relocation_scan)
        self.relink_cancel_scan_btn.setVisible(False)
        rb_btns.addWidget(self.relink_cancel_scan_btn)
        rb_btns.addStretch(1)
        rb_lay.addLayout(rb_btns)
        fp_lay.addWidget(self.relink_banner)

        self.file_inspector: InspectorPane | None = None
        if self.thumbnails is not None:
            self.file_inspector = InspectorPane(self.store, self.thumbnails, preview_height=135)
            # Keep only the main screen's Save Prompt button (no duplicate inside canvas panel)
            if hasattr(self.file_inspector, "save_prompt_btn"):
                self.file_inspector.save_prompt_btn.setVisible(False)
            self.file_inspector.saved.connect(self._on_file_inspector_saved)
            self.file_inspector.status_message.connect(self.status_hint.emit)
            fp_lay.addWidget(self.file_inspector, 1)
        else:
            self.fp_fallback_lbl = QLabel("File preview unavailable.")
            self.fp_fallback_lbl.setWordWrap(True)
            fp_lay.addWidget(self.fp_fallback_lbl, 1)
        self.details_stack.addWidget(self.file_panel)

        # Page 1: Arrow / Connection Details
        self.edge_panel = QWidget()
        ep_lay = QVBoxLayout(self.edge_panel)
        ep_lay.setContentsMargins(10, 10, 10, 10)
        ep_lay.setSpacing(6)

        ep_hdr = QHBoxLayout()
        ep_hdr.setSpacing(6)
        self.ep_ico = QLabel()
        self.ep_ico.setFixedSize(16, 16)
        ep_hdr.addWidget(self.ep_ico)
        ep_title = QLabel("CONNECTION")
        ep_title.setObjectName("sectionHdr")
        ep_hdr.addWidget(ep_title, 1)
        self.ep_close_btn = QPushButton()
        self.ep_close_btn.setObjectName("iconBtn")
        self.ep_close_btn.setFixedSize(22, 22)
        self.ep_close_btn.setToolTip("Hide connection details")
        self.ep_close_btn.clicked.connect(lambda: self.details_panel.setVisible(False))
        ep_hdr.addWidget(self.ep_close_btn)
        ep_lay.addLayout(ep_hdr)

        self.ep_route_lbl = QLabel("")
        self.ep_route_lbl.setWordWrap(True)
        ep_lay.addWidget(self.ep_route_lbl)

        lbl_cap = QLabel("Label")
        lbl_cap.setObjectName("mutedLabel")
        lbl_cap.setStyleSheet("font-size: 8pt; font-weight: 600;")
        ep_lay.addWidget(lbl_cap)

        self.ep_label_edit = QLineEdit()
        self.ep_label_edit.setPlaceholderText("e.g. approved, send to Dai")
        self.ep_label_edit.textChanged.connect(self._on_panel_meta_changed)
        ep_lay.addWidget(self.ep_label_edit)

        self.ep_chips_host = QWidget()
        self.ep_chips_flow = FlowLayout(self.ep_chips_host, margin=0, h_spacing=4, v_spacing=4)
        ep_lay.addWidget(self.ep_chips_host)

        note_cap = QLabel("Note (type @ to link items)")
        note_cap.setObjectName("mutedLabel")
        note_cap.setStyleSheet("font-size: 8pt; font-weight: 600; margin-top: 4px;")
        ep_lay.addWidget(note_cap)

        self.ep_note_edit = WorkflowMentionNoteEdit()
        self.ep_note_edit.setPlaceholderText("Note… (@ to link)")
        self.ep_note_edit.set_canvas_providers(
            self.search_items,
            self._lookup_canvas_item_title,
            self._lookup_canvas_item_status,
        )
        self.ep_note_edit.note_changed.connect(self._on_panel_meta_changed)
        self.ep_note_edit.ref_clicked.connect(self.jump_to_item)
        ep_lay.addWidget(self.ep_note_edit, 1)

        self.ep_saved_lbl = QLabel("Saved automatically")
        ep_lay.addWidget(self.ep_saved_lbl)
        self.details_stack.addWidget(self.edge_panel)

        # Page 2: Step / Sticky Note Details (with Status synced to top progress bar!)
        self.node_panel = QWidget()
        np_lay = QVBoxLayout(self.node_panel)
        np_lay.setContentsMargins(10, 10, 10, 10)
        np_lay.setSpacing(6)

        np_hdr = QHBoxLayout()
        np_hdr.setSpacing(6)
        self.np_ico = QLabel()
        self.np_ico.setFixedSize(16, 16)
        np_hdr.addWidget(self.np_ico)
        self.np_hdr_lbl = QLabel("STEP")
        self.np_hdr_lbl.setObjectName("sectionHdr")
        np_hdr.addWidget(self.np_hdr_lbl, 1)
        self.np_close_btn = QPushButton()
        self.np_close_btn.setObjectName("iconBtn")
        self.np_close_btn.setFixedSize(22, 22)
        self.np_close_btn.setToolTip("Hide details")
        self.np_close_btn.clicked.connect(lambda: self.details_panel.setVisible(False))
        np_hdr.addWidget(self.np_close_btn)
        np_lay.addLayout(np_hdr)

        np_name_cap = QLabel("Name")
        np_name_cap.setObjectName("mutedLabel")
        np_name_cap.setStyleSheet("font-size: 8pt; font-weight: 600;")
        np_lay.addWidget(np_name_cap)
        self.np_title_edit = QLineEdit()
        self.np_title_edit.setPlaceholderText("Step or note title…")
        self.np_title_edit.textChanged.connect(self._on_node_panel_changed)
        np_lay.addWidget(self.np_title_edit)

        self.np_type_row = QWidget()
        ntr = QHBoxLayout(self.np_type_row)
        ntr.setContentsMargins(0, 0, 0, 0)
        ntr.setSpacing(6)
        self.np_kind_combo = QComboBox()
        for sk in STEP_ORDER:
            self.np_kind_combo.addItem(STEP_SPECS[sk][0], sk)
        self.np_kind_combo.currentIndexChanged.connect(self._on_node_panel_kind_changed)
        ntr.addWidget(self.np_kind_combo, 1)
        self.np_color_btn = QPushButton()
        self.np_color_btn.setFixedSize(28, 26)
        self.np_color_btn.setToolTip("Pick colour")
        self.np_color_btn.clicked.connect(self._pick_node_color)
        ntr.addWidget(self.np_color_btn)
        np_lay.addWidget(self.np_type_row)

        self.np_status_row = QWidget()
        nsr = QHBoxLayout(self.np_status_row)
        nsr.setContentsMargins(0, 0, 0, 0)
        nsr.setSpacing(6)
        ns_lbl = QLabel("Status")
        ns_lbl.setObjectName("mutedLabel")
        ns_lbl.setStyleSheet("font-size: 8pt; font-weight: 600;")
        nsr.addWidget(ns_lbl)
        self.np_status_combo = QComboBox()
        self.np_status_combo.addItem("Unlabeled", "unlabeled")
        self.np_status_combo.addItem("In Progress", "in_progress")
        self.np_status_combo.addItem("Done", "done")
        self.np_status_combo.currentIndexChanged.connect(self._on_node_panel_status_changed)
        nsr.addWidget(self.np_status_combo, 1)
        np_lay.addWidget(self.np_status_row)

        np_note_cap = QLabel("Note (type @ to link items)")
        np_note_cap.setObjectName("mutedLabel")
        np_note_cap.setStyleSheet("font-size: 8pt; font-weight: 600; margin-top: 2px;")
        np_lay.addWidget(np_note_cap)
        self.np_note_edit = WorkflowMentionNoteEdit()
        self.np_note_edit.setPlaceholderText("Note… (@ to link)")
        self.np_note_edit.set_canvas_providers(
            self.search_items,
            self._lookup_canvas_item_title,
            self._lookup_canvas_item_status,
        )
        self.np_note_edit.note_changed.connect(self._on_node_panel_changed)
        self.np_note_edit.ref_clicked.connect(self.jump_to_item)
        np_lay.addWidget(self.np_note_edit, 1)

        self.np_files_box = QWidget()
        nfb = QVBoxLayout(self.np_files_box)
        nfb.setContentsMargins(0, 2, 0, 0)
        nfb.setSpacing(4)
        nf_hdr = QHBoxLayout()
        nf_lbl = QLabel("Attached files")
        nf_lbl.setObjectName("mutedLabel")
        nf_lbl.setStyleSheet("font-size: 8pt; font-weight: 600;")
        nf_hdr.addWidget(nf_lbl, 1)
        self.np_attach_btn = QPushButton("Attach")
        self.np_attach_btn.setObjectName("iconBtn")
        self.np_attach_btn.setFixedHeight(22)
        self.np_attach_btn.setToolTip("Attach file path(s) to this step (never moves or copies originals)")
        self.np_attach_btn.clicked.connect(self._attach_file_via_dialog)
        nf_hdr.addWidget(self.np_attach_btn)
        nfb.addLayout(nf_hdr)
        self.np_files_list = QListWidget()
        self.np_files_list.setMaximumHeight(110)
        self.np_files_list.setToolTip("Right-click a file to detach it from this step")
        self.np_files_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.np_files_list.customContextMenuRequested.connect(self._show_attached_file_menu)
        nfb.addWidget(self.np_files_list)
        np_lay.addWidget(self.np_files_box)

        self.np_saved_lbl = QLabel("Saved automatically")
        np_lay.addWidget(self.np_saved_lbl)
        self.details_stack.addWidget(self.node_panel)

        # Page 3: Group Details
        self.group_panel = QWidget()
        gp_lay = QVBoxLayout(self.group_panel)
        gp_lay.setContentsMargins(10, 10, 10, 10)
        gp_lay.setSpacing(6)

        gp_hdr = QHBoxLayout()
        gp_hdr.setSpacing(6)
        self.gp_ico = QLabel()
        self.gp_ico.setFixedSize(16, 16)
        gp_hdr.addWidget(self.gp_ico)
        gp_title = QLabel("GROUP")
        gp_title.setObjectName("sectionHdr")
        gp_hdr.addWidget(gp_title, 1)
        self.gp_close_btn = QPushButton()
        self.gp_close_btn.setObjectName("iconBtn")
        self.gp_close_btn.setFixedSize(22, 22)
        self.gp_close_btn.setToolTip("Hide details")
        self.gp_close_btn.clicked.connect(lambda: self.details_panel.setVisible(False))
        gp_hdr.addWidget(self.gp_close_btn)
        gp_lay.addLayout(gp_hdr)

        gp_name_row = QHBoxLayout()
        gp_name_row.setSpacing(6)
        self.gp_title_edit = QLineEdit()
        self.gp_title_edit.setPlaceholderText("Group name…")
        self.gp_title_edit.textChanged.connect(self._on_group_panel_title_changed)
        gp_name_row.addWidget(self.gp_title_edit, 1)
        self.gp_color_btn = QPushButton()
        self.gp_color_btn.setFixedSize(28, 26)
        self.gp_color_btn.setToolTip("Pick group colour")
        self.gp_color_btn.clicked.connect(self._pick_group_panel_color)
        gp_name_row.addWidget(self.gp_color_btn)
        gp_lay.addLayout(gp_name_row)

        self.gp_progress_pill = WorkflowProgressPill()
        gp_lay.addWidget(self.gp_progress_pill)

        gp_mem_lbl = QLabel("Members (click to jump)")
        gp_mem_lbl.setObjectName("mutedLabel")
        gp_mem_lbl.setStyleSheet("font-size: 8pt; font-weight: 600; margin-top: 2px;")
        gp_lay.addWidget(gp_mem_lbl)
        self.gp_members_list = QListWidget()
        self.gp_members_list.itemClicked.connect(self._on_group_member_clicked)
        gp_lay.addWidget(self.gp_members_list, 1)

        gp_btns = QHBoxLayout()
        gp_btns.setSpacing(5)
        self.gp_sel_btn = QPushButton("Select All")
        self.gp_sel_btn.setFixedHeight(26)
        self.gp_sel_btn.clicked.connect(self._select_active_group_members)
        gp_btns.addWidget(self.gp_sel_btn, 1)
        self.gp_ung_btn = QPushButton("Ungroup")
        self.gp_ung_btn.setFixedHeight(26)
        self.gp_ung_btn.clicked.connect(self.ungroup_selected)
        gp_btns.addWidget(self.gp_ung_btn, 1)
        gp_lay.addLayout(gp_btns)
        self.details_stack.addWidget(self.group_panel)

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
        self.snap_btn.setStyleSheet(tool_btn_qss)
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

        accent = c["wf_accent"]
        self.drawer_toggle_btn.setIcon(lucide_icon("panel-left", color=text, size=15))
        self.wf_icon_lbl.setPixmap(lucide_pixmap("workflow", color=accent, size=18))
        self.wf_menu_btn.setIcon(lucide_icon("ellipsis", color=text, size=15))
        self.job_pill_btn.setIcon(lucide_icon("briefcase", color=accent, size=13))
        self.select_btn.setIcon(lucide_icon("mouse-pointer-2", color=text, size=14))
        self.pan_btn.setIcon(lucide_icon("hand", color=text, size=14))
        self.add_btn.setIcon(lucide_icon("plus", color=accent, size=14))
        self.arrange_btn.setIcon(lucide_icon("layout-grid", color=text, size=14))
        self.snap_btn.setIcon(lucide_icon("hash", color=accent if self._snap_enabled else text, size=14))
        self.auto_arrange_btn.setIcon(lucide_icon("arrow-right", color=accent, size=14))
        self.search_btn.setIcon(lucide_icon("search", color=accent if self.search_bar.isVisible() else text, size=14))
        self.export_btn.setIcon(lucide_icon("folder-output", color=text, size=14))
        self.browse_files_btn.setIcon(lucide_icon("folder-plus", color=text, size=14))
        self.done_btn.setIcon(lucide_icon("arrow-left", color=c["wf_node_badge_text"], size=14))

        self.progress_pill.apply_theme(eff, c)
        self._apply_save_pill_style(c)
        if hasattr(self, "wf_export_bar"):
            self._style_export_bar(getattr(self, "_export_bar_mode", "info"))
        self.mapping_pill.setStyleSheet(pill_stylesheet(muted, font_pt=7.5))

        self.empty_card.setStyleSheet(
            f"QFrame {{ background-color: {c['wf_overlay_bg']}; border: 1px dashed {c['chip_border']}; border-radius: 10px; }}"
            f"QLabel {{ background: transparent; border: none; }}"
        )
        self.empty_icon.setPixmap(lucide_pixmap("workflow", color=accent, size=34))
        self.empty_title.setStyleSheet(f"color: {text}; font-size: 11pt; font-weight: 600;")
        self.empty_sub.setStyleSheet(f"color: {muted}; font-size: 8.5pt;")

        self.zoom_pill.setStyleSheet(
            f"QFrame {{ background-color: {c['wf_popup_bg']}; border: 1px solid {border}; border-radius: 6px; }}"
        )
        self.zoom_out_btn.setIcon(lucide_icon("minus", color=text, size=14))
        self.zoom_in_btn.setIcon(lucide_icon("plus", color=text, size=14))
        self.minimap_toggle_btn.setIcon(lucide_icon("minimize-2" if self._minimap_visible else "maximize-2", color=accent if self._minimap_visible else text, size=13))
        self.minimap.apply_theme(eff, c)
        self.search_bar.apply_theme(eff, c)
        self._schedule_minimap_refresh()
        self.details_panel.setStyleSheet(
            f"QFrame#sidePanel {{ background-color: {side}; border-left: 1px solid {border}; }}"
        )
        self.fp_ico.setPixmap(lucide_pixmap("file", color=accent, size=14))
        self.fp_close_btn.setIcon(lucide_icon("x", color=text, size=13))
        self.ep_ico.setPixmap(lucide_pixmap("arrow-right", color=accent, size=14))
        self.ep_close_btn.setIcon(lucide_icon("x", color=text, size=13))
        self.ep_route_lbl.setStyleSheet(f"color: {text}; font-size: 8pt; font-weight: 600;")
        self.ep_saved_lbl.setStyleSheet(f"color: {muted}; font-size: 7.5pt;")
        self.np_close_btn.setIcon(lucide_icon("x", color=text, size=13))
        self.np_attach_btn.setIcon(lucide_icon("plus", color=accent, size=12))
        self.np_saved_lbl.setStyleSheet(f"color: {muted}; font-size: 7.5pt;")
        self.gp_ico.setPixmap(lucide_pixmap("layers", color=accent, size=14))
        self.gp_close_btn.setIcon(lucide_icon("x", color=text, size=13))
        self.gp_progress_pill.apply_theme(eff, c)
        self.ep_note_edit.apply_theme(eff, c)
        self.np_note_edit.apply_theme(eff, c)
        if self.file_inspector is not None:
            self.file_inspector.apply_theme(eff)
        if self._editing_file_node_id:
            f_it = self._nodes_by_id.get(self._editing_file_node_id)
            if isinstance(f_it, _FileNodeItem):
                self._refresh_relink_banner(f_it)
        self.label_popup.apply_theme(eff, c)
        for item in self._nodes_by_id.values():
            item.apply_theme(eff, c)
        for grp in self._groups_by_id.values():
            grp.apply_theme(eff, c)
        for edge in self._edges_by_id.values():
            edge.apply_theme(eff, c)
        self._layout_edge_labels()
        self._reposition_overlays()

    def save_state(self) -> str:
        return self._save_state

    def mark_clean_if_no_edits(self) -> None:
        """Clear spurious viewport-dirty state caused by initial widget show/layout."""
        if (
            not self._pending_positions
            and not self._pending_group_positions
            and not self._pending_edge_meta
            and not self._pending_node_meta
        ):
            self._save_timer.stop()
            self._viewport_dirty = False
            self.set_save_state("saved")

    def set_save_state(self, state: str, message: str = "") -> None:
        st = state if state in ("saving", "saved", "error") else "saved"
        self._save_state = st
        self._save_error_msg = str(message or "").strip()
        _eff, c = _current_palette_colors()
        self._apply_save_pill_style(c)
        self.save_state_changed.emit(self._save_state, self._save_error_msg)

    def _apply_save_pill_style(self, c: dict[str, str]) -> None:
        if not hasattr(self, "wf_save_pill"):
            return
        st = self._save_state
        if st == "saving":
            self.wf_save_pill.setText("Saving…")
            self.wf_save_pill.setToolTip(self._save_error_msg or "Saving workflow changes…")
            self.wf_save_pill.setStyleSheet(
                f"QPushButton#wfSavePill {{ background: transparent; border: 1px solid transparent; "
                f"border-radius: 12px; padding: 0 8px; font-size: 7.5pt; font-weight: 600; color: {c['wf_save_saving']}; }}"
                f"QPushButton#wfSavePill:hover {{ background: {c['hover_bg']}; }}"
            )
            self.wf_save_pill.setVisible(True)
        elif st == "error":
            self.wf_save_pill.setText("Save failed — Retry")
            tip = "Workflow save failed. Click to retry."
            if self._save_error_msg:
                tip = f"{self._save_error_msg}\nClick to retry save."
            self.wf_save_pill.setToolTip(tip)
            self.wf_save_pill.setStyleSheet(
                f"QPushButton#wfSavePill {{ background: {c['wf_save_error_bg']}; border: 1px solid {c['wf_save_error_border']}; "
                f"border-radius: 12px; padding: 0 8px; font-size: 7.5pt; font-weight: 600; color: {c['wf_save_error_fg']}; }}"
                f"QPushButton#wfSavePill:hover {{ border-color: {c['wf_save_error_fg']}; }}"
            )
            self.wf_save_pill.setVisible(True)
        else:
            self.wf_save_pill.setText("✓ Saved")
            self.wf_save_pill.setToolTip(self._save_error_msg or "All workflow changes saved (click to flush save)")
            self.wf_save_pill.setStyleSheet(
                f"QPushButton#wfSavePill {{ background: transparent; border: 1px solid transparent; "
                f"border-radius: 12px; padding: 0 8px; font-size: 7.5pt; font-weight: 600; color: {c['wf_save_ok']}; }}"
                f"QPushButton#wfSavePill:hover {{ background: {c['hover_bg']}; }}"
            )
            self.wf_save_pill.setVisible(False)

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
        dp_w = self.details_panel.width()
        self.details_panel.setGeometry(max(0, w - dp_w), 0, dp_w, h)
        right_inset = dp_w if self.details_panel.isVisible() else 0
        self.minimap.move(
            max(12, w - right_inset - self.minimap.width() - 14),
            max(12, h - self.minimap.height() - 14),
        )
        self.search_bar.adjustSize()
        self.search_bar.move(max(12, (w - right_inset - self.search_bar.width()) // 2), 12)
        if self.details_panel.isVisible():
            self.details_panel.raise_()
        if self.minimap.isVisible():
            self.minimap.raise_()
        if self.search_bar.isVisible():
            self.search_bar.raise_()
        if self.label_popup.isVisible():
            self.label_popup.raise_()
        self._sync_empty_visibility()

    def _sync_empty_visibility(self) -> None:
        self.empty_card.setVisible(len(self._nodes_by_id) == 0)

    def eventFilter(self, obj: QWidget, event: QEvent) -> bool:  # noqa: N802
        if obj is self.canvas_host and event.type() == QEvent.Type.Resize:
            self._reposition_overlays()
        if (
            self._search_outside_installed
            and self.search_bar.isVisible()
            and event.type() == QEvent.Type.MouseButtonPress
        ):
            if isinstance(obj, QWidget):
                if (
                    obj is self.search_bar
                    or self.search_bar.isAncestorOf(obj)
                    or obj is self.search_btn
                    or self.search_btn.isAncestorOf(obj)
                ):
                    return super().eventFilter(obj, event)
                self.search_bar.close_bar()
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # Loading, Nodes, Edges, Drag/Drop, Paste, Delete, Undo
    # ------------------------------------------------------------------

    def _push_undo(self, action: dict[str, Any]) -> None:
        self._undo_stack.append(action)
        self._redo_stack.clear()
        if len(self._undo_stack) > MAX_UNDO:
            del self._undo_stack[:-MAX_UNDO]

    def _clear_scene_items(self) -> None:
        self._nodes_by_id.clear()
        self._nodes_by_path.clear()
        self._groups_by_id.clear()
        self._edges_by_id.clear()
        self._edges_by_node.clear()
        self.scene.clear()

    def _register_group_item(self, grp: GroupFrameItem) -> None:
        self._groups_by_id[grp.group_id] = grp
        grp.moved_delta.connect(self._on_group_moved_delta)
        grp.position_changed.connect(self._on_group_position_changed)
        grp.context_menu_requested.connect(self._show_group_context_menu)
        grp.rename_requested.connect(self.rename_group_dialog)
        self.scene.addItem(grp)

    def _on_group_moved_delta(self, group_id: str, dx: float, dy: float) -> None:
        if self._moving_group_members:
            return
        grp = self._groups_by_id.get(group_id)
        if grp is None:
            return
        self._moving_group_members = True
        try:
            for mid in grp.member_ids():
                m = self._nodes_by_id.get(mid)
                if m is not None and not m.isSelected():
                    m.setPos(m.pos() + QPointF(dx, dy))
        finally:
            self._moving_group_members = False

    def _on_group_position_changed(self, group_id: str, x: float, y: float) -> None:
        self._pending_group_positions[group_id] = (x, y)
        self.set_save_state("saving")
        self._save_timer.start()

    def _on_snap_toggled(self, checked: bool) -> None:
        self._snap_enabled = bool(checked)
        _eff, c = _current_palette_colors()
        self.snap_btn.setIcon(lucide_icon("hash", color=c["wf_accent"] if checked else c["text"], size=14))
        self._emit_status_hint(extra="Snap to grid ON (24 px)" if checked else "Snap to grid OFF")

    def _snap_val(self, v: float) -> float:
        return round(v / GRID_SIZE) * GRID_SIZE

    def _all_positions_snapshot(self) -> dict[str, tuple[str, float, float]]:
        snap: dict[str, tuple[str, float, float]] = {}
        for nid, it in self._nodes_by_id.items():
            snap[nid] = ("node", float(it.pos().x()), float(it.pos().y()))
        for gid, grp in self._groups_by_id.items():
            snap[gid] = ("group", float(grp.pos().x()), float(grp.pos().y()))
        return snap

    def _on_move_drag_started(self) -> None:
        self._drag_before_positions = self._all_positions_snapshot()

    def _on_move_drag_finished(self) -> None:
        before = self._drag_before_positions
        self._drag_before_positions = None
        if before is None:
            return
        if self._snap_enabled:
            self._moving_group_members = True
            try:
                for nid, it in self._nodes_by_id.items():
                    if nid in before and (abs(it.pos().x() - before[nid][1]) > 0.5 or abs(it.pos().y() - before[nid][2]) > 0.5):
                        it.setPos(self._snap_val(it.pos().x()), self._snap_val(it.pos().y()))
                for gid, grp in self._groups_by_id.items():
                    if gid in before and (abs(grp.pos().x() - before[gid][1]) > 0.5 or abs(grp.pos().y() - before[gid][2]) > 0.5):
                        grp.set_pos_silent(QPointF(self._snap_val(grp.pos().x()), self._snap_val(grp.pos().y())))
                        self._pending_group_positions[gid] = (grp.pos().x(), grp.pos().y())
            finally:
                self._moving_group_members = False
        after = self._all_positions_snapshot()
        old_m: dict[str, tuple[str, float, float]] = {}
        new_m: dict[str, tuple[str, float, float]] = {}
        for k, aval in after.items():
            bval = before.get(k)
            if bval is not None and (abs(aval[1] - bval[1]) > 0.5 or abs(aval[2] - bval[2]) > 0.5):
                old_m[k] = bval
                new_m[k] = aval
        if old_m:
            self._push_undo({"kind": "move_items", "old": old_m, "new": new_m})
            self._save_timer.start()

    def select_all(self) -> int:
        for it in self._nodes_by_id.values():
            it.setSelected(True)
        for grp in self._groups_by_id.values():
            grp.setSelected(True)
        n = len(self._nodes_by_id) + len(self._groups_by_id)
        self._emit_status_hint(extra=f"Selected {n} item(s)")
        return n

    def _selected_movable_nodes(self) -> list[Any]:
        return [
            it for it in self.scene.selectedItems()
            if isinstance(it, (_FileNodeItem, StepNodeItem, StickyNodeItem))
        ]

    def _show_arrange_menu(self) -> None:
        menu = QMenu(self)
        nodes = self._selected_movable_nodes()
        can_align = len(nodes) >= 2
        can_dist = len(nodes) >= 3
        can_grp = len(nodes) >= 1
        has_grp_sel = any(isinstance(it, GroupFrameItem) for it in self.scene.selectedItems())
        for label, key in (
            ("Align Left", "left"),
            ("Align Center", "hcenter"),
            ("Align Right", "right"),
            ("Align Top", "top"),
            ("Align Middle", "vcenter"),
            ("Align Bottom", "bottom"),
        ):
            a = menu.addAction(label)
            a.setEnabled(can_align)
            a.triggered.connect(lambda _c=False, k=key: self.align_selected(k))
        menu.addSeparator()
        a_dh = menu.addAction("Space Horizontally")
        a_dh.setEnabled(can_dist)
        a_dh.triggered.connect(lambda: self.distribute_selected("horizontal"))
        a_dv = menu.addAction("Space Vertically")
        a_dv.setEnabled(can_dist)
        a_dv.triggered.connect(lambda: self.distribute_selected("vertical"))
        menu.addSeparator()
        a_grp = menu.addAction(lucide_icon("layers", size=14), "Group Selection… (Ctrl+G)")
        a_grp.setEnabled(can_grp)
        a_grp.triggered.connect(self.group_selected_dialog)
        a_ungrp = menu.addAction("Ungroup")
        a_ungrp.setEnabled(has_grp_sel)
        a_ungrp.triggered.connect(self.ungroup_selected)
        menu.exec(self.arrange_btn.mapToGlobal(QPoint(0, self.arrange_btn.height())))

    def align_selected(self, mode: str) -> bool:
        nodes = self._selected_movable_nodes()
        if len(nodes) < 2:
            return False
        old_m = {n.node_id: ("node", float(n.pos().x()), float(n.pos().y())) for n in nodes}
        if mode == "left":
            target = min(n.pos().x() for n in nodes)
            for n in nodes:
                n.setPos(target, n.pos().y())
        elif mode == "right":
            target = max(n.pos().x() + n.card_size()[0] for n in nodes)
            for n in nodes:
                n.setPos(target - n.card_size()[0], n.pos().y())
        elif mode == "hcenter":
            target = sum(n.pos().x() + n.card_size()[0] / 2.0 for n in nodes) / len(nodes)
            for n in nodes:
                n.setPos(target - n.card_size()[0] / 2.0, n.pos().y())
        elif mode == "top":
            target = min(n.pos().y() for n in nodes)
            for n in nodes:
                n.setPos(n.pos().x(), target)
        elif mode == "bottom":
            target = max(n.pos().y() + n.card_size()[1] for n in nodes)
            for n in nodes:
                n.setPos(n.pos().x(), target - n.card_size()[1])
        elif mode == "vcenter":
            target = sum(n.pos().y() + n.card_size()[1] / 2.0 for n in nodes) / len(nodes)
            for n in nodes:
                n.setPos(n.pos().x(), target - n.card_size()[1] / 2.0)
        new_m = {n.node_id: ("node", float(n.pos().x()), float(n.pos().y())) for n in nodes}
        self._push_undo({"kind": "move_items", "old": old_m, "new": new_m})
        self._save_timer.start()
        self._emit_status_hint(extra=f"Aligned {len(nodes)} item(s)")
        return True

    def distribute_selected(self, axis: str) -> bool:
        nodes = self._selected_movable_nodes()
        if len(nodes) < 3:
            return False
        old_m = {n.node_id: ("node", float(n.pos().x()), float(n.pos().y())) for n in nodes}
        if axis == "horizontal":
            ordered = sorted(nodes, key=lambda n: n.pos().x())
            first_x = ordered[0].pos().x()
            last_end = ordered[-1].pos().x() + ordered[-1].card_size()[0]
            total_w = sum(n.card_size()[0] for n in ordered)
            gap = (last_end - first_x - total_w) / (len(ordered) - 1)
            cur_x = first_x
            for n in ordered:
                n.setPos(cur_x, n.pos().y())
                cur_x += n.card_size()[0] + gap
        else:
            ordered = sorted(nodes, key=lambda n: n.pos().y())
            first_y = ordered[0].pos().y()
            last_end = ordered[-1].pos().y() + ordered[-1].card_size()[1]
            total_h = sum(n.card_size()[1] for n in ordered)
            gap = (last_end - first_y - total_h) / (len(ordered) - 1)
            cur_y = first_y
            for n in ordered:
                n.setPos(n.pos().x(), cur_y)
                cur_y += n.card_size()[1] + gap
        new_m = {n.node_id: ("node", float(n.pos().x()), float(n.pos().y())) for n in nodes}
        self._push_undo({"kind": "move_items", "old": old_m, "new": new_m})
        self._save_timer.start()
        self._emit_status_hint(extra=f"Spaced {len(nodes)} item(s) evenly")
        return True

    def group_selected_dialog(self) -> GroupFrameItem | None:
        nodes = self._selected_movable_nodes()
        if not nodes:
            return None
        name, ok = ask_text(self, "Group Selection", "Group name", text="Approval stage", icon_name="layers", confirm_text="Group")
        if not ok or not name.strip():
            return None
        return self.create_group_from_nodes(nodes, name.strip())

    def create_group_from_nodes(self, nodes: list[Any], title: str, *, color: str = "#0078D4") -> GroupFrameItem | None:
        if not self._workflow_id or not nodes:
            return None
        min_x = min(n.pos().x() for n in nodes) - 28.0
        min_y = min(n.pos().y() for n in nodes) - 42.0
        max_x = max(n.pos().x() + n.card_size()[0] for n in nodes) + 28.0
        max_y = max(n.pos().y() + n.card_size()[1] for n in nodes) + 24.0
        member_ids = [n.node_id for n in nodes]
        gd = self.store.add_workflow_group(
            self._workflow_id,
            title=title,
            color=color,
            x=min_x,
            y=min_y,
            width=max_x - min_x,
            height=max_y - min_y,
            meta={"node_ids": member_ids},
        )
        eff, c = _current_palette_colors()
        grp = GroupFrameItem(gd, theme_eff=eff, colors=c)
        self._register_group_item(grp)
        self.scene.clearSelection()
        grp.setSelected(True)
        self._push_undo({"kind": "add_group", "group": dict(gd)})
        self._schedule_minimap_refresh()
        self._emit_status_hint(extra=f"Grouped {len(nodes)} item(s) as '{title}'")
        return grp

    def rename_group_dialog(self, group_id: str) -> None:
        grp = self._groups_by_id.get(group_id)
        if grp is None:
            return
        name, ok = ask_text(self, "Rename Group", "Group name", text=grp.title(), icon_name="pencil", confirm_text="Save")
        if not ok or not name.strip() or name.strip() == grp.title():
            return
        old_t, new_t = grp.title(), name.strip()
        grp.set_group_meta(title=new_t)
        self.store.update_workflow_group(group_id, title=new_t)
        self._push_undo({"kind": "group_meta", "group_id": group_id, "old": (old_t, grp.color()), "new": (new_t, grp.color())})

    def _show_group_context_menu(self, group_id: str, global_pos) -> None:
        grp = self._groups_by_id.get(group_id)
        if grp is None:
            return
        if not grp.isSelected():
            self.scene.clearSelection()
            grp.setSelected(True)
        menu = QMenu(self)
        a_sel = menu.addAction("Select Group Members")
        a_ctr = menu.addAction(lucide_icon("search", size=14), "Center View on Group")
        a_ren = menu.addAction(lucide_icon("pencil", size=14), "Rename Group…")
        a_col = menu.addAction(lucide_icon("palette", size=14), "Change Colour…")
        a_dup = menu.addAction(lucide_icon("copy-plus", size=14), f"Duplicate Group{self._sc_hint('wf_duplicate')}")
        menu.addSeparator()
        a_ung = menu.addAction("Ungroup (Keep Items)")
        a_del = menu.addAction(lucide_icon("trash", size=14), "Delete Group & Items")
        chosen = menu.exec(global_pos)
        if chosen is a_sel:
            for mid in grp.member_ids():
                m = self._nodes_by_id.get(mid)
                if m is not None:
                    m.setSelected(True)
        elif chosen is a_ctr:
            self.jump_to_item("group", group_id)
        elif chosen is a_ren:
            self.rename_group_dialog(group_id)
        elif chosen is a_col:
            col = pick_color(self, QColor(grp.color()), "Group Colour")
            if col is not None and col.isValid():
                old_c = grp.color()
                grp.set_group_meta(color=col.name())
                self.store.update_workflow_group(group_id, color=col.name())
                self._push_undo({"kind": "group_meta", "group_id": group_id, "old": (grp.title(), old_c), "new": (grp.title(), col.name())})
        elif chosen is a_dup:
            for mid in grp.member_ids():
                m = self._nodes_by_id.get(mid)
                if m is not None:
                    m.setSelected(True)
            grp.setSelected(True)
            self.duplicate_selected()
        elif chosen is a_ung:
            self.ungroup_selected()
        elif chosen is a_del:
            for mid in grp.member_ids():
                m = self._nodes_by_id.get(mid)
                if m is not None:
                    m.setSelected(True)
            grp.setSelected(True)
            self.delete_selected_nodes()

    def ungroup_selected(self) -> int:
        grps = [it for it in self.scene.selectedItems() if isinstance(it, GroupFrameItem)]
        if not grps:
            return 0
        snaps = []
        for grp in grps:
            snaps.append(
                {
                    "id": grp.group_id,
                    "workflow_id": self._workflow_id,
                    "title": grp.title(),
                    "color": grp.color(),
                    "x": float(grp.pos().x()),
                    "y": float(grp.pos().y()),
                    "width": grp.size()[0],
                    "height": grp.size()[1],
                    "meta": grp.meta(),
                }
            )
            self.store.delete_workflow_group(grp.group_id)
            self._groups_by_id.pop(grp.group_id, None)
            self._pending_group_positions.pop(grp.group_id, None)
            self.scene.removeItem(grp)
        self._push_undo({"kind": "delete_groups", "groups": snaps})
        self._schedule_minimap_refresh()
        self._emit_status_hint(extra=f"Ungrouped {len(snaps)} group(s)")
        return len(snaps)

    def _snapshot_node_full(self, item: Any) -> dict[str, Any]:
        base = {
            "id": item.node_id,
            "workflow_id": self._workflow_id,
            "x": float(item.pos().x()),
            "y": float(item.pos().y()),
            "title": item.title(),
        }
        if isinstance(item, _FileNodeItem):
            base.update({"node_kind": "file", "file_path": item.file_path(), "ref_id": item.ref_id})
        else:
            base.update(
                {
                    "node_kind": item.node_kind,
                    "step_kind": item.step_kind,
                    "color": item.color(),
                    "note": item.note(),
                    "width": item.card_size()[0],
                    "height": item.card_size()[1],
                    "meta": item.meta(),
                }
            )
        return base

    def copy_selected(self) -> int:
        """Copy selected nodes, internal connections (labels+notes), and groups (never touches real files)."""
        nodes = self._selected_movable_nodes()
        if not nodes:
            return 0
        node_ids = {n.node_id for n in nodes}
        node_snaps = [self._snapshot_node_full(n) for n in nodes]
        edge_snaps = [
            {
                "id": e.edge_id,
                "source_node_id": e.source_node_id,
                "source_port": e.source_port,
                "target_node_id": e.target_node_id,
                "target_port": e.target_port,
                "label": e.label,
                "note": e.note,
            }
            for e in self._edges_by_id.values()
            if e.source_node_id in node_ids and e.target_node_id in node_ids
        ]
        sel_groups = [it for it in self.scene.selectedItems() if isinstance(it, GroupFrameItem)]
        grp_snaps = [
            {
                "title": g.title(),
                "color": g.color(),
                "x": float(g.pos().x()),
                "y": float(g.pos().y()),
                "width": g.size()[0],
                "height": g.size()[1],
                "node_ids": [mid for mid in g.member_ids() if mid in node_ids],
            }
            for g in sel_groups
            if any(mid in node_ids for mid in g.member_ids())
        ]
        self._canvas_clipboard = {"nodes": node_snaps, "edges": edge_snaps, "groups": grp_snaps}
        self._emit_status_hint(extra=f"Copied {len(node_snaps)} item(s), {len(edge_snaps)} connection(s)")
        return len(node_snaps)

    def _spawn_cloned_subgraph(self, data: dict[str, Any], *, dx: float = 48.0, dy: float = 48.0) -> tuple[list[str], list[str], list[str]]:
        import uuid

        eff, c = _current_palette_colors()
        id_map: dict[str, str] = {}
        new_node_ids: list[str] = []
        new_edge_ids: list[str] = []
        new_group_ids: list[str] = []
        self.scene.clearSelection()

        for ns in data.get("nodes", []):
            new_id = str(uuid.uuid4())
            id_map[str(ns["id"])] = new_id
            nx, ny = float(ns["x"]) + dx, float(ns["y"]) + dy
            if ns["node_kind"] == "file" and ns.get("file_path"):
                nd, _ok = self.store.add_workflow_file_node(
                    self._workflow_id,
                    ns["file_path"],
                    x=nx,
                    y=ny,
                    allow_duplicate=True,
                    node_id=new_id,
                )
            else:
                nd = self.store.add_workflow_node(
                    self._workflow_id,
                    node_kind=ns["node_kind"],
                    title=ns["title"],
                    step_kind=ns.get("step_kind", ""),
                    color=ns.get("color", ""),
                    note=ns.get("note", ""),
                    x=nx,
                    y=ny,
                    width=float(ns.get("width", STEP_W)),
                    height=float(ns.get("height", STEP_H)),
                    meta=ns.get("meta") or {},
                    node_id=new_id,
                )
            item = self._create_graphics_node(nd, eff, c)
            self._register_node_item(item)
            item.setSelected(True)
            new_node_ids.append(new_id)

        for es in data.get("edges", []):
            nsrc = id_map.get(str(es["source_node_id"]))
            ntgt = id_map.get(str(es["target_node_id"]))
            if not nsrc or not ntgt:
                continue
            ed, ok = self.store.add_workflow_edge(
                self._workflow_id,
                nsrc,
                ntgt,
                source_port=str(es.get("source_port") or "out"),
                target_port=str(es.get("target_port") or "in"),
                label=str(es.get("label") or ""),
                note=str(es.get("note") or ""),
            )
            if ok and ed is not None:
                eitem = _WorkflowEdgeItem(ed, self._nodes_by_id[nsrc], self._nodes_by_id[ntgt], theme_eff=eff, colors=c)
                self._register_edge_item(eitem)
                new_edge_ids.append(str(ed["id"]))

        for gs in data.get("groups", []):
            mapped = [id_map[m] for m in gs.get("node_ids", []) if m in id_map]
            if not mapped:
                continue
            gd = self.store.add_workflow_group(
                self._workflow_id,
                title=gs["title"],
                color=gs.get("color", "#0078D4"),
                x=float(gs["x"]) + dx,
                y=float(gs["y"]) + dy,
                width=float(gs["width"]),
                height=float(gs["height"]),
                meta={"node_ids": mapped},
            )
            grp = GroupFrameItem(gd, theme_eff=eff, colors=c)
            self._register_group_item(grp)
            grp.setSelected(True)
            new_group_ids.append(str(gd["id"]))

        self._relayout_rework_edges()
        self._layout_edge_labels()
        self._sync_empty_visibility()
        return new_node_ids, new_edge_ids, new_group_ids

    def paste_canvas_clipboard(self) -> int:
        if not self._canvas_clipboard or not self._workflow_id:
            return 0
        nids, eids, gids = self._spawn_cloned_subgraph(self._canvas_clipboard, dx=48.0, dy=48.0)
        if nids:
            self._push_undo(
                {
                    "kind": "batch_add",
                    "node_ids": nids,
                    "edge_ids": eids,
                    "group_ids": gids,
                    "nodes": [self._snapshot_node_full(self._nodes_by_id[i]) for i in nids],
                    "edges": [
                        {
                            "id": e.edge_id,
                            "source_node_id": e.source_node_id,
                            "source_port": e.source_port,
                            "target_node_id": e.target_node_id,
                            "target_port": e.target_port,
                            "label": e.label,
                            "note": e.note,
                        }
                        for e in (self._edges_by_id[i] for i in eids if i in self._edges_by_id)
                    ],
                    "groups": [
                        {
                            "id": g.group_id,
                            "title": g.title(),
                            "color": g.color(),
                            "x": float(g.pos().x()),
                            "y": float(g.pos().y()),
                            "width": g.size()[0],
                            "height": g.size()[1],
                            "meta": g.meta(),
                        }
                        for g in (self._groups_by_id[i] for i in gids if i in self._groups_by_id)
                    ],
                }
            )
            self._emit_status_hint(extra=f"Pasted {len(nids)} item(s), {len(eids)} connection(s)")
        return len(nids)

    def duplicate_selected(self) -> int:
        if self.copy_selected() == 0:
            return 0
        return self.paste_canvas_clipboard()

    def _register_node_item(self, item: Any) -> None:
        self._nodes_by_id[item.node_id] = item
        if isinstance(item, _FileNodeItem):
            p_str = item.file_path()
            if p_str:
                norm = os.path.normcase(os.path.normpath(p_str))
                self._nodes_by_path.setdefault(norm, []).append(item)
                self._attach_node_thumbnail(item, Path(p_str))
        else:
            item.edit_requested.connect(self._on_node_edit_requested)
        item.position_changed.connect(self._on_node_position_changed)
        item.geometry_changed.connect(self._on_node_geometry_changed)
        item.context_menu_requested.connect(self._show_node_context_menu)
        self.scene.addItem(item)

    def _create_graphics_node(self, nd: dict[str, Any], eff: str, c: dict[str, str]) -> Any:
        kind = str(nd.get("node_kind") or "file").lower()
        if kind == "step":
            return StepNodeItem(nd, theme_eff=eff, colors=c)
        if kind == "sticky":
            return StickyNodeItem(nd, theme_eff=eff, colors=c)
        return _FileNodeItem(nd, theme_eff=eff, colors=c)

    def _relayout_rework_edges(self) -> None:
        """Stack backward rework arrows cleanly ABOVE all intermediate cards so none overlap."""
        rework_edges = [
            e for e in self._edges_by_id.values()
            if (not e._is_same_col_down())
            and e._target_node.pos().x() < e._source_node.pos().x() - 60.0
        ]
        if not rework_edges:
            return
        all_tops = [n.pos().y() for n in self._nodes_by_id.values()]
        base_top = min(all_tops) if all_tops else 0.0
        for lane, edge in enumerate(sorted(rework_edges, key=lambda e: e.edge_id)):
            edge.update_geometry(rework_top_y=base_top - 64.0 - lane * 38.0)

    def _register_edge_item(self, edge: _WorkflowEdgeItem) -> None:
        self._edges_by_id[edge.edge_id] = edge
        self._edges_by_node.setdefault(edge.source_node_id, []).append(edge)
        self._edges_by_node.setdefault(edge.target_node_id, []).append(edge)
        edge.context_menu_requested.connect(self._show_edge_context_menu)
        edge.edit_label_requested.connect(self.open_inline_label_editor)
        self.scene.addItem(edge)

    def _edge_label_suggestions(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        try:
            recent = self.store.list_recent_workflow_edge_labels(limit=8)
        except Exception:
            recent = []
        for s in list(recent) + list(COMMON_EDGE_LABELS):
            cleaned = s.strip()
            k = cleaned.lower()
            if cleaned and k not in seen:
                seen.add(k)
                out.append(cleaned)
        return out

    def _layout_edge_labels(self) -> None:
        """Keep every edge label pill legible and clear of files, ports, and other labels."""
        edges = [e for e in self._edges_by_id.values() if e.has_badge()]
        if not edges:
            return
        zoom = max(MIN_ZOOM, float(self.view.zoom_level() or 1.0))
        obstacles: list[QRectF] = []
        for node in self._nodes_by_id.values():
            p = node.pos()
            # Protect the card body PLUS left/right ports!
            obstacles.append(QRectF(p.x() - 20.0, p.y() - 10.0, NODE_W + 40.0, NODE_H + 20.0))

        placed: list[QRectF] = []
        t_candidates = (0.50, 0.36, 0.64, 0.28, 0.72)
        y_offsets = (0.0, -24.0, 24.0, -48.0, 48.0, -76.0, 76.0, -104.0, 104.0, -136.0, 136.0, -172.0, 172.0, -212.0, 212.0)

        for edge in sorted(edges, key=lambda e: e.edge_id):
            sz = edge.estimate_pill_size(zoom)
            hw = sz.width() / 2.0
            hh = sz.height() / 2.0
            best_pt: QPointF | None = None
            best_area = float("inf")
            found_clean = False
            step_scale = max(1.0, max(0.75, min(2.4, 1.0 / max(0.25, zoom))))
            for t in t_candidates:
                base = edge._path.pointAtPercent(t)
                for dy in y_offsets:
                    cand_pt = QPointF(base.x(), base.y() + dy * step_scale)
                    cand_rect = QRectF(cand_pt.x() - hw - 4.0, cand_pt.y() - hh - 3.0, sz.width() + 8.0, sz.height() + 6.0)
                    overlap = 0.0
                    for obs in obstacles + placed:
                        inter = cand_rect.intersected(obs)
                        if not inter.isEmpty():
                            overlap += inter.width() * inter.height()
                    if overlap <= 0.01:
                        best_pt = cand_pt
                        best_area = 0.0
                        found_clean = True
                        break
                    if overlap < best_area:
                        best_area = overlap
                        best_pt = cand_pt
                if found_clean:
                    break
            # Fallback ring search if densely packed (e.g. very zoomed out 40%)
            if not found_clean:
                mid = edge.midpoint_scene_pos()
                for ring_r in (260.0, 340.0, 440.0):
                    for deg in (270, 90, 240, 300, 120, 60, 180, 0):
                        rad = math.radians(deg)
                        cand_pt = QPointF(mid.x() + math.cos(rad) * ring_r * step_scale, mid.y() + math.sin(rad) * ring_r * step_scale)
                        cand_rect = QRectF(cand_pt.x() - hw - 4.0, cand_pt.y() - hh - 3.0, sz.width() + 8.0, sz.height() + 6.0)
                        if all(cand_rect.intersected(obs).isEmpty() for obs in obstacles + placed):
                            best_pt = cand_pt
                            found_clean = True
                            break
                    if found_clean:
                        break
            if best_pt is None:
                best_pt = edge.midpoint_scene_pos()
            edge.set_label_placement(best_pt, zoom)
            placed.append(QRectF(best_pt.x() - hw - 4.0, best_pt.y() - hh - 3.0, sz.width() + 8.0, sz.height() + 6.0))

    def _lookup_canvas_item_title(self, kind: str, item_id: str) -> str | None:
        if kind == "node":
            it = self._nodes_by_id.get(item_id)
            return it.title() if it is not None else None
        if kind == "edge":
            e = self._edges_by_id.get(item_id)
            if e is None:
                return None
            return e.label.strip() or f"{e._source_node.title()} → {e._target_node.title()}"
        if kind == "group":
            g = self._groups_by_id.get(item_id)
            return g.title() if g is not None else None
        return None

    def _lookup_canvas_item_status(self, kind: str, item_id: str) -> tuple[str, str]:
        """Lightweight in-memory ref health lookup (zero sync disk/SMB probes)."""
        if kind == "node":
            it = self._nodes_by_id.get(item_id)
            if it is None:
                return "removed", "Node removed from canvas"
            if isinstance(it, _FileNodeItem):
                st = it.health_state()
                if st == "missing":
                    return "missing", it.health_reason() or "Missing file on disk"
                if st == "offline":
                    why = it.health_reason()
                    return "offline", (f"Offline network path — {why}" if why else "Offline network path")
            return "ok", ""
        if kind == "edge":
            if item_id not in self._edges_by_id:
                return "removed", "Connection removed from canvas"
            return "ok", ""
        if kind == "group":
            if item_id not in self._groups_by_id:
                return "removed", "Group removed from canvas"
            return "ok", ""
        return "removed", "Item removed from canvas"

    def _refresh_progress_pill(self) -> None:
        total = 0
        done = 0
        in_prog = 0
        issues = 0
        offline = 0
        for it in self._nodes_by_id.values():
            if isinstance(it, _FileNodeItem):
                total += 1
                if it.is_offline():
                    offline += 1
                elif it.is_missing():
                    issues += 1
                st = it.status()
                if st == "done":
                    done += 1
                elif st == "in_progress":
                    in_prog += 1
            elif isinstance(it, StepNodeItem):
                total += 1
                st = it.status()
                if st == "done":
                    done += 1
                elif st == "in_progress":
                    in_prog += 1
        self.progress_pill.set_counts(total=total, done=done, in_progress=in_prog, issues=issues, offline=offline)

    def _stop_probe_timer(self, node_id: str) -> None:
        tm = self._probe_timers.pop(node_id, None)
        if tm is not None:
            tm.stop()
            tm.deleteLater()

    def _cancel_relocation_scan(self) -> None:
        self._reloc_gen += 1
        self._reloc_cancel_event.set()
        self._reloc_scanning = False
        if self._editing_file_node_id and self.file_panel.isVisible():
            f_it = self._nodes_by_id.get(self._editing_file_node_id)
            if isinstance(f_it, _FileNodeItem):
                self._refresh_relink_banner(f_it)

    def _cancel_async_checks(self) -> None:
        self._health_gen += 1
        self._health_cancel_event.set()
        self._health_cancel_event = threading.Event()
        for nid in list(self._probe_timers.keys()):
            self._stop_probe_timer(nid)
        self._node_probe_gen.clear()
        self._reloc_gen += 1
        self._reloc_cancel_event.set()
        self._reloc_cancel_event = threading.Event()
        self._reloc_scanning = False
        self._reloc_pending = False

    def _probe_file_node(self, item: _FileNodeItem, *, force: bool = False) -> None:
        if self._shutting_down:
            return
        p_str = item.file_path()
        if not p_str:
            item.set_health_state("missing", "No path recorded")
            return
        if force:
            item.set_health_state("checking")
        nid = item.node_id
        self._stop_probe_timer(nid)
        h_gen = self._health_gen
        n_gen = self._node_probe_gen.get(nid, 0) + 1
        self._node_probe_gen[nid] = n_gen
        cancel_ev = self._health_cancel_event
        is_net = is_network_or_unc_path(p_str, self._net_roots)
        pool = self._health_net_pool if is_net else self._health_local_pool
        timeout_ms = self._net_probe_timeout_ms if is_net else self._local_probe_timeout_ms
        probe_fn = self._probe_fn
        bridge = self._health_bridge

        tm = QTimer(self)
        tm.setSingleShot(True)
        tm.setInterval(max(50, int(timeout_ms)))
        tm.timeout.connect(
            lambda _h=h_gen, _n=n_gen, _nid=nid, _net=is_net: self._on_probe_timeout(_h, _n, _nid, _net)
        )
        self._probe_timers[nid] = tm
        tm.start()

        def _work() -> None:
            if cancel_ev.is_set():
                return
            try:
                st, why = probe_fn(p_str)
            except Exception as exc:
                st, why = ("offline" if is_net else "missing"), str(exc)
            if cancel_ev.is_set():
                return
            try:
                bridge.probe_done.emit(h_gen, n_gen, nid, st, why)
            except RuntimeError:
                pass

        pool.start(_FnRunnable(_work))

    def _probe_all_file_nodes(self) -> None:
        if self._shutting_down:
            return
        self._net_roots = get_network_drive_roots()
        for it in list(self._nodes_by_id.values()):
            if isinstance(it, _FileNodeItem):
                self._probe_file_node(it)

    def _on_probe_timeout(self, h_gen: int, n_gen: int, node_id: str, is_net: bool) -> None:
        if self._shutting_down or h_gen != self._health_gen or self._node_probe_gen.get(node_id) != n_gen:
            return
        self._stop_probe_timer(node_id)
        # Bump token so any late hung SMB result is silently discarded
        self._node_probe_gen[node_id] = n_gen + 1
        it = self._nodes_by_id.get(node_id)
        if not isinstance(it, _FileNodeItem):
            return
        reason = "Network path timed out (drive may be sleeping or disconnected)" if is_net else "Timed out checking file"
        it.set_health_state("offline", reason)
        self._refresh_progress_pill()
        if self._editing_file_node_id == node_id and self.file_panel.isVisible():
            self._refresh_relink_banner(it)
            if self.file_inspector is not None:
                self.file_inspector.setEnabled(False)
                self.file_inspector.meta_label.setText(f"Offline · {it.file_path()}")

    def _on_probe_done(self, h_gen: int, n_gen: int, node_id: str, state: str, reason: str) -> None:
        if self._shutting_down or h_gen != self._health_gen or self._node_probe_gen.get(node_id) != n_gen:
            return
        self._stop_probe_timer(node_id)
        it = self._nodes_by_id.get(node_id)
        if not isinstance(it, _FileNodeItem):
            return
        prev = it.health_state()
        it.set_health_state(state, reason)
        self._refresh_progress_pill()
        self._schedule_minimap_refresh()
        if self._editing_file_node_id == node_id and self.file_panel.isVisible():
            self._refresh_relink_banner(it)
            if self.file_inspector is not None:
                if state == "ok":
                    self.file_inspector.setEnabled(True)
                    self.file_inspector.show_selection([Path(it.file_path())])
                elif state == "offline":
                    self.file_inspector.setEnabled(False)
                    self.file_inspector.meta_label.setText(f"Offline · {it.file_path()}")
                else:
                    self.file_inspector.setEnabled(False)
                    self.file_inspector.meta_label.setText(f"Missing · {it.file_path()}")
        if state == "missing" and (prev != "missing" or not it.relocated_path()):
            if self._probe_timers or self._reloc_scanning:
                self._reloc_pending = True
            else:
                self._scan_missing_file_relocations()
        elif not self._probe_timers and self._reloc_pending and not self._reloc_scanning:
            self._reloc_pending = False
            self._scan_missing_file_relocations()

    def _retry_active_file_probe(self) -> None:
        item = self._nodes_by_id.get(self._editing_file_node_id)
        if isinstance(item, _FileNodeItem):
            self._probe_file_node(item, force=True)
            self._refresh_relink_banner(item)

    def _scan_missing_file_relocations(self) -> None:
        """Async bounded read-only SHA-256 lookup for confirmed-missing nodes (never offline SMB)."""
        if self._shutting_down:
            return
        lib_root = self.store.library_root
        if not lib_root:
            return
        targets: list[tuple[str, dict[str, Any]]] = []
        for it in self._nodes_by_id.values():
            if not isinstance(it, _FileNodeItem) or not it.is_missing():
                continue
            rec = self.store.get_file_record(it.ref_id) if it.ref_id else None
            if rec is None:
                it.set_relocated_path("")
                continue
            targets.append((it.node_id, dict(rec)))

        self._reloc_gen += 1
        self._reloc_cancel_event.set()
        cancel_ev = threading.Event()
        self._reloc_cancel_event = cancel_ev
        r_gen = self._reloc_gen
        if not targets:
            self._reloc_scanning = False
            if self._editing_file_node_id and self.file_panel.isVisible():
                f_it = self._nodes_by_id.get(self._editing_file_node_id)
                if isinstance(f_it, _FileNodeItem):
                    self._refresh_relink_banner(f_it)
            return

        self._reloc_scanning = True
        self._reloc_pending = False
        if self._editing_file_node_id and self.file_panel.isVisible():
            f_it = self._nodes_by_id.get(self._editing_file_node_id)
            if isinstance(f_it, _FileNodeItem):
                self._refresh_relink_banner(f_it)

        deadline = time.monotonic() + float(self._reloc_timeout_s)
        bridge = self._health_bridge

        def _work() -> None:
            aborted = False
            for nid, rec in targets:
                if cancel_ev.is_set() or time.monotonic() >= deadline:
                    aborted = True
                    break
                found = find_relocated_file_for_record(
                    rec,
                    lib_root,
                    cancel_event=cancel_ev,
                    deadline=deadline,
                )
                if cancel_ev.is_set():
                    aborted = True
                    break
                try:
                    bridge.reloc_done.emit(r_gen, nid, str(found) if found is not None else "")
                except RuntimeError:
                    return
            try:
                bridge.reloc_scan_finished.emit(r_gen, aborted)
            except RuntimeError:
                pass

        self._reloc_pool.start(_FnRunnable(_work))

    def _on_reloc_done(self, r_gen: int, node_id: str, relocated_path: str) -> None:
        if self._shutting_down or r_gen != self._reloc_gen:
            return
        it = self._nodes_by_id.get(node_id)
        if not isinstance(it, _FileNodeItem) or not it.is_missing():
            return
        it.set_relocated_path(relocated_path)
        if self._editing_file_node_id == node_id and self.file_panel.isVisible():
            self._refresh_relink_banner(it)

    def _on_reloc_scan_finished(self, r_gen: int, _aborted: bool) -> None:
        if self._shutting_down or r_gen != self._reloc_gen:
            return
        self._reloc_scanning = False
        if self._reloc_pending and not self._probe_timers:
            self._reloc_pending = False
            self._scan_missing_file_relocations()
            return
        if self._editing_file_node_id and self.file_panel.isVisible():
            f_it = self._nodes_by_id.get(self._editing_file_node_id)
            if isinstance(f_it, _FileNodeItem):
                self._refresh_relink_banner(f_it)

    def wait_for_async_checks(self, timeout_ms: int = 3000) -> bool:
        """Pump Qt events until pending health probes & relocation scan finish (for deterministic tests)."""
        app = QApplication.instance()
        deadline = time.monotonic() + max(0.05, timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            if app is not None:
                app.processEvents()
            if not self._probe_timers and not self._reloc_scanning and not self._reloc_pending:
                return True
            time.sleep(0.01)
        return not self._probe_timers and not self._reloc_scanning and not self._reloc_pending

    def _refresh_relink_banner(self, item: _FileNodeItem) -> None:
        st = item.health_state()
        if st in ("ok", "checking"):
            self.relink_banner.setVisible(False)
            return
        _eff, c = _current_palette_colors()
        self.relink_confirm_btn.setVisible(False)
        self.relink_locate_btn.setVisible(False)
        self.relink_retry_btn.setVisible(False)
        self.relink_rescan_btn.setVisible(False)
        self.relink_cancel_scan_btn.setVisible(False)

        if st == "offline":
            why = item.health_reason() or "Drive may be disconnected or sleeping"
            self.relink_banner.setStyleSheet(
                f"QFrame#relinkBanner {{ background: {c['chip_bg']}; "
                f"border: 1px solid {c['wf_minimap_node_unlabeled']}; border-radius: 6px; }}"
                f"QFrame#relinkBanner QLabel {{ color: {c['text']}; background: transparent; border: none; }}"
            )
            self.relink_msg_lbl.setText(
                f"⊘ Offline / unreachable network path — drive may be disconnected.\n{item.title()}"
            )
            self.relink_msg_lbl.setToolTip(f"{why}\n{item.file_path()}")
            self.relink_retry_btn.setVisible(True)
            self.relink_banner.setVisible(True)
            return

        reloc = item.relocated_path()
        if reloc:
            old_p = item.file_path()
            is_same_dir = Path(reloc).parent == Path(old_p).parent
            kind_lbl = "Renamed" if is_same_dir else "Moved"
            short_loc = f"{Path(reloc).parent.name}\\{Path(reloc).name}"
            self.relink_banner.setStyleSheet(
                f"QFrame#relinkBanner {{ background: {c['wf_banner_found_bg']}; "
                f"border: 1px solid {c['wf_banner_found_border']}; border-radius: 6px; }}"
                f"QFrame#relinkBanner QLabel {{ color: {c['wf_banner_found_fg']}; background: transparent; border: none; }}"
            )
            self.relink_msg_lbl.setText(
                f"⇄ {kind_lbl} match found (SHA-256):\n{short_loc}"
            )
            self.relink_msg_lbl.setToolTip(f"Exact match at:\n{reloc}")
            self.relink_confirm_btn.setVisible(True)
            self.relink_locate_btn.setVisible(True)
        elif self._reloc_scanning:
            self.relink_banner.setStyleSheet(
                f"QFrame#relinkBanner {{ background: {c['wf_banner_found_bg']}; "
                f"border: 1px solid {c['wf_banner_found_border']}; border-radius: 6px; }}"
                f"QFrame#relinkBanner QLabel {{ color: {c['wf_banner_found_fg']}; background: transparent; border: none; }}"
            )
            self.relink_msg_lbl.setText(
                f"Scanning for moved/renamed match…\n{item.title()}"
            )
            self.relink_msg_lbl.setToolTip(f"Read-only SHA-256 scan running for:\n{item.file_path()}")
            self.relink_cancel_scan_btn.setVisible(True)
            self.relink_locate_btn.setVisible(True)
        else:
            self.relink_banner.setStyleSheet(
                f"QFrame#relinkBanner {{ background: {c['wf_banner_missing_bg']}; "
                f"border: 1px solid {c['wf_banner_missing_border']}; border-radius: 6px; }}"
                f"QFrame#relinkBanner QLabel {{ color: {c['wf_banner_missing_fg']}; background: transparent; border: none; }}"
            )
            self.relink_msg_lbl.setText(
                f"! Missing file on disk:\n{item.title()}\nLocate it to relink without losing labels."
            )
            self.relink_msg_lbl.setToolTip(item.file_path())
            self.relink_locate_btn.setVisible(True)
            self.relink_rescan_btn.setVisible(True)
        self.relink_banner.setVisible(True)

    def _load_file_panel(self, item: _FileNodeItem) -> None:
        self._editing_file_node_id = item.node_id
        self._refresh_relink_banner(item)
        if self.file_inspector is not None:
            p_str = item.file_path()
            st = item.health_state()
            if st == "ok" and p_str:
                self.file_inspector.setEnabled(True)
                self.file_inspector.show_selection([Path(p_str)])
            elif st == "checking" and p_str:
                self.file_inspector.setEnabled(False)
                self.file_inspector.file_title.setText(item.title())
                self.file_inspector.meta_label.setText(f"Checking… · {p_str}")
                if item.node_id not in self._probe_timers:
                    self._probe_file_node(item)
            elif st == "offline":
                self.file_inspector.setEnabled(False)
                self.file_inspector.file_title.setText(item.title())
                self.file_inspector.meta_label.setText(f"Offline · {p_str}")
            else:
                self.file_inspector.setEnabled(False)
                self.file_inspector.file_title.setText(item.title())
                self.file_inspector.meta_label.setText(f"Missing · {p_str}")
        self.details_stack.setCurrentWidget(self.file_panel)
        self.details_panel.setVisible(True)
        self.details_panel.raise_()

    def _on_file_inspector_saved(self, file_path: str, _status: str, _ts: str) -> None:
        self.sync_all_nodes()
        rec = self.store.get_file_by_path(file_path) if file_path else None
        if rec is not None:
            self.file_data_changed.emit(str(rec["id"]))

    def _perform_relink(self, item: _FileNodeItem, target: Path) -> bool:
        if not item.ref_id or not target.is_file():
            return False
        rec = self.store.get_file_record(item.ref_id)
        if rec is None:
            return False
        old_path = item.file_path()
        if not ask_confirm(
            self,
            "Confirm Relink File",
            f"Update this tracked file record to the new location?\n\n"
            f"Old path:\n{old_path}\n\n"
            f"New path:\n{target}\n\n"
            f"Your real files will NOT be moved, renamed, or modified.",
            confirm_text="Relink",
        ):
            return False
        updated = self.store.relink_file_path(item.ref_id, target)
        item.update_from_record(updated, fallback_title=target.name)
        item.set_health_state("ok")
        item.set_relocated_path("")
        self.sync_all_nodes()
        self._load_file_panel(item)
        self.file_data_changed.emit(item.ref_id)
        self._emit_status_hint(extra=f"Relinked to {target.name}")
        return True

    def _confirm_relink_detected(self) -> None:
        item = self._nodes_by_id.get(self._editing_file_node_id)
        if not isinstance(item, _FileNodeItem) or not item.relocated_path():
            return
        self._perform_relink(item, Path(item.relocated_path()))

    def _locate_missing_file_dialog(self) -> None:
        item = self._nodes_by_id.get(self._editing_file_node_id)
        if not isinstance(item, _FileNodeItem):
            return
        start = self._get_current_folder() if callable(self._get_current_folder) else (self.store.library_root or "")
        picked, _ = QFileDialog.getOpenFileName(self, f"Locate Missing File: {item.title()}", start)
        if picked:
            self._perform_relink(item, Path(picked))

    def _load_group_panel(self, grp: GroupFrameItem) -> None:
        self._editing_group_id = grp.group_id
        self._loading_group_panel = True
        try:
            _eff, c = _current_palette_colors()
            self.gp_title_edit.setText(grp.title())
            self.gp_color_btn.setStyleSheet(
                f"QPushButton {{ background-color: {grp.color()}; border: 1px solid {c['wf_swatch_border']}; border-radius: 4px; }}"
            )
            self.gp_members_list.clear()
            total = done = in_prog = issues = 0
            for mid in grp.member_ids():
                m = self._nodes_by_id.get(mid)
                if m is None:
                    continue
                if isinstance(m, _FileNodeItem):
                    total += 1
                    st = m.status()
                    if m.is_missing():
                        issues += 1
                    if st == "done":
                        done += 1
                    elif st == "in_progress":
                        in_prog += 1
                    ic = "file"
                    col = c["wf_status_relocated"] if (m.is_missing() and m.relocated_path()) else (c["wf_status_missing"] if m.is_missing() else c["wf_accent"])
                elif isinstance(m, StepNodeItem):
                    total += 1
                    st = m.status()
                    if st == "done":
                        done += 1
                    elif st == "in_progress":
                        in_prog += 1
                    ic = STEP_SPECS.get(m.step_kind, STEP_SPECS["custom"])[1]
                    col = m.color()
                else:
                    ic = "file-text"
                    col = c["wf_sticky_border"]
                    st = "unlabeled"
                li = QListWidgetItem(lucide_icon(ic, color=col, size=13), f"{m.title()}  ·  {status_tooltip(st)}")
                li.setData(Qt.ItemDataRole.UserRole, mid)
                self.gp_members_list.addItem(li)
            self.gp_progress_pill.set_counts(total=total, done=done, in_progress=in_prog, issues=issues)
        finally:
            self._loading_group_panel = False
        self.details_stack.setCurrentWidget(self.group_panel)
        self.details_panel.setVisible(True)
        self.details_panel.raise_()

    def _on_group_panel_title_changed(self, text: str) -> None:
        if self._loading_group_panel or not self._editing_group_id:
            return
        g = self._groups_by_id.get(self._editing_group_id)
        new_t = text.strip()
        if g is None or not new_t or new_t == g.title():
            return
        old_t = g.title()
        g.set_group_meta(title=new_t)
        self.store.update_workflow_group(g.group_id, title=new_t)
        self._push_undo({"kind": "group_meta", "group_id": g.group_id, "old": (old_t, g.color()), "new": (new_t, g.color())})

    def _pick_group_panel_color(self) -> None:
        if not self._editing_group_id:
            return
        g = self._groups_by_id.get(self._editing_group_id)
        if g is None:
            return
        col = pick_color(self, QColor(g.color()), "Group Colour")
        if col is None or not col.isValid():
            return
        old_c = g.color()
        g.set_group_meta(color=col.name())
        _eff, c = _current_palette_colors()
        self.gp_color_btn.setStyleSheet(
            f"QPushButton {{ background-color: {col.name()}; border: 1px solid {c['wf_swatch_border']}; border-radius: 4px; }}"
        )
        self.store.update_workflow_group(g.group_id, color=col.name())
        self._push_undo({"kind": "group_meta", "group_id": g.group_id, "old": (g.title(), old_c), "new": (g.title(), col.name())})
        self._schedule_minimap_refresh()

    def _on_group_member_clicked(self, item: QListWidgetItem) -> None:
        mid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if mid:
            self.jump_to_item("node", mid)

    def _select_active_group_members(self) -> None:
        g = self._groups_by_id.get(self._editing_group_id)
        if g is None:
            return
        self.scene.clearSelection()
        for mid in g.member_ids():
            m = self._nodes_by_id.get(mid)
            if m is not None:
                m.setSelected(True)

    def _on_scene_selection_changed(self) -> None:
        sel = self.scene.selectedItems()
        sel_edges = [it for it in sel if isinstance(it, _WorkflowEdgeItem)]
        sel_files = [it for it in sel if isinstance(it, _FileNodeItem)]
        sel_editable_nodes = [it for it in sel if isinstance(it, (StepNodeItem, StickyNodeItem))]
        sel_groups = [it for it in sel if isinstance(it, GroupFrameItem)]
        total_sel = len(sel_edges) + len(sel_files) + len(sel_editable_nodes) + len(sel_groups)

        if total_sel == 1 and sel_edges:
            self._flush_pending_node_meta()
            self._editing_node_id = ""
            self._editing_file_node_id = ""
            self._editing_group_id = ""
            self._load_edge_panel(sel_edges[0])
        elif total_sel == 1 and sel_editable_nodes:
            self._flush_pending_edge_meta()
            self._editing_edge_id = ""
            self._editing_file_node_id = ""
            self._editing_group_id = ""
            self._load_node_panel(sel_editable_nodes[0])
        elif total_sel == 1 and sel_files:
            self._flush_pending_edge_meta()
            self._flush_pending_node_meta()
            self._editing_edge_id = ""
            self._editing_node_id = ""
            self._editing_group_id = ""
            self._load_file_panel(sel_files[0])
        elif total_sel == 1 and sel_groups:
            self._flush_pending_edge_meta()
            self._flush_pending_node_meta()
            self._editing_edge_id = ""
            self._editing_node_id = ""
            self._editing_file_node_id = ""
            self._load_group_panel(sel_groups[0])
        else:
            self._flush_pending_edge_meta()
            self._flush_pending_node_meta()
            self._editing_edge_id = ""
            self._editing_node_id = ""
            self._editing_file_node_id = ""
            self._editing_group_id = ""
            self.details_panel.setVisible(False)
        self._reposition_overlays()

    def _on_node_edit_requested(self, node_id: str) -> None:
        item = self._nodes_by_id.get(node_id)
        if not isinstance(item, (StepNodeItem, StickyNodeItem)):
            return
        self.scene.clearSelection()
        item.setSelected(True)
        self._load_node_panel(item)
        if isinstance(item, StickyNodeItem):
            self.np_note_edit.setFocus()
        else:
            self.np_title_edit.setFocus()
            self.np_title_edit.selectAll()

    def _load_node_panel(self, item: StepNodeItem | StickyNodeItem) -> None:
        if self._editing_node_id and self._editing_node_id != item.node_id:
            self._flush_pending_node_meta()
        self._editing_node_id = item.node_id
        self._loading_node_panel = True
        try:
            is_sticky = isinstance(item, StickyNodeItem)
            self.np_hdr_lbl.setText("STICKY NOTE" if is_sticky else "STEP")
            ic_name = "file-text" if is_sticky else STEP_SPECS[item.step_kind][1]
            self.np_ico.setPixmap(lucide_pixmap(ic_name, color=item.color(), size=14))
            self.np_title_edit.setText(item.title())
            self.np_note_edit.load_note(item.note())
            _eff, c = _current_palette_colors()
            self.np_color_btn.setStyleSheet(
                f"QPushButton {{ background-color: {item.color()}; border: 1px solid {c['wf_swatch_border']}; border-radius: 4px; }}"
            )
            self.np_kind_combo.setVisible(not is_sticky)
            self.np_status_row.setVisible(not is_sticky)
            self.np_files_box.setVisible(not is_sticky)
            if not is_sticky:
                idx = self.np_kind_combo.findData(item.step_kind)
                if idx >= 0:
                    self.np_kind_combo.setCurrentIndex(idx)
                s_idx = self.np_status_combo.findData(item.status())
                if s_idx >= 0:
                    self.np_status_combo.setCurrentIndex(s_idx)
                self._refresh_attached_files_list(item)
            self.np_saved_lbl.setText("")
        finally:
            self._loading_node_panel = False
        self.details_stack.setCurrentWidget(self.node_panel)
        self.details_panel.setVisible(True)
        self.details_panel.raise_()

    def _on_node_panel_status_changed(self) -> None:
        if self._loading_node_panel or not self._editing_node_id:
            return
        item = self._nodes_by_id.get(self._editing_node_id)
        if not isinstance(item, StepNodeItem):
            return
        new_st = str(self.np_status_combo.currentData() or "unlabeled")
        if new_st == item.status():
            return
        old = self._snapshot_node_meta(item)
        meta = item.meta()
        meta["status"] = new_st
        item.set_meta(meta=meta)
        new = self._snapshot_node_meta(item)
        self.store.update_workflow_node_meta(item.node_id, meta=meta)
        self._push_undo({"kind": "node_meta", "node_id": item.node_id, "old": old, "new": new})
        self._refresh_progress_pill()
        self._schedule_minimap_refresh()

    def _refresh_attached_files_list(self, item: StepNodeItem) -> None:
        self.np_files_list.clear()
        for f in item.attached_files():
            name = str(f.get("name") or Path(str(f.get("path") or "")).name or "File")
            li = QListWidgetItem(lucide_icon("file", size=13), name)
            li.setData(Qt.ItemDataRole.UserRole, f)
            li.setToolTip(str(f.get("path") or name))
            self.np_files_list.addItem(li)

    def _snapshot_node_meta(self, item: StepNodeItem | StickyNodeItem) -> dict[str, Any]:
        return {
            "title": item.title(),
            "note": item.note(),
            "color": item.color(),
            "step_kind": item.step_kind,
            "meta": item.meta(),
        }

    def _on_node_panel_changed(self) -> None:
        if self._loading_node_panel or not self._editing_node_id:
            return
        item = self._nodes_by_id.get(self._editing_node_id)
        if not isinstance(item, (StepNodeItem, StickyNodeItem)):
            return
        old = self._pending_node_meta[item.node_id][0] if item.node_id in self._pending_node_meta else self._snapshot_node_meta(item)
        new_t = self.np_title_edit.text().strip() or ("STICKY NOTE" if isinstance(item, StickyNodeItem) else item.title())
        new_n = self.np_note_edit.toPlainText()
        item.set_meta(title=new_t, note=new_n)
        self._pending_node_meta[item.node_id] = (old, self._snapshot_node_meta(item))
        self.np_saved_lbl.setText("Saving…")
        self.set_save_state("saving")
        self._save_timer.start()

    def _on_node_panel_kind_changed(self) -> None:
        if self._loading_node_panel or not self._editing_node_id:
            return
        item = self._nodes_by_id.get(self._editing_node_id)
        if not isinstance(item, StepNodeItem):
            return
        new_sk = str(self.np_kind_combo.currentData() or "custom")
        old = self._snapshot_node_meta(item)
        _lbl, ic_name, def_col, _bd = STEP_SPECS.get(new_sk, STEP_SPECS["custom"])
        item.set_meta(step_kind=new_sk, color=def_col)
        self.np_ico.setPixmap(lucide_pixmap(ic_name, color=def_col, size=14))
        _eff, c = _current_palette_colors()
        self.np_color_btn.setStyleSheet(
            f"QPushButton {{ background-color: {def_col}; border: 1px solid {c['wf_swatch_border']}; border-radius: 4px; }}"
        )
        new = self._snapshot_node_meta(item)
        self.store.update_workflow_node_meta(item.node_id, step_kind=new_sk, color=def_col)
        self._push_undo({"kind": "node_meta", "node_id": item.node_id, "old": old, "new": new})

    def _pick_node_color(self) -> None:
        if not self._editing_node_id:
            return
        item = self._nodes_by_id.get(self._editing_node_id)
        if not isinstance(item, (StepNodeItem, StickyNodeItem)):
            return
        chosen = pick_color(self, QColor(item.color()), "Choose Colour")
        if chosen is None or not chosen.isValid():
            return
        hex_col = chosen.name()
        old = self._snapshot_node_meta(item)
        item.set_meta(color=hex_col)
        _eff, c = _current_palette_colors()
        self.np_color_btn.setStyleSheet(
            f"QPushButton {{ background-color: {hex_col}; border: 1px solid {c['wf_swatch_border']}; border-radius: 4px; }}"
        )
        new = self._snapshot_node_meta(item)
        self.store.update_workflow_node_meta(item.node_id, color=hex_col)
        self._push_undo({"kind": "node_meta", "node_id": item.node_id, "old": old, "new": new})

    def _flush_pending_node_meta(self) -> list[str]:
        if not self._pending_node_meta:
            return []
        items = list(self._pending_node_meta.items())
        self._pending_node_meta.clear()
        errors: list[str] = []
        for nid, (old, new) in items:
            if old == new:
                continue
            try:
                self.store.update_workflow_node_meta(
                    nid,
                    title=new["title"],
                    note=new["note"],
                    color=new["color"],
                    step_kind=new["step_kind"],
                    meta=new["meta"],
                )
                self._push_undo({"kind": "node_meta", "node_id": nid, "old": old, "new": new})
            except Exception as exc:
                _LOG.exception("Failed to save workflow node metadata for %s", nid)
                self._pending_node_meta[nid] = (old, new)
                errors.append(f"Node metadata save failed: {exc}")
        if self._editing_node_id:
            self.np_saved_lbl.setText("Save failed — Retry" if errors else "✓ Saved")
        return errors

    def attach_files_to_step(self, step_id: str, paths: list[Path]) -> int:
        item = self._nodes_by_id.get(step_id)
        if not isinstance(item, StepNodeItem) or not paths:
            return 0
        old = self._snapshot_node_meta(item)
        meta = item.meta()
        attached = list(item.attached_files())
        existing_keys = {os.path.normcase(os.path.normpath(str(f.get("path") or ""))) for f in attached}
        added = 0
        for p in paths:
            if not p.is_file():
                continue
            k = os.path.normcase(os.path.normpath(str(p)))
            if k in existing_keys:
                continue
            rec = self.store.get_or_register_file(p, compute_hash=False)
            attached.append({"file_id": str(rec["id"]), "name": str(rec.get("name") or p.name), "path": str(p)})
            existing_keys.add(k)
            added += 1
        if added == 0:
            return 0
        meta["attached_files"] = attached
        item.set_meta(meta=meta)
        new = self._snapshot_node_meta(item)
        self.store.update_workflow_node_meta(step_id, meta=meta)
        self._push_undo({"kind": "node_meta", "node_id": step_id, "old": old, "new": new})
        if self._editing_node_id == step_id:
            self._refresh_attached_files_list(item)
        self._emit_status_hint(extra=f"Attached {added} file(s) to '{item.title()}'")
        return added

    def _on_files_dropped_on_step(self, step_id: str, paths: list[Path]) -> None:
        self.attach_files_to_step(step_id, paths)

    def _attach_file_via_dialog(self) -> None:
        if not self._editing_node_id:
            return
        start = self._get_current_folder() if callable(self._get_current_folder) else ""
        files, _ = QFileDialog.getOpenFileNames(self, "Attach Files to Step (Paths Only)", start)
        if files:
            self.attach_files_to_step(self._editing_node_id, [Path(f) for f in files])

    def _show_attached_file_menu(self, pos: QPoint) -> None:
        if not self._editing_node_id:
            return
        item = self._nodes_by_id.get(self._editing_node_id)
        li = self.np_files_list.itemAt(pos)
        if not isinstance(item, StepNodeItem) or li is None:
            return
        fdict = li.data(Qt.ItemDataRole.UserRole) or {}
        menu = QMenu(self)
        a_det = menu.addAction(lucide_icon("x", size=13), "Detach from Step")
        if menu.exec(self.np_files_list.mapToGlobal(pos)) is a_det:
            old = self._snapshot_node_meta(item)
            meta = item.meta()
            meta["attached_files"] = [
                f for f in item.attached_files() if str(f.get("path")) != str(fdict.get("path"))
            ]
            item.set_meta(meta=meta)
            new = self._snapshot_node_meta(item)
            self.store.update_workflow_node_meta(item.node_id, meta=meta)
            self._push_undo({"kind": "node_meta", "node_id": item.node_id, "old": old, "new": new})
            self._refresh_attached_files_list(item)

    def _populate_add_menu(
        self,
        menu: QMenu,
        scene_pos: QPointF,
        *,
        connect_from: tuple[str, str] | None = None,
    ) -> None:
        def _spawn(sk: str, branch_label: str = "") -> None:
            if sk == "custom":
                name, ok = ask_text(self, "New Custom Step", "Step name", icon_name="tag", confirm_text="Add")
                if not ok or not name.strip():
                    return
                node = self.add_step_node("custom", scene_pos=scene_pos, title=name.strip())
            else:
                node = self.add_step_node(sk, scene_pos=scene_pos)
            if node is not None and connect_from is not None:
                fn_id, fp = connect_from
                self._on_connection_dropped(fn_id, fp, node.node_id, "in" if fp == "out" else "out", "")
                if branch_label:
                    for e in self._edges_by_node.get(node.node_id, []):
                        if (fp == "out" and e.source_node_id == fn_id) or (fp == "in" and e.target_node_id == fn_id):
                            self.store.update_workflow_edge_meta(e.edge_id, label=branch_label)
                            e.set_meta(branch_label, e.note)
                            self._layout_edge_labels()
                            break

        # Quick Approval branch shortcuts when dragging a wire out of an Approval node!
        _eff, c = _current_palette_colors()
        if connect_from is not None:
            src_item = self._nodes_by_id.get(connect_from[0])
            if isinstance(src_item, StepNodeItem) and src_item.step_kind == "approval" and connect_from[1] == "out":
                a_ok = menu.addAction(lucide_icon("circle-check", size=14, color=c["wf_status_done"]), "Approved → Sheet")
                a_ok.triggered.connect(lambda: _spawn("sheet", "approved"))
                a_chg = menu.addAction(lucide_icon("rotate-ccw", size=14, color=c["wf_wire_rework"]), "Changes needed → Design")
                a_chg.triggered.connect(lambda: _spawn("design", "changes needed"))
                menu.addSeparator()

        for sk in STEP_ORDER:
            lbl, ic_name, col_hex, _bd = STEP_SPECS[sk]
            text = "Custom Step…" if sk == "custom" else lbl
            act = menu.addAction(lucide_icon(ic_name, size=14, color=col_hex), text)
            act.triggered.connect(lambda _c=False, k=sk: _spawn(k))

        if connect_from is None:
            menu.addSeparator()
            a_st = menu.addAction(lucide_icon("file-text", size=14, color=c["wf_sticky_border"]), "Sticky Note")
            a_st.triggered.connect(lambda: self.add_sticky_note(scene_pos=scene_pos))

    def _show_top_add_menu(self) -> None:
        menu = QMenu(self)
        center = self.view.mapToScene(self.view.viewport().rect().center())
        self._populate_add_menu(menu, center)
        menu.exec(self.add_btn.mapToGlobal(QPoint(0, self.add_btn.height())))

    def _sc(self, action_id: str) -> str:
        ov = self._get_shortcut_overrides() if callable(self._get_shortcut_overrides) else {}
        return effective_shortcut(action_id, ov)

    def _sc_hint(self, action_id: str) -> str:
        s = self._sc(action_id)
        return f" ({s})" if s else ""

    def apply_shortcuts(self) -> None:
        """Refresh tooltips with current editable workflow shortcuts."""
        self.select_btn.setToolTip(f"Select & move nodes / connections{self._sc_hint('wf_tool_select')}")
        self.pan_btn.setToolTip(f"Pan tool{self._sc_hint('wf_tool_pan')} / Space / Middle-drag")
        self.arrange_btn.setToolTip(f"Align, space evenly, or group selected items{self._sc_hint('wf_group_sel')}")
        self.auto_arrange_btn.setToolTip(
            f"Auto-Arrange left to right (keeps groups & rework clear){self._sc_hint('wf_auto_arrange')}"
        )
        self.search_btn.setToolTip(
            f"Search files, steps, labels, and notes{self._sc_hint('wf_search')}"
        )
        self.fit_pill_btn.setToolTip(f"Fit to View{self._sc_hint('wf_fit_view')}")
        self.minimap_toggle_btn.setToolTip(f"Show / hide minimap{self._sc_hint('wf_toggle_minimap')}")
        self.minimap.hide_btn.setToolTip(f"Hide minimap{self._sc_hint('wf_toggle_minimap')}")

    def is_minimap_visible(self) -> bool:
        return bool(self._minimap_visible)

    def set_minimap_visible(self, visible: bool) -> None:
        self._minimap_visible = bool(visible)
        self.minimap.setVisible(self._minimap_visible)
        self.minimap_toggle_btn.setChecked(self._minimap_visible)
        eff, c = _current_palette_colors()
        accent = c["wf_accent"]
        self.minimap_toggle_btn.setIcon(
            lucide_icon(
                "minimize-2" if self._minimap_visible else "maximize-2",
                color=accent if self._minimap_visible else c["text"],
                size=13,
            )
        )
        if self._minimap_visible:
            self._reposition_overlays()
            self._refresh_minimap()
        self.minimap_toggled.emit(self._minimap_visible)

    def toggle_minimap(self) -> None:
        self.set_minimap_visible(not self._minimap_visible)

    def _schedule_minimap_refresh(self) -> None:
        if self._minimap_visible and not self._minimap_timer.isActive():
            self._minimap_timer.start()

    def _refresh_minimap(self) -> None:
        if not self._minimap_visible:
            return
        eff, c = _current_palette_colors()
        node_rects: list[tuple[QRectF, QColor]] = []
        union = QRectF()
        for it in self._nodes_by_id.values():
            p = it.pos()
            w, h = it.card_size() if hasattr(it, "card_size") else (NODE_W, NODE_H)
            r = QRectF(p.x(), p.y(), w, h)
            union = r if union.isEmpty() else union.united(r)
            if isinstance(it, StepNodeItem):
                col = QColor(it.color())
            elif isinstance(it, StickyNodeItem):
                col = QColor(c["wf_sticky_border"])
            else:
                col = QColor(_status_accent_hex(it.status(), it.is_missing(), c))
                if col.name().lower() == c["wf_status_unlabeled"].lower():
                    col = QColor(c["wf_minimap_node_unlabeled"])
            if it.isSelected():
                col = QColor(c["wf_accent"])
            node_rects.append((r, col))

        group_rects: list[tuple[QRectF, QColor]] = []
        for g in self._groups_by_id.values():
            gw, gh = g.size()
            gr = QRectF(g.pos().x(), g.pos().y(), gw, gh)
            union = gr if union.isEmpty() else union.united(gr)
            group_rects.append((gr, QColor(g.color())))

        edges: list[tuple[QPointF, QPointF, bool]] = []
        for e in self._edges_by_id.values():
            edges.append((e._p1, e._p2, bool(e.is_rework)))

        view_rect = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        if union.isEmpty():
            bounds = view_rect.adjusted(-120, -90, 120, 90)
        else:
            bounds = union.united(view_rect).adjusted(-100, -100, 100, 100)
        self.minimap.set_snapshot(
            theme_eff=eff,
            bounds=bounds,
            view_rect=view_rect,
            node_rects=node_rects,
            group_rects=group_rects,
            edges=edges,
            colors=c,
        )

    def _jump_to_scene_point(self, scene_pt: QPointF) -> None:
        self.view._suppress_emit = True
        try:
            self.view.centerOn(scene_pt)
        finally:
            self.view._suppress_emit = False
        self._on_viewport_changed()
        self._refresh_minimap()

    def _set_search_outside_filter(self, active: bool) -> None:
        app = QApplication.instance()
        if app is None:
            return
        if active and not self._search_outside_installed:
            app.installEventFilter(self)
            self._search_outside_installed = True
        elif not active and self._search_outside_installed:
            app.removeEventFilter(self)
            self._search_outside_installed = False

    def _on_search_bar_closed(self) -> None:
        self._set_search_outside_filter(False)
        self.search_btn.setChecked(False)
        _eff, c = _current_palette_colors()
        self.search_btn.setIcon(lucide_icon("search", color=c["text"], size=14))
        self.view.setFocus()

    def toggle_search(self) -> None:
        if self.search_bar.isVisible():
            self.search_bar.close_bar()
        else:
            self.open_search()

    def open_search(self) -> None:
        self._reposition_overlays()
        self.search_bar.open_bar()
        self.search_btn.setChecked(True)
        _eff, c = _current_palette_colors()
        self.search_btn.setIcon(lucide_icon("search", color=c["wf_accent"], size=14))
        self._set_search_outside_filter(True)

    def search_items(self, query: str) -> list[dict[str, str]]:
        """Search files, steps (with attached files), sticky notes, edge labels/notes, and groups."""
        tokens = [t.lower() for t in (query or "").split() if t.strip()]
        results: list[dict[str, str]] = []
        _eff, c = _current_palette_colors()

        def _matches(text: str) -> bool:
            if not tokens:
                return True
            low = text.lower()
            return all(tok in low for tok in tokens)

        for nid, it in self._nodes_by_id.items():
            if isinstance(it, _FileNodeItem):
                hay = f"file {it.title()} {it.file_path()} {it.status()}"
                if _matches(hay):
                    results.append(
                        {
                            "kind": "node",
                            "id": nid,
                            "kind_label": "File",
                            "icon": "file",
                            "color": c["wf_accent"],
                            "title": it.title(),
                            "detail": "Missing" if it.is_missing() else status_tooltip(it.status()),
                        }
                    )
            elif isinstance(it, StepNodeItem):
                att_names = " ".join(str(f.get("name") or "") for f in it.attached_files())
                hay = f"step {it.step_kind} {it.title()} {it.note()} {att_names}"
                if _matches(hay):
                    snippet = it.note().strip().replace("\n", " ")[:48]
                    results.append(
                        {
                            "kind": "node",
                            "id": nid,
                            "kind_label": "Step",
                            "icon": STEP_SPECS.get(it.step_kind, STEP_SPECS["custom"])[1],
                            "color": it.color(),
                            "title": it.title(),
                            "detail": snippet or it.step_kind.title(),
                        }
                    )
            elif isinstance(it, StickyNodeItem):
                hay = f"sticky note {it.title()} {it.note()}"
                if _matches(hay):
                    snippet = it.note().strip().replace("\n", " ")[:54]
                    results.append(
                        {
                            "kind": "node",
                            "id": nid,
                            "kind_label": "Note",
                            "icon": "file-text",
                            "color": c["wf_sticky_border"],
                            "title": it.title() or "Sticky Note",
                            "detail": snippet or "(empty note)",
                        }
                    )

        for eid, e in self._edges_by_id.items():
            src_t = e._source_node.title()
            tgt_t = e._target_node.title()
            hay = f"edge connection arrow label note {e.label} {e.note} {src_t} {tgt_t}"
            if _matches(hay):
                snippet = e.label.strip() or e.note.strip().replace("\n", " ")[:44] or f"{src_t} → {tgt_t}"
                results.append(
                    {
                        "kind": "edge",
                        "id": eid,
                        "kind_label": "Connection",
                        "icon": "arrow-right",
                        "color": c["wf_wire_rework"] if e.is_rework else c["muted"],
                        "title": f"{src_t} → {tgt_t}",
                        "detail": snippet if snippet != f"{src_t} → {tgt_t}" else "",
                    }
                )

        for gid, g in self._groups_by_id.items():
            hay = f"group {g.title()}"
            if _matches(hay):
                results.append(
                    {
                        "kind": "group",
                        "id": gid,
                        "kind_label": "Group",
                        "icon": "layers",
                        "color": g.color(),
                        "title": g.title(),
                        "detail": f"{len(g.member_ids())} item(s)",
                    }
                )
        return results

    def _on_search_result_activated(self, kind: str, item_id: str) -> None:
        if self.jump_to_item(kind, item_id):
            self.view.setFocus()

    def jump_to_item(self, kind: str, item_id: str) -> bool:
        """Select and smoothly center the canvas on a node, edge, or group."""
        target_pt: QPointF | None = None
        self.scene.clearSelection()
        if kind == "node":
            it = self._nodes_by_id.get(item_id)
            if it is None:
                self._emit_status_hint(extra="Referenced item is no longer on this canvas")
                return False
            it.setSelected(True)
            w, h = it.card_size() if hasattr(it, "card_size") else (NODE_W, NODE_H)
            target_pt = it.pos() + QPointF(w / 2.0, h / 2.0)
        elif kind == "edge":
            e = self._edges_by_id.get(item_id)
            if e is None:
                self._emit_status_hint(extra="Referenced connection is no longer on this canvas")
                return False
            e.setSelected(True)
            target_pt = e._pill_rect.center() if not e._pill_rect.isEmpty() else e.midpoint_scene_pos()
        elif kind == "group":
            g = self._groups_by_id.get(item_id)
            if g is None:
                self._emit_status_hint(extra="Referenced group is no longer on this canvas")
                return False
            g.setSelected(True)
            gw, gh = g.size()
            target_pt = g.pos() + QPointF(gw / 2.0, gh / 2.0)
        if target_pt is None:
            self._emit_status_hint(extra="Referenced item is no longer on this canvas")
            return False
        if self.view.zoom_level() < 0.7:
            self.view.set_zoom(0.9, anchor_center=True)
        self._jump_to_scene_point(target_pt)
        self._reposition_overlays()
        self._emit_status_hint(extra="Jumped to match")
        return True

    def auto_arrange(self) -> bool:
        """Arrange workflow cleanly left-to-right keeping rework arrows & groups clear (with undo)."""
        if not self._nodes_by_id:
            return False
        old_nodes = {nid: (float(n.pos().x()), float(n.pos().y())) for nid, n in self._nodes_by_id.items()}
        old_groups = {
            gid: (float(g.pos().x()), float(g.pos().y()), float(g.size()[0]), float(g.size()[1]))
            for gid, g in self._groups_by_id.items()
        }
        new_nodes, new_groups = compute_left_to_right_layout(
            self._nodes_by_id,
            list(self._edges_by_id.values()),
            self._groups_by_id,
        )
        self._apply_layout_snapshot(new_nodes, new_groups)
        self._push_undo(
            {
                "kind": "auto_arrange",
                "old_nodes": old_nodes,
                "new_nodes": new_nodes,
                "old_groups": old_groups,
                "new_groups": new_groups,
            }
        )
        self.fit_to_view()
        self._schedule_minimap_refresh()
        self._emit_status_hint(extra=f"Auto-arranged {len(new_nodes)} item(s) (Ctrl+Z to undo)")
        return True

    def _apply_layout_snapshot(
        self,
        node_pos: dict[str, tuple[float, float]],
        group_bounds: dict[str, tuple[float, float, float, float]],
    ) -> None:
        self._moving_group_members = True
        self._batching_layout = True
        try:
            batch: dict[str, tuple[float, float]] = {}
            for nid, (nx, ny) in node_pos.items():
                it = self._nodes_by_id.get(nid)
                if it is not None:
                    it.setPos(nx, ny)
                    batch[nid] = (nx, ny)
            if batch:
                self.store.update_workflow_node_positions(batch)
            for gid, (gx, gy, gw, gh) in group_bounds.items():
                g = self._groups_by_id.get(gid)
                if g is not None:
                    g.set_group_meta(width=gw, height=gh)
                    g.set_pos_silent(QPointF(gx, gy))
                    self.store.update_workflow_group(gid, x=gx, y=gy, width=gw, height=gh)
        finally:
            self._moving_group_members = False
            self._batching_layout = False
        for edge in self._edges_by_id.values():
            edge.update_geometry()
        self._pending_positions.clear()
        self._pending_group_positions.clear()
        self._relayout_rework_edges()
        self._layout_edge_labels()
        self._schedule_minimap_refresh()

    def _show_canvas_context_menu(self, scene_pos: QPointF, global_pos: QPoint) -> None:
        menu = QMenu(self)
        add_sub = menu.addMenu(lucide_icon("plus", size=14), "Add Step / Note")
        self._populate_add_menu(add_sub, scene_pos)
        menu.addSeparator()
        a_search = menu.addAction(lucide_icon("search", size=14), f"Search Canvas…{self._sc_hint('wf_search')}")
        a_arr = menu.addAction(lucide_icon("arrow-right", size=14), f"Auto-Arrange Left → Right{self._sc_hint('wf_auto_arrange')}")
        a_arr.setEnabled(bool(self._nodes_by_id))
        a_fit = menu.addAction(lucide_icon("maximize-2", size=14), f"Fit to View{self._sc_hint('wf_fit_view')}")
        mm_lbl = "Hide Minimap" if self._minimap_visible else "Show Minimap"
        a_mm = menu.addAction(lucide_icon("minimize-2" if self._minimap_visible else "maximize-2", size=14), f"{mm_lbl}{self._sc_hint('wf_toggle_minimap')}")
        menu.addSeparator()
        a_paste = menu.addAction(lucide_icon("clipboard-paste", size=14), f"Paste{self._sc_hint('wf_paste')}")
        a_sel = menu.addAction(f"Select All{self._sc_hint('wf_select_all')}")
        a_sel.setEnabled(bool(self._nodes_by_id or self._groups_by_id))
        a_undo = menu.addAction(lucide_icon("undo-2", size=14), f"Undo{self._sc_hint('wf_undo')}")
        a_undo.setEnabled(bool(self._undo_stack))
        a_redo = menu.addAction(lucide_icon("redo-2", size=14), f"Redo{self._sc_hint('wf_redo')}")
        a_redo.setEnabled(bool(self._redo_stack))
        a_sc = None
        if callable(self._on_open_shortcuts):
            menu.addSeparator()
            a_sc = menu.addAction(lucide_icon("keyboard", size=14), "Keyboard Shortcuts…")
        chosen = menu.exec(global_pos)
        if chosen is a_search:
            self.open_search()
        elif chosen is a_arr:
            self.auto_arrange()
        elif chosen is a_fit:
            self.fit_to_view()
        elif chosen is a_mm:
            self.toggle_minimap()
        elif chosen is a_paste:
            self.paste_from_clipboard()
        elif chosen is a_sel:
            self.select_all()
        elif chosen is a_undo:
            self.undo()
        elif chosen is a_redo:
            self.redo()
        elif a_sc is not None and chosen is a_sc:
            self._on_open_shortcuts()

    def _on_connection_dropped_on_empty(
        self, fixed_node_id: str, fixed_port: str, scene_pos: QPointF, global_pos: QPoint
    ) -> None:
        menu = QMenu(self)
        self._populate_add_menu(menu, scene_pos, connect_from=(fixed_node_id, fixed_port))
        menu.exec(global_pos)

    def add_step_node(
        self,
        step_kind: str,
        *,
        scene_pos: QPointF | None = None,
        title: str | None = None,
        color: str | None = None,
        note: str = "",
    ) -> StepNodeItem | None:
        if not self._workflow_id:
            return None
        sk = step_kind.lower() if step_kind.lower() in STEP_SPECS else "custom"
        spec_lbl, _ic, spec_col, _bd = STEP_SPECS[sk]
        if scene_pos is None:
            scene_pos = self.view.mapToScene(self.view.viewport().rect().center())
        nd = self.store.add_workflow_node(
            self._workflow_id,
            node_kind="step",
            step_kind=sk,
            title=(title or spec_lbl).strip(),
            color=(color or spec_col),
            note=note,
            x=float(scene_pos.x()) - STEP_W / 2.0,
            y=float(scene_pos.y()) - STEP_H / 2.0,
            width=STEP_W,
            height=STEP_H,
        )
        eff, c = _current_palette_colors()
        item = StepNodeItem(nd, theme_eff=eff, colors=c)
        self._register_node_item(item)
        self.scene.clearSelection()
        item.setSelected(True)
        self._set_tool("select")
        self._sync_empty_visibility()
        self._refresh_progress_pill()
        self._schedule_minimap_refresh()
        self._push_undo({"kind": "add_node", "node_id": item.node_id})
        self._emit_status_hint(extra=f"Added step: {item.title()}")
        return item

    def add_sticky_note(
        self,
        *,
        scene_pos: QPointF | None = None,
        title: str = "STICKY NOTE",
        note: str = "",
        color: str = "#CCA700",
    ) -> StickyNodeItem | None:
        if not self._workflow_id:
            return None
        if scene_pos is None:
            scene_pos = self.view.mapToScene(self.view.viewport().rect().center())
        nd = self.store.add_workflow_node(
            self._workflow_id,
            node_kind="sticky",
            title=title,
            note=note,
            color=color,
            x=float(scene_pos.x()) - STICKY_W / 2.0,
            y=float(scene_pos.y()) - STICKY_H / 2.0,
            width=STICKY_W,
            height=STICKY_H,
        )
        eff, c = _current_palette_colors()
        item = StickyNodeItem(nd, theme_eff=eff, colors=c)
        self._register_node_item(item)
        self.scene.clearSelection()
        item.setSelected(True)
        self._set_tool("select")
        self._sync_empty_visibility()
        self._refresh_progress_pill()
        self._schedule_minimap_refresh()
        self._push_undo({"kind": "add_node", "node_id": item.node_id})
        self._emit_status_hint(extra="Added sticky note")
        return item

    def _load_edge_panel(self, edge: _WorkflowEdgeItem) -> None:
        if self._editing_edge_id and self._editing_edge_id != edge.edge_id:
            self._flush_pending_edge_meta()
        self._editing_edge_id = edge.edge_id
        self._loading_edge_panel = True
        try:
            src_name = edge._source_node.title()
            tgt_name = edge._target_node.title()
            self.ep_route_lbl.setText(f"{src_name}  →  {tgt_name}")
            self.ep_label_edit.setText(edge.label)
            self.ep_note_edit.load_note(edge.note)
            self._rebuild_panel_chips()
            self.ep_saved_lbl.setText("")
        finally:
            self._loading_edge_panel = False
        self.details_stack.setCurrentWidget(self.edge_panel)
        self.details_panel.setVisible(True)
        self.details_panel.raise_()
        if self.label_popup.isVisible():
            self.label_popup.raise_()

    def _rebuild_panel_chips(self) -> None:
        while self.ep_chips_flow.count():
            ch = self.ep_chips_flow.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        _eff, c = _current_palette_colors()
        qss = (
            f"QPushButton {{ background: {c['chip_bg']}; color: {c['chip_fg']}; "
            f"border: 1px solid {c['chip_border']}; border-radius: 10px; padding: 1px 7px; font-size: 7.2pt; }}"
            f"QPushButton:hover {{ background: {c['sel_bg']}; border-color: {c['primary']}; color: {c['text_strong']}; }}"
        )
        for text in self._edge_label_suggestions()[:8]:
            b = QPushButton(text)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(qss)
            b.setToolTip(f"Set label to '{text}'")
            b.clicked.connect(lambda _ck=False, t=text: self._apply_panel_chip(t))
            self.ep_chips_flow.addWidget(b)

    def _apply_panel_chip(self, text: str) -> None:
        self.ep_label_edit.setText(text)
        self._flush_pending_edge_meta()

    def _on_panel_meta_changed(self) -> None:
        if self._loading_edge_panel or not self._editing_edge_id:
            return
        edge = self._edges_by_id.get(self._editing_edge_id)
        if edge is None:
            return
        new_l = " ".join(self.ep_label_edit.text().splitlines()).strip()
        new_n = self.ep_note_edit.toPlainText()
        prev = self._pending_edge_meta.get(edge.edge_id)
        old_l = prev[0] if prev is not None else edge.label
        old_n = prev[1] if prev is not None else edge.note
        self._pending_edge_meta[edge.edge_id] = (old_l, old_n, new_l, new_n)
        edge.set_meta(new_l, new_n)
        self._layout_edge_labels()
        self.ep_saved_lbl.setText("Saving…")
        self.set_save_state("saving")
        self._save_timer.start()

    def _flush_pending_edge_meta(self) -> list[str]:
        if not self._pending_edge_meta:
            return []
        items = list(self._pending_edge_meta.items())
        self._pending_edge_meta.clear()
        errors: list[str] = []
        for eid, (old_l, old_n, new_l, new_n) in items:
            if (old_l, old_n) == (new_l, new_n):
                continue
            try:
                self.store.update_workflow_edge_meta(eid, label=new_l, note=new_n)
                self._push_undo(
                    {
                        "kind": "edge_meta",
                        "edge_id": eid,
                        "old": (old_l, old_n),
                        "new": (new_l, new_n),
                    }
                )
            except Exception as exc:
                _LOG.exception("Failed to save workflow edge metadata for %s", eid)
                self._pending_edge_meta[eid] = (old_l, old_n, new_l, new_n)
                errors.append(f"Connection metadata save failed: {exc}")
        if self._editing_edge_id:
            self.ep_saved_lbl.setText("Save failed — Retry" if errors else "✓ Saved")
        return errors

    def open_inline_label_editor(self, edge_id: str) -> None:
        edge = self._edges_by_id.get(edge_id)
        if edge is None:
            return
        self._flush_pending_edge_meta()
        self.scene.clearSelection()
        edge.setSelected(True)
        mid = edge._pill_rect.center() if not edge._pill_rect.isEmpty() else edge.midpoint_scene_pos()
        vp = self.view.mapFromScene(mid)
        anchor = self.view.mapTo(self.canvas_host, vp)
        self.label_popup.open_for(
            edge_id,
            edge.label,
            self._edge_label_suggestions(),
            anchor,
            self.canvas_host.size(),
        )

    def _on_inline_label_saved(self, edge_id: str, new_label: str) -> None:
        edge = self._edges_by_id.get(edge_id)
        if edge is None:
            return
        old_l, old_n = edge.label, edge.note
        if new_label != old_l:
            self.store.update_workflow_edge_meta(edge_id, label=new_label)
            edge.set_meta(new_label, old_n)
            self._push_undo(
                {
                    "kind": "edge_meta",
                    "edge_id": edge_id,
                    "old": (old_l, old_n),
                    "new": (new_label, old_n),
                }
            )
            self._layout_edge_labels()
            if self._editing_edge_id == edge_id:
                self._loading_edge_panel = True
                try:
                    self.ep_label_edit.setText(new_label)
                    self._rebuild_panel_chips()
                    self.ep_saved_lbl.setText("✓ Saved")
                finally:
                    self._loading_edge_panel = False
            self._emit_status_hint(extra=f"Label saved: '{new_label}'" if new_label else "Label cleared")
        self.view.setFocus()

    def _unregister_edge_item(self, edge: _WorkflowEdgeItem) -> None:
        self._edges_by_id.pop(edge.edge_id, None)
        for nid in (edge.source_node_id, edge.target_node_id):
            lst = self._edges_by_node.get(nid)
            if lst and edge in lst:
                lst.remove(edge)
        if edge.scene() is self.scene:
            self.scene.removeItem(edge)

    def _on_node_geometry_changed(self, node_id: str) -> None:
        if self._batching_layout:
            return
        for edge in self._edges_by_node.get(node_id, []):
            try:
                edge.update_geometry()
            except RuntimeError:
                pass
        self._relayout_rework_edges()
        self._layout_edge_labels()
        self._schedule_minimap_refresh()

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
        """Load (or create) the default workflow for a workspace, keeping existing workflows first."""
        self.flush_save()
        wf = self.store.get_or_create_default_workflow(workspace_id, name=workspace_name)
        return self._load_workflow_record(wf, fallback_name=workspace_name)

    def open_workflow_by_id(self, workflow_id: str) -> dict[str, Any] | None:
        """Open a specific named workflow directly by ID (flushing any pending edits first)."""
        self.flush_save()
        wf = self.store.get_workflow(workflow_id)
        if wf is None:
            return None
        return self._load_workflow_record(wf)

    def _load_workflow_record(self, wf: dict[str, Any], *, fallback_name: str | None = None) -> dict[str, Any]:
        self._workspace_id = str(wf["workspace_id"])
        self._workflow_id = str(wf["id"])
        self._linked_job_id = str(wf.get("job_id") or "")
        self._undo_stack.clear()
        display_name = (str(wf.get("name") or "") or fallback_name or "Main Workflow").strip()
        self._workflow_name = display_name
        self.wf_title_lbl.setText(display_name)
        self.refresh_workflow_switcher()
        self._refresh_job_pill()

        eff, c = _current_palette_colors()
        self._batching_layout = True
        try:
            self._clear_scene_items()
            for nd in self.store.list_workflow_nodes(self._workflow_id):
                item = self._create_graphics_node(nd, eff, c)
                self._register_node_item(item)
            for gd in self.store.list_workflow_groups(self._workflow_id):
                self._register_group_item(GroupFrameItem(gd, theme_eff=eff, colors=c))
            for ed in self.store.list_workflow_edges(self._workflow_id):
                src = self._nodes_by_id.get(str(ed["source_node_id"]))
                tgt = self._nodes_by_id.get(str(ed["target_node_id"]))
                if src is not None and tgt is not None:
                    self._register_edge_item(_WorkflowEdgeItem(ed, src, tgt, theme_eff=eff, colors=c))
        finally:
            self._batching_layout = False

        self.view.set_viewport_state(wf.get("viewport") or {})
        self._save_timer.stop()
        self._viewport_dirty = False
        self._pending_positions.clear()
        self._pending_group_positions.clear()
        self._pending_edge_meta.clear()
        self.set_save_state("saved")
        self._pending_node_meta.clear()
        self._redo_stack.clear()
        self.details_panel.setVisible(False)
        self.label_popup.setVisible(False)
        self.search_bar.setVisible(False)
        self._cancel_async_checks()
        self._probe_all_file_nodes()
        self._relayout_rework_edges()
        self._layout_edge_labels()
        self.refresh_sources()
        self._refresh_progress_pill()
        self._reposition_overlays()
        self._schedule_minimap_refresh()
        self.view.setFocus()
        self._emit_status_hint()
        self.workflow_changed.emit(self._workflow_id)
        return wf

    def refresh_workflow_switcher(self) -> None:
        self._loading_wf_combo = True
        try:
            self.wf_combo.clear()
            if self._workspace_id:
                for wf in self.store.list_workflows(self._workspace_id):
                    self.wf_combo.addItem(str(wf["name"]), str(wf["id"]))
                idx = self.wf_combo.findData(self._workflow_id)
                if idx >= 0:
                    self.wf_combo.setCurrentIndex(idx)
        finally:
            self._loading_wf_combo = False

    def _on_wf_combo_changed(self, idx: int) -> None:
        if self._loading_wf_combo or idx < 0:
            return
        wf_id = str(self.wf_combo.itemData(idx) or "")
        if wf_id and wf_id != self._workflow_id:
            self.open_workflow_by_id(wf_id)

    def _refresh_job_pill(self) -> None:
        if not self._linked_job_id:
            self.job_pill_btn.setVisible(False)
            return
        job = self.store.get_group(self._linked_job_id)
        if job is None:
            self.job_pill_btn.setVisible(False)
            return
        self.job_pill_btn.setText(str(job["name"]))
        self.job_pill_btn.setToolTip(f"Open linked Job: {job['name']}")
        self.job_pill_btn.setVisible(True)

    def _on_job_pill_clicked(self) -> None:
        if self._linked_job_id:
            self.flush_save()
            self.open_job_requested.emit(self._linked_job_id)

    def can_undo_delete_workflow(self) -> bool:
        return bool(self._deleted_workflow_stack)

    def new_workflow_dialog(self) -> dict[str, Any] | None:
        if not self._workspace_id:
            return None
        name, ok = ask_text(
            self, "New Workflow", "Workflow name", text="Production Flow", icon_name="workflow", confirm_text="Create"
        )
        if not ok or not name.strip():
            return None
        wf = self.store.create_workflow(self._workspace_id, name.strip())
        self.open_workflow_by_id(wf["id"])
        self._emit_status_hint(extra=f"Created workflow '{wf['name']}'")
        return wf

    def rename_current_workflow_dialog(self) -> bool:
        if not self._workflow_id:
            return False
        name, ok = ask_text(
            self, "Rename Workflow", "Workflow name", text=self._workflow_name, icon_name="pencil", confirm_text="Save"
        )
        if not ok or not name.strip() or name.strip() == self._workflow_name:
            return False
        updated = self.store.rename_workflow(self._workflow_id, name.strip())
        if updated is None:
            return False
        self._workflow_name = str(updated["name"])
        self.wf_title_lbl.setText(self._workflow_name)
        self.refresh_workflow_switcher()
        self.workflow_changed.emit(self._workflow_id)
        self._emit_status_hint(extra=f"Renamed workflow to '{self._workflow_name}'")
        return True

    def duplicate_current_workflow(self) -> dict[str, Any] | None:
        if not self._workflow_id:
            return None
        self.flush_save()
        dup = self.store.duplicate_workflow(self._workflow_id)
        if dup is None:
            return None
        self.open_workflow_by_id(dup["id"])
        self._emit_status_hint(extra=f"Duplicated as '{dup['name']}'")
        return dup

    def delete_current_workflow_with_confirm(self) -> bool:
        if not self._workflow_id or not self._workspace_id:
            return False
        all_wfs = self.store.list_workflows(self._workspace_id)
        if len(all_wfs) <= 1:
            self._emit_status_hint(extra="A workspace keeps at least 1 workflow")
            return False
        if not ask_confirm(
            self,
            "Delete Workflow",
            f"Delete workflow '{self._workflow_name}'?\n\n"
            "Your real design files and saved file labels will NOT be deleted.\n"
            "You can undo this afterwards.",
            confirm_text="Delete",
            danger=True,
        ):
            return False
        self.flush_save()
        snap = self.store.delete_workflow(self._workflow_id)
        if snap is None:
            return False
        self._deleted_workflow_stack.append(snap)
        remaining = self.store.list_workflows(self._workspace_id)
        if remaining:
            self._load_workflow_record(remaining[0])
        self._emit_status_hint(extra=f"Deleted '{snap['workflow']['name']}' (Undo available in ⋯ menu)")
        return True

    def undo_delete_workflow(self) -> dict[str, Any] | None:
        if not self._deleted_workflow_stack:
            return None
        snap = self._deleted_workflow_stack.pop()
        restored = self.store.restore_workflow_snapshot(snap)
        if restored is not None:
            self.open_workflow_by_id(restored["id"])
            self._emit_status_hint(extra=f"Restored workflow '{restored['name']}'")
        return restored

    def save_as_template_dialog(self) -> dict[str, Any] | None:
        if not self._workflow_id:
            return None
        name, ok = ask_text(
            self,
            "Save Workflow as Template",
            "Template name (steps, arrows, labels & groups only — no files)",
            text=self._workflow_name,
            icon_name="layers",
            confirm_text="Save Template",
        )
        if not ok or not name.strip():
            return None
        self.flush_save()
        tpl = self.store.save_workflow_as_template(self._workflow_id, name.strip())
        cnt = len(tpl.get("payload", {}).get("nodes", []))
        self._emit_status_hint(extra=f"Saved template '{tpl['name']}' ({cnt} step/note item(s), 0 files)")
        return tpl

    def create_from_template_dialog(self, template_id: str) -> dict[str, Any] | None:
        if not self._workspace_id or not template_id:
            return None
        tpls = {str(t["id"]): t for t in self.store.list_workflow_templates()}
        tpl = tpls.get(template_id)
        if tpl is None:
            return None
        name, ok = ask_text(
            self,
            "New Workflow from Template",
            f"Name for workflow from '{tpl['name']}'",
            text=str(tpl["name"]),
            icon_name="workflow",
            confirm_text="Create",
        )
        if not ok or not name.strip():
            return None
        wf = self.store.create_workflow_from_template(self._workspace_id, template_id, name.strip())
        if wf is not None:
            self.open_workflow_by_id(wf["id"])
            self._emit_status_hint(extra=f"Created '{wf['name']}' from template '{tpl['name']}'")
        return wf

    def link_job_dialog(self) -> None:
        if not self._workflow_id:
            return
        jobs = self.store.list_groups()
        menu = QMenu(self)
        a_none = menu.addAction("Unlink Job")
        a_none.setEnabled(bool(self._linked_job_id))
        if jobs:
            menu.addSeparator()
        job_actions: dict[Any, str] = {}
        for j in jobs:
            label = f"{j['name']}" + (" ✓" if str(j["id"]) == self._linked_job_id else "")
            act = menu.addAction(lucide_icon("briefcase", size=14), label)
            job_actions[act] = str(j["id"])
        if not jobs:
            empty_a = menu.addAction("(No Jobs created yet — open Tools → Jobs & Groups)")
            empty_a.setEnabled(False)
        chosen = menu.exec(self.wf_menu_btn.mapToGlobal(QPoint(0, self.wf_menu_btn.height())))
        if chosen is a_none:
            self.store.set_workflow_job(self._workflow_id, "")
            self._linked_job_id = ""
            self._refresh_job_pill()
            self._emit_status_hint(extra="Unlinked Job")
        elif chosen in job_actions:
            jid = job_actions[chosen]
            self.store.set_workflow_job(self._workflow_id, jid)
            self._linked_job_id = jid
            self._refresh_job_pill()
            self._emit_status_hint(extra="Linked workflow to Job")

    def _show_workflow_actions_menu(self) -> None:
        menu = QMenu(self)
        a_new = menu.addAction(lucide_icon("plus", size=14), "New Blank Workflow…")
        tpl_sub = menu.addMenu(lucide_icon("layers", size=14), "New from Template")
        tpl_actions: dict[Any, str] = {}
        del_tpl_actions: dict[Any, str] = {}
        tpls = self.store.list_workflow_templates()
        if tpls:
            for t in tpls:
                cnt = len(t.get("payload", {}).get("nodes", []))
                act = tpl_sub.addAction(f"{t['name']}  ({cnt} step/note)")
                tpl_actions[act] = str(t["id"])
            del_sub = tpl_sub.addMenu(lucide_icon("trash", size=13), "Delete Template")
            for t in tpls:
                da = del_sub.addAction(str(t["name"]))
                del_tpl_actions[da] = str(t["id"])
        else:
            no_a = tpl_sub.addAction("(No saved templates yet)")
            no_a.setEnabled(False)

        a_save_tpl = menu.addAction(lucide_icon("save", size=14), "Save as Template… (no files)")
        menu.addSeparator()
        a_ren = menu.addAction(lucide_icon("pencil", size=14), "Rename Workflow…")
        a_dup = menu.addAction(lucide_icon("copy-plus", size=14), "Duplicate Workflow")
        menu.addSeparator()
        a_link = menu.addAction(lucide_icon("briefcase", size=14), "Link to Job…")
        a_open_job = None
        if self._linked_job_id:
            a_open_job = menu.addAction(lucide_icon("external-link", size=14), "Open Linked Job")
        menu.addSeparator()
        a_export = menu.addAction(lucide_icon("folder-output", size=14), "Export Workflow…")
        menu.addSeparator()
        a_del = menu.addAction(lucide_icon("trash", size=14), "Delete Workflow…")
        a_del.setEnabled(len(self.store.list_workflows(self._workspace_id)) > 1)
        a_undo_del = menu.addAction(lucide_icon("undo-2", size=14), "Undo Delete Workflow")
        a_undo_del.setEnabled(self.can_undo_delete_workflow())

        chosen = menu.exec(self.wf_menu_btn.mapToGlobal(QPoint(0, self.wf_menu_btn.height())))
        if chosen is a_new:
            self.new_workflow_dialog()
        elif chosen in tpl_actions:
            self.create_from_template_dialog(tpl_actions[chosen])
        elif chosen in del_tpl_actions:
            self.store.delete_workflow_template(del_tpl_actions[chosen])
            self._emit_status_hint(extra="Template deleted")
        elif chosen is a_save_tpl:
            self.save_as_template_dialog()
        elif chosen is a_ren:
            self.rename_current_workflow_dialog()
        elif chosen is a_dup:
            self.duplicate_current_workflow()
        elif chosen is a_link:
            self.link_job_dialog()
        elif a_open_job is not None and chosen is a_open_job:
            self._on_job_pill_clicked()
        elif chosen is a_export:
            self.export_workflow_dialog()
        elif chosen is a_del:
            self.delete_current_workflow_with_confirm()
        elif chosen is a_undo_del:
            self.undo_delete_workflow()

    def sync_workspace_name(self, name: str) -> None:
        cleaned = (name or "").strip()
        if cleaned:
            self._workflow_name = cleaned
            self.wf_title_lbl.setText(cleaned)

    def refresh_sources(self) -> None:
        """Reload Workspace & current folder draggable file lists (read-only, fast)."""
        self._drawer_items_by_path.clear()

        def _fill(lw: QListWidget, entries: list[tuple[Path, str, str, bool]]) -> None:
            lw.clear()
            for path, label, status, is_shot in entries:
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, str(path))
                if is_shot:
                    it.setToolTip(f"Screenshot · {label}\n{path}")
                else:
                    it.setToolTip(f"{label} · {status_tooltip(status)}\n{path}")
                if self.thumbnails is not None and path.is_file():
                    pm = self.thumbnails.cached_or_win_icon_pixmap(path, QSize(48, 48))
                    if pm is not None and not pm.isNull():
                        it.setIcon(self._qicon_from_pm_and_status(pm, status))
                    self.thumbnails.request_thumbnail(path, size=48)
                else:
                    it.setIcon(lucide_icon("file-image" if is_shot else "file", size=16))
                norm = os.path.normcase(os.path.normpath(str(path)))
                self._drawer_items_by_path.setdefault(norm, []).append(it)
                lw.addItem(it)

        ws_entries: list[tuple[Path, str, str, bool]] = []
        if self._workspace_id:
            try:
                for row in self.store.list_workspace_items(self._workspace_id):
                    itype = row.get("item_type")
                    rec = row.get("record") or {}
                    if itype == "file":
                        raw_p = str(rec.get("resolved_path") or "")
                        if not raw_p:
                            continue
                        p = Path(raw_p)
                        ws_entries.append((p, str(rec.get("name") or p.name), str(rec.get("status") or "unlabeled"), False))
                    elif itype == "screenshot":
                        rel = str(rec.get("image_relpath") or "")
                        if not rel or self.media_dir is None:
                            continue
                        p = self.media_dir / Path(*rel.split("/"))
                        ws_entries.append((p, str(rec.get("title") or "Screenshot"), "unlabeled", True))
            except Exception:
                pass
        _fill(self.ws_source_list, ws_entries)

        file_entries: list[tuple[Path, str, str, bool]] = []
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
                    file_entries.append((p, p.name, statuses.get(str(p), "unlabeled"), False))
            except OSError:
                pass
        _fill(self.files_source_list, file_entries)

        active_list = self.files_source_list if self._sources_mode == "files" else self.ws_source_list
        empty = active_list.count() == 0
        self.sources_empty_lbl.setText(
            "No files in this folder" if self._sources_mode == "files" else "No items in workspace yet"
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
        """Add file nodes pointing at real paths (never copies/moves/modifies originals)."""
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
            try:
                if p.stat().st_size <= 50 * 1024 * 1024:
                    self.store.get_or_register_file(p, compute_hash=True)
            except OSError:
                pass
            nd, created = self.store.add_workflow_file_node(self._workflow_id, p, x=nx, y=ny)
            if not created:
                skipped += 1
                continue
            item = _FileNodeItem(nd, theme_eff=eff, colors=c)
            item.set_health_state("ok")
            self._register_node_item(item)
            created_items.append(item)
            added += 1

        if created_items:
            self.scene.clearSelection()
            for it in created_items:
                it.setSelected(True)
            self._set_tool("select")
            self._sync_empty_visibility()
            self._refresh_progress_pill()
            self._push_undo(
                {
                    "kind": "batch_add",
                    "node_ids": [it.node_id for it in created_items],
                    "edge_ids": [],
                    "group_ids": [],
                    "nodes": [self._snapshot_node_full(it) for it in created_items],
                    "edges": [],
                    "groups": [],
                }
            )
            self._schedule_minimap_refresh()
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

    def _on_connection_dropped(
        self,
        fixed_node_id: str,
        fixed_port: str,
        dropped_node_id: str,
        dropped_port: str,
        reconnect_edge_id: str,
    ) -> None:
        if not self._workflow_id:
            return
        if fixed_port == "out":
            src_id, src_port = fixed_node_id, "out"
            tgt_id, tgt_port = dropped_node_id, dropped_port
        else:
            src_id, src_port = dropped_node_id, dropped_port
            tgt_id, tgt_port = fixed_node_id, "in"

        if reconnect_edge_id:
            edge = self._edges_by_id.get(reconnect_edge_id)
            if edge is None:
                return
            old_src, old_sp = edge.source_node_id, edge.source_port
            old_tgt, old_tp = edge.target_node_id, edge.target_port
            if (old_src, old_tgt) == (src_id, tgt_id):
                return
            updated, ok = self.store.update_workflow_edge_endpoints(
                reconnect_edge_id, src_id, tgt_id, source_port=src_port, target_port=tgt_port
            )
            if not ok or updated is None:
                self._emit_status_hint(extra="Could not reconnect (duplicate or same file)")
                return
            self._apply_edge_endpoints_in_scene(edge, src_id, tgt_id)
            self._layout_edge_labels()
            if self._editing_edge_id == reconnect_edge_id:
                self.ep_route_lbl.setText(f"{edge._source_node.title()}  →  {edge._target_node.title()}")
            self._push_undo(
                {
                    "kind": "reconnect_edge",
                    "edge_id": reconnect_edge_id,
                    "old": (old_src, old_sp, old_tgt, old_tp),
                    "new": (src_id, src_port, tgt_id, tgt_port),
                }
            )
            self._emit_status_hint(extra="Connection updated")
            return

        ed, created = self.store.add_workflow_edge(
            self._workflow_id, src_id, tgt_id, source_port=src_port, target_port=tgt_port
        )
        if not created or ed is None:
            self._emit_status_hint(extra="Already connected")
            return
        src = self._nodes_by_id.get(src_id)
        tgt = self._nodes_by_id.get(tgt_id)
        if src is None or tgt is None:
            return
        eff, c = _current_palette_colors()
        item = _WorkflowEdgeItem(ed, src, tgt, theme_eff=eff, colors=c)
        self._register_edge_item(item)
        self._relayout_rework_edges()
        self._layout_edge_labels()
        self.scene.clearSelection()
        item.setSelected(True)
        self._push_undo({"kind": "add_edge", "edge": dict(ed)})
        self._emit_status_hint(extra="Rework loop added" if item.is_rework else "Connected")

    def _apply_edge_endpoints_in_scene(
        self, edge: _WorkflowEdgeItem, new_src_id: str, new_tgt_id: str
    ) -> None:
        src = self._nodes_by_id.get(new_src_id)
        tgt = self._nodes_by_id.get(new_tgt_id)
        if src is None or tgt is None:
            return
        for nid in (edge.source_node_id, edge.target_node_id):
            lst = self._edges_by_node.get(nid)
            if lst and edge in lst:
                lst.remove(edge)
        edge.set_endpoints(src, tgt)
        self._edges_by_node.setdefault(new_src_id, []).append(edge)
        self._edges_by_node.setdefault(new_tgt_id, []).append(edge)

    def paste_from_clipboard(self) -> int:
        """Paste canvas selection if copied, else OS file paths (never moves or alters originals)."""
        cb = QApplication.clipboard()
        mime = cb.mimeData() if cb is not None else None
        paths = [p for p in extract_drop_paths(mime) if p.is_file()] if mime is not None else []
        if self._canvas_clipboard and not paths:
            return self.paste_canvas_clipboard()
        if paths:
            center = self.view.mapToScene(self.view.viewport().rect().center())
            added, _skipped = self.add_files(paths, scene_pos=center)
            return added
        if self._canvas_clipboard:
            return self.paste_canvas_clipboard()
        self._emit_status_hint(extra="Clipboard has no files or canvas items to paste")
        return 0

    def delete_selected_nodes(self) -> int:
        """Delete selected connection(s), node(s), and/or group(s) from canvas only (never touches real files)."""
        sel = self.scene.selectedItems()
        sel_edges = [it for it in sel if isinstance(it, _WorkflowEdgeItem)]
        sel_nodes = [
            it for it in sel
            if isinstance(it, (_FileNodeItem, StepNodeItem, StickyNodeItem))
        ]
        sel_groups = [it for it in sel if isinstance(it, GroupFrameItem)]
        if not sel_edges and not sel_nodes and not sel_groups:
            return 0

        def _snap_edge(e: _WorkflowEdgeItem) -> dict[str, Any]:
            return {
                "id": e.edge_id,
                "workflow_id": self._workflow_id,
                "source_node_id": e.source_node_id,
                "source_port": e.source_port,
                "target_node_id": e.target_node_id,
                "target_port": e.target_port,
                "label": e.label,
                "note": e.note,
            }

        def _snap_group(g: GroupFrameItem) -> dict[str, Any]:
            return {
                "id": g.group_id,
                "workflow_id": self._workflow_id,
                "title": g.title(),
                "color": g.color(),
                "x": float(g.pos().x()),
                "y": float(g.pos().y()),
                "width": g.size()[0],
                "height": g.size()[1],
                "meta": g.meta(),
            }

        # Safe bulk-delete guard (> 5 nodes/groups requires explicit confirmation; Cancel is default)
        bulk_count = len(sel_nodes) + len(sel_groups)
        if bulk_count > 5:
            ok = ask_confirm(
                self,
                "Remove Items From Canvas",
                f"Remove {bulk_count} items from this workflow canvas?\n\nOriginal files on disk will NOT be deleted.",
                confirm_text="Remove",
                cancel_text="Cancel",
                danger=True,
            )
            if not ok:
                return 0

        # Pure group removal (keep member nodes inside)
        if sel_groups and not sel_nodes and not sel_edges:
            return self.ungroup_selected()

        # Pure edge removal
        if sel_edges and not sel_nodes and not sel_groups:
            deleted_snaps = [_snap_edge(edge) for edge in sel_edges]
            for edge in sel_edges:
                self.store.delete_workflow_edge(edge.edge_id)
                self._unregister_edge_item(edge)
            self._push_undo({"kind": "delete_edges", "edges": deleted_snaps})
            self._relayout_rework_edges()
            self._layout_edge_labels()
            self._emit_status_hint(
                extra=f"Removed {len(deleted_snaps)} connection(s) (Ctrl+Z to undo)"
            )
            return len(deleted_snaps)

        # Combined atomic deletion of nodes (file/step/sticky), incident+selected edges, and groups
        node_snaps = [self._snapshot_node_full(item) for item in sel_nodes]
        edge_map: dict[str, _WorkflowEdgeItem] = {e.edge_id: e for e in sel_edges}
        for item in sel_nodes:
            for e in self._edges_by_node.get(item.node_id, []):
                edge_map[e.edge_id] = e
        edge_snaps = [_snap_edge(e) for e in edge_map.values()]
        group_snaps = [_snap_group(g) for g in sel_groups]

        for grp in sel_groups:
            self.store.delete_workflow_group(grp.group_id)
            self._groups_by_id.pop(grp.group_id, None)
            self._pending_group_positions.pop(grp.group_id, None)
            self.scene.removeItem(grp)

        for edge in edge_map.values():
            self.store.delete_workflow_edge(edge.edge_id)
            self._unregister_edge_item(edge)

        for item in sel_nodes:
            self.store.delete_workflow_node(item.node_id)
            self._nodes_by_id.pop(item.node_id, None)
            self._pending_positions.pop(item.node_id, None)
            self._pending_node_meta.pop(item.node_id, None)
            if isinstance(item, _FileNodeItem):
                p_str = item.file_path()
                if p_str:
                    norm = os.path.normcase(os.path.normpath(p_str))
                    lst = self._nodes_by_path.get(norm)
                    if lst and item in lst:
                        lst.remove(item)
            self.scene.removeItem(item)

        self._push_undo(
            {
                "kind": "delete_items",
                "nodes": node_snaps,
                "edges": edge_snaps,
                "groups": group_snaps,
            }
        )
        self._relayout_rework_edges()
        self._layout_edge_labels()
        self._sync_empty_visibility()
        self._refresh_progress_pill()
        self._schedule_minimap_refresh()
        removed_count = len(node_snaps) + len(group_snaps) + (len(sel_edges) if not sel_nodes else 0)
        parts = []
        if node_snaps:
            parts.append(f"{len(node_snaps)} node(s)")
        if group_snaps:
            parts.append(f"{len(group_snaps)} group(s)")
        self._emit_status_hint(extra=f"Removed {', '.join(parts) or 'items'} from canvas (Ctrl+Z to undo)")
        return removed_count

    def _apply_positions_map(self, pos_map: dict[str, tuple[str, float, float]]) -> None:
        self._moving_group_members = True
        try:
            node_batch: dict[str, tuple[float, float]] = {}
            for item_id, (kind, x, y) in pos_map.items():
                if kind == "group":
                    grp = self._groups_by_id.get(item_id)
                    if grp is not None:
                        grp.set_pos_silent(QPointF(x, y))
                        self.store.update_workflow_group(item_id, x=x, y=y)
                else:
                    it = self._nodes_by_id.get(item_id)
                    if it is not None:
                        it.setPos(x, y)
                        node_batch[item_id] = (x, y)
            if node_batch:
                self.store.update_workflow_node_positions(node_batch)
        finally:
            self._moving_group_members = False
        self._relayout_rework_edges()
        self._layout_edge_labels()

    def _restore_snapshot_node(self, ns: dict[str, Any]) -> Any:
        eff, c = _current_palette_colors()
        if ns["node_kind"] == "file" and ns.get("file_path"):
            saved_n, _ok = self.store.add_workflow_file_node(
                self._workflow_id,
                ns["file_path"],
                x=float(ns["x"]),
                y=float(ns["y"]),
                allow_duplicate=True,
                node_id=ns["id"],
            )
        else:
            saved_n = self.store.add_workflow_node(
                self._workflow_id,
                node_kind=ns["node_kind"],
                title=ns["title"],
                step_kind=ns.get("step_kind", ""),
                color=ns.get("color", ""),
                note=ns.get("note", ""),
                x=float(ns.get("x", 0.0)),
                y=float(ns.get("y", 0.0)),
                width=float(ns.get("width", STEP_W)),
                height=float(ns.get("height", STEP_H)),
                meta=ns.get("meta") or {},
                node_id=ns["id"],
            )
        item = self._create_graphics_node(saved_n, eff, c)
        self._register_node_item(item)
        return item

    def _delete_node_id_in_scene(self, nid: str) -> None:
        item = self._nodes_by_id.pop(nid, None)
        if item is not None:
            for edge in list(self._edges_by_node.get(nid, [])):
                self._unregister_edge_item(edge)
            if isinstance(item, _FileNodeItem) and item.file_path():
                norm = os.path.normcase(os.path.normpath(item.file_path()))
                lst = self._nodes_by_path.get(norm)
                if lst and item in lst:
                    lst.remove(item)
            self.scene.removeItem(item)
        self.store.delete_workflow_node(nid)

    def _apply_undo_or_redo(self, act: dict[str, Any], *, is_redo: bool) -> bool:
        eff, c = _current_palette_colors()
        kind = act.get("kind")
        if kind == "move_items":
            target = act["new"] if is_redo else act["old"]
            self._apply_positions_map(target)
            self._schedule_minimap_refresh()
            self._emit_status_hint(extra="Redid move" if is_redo else "Undid move")
            return True
        if kind == "auto_arrange":
            np = act["new_nodes"] if is_redo else act["old_nodes"]
            gb = act["new_groups"] if is_redo else act["old_groups"]
            self._apply_layout_snapshot(np, gb)
            self._emit_status_hint(extra="Redid auto-arrange" if is_redo else "Undid auto-arrange")
            return True
        if kind == "batch_add":
            if not is_redo:
                for gid in act.get("group_ids", []):
                    g = self._groups_by_id.pop(gid, None)
                    if g is not None:
                        self.scene.removeItem(g)
                    self.store.delete_workflow_group(gid)
                for eid in act.get("edge_ids", []):
                    e = self._edges_by_id.get(eid)
                    if e is not None:
                        self._unregister_edge_item(e)
                    self.store.delete_workflow_edge(eid)
                for nid in act.get("node_ids", []):
                    self._delete_node_id_in_scene(nid)
                self._sync_empty_visibility()
                self._emit_status_hint(extra="Undid paste / duplicate")
            else:
                for ns in act.get("nodes", []):
                    self._restore_snapshot_node(ns)
                for es in act.get("edges", []):
                    src = self._nodes_by_id.get(str(es["source_node_id"]))
                    tgt = self._nodes_by_id.get(str(es["target_node_id"]))
                    if src and tgt:
                        se, ok = self.store.add_workflow_edge(
                            self._workflow_id, src.node_id, tgt.node_id,
                            source_port=str(es.get("source_port") or "out"),
                            target_port=str(es.get("target_port") or "in"),
                            edge_id=str(es["id"]),
                            label=str(es.get("label") or ""),
                            note=str(es.get("note") or ""),
                        )
                        if ok and se:
                            self._register_edge_item(_WorkflowEdgeItem(se, src, tgt, theme_eff=eff, colors=c))
                for gs in act.get("groups", []):
                    gd = self.store.add_workflow_group(
                        self._workflow_id, title=gs["title"], color=gs.get("color", "#0078D4"),
                        x=float(gs["x"]), y=float(gs["y"]), width=float(gs["width"]), height=float(gs["height"]),
                        meta=gs.get("meta") or {}, group_id=gs["id"],
                    )
                    self._register_group_item(GroupFrameItem(gd, theme_eff=eff, colors=c))
                self._relayout_rework_edges()
                self._layout_edge_labels()
                self._sync_empty_visibility()
                self._emit_status_hint(extra="Redid paste / duplicate")
            return True
        if kind == "add_group":
            gd = act["group"]
            if not is_redo:
                g = self._groups_by_id.pop(gd["id"], None)
                if g is not None:
                    self.scene.removeItem(g)
                self.store.delete_workflow_group(gd["id"])
            else:
                saved = self.store.add_workflow_group(
                    self._workflow_id, title=gd["title"], color=gd.get("color", "#0078D4"),
                    x=float(gd["x"]), y=float(gd["y"]), width=float(gd["width"]), height=float(gd["height"]),
                    meta=parse_meta(gd.get("meta_json")), group_id=gd["id"],
                )
                self._register_group_item(GroupFrameItem(saved, theme_eff=eff, colors=c))
            return True
        if kind == "delete_groups":
            if not is_redo:
                for gs in act.get("groups", []):
                    saved = self.store.add_workflow_group(
                        self._workflow_id, title=gs["title"], color=gs.get("color", "#0078D4"),
                        x=float(gs["x"]), y=float(gs["y"]), width=float(gs["width"]), height=float(gs["height"]),
                        meta=gs.get("meta") or {}, group_id=gs["id"],
                    )
                    self._register_group_item(GroupFrameItem(saved, theme_eff=eff, colors=c))
            else:
                for gs in act.get("groups", []):
                    g = self._groups_by_id.pop(gs["id"], None)
                    if g is not None:
                        self.scene.removeItem(g)
                    self.store.delete_workflow_group(gs["id"])
            return True
        if kind == "group_meta":
            gid = act["group_id"]
            t, col = act["new"] if is_redo else act["old"]
            g = self._groups_by_id.get(gid)
            if g is not None:
                g.set_group_meta(title=t, color=col)
            self.store.update_workflow_group(gid, title=t, color=col)
            return True
        if kind == "add_edge":
            ed = act["edge"]
            eid = str(ed["id"])
            if not is_redo:
                self.store.delete_workflow_edge(eid)
                edge = self._edges_by_id.get(eid)
                if edge is not None:
                    self._unregister_edge_item(edge)
            else:
                src = self._nodes_by_id.get(str(ed["source_node_id"]))
                tgt = self._nodes_by_id.get(str(ed["target_node_id"]))
                if src and tgt:
                    se, ok = self.store.add_workflow_edge(
                        self._workflow_id, src.node_id, tgt.node_id,
                        source_port=str(ed.get("source_port") or "out"),
                        target_port=str(ed.get("target_port") or "in"),
                        edge_id=eid, label=str(ed.get("label") or ""), note=str(ed.get("note") or ""),
                    )
                    if ok and se:
                        self._register_edge_item(_WorkflowEdgeItem(se, src, tgt, theme_eff=eff, colors=c))
            self._relayout_rework_edges()
            self._layout_edge_labels()
            return True
        if kind == "delete_edges":
            if not is_redo:
                for ed in act.get("edges", []):
                    src = self._nodes_by_id.get(str(ed["source_node_id"]))
                    tgt = self._nodes_by_id.get(str(ed["target_node_id"]))
                    if src and tgt:
                        saved, ok = self.store.add_workflow_edge(
                            self._workflow_id, src.node_id, tgt.node_id,
                            source_port=str(ed.get("source_port") or "out"),
                            target_port=str(ed.get("target_port") or "in"),
                            edge_id=str(ed["id"]), label=str(ed.get("label") or ""), note=str(ed.get("note") or ""),
                        )
                        if ok and saved:
                            self._register_edge_item(_WorkflowEdgeItem(saved, src, tgt, theme_eff=eff, colors=c))
            else:
                for ed in act.get("edges", []):
                    eid = str(ed["id"])
                    self.store.delete_workflow_edge(eid)
                    edge = self._edges_by_id.get(eid)
                    if edge is not None:
                        self._unregister_edge_item(edge)
            self._relayout_rework_edges()
            self._layout_edge_labels()
            return True
        if kind == "reconnect_edge":
            eid = str(act["edge_id"])
            src_id, sp, tgt_id, tp = act["new"] if is_redo else act["old"]
            updated, ok = self.store.update_workflow_edge_endpoints(eid, src_id, tgt_id, source_port=sp, target_port=tp)
            edge = self._edges_by_id.get(eid)
            if ok and updated and edge:
                self._apply_edge_endpoints_in_scene(edge, src_id, tgt_id)
                self._relayout_rework_edges()
                self._layout_edge_labels()
                return True
            return False
        if kind == "edge_meta":
            eid = str(act["edge_id"])
            nl, nn = act["new"] if is_redo else act["old"]
            edge = self._edges_by_id.get(eid)
            if edge is None:
                return False
            self.store.update_workflow_edge_meta(eid, label=nl, note=nn)
            edge.set_meta(nl, nn)
            self._layout_edge_labels()
            if self._editing_edge_id == eid:
                self._loading_edge_panel = True
                try:
                    self.ep_label_edit.setText(nl)
                    self.ep_note_edit.setPlainText(nn)
                    self.ep_saved_lbl.setText("✓ Saved")
                finally:
                    self._loading_edge_panel = False
            return True
        if kind == "add_node":
            nid = str(act["node_id"])
            if not is_redo:
                if nid in self._nodes_by_id:
                    act.setdefault("snapshot", self._snapshot_node_full(self._nodes_by_id[nid]))
                self._delete_node_id_in_scene(nid)
            elif "snapshot" in act:
                self._restore_snapshot_node(act["snapshot"])
            self._sync_empty_visibility()
            return True
        if kind == "delete_items":
            if not is_redo:
                for ns in act.get("nodes", []):
                    self._restore_snapshot_node(ns)
                for es in act.get("edges", []):
                    src = self._nodes_by_id.get(str(es["source_node_id"]))
                    tgt = self._nodes_by_id.get(str(es["target_node_id"]))
                    if src and tgt:
                        se, ok = self.store.add_workflow_edge(
                            self._workflow_id, src.node_id, tgt.node_id,
                            source_port=str(es.get("source_port") or "out"),
                            target_port=str(es.get("target_port") or "in"),
                            edge_id=str(es["id"]),
                            label=str(es.get("label") or ""),
                            note=str(es.get("note") or ""),
                        )
                        if ok and se:
                            self._register_edge_item(_WorkflowEdgeItem(se, src, tgt, theme_eff=eff, colors=c))
                for gs in act.get("groups", []):
                    gd = self.store.add_workflow_group(
                        self._workflow_id, title=gs["title"], color=gs.get("color", "#0078D4"),
                        x=float(gs["x"]), y=float(gs["y"]), width=float(gs["width"]), height=float(gs["height"]),
                        meta=gs.get("meta") or {}, group_id=gs["id"],
                    )
                    self._register_group_item(GroupFrameItem(gd, theme_eff=eff, colors=c))
                self._emit_status_hint(extra="Undid delete")
            else:
                for gs in act.get("groups", []):
                    g = self._groups_by_id.pop(gs["id"], None)
                    if g is not None:
                        self.scene.removeItem(g)
                    self.store.delete_workflow_group(gs["id"])
                for es in act.get("edges", []):
                    eid = str(es["id"])
                    e = self._edges_by_id.get(eid)
                    if e is not None:
                        self._unregister_edge_item(e)
                    self.store.delete_workflow_edge(eid)
                for ns in act.get("nodes", []):
                    self._delete_node_id_in_scene(ns["id"])
                self._emit_status_hint(extra="Redid delete")
            self._relayout_rework_edges()
            self._layout_edge_labels()
            self._sync_empty_visibility()
            return True
        if kind == "delete_node":
            ns = act["node"]
            if not is_redo:
                self._restore_snapshot_node(ns)
                for ed in act.get("edges", []):
                    src = self._nodes_by_id.get(str(ed["source_node_id"]))
                    tgt = self._nodes_by_id.get(str(ed["target_node_id"]))
                    if src and tgt:
                        se, ok = self.store.add_workflow_edge(
                            self._workflow_id, src.node_id, tgt.node_id,
                            source_port=str(ed.get("source_port") or "out"),
                            target_port=str(ed.get("target_port") or "in"),
                            edge_id=str(ed["id"]), label=str(ed.get("label") or ""), note=str(ed.get("note") or ""),
                        )
                        if ok and se:
                            self._register_edge_item(_WorkflowEdgeItem(se, src, tgt, theme_eff=eff, colors=c))
            else:
                self._delete_node_id_in_scene(ns["id"])
            self._relayout_rework_edges()
            self._layout_edge_labels()
            self._sync_empty_visibility()
            return True
        if kind == "node_meta":
            nid = str(act["node_id"])
            st = act["new"] if is_redo else act["old"]
            item = self._nodes_by_id.get(nid)
            if not isinstance(item, (StepNodeItem, StickyNodeItem)):
                return False
            self.store.update_workflow_node_meta(
                nid, title=st["title"], note=st["note"], color=st["color"], step_kind=st["step_kind"], meta=st["meta"]
            )
            item.set_meta(title=st["title"], note=st["note"], color=st["color"], step_kind=st["step_kind"], meta=st["meta"])
            self._refresh_progress_pill()
            self._schedule_minimap_refresh()
            if self._editing_node_id == nid:
                self._load_node_panel(item)
            return True
        return False

    def undo(self) -> bool:
        """Undo the last canvas action and push it onto redo stack (Ctrl+Z)."""
        self._commit_nudge_undo()
        if not self._undo_stack:
            self._emit_status_hint(extra="Nothing to undo")
            return False
        act = self._undo_stack.pop()
        ok = self._apply_undo_or_redo(act, is_redo=False)
        if ok:
            self._redo_stack.append(act)
        return ok

    def redo(self) -> bool:
        """Redo the last undone canvas action (Ctrl+Y / Ctrl+Shift+Z)."""
        self._commit_nudge_undo()
        if not self._redo_stack:
            self._emit_status_hint(extra="Nothing to redo")
            return False
        act = self._redo_stack.pop()
        ok = self._apply_undo_or_redo(act, is_redo=True)
        if ok:
            self._undo_stack.append(act)
        return ok

    def _show_node_context_menu(self, node_id: str, global_pos) -> None:
        item = self._nodes_by_id.get(node_id)
        if item is None:
            return
        if not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        menu = QMenu(self)
        if isinstance(item, StepNodeItem):
            a_ed = menu.addAction(lucide_icon("pencil", size=14), "Rename / Edit Step…")
            a_att = menu.addAction(lucide_icon("plus", size=14), "Attach File…")
            a_ctr = menu.addAction(lucide_icon("search", size=14), "Center View Here")
            a_dup = menu.addAction(lucide_icon("copy-plus", size=14), f"Duplicate{self._sc_hint('wf_duplicate')}")
            a_grp = menu.addAction(lucide_icon("layers", size=14), f"Group Selection…{self._sc_hint('wf_group_sel')}")
            menu.addSeparator()
            a_del = menu.addAction(lucide_icon("trash", size=14), "Remove Step from Canvas")
            chosen = menu.exec(global_pos)
            if chosen is a_ed:
                self._on_node_edit_requested(node_id)
            elif chosen is a_att:
                self._editing_node_id = node_id
                self._attach_file_via_dialog()
            elif chosen is a_ctr:
                self.jump_to_item("node", node_id)
            elif chosen is a_dup:
                self.duplicate_selected()
            elif chosen is a_grp:
                self.group_selected_dialog()
            elif chosen is a_del:
                self.delete_selected_nodes()
            return
        if isinstance(item, StickyNodeItem):
            a_ed = menu.addAction(lucide_icon("pencil", size=14), "Edit Sticky Note…")
            a_ctr = menu.addAction(lucide_icon("search", size=14), "Center View Here")
            a_dup = menu.addAction(lucide_icon("copy-plus", size=14), f"Duplicate{self._sc_hint('wf_duplicate')}")
            menu.addSeparator()
            a_del = menu.addAction(lucide_icon("trash", size=14), "Delete Sticky Note")
            chosen = menu.exec(global_pos)
            if chosen is a_ed:
                self._on_node_edit_requested(node_id)
            elif chosen is a_ctr:
                self.jump_to_item("node", node_id)
            elif chosen is a_dup:
                self.duplicate_selected()
            elif chosen is a_del:
                self.delete_selected_nodes()
            return
        p_str = item.file_path()
        p = Path(p_str) if p_str else None
        a_corel = menu.addAction(lucide_icon("external-link", size=14), "Open in CorelDRAW")
        a_corel.setEnabled(bool(p and p.is_file()))
        a_def = menu.addAction(lucide_icon("file", size=14), "Open in Default App")
        a_def.setEnabled(bool(p and p.is_file()))
        menu.addSeparator()
        a_ctr = menu.addAction(lucide_icon("search", size=14), "Center View Here")
        a_copy = menu.addAction(lucide_icon("copy", size=14), f"Copy{self._sc_hint('wf_copy')}")
        a_dup = menu.addAction(lucide_icon("copy-plus", size=14), f"Duplicate{self._sc_hint('wf_duplicate')}")
        a_grp = menu.addAction(lucide_icon("layers", size=14), f"Group Selection…{self._sc_hint('wf_group_sel')}")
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
        elif chosen is a_ctr:
            self.jump_to_item("node", node_id)
        elif chosen is a_copy:
            self.copy_selected()
        elif chosen is a_dup:
            self.duplicate_selected()
        elif chosen is a_grp:
            self.group_selected_dialog()
        elif chosen is a_rem:
            self.delete_selected_nodes()

    def _show_edge_context_menu(self, edge_id: str, global_pos) -> None:
        edge = self._edges_by_id.get(edge_id)
        if edge is None:
            return
        if not edge.isSelected():
            self.scene.clearSelection()
            edge.setSelected(True)
        menu = QMenu(self)
        a_edit = menu.addAction(lucide_icon("pencil", size=14), "Edit Label…")
        a_src = menu.addAction(lucide_icon("arrow-left", size=14), "Focus Source")
        a_tgt = menu.addAction(lucide_icon("arrow-right", size=14), "Focus Target")
        menu.addSeparator()
        a_del = menu.addAction(lucide_icon("trash", size=14), "Delete Connection")
        chosen = menu.exec(global_pos)
        if chosen is a_edit:
            self.open_inline_label_editor(edge_id)
        elif chosen is a_src:
            self.jump_to_item("node", edge.source_node_id)
        elif chosen is a_tgt:
            self.jump_to_item("node", edge.target_node_id)
        elif chosen is a_del:
            self.delete_selected_nodes()

    def sync_all_nodes(self) -> None:
        """Re-read live file records (status, name, missing/renamed flags) and keep canvas synced."""
        if not self._workflow_id or not self._nodes_by_id:
            self.refresh_sources()
            self._refresh_progress_pill()
            return
        self._nodes_by_path.clear()
        for item in self._nodes_by_id.values():
            if not isinstance(item, _FileNodeItem):
                continue
            rec = self.store.get_file_record(item.ref_id) if item.ref_id else None
            item.update_from_record(rec, fallback_title=item.title())
            p_str = item.file_path()
            if p_str:
                norm = os.path.normcase(os.path.normpath(p_str))
                self._nodes_by_path.setdefault(norm, []).append(item)
                self._attach_node_thumbnail(item, Path(p_str))
        self._probe_all_file_nodes()
        self._refresh_progress_pill()
        self._schedule_minimap_refresh()
        if self._editing_file_node_id and self.file_panel.isVisible():
            f_it = self._nodes_by_id.get(self._editing_file_node_id)
            if isinstance(f_it, _FileNodeItem):
                self._refresh_relink_banner(f_it)
        self.refresh_sources()

    def _on_node_position_changed(self, node_id: str, x: float, y: float) -> None:
        self._pending_positions[node_id] = (x, y)
        self.set_save_state("saving")
        self._save_timer.start()

    def _commit_nudge_undo(self) -> None:
        self._nudge_undo_timer.stop()
        if self._nudge_undo_before is None:
            return
        before = self._nudge_undo_before
        self._nudge_undo_before = None
        after = self._all_positions_snapshot()
        old_m: dict[str, tuple[str, float, float]] = {}
        new_m: dict[str, tuple[str, float, float]] = {}
        for iid, old_pos in before.items():
            new_pos = after.get(iid)
            if new_pos is not None and (abs(old_pos[1] - new_pos[1]) > 0.01 or abs(old_pos[2] - new_pos[2]) > 0.01):
                old_m[iid] = old_pos
                new_m[iid] = new_pos
        if old_m:
            self._push_undo({"kind": "move_items", "old": old_m, "new": new_m})

    def nudge_selected(self, dx: float, dy: float) -> int:
        """Nudge selected nodes/groups (and group members) by (dx, dy), coalescing undo into one step."""
        sel = self.scene.selectedItems()
        sel_groups = [it for it in sel if isinstance(it, GroupFrameItem)]
        sel_nodes_map: dict[str, Any] = {
            it.node_id: it
            for it in sel
            if isinstance(it, (_FileNodeItem, StepNodeItem, StickyNodeItem))
        }
        # Include members of any selected group consistently with drag behavior
        for grp in sel_groups:
            for mid in grp.member_ids():
                m = self._nodes_by_id.get(mid)
                if m is not None and mid not in sel_nodes_map:
                    sel_nodes_map[mid] = m
        if not sel_nodes_map and not sel_groups:
            return 0
        if self._nudge_undo_before is None:
            self._nudge_undo_before = self._all_positions_snapshot()
        delta = QPointF(float(dx), float(dy))
        self._moving_group_members = True
        try:
            for grp in sel_groups:
                new_gp = grp.pos() + delta
                grp.set_pos_silent(new_gp)
                self._pending_group_positions[grp.group_id] = (float(new_gp.x()), float(new_gp.y()))
            for it in sel_nodes_map.values():
                it.setPos(it.pos() + delta)
        finally:
            self._moving_group_members = False
        self._relayout_rework_edges()
        self._layout_edge_labels()
        self._schedule_minimap_refresh()
        self.set_save_state("saving")
        self._save_timer.start()
        self._nudge_undo_timer.start()
        return len(sel_nodes_map) + len(sel_groups)

    def _trigger_enter_quick_action(self) -> bool:
        """Handle Enter on exactly one selected item (Quick Preview for files, title focus otherwise)."""
        sel = self.scene.selectedItems()
        if len(sel) != 1:
            return False
        it = sel[0]
        if isinstance(it, _FileNodeItem):
            p_str = it.file_path()
            p = Path(p_str) if p_str else None
            if p is not None and p.is_file() and callable(self._open_file_preview):
                self._open_file_preview(p)
                return True
            self._load_file_panel(it)
            if self.file_inspector is not None and self.file_inspector.isEnabled():
                self.file_inspector.note_edit.setFocus()
            return True
        if isinstance(it, (StepNodeItem, StickyNodeItem)):
            self._load_node_panel(it)
            self.np_title_edit.setFocus()
            self.np_title_edit.selectAll()
            return True
        if isinstance(it, GroupFrameItem):
            self._load_group_panel(it)
            self.gp_title_edit.setFocus()
            self.gp_title_edit.selectAll()
            return True
        return False

    def _dismiss_mention_popups(self) -> bool:
        """Hide any open WorkflowMentionNoteEdit autocomplete popup; return True if one was closed."""
        editors = [self.ep_note_edit, self.np_note_edit]
        fi = getattr(self, "file_inspector", None)
        if fi is not None and hasattr(fi, "note_edit"):
            editors.append(fi.note_edit)
        for ed in editors:
            closer = getattr(ed, "close_popups", None)
            if callable(closer):
                if closer():
                    return True
                continue
            popup = getattr(ed, "_popup", None)
            if popup is not None and popup.isVisible():
                popup.hide()
                return True
        return False

    def handle_escape(self) -> str:
        """Single source of truth for layered Esc (WF2) so accidental canvas exits never happen."""
        if self.search_bar.isVisible():
            self.search_bar.close_bar()
            self.view.setFocus()
            return "search"
        if self.label_popup.isVisible():
            self.label_popup.cancel()
            return "label_popup"
        if self._dismiss_mention_popups():
            return "mention_popup"
        if self.view._wire_active:
            self.view._cancel_wire_drag()
            return "wire"
        if self.scene.selectedItems():
            self.scene.clearSelection()
            return "selection"
        self.close_canvas()
        return "close"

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

    def _cached_health_states(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for it in self._nodes_by_id.values():
            if isinstance(it, _FileNodeItem) and it.file_path():
                nk = os.path.normcase(os.path.normpath(it.file_path()))
                out[nk] = it.health_state()
        return out

    def _style_export_bar(self, mode: str) -> None:
        self._export_bar_mode = mode
        _eff, c = _current_palette_colors()
        if mode == "error":
            bg, bd, fg = c["wf_save_error_bg"], c["wf_save_error_border"], c["wf_save_error_fg"]
        elif mode == "warn":
            bg, bd, fg = c["wf_banner_found_bg"], c["wf_banner_found_border"], c["wf_banner_found_fg"]
        elif mode == "done":
            bg, bd, fg = c["chip_bg"], c["wf_status_done"], c["wf_status_done"]
        else:
            bg, bd, fg = c["side"], c["border"], c["text"]
        self.wf_export_bar.setStyleSheet(
            f"QFrame#wfExportBar {{ background: {bg}; border-bottom: 1px solid {bd}; }}"
            f"QFrame#wfExportBar QLabel {{ color: {fg}; background: transparent; border: none; }}"
            f"QFrame#wfExportBar QProgressBar {{ background: {c['wf_node_tile_bg']}; border: none; border-radius: 3px; }}"
            f"QFrame#wfExportBar QProgressBar::chunk {{ background: {c['primary']}; border-radius: 3px; }}"
        )

    def _open_last_export_folder(self) -> None:
        if self._last_export_dir is not None:
            reveal_in_windows_explorer(self._last_export_dir)

    def cancel_active_export(self) -> None:
        if self._export_running:
            self._export_cancel_event.set()
            self.wf_export_msg_lbl.setText("Cancelling export…")
            self.wf_export_cancel_btn.setEnabled(False)

    def wait_for_export(self, timeout_ms: int = 5000) -> bool:
        """Pump Qt events until any background workflow export finishes (for deterministic tests)."""
        app = QApplication.instance()
        deadline = time.monotonic() + max(0.05, timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            if app is not None:
                app.processEvents()
            if not self._export_running:
                return True
            time.sleep(0.01)
        return not self._export_running

    def _on_export_progress(self, e_gen: int, done: int, total: int, label: str) -> None:
        if self._shutting_down or e_gen != self._export_gen:
            return
        self.wf_export_progress.setMaximum(max(1, int(total)))
        self.wf_export_progress.setValue(min(max(0, int(done)), max(1, int(total))))
        self.wf_export_msg_lbl.setText(f"Exporting '{self._export_bundle_name}' · {label}")

    def _on_export_finished(self, e_gen: int, payload: object) -> None:
        if self._shutting_down or e_gen != self._export_gen:
            return
        self._export_running = False
        self.wf_export_progress.setVisible(False)
        self.wf_export_cancel_btn.setVisible(False)
        self.wf_export_cancel_btn.setEnabled(True)
        self.wf_export_close_btn.setVisible(True)
        self.export_btn.setEnabled(True)

        if isinstance(payload, Exception):
            self._style_export_bar("error")
            self.wf_export_open_btn.setVisible(False)
            self.wf_export_msg_lbl.setText(f"Export failed: {payload}")
            self.wf_export_bar.setVisible(True)
            return

        res = payload
        self._last_export_dir = getattr(res, "bundle_dir", None)
        if getattr(res, "cancelled", False):
            self._style_export_bar("info")
            self.wf_export_open_btn.setVisible(False)
            self.wf_export_msg_lbl.setText("Export cancelled — original files untouched")
            self.wf_export_bar.setVisible(True)
            self._emit_status_hint(extra="Export cancelled")
            return

        parts = [f"Exported '{self._export_bundle_name}'"]
        if getattr(res, "mode", "") == "resources":
            parts.append(f"{res.copied_files} file(s) copied")
        if getattr(res, "missing_files", None):
            parts.append(f"{len(res.missing_files)} missing skipped")
        if getattr(res, "offline_files", None):
            parts.append(f"{len(res.offline_files)} offline skipped")
        self.wf_export_msg_lbl.setText(" · ".join(parts))
        self.wf_export_msg_lbl.setToolTip(str(getattr(res, "bundle_dir", "")))
        self.wf_export_open_btn.setVisible(self._last_export_dir is not None)
        has_leaks = bool(getattr(res, "leaked_original_paths", None))
        has_warns = bool(getattr(res, "warnings", None))
        if not getattr(res, "verified_ok", True) or has_leaks:
            self._style_export_bar("warn")
            from app.ui.dialog_base import show_warning
            show_warning(
                self,
                "Export Completed With Warnings",
                f"Bundle written to:\n{res.bundle_dir}\n\nIssues:\n- "
                + "\n- ".join(list(res.warnings) + list(res.leaked_original_paths)),
            )
        elif has_warns:
            self._style_export_bar("warn")
        else:
            self._style_export_bar("done")
        self.wf_export_bar.setVisible(True)
        self._emit_status_hint(extra=f"Exported '{self._export_bundle_name}' ({res.mode})")

    def start_async_export(
        self,
        *,
        bundle_name: str,
        out_dir: Path,
        include_resources: bool,
    ) -> Path | None:
        """Render visuals on UI thread and launch non-blocking bundle export on _export_pool."""
        from app.services.workflow_export import (
            export_workflow_bundle,
            prepare_workflow_export_dir,
            render_workflow_visuals,
            snapshot_workflow_for_export,
        )

        if not self._workflow_id or self._export_running:
            return None
        health_states = self._cached_health_states()
        net_roots = self._net_roots
        # Snapshot SQLite rows safely on the UI thread (worker NEVER touches SQLite!)
        wf_snapshot = snapshot_workflow_for_export(
            self.store,
            self._workflow_id,
            health_states=health_states,
            network_roots=net_roots,
        )
        bundle_dir = prepare_workflow_export_dir(out_dir, bundle_name)
        _eff, c = _current_palette_colors()
        bg = QColor(c["wf_canvas_bg"])

        # Render PNG & PDF safely on the UI thread (Qt scenes cannot be rendered from workers)
        prev_sel = list(self.scene.selectedItems())
        self.scene.clearSelection()
        try:
            png_path, pdf_path = render_workflow_visuals(
                self.store,
                self._workflow_id,
                bundle_dir,
                include_resources=include_resources,
                scene=self.scene,
                content_rect=self.scene.itemsBoundingRect(),
                bg_color=bg,
                health_states=health_states,
                network_roots=net_roots,
            )
        finally:
            for it in prev_sel:
                try:
                    it.setSelected(True)
                except RuntimeError:
                    pass

        self._export_gen += 1
        e_gen = self._export_gen
        cancel_ev = threading.Event()
        self._export_cancel_event = cancel_ev
        self._export_running = True
        self._export_bundle_name = bundle_name
        self._last_export_dir = bundle_dir

        self._style_export_bar("info")
        self.wf_export_msg_lbl.setText(f"Exporting '{bundle_name}'…")
        self.wf_export_progress.setValue(0)
        self.wf_export_progress.setMaximum(1)
        self.wf_export_progress.setVisible(True)
        self.wf_export_open_btn.setVisible(False)
        self.wf_export_cancel_btn.setVisible(True)
        self.wf_export_cancel_btn.setEnabled(True)
        self.wf_export_close_btn.setVisible(False)
        self.wf_export_bar.setVisible(True)
        self.export_btn.setEnabled(False)

        wf_id = self._workflow_id
        store = self.store
        bridge = self._health_bridge

        def _work() -> None:
            try:
                res = export_workflow_bundle(
                    None,
                    wf_id,
                    out_dir,
                    bundle_name=bundle_name,
                    include_resources=include_resources,
                    bundle_dir=bundle_dir,
                    pre_rendered_png=png_path,
                    pre_rendered_pdf=pdf_path,
                    health_states=health_states,
                    network_roots=net_roots,
                    cancel_event=cancel_ev,
                    progress_cb=lambda d, t, lbl: bridge.export_progress.emit(e_gen, int(d), int(t), str(lbl)),
                    snapshot=wf_snapshot,
                )
                if not cancel_ev.is_set() or getattr(res, "cancelled", False):
                    bridge.export_finished.emit(e_gen, res)
                else:
                    res.cancelled = True
                    bridge.export_finished.emit(e_gen, res)
            except Exception as exc:
                _LOG.exception("Workflow async export failed")
                try:
                    bridge.export_finished.emit(e_gen, exc)
                except RuntimeError:
                    pass

        self._export_pool.start(_FnRunnable(_work))
        return bundle_dir

    def export_workflow_dialog(self):
        """Open shared Export Workflow dialog (PNG, PDF, prompt.md, labels.jsonl, References/Resources)."""
        if not self._workflow_id:
            return None
        from app.services.workflow_export import collect_workflow_file_paths
        from app.ui.workflow_export_dialog import ExportWorkflowDialog

        self.flush_save()
        health_states = self._cached_health_states()
        files = collect_workflow_file_paths(
            self.store,
            self._workflow_id,
            health_states=health_states,
            network_roots=self._net_roots,
        )
        total_bytes = sum(int(f.get("size_bytes") or 0) for f in files if f.get("exists"))
        missing_cnt = sum(1 for f in files if f.get("health") == "missing")
        offline_cnt = sum(1 for f in files if f.get("health") == "offline")
        default_dir = (
            self._get_export_dir()
            if callable(self._get_export_dir)
            else str(Path.cwd() / "output")
        )
        dlg = ExportWorkflowDialog(
            default_name=self._workflow_name,
            default_dir=default_dir,
            file_count=len(files),
            total_bytes=total_bytes,
            missing_count=missing_cnt,
            offline_count=offline_cnt,
            parent=self,
        )
        if not dlg.exec():
            return None
        name, out_dir, include_res = dlg.values()
        if callable(self._on_export_dir_used):
            self._on_export_dir_used(str(out_dir))
        return self.start_async_export(
            bundle_name=name,
            out_dir=out_dir,
            include_resources=include_res,
        )

    def _on_zoom_changed(self, zoom: float) -> None:
        self.zoom_pct_btn.setText(f"{int(round(zoom * 100))}%")
        self._layout_edge_labels()
        self._schedule_minimap_refresh()
        self._emit_status_hint()

    def _on_viewport_changed(self) -> None:
        if not self._workflow_id:
            return
        self._viewport_dirty = True
        self.set_save_state("saving")
        self._save_timer.start()
        self._schedule_minimap_refresh()

    def _emit_status_hint(self, extra: str = "") -> None:
        tool_name = "Pan" if self.pan_btn.isChecked() else "Select"
        pct = int(round(self.view.zoom_level() * 100))
        node_count = len(self._nodes_by_id)
        edge_count = len(self._edges_by_id)
        base = f"{tool_name} · {pct}% · {node_count} node(s) · {edge_count} connection(s)"
        self.status_hint.emit(f"{extra}  ·  {base}" if extra else base)

    def flush_save(self) -> bool:
        self._save_timer.stop()
        self._commit_nudge_undo()
        errors: list[str] = []
        if getattr(self, "file_inspector", None) is not None:
            try:
                self.file_inspector.flush_save()
            except Exception as exc:
                _LOG.exception("Failed to flush file inspector save from workflow canvas")
                errors.append(f"File labels save failed: {exc}")
        errors.extend(self._flush_pending_edge_meta())
        errors.extend(self._flush_pending_node_meta())
        if self._viewport_dirty and self._workflow_id:
            try:
                self.store.save_workflow_viewport(self._workflow_id, self.view.get_viewport_state())
                self._viewport_dirty = False
            except Exception as exc:
                _LOG.exception("Failed to save workflow viewport for %s", self._workflow_id)
                errors.append(f"Viewport save failed: {exc}")
        if self._pending_positions:
            batch = dict(self._pending_positions)
            try:
                self.store.update_workflow_node_positions(batch)
                for k, v in batch.items():
                    if self._pending_positions.get(k) == v:
                        self._pending_positions.pop(k, None)
            except Exception as exc:
                _LOG.exception("Failed to save workflow node positions")
                errors.append(f"Node position save failed: {exc}")
        if self._pending_group_positions:
            gbatch = dict(self._pending_group_positions)
            for gid, (gx, gy) in gbatch.items():
                try:
                    self.store.update_workflow_group(gid, x=gx, y=gy)
                    if self._pending_group_positions.get(gid) == (gx, gy):
                        self._pending_group_positions.pop(gid, None)
                except Exception as exc:
                    _LOG.exception("Failed to save workflow group position for %s", gid)
                    errors.append(f"Group position save failed: {exc}")
        if errors:
            self.set_save_state("error", errors[0])
            return False
        self.set_save_state("saved")
        return True

    def shutdown(self) -> None:
        """Stop all timers, cancel async probes/scans/exports, clear interaction state & wait briefly on pools."""
        self._shutting_down = True
        self._save_timer.stop()
        self._nudge_undo_timer.stop()
        self._minimap_timer.stop()
        self._cancel_async_checks()
        self._export_gen += 1
        self._export_cancel_event.set()
        self._export_running = False
        self.view._clear_interaction_state()
        self._set_search_outside_filter(False)
        self.search_bar.setVisible(False)
        self.search_btn.setChecked(False)
        self.label_popup.setVisible(False)
        self._dismiss_mention_popups()
        if self.file_inspector is not None:
            self.file_inspector.shutdown()
        for pool in (self._health_local_pool, self._health_net_pool, self._reloc_pool, self._export_pool):
            pool.waitForDone(450)

    def close_canvas(self) -> None:
        self._cancel_async_checks()
        self.flush_save()
        self.closed.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape:
            self.handle_escape()
            event.accept()
            return
        # Strict text-input isolation: never intercept typing/editing shortcuts
        focus = QApplication.focusWidget()
        in_text = isinstance(focus, (QLineEdit, QPlainTextEdit, QTextEdit, WorkflowMentionNoteEdit))
        has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)

        # Ctrl+S flushes workflow canvas save immediately (never triggers Inspector export)
        if has_ctrl and not has_shift and not has_alt and key == Qt.Key.Key_S:
            self.flush_save()
            event.accept()
            return

        # Canvas-scoped zoom shortcuts (Ctrl++, Ctrl+=, Ctrl+-, Ctrl+0)
        if has_ctrl and not has_alt and not in_text:
            if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                self.zoom_in()
                event.accept()
                return
            if key == Qt.Key.Key_Minus:
                self.zoom_out()
                event.accept()
                return
            if key == Qt.Key.Key_0:
                self.reset_zoom()
                event.accept()
                return

        # CorelDraw arrow-key node nudging (24px snap on / 4px snap off; Shift = 4x)
        if (
            not in_text
            and not has_ctrl
            and not has_alt
            and key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)
        ):
            step = GRID_SIZE if self._snap_enabled else 4.0
            if has_shift:
                step *= 4.0
            dx = -step if key == Qt.Key.Key_Left else (step if key == Qt.Key.Key_Right else 0.0)
            dy = -step if key == Qt.Key.Key_Up else (step if key == Qt.Key.Key_Down else 0.0)
            if self.nudge_selected(dx, dy) > 0:
                event.accept()
                return

        # Enter quick action on exactly 1 selected node/group
        if (
            not in_text
            and not has_ctrl
            and not has_alt
            and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            if self._trigger_enter_quick_action():
                event.accept()
                return

        if key == Qt.Key.Key_Backspace and not in_text:
            if self.delete_selected_nodes() > 0:
                event.accept()
                return
        if has_ctrl and has_shift and key == Qt.Key.Key_Z and not in_text:
            self.redo()
            event.accept()
            return

        # Dynamic editable workflow shortcuts lookup (fallback to QKeySequence match)
        clean_mods = mods & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.AltModifier
        )
        pressed_seq = QKeySequence(int(clean_mods.value) | int(key)).toString(QKeySequence.SequenceFormat.PortableText).lower()

        def _hit(action_id: str) -> bool:
            target = self._sc(action_id).lower()
            return bool(target) and pressed_seq == target

        if _hit("wf_search"):
            self.open_search()
            event.accept()
            return
        if _hit("wf_auto_arrange"):
            self.auto_arrange()
            event.accept()
            return
        if _hit("wf_undo") and not in_text:
            self.undo()
            event.accept()
            return
        if _hit("wf_redo") and not in_text:
            self.redo()
            event.accept()
            return
        if _hit("wf_select_all") and not in_text:
            self.select_all()
            event.accept()
            return
        if _hit("wf_copy") and not in_text:
            self.copy_selected()
            event.accept()
            return
        if _hit("wf_paste") and not in_text:
            self.paste_from_clipboard()
            event.accept()
            return
        if _hit("wf_duplicate") and not in_text:
            self.duplicate_selected()
            event.accept()
            return
        if _hit("wf_group_sel") and not in_text:
            self.group_selected_dialog()
            event.accept()
            return
        if _hit("wf_delete") and not in_text:
            if self.delete_selected_nodes() > 0:
                event.accept()
                return
        if not in_text:
            if _hit("wf_toggle_minimap"):
                self.toggle_minimap()
                event.accept()
                return
            if _hit("wf_fit_view"):
                self.fit_to_view()
                event.accept()
                return
            if _hit("wf_tool_pan"):
                self._set_tool("pan")
                event.accept()
                return
            if _hit("wf_tool_select"):
                self._set_tool("select")
                event.accept()
                return
        super().keyPressEvent(event)
