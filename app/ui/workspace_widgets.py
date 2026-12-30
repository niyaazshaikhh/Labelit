"""Workspace card, rail tile, inline rename, reorder list, and check task."""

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
