"""Step nodes and Sticky Note items for Workflow Canvas Phase 5 (mapping only)."""

from __future__ import annotations

import json
import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsObject

from app.ui.icons import lucide_pixmap
from app.ui.theme import theme_colors
from app.ui.visuals import status_shape_pixmap, status_tooltip

STEP_W = 216.0
STEP_H = 78.0
STICKY_W = 224.0
STICKY_H = 118.0
PORT_HIT_RADIUS = 14.0

# step_kind -> (display_label, lucide_icon_name, default_hex_color, badge_text)
STEP_SPECS: dict[str, tuple[str, str, str, str]] = {
    "design": ("Design", "pencil", "#4FC1FF", "STEP"),
    "approval": ("Approval", "circle-check", "#E5B567", "CHECK"),
    "dai": ("Dai", "crop", "#E2934A", "STEP"),
    "punch": ("Punch", "circle", "#B180D7", "STEP"),
    "sheet": ("Sheet", "layers", "#73C991", "FINAL"),
    "custom": ("Custom Step", "tag", "#9CDCFE", "STEP"),
}

STEP_ORDER = ("design", "approval", "dai", "punch", "sheet", "custom")


def parse_meta(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            d = json.loads(raw)
            if isinstance(d, dict):
                return d
        except (json.JSONDecodeError, TypeError):
            pass
    return {}


class StepNodeItem(QGraphicsObject):
    """Production step node (Design, Approval, Dai, Punch, Sheet, Custom) with ports & attached files."""

    position_changed = Signal(str, float, float)
    geometry_changed = Signal(str)
    context_menu_requested = Signal(str, object)
    edit_requested = Signal(str)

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
        self.node_kind = "step"
        sk = str(node_data.get("step_kind") or "custom").lower()
        self.step_kind = sk if sk in STEP_SPECS else "custom"
        spec_lbl, _spec_ic, spec_col, _badge = STEP_SPECS[self.step_kind]
        self._title = str(node_data.get("title") or spec_lbl)
        self._note = str(node_data.get("note") or "")
        self._color = str(node_data.get("color") or spec_col)
        self._meta = parse_meta(node_data.get("meta_json"))
        self._theme_eff = theme_eff
        self._colors = colors or theme_colors("dark")
        self._hovered = False
        self._hovered_port: str | None = None
        self._snap_port: str | None = None
        self._drop_hover = False
        self._suppress_pos_signal = True

        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setZValue(2.0)
        self.setPos(float(node_data.get("x", 0.0) or 0.0), float(node_data.get("y", 0.0) or 0.0))
        self._refresh_tooltip()
        self._suppress_pos_signal = False

    def title(self) -> str:
        return self._title

    def note(self) -> str:
        return self._note

    def color(self) -> str:
        return self._color

    def meta(self) -> dict[str, Any]:
        return dict(self._meta)

    def attached_files(self) -> list[dict[str, str]]:
        raw = self._meta.get("attached_files")
        if not isinstance(raw, list):
            return []
        return [dict(x) for x in raw if isinstance(x, dict) and (x.get("path") or x.get("name"))]

    def status(self) -> str:
        st = str(self._meta.get("status") or "unlabeled").lower()
        return st if st in ("unlabeled", "in_progress", "done") else "unlabeled"

    def set_meta(
        self,
        *,
        title: str | None = None,
        note: str | None = None,
        color: str | None = None,
        step_kind: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        if title is not None:
            self._title = str(title)
        if note is not None:
            self._note = str(note)
        if color is not None and color.strip():
            self._color = color.strip()
        if step_kind is not None and step_kind.lower() in STEP_SPECS:
            self.step_kind = step_kind.lower()
        if meta is not None:
            self._meta = dict(meta)
        self._refresh_tooltip()
        self.update()

    def set_drop_hover(self, on: bool) -> None:
        if self._drop_hover != on:
            self._drop_hover = on
            self.update()

    def _refresh_tooltip(self) -> None:
        files = self.attached_files()
        parts = [f"{self._title} ({STEP_SPECS[self.step_kind][0]}) · {status_tooltip(self.status())}"]
        if files:
            names = ", ".join(str(f.get("name") or "") for f in files[:4] if f.get("name"))
            if len(files) > 4:
                names += f" (+{len(files) - 4} more)"
            parts.append(f"Attached: {names}")
        if self._note.strip():
            parts.append(f"Note: {self._note.strip().replace(chr(10), ' ')[:140]}")
        parts.append("Double-click to rename, edit note, or attach files")
        self.setToolTip("\n".join(parts))

    def port_local_pos(self, port: str) -> QPointF:
        return QPointF(STEP_W if port == "out" else 0.0, STEP_H / 2.0)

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

    def card_size(self) -> tuple[float, float]:
        return STEP_W, STEP_H

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-16.0, -8.0, STEP_W + 32.0, STEP_H + 16.0)

    def shape(self) -> QPainterPath:  # noqa: N802
        p = QPainterPath()
        p.addRoundedRect(QRectF(0.0, 0.0, STEP_W, STEP_H), 8.0, 8.0)
        p.addEllipse(self.port_local_pos("in"), PORT_HIT_RADIUS, PORT_HIT_RADIUS)
        p.addEllipse(self.port_local_pos("out"), PORT_HIT_RADIUS, PORT_HIT_RADIUS)
        return p

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: N802
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        card_rect = QRectF(0.0, 0.0, STEP_W, STEP_H)
        selected = self.isSelected()
        is_dark = self._theme_eff == "dark"
        spec_lbl, icon_name, _def_col, badge_txt = STEP_SPECS[self.step_kind]
        accent = QColor(self._color)

        c = self._colors
        bg = QColor(c["wf_node_bg"])
        if self._drop_hover:
            border_col = QColor(c["wf_node_hover_border"])
            border_w = 2.4
        elif selected:
            border_col = QColor(c["wf_node_sel_border"])
            border_w = 2.0
        elif self._hovered:
            border_col = accent
            border_w = 1.5
        else:
            border_col = QColor(accent.red(), accent.green(), accent.blue(), 125)
            border_w = 1.1

        shadow_col = QColor(c["wf_node_shadow"])
        shadow_col.setAlpha(68 if is_dark else 26)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow_col)
        painter.drawRoundedRect(card_rect.translated(0.0, 2.0), 8.0, 8.0)

        painter.setBrush(bg)
        painter.setPen(QPen(border_col, border_w))
        painter.drawRoundedRect(card_rect, 8.0, 8.0)

        # Top colour bar
        clip = QPainterPath()
        clip.addRoundedRect(card_rect, 8.0, 8.0)
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(QRectF(0.0, 0.0, STEP_W, 3.5), accent)
        painter.restore()

        # Live status dot badge (top-left, matching file nodes)
        st = self.status()
        badge_pm = status_shape_pixmap(st, size=12, dpr=2.0)
        badge_ring = QColor(c["wf_node_badge_ring"])
        badge_ring.setAlpha(225 if is_dark else 235)
        painter.setBrush(badge_ring)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(4.0, 6.0, 16.0, 16.0))
        painter.drawPixmap(QPointF(6.0, 8.0), badge_pm)

        # Tinted icon tile
        tile = QRectF(12.0, 20.0, 40.0, 40.0)
        painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 46 if is_dark else 34))
        painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 130), 1.0))
        painter.drawRoundedRect(tile, 8.0, 8.0)
        pm = lucide_pixmap(icon_name, color=accent.name(), size=20, dpr=2.0)
        if not pm.isNull():
            painter.drawPixmap(QPointF(tile.center().x() - 10.0, tile.center().y() - 10.0), pm)

        # Title + badge
        text_x = 62.0
        badge_w = 46.0
        title_w = STEP_W - text_x - badge_w - 14.0
        tf = QFont("Segoe UI", 9.5)
        tf.setWeight(QFont.Weight.DemiBold)
        painter.setFont(tf)
        painter.setPen(QColor(self._colors["text_strong"] if selected else self._colors["text"]))
        elided_t = QFontMetrics(tf).elidedText(self._title, Qt.TextElideMode.ElideRight, int(max(40, title_w)))
        painter.drawText(QRectF(text_x, 18.0, max(40, title_w), 22.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_t)

        # Step badge pill (STEP / CHECK / FINAL)
        b_rect = QRectF(STEP_W - badge_w - 10.0, 20.0, badge_w, 17.0)
        painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 38))
        painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 120), 0.9))
        painter.drawRoundedRect(b_rect, 4.0, 4.0)
        bf = QFont("Segoe UI", 6.5)
        bf.setBold(True)
        painter.setFont(bf)
        painter.setPen(accent)
        painter.drawText(b_rect, Qt.AlignmentFlag.AlignCenter, badge_txt)

        # Subtitle: status + attached files count or step hint
        files = self.attached_files()
        st_txt = status_tooltip(self.status())
        sub_txt = (
            f"{st_txt} · {len(files)} file{'s' if len(files) != 1 else ''}"
            if files
            else (f"{st_txt} · approved / changes" if self.step_kind == "approval" else st_txt)
        )
        sf = QFont("Segoe UI", 7)
        painter.setFont(sf)
        painter.setPen(QColor(self._colors["text"] if files else self._colors["muted"]))
        elided_sub = QFontMetrics(sf).elidedText(sub_txt, Qt.TextElideMode.ElideRight, int(STEP_W - text_x - 14.0))
        painter.drawText(QRectF(text_x, 42.0, STEP_W - text_x - 14.0, 18.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_sub)

        # Input/output ports with hover & snap glow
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
                painter.setBrush(QColor(c["wf_port_fill"]))
                painter.setPen(QPen(accent if (selected or self._hovered) else QColor(c["wf_port_border"]), 1.8))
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

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_requested.emit(self.node_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.context_menu_requested.emit(self.node_id, event.screenPos())
        event.accept()


class StickyNodeItem(QGraphicsObject):
    """Warm amber Sticky Note remark card (no ports; editable inline via right details panel)."""

    position_changed = Signal(str, float, float)
    geometry_changed = Signal(str)
    context_menu_requested = Signal(str, object)
    edit_requested = Signal(str)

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
        self.node_kind = "sticky"
        self.step_kind = ""
        self._title = str(node_data.get("title") or "STICKY NOTE")
        self._note = str(node_data.get("note") or "")
        self._theme_eff = theme_eff
        self._colors = colors or theme_colors("dark")
        self._color = str(node_data.get("color") or self._colors["wf_sticky_border"])
        self._meta = parse_meta(node_data.get("meta_json"))
        self._hovered = False
        self._suppress_pos_signal = True

        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setZValue(1.5)
        self.setPos(float(node_data.get("x", 0.0) or 0.0), float(node_data.get("y", 0.0) or 0.0))
        self.setToolTip("Sticky note · Double-click to edit remarks")
        self._suppress_pos_signal = False

    def title(self) -> str:
        return self._title

    def note(self) -> str:
        return self._note

    def color(self) -> str:
        return self._color

    def meta(self) -> dict[str, Any]:
        return dict(self._meta)

    def card_size(self) -> tuple[float, float]:
        return STICKY_W, STICKY_H

    def set_meta(
        self,
        *,
        title: str | None = None,
        note: str | None = None,
        color: str | None = None,
        step_kind: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        if title is not None:
            self._title = str(title)
        if note is not None:
            self._note = str(note)
        if color is not None and color.strip():
            self._color = color.strip()
        if meta is not None:
            self._meta = dict(meta)
        self.update()

    def apply_theme(self, theme_eff: str, colors: dict[str, str]) -> None:
        self._theme_eff = theme_eff
        self._colors = colors
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-4.0, -4.0, STICKY_W + 8.0, STICKY_H + 10.0)

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: N802
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        is_dark = self._theme_eff == "dark"
        selected = self.isSelected()
        accent = QColor(self._color)
        rect = QRectF(0.0, 0.0, STICKY_W, STICKY_H)

        c = self._colors
        bg = QColor(c["wf_sticky_bg"])
        bd = QColor(c["wf_node_sel_border"] if selected else (accent.darker(115) if is_dark else accent))
        shadow_col = QColor(c["wf_node_shadow"])
        shadow_col.setAlpha(62 if is_dark else 24)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow_col)
        painter.drawRoundedRect(rect.translated(0.0, 2.0), 8.0, 8.0)
        painter.setBrush(bg)
        painter.setPen(QPen(bd, 2.0 if selected else 1.2))
        painter.drawRoundedRect(rect, 8.0, 8.0)

        # Header
        hf = QFont("Segoe UI", 7.2)
        hf.setBold(True)
        painter.setFont(hf)
        painter.setPen(accent if is_dark else accent.darker(160))
        hdr = (self._title or "STICKY NOTE").upper()
        painter.drawText(QRectF(12.0, 10.0, STICKY_W - 24.0, 16.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, hdr)

        # Wrapped body text
        bf = QFont("Segoe UI", 8.5)
        painter.setFont(bf)
        painter.setPen(QColor(c["wf_sticky_fg"]))
        body_txt = self._note.strip() or "Double-click to write a remark…"
        if not self._note.strip():
            painter.setPen(QColor(self._colors["muted"]))
        painter.drawText(
            QRectF(12.0, 30.0, STICKY_W - 24.0, STICKY_H - 40.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
            body_txt,
        )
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
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_requested.emit(self.node_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.context_menu_requested.emit(self.node_id, event.screenPos())
        event.accept()


class GroupFrameItem(QGraphicsObject):
    """Named dashed container frame that moves all member nodes together (matches approved layout)."""

    moved_delta = Signal(str, float, float)  # (group_id, dx, dy)
    position_changed = Signal(str, float, float)
    context_menu_requested = Signal(str, object)
    rename_requested = Signal(str)

    def __init__(
        self,
        group_data: dict[str, Any],
        *,
        theme_eff: str = "dark",
        colors: dict[str, str] | None = None,
        parent: QGraphicsItem | None = None,
    ):
        super().__init__(parent)
        self.group_id = str(group_data["id"])
        self._title = str(group_data.get("title") or "Group")
        self._color = str(group_data.get("color") or "#0078D4")
        self._width = max(140.0, float(group_data.get("width", 320.0) or 320.0))
        self._height = max(110.0, float(group_data.get("height", 180.0) or 180.0))
        self._meta = parse_meta(group_data.get("meta_json"))
        self._theme_eff = theme_eff
        self._colors = colors or theme_colors("dark")
        self._hovered = False
        self._suppress_pos_signal = True
        self._last_pos = QPointF(float(group_data.get("x", 0.0) or 0.0), float(group_data.get("y", 0.0) or 0.0))

        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setZValue(-1.0)
        self.setPos(self._last_pos)
        self.setToolTip(f"Group: {self._title} · Drag to move all grouped items together")
        self._suppress_pos_signal = False

    def title(self) -> str:
        return self._title

    def color(self) -> str:
        return self._color

    def size(self) -> tuple[float, float]:
        return self._width, self._height

    def meta(self) -> dict[str, Any]:
        return dict(self._meta)

    def member_ids(self) -> list[str]:
        raw = self._meta.get("node_ids")
        if not isinstance(raw, list):
            return []
        return [str(x) for x in raw if x]

    def set_group_meta(
        self,
        *,
        title: str | None = None,
        color: str | None = None,
        width: float | None = None,
        height: float | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.prepareGeometryChange()
        if title is not None:
            self._title = str(title)
        if color is not None and color.strip():
            self._color = color.strip()
        if width is not None:
            self._width = max(140.0, float(width))
        if height is not None:
            self._height = max(110.0, float(height))
        if meta is not None:
            self._meta = dict(meta)
        self.setToolTip(f"Group: {self._title} · Drag to move all grouped items together")
        self.update()

    def set_pos_silent(self, pos: QPointF) -> None:
        self._suppress_pos_signal = True
        try:
            self._last_pos = QPointF(pos)
            self.setPos(pos)
        finally:
            self._suppress_pos_signal = False

    def apply_theme(self, theme_eff: str, colors: dict[str, str]) -> None:
        self._theme_eff = theme_eff
        self._colors = colors
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-6.0, -6.0, self._width + 12.0, self._height + 12.0)

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: N802
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = QColor(self._color)
        is_dark = self._theme_eff == "dark"
        selected = self.isSelected()
        rect = QRectF(0.0, 0.0, self._width, self._height)

        fill = QColor(accent.red(), accent.green(), accent.blue(), 26 if is_dark else 20)
        pen = QPen(
            QColor(self._colors["wf_group_border"] if selected else accent.name()),
            2.2 if selected else (1.6 if self._hovered else 1.3),
            Qt.PenStyle.DashLine,
        )
        pen.setDashPattern([6.0, 4.0])
        painter.setBrush(fill)
        painter.setPen(pen)
        painter.drawRoundedRect(rect, 12.0, 12.0)

        # Header label inside top-left
        hf = QFont("Segoe UI", 8)
        hf.setBold(True)
        painter.setFont(hf)
        painter.setPen(accent if is_dark else accent.darker(135))
        hdr_txt = f"GROUP: {self._title}"
        elided = QFontMetrics(hf).elidedText(hdr_txt, Qt.TextElideMode.ElideRight, int(max(60, self._width - 28)))
        painter.drawText(
            QRectF(14.0, 8.0, self._width - 28.0, 20.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            elided,
        )
        painter.restore()

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: Any) -> Any:  # noqa: N802
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            new_pos = QPointF(value)
            if not self._suppress_pos_signal:
                dx = new_pos.x() - self._last_pos.x()
                dy = new_pos.y() - self._last_pos.y()
                self._last_pos = new_pos
                if abs(dx) > 1e-4 or abs(dy) > 1e-4:
                    self.moved_delta.emit(self.group_id, dx, dy)
                    self.position_changed.emit(self.group_id, float(new_pos.x()), float(new_pos.y()))
            else:
                self._last_pos = new_pos
        return super().itemChange(change, value)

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
            self.rename_requested.emit(self.group_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.context_menu_requested.emit(self.group_id, event.screenPos())
        event.accept()
