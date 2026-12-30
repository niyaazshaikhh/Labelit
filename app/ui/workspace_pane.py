"""Persistent, multi-workspace panel below the file list.

Layout:
- Left (resizable when expanded, NEVER fully hidden):
  - Expanded: full `WORKSPACES` list with single `+` and `⋯` menu button below.
  - Collapsed: narrow ~50px strip showing workspace initials (W1, T, T1/T2...),
    active one highlighted, hover shows full name, click switches, drop adds
    directly to that workspace, and `+` button below.
  - Single collapse/expand button next to the active workspace title.
  - Right-click on any workspace (expanded or collapsed) shows the same options
    as the `⋯` menu.
- Right (fills all remaining space): wrapping FlowLayout of item cards scrolling
  ONLY up and down (no horizontal scrollbar, drop hint only when empty).
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from typing import Literal

from PySide6.QtCore import (
    QBuffer,
    QEvent,
    QIODevice,
    QMimeData,
    QObject,
    QPoint,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QDrag, QDragEnterEvent, QDragMoveEvent, QDropEvent, QFont, QFontMetrics, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.animations import anim_duration, animate_opacity, animate_splitter_sizes, cancel_animation
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import theme_colors
from app.ui.visuals import (
    ICON_HAS_NOTE,
    ICON_PATH_ONLY,
    ICON_SCREENSHOT,
    ICON_TEMP,
    ICON_WORKSPACE,
    pill_stylesheet,
    status_shape_pixmap,
    status_tooltip,
    step_badge_info,
)
from app.ui.widgets import FlowLayout

LABELIT_PATHS_MIME = "application/x-labelit-paths"
_WS_REORDER_MIME = "application/x-labelit-ws-reorder"
_WS_CARD_REORDER_MIME = "application/x-labelit-ws-card-reorder"
_MAX_WS_NAME_LEN = 64


class _WsCheckSignals(QObject):
    finished = Signal(int, str, str, str)  # (gen, row_id, state, detail)


class _WsItemCheckTask(QRunnable):
    """Off-UI-thread disk existence check for a workspace file reference."""

    def __init__(
        self,
        gen: int,
        row_id: str,
        path_str: str,
        checker,
        cancel_event: threading.Event,
    ):
        super().__init__()
        self.gen = gen
        self.row_id = row_id
        self.path_str = path_str
        self.checker = checker
        self.cancel_event = cancel_event
        self.signals = _WsCheckSignals()

    def run(self) -> None:
        if self.cancel_event.is_set():
            return
        try:
            exists = bool(self.checker(self.path_str))
            if self.cancel_event.is_set():
                return
            if exists:
                self.signals.finished.emit(self.gen, self.row_id, "ok", "")
            else:
                self.signals.finished.emit(self.gen, self.row_id, "missing", f"File not found: {self.path_str}")
        except PermissionError:
            if not self.cancel_event.is_set():
                self.signals.finished.emit(self.gen, self.row_id, "offline", "Access denied or drive locked")
        except OSError as exc:
            if not self.cancel_event.is_set():
                self.signals.finished.emit(self.gen, self.row_id, "offline", str(exc) or "Drive unreachable")


def compute_workspace_initials(workspaces: list[dict]) -> dict[str, str]:
    """Compute short, collision-free initials for each workspace.

    Examples:
    - "Workspace 1" -> "W1"
    - "Temp" -> "T"
    - "Temp" + "Test" -> "T1", "T2"
    - "Summer Highlights" -> "SH"
    """
    bases: list[tuple[str, str]] = []
    for ws in workspaces:
        ws_id = str(ws["id"])
        tokens = re.findall(r"[A-Za-z0-9]+", str(ws.get("name") or ""))
        if not tokens:
            base = "W"
        elif len(tokens) == 1:
            base = tokens[0][0].upper()
        elif tokens[1].isdigit():
            base = (tokens[0][0].upper() + tokens[1])[:3]
        else:
            base = (tokens[0][0] + tokens[1][0]).upper()
        bases.append((ws_id, base))

    counts: dict[str, int] = {}
    for _id, b in bases:
        counts[b] = counts.get(b, 0) + 1

    # Reserve non-colliding labels first so disambiguated ones never clash with them
    used: set[str] = {b for b, c in counts.items() if c == 1}
    out: dict[str, str] = {}
    next_num: dict[str, int] = {}
    for ws_id, b in bases:
        if counts[b] == 1:
            out[ws_id] = b
        else:
            root = b[:1] if b.isdigit() else b.rstrip("0123456789") or b
            n = next_num.get(root, 1)
            while f"{root}{n}" in used:
                n += 1
            label = f"{root}{n}"
            used.add(label)
            next_num[root] = n + 1
            out[ws_id] = label
    return out


def clipboard_image_to_png() -> tuple[bytes, int, int] | None:
    cb = QApplication.clipboard()
    img: QImage = cb.image()
    if img.isNull():
        return None
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not img.save(buf, "PNG"):
        return None
    return bytes(buf.data()), img.width(), img.height()


def extract_drop_paths(mime) -> list[Path]:
    """Extract unique local file paths from either internal drag mime or Windows Explorer URLs."""
    import os

    paths: list[Path] = []
    seen: set[str] = set()
    if mime.hasFormat(LABELIT_PATHS_MIME):
        raw = bytes(mime.data(LABELIT_PATHS_MIME)).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            s = line.strip()
            if s:
                key = os.path.normcase(os.path.normpath(s))
                if key not in seen:
                    seen.add(key)
                    paths.append(Path(s))
    if mime.hasUrls():
        for url in mime.urls():
            if url.isLocalFile():
                local = url.toLocalFile()
                if local:
                    key = os.path.normcase(os.path.normpath(local))
                    if key not in seen:
                        seen.add(key)
                        paths.append(Path(local))
    return paths


def _can_accept_mime(mime) -> bool:
    return bool(mime is not None and (mime.hasFormat(LABELIT_PATHS_MIME) or mime.hasUrls()))


def encode_card_reorder_mime(source_ws_id: str, row_ids: list[str]) -> bytes:
    payload = {"source_ws_id": str(source_ws_id), "row_ids": [str(r) for r in row_ids if r]}
    return json.dumps(payload).encode("utf-8")


def decode_card_reorder_mime(mime) -> tuple[str, list[str]] | None:
    if mime is None or not mime.hasFormat(_WS_CARD_REORDER_MIME):
        return None
    try:
        raw = bytes(mime.data(_WS_CARD_REORDER_MIME)).decode("utf-8", errors="ignore")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        src = str(data.get("source_ws_id") or "")
        rids = [str(r) for r in (data.get("row_ids") or []) if r]
        if not src or not rids:
            return None
        return src, rids
    except Exception:
        return None


def _card_drag_badge_label(title: str, count: int) -> str:
    if count > 1:
        return f"{count} items"
    name = str(title or "Item").strip() or "Item"
    return name if len(name) <= 22 else name[:19] + "…"


def _make_ws_drag_badge_pixmap(label: str) -> QPixmap:
    """Create a crisp translucent count/name pill matching Center Browser drags."""
    f = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
    fm = QFontMetrics(f)
    w = min(220, max(68, fm.horizontalAdvance(label) + 22))
    h = 26
    pm = QPixmap(w, h)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor(4, 57, 94, 232))
    p.setPen(QPen(QColor("#0078D4"), 1.2))
    p.drawRoundedRect(1, 1, w - 2, h - 2, 6, 6)
    p.setFont(f)
    p.setPen(QColor("#FFFFFF"))
    p.drawText(QRect(8, 0, w - 16, h), int(Qt.AlignmentFlag.AlignCenter), label)
    p.end()
    return pm


class _WsInlineRenameEdit(QLineEdit):
    """Inline workspace rename editor strictly isolated from rail shortcuts."""

    commit_requested = Signal()
    cancel_requested = Signal()

    def event(self, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ShortcutOverride:
            k = event.key()
            mods = event.modifiers()
            if k in (
                Qt.Key.Key_Escape,
                Qt.Key.Key_Return,
                Qt.Key.Key_Enter,
                Qt.Key.Key_Backspace,
                Qt.Key.Key_Delete,
                Qt.Key.Key_F2,
                Qt.Key.Key_Space,
            ) or (
                (mods & Qt.KeyboardModifier.ControlModifier)
                and k in (Qt.Key.Key_Z, Qt.Key.Key_A, Qt.Key.Key_C, Qt.Key.Key_X, Qt.Key.Key_V)
            ):
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        k = event.key()
        if k == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
            event.accept()
            return
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.commit_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        if event.reason() in (
            Qt.FocusReason.MouseFocusReason,
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
        ):
            self.cancel_requested.emit()
        super().focusOutEvent(event)


class _WsReorderListWidget(QListWidget):
    """Workspace rail list supporting rail reorder, card transfer, AND file drops onto rows."""

    reordered = Signal(list)  # ordered ws_ids
    files_dropped = Signal(str, list)  # (target_ws_id, list[Path])
    cards_dropped = Signal(str, str, list, bool)  # (target_ws_id, source_ws_id, row_ids, is_copy)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._drag_start_pos: QPoint | None = None
        self._drag_ws_id: str = ""
        self._insert_row: int = -1
        self._drop_target_row: int = -1
        self._drop_action_text: str = ""
        self._drop_is_copy: bool = False
        self._accent_hex: str = "#0078D4"

    def set_accent_color(self, color_hex: str) -> None:
        self._accent_hex = color_hex or "#0078D4"

    def clear_drag_visuals(self) -> None:
        self._insert_row = -1
        self._drop_target_row = -1
        self._drop_action_text = ""
        self._drop_is_copy = False
        self.viewport().update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            it = self.itemAt(pos)
            self._drag_start_pos = pos if it is not None else None
            self._drag_ws_id = str(it.data(Qt.ItemDataRole.UserRole) or "") if it is not None else ""
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if (
            self._drag_start_pos is not None
            and self._drag_ws_id
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._drag_start_pos).manhattanLength() >= 8
        ):
            ws_id = self._drag_ws_id
            self._drag_start_pos = None
            self._drag_ws_id = ""
            mime = QMimeData()
            mime.setData(_WS_REORDER_MIME, ws_id.encode("utf-8"))
            drag = QDrag(self)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.MoveAction)
            self._insert_row = -1
            self.viewport().update()
            return
        super().mouseMoveEvent(event)

    def _compute_insert_row(self, pos: QPoint) -> int:
        for r in range(self.count()):
            vr = self.visualRect(self.model().index(r, 0))
            if pos.y() < vr.center().y():
                return r
        return self.count()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and mime.hasFormat(_WS_REORDER_MIME):
            event.acceptProposedAction()
            return
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            self._update_card_drop_hover(event)
            return
        if _can_accept_mime(mime):
            self._update_file_drop_hover(event)
            return
        super().dragEnterEvent(event)

    def _update_card_drop_hover(self, event) -> None:
        decoded = decode_card_reorder_mime(event.mimeData())
        self._insert_row = -1
        it = self.itemAt(event.position().toPoint())
        if decoded is None or it is None:
            self._drop_target_row = -1
            self._drop_action_text = ""
            self.viewport().update()
            event.ignore()
            return
        src_ws_id, _rids = decoded
        target_id = str(it.data(Qt.ItemDataRole.UserRole) or "")
        if not target_id or target_id == src_ws_id:
            self._drop_target_row = -1
            self._drop_action_text = ""
            self.viewport().update()
            event.ignore()
            return
        is_copy = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        self._drop_target_row = self.row(it)
        self._drop_is_copy = is_copy
        self._drop_action_text = "Copy reference" if is_copy else "Move reference"
        event.setDropAction(Qt.DropAction.CopyAction if is_copy else Qt.DropAction.MoveAction)
        self.viewport().update()
        event.accept()

    def _update_file_drop_hover(self, event) -> None:
        self._insert_row = -1
        it = self.itemAt(event.position().toPoint())
        if it is not None:
            self._drop_target_row = self.row(it)
            self._drop_is_copy = True
            self._drop_action_text = "+ Add"
        else:
            self._drop_target_row = -1
            self._drop_action_text = ""
        self.viewport().update()
        event.acceptProposedAction()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and mime.hasFormat(_WS_REORDER_MIME):
            self._drop_target_row = -1
            self._drop_action_text = ""
            self._insert_row = self._compute_insert_row(event.position().toPoint())
            self.viewport().update()
            event.acceptProposedAction()
            return
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            self._update_card_drop_hover(event)
            return
        if _can_accept_mime(mime):
            self._update_file_drop_hover(event)
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self.clear_drag_visuals()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        pos = event.position().toPoint()
        if mime is not None and mime.hasFormat(_WS_REORDER_MIME):
            src_id = bytes(mime.data(_WS_REORDER_MIME)).decode("utf-8", errors="ignore").strip()
            insert_at = self._compute_insert_row(pos)
            self.clear_drag_visuals()
            ids = [str(self.item(r).data(Qt.ItemDataRole.UserRole) or "") for r in range(self.count())]
            if src_id in ids:
                old_idx = ids.index(src_id)
                ids.pop(old_idx)
                if old_idx < insert_at:
                    insert_at -= 1
                insert_at = max(0, min(len(ids), insert_at))
                ids.insert(insert_at, src_id)
                self.reordered.emit(ids)
            event.acceptProposedAction()
            return
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            decoded = decode_card_reorder_mime(mime)
            is_copy = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            it = self.itemAt(pos)
            self.clear_drag_visuals()
            if decoded is not None and it is not None:
                src_ws_id, row_ids = decoded
                target_id = str(it.data(Qt.ItemDataRole.UserRole) or "")
                if target_id and target_id != src_ws_id:
                    self.cards_dropped.emit(target_id, src_ws_id, row_ids, is_copy)
                    event.setDropAction(Qt.DropAction.CopyAction if is_copy else Qt.DropAction.MoveAction)
                    event.accept()
                    return
            event.ignore()
            return
        if _can_accept_mime(mime):
            paths = extract_drop_paths(mime)
            it = self.itemAt(pos)
            self.clear_drag_visuals()
            if paths and it is not None:
                target_id = str(it.data(Qt.ItemDataRole.UserRole) or "")
                if target_id:
                    self.files_dropped.emit(target_id, paths)
                    event.acceptProposedAction()
                    return
        self.clear_drag_visuals()
        super().dropEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._insert_row >= 0 and self.count() > 0:
            if self._insert_row < self.count():
                vr = self.visualRect(self.model().index(self._insert_row, 0))
                y = vr.top()
            else:
                vr = self.visualRect(self.model().index(self.count() - 1, 0))
                y = vr.bottom()
            p = QPainter(self.viewport())
            p.setPen(QPen(QColor(self._accent_hex), 2))
            p.drawLine(4, y, max(8, self.viewport().width() - 4), y)
            p.end()
        elif 0 <= self._drop_target_row < self.count():
            vr = self.visualRect(self.model().index(self._drop_target_row, 0)).adjusted(2, 1, -2, -1)
            accent = QColor("#3794FF" if self._drop_is_copy else self._accent_hex)
            fill = QColor(accent)
            fill.setAlpha(38)
            p = QPainter(self.viewport())
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(vr, fill)
            p.setPen(QPen(accent, 2))
            p.drawRoundedRect(vr, 4, 4)
            if self._drop_action_text:
                f = QFont("Segoe UI", 7, QFont.Weight.DemiBold)
                fm = QFontMetrics(f)
                pw = min(vr.width() - 8, fm.horizontalAdvance(self._drop_action_text) + 12)
                ph = max(14, min(18, vr.height() - 6))
                pr = QRect(vr.right() - pw - 4, vr.center().y() - ph // 2, pw, ph)
                p.setBrush(QColor(4, 57, 94, 238))
                p.setPen(QPen(accent, 1))
                p.drawRoundedRect(pr, 4, 4)
                p.setFont(f)
                p.setPen(QColor("#FFFFFF"))
                p.drawText(pr, int(Qt.AlignmentFlag.AlignCenter), self._drop_action_text)
            p.end()


class _WsInitialsTile(QFrame):
    """Compact initials tile shown in the collapsed workspace strip."""

    clicked = Signal(str)  # ws_id
    context_requested = Signal(str, QPoint)  # (ws_id, global_pos)
    files_dropped = Signal(str, list)  # (ws_id, list[Path])
    cards_dropped = Signal(str, str, list, bool)  # (target_ws_id, source_ws_id, row_ids, is_copy)

    def __init__(
        self,
        *,
        ws_id: str,
        initials: str,
        tooltip: str,
        active: bool,
        is_temp: bool,
        count: int = 0,
        colors: dict[str, str] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.ws_id = ws_id
        self._initials = initials
        self._active = active
        self._is_temp = is_temp
        self._count = int(count or 0)
        self._colors = dict(colors or {})
        self._base_tooltip = tooltip
        self._drop_cue = ""
        self._base_obj = (
            "wsInitTileActive" if active else ("wsInitTileTemp" if is_temp else "wsInitTile")
        )
        self.setObjectName(self._base_obj)
        self.setFixedSize(34, 34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptDrops(True)
        self.setToolTip(tooltip)

    def drop_cue(self) -> str:
        return self._drop_cue

    def _set_drop_highlight(self, on: bool, cue: str = "") -> None:
        self._drop_cue = cue if on else ""
        self.setObjectName("wsInitTileDrop" if on else self._base_obj)
        self.setToolTip(f"{self._base_tooltip}\n{cue}" if (on and cue) else self._base_tooltip)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def clear_drag_visuals(self) -> None:
        self._set_drop_highlight(False)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.ws_id)
        super().mousePressEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.context_requested.emit(self.ws_id, event.globalPos())
        event.accept()

    def _handle_card_drag_hover(self, event) -> None:
        decoded = decode_card_reorder_mime(event.mimeData())
        if decoded is None:
            self.clear_drag_visuals()
            event.ignore()
            return
        src_ws_id, _rids = decoded
        if src_ws_id == self.ws_id:
            self.clear_drag_visuals()
            event.ignore()
            return
        is_copy = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        cue = "Copy reference" if is_copy else "Move reference"
        self._set_drop_highlight(True, cue)
        event.setDropAction(Qt.DropAction.CopyAction if is_copy else Qt.DropAction.MoveAction)
        event.accept()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            self._handle_card_drag_hover(event)
            return
        if _can_accept_mime(mime):
            self._set_drop_highlight(True, "+ Add reference")
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            self._handle_card_drag_hover(event)
            return
        if _can_accept_mime(mime):
            self._set_drop_highlight(True, "+ Add reference")
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self.clear_drag_visuals()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            decoded = decode_card_reorder_mime(mime)
            is_copy = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            self.clear_drag_visuals()
            if decoded is not None:
                src_ws_id, row_ids = decoded
                if src_ws_id != self.ws_id:
                    self.cards_dropped.emit(self.ws_id, src_ws_id, row_ids, is_copy)
                    event.setDropAction(Qt.DropAction.CopyAction if is_copy else Qt.DropAction.MoveAction)
                    event.accept()
                    return
            event.ignore()
            return
        self.clear_drag_visuals()
        paths = extract_drop_paths(mime)
        if paths:
            self.files_dropped.emit(self.ws_id, paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        if self._active:
            fg = QColor("#FFFFFF")
        elif self._is_temp:
            fg = QColor(self._colors.get("unsaved_fg", "#CCA700"))
        else:
            fg = QColor(self._colors.get("text", "#CCCCCC"))
        f_init = QFont("Segoe UI", 8, QFont.Weight.Bold)
        f_init.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.25)
        has_badge = bool(self._drop_cue) or (self._count > 0 and not self._active)
        text_rect = self.rect().adjusted(0, 3, -2, 0) if has_badge else self.rect()
        p.setFont(f_init)
        p.setPen(fg)
        p.drawText(text_rect, int(Qt.AlignmentFlag.AlignCenter), self._initials)
        if self._drop_cue:
            badge = "+" if "Add" in self._drop_cue else ("C" if "Copy" in self._drop_cue else "M")
            col = QColor("#3794FF" if badge == "C" else self._colors.get("primary", "#0078D4"))
            p.setBrush(col)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(self.width() - 12, 1, 11, 11)
            p.setFont(QFont("Segoe UI", 6, QFont.Weight.Bold))
            p.setPen(QColor("#FFFFFF"))
            p.drawText(QRect(self.width() - 12, 1, 11, 11), int(Qt.AlignmentFlag.AlignCenter), badge)
        elif self._count > 0 and not self._active:
            badge_txt = str(self._count) if self._count < 100 else "99+"
            fb = QFont("Segoe UI", 6, QFont.Weight.Bold)
            p.setFont(fb)
            fm = QFontMetrics(fb)
            bw = max(12, fm.horizontalAdvance(badge_txt) + 5)
            bh = 12
            br = QRect(self.width() - bw, 0, bw, bh)
            bg = QColor(self._colors.get("ws_rail_bg", "#181818"))
            p.setBrush(bg)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(br.adjusted(-1, -1, 1, 1), 6, 6)
            p.setBrush(QColor(self._colors.get("primary", "#0078D4")))
            p.drawRoundedRect(br, 6, 6)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(br, int(Qt.AlignmentFlag.AlignCenter), badge_txt)
        p.end()


class _WorkflowSummaryCard(QFrame):
    """Virtual pinned first-slot card representing a non-empty workspace Workflow Canvas."""

    clicked = Signal()

    def __init__(
        self,
        *,
        node_count: int,
        edge_count: int,
        workflow_count: int = 1,
        scale: float = 1.0,
        colors: dict[str, str] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._colors = dict(colors or theme_colors("dark"))
        s = max(0.6, min(1.8, float(scale)))
        card_w = max(100, int(round(148 * s)))
        card_h = max(96, int(round(124 * s)))
        tile_w = card_w - 12
        tile_h = max(44, int(round(66 * s)))
        self.setObjectName("wsWorkflowCard")
        self.setFixedSize(card_w, card_h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(
            f"Workflow — {node_count} node{'s' if node_count != 1 else ''}"
            f" · {edge_count} link{'s' if edge_count != 1 else ''}\n"
            "Click to open Workflow Canvas. Reference in notes with @Workflow."
        )
        self.setAccessibleName(f"Workflow ({node_count} nodes, {edge_count} links)")
        c = self._colors
        self.setStyleSheet(
            f"QFrame#wsWorkflowCard {{ background-color: {c['ws_card_bg']}; "
            f"border: 1px solid {c['insp_chip_border']}; border-radius: 7px; }}"
            f"QFrame#wsWorkflowCard:hover {{ background-color: {c['ws_card_hover']}; "
            f"border: 1px solid {c['primary']}; }}"
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(5, 5, 5, 5)
        lay.setSpacing(3)

        thumb = QLabel()
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.setFixedSize(tile_w, tile_h)
        thumb.setStyleSheet(
            f"background-color: {c['insp_chip_bg']}; "
            f"border: 1px solid {c['insp_chip_border']}; border-radius: 5px;"
        )
        ico_sz = max(20, min(32, int(round(26 * s))))
        thumb.setPixmap(lucide_pixmap("workflow", color=c["link_fg"], size=ico_sz))
        lay.addWidget(thumb)

        name_lbl = QLabel("Workflow")
        name_lbl.setStyleSheet(
            f"color: {c['text_strong']}; font-size: 8pt; font-weight: 600; "
            "background: transparent; border: none;"
        )
        lay.addWidget(name_lbl)

        parts = [f"{node_count} node{'s' if node_count != 1 else ''}"]
        if edge_count > 0:
            parts.append(f"{edge_count} link{'s' if edge_count != 1 else ''}")
        if workflow_count > 1:
            parts.append(f"{workflow_count} boards")
        sub_lbl = QLabel(" · ".join(parts))
        sub_lbl.setStyleSheet(
            f"color: {c['muted']}; font-size: 7pt; background: transparent; border: none;"
        )
        lay.addWidget(sub_lbl)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _WorkspaceCard(QFrame):
    clicked = Signal(str, str, str, object)  # (row_id, item_type, item_id, Qt.KeyboardModifiers)
    double_clicked = Signal(str, str, str)  # open image/screenshot editor
    remove_clicked = Signal(str)
    kind_icon_clicked = Signal(str, str, str)  # (row_id, item_type, item_id)
    locate_clicked = Signal(str, str)  # (row_id, item_id)
    retry_check_clicked = Signal(str)  # (row_id)
    context_menu_requested = Signal(str, str, str, object)  # (row_id, item_type, item_id, global_pos)

    def __init__(
        self,
        *,
        workspace_id: str,
        item_type: str,
        item_id: str,
        title: str,
        subtitle: str = "",
        source_tooltip: str = "",
        pixmap: QPixmap | None,
        has_real_preview: bool = False,
        fallback_text: str = "",
        selected: bool = False,
        note_preview: str = "",
        status: str = "unlabeled",
        mark_count: int = 0,
        step_label: str = "",
        scale: float = 1.0,
        colors: dict[str, str] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.workspace_id = workspace_id
        self.item_type = item_type
        self.item_id = item_id
        self._colors = dict(colors or theme_colors("dark"))
        self._has_real_preview = bool(has_real_preview)
        self._kb_focused = False
        self._health_state = "ok"
        self._health_detail = ""
        self._base_source_tooltip = source_tooltip
        self._drag_start_pos: QPoint | None = None
        self._drag_paths_provider = None
        self._drag_payload_provider = None
        self._drag_finished_cb = None
        s = max(0.6, min(1.8, float(scale)))
        card_w = max(100, int(round(148 * s)))
        card_h = max(96, int(round(124 * s)))
        tile_w = card_w - 12
        tile_h = max(44, int(round(66 * s)))
        self._pix_box = QSize(max(32, tile_w - 10), max(28, tile_h - 8))
        self.setObjectName("wsCardSelected" if selected else "wsCard")
        self.setFixedSize(card_w, card_h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(5, 5, 5, 5)
        lay.setSpacing(3)

        self.thumb = QLabel()
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb.setFixedSize(tile_w, tile_h)
        self.thumb.setStyleSheet(
            f"background-color: {self._colors['ws_thumb_bg']}; "
            f"border: 1px solid {self._colors['ws_thumb_border']}; border-radius: 5px;"
        )
        self.set_preview_pixmap(pixmap, fallback_text, has_real_preview=has_real_preview)
        lay.addWidget(self.thumb)

        # Top-left status shape dot overlaid on preview tile (files & screenshots; never colour alone)
        self.st_dot = QLabel(self.thumb)
        self.st_dot.setPixmap(status_shape_pixmap(status, size=12))
        self.st_dot.setFixedSize(18, 18)
        self.st_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.st_dot.move(3, 3)
        self.st_dot.setStyleSheet("background: rgba(24,24,24,0.78); border-radius: 9px; border: none;")
        self.st_dot.setToolTip(f"Status: {status_tooltip(status)}")

        # Top-right softened X remove icon overlaid on preview tile (0.30 rest -> 0.85 card hover -> 1.0 btn hover)
        self.rem_btn = QPushButton(self.thumb)
        self.rem_btn.setObjectName("cardRemoveBtn")
        self.rem_btn.setIcon(lucide_icon("x", size=11, color=self._colors["ws_remove_fg"]))
        self.rem_btn.setFixedSize(18, 18)
        self.rem_btn.move(max(22, tile_w - 21), 3)
        self.rem_btn.setToolTip("Remove reference from workspace (original file stays on disk)")
        self._rem_opacity = QGraphicsOpacityEffect(self.rem_btn)
        self._rem_opacity.setOpacity(0.30)
        self.rem_btn.setGraphicsEffect(self._rem_opacity)
        self.rem_btn.installEventFilter(self)
        self.rem_btn.clicked.connect(lambda: self.remove_clicked.emit(self.workspace_id))

        # Phase 5: Health status pill ("Missing" / "Offline" / "Image missing") + quick Locate/Retry
        self.health_badge = QLabel(self.thumb)
        self.health_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.health_badge.setFixedHeight(16)
        self.health_badge.move(3, max(20, tile_h - 19))
        self.health_badge.hide()

        self.health_action_btn = QPushButton(self.thumb)
        self.health_action_btn.setObjectName("smallSideBtn")
        self.health_action_btn.setFixedHeight(16)
        self.health_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.health_action_btn.setStyleSheet(
            "QPushButton { background-color: rgba(24,24,24,0.92); color: #FFFFFF; "
            "border: 1px solid #0078D4; border-radius: 3px; font-size: 6.5pt; "
            "font-weight: 600; padding: 0px 4px; min-height: 14px; max-height: 16px; }"
            "QPushButton:hover { background-color: #0078D4; }"
        )
        self.health_action_btn.clicked.connect(self._on_health_action_clicked)
        self.health_action_btn.hide()

        # Uniform 2-line elided filename box across every card
        self.name_lbl = QLabel(title)
        self.name_lbl.setWordWrap(True)
        self.name_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.name_lbl.setStyleSheet(f"font-weight: 600; font-size: 8.2pt; color: {self._colors['text']}; border: none; background: transparent;")
        self.name_lbl.setFixedHeight(28)
        self.name_lbl.setToolTip(f"{title}\n{subtitle}" if subtitle else title)
        lay.addWidget(self.name_lbl)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(4)

        # Compact visual badges with explicit source tooltips (W5)
        self.kind_icon = QLabel()
        self.kind_icon.setCursor(Qt.CursorShape.PointingHandCursor)
        if item_type == "file":
            self.kind_icon.setPixmap(lucide_pixmap(ICON_PATH_ONLY, color="#8B8B8B", size=12))
            self.kind_icon.setToolTip(
                source_tooltip or (f"Show in Labelit Browser: {subtitle}" if subtitle else "Show in Labelit Browser")
            )
            self.kind_icon.setStyleSheet(
                "QLabel { background: transparent; border-radius: 3px; }"
                "QLabel:hover { background: rgba(255, 255, 255, 0.14); }"
            )
        else:
            self.kind_icon.setPixmap(lucide_pixmap(ICON_SCREENSHOT, color="#4FC1FF", size=12))
            self.kind_icon.setToolTip(
                source_tooltip or "Workspace capture — unlinked (click to preview)"
            )
            self.kind_icon.setStyleSheet(
                "QLabel { background: transparent; border-radius: 3px; }"
                "QLabel:hover { background: rgba(79, 193, 255, 0.16); }"
            )
        self.kind_icon.setFixedSize(16, 15)
        self.kind_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.kind_icon.installEventFilter(self)
        bottom.addWidget(self.kind_icon)

        step_info = step_badge_info(step_label)
        if step_info is not None:
            code, full_lbl, col_hex = step_info
            sb = QLabel(code)
            sb.setStyleSheet(pill_stylesheet(col_hex, font_pt=6.5))
            sb.setFixedHeight(15)
            sb.setToolTip(f"Step: {full_lbl}")
            bottom.addWidget(sb)

        if mark_count > 0:
            mb = QLabel(f"✎ {mark_count}")
            mb.setStyleSheet(pill_stylesheet("#0078D4", font_pt=6.5))
            mb.setFixedHeight(15)
            mb.setToolTip(f"{mark_count} annotation mark{'s' if mark_count != 1 else ''} (double-click to edit)")
            bottom.addWidget(mb)

        bottom.addStretch(1)

        self.note_icon: QLabel | None = None
        if note_preview:
            self.note_icon = QLabel()
            self.note_icon.setPixmap(lucide_pixmap(ICON_HAS_NOTE, color="#4FC1FF", size=12))
            self.note_icon.setToolTip(f"Item note: {note_preview}")
            self.note_icon.setFixedSize(14, 14)
            self.note_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bottom.addWidget(self.note_icon)

        lay.addLayout(bottom)

    def set_preview_pixmap(
        self,
        pixmap: QPixmap | None,
        fallback_text: str = "",
        *,
        has_real_preview: bool | None = None,
    ) -> None:
        if has_real_preview is not None:
            self._has_real_preview = bool(has_real_preview)
        if pixmap is not None and not pixmap.isNull():
            if self._has_real_preview:
                target = self._pix_box
            else:
                cap = max(28, min(48, min(self._pix_box.width(), self._pix_box.height())))
                target = QSize(cap, cap)
            self.thumb.setPixmap(
                pixmap.scaled(
                    target,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            self.thumb.setText("")
        else:
            self.thumb.clear()
            self.thumb.setText(fallback_text or "Missing")
            self.thumb.setObjectName("mutedLabel")

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if obj is getattr(self, "rem_btn", None):
            if event.type() == QEvent.Type.Enter:
                self._rem_opacity.setOpacity(1.0)
            elif event.type() == QEvent.Type.Leave:
                self._rem_opacity.setOpacity(0.85 if self.underMouse() else 0.30)
        elif obj is getattr(self, "kind_icon", None):
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.kind_icon_clicked.emit(self.workspace_id, self.item_type, self.item_id)
                return True
        return super().eventFilter(obj, event)

    def enterEvent(self, event) -> None:  # noqa: N802
        if hasattr(self, "_rem_opacity"):
            self._rem_opacity.setOpacity(0.85)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if hasattr(self, "_rem_opacity"):
            self._rem_opacity.setOpacity(0.30)
        super().leaveEvent(event)

    def set_selected(self, selected: bool) -> None:
        target = "wsCardSelected" if selected else "wsCard"
        if self.objectName() != target:
            self.setObjectName(target)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def set_kb_focused(self, focused: bool) -> None:
        val = bool(focused)
        if self._kb_focused != val:
            self._kb_focused = val
            self.update()

    def health_state(self) -> str:
        return self._health_state

    def _on_health_action_clicked(self) -> None:
        if self._health_state == "missing":
            self.locate_clicked.emit(self.workspace_id, self.item_id)
        elif self._health_state == "offline":
            self.retry_check_clicked.emit(self.workspace_id)

    def set_health_state(self, state: str, detail: str = "") -> None:
        st = state if state in ("ok", "missing", "offline", "img_missing") else "ok"
        self._health_state = st
        self._health_detail = detail or ""
        tile_w = self.thumb.width()
        tile_h = self.thumb.height()
        if st == "ok":
            self.health_badge.hide()
            self.health_action_btn.hide()
            self.setWindowOpacity(1.0)
            self.thumb.setStyleSheet(
                f"background-color: {self._colors['ws_thumb_bg']}; "
                f"border: 1px solid {self._colors['ws_thumb_border']}; border-radius: 5px;"
            )
            self.name_lbl.setStyleSheet(
                f"font-weight: 600; font-size: 8.2pt; color: {self._colors['text']}; border: none; background: transparent;"
            )
            return
        if st == "missing":
            self.health_badge.setText("Missing")
            self.health_badge.setStyleSheet(
                "background-color: rgba(120, 65, 10, 0.92); color: #FDE68A; "
                "border: 1px solid #D97706; border-radius: 3px; font-size: 6.5pt; "
                "font-weight: 700; padding: 0px 4px;"
            )
            self.health_badge.setToolTip(detail or "File was moved or deleted on disk. Click Locate… to relink.")
            self.health_badge.adjustSize()
            self.health_badge.setFixedHeight(16)
            self.health_badge.move(3, max(20, tile_h - 19))
            self.health_badge.raise_()
            self.health_badge.show()

            self.health_action_btn.setText("Locate…")
            self.health_action_btn.setToolTip("Locate moved file and relink reference (originals untouched)")
            self.health_action_btn.adjustSize()
            bw = max(44, self.health_action_btn.sizeHint().width() + 2)
            self.health_action_btn.setFixedSize(bw, 16)
            self.health_action_btn.move(max(4, tile_w - bw - 3), max(20, tile_h - 19))
            self.health_action_btn.raise_()
            self.health_action_btn.show()
            self.thumb.setStyleSheet(
                f"background-color: {self._colors['ws_thumb_bg']}; "
                "border: 1px solid #D97706; border-radius: 5px;"
            )
            self.name_lbl.setStyleSheet(
                "font-weight: 600; font-size: 8.2pt; color: #D4B483; border: none; background: transparent;"
            )
        elif st == "offline":
            self.health_badge.setText("Offline")
            self.health_badge.setStyleSheet(
                "background-color: rgba(52, 46, 38, 0.94); color: #E0B060; "
                "border: 1px solid #8A6D3B; border-radius: 3px; font-size: 6.5pt; "
                "font-weight: 700; padding: 0px 4px;"
            )
            self.health_badge.setToolTip(detail or "Network drive unreachable or timed out. Click Retry.")
            self.health_badge.adjustSize()
            self.health_badge.setFixedHeight(16)
            self.health_badge.move(3, max(20, tile_h - 19))
            self.health_badge.raise_()
            self.health_badge.show()

            self.health_action_btn.setText("Retry")
            self.health_action_btn.setToolTip("Retry checking this drive reference")
            self.health_action_btn.adjustSize()
            bw = max(36, self.health_action_btn.sizeHint().width() + 2)
            self.health_action_btn.setFixedSize(bw, 16)
            self.health_action_btn.move(max(4, tile_w - bw - 3), max(20, tile_h - 19))
            self.health_action_btn.raise_()
            self.health_action_btn.show()
            self.thumb.setStyleSheet(
                f"background-color: {self._colors['ws_thumb_bg']}; "
                "border: 1px solid #8A6D3B; border-radius: 5px;"
            )
            self.name_lbl.setStyleSheet(
                "font-weight: 600; font-size: 8.2pt; color: #B8AD9E; border: none; background: transparent;"
            )
        else:  # img_missing
            self.health_badge.setText("Image missing")
            self.health_badge.setStyleSheet(
                "background-color: rgba(120, 65, 10, 0.92); color: #FDE68A; "
                "border: 1px solid #D97706; border-radius: 3px; font-size: 6.5pt; "
                "font-weight: 700; padding: 0px 4px;"
            )
            self.health_badge.setToolTip(detail or "Backing screenshot media file is missing.")
            self.health_badge.adjustSize()
            self.health_badge.setFixedHeight(16)
            self.health_badge.move(3, max(20, tile_h - 19))
            self.health_badge.raise_()
            self.health_badge.show()
            self.health_action_btn.hide()
            self.thumb.setStyleSheet(
                f"background-color: {self._colors['ws_thumb_bg']}; "
                "border: 1px solid #D97706; border-radius: 5px;"
            )

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._kb_focused:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            is_sel = self.objectName() == "wsCardSelected"
            ring_col = QColor("#E6F2FB" if is_sel else self._colors["ws_card_focus_ring"])
            pen = QPen(ring_col, 1)
            if is_sel:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(self.rect().adjusted(2, 2, -3, -3), 4, 4)
            painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            hit = self.childAt(pos)
            if hit is not None and (
                hit is getattr(self, "rem_btn", None)
                or hit is getattr(self, "kind_icon", None)
                or hit is getattr(self, "health_action_btn", None)
                or (getattr(self, "rem_btn", None) is not None and self.rem_btn.isAncestorOf(hit))
                or (getattr(self, "health_action_btn", None) is not None and self.health_action_btn.isAncestorOf(hit))
            ):
                self._drag_start_pos = None
                return
            self._drag_start_pos = pos
            self.clicked.emit(self.workspace_id, self.item_type, self.item_id, event.modifiers())
            event.accept()
            return
        elif event.button() == Qt.MouseButton.RightButton:
            self.context_menu_requested.emit(
                self.workspace_id, self.item_type, self.item_id, event.globalPosition().toPoint()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if (
            self._drag_start_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._drag_start_pos).manhattanLength() >= 8
        ):
            self._drag_start_pos = None
            mime: QMimeData | None = None
            badge_lbl = ""
            if callable(self._drag_payload_provider):
                mime, badge_lbl = self._drag_payload_provider(self.workspace_id)
            elif self.item_type == "file" and callable(self._drag_paths_provider):
                paths = [str(p) for p in self._drag_paths_provider(self.workspace_id) if p]
                if paths:
                    mime = QMimeData()
                    mime.setData(LABELIT_PATHS_MIME, "\n".join(paths).encode("utf-8"))
                    mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
                    badge_lbl = _card_drag_badge_label(Path(paths[0]).name, len(paths))
            if mime is not None:
                drag = QDrag(self)
                drag.setMimeData(mime)
                drag.setPixmap(_make_ws_drag_badge_pixmap(badge_lbl or "1 item"))
                drag.setHotSpot(QPoint(16, 13))
                try:
                    drag.exec(
                        Qt.DropAction.CopyAction | Qt.DropAction.MoveAction | Qt.DropAction.LinkAction,
                        Qt.DropAction.MoveAction,
                    )
                finally:
                    if callable(self._drag_finished_cb):
                        self._drag_finished_cb()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_start_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.workspace_id, self.item_type, self.item_id)
        super().mouseDoubleClickEvent(event)


class WorkspacePane(QWidget):
    """Multi-workspace panel with collapsible initials strip and vertical-scroll card grid."""

    item_selected = Signal(str, str)  # (item_type: 'file'|'screenshot', item_id)
    item_edit_requested = Signal(str, str)  # (item_type, item_id)
    item_note_requested = Signal(str, str)  # (item_type, item_id)
    quick_preview_requested = Signal(str)  # (row_id)
    reveal_in_browser_requested = Signal(str)  # (resolved disk path)
    workspace_changed = Signal()
    active_workspace_changed = Signal(str)  # workspace id
    sidebar_state_changed = Signal(bool, int)  # (expanded, width)
    workflow_requested = Signal()
    status_message = Signal(str)

    def __init__(
        self,
        store: DataStore,
        media_dir: Path,
        thumbnails: ThumbnailService,
        get_selected_explorer_paths,
        *,
        initial_workspace_id: str = "",
        sidebar_visible: bool = False,
        sidebar_width: int = 215,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("workspacePanel")
        self.setAcceptDrops(True)
        self.store = store
        self.media_dir = media_dir
        self.thumbnails = thumbnails
        self.thumbnails.thumbnail_ready.connect(self._on_thumbnail_ready)
        self._cards_by_path: dict[str, _WorkspaceCard] = {}
        self._cards_by_row_id: dict[str, _WorkspaceCard] = {}
        self._shot_pix_cache: dict[tuple[str, int, int], QPixmap] = {}
        self._pending_fade_in_ids: set[str] = set()
        self._thumb_scale: float = 1.0
        self._colors: dict[str, str] = dict(theme_colors("dark"))
        self._ws_rename_edit: _WsInlineRenameEdit | None = None
        self._ws_rename_id: str = ""
        self.get_selected_explorer_paths = get_selected_explorer_paths
        self._selected_row_ids: set[str] = set()
        self._selection_order: list[str] = []
        self._selection_anchor_id: str = ""
        self._focused_row_id: str = ""
        self._tray_drop_active: bool = False
        self._card_insert_index: int = -1
        self._deleted_stack: list[dict] = []
        # Phase 5: async health checks, filter, and non-destructive display sort
        self._sort_mode: str = "manual"  # manual | name | type | status | added
        self._filter_text: str = ""
        self._item_health: dict[str, tuple[str, str]] = {}
        self._check_gen: int = 0
        self._check_cancel = threading.Event()
        self._check_local_pool = QThreadPool(self)
        self._check_local_pool.setMaxThreadCount(4)
        self._check_net_pool = QThreadPool(self)
        self._check_net_pool.setMaxThreadCount(2)
        self._check_timers: dict[str, QTimer] = {}
        self._check_timeout_local_ms: int = 3000
        self._check_timeout_net_ms: int = 6000
        self._exists_checker = lambda p: Path(p).exists()
        self._network_roots_cache: set[str] | None = None
        self._closing: bool = False
        self._syncing_list: bool = False
        self._saved_sidebar_width: int = max(200, int(sidebar_width or 215))
        self._sidebar_expanded: bool = bool(sidebar_visible)
        self._banner_full_msg: str = ""
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self._hide_undo_banner)

        if initial_workspace_id and self.store.get_workspace(initial_workspace_id) is not None:
            self.store.set_active_workspace(initial_workspace_id)
        self._active_ws_id: str = self.store.get_active_workspace_id()

        self._build_ui()
        self.set_sidebar_visible(self._sidebar_expanded)
        self._enable_drop_recursively(self)
        self.refresh()

    def _enable_drop_recursively(self, widget: QWidget) -> None:
        # Initials tiles manage their own target-specific drop handling
        if isinstance(widget, _WsInitialsTile):
            return
        widget.setAcceptDrops(True)
        widget.installEventFilter(self)
        for child in widget.findChildren(QWidget):
            if isinstance(child, _WsInitialsTile):
                continue
            child.setAcceptDrops(True)
            child.installEventFilter(self)

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if obj is getattr(self, "ws_list", None):
            if etype == QEvent.Type.ShortcutOverride:
                key = event.key()
                mods = event.modifiers()
                has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
                has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                if key in (Qt.Key.Key_F2, Qt.Key.Key_Delete, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Menu):
                    event.accept()
                    return True
                if key == Qt.Key.Key_F10 and has_shift:
                    event.accept()
                    return True
                if key == Qt.Key.Key_N and has_ctrl and has_shift:
                    event.accept()
                    return True
            elif etype == QEvent.Type.KeyPress:
                key = event.key()
                mods = event.modifiers()
                has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
                has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                cur_it = self.ws_list.currentItem()
                cur_id = str(cur_it.data(Qt.ItemDataRole.UserRole) or "") if cur_it is not None else self.active_workspace_id()
                if key == Qt.Key.Key_F2 and not has_ctrl:
                    self.begin_ws_inline_rename(cur_id)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not has_ctrl:
                    if cur_id:
                        self.switch_workspace(cur_id)
                    return True
                if key == Qt.Key.Key_Delete and not has_ctrl:
                    self.delete_workspace_with_confirm(cur_id)
                    return True
                if key == Qt.Key.Key_N and has_ctrl and has_shift:
                    self.create_new_workspace_inline(is_temp=False)
                    return True
                if (key == Qt.Key.Key_F10 and has_shift) or key == Qt.Key.Key_Menu:
                    if cur_it is not None:
                        vr = self.ws_list.visualItemRect(cur_it)
                        gpos = self.ws_list.viewport().mapToGlobal(vr.center())
                    else:
                        gpos = self.ws_list.viewport().mapToGlobal(QPoint(16, 16))
                    self._show_ws_menu_at(cur_id, gpos)
                    return True
        if obj in (getattr(self, "cards_holder", None), getattr(self, "cards_scroll", None)):
            if etype == QEvent.Type.FocusIn:
                if not self._focused_row_id and self._selection_order:
                    if self._selection_anchor_id in self._selection_order:
                        self._focused_row_id = self._selection_anchor_id
                    else:
                        self._focused_row_id = self._selection_order[0]
                self._sync_card_selection_visuals()
            elif etype == QEvent.Type.FocusOut:
                self._sync_card_selection_visuals()
            elif etype == QEvent.Type.ShortcutOverride:
                key = event.key()
                mods = event.modifiers()
                has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
                has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
                if not has_alt and key in (
                    Qt.Key.Key_Left,
                    Qt.Key.Key_Right,
                    Qt.Key.Key_Up,
                    Qt.Key.Key_Down,
                    Qt.Key.Key_Home,
                    Qt.Key.Key_End,
                    Qt.Key.Key_Space,
                    Qt.Key.Key_Return,
                    Qt.Key.Key_Enter,
                    Qt.Key.Key_Delete,
                    Qt.Key.Key_Backspace,
                ):
                    event.accept()
                    return True
                if has_ctrl and not has_alt:
                    if key == Qt.Key.Key_A and not has_shift:
                        event.accept()
                        return True
                    if key == Qt.Key.Key_F and not has_shift:
                        event.accept()
                        return True
                    if key == Qt.Key.Key_C and has_shift:
                        event.accept()
                        return True
                    if key == Qt.Key.Key_Z and not has_shift:
                        event.accept()
                        return True
                if not has_alt and ((key == Qt.Key.Key_F10 and has_shift) or (key == Qt.Key.Key_Menu and not has_ctrl)):
                    event.accept()
                    return True
            elif etype == QEvent.Type.KeyPress:
                if self._handle_tray_key_event(event.key(), event.modifiers()):
                    return True
        if obj is getattr(self, "ws_filter_edit", None):
            if etype == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:
                event.accept()
                return True
            if etype == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.close_inline_filter()
                return True
        if etype in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            if obj is self.ws_list.viewport():
                return False
            mime = event.mimeData()
            if mime is not None and mime.hasFormat(_WS_REORDER_MIME):
                return False
            if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
                decoded = decode_card_reorder_mime(mime)
                if decoded is not None and decoded[0] == self.active_workspace_id():
                    holder_pt = self._map_obj_pos_to_holder(obj, event.position().toPoint())
                    self._update_card_insert_indicator(holder_pt)
                    event.setDropAction(Qt.DropAction.MoveAction)
                    event.accept()
                    return True
                self.clear_drag_visuals()
                event.ignore()
                return True
            if _can_accept_mime(mime):
                self._set_tray_drop_active(True)
                event.acceptProposedAction()
                return True
        elif etype == QEvent.Type.DragLeave:
            if obj in (self.cards_scroll, self.cards_scroll.viewport(), self.cards_holder):
                self.clear_drag_visuals()
        elif etype == QEvent.Type.Drop:
            if obj is self.ws_list.viewport():
                return False
            mime = event.mimeData()
            if mime is not None and mime.hasFormat(_WS_REORDER_MIME):
                return False
            if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
                decoded = decode_card_reorder_mime(mime)
                holder_pt = self._map_obj_pos_to_holder(obj, event.position().toPoint())
                insert_idx = self.compute_card_insert_index(holder_pt)
                self.clear_drag_visuals()
                if decoded is not None and decoded[0] == self.active_workspace_id():
                    self.reorder_cards(decoded[1], insert_idx)
                    event.setDropAction(Qt.DropAction.MoveAction)
                    event.accept()
                    return True
                event.ignore()
                return True
            if _can_accept_mime(mime):
                self.clear_drag_visuals()
                paths = extract_drop_paths(mime)
                if paths:
                    self.add_files(paths)
                    event.acceptProposedAction()
                    return True
        elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            mods = event.modifiers()
            if not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
                if obj in (
                    self.cards_scroll.viewport(),
                    self.cards_holder,
                    getattr(self, "drop_slot", None),
                ):
                    self.cards_holder.setFocus(Qt.FocusReason.MouseFocusReason)
                    self.clear_selection()
        elif etype == QEvent.Type.Resize and obj is self.cards_scroll.viewport():
            self.cards_layout.invalidate()
            self.cards_holder.updateGeometry()
            self._position_drop_banner()
            self._elide_banner_text()
        elif etype == QEvent.Type.Enter and obj is getattr(self, "undo_banner", None):
            if self._banner_timer.isActive():
                self._banner_timer.stop()
        elif etype == QEvent.Type.Leave and obj is getattr(self, "undo_banner", None):
            if self.undo_banner.isVisible():
                self._banner_timer.start(3500)
        return super().eventFilter(obj, event)

    def apply_theme(self, effective: Literal["light", "dark"]) -> None:
        self._colors = dict(theme_colors(effective))
        if hasattr(self, "ws_list") and hasattr(self.ws_list, "set_accent_color"):
            self.ws_list.set_accent_color(self._colors["primary"])
        for btn, ic_name in (
            (getattr(self, "sb_new_btn", None), "plus"),
            (getattr(self, "sb_more_btn", None), "ellipsis"),
            (getattr(self, "strip_new_btn", None), "plus"),
            (getattr(self, "strip_more_btn", None), "ellipsis"),
        ):
            if btn is not None:
                btn.setIcon(lucide_icon(ic_name, color=self._colors["muted"], size=14))
        for btn, ic_name in (
            (getattr(self, "filter_btn", None), "search"),
            (getattr(self, "sort_btn", None), "arrow-up-down"),
            (getattr(self, "add_files_btn", None), "plus"),
            (getattr(self, "copy_paths_btn", None), "copy"),
            (getattr(self, "clear_refs_btn", None), "list-x"),
        ):
            if btn is not None:
                btn.setIcon(lucide_icon(ic_name, color=self._colors["muted"], size=13))
        if hasattr(self, "wf_sep"):
            self.wf_sep.setStyleSheet(f"background-color: {self._colors['border']}; border: none;")
        if hasattr(self, "workflow_btn"):
            self.workflow_btn.setIcon(lucide_icon("workflow", color=self._colors["link_fg"], size=14))
            self.set_workflow_active(bool(getattr(self, "_wf_active", False)))
        self.refresh()

    def set_store(self, store: DataStore) -> None:
        self.store = store
        self._selected_workspace_item_id = ""
        self._deleted_stack.clear()
        self._active_ws_id = self.store.get_active_workspace_id()
        self._update_undo_banner()
        self.refresh()

    def thumb_scale(self) -> float:
        return self._thumb_scale

    def set_thumb_scale(self, scale: float) -> float:
        s = max(0.6, min(1.8, round(float(scale), 2)))
        if abs(s - self._thumb_scale) < 0.001:
            return self._thumb_scale
        self._thumb_scale = s
        self.refresh()
        return s

    def active_workspace_id(self) -> str:
        if not self.store.get_workspace(self._active_ws_id):
            self._active_ws_id = self.store.get_active_workspace_id()
        return self._active_ws_id

    def active_workspace_name(self) -> str:
        ws = self.store.get_workspace(self.active_workspace_id())
        return ws["name"] if ws else "Workspace 1"

    def refresh_workflow_card(self) -> None:
        """Lightweight sync of the virtual Workflow card without rebuilding item thumbnails."""
        self.refresh()

    def set_workflow_active(self, active: bool) -> None:
        self._wf_active = bool(active)
        if not hasattr(self, "workflow_btn"):
            return
        self.workflow_btn.setChecked(self._wf_active)
        if self._wf_active:
            c = self._colors
            self.workflow_btn.setStyleSheet(
                f"QToolButton {{ background-color: {c['insp_chip_bg']}; "
                f"border: 1px solid {c['insp_chip_border']}; border-radius: 4px; }}"
            )
        else:
            self.workflow_btn.setStyleSheet("")

    def can_undo_delete(self) -> bool:
        return bool(self._deleted_stack)

    def is_sidebar_visible(self) -> bool:
        """Return True when expanded (list is never fully hidden; collapsed = narrow strip)."""
        return self._sidebar_expanded

    def is_sidebar_expanded(self) -> bool:
        return self._sidebar_expanded

    def get_sidebar_width(self) -> int:
        if self._sidebar_expanded and self.ws_sidebar.width() >= 180:
            self._saved_sidebar_width = self.ws_sidebar.width()
        return self._saved_sidebar_width

    def set_sidebar_visible(self, expanded: bool) -> None:
        """Collapse to narrow initials strip (False) or expand to full list (True). Never hides."""
        self._sidebar_expanded = bool(expanded)
        self.ws_sidebar.setVisible(True)
        total = max(self.ws_splitter.width(), 460)
        can_anim = self.isVisible() and anim_duration(160, allow_in_reduced=False) > 0
        if self._sidebar_expanded:
            target_w = max(200, int(self._saved_sidebar_width or 215))
            self.ws_sidebar.setMinimumWidth(48 if can_anim else 200)
            self.ws_sidebar.setMaximumWidth(460)
            self.ws_stack.setCurrentIndex(0)
            if can_anim:
                animate_splitter_sizes(
                    self.ws_splitter,
                    [target_w, max(280, total - target_w)],
                    160,
                    on_finished=lambda: self.ws_sidebar.setMinimumWidth(200) if self._sidebar_expanded else None,
                )
            else:
                self.set_sidebar_width(target_w)
        else:
            if self.ws_sidebar.width() >= 180:
                self._saved_sidebar_width = self.ws_sidebar.width()
            self.ws_sidebar.setMinimumWidth(48)
            already_collapsed = self.ws_sidebar.width() <= 52
            self.ws_sidebar.setMaximumWidth(50 if (already_collapsed or not can_anim) else 460)
            self.ws_stack.setCurrentIndex(1)
            if can_anim and not already_collapsed:
                animate_splitter_sizes(
                    self.ws_splitter,
                    [48, max(280, total - 48)],
                    150,
                    on_finished=lambda: self.ws_sidebar.setMaximumWidth(50) if not self._sidebar_expanded else None,
                )
            else:
                self.ws_sidebar.setMaximumWidth(50)
                self.ws_splitter.setSizes([48, max(280, total - 48)])
        self.toggle_list_btn.setChecked(self._sidebar_expanded)
        self.toggle_list_btn.setToolTip(
            "Collapse Workspaces rail"
            if self._sidebar_expanded
            else "Expand Workspaces rail"
        )
        self.sidebar_state_changed.emit(self._sidebar_expanded, self._saved_sidebar_width)

    def set_sidebar_width(self, width: int) -> None:
        w = max(200, int(width or 215))
        self._saved_sidebar_width = w
        if self._sidebar_expanded:
            total = max(self.ws_splitter.width(), w + 380)
            self.ws_splitter.setSizes([w, max(280, total - w)])

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.ws_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.ws_splitter.setChildrenCollapsible(False)
        self.ws_splitter.splitterMoved.connect(self._on_splitter_moved)

        # ---- Left sidebar: QStackedWidget (0 = expanded list, 1 = collapsed initials strip) ----
        self.ws_sidebar = QWidget()
        self.ws_sidebar.setObjectName("wsSidebar")
        sb_root = QVBoxLayout(self.ws_sidebar)
        sb_root.setContentsMargins(0, 0, 0, 0)
        sb_root.setSpacing(0)
        self.ws_stack = QStackedWidget()
        sb_root.addWidget(self.ws_stack, 1)

        # Page 0: Expanded workspace list
        exp_page = QWidget()
        sb_lay = QVBoxLayout(exp_page)
        sb_lay.setContentsMargins(6, 6, 4, 6)
        sb_lay.setSpacing(4)

        sb_hdr = QHBoxLayout()
        sb_hdr.setContentsMargins(2, 0, 2, 0)
        sb_hdr.setSpacing(5)
        sb_ico = QLabel()
        sb_ico.setPixmap(lucide_pixmap(ICON_WORKSPACE, color="#8B8B8B", size=12))
        sb_ico.setFixedSize(14, 14)
        sb_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sb_hdr.addWidget(sb_ico)
        sb_title = QLabel("WORKSPACES")
        sb_title.setObjectName("sectionHdr")
        sb_hdr.addWidget(sb_title)
        sb_hdr.addStretch()
        sb_lay.addLayout(sb_hdr)

        self.ws_list = _WsReorderListWidget()
        self.ws_list.setObjectName("wsList")
        self.ws_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.ws_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.ws_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.ws_list.set_accent_color(self._colors["primary"])
        self.ws_list.currentItemChanged.connect(self._on_ws_list_selection_changed)
        self.ws_list.itemDoubleClicked.connect(lambda it: self.begin_ws_inline_rename(str(it.data(Qt.ItemDataRole.UserRole) or "")))
        self.ws_list.customContextMenuRequested.connect(self._show_ws_context_menu)
        self.ws_list.reordered.connect(self._on_ws_reordered)
        self.ws_list.files_dropped.connect(self._on_files_dropped_on_tile)
        self.ws_list.cards_dropped.connect(self._on_cards_dropped_on_workspace)
        self.ws_list.installEventFilter(self)
        sb_lay.addWidget(self.ws_list, 1)

        sb_div = QFrame()
        sb_div.setObjectName("wsRailDivider")
        sb_lay.addWidget(sb_div)

        sb_actions = QHBoxLayout()
        sb_actions.setContentsMargins(2, 4, 2, 0)
        sb_actions.setSpacing(4)
        self.sb_new_btn = QToolButton()
        self.sb_new_btn.setObjectName("wsRailActionBtn")
        self.sb_new_btn.setFixedSize(26, 26)
        self.sb_new_btn.setIcon(lucide_icon("plus", color=self._colors["muted"], size=14))
        self.sb_new_btn.setToolTip("New Workspace")
        self.sb_new_btn.clicked.connect(lambda: self.create_new_workspace_inline(is_temp=False))

        self.sb_more_btn = QToolButton()
        self.sb_more_btn.setObjectName("wsRailActionBtn")
        self.sb_more_btn.setFixedSize(26, 26)
        self.sb_more_btn.setIcon(lucide_icon("ellipsis", color=self._colors["muted"], size=14))
        self.sb_more_btn.setToolTip("Workspace options (Temporary, Rename, Duplicate, Delete)")
        self.sb_more_btn.clicked.connect(self._show_more_menu)

        sb_actions.addWidget(self.sb_new_btn)
        sb_actions.addWidget(self.sb_more_btn)
        sb_actions.addStretch()
        sb_lay.addLayout(sb_actions)
        self.ws_stack.addWidget(exp_page)

        # Page 1: Collapsed narrow activity rail (VS Code / Linear style)
        col_page = QWidget()
        col_lay = QVBoxLayout(col_page)
        col_lay.setContentsMargins(0, 8, 0, 8)
        col_lay.setSpacing(6)
        col_lay.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        self.strip_scroll = QScrollArea()
        self.strip_scroll.setObjectName("wsStripScroll")
        self.strip_scroll.setWidgetResizable(True)
        self.strip_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.strip_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.strip_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.strip_holder = QWidget()
        self.strip_holder.setObjectName("wsStripHolder")
        self.strip_layout = QVBoxLayout(self.strip_holder)
        self.strip_layout.setContentsMargins(0, 0, 0, 4)
        self.strip_layout.setSpacing(6)
        self.strip_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.strip_scroll.setWidget(self.strip_holder)
        col_lay.addWidget(self.strip_scroll, 1)

        strip_div = QFrame()
        strip_div.setObjectName("wsRailDivider")
        strip_div.setFixedWidth(24)
        col_lay.addWidget(strip_div, 0, Qt.AlignmentFlag.AlignHCenter)

        self.strip_new_btn = QToolButton()
        self.strip_new_btn.setObjectName("wsRailActionBtn")
        self.strip_new_btn.setIcon(lucide_icon("plus", color=self._colors["muted"], size=14))
        self.strip_new_btn.setFixedSize(28, 28)
        self.strip_new_btn.setToolTip("New Workspace")
        self.strip_new_btn.clicked.connect(lambda: self.create_new_workspace_inline(is_temp=False))
        col_lay.addWidget(self.strip_new_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self.strip_more_btn = QToolButton()
        self.strip_more_btn.setObjectName("wsRailActionBtn")
        self.strip_more_btn.setIcon(lucide_icon("ellipsis", color=self._colors["muted"], size=14))
        self.strip_more_btn.setFixedSize(28, 28)
        self.strip_more_btn.setToolTip("Workspace options (Temporary, Rename, Duplicate, Delete)")
        self.strip_more_btn.clicked.connect(self._show_more_menu)
        col_lay.addWidget(self.strip_more_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        self.ws_stack.addWidget(col_page)

        # ---- Right side: active workspace wrapping cards (vertical scroll only) ----
        self.ws_content = QWidget()
        outer = QVBoxLayout(self.ws_content)
        outer.setContentsMargins(7, 5, 7, 8)
        outer.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self.toggle_list_btn = QToolButton()
        self.toggle_list_btn.setObjectName("wsToggleBtn")
        self.toggle_list_btn.setIcon(lucide_icon("panel-left", size=14))
        self.toggle_list_btn.setCheckable(True)
        self.toggle_list_btn.setChecked(self._sidebar_expanded)
        self.toggle_list_btn.setToolTip("Collapse Workspaces rail" if self._sidebar_expanded else "Expand Workspaces rail")
        self.toggle_list_btn.clicked.connect(self.set_sidebar_visible)
        hdr.addWidget(self.toggle_list_btn)

        self.header_label = QLabel("WORKSPACE")
        self.header_label.setObjectName("sectionHdr")
        hdr.addWidget(self.header_label)

        self.count_pill = QLabel("0")
        self.count_pill.setStyleSheet(pill_stylesheet("#CCCCCC", font_pt=7.0))
        self.count_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_pill.setFixedHeight(18)
        self.count_pill.setMinimumWidth(20)
        hdr.addWidget(self.count_pill)

        self.temp_badge = QLabel()
        self.temp_badge.setPixmap(lucide_pixmap(ICON_TEMP, color="#CCA700", size=13))
        self.temp_badge.setToolTip("Temporary workspace — saves automatically until deleted")
        self.temp_badge.setVisible(False)
        hdr.addWidget(self.temp_badge)

        hdr.addStretch(1)

        # Compact inline notification / undo toast right-aligned beside workspace header
        self.undo_banner = QFrame()
        self.undo_banner.setObjectName("wsUndoBanner")
        self.undo_banner.setFixedHeight(26)
        self.undo_banner.setVisible(False)
        ub_lay = QHBoxLayout(self.undo_banner)
        ub_lay.setContentsMargins(8, 2, 4, 2)
        ub_lay.setSpacing(6)
        self.undo_banner_label = QLabel("")
        self.undo_banner_label.setStyleSheet("font-size: 7.5pt; color: #E6F2FB;")
        ub_lay.addWidget(self.undo_banner_label, 0, Qt.AlignmentFlag.AlignVCenter)
        undo_now_btn = QPushButton("Undo")
        undo_now_btn.setIcon(lucide_icon("undo-2", size=11))
        undo_now_btn.setObjectName("smallSideBtn")
        undo_now_btn.setStyleSheet(
            "QPushButton { padding: 0px 6px; font-size: 7.5pt; min-height: 18px; max-height: 20px; }"
        )
        undo_now_btn.setFixedHeight(20)
        undo_now_btn.setToolTip("Undo last action")
        undo_now_btn.clicked.connect(self.undo_last_removal)
        ub_lay.addWidget(undo_now_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        dismiss_btn = QToolButton()
        dismiss_btn.setIcon(lucide_icon("x", size=11, color="#CCCCCC"))
        dismiss_btn.setFixedSize(18, 18)
        dismiss_btn.setStyleSheet(
            "QToolButton { background: transparent; border: none; border-radius: 3px; "
            "min-width: 18px; min-height: 18px; max-width: 18px; max-height: 18px; padding: 0px; }"
            "QToolButton:hover { background: rgba(255,255,255,0.14); }"
        )
        dismiss_btn.setToolTip("Dismiss")
        dismiss_btn.clicked.connect(self._hide_undo_banner)
        ub_lay.addWidget(dismiss_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.undo_banner.installEventFilter(self)
        hdr.addWidget(self.undo_banner, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # Quiet compact tray header actions (right-aligned)
        self.filter_btn = QToolButton()
        self.filter_btn.setObjectName("iconBtn")
        self.filter_btn.setIcon(lucide_icon("search", size=13))
        self.filter_btn.setCheckable(True)
        self.filter_btn.setToolTip("Filter workspace (Ctrl+F)")
        self.filter_btn.clicked.connect(lambda on: self.open_inline_filter() if on else self.close_inline_filter())
        hdr.addWidget(self.filter_btn)

        self.sort_btn = QToolButton()
        self.sort_btn.setObjectName("iconBtn")
        self.sort_btn.setIcon(lucide_icon("arrow-up-down", size=13))
        self.sort_btn.setToolTip("Sort cards (Manual Order)")
        self.sort_btn.clicked.connect(self._show_sort_menu)
        hdr.addWidget(self.sort_btn)

        self.add_files_btn = QToolButton()
        self.add_files_btn.setObjectName("iconBtn")
        self.add_files_btn.setIcon(lucide_icon("plus", size=13))
        self.add_files_btn.setToolTip("Add files… (references only)")
        self.add_files_btn.clicked.connect(self.add_files_dialog)
        hdr.addWidget(self.add_files_btn)

        self.copy_paths_btn = QToolButton()
        self.copy_paths_btn.setObjectName("iconBtn")
        self.copy_paths_btn.setIcon(lucide_icon("copy", size=13))
        self.copy_paths_btn.setToolTip("Copy all disk paths")
        self.copy_paths_btn.clicked.connect(self.copy_workspace_paths)
        hdr.addWidget(self.copy_paths_btn)

        self.clear_refs_btn = QToolButton()
        self.clear_refs_btn.setObjectName("iconBtn")
        self.clear_refs_btn.setIcon(lucide_icon("list-x", size=13))
        self.clear_refs_btn.setToolTip("Clear references… (originals stay on disk)")
        self.clear_refs_btn.clicked.connect(self.clear_references_with_batch_undo)
        hdr.addWidget(self.clear_refs_btn)

        self.wf_sep = QFrame()
        self.wf_sep.setFixedSize(1, 16)
        self.wf_sep.setStyleSheet(f"background-color: {self._colors['border']}; border: none;")
        hdr.addWidget(self.wf_sep)

        self._wf_active = False
        self.workflow_btn = QToolButton()
        self.workflow_btn.setObjectName("iconBtn")
        self.workflow_btn.setIcon(lucide_icon("workflow", color=self._colors["link_fg"], size=14))
        self.workflow_btn.setFixedSize(24, 24)
        self.workflow_btn.setCheckable(True)
        self.workflow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.workflow_btn.setToolTip("Open Workflow Canvas — map process steps & links for this workspace")
        self.workflow_btn.setAccessibleName("Open Workflow Canvas")
        self.workflow_btn.clicked.connect(self.workflow_requested.emit)
        hdr.addWidget(self.workflow_btn)
        outer.addLayout(hdr)

        # Inline tray filter bar (opened with Ctrl+F when tray has focus or Filter button)
        self.ws_filter_bar = QFrame()
        self.ws_filter_bar.setObjectName("wsFilterBar")
        self.ws_filter_bar.setStyleSheet(
            "QFrame#wsFilterBar { background-color: #252526; border: 1px solid #3C3C3C; "
            "border-radius: 4px; }"
        )
        self.ws_filter_bar.setFixedHeight(28)
        self.ws_filter_bar.setVisible(False)
        fb_lay = QHBoxLayout(self.ws_filter_bar)
        fb_lay.setContentsMargins(6, 2, 4, 2)
        fb_lay.setSpacing(4)
        fb_ico = QLabel()
        fb_ico.setPixmap(lucide_pixmap("search", color="#8B8B8B", size=12))
        fb_lay.addWidget(fb_ico)
        self.ws_filter_edit = QLineEdit()
        self.ws_filter_edit.setPlaceholderText("Filter by name, path, or status…")
        self.ws_filter_edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: #CCCCCC; font-size: 8pt; padding: 0px; }"
        )
        self.ws_filter_edit.textChanged.connect(self._on_filter_text_changed)
        self.ws_filter_edit.installEventFilter(self)
        fb_lay.addWidget(self.ws_filter_edit, 1)
        self.ws_filter_count = QLabel("")
        self.ws_filter_count.setStyleSheet("color: #8B8B8B; font-size: 7.5pt;")
        fb_lay.addWidget(self.ws_filter_count)
        self.ws_filter_close_btn = QToolButton()
        self.ws_filter_close_btn.setIcon(lucide_icon("x", size=12, color="#CCCCCC"))
        self.ws_filter_close_btn.setFixedSize(20, 20)
        self.ws_filter_close_btn.setStyleSheet(
            "QToolButton { background: transparent; border: none; border-radius: 3px; "
            "min-width: 20px; min-height: 20px; max-width: 20px; max-height: 20px; padding: 0px; }"
            "QToolButton:hover { background: rgba(255,255,255,0.14); }"
        )
        self.ws_filter_close_btn.setToolTip("Close filter (Esc)")
        self.ws_filter_close_btn.clicked.connect(self.close_inline_filter)
        fb_lay.addWidget(self.ws_filter_close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addWidget(self.ws_filter_bar)

        # Scroll ONLY vertically, wrap cards into rows to fill ALL remaining space
        self.cards_scroll = QScrollArea()
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cards_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.cards_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_scroll.setMinimumHeight(140)
        self.cards_scroll.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cards_scroll.customContextMenuRequested.connect(self._show_content_context_menu)

        self.cards_holder = QWidget()
        self.cards_holder.setObjectName("wsCardsHolder")
        self.cards_holder.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.cards_holder.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cards_holder.customContextMenuRequested.connect(self._show_content_context_menu)
        self.cards_holder.setContentsMargins(0, 0, 0, 10)
        self.cards_layout = FlowLayout(self.cards_holder, margin=2, h_spacing=6, v_spacing=6)
        self.cards_scroll.setWidget(self.cards_holder)

        # Floating non-destructive drop banner overlay (shown only while dragging external files over tray)
        self._drop_banner = QLabel("", self.cards_scroll.viewport())
        self._drop_banner.setObjectName("wsDropBanner")
        self._drop_banner.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._drop_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._drop_banner.setStyleSheet(
            "QLabel { background-color: rgba(4, 57, 94, 238); color: #FFFFFF; "
            "border: 1px solid #0078D4; border-radius: 12px; padding: 4px 14px; "
            "font-size: 8.5pt; font-weight: 600; }"
        )
        self._drop_banner.hide()

        # Crisp 2px vertical insertion line for card drag-to-reorder
        self._insert_line = QWidget(self.cards_holder)
        self._insert_line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._insert_line.setFixedWidth(2)
        self._insert_line.setStyleSheet(f"background-color: {self._colors['primary']}; border-radius: 1px;")
        self._insert_line.hide()
        outer.addWidget(self.cards_scroll, 1)

        self.ws_splitter.addWidget(self.ws_sidebar)
        self.ws_splitter.addWidget(self.ws_content)
        self.ws_splitter.setCollapsible(0, False)
        self.ws_splitter.setCollapsible(1, False)
        self.ws_splitter.setStretchFactor(0, 0)
        self.ws_splitter.setStretchFactor(1, 1)
        root.addWidget(self.ws_splitter, 1)

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        # Never animate while the user drags a divider manually
        cancel_animation(self.ws_splitter, "splitter")
        if self._sidebar_expanded and self.ws_sidebar.width() >= 180:
            self._saved_sidebar_width = self.ws_sidebar.width()
            self.sidebar_state_changed.emit(True, self._saved_sidebar_width)
        self.cards_layout.invalidate()
        self.cards_holder.updateGeometry()

    def _refresh_sidebar_list(self) -> None:
        workspaces = self.store.list_workspaces()
        active_id = self.active_workspace_id()
        initials_map = compute_workspace_initials(workspaces)

        self._syncing_list = True
        try:
            # Expanded list with icon + name + count pill badge (no "(N)" text)
            self.ws_list.clear()
            selected_row = 0
            for idx, ws in enumerate(workspaces):
                ws_id = str(ws["id"])
                count = int(ws.get("item_count", 0))
                is_temp = bool(ws.get("is_temp", 0))
                is_active = ws_id == active_id
                item = QListWidgetItem()
                item.setSizeHint(QSize(0, 28))
                item.setData(Qt.ItemDataRole.UserRole, ws_id)
                item.setToolTip(
                    f"{ws['name']} — {count} item{'s' if count != 1 else ''}"
                    + (" (Temporary workspace)" if is_temp else "")
                )

                row_w = QWidget()
                row_w.setStyleSheet("background: transparent;")
                row_w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(6, 2, 6, 2)
                rl.setSpacing(6)

                ico_lbl = QLabel()
                ico_col = (
                    self._colors.get("unsaved_fg", "#CCA700")
                    if is_temp
                    else (self._colors["primary"] if is_active else self._colors["muted"])
                )
                ico_lbl.setPixmap(lucide_pixmap(ICON_TEMP if is_temp else ICON_WORKSPACE, color=ico_col, size=13))
                ico_lbl.setFixedSize(15, 15)
                ico_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                rl.addWidget(ico_lbl)

                name_lbl = QLabel(ws["name"])
                name_fg = self._colors["sel_text"] if is_active else self._colors["text"]
                name_lbl.setStyleSheet(
                    f"color: {name_fg}; background: transparent; border: none; "
                    f"font-weight: {'600' if is_active else '400'}; font-size: 8.5pt;"
                )
                rl.addWidget(name_lbl, 1)

                pill = QLabel(str(count))
                pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
                pill.setFixedHeight(17)
                pill.setMinimumWidth(20)
                is_dark = QColor(self._colors.get("bg", "#1F1F1F")).lightness() < 128
                if is_active:
                    pill_bg = "rgba(255, 255, 255, 34)" if is_dark else "rgba(0, 120, 212, 34)"
                    pill_fg = self._colors["sel_text"]
                else:
                    pill_bg = "rgba(255, 255, 255, 18)" if is_dark else "rgba(15, 23, 42, 18)"
                    pill_fg = self._colors["muted"]
                pill.setStyleSheet(
                    f"background-color: {pill_bg}; color: {pill_fg}; border: none; "
                    "border-radius: 8px; padding: 0px 5px; font-size: 7pt; font-weight: 600;"
                )
                rl.addWidget(pill)

                self.ws_list.addItem(item)
                self.ws_list.setItemWidget(item, row_w)
                if is_active:
                    selected_row = idx
            if self.ws_list.count() > 0:
                self.ws_list.setCurrentRow(selected_row)

            # Collapsed initials strip
            while self.strip_layout.count():
                ch = self.strip_layout.takeAt(0)
                w = ch.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
            for ws in workspaces:
                ws_id = str(ws["id"])
                count = int(ws.get("item_count", 0))
                is_temp = bool(ws.get("is_temp", 0))
                tip = f"{ws['name']} · {count} item{'s' if count != 1 else ''}" + (" (Temporary workspace)" if is_temp else "")
                tile = _WsInitialsTile(
                    ws_id=ws_id,
                    initials=initials_map.get(ws_id, "W"),
                    tooltip=tip,
                    active=(ws_id == active_id),
                    is_temp=is_temp,
                    count=count,
                    colors=self._colors,
                )
                tile.clicked.connect(self.switch_workspace)
                tile.context_requested.connect(self._show_ws_menu_at)
                tile.files_dropped.connect(self._on_files_dropped_on_tile)
                tile.cards_dropped.connect(self._on_cards_dropped_on_workspace)
                self.strip_layout.addWidget(tile)
        finally:
            self._syncing_list = False

    def _on_files_dropped_on_tile(self, target_ws_id: str, paths: list[Path]) -> None:
        self.clear_drag_visuals()
        self.add_files(paths, workspace_id=target_ws_id)

    def _on_cards_dropped_on_workspace(
        self, target_ws_id: str, source_ws_id: str, row_ids: list[str], is_copy: bool
    ) -> None:
        self.clear_drag_visuals()
        self.transfer_cards_to_workspace(
            target_ws_id, source_ws_id, list(row_ids), copy=bool(is_copy)
        )

    def _position_drop_banner(self) -> None:
        banner = getattr(self, "_drop_banner", None)
        if banner is None:
            return
        banner.adjustSize()
        vp = self.cards_scroll.viewport()
        bw = min(max(220, banner.sizeHint().width() + 8), max(220, vp.width() - 24))
        bh = max(26, banner.sizeHint().height())
        banner.setFixedSize(bw, bh)
        banner.move(max(6, (vp.width() - bw) // 2), 8)
        banner.raise_()

    def _set_tray_drop_active(self, active: bool) -> None:
        on = bool(active)
        if self._tray_drop_active == on:
            if on:
                self._position_drop_banner()
            return
        self._tray_drop_active = on
        accent = self._colors["primary"]
        if on:
            self.cards_scroll.setStyleSheet(
                f"QScrollArea {{ border: 2px solid {accent}; border-radius: 6px; "
                "background-color: rgba(0, 120, 212, 0.06); }}"
            )
            self._drop_banner.setText(
                f"+ Add reference to {self.active_workspace_name()} — originals untouched"
            )
            self._position_drop_banner()
            self._drop_banner.show()
        else:
            self.cards_scroll.setStyleSheet("")
            self._drop_banner.hide()

    def clear_drag_visuals(self) -> None:
        self._card_insert_index = -1
        if hasattr(self, "_insert_line"):
            self._insert_line.hide()
        if hasattr(self, "_drop_banner"):
            self._set_tray_drop_active(False)
        if hasattr(self, "ws_list"):
            self.ws_list.clear_drag_visuals()
        if hasattr(self, "strip_holder"):
            for tile in self.strip_holder.findChildren(_WsInitialsTile):
                tile.clear_drag_visuals()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.clear_drag_visuals()
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._closing = True
        self._cancel_health_checks()
        self.clear_drag_visuals()
        self._banner_timer.stop()
        self._check_local_pool.waitForDone(500)
        self._check_net_pool.waitForDone(500)

    def _cancel_health_checks(self) -> None:
        self._check_gen += 1
        self._check_cancel.set()
        for t in list(self._check_timers.values()):
            try:
                t.stop()
                t.deleteLater()
            except RuntimeError:
                pass
        self._check_timers.clear()
        self._check_cancel = threading.Event()

    def _get_network_roots(self) -> set[str]:
        if self._network_roots_cache is None:
            try:
                from app.services.win_nav import get_network_drive_roots

                self._network_roots_cache = set(get_network_drive_roots())
            except Exception:
                self._network_roots_cache = set()
        return self._network_roots_cache

    def _start_async_validation(self, items: list[dict], *, force_rows: set[str] | None = None) -> None:
        if self._closing:
            return
        from app.services.win_nav import is_network_or_unc_path

        gen = self._check_gen
        net_roots = self._get_network_roots()
        for it in items:
            wid = str(it["workspace_id"])
            if it["item_type"] != "file":
                continue
            if force_rows is not None and wid not in force_rows:
                continue
            if force_rows is None and wid in self._item_health:
                continue
            path_str = str((it.get("record") or {}).get("resolved_path") or "")
            if not path_str:
                self._item_health[wid] = ("missing", "Empty file path")
                card = self._cards_by_row_id.get(wid)
                if card is not None:
                    card.set_health_state("missing", "Empty file path")
                continue
            is_net = is_network_or_unc_path(path_str, net_roots)
            pool = self._check_net_pool if is_net else self._check_local_pool
            timeout_ms = self._check_timeout_net_ms if is_net else self._check_timeout_local_ms

            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(
                lambda g=gen, r=wid, p=path_str: self._on_check_timeout(g, r, p)
            )
            old_t = self._check_timers.pop(wid, None)
            if old_t is not None:
                old_t.stop()
                old_t.deleteLater()
            self._check_timers[wid] = timer
            timer.start(max(50, int(timeout_ms)))

            task = _WsItemCheckTask(gen, wid, path_str, self._exists_checker, self._check_cancel)
            task.signals.finished.connect(self._on_check_finished)
            pool.start(task)

    def _on_check_finished(self, gen: int, row_id: str, state: str, detail: str) -> None:
        if self._closing or gen != self._check_gen:
            return
        t = self._check_timers.pop(row_id, None)
        if t is not None:
            t.stop()
            t.deleteLater()
        self._item_health[row_id] = (state, detail)
        card = self._cards_by_row_id.get(row_id)
        if card is not None:
            try:
                card.set_health_state(state, detail)
            except RuntimeError:
                pass

    def _on_check_timeout(self, gen: int, row_id: str, path_str: str) -> None:
        if self._closing or gen != self._check_gen:
            return
        self._check_timers.pop(row_id, None)
        detail = f"Timed out checking: {path_str}"
        self._item_health[row_id] = ("offline", detail)
        card = self._cards_by_row_id.get(row_id)
        if card is not None:
            try:
                card.set_health_state("offline", detail)
            except RuntimeError:
                pass

    def retry_item_check(self, row_id: str) -> None:
        self._item_health.pop(row_id, None)
        card = self._cards_by_row_id.get(row_id)
        if card is not None:
            card.set_health_state("ok")
        items = self.store.list_workspace_items(self.active_workspace_id())
        self._start_async_validation(items, force_rows={row_id})
        self.status_message.emit("Retrying drive check…")

    def locate_missing_file(self, row_id: str, item_id: str) -> bool:
        rec = self.store.get_file_record(item_id)
        if rec is None:
            return False
        cur_path = Path(str(rec.get("resolved_path") or ""))
        start_dir = str(cur_path.parent) if cur_path.parent.is_dir() else str(self.store.library_root)
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            f"Locate '{rec.get('name', 'file')}'",
            start_dir,
            "All Files (*.*)",
        )
        if not chosen:
            return False
        new_path = Path(chosen)
        if not new_path.is_file():
            self.status_message.emit("Selected path is not a readable file.")
            return False
        self.store.relink_file_path(item_id, new_path)
        self._item_health[row_id] = ("ok", "")
        self.refresh()
        self.workspace_changed.emit()
        self.status_message.emit(f"Relinked '{new_path.name}' (originals untouched)")
        return True

    def is_filter_open(self) -> bool:
        return bool(hasattr(self, "ws_filter_bar") and self.ws_filter_bar.isVisible())

    def open_inline_filter(self) -> None:
        self.ws_filter_bar.setVisible(True)
        self.filter_btn.setChecked(True)
        self.ws_filter_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.ws_filter_edit.selectAll()

    def close_inline_filter(self) -> bool:
        was_open = self.is_filter_open()
        had_text = bool(self._filter_text)
        if had_text or self.ws_filter_edit.text():
            self._filter_text = ""
            self.ws_filter_edit.blockSignals(True)
            self.ws_filter_edit.clear()
            self.ws_filter_edit.blockSignals(False)
            self.refresh()
        self.ws_filter_bar.setVisible(False)
        self.filter_btn.setChecked(False)
        if was_open:
            self.focus_tray(Qt.FocusReason.ShortcutFocusReason)
        return was_open or had_text

    def _on_filter_text_changed(self, text: str) -> None:
        self._filter_text = text.strip().lower()
        self.refresh()

    def sort_mode(self) -> str:
        return self._sort_mode

    def set_sort_mode(self, mode: str) -> None:
        valid = ("manual", "name", "type", "status", "added")
        m = mode if mode in valid else "manual"
        self._sort_mode = m
        labels = {
            "manual": "Manual Order",
            "name": "Name",
            "type": "Type",
            "status": "Status",
            "added": "Date Added",
        }
        self.sort_btn.setToolTip(f"Sort cards ({labels[m]})")
        self.refresh()

    def _show_sort_menu(self) -> None:
        menu = QMenu(self)
        choices = [
            ("manual", "Manual Order"),
            ("name", "Name"),
            ("type", "Type"),
            ("status", "Status"),
            ("added", "Date Added"),
        ]
        actions = {}
        for key, lbl in choices:
            act = menu.addAction(lbl)
            act.setCheckable(True)
            act.setChecked(self._sort_mode == key)
            actions[act] = key
        pos = self.sort_btn.mapToGlobal(QPoint(0, self.sort_btn.height()))
        chosen = menu.exec(pos)
        if chosen in actions:
            self.set_sort_mode(actions[chosen])

    def _filter_and_sort_items(self, items: list[dict]) -> list[dict]:
        q = self._filter_text
        if q:
            filtered: list[dict] = []
            for it in items:
                wid = str(it["workspace_id"])
                rec = it.get("record") or {}
                name = str(it.get("name") or "").lower()
                path = str(rec.get("resolved_path") or "").lower()
                st = str(rec.get("status") or "").lower()
                hlth = self._item_health.get(wid, ("ok", ""))[0].lower()
                if q in name or q in path or q in st or (hlth != "ok" and q in hlth):
                    filtered.append(it)
            out = filtered
        else:
            out = list(items)
        mode = self._sort_mode
        if mode == "name":
            out.sort(key=lambda it: str(it.get("name") or "").lower())
        elif mode == "type":
            out.sort(
                key=lambda it: (
                    "~shot" if it["item_type"] == "screenshot" else Path(str(it.get("name") or "")).suffix.lower(),
                    str(it.get("name") or "").lower(),
                )
            )
        elif mode == "status":
            rank = {"in_progress": 0, "done": 1, "unlabeled": 2}
            out.sort(
                key=lambda it: (
                    rank.get(str((it.get("record") or {}).get("status") or "unlabeled"), 3),
                    str(it.get("name") or "").lower(),
                )
            )
        elif mode == "added":
            out.sort(key=lambda it: str((it.get("record") or {}).get("updated_at") or ""), reverse=True)
        return out

    def add_files_dialog(self) -> int:
        lib_root = Path(str(self.store.library_root or ""))
        start_dir = str(lib_root) if str(self.store.library_root or "") and lib_root.is_dir() else ""
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            f"Add File References to '{self.active_workspace_name()}'",
            start_dir,
            "All Files (*.*)",
        )
        if not paths:
            return 0
        return self.add_files([Path(p) for p in paths])

    def clear_references_with_batch_undo(self) -> bool:
        ws_id = self.active_workspace_id()
        ws_name = self.active_workspace_name()
        items = self.store.list_workspace_items(ws_id)
        if not items:
            self.status_message.emit(f"'{ws_name}' is already empty.")
            return False
        from app.ui.dialog_base import ask_confirm

        if not ask_confirm(
            self,
            "Clear References",
            f"Remove all {len(items)} reference{'s' if len(items) != 1 else ''} from '{ws_name}'?\n\n"
            "Your real design files on disk will NOT be moved or deleted.\n"
            "You can undo this with Ctrl+Z.",
            confirm_text="Clear References",
            danger=True,
        ):
            return False
        snaps: list[dict] = []
        for it in items:
            snap = self.store.remove_workspace_item(it["workspace_id"])
            if snap is not None:
                snaps.append(snap)
        if snaps:
            n = len(snaps)
            self._deleted_stack.append(
                {
                    "kind": "items_batch",
                    "snapshots": snaps,
                    "label": f"{n} item{'s' if n != 1 else ''}",
                }
            )
        self._selected_row_ids.clear()
        self._selection_anchor_id = ""
        self._focused_row_id = ""
        self._item_health.clear()
        self._update_undo_banner()
        self.refresh()
        self.workspace_changed.emit()
        self.status_message.emit(f"Cleared {len(snaps)} references from '{ws_name}' — Ctrl+Z to undo")
        return True

    def _map_obj_pos_to_holder(self, obj, pos: QPoint) -> QPoint:
        if obj is self.cards_holder:
            return pos
        if isinstance(obj, QWidget):
            try:
                return self.cards_holder.mapFromGlobal(obj.mapToGlobal(pos))
            except RuntimeError:
                pass
        return pos

    def compute_card_insert_index(self, pos_in_holder: QPoint) -> int:
        """Compute visual drop slot index (0..len(order)) inside FlowLayout."""
        rows = self.tray_row_order_geometry()
        if not rows:
            return 0
        order = self._selection_order
        # Pick row whose vertical band matches (or nearest row)
        chosen_row = rows[-1]
        best_dist = 10**9
        for row in rows:
            geos = [self._cards_by_row_id[rid].geometry() for rid in row if rid in self._cards_by_row_id]
            if not geos:
                continue
            rtop = min(g.top() for g in geos)
            rbot = max(g.bottom() for g in geos)
            if rtop <= pos_in_holder.y() <= rbot:
                chosen_row = row
                best_dist = 0
                break
            dist = min(abs(pos_in_holder.y() - rtop), abs(pos_in_holder.y() - rbot))
            if dist < best_dist:
                best_dist = dist
                chosen_row = row
        for rid in chosen_row:
            card = self._cards_by_row_id.get(rid)
            if card is None:
                continue
            if pos_in_holder.x() < card.geometry().center().x():
                return order.index(rid) if rid in order else 0
        last_rid = chosen_row[-1]
        return (order.index(last_rid) + 1) if last_rid in order else len(order)

    def _update_card_insert_indicator(self, pos_in_holder: QPoint) -> None:
        self._set_tray_drop_active(False)
        rows = self.tray_row_order_geometry()
        if not rows:
            self._card_insert_index = -1
            self._insert_line.hide()
            return
        idx = self.compute_card_insert_index(pos_in_holder)
        self._card_insert_index = idx
        order = self._selection_order
        # Determine visual anchor coordinates for the 2px vertical line
        x, y, h = 2, 2, 118
        if idx < len(order):
            card = self._cards_by_row_id.get(order[idx])
            if card is not None:
                g = card.geometry()
                # Check if idx starts a row (line just left of card) or sits between two cards
                x = max(0, g.left() - 4)
                y = g.top()
                h = g.height()
        else:
            last_card = self._cards_by_row_id.get(order[-1])
            if last_card is not None:
                g = last_card.geometry()
                x = g.right() + 2
                y = g.top()
                h = g.height()
        self._insert_line.setStyleSheet(f"background-color: {self._colors['primary']}; border-radius: 1px;")
        self._insert_line.setGeometry(x, y, 2, max(24, h))
        self._insert_line.raise_()
        self._insert_line.show()

    def reorder_cards(self, row_ids: list[str], insert_index: int, *, record_undo: bool = True) -> bool:
        """Reorder dragged cards inside the active workspace and record Undo snapshot."""
        if self._sort_mode != "manual" or self._filter_text:
            self.status_message.emit("Clear filter and switch Sort to Manual Order to reorder cards.")
            return False
        ws_id = self.active_workspace_id()
        old_order = list(self._selection_order)
        drag_set = {str(r) for r in row_ids if str(r) in old_order}
        if not drag_set:
            return False
        moved = [r for r in old_order if r in drag_set]
        clamped = max(0, min(len(old_order), int(insert_index)))
        removed_before = sum(1 for i in range(clamped) if old_order[i] in drag_set)
        remaining = [r for r in old_order if r not in drag_set]
        dest = max(0, min(len(remaining), clamped - removed_before))
        new_order = remaining[:dest] + moved + remaining[dest:]
        if new_order == old_order:
            return False
        self.store.reorder_workspace_items(ws_id, new_order)
        if record_undo:
            self._deleted_stack.append(
                {
                    "kind": "reorder",
                    "ws_id": ws_id,
                    "old_order": old_order,
                    "label": f"card order ({len(moved)})" if len(moved) > 1 else "card order",
                }
            )
            self._update_undo_banner()
        self._selected_row_ids = set(moved)
        self._selection_anchor_id = moved[0]
        self._focused_row_id = moved[0]
        self.refresh()
        self.workspace_changed.emit()
        n = len(moved)
        self.status_message.emit(
            f"Reordered {n} reference{'s' if n != 1 else ''}" if n > 1 else "Reordered reference"
        )
        return True

    def transfer_cards_to_workspace(
        self,
        target_ws_id: str,
        source_ws_id: str,
        row_ids: list[str],
        *,
        copy: bool = False,
        record_undo: bool = True,
    ) -> int:
        """Move (default) or Copy (Ctrl) workspace references across workspaces without touching disk."""
        src_id = str(source_ws_id or "")
        tgt_id = str(target_ws_id or "")
        if not src_id or not tgt_id or src_id == tgt_id:
            return 0
        src_ws = self.store.get_workspace(src_id)
        tgt_ws = self.store.get_workspace(tgt_id)
        if src_ws is None or tgt_ws is None:
            return 0
        src_items = {it["workspace_id"]: it for it in self.store.list_workspace_items(src_id)}
        added_target_ids: list[str] = []
        removed_source_snaps: list[dict] = []
        skipped = 0
        seen: set[str] = set()
        for rid in row_ids:
            r = str(rid)
            if r in seen or r not in src_items:
                continue
            seen.add(r)
            it = src_items[r]
            res = self.store.add_workspace_item_ref(
                str(it["item_type"]), str(it["item_id"]), workspace_id=tgt_id
            )
            if res.get("already_present"):
                skipped += 1
            else:
                added_target_ids.append(str(res["workspace_id"]))
            if not copy:
                snap = self.store.remove_workspace_item(r)
                if snap is not None:
                    removed_source_snaps.append(snap)
        transferred = len(removed_source_snaps) if not copy else len(added_target_ids)
        tgt_name = str(tgt_ws["name"])
        src_name = str(src_ws["name"])
        if transferred == 0 and skipped == 0:
            return 0
        if record_undo and (added_target_ids or removed_source_snaps):
            verb_lbl = "Copied" if copy else "Moved"
            cnt_lbl = len(added_target_ids) if copy else len(removed_source_snaps)
            self._deleted_stack.append(
                {
                    "kind": "transfer",
                    "copy": bool(copy),
                    "source_ws_id": src_id,
                    "target_ws_id": tgt_id,
                    "source_name": src_name,
                    "target_name": tgt_name,
                    "added_target_ids": added_target_ids,
                    "removed_source_snaps": removed_source_snaps,
                    "label": f"{verb_lbl} {cnt_lbl} to '{tgt_name}'",
                }
            )
            self._update_undo_banner()
        if not copy and src_id == self.active_workspace_id():
            self._selected_row_ids.clear()
            self._selection_anchor_id = ""
            self._focused_row_id = ""
        self.refresh()
        self.workspace_changed.emit()
        verb_past = "Copied" if copy else "Moved"
        if len(added_target_ids) and skipped:
            self.status_message.emit(
                f"{verb_past} {len(added_target_ids)} · {skipped} already in {tgt_name}"
            )
        elif len(added_target_ids):
            n = len(added_target_ids)
            self.status_message.emit(
                f"{verb_past} {n} reference{'s' if n != 1 else ''} to '{tgt_name}'"
            )
        elif skipped and copy:
            self.status_message.emit(
                f"Already in {tgt_name}" if skipped == 1 else f"{skipped} already in {tgt_name}"
            )
        else:
            self.status_message.emit(f"Moved from '{src_name}' · already in {tgt_name}")
        return transferred

    def refresh(self) -> None:
        self._cancel_health_checks()
        self._refresh_sidebar_list()
        for old_c in self._cards_by_row_id.values():
            try:
                cancel_animation(old_c, "opacity")
            except RuntimeError:
                pass
        self._cards_by_path.clear()
        self._cards_by_row_id.clear()
        fade_ids = self._pending_fade_in_ids if len(self._pending_fade_in_ids) <= 20 else set()
        self._pending_fade_in_ids = set()

        while self.cards_layout.count():
            child = self.cards_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        ws_id = self.active_workspace_id()
        ws = self.store.get_workspace(ws_id)
        ws_name = ws["name"] if ws else "Workspace 1"
        is_temp = bool(ws.get("is_temp", 0)) if ws else False
        all_items = self.store.list_workspace_items(ws_id)
        items = self._filter_and_sort_items(all_items)

        self.header_label.setText(ws_name.upper())
        self.header_label.setToolTip(f"{ws_name} — {len(all_items)} item{'s' if len(all_items) != 1 else ''}")
        self.count_pill.setText(str(len(all_items)))
        self.count_pill.setToolTip(f"{len(all_items)} item{'s' if len(all_items) != 1 else ''}")
        self.temp_badge.setVisible(is_temp)

        if hasattr(self, "ws_filter_count"):
            if self._filter_text:
                if items:
                    self.ws_filter_count.setText(f"{len(items)} / {len(all_items)}")
                    self.ws_filter_count.setStyleSheet("color: #8B8B8B; font-size: 7.5pt;")
                else:
                    self.ws_filter_count.setText("No matches")
                    self.ws_filter_count.setStyleSheet("color: #CCA700; font-size: 7.5pt;")
            else:
                self.ws_filter_count.setText("")

        valid_ids = {item["workspace_id"] for item in items}
        self._selected_row_ids.intersection_update(valid_ids)
        if self._selection_anchor_id not in valid_ids:
            self._selection_anchor_id = next(iter(self._selected_row_ids), "")
        if self._focused_row_id not in valid_ids:
            self._focused_row_id = self._selection_anchor_id or ""
        self._selection_order = [item["workspace_id"] for item in items]

        # Virtual pinned first-slot "Workflow" card (ONLY visible when workspace workflow has content)
        self.workflow_card: _WorkflowSummaryCard | None = None
        wf_sum = self.store.get_workspace_workflow_summary(ws_id, include_details=False)
        show_wf_card = bool(wf_sum["has_content"]) and (
            not self._filter_text or self._filter_text.lower() in "workflow canvas flow graph"
        )
        if show_wf_card:
            wf_card = _WorkflowSummaryCard(
                node_count=int(wf_sum["node_count"]),
                edge_count=int(wf_sum["edge_count"]),
                workflow_count=int(wf_sum["workflow_count"]),
                scale=self._thumb_scale,
                colors=self._colors,
                parent=self.cards_holder,
            )
            wf_card.clicked.connect(self.workflow_requested.emit)
            wf_card.setAcceptDrops(False)
            self.workflow_card = wf_card
            self.cards_layout.addWidget(wf_card)

        for item in items:
            wid = item["workspace_id"]
            itype = item["item_type"]
            iid = item["item_id"]
            rec = item["record"]
            st_key = "unlabeled"
            marks_cnt = 0
            has_real_prev = False
            source_tip = ""
            if itype == "file":
                path = Path(rec["resolved_path"])
                pix = self.thumbnails.cached_or_win_icon_pixmap(path, QSize(128, 62))
                has_real_prev = self.thumbnails.has_cached_preview(path)
                fallback = "Missing file"
                subtitle = str(path.parent)
                source_tip = f"Show in Labelit Browser: {path.parent}"
                title = rec["name"]
                st_key = str(rec.get("status") or "unlabeled")
            else:
                img_path = self.media_dir / Path(*rec["image_relpath"].split("/"))
                pix = None
                if img_path.is_file():
                    has_real_prev = True
                    try:
                        st = img_path.stat()
                        pkey = (str(rec["image_relpath"]), st.st_mtime_ns, int(round(self._thumb_scale * 100)))
                    except OSError:
                        pkey = None
                    if pkey is not None and pkey in self._shot_pix_cache:
                        pix = self._shot_pix_cache[pkey]
                    else:
                        full_pix = QPixmap(str(img_path))
                        if not full_pix.isNull():
                            tw = int(round(128 * max(1.0, self._thumb_scale)))
                            th = int(round(72 * max(1.0, self._thumb_scale)))
                            pix = full_pix.scaled(
                                QSize(tw, th),
                                Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation,
                            )
                            if pkey is not None:
                                if len(self._shot_pix_cache) >= 60:
                                    for old_k in list(self._shot_pix_cache.keys())[:20]:
                                        self._shot_pix_cache.pop(old_k, None)
                                self._shot_pix_cache[pkey] = pix
                fallback = "Image missing"
                subtitle = "Workspace capture — unlinked (not on disk)"
                source_tip = "Workspace capture — unlinked (click to preview)"
                title = rec.get("title") or "Screenshot"
                st_key = str(rec.get("status") or "in_progress")
                try:
                    marks_cnt = len(self.store.get_image_marks("screenshot", iid))
                except Exception as exc:
                    import logging

                    logging.getLogger(__name__).warning("Failed to count marks for screenshot %s: %s", iid, exc)
                    marks_cnt = 0

            note_raw = (rec.get("note") or "").strip()
            note_preview = note_raw.replace("\n", " ")[:120] if note_raw else ""

            card = _WorkspaceCard(
                workspace_id=wid,
                item_type=itype,
                item_id=iid,
                title=title,
                subtitle=subtitle,
                source_tooltip=source_tip,
                pixmap=pix,
                has_real_preview=has_real_prev,
                fallback_text=fallback,
                selected=(wid in self._selected_row_ids),
                note_preview=note_preview,
                status=st_key,
                mark_count=marks_cnt,
                scale=self._thumb_scale,
                colors=self._colors,
            )
            if itype == "file":
                self._cards_by_path[str(Path(rec["resolved_path"]))] = card
            card._drag_paths_provider = self._get_drag_paths_for_card
            card._drag_payload_provider = self.build_card_drag_mime
            card._drag_finished_cb = self.clear_drag_visuals
            self._cards_by_row_id[wid] = card
            card.clicked.connect(self._on_card_clicked)
            card.double_clicked.connect(self._on_card_double_clicked)
            card.remove_clicked.connect(self._on_remove_clicked)
            card.kind_icon_clicked.connect(self._on_card_kind_icon_clicked)
            card.locate_clicked.connect(self.locate_missing_file)
            card.retry_check_clicked.connect(self.retry_item_check)
            card.context_menu_requested.connect(self._on_card_context_menu)
            if itype == "file":
                cached_hlth = self._item_health.get(wid)
                if cached_hlth is not None:
                    card.set_health_state(cached_hlth[0], cached_hlth[1])
            elif pix is None:
                card.set_health_state("img_missing", f"Screenshot file missing: {img_path}")
            card.setAcceptDrops(True)
            card.installEventFilter(self)
            self.cards_layout.addWidget(card)
            if wid in fade_ids and self.isVisible():
                animate_opacity(card, 0.0, 1.0, 150)

        self._sync_card_selection_visuals()
        self._start_async_validation(all_items)

        self.drop_slot = QFrame(self.cards_holder)
        self.drop_slot.setObjectName("dropSlot")
        self.drop_slot.setMinimumSize(360, 108)
        self.drop_slot.setMaximumWidth(560)
        dl = QVBoxLayout(self.drop_slot)
        dl.setContentsMargins(16, 12, 16, 12)
        dl.setSpacing(6)
        dl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d_ico = QLabel()
        d_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d_ico.setPixmap(lucide_pixmap("image-plus", color=self._colors["ws_empty_hint_fg"], size=22))
        dl.addWidget(d_ico)
        d_lbl = QLabel("")
        if self._filter_text and not items:
            d_lbl.setText(f"No matches for '{self._filter_text}'")
        else:
            d_lbl.setText("Drop files here to collect references — originals are never moved or deleted")
        d_lbl.setWordWrap(True)
        d_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d_lbl.setStyleSheet(f"color: {self._colors['ws_empty_hint_fg']}; font-size: 8.5pt; border: none; background: transparent;")
        self.drop_slot.setToolTip("Drag files from Explorer or press Ctrl+V to add files or screenshots")
        dl.addWidget(d_lbl)
        self.drop_slot.setAcceptDrops(True)
        self.drop_slot.installEventFilter(self)
        self.cards_layout.addWidget(self.drop_slot)
        self.drop_slot.setVisible(len(items) == 0 and self.workflow_card is None)
        self.cards_layout.invalidate()
        self.cards_holder.updateGeometry()

    def _get_drag_paths_for_card(self, row_id: str) -> list[str]:
        """Return resolved local file paths for dragging a file card (or multi-selection)."""
        target_ids = list(self.selected_row_ids()) if row_id in self._selected_row_ids else [row_id]
        out: list[str] = []
        seen: set[str] = set()
        for rid in target_ids:
            card = self._cards_by_row_id.get(rid)
            if card is None or card.item_type != "file":
                continue
            rec = self.store.get_file_record(card.item_id)
            if not rec:
                continue
            p = str(rec.get("resolved_path") or "")
            if p and p not in seen:
                seen.add(p)
                out.append(p)
        return out

    def build_card_drag_mime(self, row_id: str) -> tuple[QMimeData | None, str]:
        """Build outbound drag MIME + badge label for a card (or active multi-selection).

        Always attaches `_WS_CARD_REORDER_MIME` (supports unlinked screenshots too),
        and adds `LABELIT_PATHS_MIME` + `QUrl` list ONLY for real disk files.
        """
        ws_id = self.active_workspace_id()
        target_ids = list(self.selected_row_ids()) if row_id in self._selected_row_ids else [row_id]
        target_ids = [r for r in target_ids if r in self._cards_by_row_id]
        if not target_ids:
            return None, ""
        mime = QMimeData()
        mime.setData(_WS_CARD_REORDER_MIME, encode_card_reorder_mime(ws_id, target_ids))
        disk_paths: list[str] = []
        seen: set[str] = set()
        first_title = ""
        for rid in target_ids:
            card = self._cards_by_row_id.get(rid)
            if card is None:
                continue
            if not first_title:
                first_title = card.name_lbl.text()
            if card.item_type == "file":
                rec = self.store.get_file_record(card.item_id)
                if rec:
                    p = str(rec.get("resolved_path") or "")
                    if p and p not in seen:
                        seen.add(p)
                        disk_paths.append(p)
        if disk_paths:
            mime.setData(LABELIT_PATHS_MIME, "\n".join(disk_paths).encode("utf-8"))
            mime.setUrls([QUrl.fromLocalFile(p) for p in disk_paths])
        badge = _card_drag_badge_label(first_title, len(target_ids))
        return mime, badge

    def _on_thumbnail_ready(self, path_str: str, _cdr_format: str, icon) -> None:
        card = self._cards_by_path.get(path_str)
        if card is not None:
            try:
                is_real = self.thumbnails.has_cached_preview(Path(path_str))
                card.set_preview_pixmap(icon.pixmap(QSize(128, 62)), has_real_preview=is_real)
            except RuntimeError:
                self._cards_by_path.pop(path_str, None)

    def _on_ws_list_selection_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if self._syncing_list or current is None:
            return
        ws_id = current.data(Qt.ItemDataRole.UserRole)
        if ws_id and ws_id != self._active_ws_id:
            self.switch_workspace(str(ws_id))

    def switch_workspace(self, workspace_id: str) -> None:
        self._cancel_health_checks()
        self._item_health.clear()
        ws = self.store.set_active_workspace(workspace_id)
        self._active_ws_id = ws["id"]
        self._selected_workspace_item_id = ""
        self.refresh()
        self.active_workspace_changed.emit(ws["id"])
        self.workspace_changed.emit()
        self.status_message.emit(f"Switched to workspace: {ws['name']}")

    def _on_ws_reordered(self, ordered_ids: list[str]) -> None:
        if not ordered_ids:
            return
        self.store.reorder_workspaces(ordered_ids)
        self.refresh()
        self.workspace_changed.emit()

    def is_renaming_workspace(self) -> bool:
        return self._ws_rename_edit is not None

    def cancel_ws_inline_rename(self) -> bool:
        edit = self._ws_rename_edit
        if edit is None:
            return False
        self._ws_rename_edit = None
        self._ws_rename_id = ""
        edit.hide()
        edit.deleteLater()
        if self._sidebar_expanded:
            self.ws_list.setFocus(Qt.FocusReason.ShortcutFocusReason)
        return True

    def begin_ws_inline_rename(self, workspace_id: str | None = None) -> bool:
        ws_id = workspace_id or self.active_workspace_id()
        ws = self.store.get_workspace(ws_id)
        if ws is None:
            return False
        if not self._sidebar_expanded:
            return self.rename_workspace_dialog(ws_id) is not None
        self.cancel_ws_inline_rename()
        target_row = -1
        for r in range(self.ws_list.count()):
            it = self.ws_list.item(r)
            if it is not None and str(it.data(Qt.ItemDataRole.UserRole) or "") == ws_id:
                target_row = r
                break
        if target_row < 0:
            return False
        it = self.ws_list.item(target_row)
        self.ws_list.scrollToItem(it)
        vr = self.ws_list.visualItemRect(it).adjusted(22, 2, -28, -2)
        if vr.width() < 40:
            vr.setWidth(max(80, self.ws_list.viewport().width() - 30))
        edit = _WsInlineRenameEdit(self.ws_list.viewport())
        edit.setText(str(ws["name"]))
        edit.setGeometry(vr)
        edit.setStyleSheet(
            "QLineEdit { background-color: #252526; color: #FFFFFF; border: 1px solid #0078D4; "
            "border-radius: 3px; padding: 0 4px; font-size: 8.5pt; }"
        )
        edit.commit_requested.connect(self._commit_ws_inline_rename)
        edit.cancel_requested.connect(self.cancel_ws_inline_rename)
        self._ws_rename_edit = edit
        self._ws_rename_id = ws_id
        edit.show()
        edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        edit.selectAll()
        return True

    def _commit_ws_inline_rename(self) -> None:
        edit = self._ws_rename_edit
        ws_id = self._ws_rename_id
        if edit is None or not ws_id:
            return
        cleaned = edit.text().strip()
        if not cleaned:
            edit.setToolTip("Workspace name cannot be empty.")
            edit.setStyleSheet(
                "QLineEdit { background-color: #252526; color: #FFFFFF; border: 1px solid #E57373; "
                "border-radius: 3px; padding: 0 4px; font-size: 8.5pt; }"
            )
            self.status_message.emit("Workspace name cannot be empty.")
            return
        if len(cleaned) > _MAX_WS_NAME_LEN:
            err = f"Workspace name must be {_MAX_WS_NAME_LEN} characters or fewer."
            edit.setToolTip(err)
            edit.setStyleSheet(
                "QLineEdit { background-color: #252526; color: #FFFFFF; border: 1px solid #E57373; "
                "border-radius: 3px; padding: 0 4px; font-size: 8.5pt; }"
            )
            self.status_message.emit(err)
            return
        self.cancel_ws_inline_rename()
        updated = self.store.rename_workspace(ws_id, cleaned)
        self.refresh()
        self.workspace_changed.emit()
        self.status_message.emit(f"Renamed workspace to: {updated['name']}")

    def create_new_workspace_inline(self, *, is_temp: bool = False) -> dict:
        name = self.store.next_workspace_name(is_temp=is_temp)
        ws = self.store.create_workspace(name, is_temp=is_temp, activate=True)
        self._active_ws_id = ws["id"]
        self._selected_workspace_item_id = ""
        self.refresh()
        self.active_workspace_changed.emit(ws["id"])
        self.workspace_changed.emit()
        self.status_message.emit(f"Created workspace: {ws['name']}")
        if self._sidebar_expanded:
            self.begin_ws_inline_rename(ws["id"])
        return ws

    def copy_workspace_paths(self, workspace_id: str | None = None) -> int:
        ws_id = workspace_id or self.active_workspace_id()
        paths: list[str] = []
        for it in self.store.list_workspace_items(ws_id):
            if it.get("item_type") == "file":
                rec = it.get("record") or {}
                rp = str(rec.get("resolved_path") or "")
                if rp:
                    paths.append(rp)
        if not paths:
            self.status_message.emit("No disk file paths in this workspace.")
            return 0
        QApplication.clipboard().setText("\n".join(paths))
        n = len(paths)
        self.status_message.emit(f"Copied {n} path{'s' if n != 1 else ''} from workspace")
        return n

    def clear_workspace_references_with_confirm(self, workspace_id: str | None = None) -> bool:
        ws_id = workspace_id or self.active_workspace_id()
        ws = self.store.get_workspace(ws_id)
        if ws is None:
            return False
        count = int(ws.get("item_count", 0))
        if count == 0:
            self.status_message.emit(f"'{ws['name']}' is already empty.")
            return False
        from app.ui.dialog_base import ask_confirm

        if not ask_confirm(
            self,
            "Clear References",
            f"Clear all {count} reference{'s' if count != 1 else ''} from '{ws['name']}'?\n\n"
            "Your real design files on disk will NOT be moved or deleted.",
            confirm_text="Clear References",
            danger=True,
        ):
            return False
        self.store.clear_workspace(ws_id)
        self._selected_row_ids.clear()
        self._selected_workspace_item_id = ""
        self.refresh()
        self.workspace_changed.emit()
        self.status_message.emit(f"Cleared references from '{ws['name']}' (originals untouched)")
        return True

    def switch_workspace_by_index(self, index: int) -> bool:
        workspaces = self.store.list_workspaces()
        if 0 <= index < len(workspaces):
            self.switch_workspace(str(workspaces[index]["id"]))
            return True
        return False

    def create_workspace_dialog(self, *, is_temp: bool = False) -> dict | None:
        from app.ui.dialog_base import ask_text

        suggested = self.store.next_workspace_name(is_temp=is_temp)
        title = "New Temporary Workspace" if is_temp else "New Workspace"
        prompt = "Name for this temporary workspace" if is_temp else "Name for the new workspace"
        name, ok = ask_text(
            self, title, prompt, text=suggested, icon_name="layers", confirm_text="Create"
        )
        if not ok or not name.strip():
            return None
        ws = self.store.create_workspace(name.strip(), is_temp=is_temp, activate=True)
        self._active_ws_id = ws["id"]
        self._selected_workspace_item_id = ""
        self.refresh()
        self.active_workspace_changed.emit(ws["id"])
        self.workspace_changed.emit()
        self.status_message.emit(f"Created workspace: {ws['name']}")
        return ws

    def create_temporary_workspace(self) -> dict:
        name = self.store.next_workspace_name(is_temp=True)
        ws = self.store.create_workspace(name, is_temp=True, activate=True)
        self._active_ws_id = ws["id"]
        self._selected_workspace_item_id = ""
        self.refresh()
        self.active_workspace_changed.emit(ws["id"])
        self.workspace_changed.emit()
        self.status_message.emit(f"Created temporary workspace: {ws['name']}")
        return ws

    def rename_workspace_dialog(self, workspace_id: str | None = None) -> dict | None:
        ws_id = workspace_id or self.active_workspace_id()
        ws = self.store.get_workspace(ws_id)
        if ws is None:
            return None
        from app.ui.dialog_base import ask_text

        new_name, ok = ask_text(
            self, "Rename Workspace", "New name", text=ws["name"], icon_name="pencil", confirm_text="Rename"
        )
        if not ok or not new_name.strip() or new_name.strip() == ws["name"]:
            return None
        updated = self.store.rename_workspace(ws_id, new_name.strip())
        self.refresh()
        self.workspace_changed.emit()
        self.status_message.emit(f"Renamed workspace to: {updated['name']}")
        return updated

    def duplicate_workspace(self, workspace_id: str | None = None) -> dict | None:
        ws_id = workspace_id or self.active_workspace_id()
        ws = self.store.get_workspace(ws_id)
        if ws is None:
            return None
        dup = self.store.duplicate_workspace(ws_id, activate=True)
        self._active_ws_id = dup["id"]
        self._selected_workspace_item_id = ""
        self.refresh()
        self.active_workspace_changed.emit(dup["id"])
        self.workspace_changed.emit()
        self.status_message.emit(f"Duplicated workspace as: {dup['name']}")
        return dup

    def toggle_workspace_temp(self, workspace_id: str | None = None) -> None:
        ws_id = workspace_id or self.active_workspace_id()
        ws = self.store.get_workspace(ws_id)
        if ws is None:
            return
        new_flag = not bool(ws.get("is_temp", 0))
        updated = self.store.set_workspace_temp(ws_id, new_flag)
        self.refresh()
        self.status_message.emit(
            f"Marked '{updated['name']}' as {'temporary' if new_flag else 'saved'} workspace"
        )

    def delete_workspace_with_confirm(self, workspace_id: str | None = None) -> bool:
        ws_id = workspace_id or self.active_workspace_id()
        ws = self.store.get_workspace(ws_id)
        if ws is None:
            return False
        if len(self.store.list_workspaces()) <= 1:
            self.status_message.emit("Cannot delete the last remaining workspace.")
            return False
        count = int(ws.get("item_count", 0))
        from app.ui.dialog_base import ask_confirm

        if not ask_confirm(
            self,
            "Delete Workspace",
            f"Delete workspace '{ws['name']}' ({count} item{'s' if count != 1 else ''})?\n\n"
            "Your real design files and saved file labels will NOT be deleted.\n"
            "You can undo this afterwards.",
            confirm_text="Delete",
            danger=True,
        ):
            return False
        snap = self.store.delete_workspace(ws_id)
        # Drop any pending per-item undo entries belonging to the deleted workspace
        self._deleted_stack = [
            e for e in self._deleted_stack if not (e.get("kind") == "added_items" and e.get("ws_id") == ws_id)
        ]
        self._deleted_stack.append({"kind": "workspace", "snapshot": snap, "label": ws["name"]})
        self._active_ws_id = self.store.get_active_workspace_id()
        self._selected_workspace_item_id = ""
        self._update_undo_banner()
        self.refresh()
        self.active_workspace_changed.emit(self._active_ws_id)
        self.workspace_changed.emit()
        self.status_message.emit(
            f"Deleted workspace '{ws['name']}' — click Undo or use File > Workspace > Undo"
        )
        return True

    def undo_delete_workspace(self) -> dict | None:
        entry = self.undo_last_removal()
        return entry if isinstance(entry, dict) and "name" in entry else None

    def undo_last_removal(self) -> dict | bool | None:
        if not self._deleted_stack:
            return None
        entry = self._deleted_stack.pop()
        kind = entry.get("kind", "workspace")
        if kind == "added_items":
            removed = 0
            for rid in entry.get("row_ids") or []:
                if self.store.remove_workspace_item(rid) is not None:
                    removed += 1
            if self._selected_workspace_item_id in (entry.get("row_ids") or []):
                self._selected_workspace_item_id = ""
            self._update_undo_banner()
            self.refresh()
            self.workspace_changed.emit()
            if removed:
                self.status_message.emit(
                    f"Undid adding {entry.get('label', f'{removed} file(s)')} (originals untouched)"
                )
            return removed > 0
        if kind == "item":
            ok = self.store.restore_workspace_item_snapshot(entry["snapshot"])
            self._update_undo_banner()
            self.refresh()
            self.workspace_changed.emit()
            if ok:
                self.status_message.emit(f"Restored '{entry['label']}' to workspace")
            return ok
        if kind == "items_batch":
            snaps = sorted(entry.get("snapshots") or [], key=lambda s: (s.get("sort_order", 0), s.get("added_at", "")))
            restored_cnt = 0
            for snap in snaps:
                if self.store.restore_workspace_item_snapshot(snap):
                    restored_cnt += 1
            if restored_cnt:
                restored_ids = [str(s["id"]) for s in snaps if s.get("workspace_id") == self.active_workspace_id()]
                if restored_ids:
                    self._selected_row_ids = set(restored_ids)
                    self._selection_anchor_id = restored_ids[0]
                    self._focused_row_id = restored_ids[0]
            self._update_undo_banner()
            self.refresh()
            self.workspace_changed.emit()
            if restored_cnt:
                self.status_message.emit(
                    f"Restored {restored_cnt} reference{'s' if restored_cnt != 1 else ''} to workspace"
                )
            return restored_cnt > 0
        if kind == "reorder":
            self.store.reorder_workspace_items(str(entry["ws_id"]), list(entry["old_order"]))
            self._update_undo_banner()
            self.refresh()
            self.workspace_changed.emit()
            self.status_message.emit("Undid card reorder")
            return True
        if kind == "transfer":
            # Remove only the newly added target rows (never touch pre-existing duplicates!)
            for tid in entry.get("added_target_ids") or []:
                self.store.remove_workspace_item(str(tid))
            snaps = sorted(
                entry.get("removed_source_snaps") or [],
                key=lambda s: (s.get("sort_order", 0), s.get("added_at", "")),
            )
            for snap in snaps:
                self.store.restore_workspace_item_snapshot(snap)
            self._update_undo_banner()
            self.refresh()
            self.workspace_changed.emit()
            verb = "copy" if entry.get("copy") else "move"
            self.status_message.emit(f"Undid {verb} to '{entry.get('target_name', 'workspace')}'")
            return True
        snap = entry["snapshot"] if "snapshot" in entry else entry
        restored = self.store.restore_workspace_snapshot(snap)
        self._active_ws_id = self.store.get_active_workspace_id()
        self._selected_workspace_item_id = ""
        self._update_undo_banner()
        self.refresh()
        self.active_workspace_changed.emit(self._active_ws_id)
        self.workspace_changed.emit()
        self.status_message.emit(f"Restored workspace: {restored['name']}")
        return restored

    def _hide_undo_banner(self) -> None:
        self._banner_timer.stop()
        self.undo_banner.setVisible(False)

    def _elide_banner_text(self) -> None:
        if not self._banner_full_msg:
            return
        # Reserve room for workspace header, count pill, Undo button, and X button
        content_w = self.ws_content.width() if hasattr(self, "ws_content") else 640
        reserved = (
            self.toggle_list_btn.sizeHint().width()
            + self.header_label.sizeHint().width()
            + self.count_pill.sizeHint().width()
            + (self.temp_badge.sizeHint().width() if self.temp_badge.isVisible() else 0)
            + 265
        )
        max_lbl_w = max(90, min(420, content_w - reserved))
        elided = self.undo_banner_label.fontMetrics().elidedText(
            self._banner_full_msg, Qt.TextElideMode.ElideMiddle, max_lbl_w
        )
        self.undo_banner_label.setText(elided)
        self.undo_banner_label.setToolTip(self._banner_full_msg)
        self.undo_banner.setToolTip(self._banner_full_msg)

    def _update_undo_banner(self) -> None:
        if self._deleted_stack:
            top = self._deleted_stack[-1]
            kind = top.get("kind")
            if kind == "added_items":
                msg = f"Added {top.get('label', 'files')} to '{top.get('ws_name', 'workspace')}'."
            elif kind == "items_batch":
                msg = f"Removed {top.get('label', 'items')}."
            elif kind == "reorder":
                msg = f"Reordered {top.get('label', 'cards')}."
            elif kind == "transfer":
                msg = f"{top.get('label', 'Transferred items')}."
            elif kind == "item":
                msg = f"Removed '{top['label']}'."
            else:
                name = top.get("label") or top["workspace"]["name"]
                msg = f"Deleted workspace '{name}'."
            self._banner_full_msg = msg
            self._elide_banner_text()
            self.undo_banner.setVisible(True)
            # Enough time to notice, read the message, and linger a few seconds (6.5s–14s)
            duration_ms = max(6500, min(14000, 4500 + len(msg) * 70))
            self._banner_timer.start(duration_ms)
        else:
            self._banner_full_msg = ""
            self._hide_undo_banner()

    def _build_workspace_menu(self, ws_id: str) -> tuple[QMenu, dict]:
        """Single menu definition shared by the `⋯` button AND right-click on any workspace."""
        ws = self.store.get_workspace(ws_id)
        is_last = len(self.store.list_workspaces()) <= 1
        menu = QMenu(self)
        a_new = menu.addAction(lucide_icon("plus", size=14), "New Workspace\tCtrl+Shift+N")
        a_temp = menu.addAction(lucide_icon("clock", size=14), "New Temporary Workspace")
        menu.addSeparator()
        a_ren = menu.addAction(lucide_icon("pencil", size=14), "Rename\tF2")
        a_dup = menu.addAction(lucide_icon("copy-plus", size=14), "Duplicate Workspace")
        a_copy = menu.addAction(lucide_icon("copy", size=14), "Copy All Paths")
        a_clear = menu.addAction(lucide_icon("list-x", size=14), "Clear References…")
        is_temp = bool(ws.get("is_temp", 0)) if ws else False
        a_toggle = menu.addAction(
            lucide_icon("layers" if is_temp else "clock", size=14),
            "Convert to Saved Workspace" if is_temp else "Mark as Temporary",
        )
        menu.addSeparator()
        a_del = menu.addAction(lucide_icon("trash", size=14), "Delete Workspace…\tDel")
        a_del.setEnabled(not is_last)
        if is_last:
            a_del.setToolTip("Cannot delete the last remaining workspace")
        a_rail = menu.addAction(
            lucide_icon("panel-left", size=14),
            "Collapse Rail" if self._sidebar_expanded else "Expand Rail",
        )
        a_undo = None
        if self._deleted_stack:
            top = self._deleted_stack[-1]
            lbl = top.get("label") or top.get("workspace", {}).get("name", "item")
            prefix = "Undo Remove" if top.get("kind") == "item" else "Undo Delete"
            menu.addSeparator()
            a_undo = menu.addAction(lucide_icon("undo-2", size=14), f"{prefix} '{lbl}'")
        return menu, {
            "new": a_new,
            "temp": a_temp,
            "rename": a_ren,
            "duplicate": a_dup,
            "copy_paths": a_copy,
            "clear_refs": a_clear,
            "toggle": a_toggle,
            "delete": a_del,
            "rail": a_rail,
            "undo": a_undo,
        }

    def _show_ws_menu_at(self, ws_id: str, global_pos: QPoint) -> None:
        menu, acts = self._build_workspace_menu(ws_id)
        chosen = menu.exec(global_pos)
        if chosen is acts["new"]:
            self.create_new_workspace_inline(is_temp=False)
        elif chosen is acts["temp"]:
            self.create_temporary_workspace()
        elif chosen is acts["rename"]:
            self.begin_ws_inline_rename(ws_id)
        elif chosen is acts["duplicate"]:
            self.duplicate_workspace(ws_id)
        elif chosen is acts["copy_paths"]:
            self.copy_workspace_paths(ws_id)
        elif chosen is acts["clear_refs"]:
            self.clear_workspace_references_with_confirm(ws_id)
        elif chosen is acts["toggle"]:
            self.toggle_workspace_temp(ws_id)
        elif chosen is acts["delete"]:
            self.delete_workspace_with_confirm(ws_id)
        elif chosen is acts["rail"]:
            self.set_sidebar_visible(not self._sidebar_expanded)
        elif acts["undo"] is not None and chosen is acts["undo"]:
            self.undo_last_removal()

    def _show_more_menu(self) -> None:
        btn = self.sb_more_btn if self._sidebar_expanded else self.strip_more_btn
        pos = btn.mapToGlobal(QPoint(0, btn.height()))
        self._show_ws_menu_at(self.active_workspace_id(), pos)

    def _show_ws_context_menu(self, pos: QPoint) -> None:
        item = self.ws_list.itemAt(pos)
        ws_id = str(item.data(Qt.ItemDataRole.UserRole)) if item else self.active_workspace_id()
        self._show_ws_menu_at(ws_id, self.ws_list.mapToGlobal(pos))

    def _show_content_context_menu(self, pos: QPoint) -> None:
        sender = self.sender()
        widget = sender if isinstance(sender, QWidget) else self.cards_scroll
        menu = QMenu(self)
        a_add_files = menu.addAction(lucide_icon("plus", size=14), "Add Files…")
        paste_label = "Paste (Ctrl+V)"
        cb_mime = QApplication.clipboard().mimeData()
        if cb_mime is not None:
            cb_paths = [p for p in extract_drop_paths(cb_mime) if p.is_file()]
            if cb_paths:
                n = len(cb_paths)
                paste_label = f"Paste {n} File{'s' if n != 1 else ''} (Ctrl+V)"
            elif not QApplication.clipboard().image().isNull():
                paste_label = "Paste Screenshot (Ctrl+V)"
        a_paste = menu.addAction(lucide_icon("clipboard-paste", size=14), paste_label)
        a_add_sel = menu.addAction(lucide_icon("plus", size=14), "Add Selected Files")
        a_add_sel.setEnabled(bool(self.get_selected_explorer_paths()))
        menu.addSeparator()
        a_sel_all = menu.addAction(lucide_icon("square-check", size=14), "Select All\tCtrl+A")
        a_sel_all.setEnabled(bool(self._selection_order))
        a_filter = menu.addAction(lucide_icon("search", size=14), "Filter\tCtrl+F")
        a_copy_all = menu.addAction(lucide_icon("copy", size=14), "Copy All Paths")
        a_copy_all.setEnabled(bool(self.store.list_workspace_items(self.active_workspace_id())))
        menu.addSeparator()
        a_clear = menu.addAction(lucide_icon("list-x", size=14), "Clear References…")
        a_clear.setEnabled(bool(self.store.list_workspace_items(self.active_workspace_id())))
        a_undo = None
        if self._deleted_stack:
            top = self._deleted_stack[-1]
            kind = top.get("kind")
            lbl = top.get("label") or top.get("workspace", {}).get("name", "item")
            if kind == "added_items":
                undo_txt = f"Undo Add {lbl}"
            elif kind == "items_batch":
                undo_txt = f"Undo Remove {lbl}"
            elif kind == "reorder":
                undo_txt = "Undo Reorder"
            elif kind == "transfer":
                undo_txt = f"Undo {lbl}"
            elif kind == "item":
                undo_txt = f"Undo Remove '{lbl}'"
            else:
                undo_txt = f"Undo Delete '{lbl}'"
            menu.addSeparator()
            a_undo = menu.addAction(lucide_icon("undo-2", size=14), undo_txt)
        chosen = menu.exec(widget.mapToGlobal(pos))
        if chosen is a_add_files:
            self.add_files_dialog()
        elif chosen is a_paste:
            self.paste_from_clipboard()
        elif chosen is a_add_sel:
            self.add_current_selection()
        elif chosen is a_sel_all:
            self.select_all_cards()
        elif chosen is a_filter:
            self.open_inline_filter()
        elif chosen is a_copy_all:
            self.copy_workspace_paths()
        elif chosen is a_clear:
            self.clear_references_with_batch_undo()
        elif a_undo is not None and chosen is a_undo:
            self.undo_last_removal()

    @property
    def _selected_workspace_item_id(self) -> str:
        if self._selection_anchor_id in self._selected_row_ids:
            return self._selection_anchor_id
        for rid in self._selection_order:
            if rid in self._selected_row_ids:
                return rid
        return ""

    @_selected_workspace_item_id.setter
    def _selected_workspace_item_id(self, value: str) -> None:
        if value:
            self._selected_row_ids = {value}
            self._selection_anchor_id = value
        else:
            self._selected_row_ids.clear()
            self._selection_anchor_id = ""

    def selected_row_ids(self) -> list[str]:
        return [rid for rid in self._selection_order if rid in self._selected_row_ids]

    def focused_row_id(self) -> str:
        if self._focused_row_id in self._selection_order:
            return self._focused_row_id
        return self._selected_workspace_item_id

    def tray_has_focus(self) -> bool:
        return bool(self.cards_holder.hasFocus() or self.cards_scroll.hasFocus())

    def focus_tray(self, reason: Qt.FocusReason = Qt.FocusReason.ShortcutFocusReason) -> None:
        self.cards_holder.setFocus(reason)
        if not self._focused_row_id and self._selection_order:
            self._focused_row_id = (
                self._selection_anchor_id if self._selection_anchor_id in self._selection_order else self._selection_order[0]
            )
        self._sync_card_selection_visuals()

    def _sync_card_selection_visuals(self) -> None:
        has_kb_focus = self.tray_has_focus()
        for rid, card in self._cards_by_row_id.items():
            try:
                card.set_selected(rid in self._selected_row_ids)
                card.set_kb_focused(has_kb_focus and rid == self._focused_row_id)
            except RuntimeError:
                pass

    def select_all_cards(self) -> int:
        if not self._selection_order:
            return 0
        self._selected_row_ids = set(self._selection_order)
        if self._selection_anchor_id not in self._selection_order:
            self._selection_anchor_id = self._selection_order[0]
        if self._focused_row_id not in self._selection_order:
            self._focused_row_id = self._selection_order[0]
        self._sync_card_selection_visuals()
        return len(self._selected_row_ids)

    def tray_row_order_geometry(self) -> list[list[str]]:
        """Return laid-out visual rows of card row_ids from FlowLayout geometry."""
        entries: list[tuple[int, int, str]] = []
        for rid in self._selection_order:
            card = self._cards_by_row_id.get(rid)
            if card is None:
                continue
            try:
                geo = card.geometry()
            except RuntimeError:
                continue
            entries.append((geo.top(), geo.left(), rid))
        if not entries:
            return []
        entries.sort(key=lambda t: (t[0], t[1]))
        rows: list[list[tuple[int, str]]] = []
        row_tops: list[int] = []
        for top, left, rid in entries:
            if not rows or abs(top - row_tops[-1]) > 8:
                rows.append([(left, rid)])
                row_tops.append(top)
            else:
                rows[-1].append((left, rid))
        return [[rid for _l, rid in sorted(r, key=lambda x: x[0])] for r in rows]

    def _ensure_card_visible(self, row_id: str) -> None:
        card = self._cards_by_row_id.get(row_id)
        if card is not None:
            try:
                self.cards_scroll.ensureWidgetVisible(card, 12, 12)
            except RuntimeError:
                pass

    def _apply_tray_navigation(self, target_id: str, flat: list[str], mods) -> None:
        has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if has_shift and target_id in flat:
            anchor = self._selection_anchor_id if self._selection_anchor_id in flat else (
                self._focused_row_id if self._focused_row_id in flat else target_id
            )
            self._selection_anchor_id = anchor
            i1 = flat.index(anchor)
            i2 = flat.index(target_id)
            lo, hi = (i1, i2) if i1 <= i2 else (i2, i1)
            span = set(flat[lo : hi + 1])
            if has_ctrl:
                self._selected_row_ids.update(span)
            else:
                self._selected_row_ids = span
            self._focused_row_id = target_id
        elif has_ctrl:
            # Move keyboard focus ring only; keep existing multi-selection intact
            self._focused_row_id = target_id
        else:
            self._selected_row_ids = {target_id}
            self._selection_anchor_id = target_id
            self._focused_row_id = target_id
        self._sync_card_selection_visuals()
        self._ensure_card_visible(target_id)

    def copy_selected_paths_text(self) -> int:
        """Copy full disk path(s) of selected cards as plain text (Ctrl+Shift+C)."""
        sel_ids = set(self.selected_row_ids())
        if not sel_ids and self._focused_row_id:
            sel_ids = {self._focused_row_id}
        if not sel_ids:
            return 0
        paths: list[str] = []
        for it in self.store.list_workspace_items(self.active_workspace_id()):
            if it["workspace_id"] in sel_ids and it["item_type"] == "file":
                rec = it.get("record") or {}
                rp = str(rec.get("resolved_path") or "")
                if rp:
                    paths.append(rp)
        if not paths:
            self.status_message.emit("No disk file paths in selection.")
            return 0
        QApplication.clipboard().setText("\n".join(paths))
        n = len(paths)
        self.status_message.emit(f"Copied {n} path{'s' if n != 1 else ''}")
        return n

    def remove_selected_cards_with_guard(self) -> int:
        """Remove selected (or focused) references from active workspace. Never touches disk."""
        sel_ids = self.selected_row_ids()
        if not sel_ids and self._focused_row_id in self._selection_order:
            sel_ids = [self._focused_row_id]
        if not sel_ids:
            return 0
        if len(sel_ids) > 5:
            from app.ui.dialog_base import ask_confirm

            if not ask_confirm(
                self,
                "Remove References",
                f"Remove {len(sel_ids)} references from '{self.active_workspace_name()}'?\n\n"
                "Your real design files on disk will NOT be moved or deleted.\n"
                "You can undo this with Ctrl+Z.",
                confirm_text="Remove",
                danger=True,
            ):
                return 0
        items_by_id = {it["workspace_id"]: it for it in self.store.list_workspace_items(self.active_workspace_id())}
        removed_snaps: list[dict] = []
        last_name = "item"
        # Pick a sensible next focus target after removal
        old_order = list(self._selection_order)
        sel_set = set(sel_ids)
        next_focus = ""
        if sel_ids:
            first_idx = min(old_order.index(r) for r in sel_ids if r in old_order)
            for r in old_order[first_idx:]:
                if r not in sel_set:
                    next_focus = r
                    break
            if not next_focus:
                for r in reversed(old_order[:first_idx]):
                    if r not in sel_set:
                        next_focus = r
                        break
        for rid in sel_ids:
            it = items_by_id.get(rid)
            if it is not None:
                last_name = str(it.get("name") or last_name)
            snap = self.store.remove_workspace_item(rid)
            if snap is not None:
                removed_snaps.append(snap)
        if not removed_snaps:
            return 0
        if len(removed_snaps) == 1:
            self._deleted_stack.append({"kind": "item", "snapshot": removed_snaps[0], "label": last_name})
            msg = f"Removed '{last_name}' — Ctrl+Z to undo (original file untouched)"
        else:
            n = len(removed_snaps)
            self._deleted_stack.append(
                {
                    "kind": "items_batch",
                    "snapshots": removed_snaps,
                    "label": f"{n} items",
                }
            )
            msg = f"Removed {n} references — Ctrl+Z to undo (originals untouched)"
        self._selected_row_ids.clear()
        self._selection_anchor_id = ""
        self._focused_row_id = next_focus
        self._update_undo_banner()
        self.refresh()
        self.workspace_changed.emit()
        self.status_message.emit(msg)
        return len(removed_snaps)

    def _activate_focused_or_selected(self) -> None:
        from app.services.filesystem import (
            RASTER_PREVIEW_EXTENSIONS,
            open_in_coreldraw,
            open_in_default_app,
        )

        target_ids = self.selected_row_ids()
        if not target_ids and self._focused_row_id in self._selection_order:
            target_ids = [self._focused_row_id]
        if not target_ids:
            return
        items_by_id = {it["workspace_id"]: it for it in self.store.list_workspace_items(self.active_workspace_id())}
        if len(target_ids) == 1:
            it = items_by_id.get(target_ids[0])
            if it is not None:
                if it["item_type"] == "screenshot":
                    self.item_edit_requested.emit("screenshot", str(it["item_id"]))
                    return
                rp = str((it.get("record") or {}).get("resolved_path") or "")
                if rp and Path(rp).suffix.lower() in RASTER_PREVIEW_EXTENSIONS:
                    self.item_edit_requested.emit("file", str(it["item_id"]))
                    return
        file_paths: list[Path] = []
        shots: list[tuple[str, str]] = []
        for rid in target_ids:
            it = items_by_id.get(rid)
            if it is None:
                continue
            if it["item_type"] == "file":
                rp = str((it.get("record") or {}).get("resolved_path") or "")
                if rp:
                    file_paths.append(Path(rp))
            else:
                shots.append((rid, str(it["item_id"])))
        if len(file_paths) > 5:
            from app.ui.dialog_base import ask_confirm

            if not ask_confirm(
                self,
                "Open Multiple Files",
                f"Open {len(file_paths)} files in their default apps?",
                confirm_text=f"Open {len(file_paths)}",
            ):
                return
        last_msg = ""
        for fp in file_paths:
            _ok, msg = open_in_coreldraw(fp) if fp.suffix.lower() == ".cdr" else open_in_default_app(fp)
            if msg:
                last_msg = msg
        if not file_paths and shots:
            _rid, sid = shots[0]
            self.item_edit_requested.emit("screenshot", sid)
            return
        if last_msg:
            self.status_message.emit(last_msg)

    def _on_card_kind_icon_clicked(self, row_id: str, item_type: str, item_id: str) -> None:
        if item_type == "file":
            rec = self.store.get_file_record(item_id)
            if rec and rec.get("resolved_path"):
                self.reveal_in_browser_requested.emit(str(rec["resolved_path"]))
            return
        self.quick_preview_requested.emit(row_id)

    def _handle_tray_key_event(self, key: int, mods) -> bool:
        has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        if has_alt:
            return False
        if has_ctrl and key == Qt.Key.Key_A and not has_shift:
            self.select_all_cards()
            return True
        if has_ctrl and key == Qt.Key.Key_F and not has_shift:
            self.open_inline_filter()
            return True
        if (key == Qt.Key.Key_F10 and has_shift) or (key == Qt.Key.Key_Menu and not has_ctrl):
            target = self.focused_row_id()
            card = self._cards_by_row_id.get(target) if target else None
            if card is not None:
                gpos = card.mapToGlobal(card.rect().center())
                self._on_card_context_menu(card.workspace_id, card.item_type, card.item_id, gpos)
            else:
                self._show_content_context_menu(QPoint(24, 24))
            return True
        if has_ctrl and key == Qt.Key.Key_C and has_shift:
            self.copy_selected_paths_text()
            return True
        if has_ctrl and key == Qt.Key.Key_Z and not has_shift:
            if self.undo_last_removal():
                return True
            self.status_message.emit("Nothing to undo.")
            return True
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and not has_ctrl:
            self.remove_selected_cards_with_guard()
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not has_ctrl:
            self._activate_focused_or_selected()
            return True
        if key == Qt.Key.Key_Space:
            target = self.focused_row_id()
            if has_ctrl:
                if target and target in self._selection_order:
                    if target in self._selected_row_ids:
                        self._selected_row_ids.discard(target)
                    else:
                        self._selected_row_ids.add(target)
                    self._selection_anchor_id = target
                    self._focused_row_id = target
                    self._sync_card_selection_visuals()
                    self._ensure_card_visible(target)
                return True
            if target and target in self._selection_order:
                self.quick_preview_requested.emit(target)
            return True
        if key not in (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
            Qt.Key.Key_Home,
            Qt.Key.Key_End,
        ):
            return False
        rows = self.tray_row_order_geometry()
        if not rows:
            return False
        flat = [rid for r in rows for rid in r]
        cur_id = self._focused_row_id if self._focused_row_id in flat else (
            self._selection_anchor_id if self._selection_anchor_id in flat else ""
        )
        if not cur_id:
            self._apply_tray_navigation(flat[0], flat, mods)
            return True
        if key == Qt.Key.Key_Home:
            self._apply_tray_navigation(flat[0], flat, mods)
            return True
        if key == Qt.Key.Key_End:
            self._apply_tray_navigation(flat[-1], flat, mods)
            return True
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            idx = flat.index(cur_id)
            nxt = max(0, min(len(flat) - 1, idx + (-1 if key == Qt.Key.Key_Left else 1)))
            self._apply_tray_navigation(flat[nxt], flat, mods)
            return True
        # Up / Down using real laid-out visual row/col geometry
        cur_r, cur_c = 0, 0
        for ri, row in enumerate(rows):
            if cur_id in row:
                cur_r, cur_c = ri, row.index(cur_id)
                break
        if key == Qt.Key.Key_Up:
            tgt_r = max(0, cur_r - 1)
        else:
            tgt_r = min(len(rows) - 1, cur_r + 1)
        tgt_c = min(cur_c, len(rows[tgt_r]) - 1)
        self._apply_tray_navigation(rows[tgt_r][tgt_c], flat, mods)
        return True

    def clear_selection(self) -> None:
        if not self._selected_row_ids and not self._selection_anchor_id:
            return
        self._selected_row_ids.clear()
        self._selection_anchor_id = ""
        self._sync_card_selection_visuals()

    def is_widget_on_card(self, widget: QWidget | None) -> bool:
        cur = widget
        while cur is not None and cur is not self:
            if isinstance(cur, _WorkspaceCard):
                return True
            cur = cur.parentWidget()
        return False

    def _on_card_clicked(self, workspace_id: str, item_type: str, item_id: str, modifiers=None) -> None:
        mods = modifiers if modifiers is not None else Qt.KeyboardModifier.NoModifier
        has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if has_shift and self._selection_anchor_id in self._selection_order and workspace_id in self._selection_order:
            i1 = self._selection_order.index(self._selection_anchor_id)
            i2 = self._selection_order.index(workspace_id)
            lo, hi = (i1, i2) if i1 <= i2 else (i2, i1)
            span = set(self._selection_order[lo : hi + 1])
            if has_ctrl:
                self._selected_row_ids.update(span)
            else:
                self._selected_row_ids = span
        elif has_ctrl:
            if workspace_id in self._selected_row_ids:
                self._selected_row_ids.discard(workspace_id)
            else:
                self._selected_row_ids.add(workspace_id)
            self._selection_anchor_id = workspace_id
        else:
            self._selected_row_ids = {workspace_id}
            self._selection_anchor_id = workspace_id
        self._focused_row_id = workspace_id
        self.cards_holder.setFocus(Qt.FocusReason.MouseFocusReason)
        self._sync_card_selection_visuals()
        if workspace_id in self._selected_row_ids:
            self.item_selected.emit(item_type, item_id)

    def _on_card_double_clicked(self, workspace_id: str, item_type: str, item_id: str) -> None:
        self._selected_row_ids = {workspace_id}
        self._selection_anchor_id = workspace_id
        self._sync_card_selection_visuals()
        self.item_edit_requested.emit(item_type, item_id)

    def _build_card_context_menu(self, row_id: str, item_type: str, item_id: str) -> tuple[QMenu, dict]:
        """Build full capability-guarded reference-only context menu (zero disk delete actions!)."""
        from app.services.filesystem import RASTER_PREVIEW_EXTENSIONS

        if row_id not in self._selected_row_ids:
            self._selected_row_ids = {row_id}
            self._selection_anchor_id = row_id
            self._focused_row_id = row_id
            self._sync_card_selection_visuals()
        sel_ids = self.selected_row_ids()
        sel_count = len(sel_ids)
        active_ws = self.active_workspace_id()
        card = self._cards_by_row_id.get(row_id)
        hlth = card.health_state() if card is not None else "ok"

        menu = QMenu(self)
        handlers: dict = {}

        is_single_image_file = False
        if sel_count == 1 and item_type == "file":
            rec = self.store.get_file_record(item_id)
            is_single_image_file = bool(
                rec and Path(rec["resolved_path"]).suffix.lower() in RASTER_PREVIEW_EXTENSIONS
            )

        if sel_count == 1 and item_type == "screenshot":
            handlers["open"] = menu.addAction(lucide_icon("pencil", size=14), "Open in Image Editor\tEnter")
        elif is_single_image_file:
            handlers["open"] = menu.addAction(lucide_icon("pencil", size=14), "Open in Image Editor\tEnter")
            handlers["open_external"] = menu.addAction(lucide_icon("external-link", size=14), "Open in External App")
        else:
            handlers["open"] = menu.addAction(lucide_icon("external-link", size=14), "Open\tEnter")
        a_preview = menu.addAction(lucide_icon("eye", size=14), "Quick Preview\tSpace")
        handlers["preview"] = a_preview
        a_note = menu.addAction(lucide_icon("file-text", size=14), "Edit Item Note & Labels…")
        handlers["note"] = a_note

        if item_type == "file":
            menu.addSeparator()
            a_rev_app = menu.addAction(lucide_icon("folder", size=14), "Reveal in Labelit Browser")
            handlers["reveal_browser"] = a_rev_app
            a_rev_win = menu.addAction(lucide_icon("folder-open", size=14), "Reveal in Windows Explorer")
            a_rev_win.setEnabled(hlth not in ("missing", "offline"))
            handlers["reveal_explorer"] = a_rev_win
            if hlth == "missing":
                handlers["locate"] = menu.addAction(lucide_icon("search", size=14), "Locate…")
            elif hlth == "offline":
                handlers["retry"] = menu.addAction(lucide_icon("refresh-cw", size=14), "Retry Check")

        other_ws = [ws for ws in self.store.list_workspaces() if str(ws["id"]) != active_ws]
        move_map: dict = {}
        copy_map: dict = {}
        if other_ws:
            menu.addSeparator()
            move_menu = menu.addMenu(lucide_icon("folder-output", size=14), "Move to Workspace")
            copy_menu = menu.addMenu(lucide_icon("copy-plus", size=14), "Copy to Workspace")
            for ws in other_ws:
                wid = str(ws["id"])
                wname = str(ws["name"])
                move_map[move_menu.addAction(wname)] = wid
                copy_map[copy_menu.addAction(wname)] = wid
        handlers["move_map"] = move_map
        handlers["copy_map"] = copy_map

        status_menu = menu.addMenu(lucide_icon("circle-check", size=14), "Set Status")
        status_map = {}
        for skey, slbl in (("unlabeled", "Unlabeled"), ("in_progress", "In Progress"), ("done", "Done")):
            status_map[status_menu.addAction(slbl)] = skey
        handlers["status_map"] = status_map

        if item_type == "file" or sel_count > 1:
            menu.addSeparator()
            handlers["copy_path"] = menu.addAction(lucide_icon("copy", size=14), "Copy Path\tCtrl+Shift+C")

        menu.addSeparator()
        rem_label = f"Remove {sel_count} References\tDel" if sel_count > 1 else "Remove Reference\tDel"
        handlers["remove"] = menu.addAction(lucide_icon("x", size=14), rem_label)
        handlers["sel_ids"] = sel_ids
        return menu, handlers

    def _on_card_context_menu(self, row_id: str, item_type: str, item_id: str, global_pos) -> None:
        from app.services.win_nav import reveal_in_windows_explorer

        menu, h = self._build_card_context_menu(row_id, item_type, item_id)
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        sel_ids = h["sel_ids"]
        if chosen is h.get("open"):
            self._activate_focused_or_selected()
        elif chosen is h.get("open_external"):
            from app.services.filesystem import open_in_default_app

            rec = self.store.get_file_record(item_id)
            if rec and rec.get("resolved_path"):
                _ok, msg = open_in_default_app(Path(str(rec["resolved_path"])))
                if msg:
                    self.status_message.emit(msg)
        elif chosen is h.get("preview"):
            self.quick_preview_requested.emit(row_id)
        elif chosen is h.get("note"):
            self.item_note_requested.emit(item_type, item_id)
        elif chosen is h.get("edit"):
            self.item_edit_requested.emit(item_type, item_id)
        elif chosen is h.get("reveal_browser"):
            rec = self.store.get_file_record(item_id)
            if rec and rec.get("resolved_path"):
                self.reveal_in_browser_requested.emit(str(rec["resolved_path"]))
        elif chosen is h.get("reveal_explorer"):
            rec = self.store.get_file_record(item_id)
            if rec and rec.get("resolved_path"):
                fp = Path(str(rec["resolved_path"]))
                _ok, msg = reveal_in_windows_explorer(fp if fp.exists() else fp.parent)
                if msg:
                    self.status_message.emit(msg)
        elif chosen is h.get("locate"):
            self.locate_missing_file(row_id, item_id)
        elif chosen is h.get("retry"):
            self.retry_item_check(row_id)
        elif chosen in h["move_map"]:
            self.transfer_cards_to_workspace(
                h["move_map"][chosen], self.active_workspace_id(), sel_ids, copy=False
            )
        elif chosen in h["copy_map"]:
            self.transfer_cards_to_workspace(
                h["copy_map"][chosen], self.active_workspace_id(), sel_ids, copy=True
            )
        elif chosen in h["status_map"]:
            new_st = h["status_map"][chosen]
            items_by_id = {it["workspace_id"]: it for it in self.store.list_workspace_items(self.active_workspace_id())}
            updated = 0
            for rid in sel_ids:
                it = items_by_id.get(rid)
                if it is not None and self.store.set_workspace_item_status(it["item_type"], it["item_id"], new_st):
                    updated += 1
            if updated:
                self.refresh()
                self.workspace_changed.emit()
                self.status_message.emit(f"Set status to '{new_st.replace('_', ' ').title()}' on {updated} item(s)")
        elif chosen is h.get("copy_path"):
            self.copy_selected_paths_text()
        elif chosen is h.get("remove"):
            self.remove_selected_cards_with_guard()

    def _on_remove_clicked(self, workspace_id: str) -> None:
        name = "item"
        items_now = self.store.list_workspace_items(self.active_workspace_id())
        for it in items_now:
            if it["workspace_id"] == workspace_id:
                name = it["name"]
                break
        snap = self.store.remove_workspace_item(workspace_id)
        if snap is not None:
            self._deleted_stack.append({"kind": "item", "snapshot": snap, "label": name})
        if self._selected_workspace_item_id == workspace_id:
            self._selected_workspace_item_id = ""
        self._update_undo_banner()
        self.workspace_changed.emit()
        self.status_message.emit(f"Removed '{name}' — click Undo to restore (original file untouched)")
        # Quick non-blocking fade-out before reflow (DB & undo stack are already updated!)
        card = self._cards_by_row_id.get(workspace_id)
        if (
            card is not None
            and self.isVisible()
            and len(items_now) <= 24
            and anim_duration(110) > 0
        ):
            animate_opacity(card, 1.0, 0.0, 110, clear_effect_on_finish=False, on_finished=self.refresh)
        else:
            self.refresh()

    def selected_file_path(self) -> Path | None:
        if not self._selected_workspace_item_id:
            return None
        for it in self.store.list_workspace_items(self.active_workspace_id()):
            if it["workspace_id"] == self._selected_workspace_item_id and it["item_type"] == "file":
                rec = it.get("record") or {}
                rp = rec.get("resolved_path") or ""
                if rp:
                    return Path(rp)
        return None

    def copy_item_to_clipboard(self, item_type: str, item_id: str, *, is_cut: bool = False) -> bool:
        if item_type != "file":
            return False
        rec = self.store.get_file_record(item_id)
        if not rec:
            return False
        fp = Path(rec["resolved_path"])
        mime = QMimeData()
        mime.setData("application/x-labelit-paths", str(fp).encode("utf-8"))
        mime.setUrls([QUrl.fromLocalFile(str(fp))])
        QApplication.clipboard().setMimeData(mime)
        if is_cut:
            self.status_message.emit(f"Cut treated as copy — '{fp.name}' path on clipboard (original untouched)")
        else:
            self.status_message.emit(f"Copied '{fp.name}' path to clipboard")
        return True

    def copy_selected_file_to_clipboard(self, *, is_cut: bool = False) -> bool:
        sel_ids = set(self._selected_row_ids)
        if not sel_ids:
            return False
        file_paths: list[Path] = []
        for it in self.store.list_workspace_items(self.active_workspace_id()):
            if it["workspace_id"] in sel_ids and it["item_type"] == "file":
                rec = it.get("record") or {}
                rp = rec.get("resolved_path") or ""
                if rp:
                    file_paths.append(Path(rp))
        if not file_paths:
            return False
        if len(file_paths) == 1:
            return self.copy_item_to_clipboard("file", next(
                it["item_id"] for it in self.store.list_workspace_items(self.active_workspace_id())
                if it["workspace_id"] in sel_ids and it["item_type"] == "file"
            ), is_cut=is_cut)
        mime = QMimeData()
        mime.setData("application/x-labelit-paths", "\n".join(str(p) for p in file_paths).encode("utf-8"))
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in file_paths])
        QApplication.clipboard().setMimeData(mime)
        verb = "Cut treated as copy" if is_cut else "Copied"
        self.status_message.emit(f"{verb} — {len(file_paths)} file paths on clipboard")
        return True

    def add_files(
        self,
        paths: list[Path],
        *,
        workspace_id: str | None = None,
        record_undo: bool = True,
    ) -> int:
        ws_id = workspace_id or self.active_workspace_id()
        target_ws = self.store.get_workspace(ws_id)
        target_name = target_ws["name"] if target_ws else self.active_workspace_name()
        added_rows: list[dict] = []
        skipped_names: list[str] = []
        seen_batch: set[str] = set()
        for p in paths:
            if not p.is_file():
                continue
            key = str(p).rstrip("\\/").lower()
            if key in seen_batch:
                skipped_names.append(p.name)
                continue
            seen_batch.add(key)
            entry = self.store.add_workspace_file(p, workspace_id=ws_id)
            if entry.get("already_present"):
                skipped_names.append(p.name)
            else:
                added_rows.append(entry)

        added = len(added_rows)
        skipped = len(skipped_names)
        if added:
            if record_undo:
                label = (
                    f"'{added_rows[0]['record']['name']}'"
                    if added == 1
                    else f"{added} files"
                )
                self._deleted_stack.append(
                    {
                        "kind": "added_items",
                        "ws_id": ws_id,
                        "ws_name": target_name,
                        "row_ids": [r["workspace_id"] for r in added_rows],
                        "label": label,
                    }
                )
                self._update_undo_banner()
            if ws_id == self.active_workspace_id():
                self._selected_workspace_item_id = added_rows[-1]["workspace_id"]
                if added <= 20:
                    self._pending_fade_in_ids = {r["workspace_id"] for r in added_rows}
            self.refresh()
            self.workspace_changed.emit()
            if skipped:
                self.status_message.emit(
                    f"Added {added} · {skipped} already in {target_name}"
                )
            else:
                self.status_message.emit(
                    f"Added {added} file{'s' if added != 1 else ''} to '{target_name}' (paths only)"
                )
        elif skipped == 1:
            self.status_message.emit(f"Already in {target_name}")
        elif skipped > 1:
            self.status_message.emit(f"{skipped} already in {target_name}")
        return added

    def add_current_selection(self) -> None:
        paths = self.get_selected_explorer_paths()
        if not paths:
            self.status_message.emit("Select one or more files in the list above first.")
            return
        self.add_files(paths)

    def paste_from_clipboard(self) -> bool:
        """Paste file paths (internal or Windows Explorer copy/cut) or a screenshot into the workspace.

        Ignores any Windows cut/move drop effect so original files are never moved, copied, or altered.
        """
        cb = QApplication.clipboard()
        mime = cb.mimeData()
        if mime is not None:
            raw_paths = extract_drop_paths(mime)
            if raw_paths:
                file_paths = [p for p in raw_paths if p.is_file()]
                if not file_paths:
                    self.status_message.emit(
                        "Only files can be pasted into a workspace (folders skipped)."
                    )
                    return False
                self.add_files(file_paths)
                return True
        if not cb.image().isNull():
            return self.paste_screenshot_from_clipboard()
        self.status_message.emit(
            "Nothing to paste. Copy files (Ctrl+C) or take a screenshot (Win+Shift+S) first."
        )
        return False

    def paste_screenshot_from_clipboard(self) -> bool:
        data = clipboard_image_to_png()
        if data is None:
            self.status_message.emit("No image found on clipboard. Press Win+Shift+S first, then Ctrl+V.")
            return False
        png_bytes, w, h = data
        ws_id = self.active_workspace_id()
        entry = self.store.add_workspace_screenshot(
            self.media_dir,
            png_bytes,
            width_px=w,
            height_px=h,
            source_kind="clipboard",
            workspace_id=ws_id,
        )
        self._selected_workspace_item_id = entry["workspace_id"]
        self._pending_fade_in_ids = {entry["workspace_id"]}
        self.refresh()
        self.workspace_changed.emit()
        self.item_selected.emit("screenshot", entry["item_id"])
        self.status_message.emit(
            f"Pasted {entry['record']['title']} into '{self.active_workspace_name()}'"
        )
        return True

    def clear_with_confirm(self) -> bool:
        ws_id = self.active_workspace_id()
        ws_name = self.active_workspace_name()
        items = self.store.list_workspace_items(ws_id)
        if not items:
            self.status_message.emit(f"Workspace '{ws_name}' is already empty.")
            return False
        from app.ui.dialog_base import ask_confirm

        if not ask_confirm(
            self,
            "Clear Workspace",
            f"Remove all {len(items)} item(s) from '{ws_name}'?\n\n"
            "Your real design files and saved labels will NOT be deleted.",
            confirm_text="Clear",
            danger=True,
        ):
            return False
        self.store.clear_workspace(ws_id)
        self._selected_workspace_item_id = ""
        self.refresh()
        self.workspace_changed.emit()
        self.status_message.emit(f"Cleared workspace '{ws_name}'")
        return True

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
            return
        if _can_accept_mime(mime):
            self._set_tray_drop_active(True)
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
            return
        if _can_accept_mime(mime):
            self._set_tray_drop_active(True)
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self.clear_drag_visuals()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime is not None and mime.hasFormat(_WS_CARD_REORDER_MIME):
            decoded = decode_card_reorder_mime(mime)
            pos = self._map_obj_pos_to_holder(self, event.position().toPoint())
            idx = self.compute_card_insert_index(pos)
            self.clear_drag_visuals()
            if decoded is not None and decoded[0] == self.active_workspace_id():
                self.reorder_cards(decoded[1], idx)
                event.setDropAction(Qt.DropAction.MoveAction)
                event.accept()
                return
            event.ignore()
            return
        self.clear_drag_visuals()
        paths = extract_drop_paths(mime)
        if paths:
            self.add_files(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)
