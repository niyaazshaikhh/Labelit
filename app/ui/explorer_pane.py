"""File explorer pane: drive/folder tree, breadcrumbs, search, sort, list & grid views."""

from __future__ import annotations

import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from typing import Literal

from PySide6.QtCore import (
    QDir,
    QEvent,
    QFileSystemWatcher,
    QMimeData,
    QModelIndex,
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
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QDrag,
    QFontMetrics,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileSystemModel,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.services.filesystem import format_size
from app.services.thumbnails import ThumbnailService
from app.services.win_icons import is_hidden_or_system
from app.services.win_nav import (
    delete_path_permanently,
    get_local_and_mapped_drives,
    get_network_drive_roots,
    is_drive_root,
    is_network_or_unc_path,
    is_protected_system_path,
    next_new_folder_name,
    open_windows_properties,
    resolve_collision_path,
    reveal_in_windows_explorer,
    send_folder_to_recycle_bin,
    validate_windows_folder_name,
)
from app.ui.icons import lucide_icon, lucide_pixmap, status_icon_name_and_color
from app.ui.theme import theme_colors
from app.ui.visuals import status_shape_icon, status_tooltip

_ROLE_PATH = Qt.ItemDataRole.UserRole
_ROLE_IS_DIR = Qt.ItemDataRole.UserRole + 1
_ROLE_STATUS = Qt.ItemDataRole.UserRole + 2
_ROLE_HAS_PREVIEW = Qt.ItemDataRole.UserRole + 3
_ROLE_IS_CUT = Qt.ItemDataRole.UserRole + 4
_ROLE_EXT = Qt.ItemDataRole.UserRole + 5

_SORT_DISPLAY_LABELS = {
    ("name", False): "Sort: Name (Ascending)",
    ("name", True): "Sort: Name (Descending)",
    ("mtime", True): "Sort: Modified (Newest first)",
    ("mtime", False): "Sort: Modified (Oldest first)",
    ("size", True): "Sort: Size (Largest first)",
    ("ext", False): "Sort: Type (Ascending)",
    ("status", False): "Sort: Status (Ascending)",
}

_STATUS_LABEL = {
    "unlabeled": "Unlabeled",
    "in_progress": "In Progress",
    "done": "Done",
}
_STATUS_COLOR = {
    "unlabeled": "#8B8B8B",
    "in_progress": "#CCA700",
    "done": "#73C991",
}
_STATUS_NAME_COLOR = {
    "unlabeled": "#CCCCCC",
    "in_progress": "#CCA700",
    "done": "#73C991",
}
_STATUS_BG = {
    "unlabeled": "#00000000",
    "in_progress": "#2A2414",
    "done": "#18281E",
}

_FALLBACK_BADGE_COLORS = {
    ".cdr": "#1E8E5A",
    ".ai": "#D97706",
    ".eps": "#B45309",
    ".pdf": "#C93B3B",
    ".psd": "#2563EB",
    ".zip": "#475569",
    ".rar": "#475569",
    ".7z": "#475569",
    ".exe": "#334155",
    ".msi": "#334155",
    ".xlsx": "#15803D",
    ".csv": "#0F766E",
}


class _DirLoadSignals(QObject):
    finished = Signal(int, str, list, str, str)  # (generation, folder, entries, error_kind, error_msg)


class _DirLoadTask(QRunnable):
    """Off-UI-thread directory scanner supporting custom loader injection & cancellation tokens."""

    def __init__(
        self,
        generation: int,
        gen_fn,
        folder: str,
        show_hidden: bool,
        signals: _DirLoadSignals,
        custom_loader=None,
    ):
        super().__init__()
        self.generation = generation
        self._gen_fn = gen_fn
        self.folder = folder
        self.show_hidden = show_hidden
        self.signals = signals
        self._custom_loader = custom_loader

    def run(self) -> None:
        if self._gen_fn() != self.generation:
            return
        if callable(self._custom_loader):
            try:
                entries, err_kind, err_msg = self._custom_loader(self.folder, self.show_hidden)
            except PermissionError as exc:
                entries, err_kind, err_msg = [], "denied", str(exc) or "Access denied"
            except TimeoutError as exc:
                entries, err_kind, err_msg = [], "offline", str(exc) or "Timed out"
            except OSError as exc:
                kind = "denied" if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5 else "offline"
                entries, err_kind, err_msg = [], kind, str(exc)
            if self._gen_fn() == self.generation:
                self.signals.finished.emit(self.generation, self.folder, list(entries), str(err_kind or ""), str(err_msg or ""))
            return

        folder_p = Path(self.folder)
        raw_entries: list[dict] = []
        err_kind = ""
        err_msg = ""
        try:
            with os.scandir(_scan_path(folder_p)) as it:
                for entry in it:
                    if self._gen_fn() != self.generation:
                        return
                    entry_clean = _strip_extended_prefix(entry.path)
                    p = Path(entry_clean)
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                        st = entry.stat(follow_symlinks=False)
                        if not self.show_hidden and is_hidden_or_system(entry.name, st):
                            continue
                        size_val = 0 if is_dir else st.st_size
                        mtime_val = st.st_mtime
                    except OSError:
                        if not self.show_hidden and is_hidden_or_system(entry.name, None):
                            continue
                        try:
                            is_dir = p.is_dir()
                            size_val = 0
                            mtime_val = 0.0
                        except OSError:
                            continue
                    raw_entries.append(
                        {
                            "path": p,
                            "name": entry.name,
                            "is_dir": is_dir,
                            "ext": "" if is_dir else p.suffix.lower(),
                            "size": size_val,
                            "mtime": mtime_val,
                            "status": "" if is_dir else "unlabeled",
                        }
                    )
        except PermissionError as exc:
            err_kind = "denied"
            err_msg = str(exc) or "Access denied"
            raw_entries = []
        except OSError as exc:
            winerr = getattr(exc, "winerror", None)
            if winerr == 5:
                err_kind = "denied"
            elif winerr in (53, 64, 67, 121, 1231, 1232, 1909) or isinstance(exc, (FileNotFoundError, TimeoutError)):
                err_kind = "offline"
            else:
                err_kind = "error"
            err_msg = str(exc)
            raw_entries = []
        if self._gen_fn() != self.generation:
            return
        self.signals.finished.emit(self.generation, self.folder, raw_entries, err_kind, err_msg)


class _NumericItem(QTableWidgetItem):
    """Table item that sorts by a stored numeric key."""

    def __init__(self, text: str, sort_key: float | int):
        super().__init__(text)
        self._sort_key = sort_key

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericItem):
            return self._sort_key < other._sort_key
        return super().__lt__(other)


def _norm_folder(path: str | Path) -> str:
    """Normalize a folder path consistently across Windows drive letters & Qt slashes."""
    return os.path.normpath(str(path))


def _norm_key(path: str | Path) -> str:
    """Case-normalized key suitable for comparing paths on Windows."""
    return os.path.normcase(_norm_folder(path))


def _scan_path(folder: Path) -> str:
    """Return a path suitable for os.scandir on Windows, supporting >260 char deep paths."""
    s = _norm_folder(folder)
    if os.name == "nt" and len(s) >= 240 and not s.startswith("\\\\?\\"):
        if s.startswith("\\\\"):
            return "\\\\?\\UNC\\" + s[2:]
        return "\\\\?\\" + s
    return s


def _strip_extended_prefix(path_str: str) -> str:
    if path_str.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path_str[8:]
    if path_str.startswith("\\\\?\\"):
        return path_str[4:]
    return path_str


def _safe_format_mtime(mtime: float) -> str:
    try:
        return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
    except (OSError, ValueError, OverflowError):
        return ""


class _BrowserGridDelegate(QStyledItemDelegate):
    """Uniform card delegate guaranteeing visible 2-line labels, framed previews & dot badges."""

    def __init__(self, pane: "ExplorerPane"):
        super().__init__(pane.grid)
        self.pane = pane

    def card_metrics(self) -> dict[str, int]:
        s = self.pane._thumb_scale
        cell_w = max(108, int(round(148 * s)))
        thumb_h = max(62, int(round(94 * s)))
        label_h = max(34, int(round(38 * max(0.95, min(1.25, s)))))
        gap = 6
        pad_v = 6
        inset = 3
        cell_h = inset * 2 + pad_v * 2 + thumb_h + gap + label_h + 2
        return {
            "cell_w": cell_w,
            "cell_h": cell_h,
            "inset": inset,
            "pad_v": pad_v,
            "pad_h": 6,
            "thumb_h": thumb_h,
            "gap": gap,
            "label_h": label_h,
        }

    def card_rects(self, cell_rect: QRect) -> tuple[QRect, QRect, QRect]:
        m = self.card_metrics()
        card = cell_rect.adjusted(m["inset"], m["inset"], -m["inset"], -m["inset"])
        thumb = QRect(
            card.left() + m["pad_h"],
            card.top() + m["pad_v"],
            max(16, card.width() - m["pad_h"] * 2),
            m["thumb_h"],
        )
        label = QRect(
            card.left() + m["pad_h"],
            thumb.bottom() + m["gap"] + 1,
            max(16, card.width() - m["pad_h"] * 2),
            m["label_h"],
        )
        return card, thumb, label

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        m = self.card_metrics()
        return QSize(m["cell_w"], m["cell_h"])

    @staticmethod
    def _wrap_elided_two_lines(fm: QFontMetrics, text: str, max_w: int) -> list[str]:
        if max_w <= 4 or not text:
            return [text or ""]
        if fm.horizontalAdvance(text) <= max_w:
            return [text]
        best_break = -1
        for i, ch in enumerate(text):
            if ch in (" ", "-", "_", ".") and i > 0:
                if fm.horizontalAdvance(text[: i + 1].rstrip()) <= max_w:
                    best_break = i + 1
                else:
                    break
        if best_break == -1:
            lo, hi = 1, len(text)
            best_break = 1
            while lo <= hi:
                mid = (lo + hi) // 2
                if fm.horizontalAdvance(text[:mid]) <= max_w:
                    best_break = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
        line1 = text[:best_break].rstrip()
        rest = text[best_break:].lstrip()
        if not rest:
            return [line1]
        line2 = fm.elidedText(rest, Qt.TextElideMode.ElideMiddle, max_w)
        return [line1, line2]

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        c = self.pane._colors
        grid = self.pane.grid
        is_sel = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        has_focus = grid.hasFocus()
        is_kb_focus = has_focus and (index == grid.currentIndex())
        is_cut = bool(index.data(_ROLE_IS_CUT))
        is_dir = bool(index.data(_ROLE_IS_DIR))
        has_preview = bool(index.data(_ROLE_HAS_PREVIEW))
        status = str(index.data(_ROLE_STATUS) or "unlabeled")
        name = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        card_rect, thumb_rect, label_rect = self.card_rects(option.rect)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if is_cut:
            painter.setOpacity(0.50)

        # 1. Card background & state border (Rest / Hover / Selected / Unfocused Selected)
        if is_sel and has_focus:
            painter.setBrush(QColor(c["browser_card_sel"]))
            painter.setPen(QPen(QColor(c["browser_card_sel_border"]), 1))
            painter.drawRoundedRect(card_rect, 6, 6)
        elif is_sel:
            painter.setBrush(QColor(c["browser_card_sel_unfocused"]))
            painter.setPen(QPen(QColor(c["browser_card_sel_border"]), 1))
            painter.drawRoundedRect(card_rect, 6, 6)
        elif is_hover:
            painter.setBrush(QColor(c["browser_card_hover"]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(card_rect, 6, 6)

        # 2. Uniform darker thumbnail frame backdrop (crisp contrast behind white/transparent artwork)
        painter.setBrush(QColor(c["browser_thumb_bg"]))
        painter.setPen(QPen(QColor(c["browser_thumb_border"]), 1))
        painter.drawRoundedRect(thumb_rect, 5, 5)

        # 3. Aspect-preserving centered artwork OR capped crisp icon inside the frame
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QIcon) and not icon.isNull():
            inner = thumb_rect.adjusted(6, 6, -6, -6)
            pix = icon.pixmap(QSize(max(128, inner.width() * 2), max(128, inner.height() * 2)))
            if not pix.isNull():
                dpr = pix.devicePixelRatio() or 1.0
                nat_w = pix.width() / dpr
                nat_h = pix.height() / dpr
                if is_dir:
                    cap = max(36, int(min(inner.width(), inner.height()) * 0.72))
                    target_sz = QSize(cap, cap)
                elif not has_preview:
                    cap = max(32, min(48, int(min(inner.width(), inner.height()) * 0.62)))
                    target_sz = QSize(cap, cap)
                else:
                    target_sz = inner.size()
                scaled = pix.scaled(
                    target_sz,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                sw = int(round(scaled.width() / (scaled.devicePixelRatio() or 1.0)))
                sh = int(round(scaled.height() / (scaled.devicePixelRatio() or 1.0)))
                px = inner.left() + (inner.width() - sw) // 2
                py = inner.top() + (inner.height() - sh) // 2
                painter.drawPixmap(QRect(px, py, sw, sh), scaled)

        # 4. Crisp status dot badge (top-left of frame, matching WORKSPACE tray dot)
        if not is_dir and status in ("in_progress", "done"):
            dot_color = c["browser_done_dot"] if status == "done" else c["browser_in_ws_dot"]
            dot_sz = 9
            dx = thumb_rect.left() + 6
            dy = thumb_rect.top() + 6
            painter.setBrush(QColor(dot_color))
            painter.setPen(QPen(QColor(c["browser_thumb_bg"]), 1.5))
            painter.drawEllipse(dx, dy, dot_sz, dot_sz)

        # 4b. Crisp extension pill badge for non-preview design/archive/binary files
        ext = str(index.data(_ROLE_EXT) or "").lower()
        if not is_dir and not has_preview and ext in _FALLBACK_BADGE_COLORS:
            badge_text = ext.lstrip(".").upper()[:4]
            if badge_text:
                bf = option.font
                bf_small = painter.font()
                bf_small.setPointSizeF(max(6.5, (bf.pointSizeF() if bf.pointSizeF() > 0 else 9.0) * 0.72))
                bf_small.setBold(True)
                painter.setFont(bf_small)
                bfm = QFontMetrics(bf_small)
                bw = bfm.horizontalAdvance(badge_text) + 8
                bh = bfm.height() + 2
                bx = thumb_rect.right() - bw - 4
                by = thumb_rect.bottom() - bh - 4
                painter.setBrush(QColor(_FALLBACK_BADGE_COLORS[ext]))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(QRect(bx, by, bw, bh), 3, 3)
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(QRect(bx, by, bw, bh), int(Qt.AlignmentFlag.AlignCenter), badge_text)
                painter.setFont(bf)

        # 5. Always-visible aligned 2-line filename label (standard readable text — NOT yellow-only!)
        fg = QColor(c["browser_text_sel"] if is_sel else c["browser_text"])
        painter.setFont(option.font)
        painter.setPen(fg)
        fm = QFontMetrics(option.font)
        lines = self._wrap_elided_two_lines(fm, name, label_rect.width())
        line_h = fm.height()
        for li, line in enumerate(lines[:2]):
            lr = QRect(label_rect.left(), label_rect.top() + li * line_h, label_rect.width(), line_h)
            painter.drawText(
                lr,
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextSingleLine),
                line,
            )

        # 6. Crisp 1px inset keyboard focus ring
        if is_kb_focus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(c["browser_focus_ring"]), 1))
            painter.drawRoundedRect(card_rect.adjusted(1, 1, -1, -1), 5, 5)

        painter.restore()


def _make_drag_badge_pixmap(paths: list[str]) -> QPixmap:
    """Create a crisp translucent count pill for single/multi-select drags."""
    n = len(paths)
    if n == 1:
        p = Path(paths[0])
        lbl = p.name if len(p.name) <= 22 else p.name[:19] + "…"
    else:
        lbl = f"{n} items"
    pm = QPixmap(1, 1)
    from PySide6.QtGui import QFont

    f = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
    fm = QFontMetrics(f)
    w = min(220, max(68, fm.horizontalAdvance(lbl) + 22))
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
    p.drawText(QRect(8, 0, w - 16, h), int(Qt.AlignmentFlag.AlignCenter), lbl)
    p.end()
    return pm


class _BrowserRenameEdit(QLineEdit):
    """Inline file/folder rename editor isolated from browser shortcuts; stem-only pre-select."""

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
        reason = event.reason()
        if reason in (
            Qt.FocusReason.MouseFocusReason,
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
        ):
            self.cancel_requested.emit()
        super().focusOutEvent(event)


class _SmoothScroller(QObject):
    """Smooth eased wheel scrolling for QAbstractItemView (keeps Ctrl+Wheel zoom & trackpad 1:1)."""

    def __init__(self, view: QAbstractItemView, step_px: int = 68) -> None:
        super().__init__(view)
        self._view = view
        self._step_px = step_px
        self._target: float | None = None
        self._pos: float = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        sb = view.verticalScrollBar()
        sb.sliderPressed.connect(self.stop)

    def stop(self) -> None:
        self._timer.stop()
        self._target = None

    def handle_wheel(self, event) -> bool:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return False
        pd = event.pixelDelta()
        ad = event.angleDelta()
        # Leave horizontal-only gestures to the view / back-forward swipe filter
        if abs(pd.x()) > abs(pd.y()) or (pd.isNull() and abs(ad.x()) > abs(ad.y())):
            return False
        sb = self._view.verticalScrollBar()
        if sb.maximum() <= sb.minimum():
            return False
        # High-resolution trackpad / precision wheel: apply 1:1 immediately
        if not pd.isNull() and pd.y() != 0:
            self.stop()
            nv = max(sb.minimum(), min(sb.maximum(), sb.value() - pd.y()))
            sb.setValue(nv)
            event.accept()
            return True
        if ad.y() == 0:
            return False
        delta_px = -(ad.y() / 120.0) * self._step_px
        if self._target is None or not self._timer.isActive():
            self._pos = float(sb.value())
            self._target = self._pos
        else:
            # If user flipped scroll direction mid-glide, pivot from current position
            cur_dir = self._target - self._pos
            if (cur_dir > 0 and delta_px < 0) or (cur_dir < 0 and delta_px > 0):
                self._pos = float(sb.value())
                self._target = self._pos
        self._target = max(float(sb.minimum()), min(float(sb.maximum()), self._target + delta_px))
        if not self._timer.isActive():
            self._timer.start()
        event.accept()
        return True

    def _tick(self) -> None:
        if self._target is None:
            self._timer.stop()
            return
        sb = self._view.verticalScrollBar()
        diff = self._target - self._pos
        if abs(diff) < 0.75:
            sb.setValue(int(round(self._target)))
            self.stop()
            return
        self._pos += diff * 0.28
        sb.setValue(int(round(self._pos)))


class _DraggableTable(QTableWidget):
    """QTableWidget supporting reliable real-mouse drags into Workspace."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._drag_start_pos = None
        self._smooth_scroll = _SmoothScroller(self, step_px=56)

    def stop_smooth_scroll(self) -> None:
        self._smooth_scroll.stop()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._smooth_scroll.handle_wheel(event):
            return
        super().wheelEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._smooth_scroll.stop()
        super().hideEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.indexAt(event.position().toPoint()).isValid():
                self._drag_start_pos = event.position().toPoint()
            else:
                self._drag_start_pos = None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_start_pos is not None:
            if not (event.buttons() & Qt.MouseButton.LeftButton):
                self._drag_start_pos = None
                self.setState(QAbstractItemView.State.NoState)
                super().mouseMoveEvent(event)
                return
            if (event.position().toPoint() - self._drag_start_pos).manhattanLength() >= 8:
                self._drag_start_pos = None
                self.startDrag(Qt.DropAction.CopyAction)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = None
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._drag_start_pos = None
        if self.state() == QAbstractItemView.State.DragSelectingState:
            self.setState(QAbstractItemView.State.NoState)
        super().focusOutEvent(event)

    def startDrag(self, supportedActions) -> None:  # noqa: N802
        self._drag_start_pos = None
        self.setState(QAbstractItemView.State.NoState)
        paths: list[str] = []
        seen: set[int] = set()
        for item in self.selectedItems():
            r = item.row()
            if r in seen:
                continue
            seen.add(r)
            first = self.item(r, 0)
            if first:
                p = Path(first.data(Qt.ItemDataRole.UserRole))
                if p.is_file():
                    paths.append(str(p))
        if not paths:
            return
        mime = QMimeData()
        mime.setData("application/x-labelit-paths", "\n".join(paths).encode("utf-8"))
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(_make_drag_badge_pixmap(paths))
        drag.setHotSpot(QPoint(16, 13))
        try:
            drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.LinkAction, Qt.DropAction.CopyAction)
        finally:
            self._drag_start_pos = None
            self.setState(QAbstractItemView.State.NoState)
            self.viewport().update()


class _DraggableList(QListWidget):
    """QListWidget supporting drag-from-card into Workspace AND marquee drag on empty space."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._drag_start_pos: QPoint | None = None
        self._marquee_pending: bool = False
        self._marquee_active: bool = False
        self._marquee_origin_vp = QPoint()
        self._marquee_current_vp = QPoint()
        self._marquee_origin_content = QPoint()
        self._marquee_mods = Qt.KeyboardModifier.NoModifier
        self._marquee_pre_selected: set[int] = set()
        self._marquee_accent_hex: str = "#0078D4"
        self._marquee_autoscroll_timer = QTimer(self)
        self._marquee_autoscroll_timer.setInterval(30)
        self._marquee_autoscroll_timer.timeout.connect(self._tick_marquee_autoscroll)
        self._on_marquee_selection_cb = None
        self._smooth_scroll = _SmoothScroller(self, step_px=68)

    def stop_smooth_scroll(self) -> None:
        self._smooth_scroll.stop()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._smooth_scroll.handle_wheel(event):
            return
        super().wheelEvent(event)

    def set_marquee_accent(self, color_hex: str) -> None:
        self._marquee_accent_hex = color_hex or "#0078D4"

    def set_marquee_callback(self, cb) -> None:
        self._on_marquee_selection_cb = cb

    def stop_marquee(self) -> None:
        self._marquee_autoscroll_timer.stop()
        was_active = self._marquee_active
        self._marquee_pending = False
        self._marquee_active = False
        self._marquee_pre_selected = set()
        if self.state() in (
            QAbstractItemView.State.DragSelectingState,
            QAbstractItemView.State.DraggingState,
        ):
            self.setState(QAbstractItemView.State.NoState)
            was_active = True
        if was_active:
            self.viewport().update()

    def _marquee_rect_vp(self) -> QRect:
        scroll_y = self.verticalScrollBar().value()
        orig_vp = QPoint(self._marquee_origin_content.x(), self._marquee_origin_content.y() - scroll_y)
        return QRect(orig_vp, self._marquee_current_vp).normalized()

    def _apply_marquee_selection(self) -> None:
        rect = self._marquee_rect_vp()
        hit: set[int] = set()
        model = self.model()
        for r in range(self.count()):
            vr = self.visualRect(model.index(r, 0))
            if not vr.isEmpty() and rect.intersects(vr):
                hit.add(r)
        mods = self._marquee_mods
        if mods & Qt.KeyboardModifier.ControlModifier:
            target = self._marquee_pre_selected ^ hit
        elif mods & Qt.KeyboardModifier.ShiftModifier:
            target = self._marquee_pre_selected | hit
        else:
            target = hit
        self.blockSignals(True)
        for r in range(self.count()):
            it = self.item(r)
            if it is not None:
                it.setSelected(r in target)
        self.blockSignals(False)
        if callable(self._on_marquee_selection_cb):
            self._on_marquee_selection_cb(target)

    def _tick_marquee_autoscroll(self) -> None:
        if not self._marquee_active:
            self._marquee_autoscroll_timer.stop()
            return
        sb = self.verticalScrollBar()
        vp_h = self.viewport().height()
        y = self._marquee_current_vp.y()
        old_val = sb.value()
        if y < 28:
            step = max(4, (28 - y) // 2 + 4)
            sb.setValue(max(sb.minimum(), old_val - step))
        elif y > vp_h - 28:
            step = max(4, (y - (vp_h - 28)) // 2 + 4)
            sb.setValue(min(sb.maximum(), old_val + step))
        if sb.value() != old_val:
            self._apply_marquee_selection()
            self.viewport().update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if self.indexAt(pos).isValid():
                self._marquee_pending = False
                self._marquee_active = False
                self._drag_start_pos = pos
                super().mousePressEvent(event)
                return
            # Empty viewport press: arm marquee selection (only starts drag after >= 8px)
            self._drag_start_pos = None
            self._marquee_pending = True
            self._marquee_active = False
            self._marquee_origin_vp = pos
            self._marquee_current_vp = pos
            self._marquee_origin_content = QPoint(pos.x(), pos.y() + self.verticalScrollBar().value())
            self._marquee_mods = event.modifiers()
            self._marquee_pre_selected = {self.row(it) for it in self.selectedItems()}
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        left_down = bool(event.buttons() & Qt.MouseButton.LeftButton)
        if self._marquee_pending:
            if not left_down:
                self.stop_marquee()
                event.accept()
                return
            if (pos - self._marquee_origin_vp).manhattanLength() >= 8:
                self._marquee_pending = False
                self._marquee_active = True
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self._marquee_current_vp = pos
                self._marquee_autoscroll_timer.start()
                self._apply_marquee_selection()
                self.viewport().update()
            event.accept()
            return
        if self._marquee_active:
            if not left_down:
                self.stop_marquee()
                event.accept()
                return
            self._marquee_current_vp = pos
            self._apply_marquee_selection()
            self.viewport().update()
            event.accept()
            return
        if self._drag_start_pos is not None:
            if not left_down:
                self._drag_start_pos = None
                self.stop_marquee()
                super().mouseMoveEvent(event)
                return
            if (pos - self._drag_start_pos).manhattanLength() >= 8:
                self._drag_start_pos = None
                self.startDrag(Qt.DropAction.CopyAction)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = None
            self._marquee_autoscroll_timer.stop()
            if self._marquee_active:
                self._marquee_current_vp = event.position().toPoint()
                self._apply_marquee_selection()
                self.stop_marquee()
                event.accept()
                return
            if self._marquee_pending:
                mods = self._marquee_mods
                self._marquee_pending = False
                self._marquee_pre_selected = set()
                if not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
                    self.clearSelection()
                event.accept()
                return
            if self.state() == QAbstractItemView.State.DragSelectingState:
                self.setState(QAbstractItemView.State.NoState)
                self.viewport().update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._marquee_active:
            rect = self._marquee_rect_vp().intersected(self.viewport().rect())
            if not rect.isEmpty():
                p = QPainter(self.viewport())
                p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                border = QColor(self._marquee_accent_hex)
                fill = QColor(self._marquee_accent_hex)
                fill.setAlpha(45)
                p.setPen(QPen(border, 1))
                p.setBrush(fill)
                p.drawRect(rect.adjusted(0, 0, -1, -1))
                p.end()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._drag_start_pos = None
        self.stop_marquee()
        super().focusOutEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._drag_start_pos = None
        self._smooth_scroll.stop()
        self.stop_marquee()
        super().hideEvent(event)

    def startDrag(self, supportedActions) -> None:  # noqa: N802
        self._drag_start_pos = None
        self.stop_marquee()
        self.setState(QAbstractItemView.State.NoState)
        paths = [
            str(Path(item.data(Qt.ItemDataRole.UserRole)))
            for item in self.selectedItems()
            if Path(item.data(Qt.ItemDataRole.UserRole)).is_file()
        ]
        if not paths:
            return
        mime = QMimeData()
        mime.setData("application/x-labelit-paths", "\n".join(paths).encode("utf-8"))
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(_make_drag_badge_pixmap(paths))
        drag.setHotSpot(QPoint(16, 13))
        try:
            drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.LinkAction, Qt.DropAction.CopyAction)
        finally:
            self._drag_start_pos = None
            self.stop_marquee()
            self.setState(QAbstractItemView.State.NoState)
            self.viewport().update()


class _SubfolderSearchSignals(QObject):
    finished = Signal(int, list, bool)  # (generation, entries, truncated)


class _SubfolderSearchTask(QRunnable):
    """Cancelable read-only recursive search inside the current folder and subfolders."""

    def __init__(
        self,
        generation: int,
        gen_fn,
        root_folder: Path,
        query: str,
        show_hidden: bool,
        cancel_event: threading.Event,
        signals: _SubfolderSearchSignals,
        *,
        max_results: int = 500,
        max_scanned: int = 8000,
        max_seconds: float = 20.0,
    ):
        super().__init__()
        self.generation = generation
        self._gen_fn = gen_fn
        self.root_folder = root_folder
        self.query_low = query.lower()
        self.show_hidden = show_hidden
        self.cancel_event = cancel_event
        self.signals = signals
        self.max_results = max_results
        self.max_scanned = max_scanned
        self.max_seconds = max_seconds

    def run(self) -> None:
        results: list[dict] = []
        deadline = time.monotonic() + self.max_seconds
        truncated = False
        scanned = 0
        stack: list[Path] = [self.root_folder]
        root_norm = os.path.normpath(str(self.root_folder))
        while stack:
            if self.cancel_event.is_set() or self._gen_fn() != self.generation:
                return
            if time.monotonic() > deadline or len(results) >= self.max_results or scanned >= self.max_scanned:
                truncated = True
                break
            cur = stack.pop()
            try:
                with os.scandir(_scan_path(cur)) as it:
                    for entry in it:
                        if self.cancel_event.is_set() or self._gen_fn() != self.generation:
                            return
                        scanned += 1
                        if time.monotonic() > deadline or len(results) >= self.max_results or scanned >= self.max_scanned:
                            truncated = True
                            break
                        entry_clean = _strip_extended_prefix(entry.path)
                        p = Path(entry_clean)
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                            st = entry.stat(follow_symlinks=False)
                            if not self.show_hidden and is_hidden_or_system(entry.name, st):
                                continue
                            size_val = 0 if is_dir else st.st_size
                            mtime_val = st.st_mtime
                        except OSError:
                            continue
                        if self.query_low in entry.name.lower():
                            try:
                                rel_parent = os.path.relpath(str(p.parent), root_norm)
                            except ValueError:
                                rel_parent = ""
                            if rel_parent == ".":
                                rel_parent = ""
                            results.append(
                                {
                                    "path": p,
                                    "name": entry.name,
                                    "is_dir": is_dir,
                                    "ext": "" if is_dir else p.suffix.lower(),
                                    "size": size_val,
                                    "mtime": mtime_val,
                                    "status": "" if is_dir else "unlabeled",
                                    "rel_parent": rel_parent,
                                }
                            )
                        if is_dir:
                            stack.append(p)
            except OSError:
                continue
        if self.cancel_event.is_set() or self._gen_fn() != self.generation:
            return
        self.signals.finished.emit(self.generation, results, truncated)


class ExplorerPane(QWidget):
    """Windows-Explorer-style folder browser supporting list and thumbnail views."""

    selection_changed = Signal(list)  # list[Path]
    folder_changed = Signal(str)
    file_activated = Signal(str)  # double-click
    add_to_job_requested = Signal(list)  # list[Path]
    link_files_requested = Signal(list)  # list[Path]
    back_requested = Signal()
    forward_requested = Signal()
    refresh_requested = Signal()
    sort_changed = Signal(str, bool, bool)  # (field, descending, folders_first)
    view_mode_changed = Signal(str)  # "list" | "grid"
    quick_preview_requested = Signal(str)  # path str
    workspace_add_requested = Signal(list)  # list[Path]
    workspace_remove_requested = Signal(list)  # list[Path]
    fs_changed = Signal(str)  # folder path mutated by CRUD
    external_fs_changed = Signal(str)  # folder path changed in Windows Explorer
    status_message = Signal(str)

    def __init__(
        self,
        store: DataStore,
        thumbnails: ThumbnailService,
        initial_folder: str,
        view_mode: str = "list",
        detach_folder_tree: bool = False,
        show_hidden_items: bool = False,
        sort_field: str = "name",
        sort_desc: bool = False,
        folders_first: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.thumbnails = thumbnails
        self.thumbnails.thumbnail_ready.connect(self._on_thumbnail_ready)
        self.thumbnails.win_icons.path_icon_ready.connect(self._on_folder_icon_ready)
        self._detach_folder_tree = detach_folder_tree
        self._show_hidden_items = bool(show_hidden_items)

        self._history: list[str] = []
        self._history_idx: int = -1
        self._history_scroll: dict[int, int] = {}
        self._last_folder_scroll: int = 0
        self._current_folder: str = ""
        self._entries: list[dict] = []  # current folder entries
        self._row_by_path: dict[str, int] = {}
        self._grid_by_path: dict[str, QListWidgetItem] = {}
        self._view_mode = view_mode if view_mode in ("list", "grid") else "list"
        self._sort_field: str = sort_field if sort_field in ("name", "mtime", "ext", "size", "status") else "name"
        self._sort_desc: bool = bool(sort_desc)
        self._folders_first: bool = bool(folders_first)
        self._syncing_sort_combo: bool = False
        self._thumb_scale: float = 1.0
        self._sel_anchor: int = -1
        self._typeahead_buf: str = ""
        self._typeahead_timer = QTimer(self)
        self._typeahead_timer.setSingleShot(True)
        self._typeahead_timer.setInterval(700)
        self._typeahead_timer.timeout.connect(self.clear_typeahead)
        self._colors = dict(theme_colors("dark"))
        self._active_ws_name: str = "Workspace 1"
        self._ws_membership_fn = None
        self._cut_paths: set[str] = set()
        self._cut_is_active: bool = False
        self._undo_stack: list[dict] = []
        self._rename_edit: _BrowserRenameEdit | None = None
        self._rename_target_path: Path | None = None
        self._pending_rename_path: str = ""
        self._recycle_bin_fn = send_folder_to_recycle_bin
        self._perm_delete_fn = delete_path_permanently
        self._drive_labels: dict[str, str] = self._load_drive_labels()
        self._syncing_tree: bool = False
        self._pending_tree_path: str = ""
        self._last_error: str = ""
        self._dir_error_kind: str = ""
        self._dir_loading: bool = False
        self._dir_showing_spinner: bool = False
        self._dir_gen: int = 0
        self._dir_pending_preserve_scroll: bool = False
        self._dir_pending_saved_scroll: int = 0
        self._dir_pending_restore_scroll: int | None = None
        self._dir_local_pool = QThreadPool(self)
        self._dir_local_pool.setMaxThreadCount(2)
        self._dir_net_pool = QThreadPool(self)
        self._dir_net_pool.setMaxThreadCount(1)
        self._dir_signals = _DirLoadSignals(self)
        self._dir_signals.finished.connect(self._on_dir_loaded)
        self._network_roots: set[str] = get_network_drive_roots()
        self._custom_dir_loader = None
        self._local_load_timeout_ms: int = 3000
        self._net_load_timeout_ms: int = 6000
        self._loading_delay_ms: int = 150
        self._dir_timeout_timer = QTimer(self)
        self._dir_timeout_timer.setSingleShot(True)
        self._dir_timeout_timer.timeout.connect(self._on_dir_load_timeout)
        self._dir_loading_delay_timer = QTimer(self)
        self._dir_loading_delay_timer.setSingleShot(True)
        self._dir_loading_delay_timer.timeout.connect(self._on_dir_loading_delay)
        self._search_scope: str = "subfolders"
        self._search_max_results: int = 500
        self._search_max_scanned: int = 8000
        self._search_truncated: bool = False
        self._search_spin_angle: int = 0
        self._search_spinner_timer = QTimer(self)
        self._search_spinner_timer.setInterval(120)
        self._search_spinner_timer.timeout.connect(self._tick_search_spinner)
        self._ext_nav_state: tuple[bool, bool] | None = None
        self._crumb_parts: list[tuple[str, str]] = []
        self._search_pool = QThreadPool(self)
        self._search_pool.setMaxThreadCount(1)
        self._search_signals = _SubfolderSearchSignals(self)
        self._search_signals.finished.connect(self._on_search_results)
        self._search_gen: int = 0
        self._search_cancel: threading.Event | None = None
        self._search_results: list[dict] | None = None
        self._search_active: bool = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self._start_subfolder_search)
        # Debounced live watcher so renames/moves/deletes in Windows Explorer appear automatically
        self._fs_watcher = QFileSystemWatcher(self)
        self._fs_watcher.directoryChanged.connect(self._on_fs_dir_changed)
        self._fs_debounce = QTimer(self)
        self._fs_debounce.setSingleShot(True)
        self._fs_debounce.setInterval(350)
        self._fs_debounce.timeout.connect(self._handle_external_fs_change)
        self._fs_changed_path: str = ""

        self._build_ui()
        self.navigate_to(initial_folder)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(3)

        # Windows File Explorer-style single-row top bar:
        # [Back] [Forward] [Up] [Refresh]  [PC | path > breadcrumbs ...]  [Search <folder>]  [Sort] [List] [Grid]
        nav_bar = QHBoxLayout()
        nav_bar.setContentsMargins(3, 3, 3, 2)
        nav_bar.setSpacing(3)

        self.back_btn = QPushButton()
        self.back_btn.setObjectName("iconBtn")
        self.back_btn.setIcon(lucide_icon("arrow-left", size=14))
        self.back_btn.setToolTip("Back (Alt+Left)")
        self.back_btn.setFixedSize(26, 26)
        self.back_btn.clicked.connect(self._on_back_clicked)
        nav_bar.addWidget(self.back_btn)

        self.fwd_btn = QPushButton()
        self.fwd_btn.setObjectName("iconBtn")
        self.fwd_btn.setIcon(lucide_icon("arrow-right", size=14))
        self.fwd_btn.setToolTip("Forward (Alt+Right)")
        self.fwd_btn.setFixedSize(26, 26)
        self.fwd_btn.clicked.connect(self._on_fwd_clicked)
        nav_bar.addWidget(self.fwd_btn)

        self.up_btn = QPushButton()
        self.up_btn.setObjectName("iconBtn")
        self.up_btn.setIcon(lucide_icon("arrow-up", size=14))
        self.up_btn.setToolTip("Up one folder (Alt+Up)")
        self.up_btn.setFixedSize(26, 26)
        self.up_btn.clicked.connect(self.go_up)
        nav_bar.addWidget(self.up_btn)

        self.refresh_btn = QPushButton()
        self.refresh_btn.setObjectName("iconBtn")
        self.refresh_btn.setIcon(lucide_icon("refresh-cw", size=14))
        self.refresh_btn.setToolTip("Refresh folder (F5)")
        self.refresh_btn.setFixedSize(26, 26)
        self.refresh_btn.clicked.connect(self.refresh)
        nav_bar.addWidget(self.refresh_btn)

        # Wide address bar: PC icon + clickable breadcrumbs + click empty space to edit (no pencil)
        self.addr_stack = QStackedWidget()
        self.addr_stack.setMinimumWidth(160)
        self.addr_stack.setFixedHeight(28)
        self.crumb_widget = QWidget()
        self.crumb_widget.setObjectName("crumbBar")
        self.crumb_widget.setCursor(Qt.CursorShape.IBeamCursor)
        self.crumb_widget.setToolTip("Click empty space to type or paste a path (Ctrl+L / Alt+D)")
        self.crumb_widget.installEventFilter(self)
        crumb_outer = QHBoxLayout(self.crumb_widget)
        crumb_outer.setContentsMargins(6, 1, 6, 1)
        crumb_outer.setSpacing(2)

        self.addr_pc_icon = QLabel()
        self.addr_pc_icon.setFixedSize(16, 16)
        self.addr_pc_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        try:
            from app.services.win_nav import CLSID_THIS_PC, get_virtual_shell_icon

            pc_ic = get_virtual_shell_icon(CLSID_THIS_PC, 16)
            if not pc_ic.isNull():
                self.addr_pc_icon.setPixmap(pc_ic.pixmap(QSize(15, 15)))
            else:
                self.addr_pc_icon.setPixmap(lucide_icon("folder", size=13).pixmap(QSize(13, 13)))
        except Exception:
            self.addr_pc_icon.setPixmap(lucide_icon("folder", size=13).pixmap(QSize(13, 13)))
        self.addr_pc_icon.setToolTip("Click empty space to edit path (Ctrl+L / Alt+D)")
        crumb_outer.addWidget(self.addr_pc_icon)

        self.crumb_buttons_layout = QHBoxLayout()
        self.crumb_buttons_layout.setContentsMargins(0, 0, 0, 0)
        self.crumb_buttons_layout.setSpacing(0)
        crumb_outer.addLayout(self.crumb_buttons_layout)
        crumb_outer.addStretch(1)

        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("Enter folder path and press Enter…")
        self.path_edit.returnPressed.connect(self._commit_path_edit)
        self.path_edit.installEventFilter(self)

        self.addr_stack.addWidget(self.crumb_widget)
        self.addr_stack.addWidget(self.path_edit)
        nav_bar.addWidget(self.addr_stack, 1)

        # Unified Windows Explorer / VS Code-style "Search <folder>" box with inline scope toggle chip
        self.search_group = QFrame()
        self.search_group.setObjectName("browserSearchGroup")
        self.search_group.setFixedHeight(28)
        sg_lay = QHBoxLayout(self.search_group)
        sg_lay.setContentsMargins(0, 0, 2, 0)
        sg_lay.setSpacing(0)

        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("browserSearchInput")
        self.search_edit.setPlaceholderText("Search folder")
        self.search_edit.setToolTip("Search current folder (Ctrl+F · Esc clears)")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(104)
        self.search_edit.setMaximumWidth(178)
        self.search_edit.setFixedHeight(26)
        self._search_icon_action = QAction(lucide_icon("search", size=13, color="#8B8B8B"), "", self.search_edit)
        self.search_edit.addAction(self._search_icon_action, QLineEdit.ActionPosition.LeadingPosition)
        self.search_edit.textChanged.connect(self._on_search_text_changed)
        self.search_edit.installEventFilter(self)
        sg_lay.addWidget(self.search_edit, 1)

        self.search_divider = QFrame()
        self.search_divider.setObjectName("browserSearchDivider")
        self.search_divider.setFixedWidth(1)
        self.search_divider.setFixedHeight(16)
        sg_lay.addWidget(self.search_divider)

        self.search_scope_btn = QPushButton("+ Subfolders")
        self.search_scope_btn.setObjectName("browserSearchScopeBtn")
        self.search_scope_btn.setCheckable(True)
        self.search_scope_btn.setChecked(True)
        self.search_scope_btn.setFixedHeight(22)
        self.search_scope_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_scope_btn.clicked.connect(self._toggle_search_scope)
        sg_lay.addWidget(self.search_scope_btn)
        nav_bar.addWidget(self.search_group)
        self._apply_search_group_style()
        self._sync_search_scope_btn()

        self.sort_combo = QComboBox()
        self.sort_combo.setVisible(False)
        self.sort_combo.addItem("Name ↑", ("name", False))
        self.sort_combo.addItem("Name ↓", ("name", True))
        self.sort_combo.addItem("Modified ↓", ("mtime", True))
        self.sort_combo.addItem("Modified ↑", ("mtime", False))
        self.sort_combo.addItem("Size ↓", ("size", True))
        self.sort_combo.addItem("Type ↑", ("ext", False))
        self.sort_combo.addItem("Status ↑", ("status", False))
        self.sort_combo.currentIndexChanged.connect(self._on_sort_combo_changed)
        self._sync_sort_combo_from_state()

        self.sort_btn = QPushButton()
        self.sort_btn.setObjectName("iconBtn")
        self.sort_btn.setIcon(lucide_icon("arrow-up-down", size=14))
        self.sort_btn.setFixedSize(26, 26)
        self.sort_btn.clicked.connect(self._show_sort_menu)
        nav_bar.addWidget(self.sort_btn)
        self._update_sort_btn_tooltip()

        self.list_view_btn = QPushButton()
        self.list_view_btn.setObjectName("iconBtn")
        self.list_view_btn.setIcon(lucide_icon("list", size=14))
        self.list_view_btn.setToolTip("List / Details view")
        self.list_view_btn.setFixedSize(26, 26)
        self.list_view_btn.setCheckable(True)
        self.list_view_btn.clicked.connect(lambda: self.set_view_mode("list"))
        self.grid_view_btn = QPushButton()
        self.grid_view_btn.setObjectName("iconBtn")
        self.grid_view_btn.setIcon(lucide_icon("layout-grid", size=14))
        self.grid_view_btn.setToolTip("Thumbnails grid view")
        self.grid_view_btn.setFixedSize(26, 26)
        self.grid_view_btn.setCheckable(True)
        self.grid_view_btn.clicked.connect(lambda: self.set_view_mode("grid"))
        nav_bar.addWidget(self.list_view_btn)
        nav_bar.addWidget(self.grid_view_btn)

        outer.addLayout(nav_bar)

        self.search_cap_label = QLabel("")
        self.search_cap_label.setObjectName("mutedLabel")
        self.search_cap_label.setStyleSheet(
            "padding: 2px 8px; font-size: 8pt; background-color: rgba(204, 167, 0, 28); "
            "border-bottom: 1px solid rgba(204, 167, 0, 80); color: #E2C66D;"
        )
        self.search_cap_label.setVisible(False)
        outer.addWidget(self.search_cap_label)

        # Splitter: Left folder tree + Right list/grid stack
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.dir_model = QFileSystemModel(self)
        self._apply_dir_model_filter()
        if not self._detach_folder_tree:
            self.dir_model.setRootPath("")
            self.dir_model.directoryLoaded.connect(self._on_dir_model_loaded)

        self.folder_tree = QTreeView()
        self.folder_tree.setModel(self.dir_model)
        self.folder_tree.setHeaderHidden(True)
        for col in (1, 2, 3):
            self.folder_tree.setColumnHidden(col, True)
        self.folder_tree.setMinimumWidth(190)
        self.folder_tree.clicked.connect(self._on_tree_clicked)
        self.folder_tree.activated.connect(self._on_tree_clicked)
        if not self._detach_folder_tree:
            splitter.addWidget(self.folder_tree)

        self.view_stack = QStackedWidget()

        # List view (table) — draggable into Workspace
        self.table = _DraggableTable(0, 5)
        self.table.setDragEnabled(True)
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.table.setHorizontalHeaderLabels(["Name", "Type", "Size", "Modified", ""])
        for col_i, tip in (
            (0, "File or folder name"),
            (1, "File extension or Folder"),
            (2, "File size"),
            (3, "Date last modified"),
            (4, "Status: ○ Unlabeled · ◐ In Progress · ✓ Done"),
        ):
            hdr_it = self.table.horizontalHeaderItem(col_i)
            if hdr_it is not None:
                hdr_it.setToolTip(tip)
                if col_i == 2:
                    hdr_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                elif col_i == 4:
                    hdr_it.setIcon(lucide_icon("circle-check", size=13, color="#8B8B8B"))
                    hdr_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                else:
                    hdr_it.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalScrollBar().setSingleStep(20)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setIconSize(QSize(24, 24))
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(25)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(3, 118)
        self.table.setColumnWidth(4, 38)
        self.table.itemSelectionChanged.connect(self._on_list_selection_changed)
        self.table.itemDoubleClicked.connect(self._on_list_double_clicked)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_list_context_menu)
        self.table.viewport().installEventFilter(self)
        self.table.installEventFilter(self)
        self.view_stack.addWidget(self.table)

        # Thumbnail grid view — uniform cards, framed previews, guaranteed 2-line labels & bottom clearance
        self.grid = _DraggableList()
        self.grid.setObjectName("browserGrid")
        self.grid.setDragEnabled(True)
        self.grid.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.grid.setMovement(QListWidget.Movement.Static)
        self.grid.setUniformItemSizes(False)
        self.grid.setLayoutMode(QListWidget.LayoutMode.Batched)
        self.grid.setBatchSize(40)
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.grid.verticalScrollBar().setSingleStep(24)
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid.setMouseTracking(True)
        self.grid_delegate = _BrowserGridDelegate(self)
        self.grid.setItemDelegate(self.grid_delegate)
        m0 = self.grid_delegate.card_metrics()
        self.grid.setIconSize(QSize(120, 94))
        self.grid.setGridSize(QSize(m0["cell_w"] + 4, m0["cell_h"] + 4))
        self.grid.setWordWrap(True)
        self.grid.setSpacing(2)
        self.grid.itemSelectionChanged.connect(self._on_grid_selection_changed)
        self.grid.itemDoubleClicked.connect(self._on_grid_double_clicked)
        self.grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._show_grid_context_menu)
        self.grid.set_marquee_accent(self._colors["browser_card_sel_border"])
        self.grid.set_marquee_callback(lambda _rows: self._emit_current_selection())
        self.grid.viewport().installEventFilter(self)
        self.grid.installEventFilter(self)
        self._visible_thumb_timer = QTimer(self)
        self._visible_thumb_timer.setSingleShot(True)
        self._visible_thumb_timer.setInterval(45)
        self._visible_thumb_timer.timeout.connect(self._request_visible_thumbnails)
        self.grid.verticalScrollBar().valueChanged.connect(lambda _v: self._visible_thumb_timer.start())

        # QSS-proof bottom clearance wrapper so last row labels never clip above Workspace splitter
        self.grid_wrap = QWidget()
        gw_lay = QVBoxLayout(self.grid_wrap)
        gw_lay.setContentsMargins(0, 0, 0, 12)
        gw_lay.setSpacing(0)
        gw_lay.addWidget(self.grid, 1)
        self.view_stack.addWidget(self.grid_wrap)

        # Dedicated state widget (Loading / Empty / No matches / Offline / Access Denied / Error)
        self.state_widget = QWidget()
        st_lay = QVBoxLayout(self.state_widget)
        st_lay.setContentsMargins(24, 24, 24, 24)
        st_lay.setSpacing(8)
        st_lay.addStretch(1)
        self.state_icon_label = QLabel()
        self.state_icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        st_lay.addWidget(self.state_icon_label)
        self.empty_label = QLabel("This folder is empty")
        self.empty_label.setObjectName("mutedLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setStyleSheet("font-size: 10pt; font-weight: 600;")
        st_lay.addWidget(self.empty_label)
        self.state_detail_label = QLabel("")
        self.state_detail_label.setObjectName("mutedLabel")
        self.state_detail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_detail_label.setWordWrap(True)
        self.state_detail_label.setVisible(False)
        st_lay.addWidget(self.state_detail_label)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        self.state_retry_btn = QPushButton("Retry")
        self.state_retry_btn.setIcon(lucide_icon("refresh-cw", size=13))
        self.state_retry_btn.setVisible(False)
        self.state_retry_btn.clicked.connect(self.refresh)
        btn_row.addWidget(self.state_retry_btn)
        self.state_clear_search_btn = QPushButton("Clear Search")
        self.state_clear_search_btn.setIcon(lucide_icon("x", size=13))
        self.state_clear_search_btn.setVisible(False)
        self.state_clear_search_btn.clicked.connect(self._clear_search)
        btn_row.addWidget(self.state_clear_search_btn)
        self.state_search_sub_btn = QPushButton("Search Subfolders")
        self.state_search_sub_btn.setIcon(lucide_icon("search", size=13))
        self.state_search_sub_btn.setVisible(False)
        self.state_search_sub_btn.clicked.connect(self._switch_to_subfolders_and_search)
        btn_row.addWidget(self.state_search_sub_btn)
        btn_row.addStretch(1)
        st_lay.addLayout(btn_row)
        st_lay.addStretch(1)
        self._state_kind: str = "empty"
        self.view_stack.addWidget(self.state_widget)

        if self._detach_folder_tree:
            outer.addWidget(self.view_stack, 1)
        else:
            splitter.addWidget(self.view_stack)
            splitter.setStretchFactor(0, 1)
            splitter.setStretchFactor(1, 3)
            splitter.setSizes([230, 680])
            outer.addWidget(splitter, 1)

        self.set_view_mode(self._view_mode)

    @property
    def current_folder(self) -> str:
        return self._current_folder

    @property
    def view_mode(self) -> str:
        return self._view_mode

    def _apply_dir_model_filter(self) -> None:
        base = QDir.Filter.AllDirs | QDir.Filter.NoDotAndDotDot | QDir.Filter.Drives
        if self._show_hidden_items:
            base |= QDir.Filter.Hidden | QDir.Filter.System
        self.dir_model.setFilter(base)

    def show_hidden_items(self) -> bool:
        return self._show_hidden_items

    def set_show_hidden_items(self, show: bool) -> None:
        self._show_hidden_items = bool(show)
        self._apply_dir_model_filter()
        self.refresh()

    def thumb_scale(self) -> float:
        return self._thumb_scale

    @staticmethod
    def _load_drive_labels() -> dict[str, str]:
        labels: dict[str, str] = {}
        try:
            for d in get_local_and_mapped_drives():
                p = os.path.normcase(os.path.normpath(d.get("path", "")))
                if p:
                    labels[p] = str(d.get("name") or p)
        except Exception:
            pass
        return labels

    def set_workspace_membership_fn(self, fn) -> None:
        self._ws_membership_fn = fn

    def _ws_member_keys(self) -> set[str]:
        if callable(self._ws_membership_fn):
            try:
                return {_norm_key(str(x)) for x in self._ws_membership_fn()}
            except Exception:
                return set()
        return set()

    def is_renaming(self) -> bool:
        return self._rename_edit is not None

    def clear_cut_state(self) -> bool:
        had = bool(self._cut_paths or self._cut_is_active)
        self._cut_paths.clear()
        self._cut_is_active = False
        for i in range(self.grid.count()):
            it = self.grid.item(i)
            if it is not None and it.data(_ROLE_IS_CUT):
                it.setData(_ROLE_IS_CUT, False)
        self.grid.viewport().update()
        return had

    def _apply_cut_roles(self) -> None:
        for i in range(self.grid.count()):
            it = self.grid.item(i)
            if it is not None:
                p_str = str(it.data(Qt.ItemDataRole.UserRole) or "")
                it.setData(_ROLE_IS_CUT, bool(p_str and _norm_key(p_str) in self._cut_paths))
        self.grid.viewport().update()

    def _push_undo(self, action: dict) -> None:
        self._undo_stack.append(action)
        if len(self._undo_stack) > 30:
            self._undo_stack = self._undo_stack[-30:]

    def undo_last_action(self) -> bool:
        if not self._undo_stack:
            return False
        act = self._undo_stack.pop()
        kind = act.get("kind")
        try:
            if kind == "rename":
                old_p = Path(act["old_path"])
                new_p = Path(act["new_path"])
                if new_p.exists() and not old_p.exists():
                    os.rename(new_p, old_p)
                    self.status_message.emit(f"Undid rename: '{new_p.name}' → '{old_p.name}'")
                    self.fs_changed.emit(str(old_p.parent))
                    self.refresh(preserve_scroll=True)
                    return True
            elif kind == "move":
                moves = list(act.get("moves") or [])
                restored = 0
                for src_s, dst_s in reversed(moves):
                    src_p, dst_p = Path(src_s), Path(dst_s)
                    if dst_p.exists() and src_p.parent.is_dir():
                        target, _rn = resolve_collision_path(src_p.parent, src_p.name)
                        shutil.move(str(dst_p), str(target))
                        restored += 1
                if restored:
                    self.status_message.emit(f"Undid move ({restored} item{'s' if restored != 1 else ''})")
                    self.fs_changed.emit(self._current_folder)
                    self.refresh(preserve_scroll=True)
                    return True
            elif kind == "mkdir":
                p = Path(act["path"])
                if p.is_dir() and not any(p.iterdir()):
                    p.rmdir()
                    self.status_message.emit(f"Undid new folder '{p.name}'")
                    self.fs_changed.emit(str(p.parent))
                    self.refresh(preserve_scroll=True)
                    return True
        except OSError as exc:
            self.status_message.emit(f"Undo failed: {exc}")
        return False

    def cancel_inline_rename(self) -> bool:
        edit = self._rename_edit
        if edit is None:
            return False
        self._rename_edit = None
        self._rename_target_path = None
        edit.hide()
        edit.deleteLater()
        self.active_view().setFocus(Qt.FocusReason.ShortcutFocusReason)
        return True

    def begin_inline_rename(self, target_path: Path | None = None) -> bool:
        if target_path is None:
            paths = self._selected_all_paths()
            if not paths:
                cur = self._current_index_row()
                p = self._path_at_row(cur)
                paths = [p] if p is not None else []
            if len(paths) != 1:
                return False
            target_path = paths[0]
        if is_protected_system_path(target_path):
            self.status_message.emit(f"Cannot rename protected system item: {target_path.name}")
            return False
        self.cancel_inline_rename()
        target_key = _norm_key(target_path)
        view = self.active_view()
        vp = view.viewport()
        rect = QRect()
        if self._view_mode == "grid":
            for r in range(self.grid.count()):
                it = self.grid.item(r)
                if it is not None and _norm_key(str(it.data(Qt.ItemDataRole.UserRole) or "")) == target_key:
                    self.grid.scrollToItem(it)
                    cell_r = self.grid.visualRect(self.grid.model().index(r, 0))
                    _card_r, _thumb_r, label_r = self.grid_delegate.card_rects(cell_r)
                    rect = QRect(label_r.left() - 2, label_r.top() - 2, label_r.width() + 4, 24)
                    break
        else:
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it is not None and _norm_key(str(it.data(Qt.ItemDataRole.UserRole) or "")) == target_key:
                    self.table.scrollToItem(it)
                    rect = self.table.visualRect(self.table.model().index(r, 0)).adjusted(22, 1, -2, -1)
                    break
        if rect.isEmpty():
            return False

        edit = _BrowserRenameEdit(vp)
        edit.setText(target_path.name)
        edit.setGeometry(rect)
        edit.setStyleSheet(
            "QLineEdit { background-color: #252526; color: #FFFFFF; border: 1px solid #0078D4; "
            "border-radius: 3px; padding: 0 4px; font-size: 8.5pt; }"
        )
        edit.commit_requested.connect(self._commit_inline_rename)
        edit.cancel_requested.connect(self.cancel_inline_rename)
        self._rename_edit = edit
        self._rename_target_path = target_path
        edit.show()
        edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        # Stem-only pre-selection for files; full name for folders & leading-dot extensionless names
        name = target_path.name
        if not target_path.is_dir():
            dot = name.rfind(".")
            if dot > 0:
                edit.setSelection(0, dot)
            else:
                edit.selectAll()
        else:
            edit.selectAll()
        return True

    def _commit_inline_rename(self) -> None:
        edit = self._rename_edit
        target = self._rename_target_path
        if edit is None or target is None:
            return
        new_name = edit.text()
        if new_name == target.name:
            self.cancel_inline_rename()
            return
        try:
            siblings = [p.name for p in target.parent.iterdir()]
        except OSError:
            siblings = []
        ok, err = validate_windows_folder_name(new_name, siblings, current_name=target.name)
        if not ok:
            edit.setToolTip(err)
            edit.setStyleSheet(
                "QLineEdit { background-color: #252526; color: #FFFFFF; border: 1px solid #E57373; "
                "border-radius: 3px; padding: 0 4px; font-size: 8.5pt; }"
            )
            self.status_message.emit(err)
            return
        new_path = target.parent / new_name
        try:
            os.rename(target, new_path)
        except OSError as exc:
            self.status_message.emit(f"Rename failed: {exc}")
            return
        self.cancel_inline_rename()
        self._push_undo({"kind": "rename", "old_path": str(target), "new_path": str(new_path)})
        self.status_message.emit(f"Renamed '{target.name}' → '{new_name}'")
        self.fs_changed.emit(str(target.parent))
        self.refresh(preserve_scroll=True)
        self.wait_for_load(1500)
        self._select_path_if_present(new_path)

    def _select_path_if_present(self, target: Path) -> None:
        key = _norm_key(target)
        for r in range(self._item_count()):
            p = self._path_at_row(r)
            if p is not None and _norm_key(p) == key:
                self._sel_anchor = r
                self._select_row_set({r}, current=r)
                return

    def create_new_folder(self) -> Path | None:
        if not self._current_folder:
            return None
        cur = Path(self._current_folder)
        if is_protected_system_path(cur):
            self.status_message.emit(f"Cannot create folders in protected system location: {cur}")
            return None
        name = next_new_folder_name(cur)
        new_dir = cur / name
        try:
            new_dir.mkdir()
        except OSError as exc:
            self.status_message.emit(f"Could not create folder: {exc}")
            return None
        self._push_undo({"kind": "mkdir", "path": str(new_dir)})
        self._pending_rename_path = str(new_dir)
        self.status_message.emit(f"Created '{name}'")
        self.fs_changed.emit(self._current_folder)
        self.refresh(preserve_scroll=True)
        return new_dir

    def delete_selected(self, *, permanent: bool = False) -> int:
        paths = self._selected_all_paths()
        if not paths:
            cur = self._current_index_row()
            p = self._path_at_row(cur)
            if p is not None:
                paths = [p]
        if not paths:
            return 0
        for p in paths:
            if is_protected_system_path(p):
                self.status_message.emit(f"Cannot delete protected system item: {p.name}")
                return 0
            if permanent and is_network_or_unc_path(str(p), self._network_roots):
                self.status_message.emit("Permanent delete is disabled on network locations.")
                return 0
        from app.ui.dialog_base import ask_confirm

        n = len(paths)
        label = f"'{paths[0].name}'" if n == 1 else f"{n} selected items"
        if permanent:
            ok = ask_confirm(
                self,
                "Delete Permanently?",
                f"Permanently delete {label}?\nThis cannot be undone.",
                confirm_text="Delete Permanently",
                cancel_text="Cancel",
                danger=True,
            )
        else:
            ok = ask_confirm(
                self,
                "Move to Recycle Bin?",
                f"Move {label} to the Windows Recycle Bin?\nYou can restore items from Recycle Bin later.",
                confirm_text="Move to Recycle Bin",
                cancel_text="Cancel",
                danger=True,
            )
        if not ok:
            return 0
        deleted = 0
        last_msg = ""
        for p in paths:
            if permanent:
                res_ok, msg = self._perm_delete_fn(p)
            else:
                res_ok, msg = self._recycle_bin_fn(p)
            last_msg = msg
            if res_ok:
                deleted += 1
        if deleted:
            self.status_message.emit(
                last_msg if n == 1 else f"Moved {deleted} item(s) to Windows Recycle Bin" if not permanent else f"Permanently deleted {deleted} item(s)"
            )
            self.fs_changed.emit(self._current_folder)
            self.refresh(preserve_scroll=True)
        elif last_msg:
            self.status_message.emit(last_msg)
        return deleted

    def copy_selected_paths_text(self) -> int:
        paths = self._selected_all_paths()
        if not paths:
            cur = self._current_index_row()
            p = self._path_at_row(cur)
            if p is not None:
                paths = [p]
        if not paths:
            return 0
        QApplication.clipboard().setText("\n".join(str(p) for p in paths))
        n = len(paths)
        self.status_message.emit(f"Copied {n} path{'s' if n != 1 else ''}")
        return n

    def paste_from_clipboard(self, dest_dir: Path | None = None) -> int:
        dest = dest_dir or (Path(self._current_folder) if self._current_folder else None)
        if dest is None or not dest.is_dir():
            return 0
        if is_protected_system_path(dest):
            self.status_message.emit(f"Cannot paste into protected system location: {dest}")
            return 0
        mime = QApplication.clipboard().mimeData()
        if mime is None:
            return 0
        src_paths: list[Path] = []
        if mime.hasFormat("application/x-labelit-paths"):
            raw = bytes(mime.data("application/x-labelit-paths")).decode("utf-8", errors="ignore")
            for line in raw.splitlines():
                s = line.strip()
                if s:
                    src_paths.append(Path(s))
        elif mime.hasUrls():
            for u in mime.urls():
                if u.isLocalFile():
                    src_paths.append(Path(u.toLocalFile()))
        if not src_paths:
            return 0

        is_cut = bool(mime.hasFormat("application/x-labelit-cut") or self._cut_is_active)
        done_moves: list[tuple[str, str]] = []
        count = 0
        renamed_any = False
        for src in src_paths:
            if not src.exists():
                continue
            target, was_renamed = resolve_collision_path(dest, src.name)
            if was_renamed:
                renamed_any = True
            try:
                if is_cut:
                    if is_protected_system_path(src):
                        continue
                    shutil.move(str(src), str(target))
                    done_moves.append((str(src), str(target)))
                elif src.is_dir():
                    shutil.copytree(str(src), str(target))
                else:
                    shutil.copy2(str(src), str(target))
                count += 1
            except OSError as exc:
                self.status_message.emit(f"Paste failed for '{src.name}': {exc}")
        if is_cut and count:
            self.clear_cut_state()
            if done_moves:
                self._push_undo({"kind": "move", "moves": done_moves})
        if count:
            suffix = " (auto-renamed to avoid overwrite)" if renamed_any else ""
            verb = "Moved" if is_cut else "Pasted"
            self.status_message.emit(f"{verb} {count} item{'s' if count != 1 else ''}{suffix}")
            self.fs_changed.emit(str(dest))
            self.refresh(preserve_scroll=True)
        return count

    def apply_theme(self, effective: Literal["light", "dark"]) -> None:
        self._colors = dict(theme_colors(effective))
        if hasattr(self, "grid"):
            self.grid.set_marquee_accent(self._colors["browser_card_sel_border"])
        self._apply_search_group_style()
        self._sync_search_scope_btn()
        self._update_nav_buttons()
        self._update_sort_btn_tooltip()
        self.grid.viewport().update()
        self.table.viewport().update()

    def set_active_workspace_name(self, name: str) -> None:
        cleaned = (name or "").strip() or "Workspace 1"
        if cleaned == self._active_ws_name:
            return
        self._active_ws_name = cleaned
        self._refresh_item_tooltips()

    def _status_tip_for(self, status: str) -> str:
        if status == "in_progress":
            return f"In {self._active_ws_name}"
        return status_tooltip(status)

    def _refresh_item_tooltips(self) -> None:
        for e in self._entries:
            if e.get("is_dir"):
                continue
            p_str = str(e["path"])
            st = e.get("status") or "unlabeled"
            tip = self._status_tip_for(st)
            if p_str in self._grid_by_path:
                rel_p = e.get("rel_parent") or ""
                sub_tip = f"  ·  {rel_p}" if rel_p else ""
                self._grid_by_path[p_str].setToolTip(f"{e['name']}{sub_tip}  ·  {tip}")
            if p_str in self._row_by_path:
                st_item = self.table.item(self._row_by_path[p_str], 4)
                if st_item is not None:
                    st_item.setToolTip(tip)

    def shutdown(self) -> None:
        """Stop all timers, marquee auto-scroll, directory loaders, and background search cleanly."""
        self._dir_gen += 1
        self._dir_loading = False
        self._dir_timeout_timer.stop()
        self._dir_loading_delay_timer.stop()
        self._search_spinner_timer.stop()
        if hasattr(self, "grid"):
            self.grid.stop_marquee()
            self.grid.stop_smooth_scroll()
        if hasattr(self, "table"):
            self.table.stop_smooth_scroll()
        self._typeahead_timer.stop()
        if hasattr(self, "_visible_thumb_timer"):
            self._visible_thumb_timer.stop()
        if hasattr(self, "_fs_debounce"):
            self._fs_debounce.stop()
        self._cancel_search()
        if hasattr(self, "_search_pool"):
            self._search_pool.clear()
            self._search_pool.waitForDone(1500)
        if hasattr(self, "_dir_local_pool"):
            self._dir_local_pool.clear()
            self._dir_local_pool.waitForDone(1500)
        if hasattr(self, "_dir_net_pool"):
            self._dir_net_pool.clear()
            self._dir_net_pool.waitForDone(1000)

    def wait_for_load(self, timeout_ms: int = 5000) -> bool:
        """Pump Qt events until the active directory load completes or timeout expires."""
        app = QApplication.instance()
        deadline = time.monotonic() + max(0.05, timeout_ms / 1000.0)
        while self._dir_loading and time.monotonic() < deadline:
            if app is not None:
                app.processEvents()
            time.sleep(0.005)
        if app is not None:
            app.processEvents()
        return not self._dir_loading

    def focus_search(self) -> None:
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()

    def search_scope(self) -> str:
        return self._search_scope

    def set_search_scope(self, scope: str) -> None:
        new_scope = "this" if scope == "this" else "subfolders"
        if new_scope == self._search_scope:
            return
        self._search_scope = new_scope
        self._sync_search_scope_btn()
        q = self.search_edit.text().strip()
        if q:
            if new_scope == "this":
                self._cancel_search()
                self._apply_filter_and_sort()
            else:
                self._search_results = None
                self._search_timer.start()

    def _toggle_search_scope(self) -> None:
        self.set_search_scope("this" if self._search_scope == "subfolders" else "subfolders")

    def _switch_to_subfolders_and_search(self) -> None:
        self._search_scope = "subfolders"
        self._sync_search_scope_btn()
        if self.search_edit.text().strip():
            self._start_subfolder_search()

    def _apply_search_group_style(self) -> None:
        if not hasattr(self, "search_group"):
            return
        c = self._colors
        self.search_group.setStyleSheet(
            f"QFrame#browserSearchGroup {{ background-color: {c['input_bg']}; "
            f"border: 1px solid {c['border']}; border-radius: 5px; }}"
        )
        self.search_edit.setStyleSheet(
            f"QLineEdit#browserSearchInput {{ background: transparent; border: none; "
            f"color: {c['text']}; padding: 0 4px 0 2px; }}"
        )
        self.search_divider.setStyleSheet(
            f"QFrame#browserSearchDivider {{ background-color: {c['border']}; border: none; }}"
        )

    def _sync_search_scope_btn(self) -> None:
        if not hasattr(self, "search_scope_btn"):
            return
        is_sub = self._search_scope == "subfolders"
        c = self._colors
        self.search_scope_btn.setChecked(is_sub)
        self.search_scope_btn.setText("+ Subfolders" if is_sub else "This folder")
        self.search_scope_btn.setAccessibleName(
            "Search scope: include subfolders" if is_sub else "Search scope: this folder only"
        )
        self.search_scope_btn.setToolTip(
            "Search scope: includes all subfolders inside this folder.\n"
            "Click to search this folder only."
            if is_sub
            else "Search scope: checks this folder only.\n"
            "Click to include subfolders."
        )
        if is_sub:
            self.search_scope_btn.setStyleSheet(
                f"QPushButton#browserSearchScopeBtn {{ background-color: {c['insp_chip_bg']}; "
                f"color: {c['insp_chip_fg']}; border: 1px solid {c['insp_chip_border']}; border-radius: 4px; "
                f"padding: 0 6px; margin: 0 1px 0 3px; font-size: 7.5pt; font-weight: 500; }}"
                f"QPushButton#browserSearchScopeBtn:hover {{ border-color: {c['primary']}; }}"
            )
        else:
            self.search_scope_btn.setStyleSheet(
                f"QPushButton#browserSearchScopeBtn {{ background-color: transparent; "
                f"color: {c['muted']}; border: 1px solid transparent; border-radius: 4px; "
                f"padding: 0 6px; margin: 0 1px 0 3px; font-size: 7.5pt; font-weight: 400; }}"
                f"QPushButton#browserSearchScopeBtn:hover {{ background-color: {c['hover_bg']}; color: {c['text']}; }}"
            )
        fm = self.search_scope_btn.fontMetrics()
        steady_w = max(
            78,
            fm.horizontalAdvance("+ Subfolders") + 18,
            fm.horizontalAdvance("This folder") + 18,
        )
        self.search_scope_btn.setFixedWidth(steady_w)

    def _tick_search_spinner(self) -> None:
        if not self._search_active:
            self._search_spinner_timer.stop()
            self._search_icon_action.setIcon(lucide_icon("search", size=13, color="#8B8B8B"))
            return
        self._search_spin_angle = (self._search_spin_angle + 45) % 360
        base = lucide_pixmap("loader-circle", size=13, color=self._colors["primary"], dpr=2.0)
        if not base.isNull():
            canvas = QPixmap(base.size())
            canvas.fill(Qt.GlobalColor.transparent)
            canvas.setDevicePixelRatio(base.devicePixelRatio())
            p = QPainter(canvas)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            lw = base.width() / base.devicePixelRatio()
            lh = base.height() / base.devicePixelRatio()
            p.translate(lw / 2, lh / 2)
            p.rotate(self._search_spin_angle)
            p.drawPixmap(int(-lw / 2), int(-lh / 2), base)
            p.end()
            ic = QIcon()
            ic.addPixmap(canvas)
            self._search_icon_action.setIcon(ic)

    def _show_state_view(
        self,
        kind: str,
        title: str,
        detail: str = "",
        *,
        show_retry: bool = False,
        show_clear_search: bool = False,
        show_search_subfolders: bool = False,
    ) -> None:
        self._state_kind = kind
        icon_map = {
            "loading": ("loader-circle", self._colors["primary"]),
            "empty": ("folder-open", "#8B8B8B"),
            "no_matches": ("search", "#8B8B8B"),
            "offline": ("wifi-off", "#CCA700"),
            "denied": ("lock", "#E57373"),
            "error": ("info", "#E57373"),
        }
        ic_name, ic_col = icon_map.get(kind, ("folder-open", "#8B8B8B"))
        self.state_icon_label.setPixmap(lucide_pixmap(ic_name, color=ic_col, size=32, dpr=2.0))
        self.empty_label.setText(title)
        self.empty_label.setVisible(True)
        self.state_detail_label.setText(detail)
        self.state_detail_label.setVisible(bool(detail))
        self.state_retry_btn.setVisible(show_retry)
        self.state_clear_search_btn.setVisible(show_clear_search)
        self.state_search_sub_btn.setVisible(show_search_subfolders)
        self.view_stack.setCurrentIndex(2)

    def visible_paths(self) -> list[Path]:
        """Return ordered visible Paths (dirs + files) matching the active view."""
        out: list[Path] = []
        if self._view_mode == "list":
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it is not None:
                    raw = it.data(Qt.ItemDataRole.UserRole)
                    if raw:
                        out.append(Path(str(raw)))
        else:
            for i in range(self.grid.count()):
                it = self.grid.item(i)
                if it is not None:
                    raw = it.data(Qt.ItemDataRole.UserRole)
                    if raw:
                        out.append(Path(str(raw)))
        return out

    def clear_typeahead(self) -> bool:
        had = bool(self._typeahead_buf)
        self._typeahead_buf = ""
        self._typeahead_timer.stop()
        return had

    def _emit_current_selection(self) -> None:
        self.selection_changed.emit(self.selected_file_paths())

    def _item_count(self) -> int:
        return self.grid.count() if self._view_mode == "grid" else self.table.rowCount()

    def _current_index_row(self) -> int:
        return self.grid.currentRow() if self._view_mode == "grid" else self.table.currentRow()

    def _path_at_row(self, row: int) -> Path | None:
        if row < 0 or row >= self._item_count():
            return None
        it = self.grid.item(row) if self._view_mode == "grid" else self.table.item(row, 0)
        if it is None:
            return None
        raw = it.data(Qt.ItemDataRole.UserRole)
        return Path(str(raw)) if raw else None

    def _name_at_row(self, row: int) -> str:
        it = self.grid.item(row) if self._view_mode == "grid" else self.table.item(row, 0)
        return (it.text() or "") if it is not None else ""

    def _set_current_row(self, row: int) -> None:
        count = self._item_count()
        if count == 0:
            return
        r = max(0, min(count - 1, int(row)))
        if self._view_mode == "grid":
            it = self.grid.item(r)
            if it is not None:
                self.grid.setCurrentItem(it, self.grid.selectionModel().SelectionFlag.NoUpdate)
                self.grid.scrollToItem(it)
                self.grid.viewport().update()
        else:
            it = self.table.item(r, 0)
            if it is not None:
                self.table.setCurrentCell(r, 0, self.table.selectionModel().SelectionFlag.NoUpdate)
                self.table.scrollToItem(it)
                self.table.viewport().update()

    def _selected_rows_set(self) -> set[int]:
        if self._view_mode == "grid":
            return {self.grid.row(it) for it in self.grid.selectedItems()}
        return {it.row() for it in self.table.selectedItems()}

    def _select_row_set(self, rows: set[int], *, current: int | None = None) -> None:
        count = self._item_count()
        valid = {r for r in rows if 0 <= r < count}
        if self._view_mode == "grid":
            self.grid.blockSignals(True)
            for r in range(count):
                it = self.grid.item(r)
                if it is not None:
                    it.setSelected(r in valid)
            self.grid.blockSignals(False)
            if current is not None and 0 <= current < count:
                self._set_current_row(current)
            self.grid.viewport().update()
        else:
            self.table.blockSignals(True)
            for r in range(count):
                for c in range(self.table.columnCount()):
                    cell = self.table.item(r, c)
                    if cell is not None:
                        cell.setSelected(r in valid)
            self.table.blockSignals(False)
            if current is not None and 0 <= current < count:
                self._set_current_row(current)
            self.table.viewport().update()
        self._emit_current_selection()

    def grid_column_count(self) -> int:
        """Compute exact laid-out column count from actual item geometry."""
        count = self.grid.count()
        if count <= 1:
            return max(1, count)
        model = self.grid.model()
        r0 = self.grid.visualRect(model.index(0, 0))
        if not r0.isEmpty():
            top0 = r0.top()
            cols = 1
            for r in range(1, count):
                rr = self.grid.visualRect(model.index(r, 0))
                if rr.isEmpty():
                    break
                if abs(rr.top() - top0) <= 4:
                    cols += 1
                else:
                    break
            return max(1, cols)
        gw = max(1, self.grid.gridSize().width())
        vw = max(gw, self.grid.viewport().width() - 4)
        return max(1, vw // gw)

    def _visible_rows_per_page(self) -> int:
        if self._view_mode == "grid":
            ch = max(1, self.grid_delegate.card_metrics()["cell_h"])
            return max(1, self.grid.viewport().height() // ch)
        rh = max(1, self.table.verticalHeader().defaultSectionSize())
        return max(1, self.table.viewport().height() // rh)

    def select_all_visible(self) -> None:
        count = self._item_count()
        if count == 0:
            return
        cur = self._current_index_row()
        if cur < 0:
            cur = 0
        self._sel_anchor = 0
        self._select_row_set(set(range(count)), current=cur)

    def _handle_browser_nav_key(self, key: int, mods: Qt.KeyboardModifiers) -> bool:
        count = self._item_count()
        if count == 0:
            return False
        cur = self._current_index_row()
        if cur < 0:
            cur = 0
        is_grid = self._view_mode == "grid"
        cols = self.grid_column_count() if is_grid else 1
        page_rows = self._visible_rows_per_page()

        if key == Qt.Key.Key_Left:
            if not is_grid:
                return True
            target = max(0, cur - 1)
        elif key == Qt.Key.Key_Right:
            if not is_grid:
                return True
            target = min(count - 1, cur + 1)
        elif key == Qt.Key.Key_Up:
            target = max(0, cur - cols)
        elif key == Qt.Key.Key_Down:
            target = min(count - 1, cur + cols)
        elif key == Qt.Key.Key_Home:
            target = 0
        elif key == Qt.Key.Key_End:
            target = count - 1
        elif key == Qt.Key.Key_PageUp:
            target = max(0, cur - page_rows * cols)
        elif key == Qt.Key.Key_PageDown:
            target = min(count - 1, cur + page_rows * cols)
        else:
            return False

        has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        if has_ctrl and not has_shift:
            self._set_current_row(target)
        elif has_shift:
            if self._sel_anchor < 0 or self._sel_anchor >= count:
                self._sel_anchor = cur
            lo, hi = min(self._sel_anchor, target), max(self._sel_anchor, target)
            self._select_row_set(set(range(lo, hi + 1)), current=target)
        else:
            self._sel_anchor = target
            self._select_row_set({target}, current=target)
        return True

    def _handle_typeahead_char(self, text: str) -> bool:
        if not text:
            return False
        ch = text
        is_space = ch == " "
        allowed = (ch.isalnum() or ch in ("-", "_")) or (is_space and len(self._typeahead_buf) > 0)
        if not allowed:
            return False
        count = self._item_count()
        if count == 0:
            return False
        ch_low = ch.lower()
        cur = self._current_index_row()

        # Repeated single character cycles through matching items
        if len(self._typeahead_buf) == 1 and self._typeahead_buf == ch_low:
            matches = [r for r in range(count) if self._name_at_row(r).lower().startswith(ch_low)]
            if not matches:
                self._typeahead_timer.start()
                return True
            next_r = next((m for m in matches if m > cur), matches[0])
            self._typeahead_timer.start()
            self._sel_anchor = next_r
            self._select_row_set({next_r}, current=next_r)
            return True

        self._typeahead_buf += ch_low
        self._typeahead_timer.start()
        prefix = self._typeahead_buf
        match_r = next((r for r in range(count) if self._name_at_row(r).lower().startswith(prefix)), -1)
        if match_r >= 0:
            self._sel_anchor = match_r
            self._select_row_set({match_r}, current=match_r)
        return True

    def _selected_all_paths(self) -> list[Path]:
        out: list[Path] = []
        for r in sorted(self._selected_rows_set()):
            p = self._path_at_row(r)
            if p is not None:
                out.append(p)
        return out

    def _activate_current_or_selected(self) -> None:
        paths = self._selected_all_paths()
        if not paths:
            cur = self._current_index_row()
            p = self._path_at_row(cur)
            if p is not None:
                paths = [p]
        if not paths:
            return
        if len(paths) == 1 and paths[0].is_dir():
            self.navigate_to(paths[0])
            return
        files = [p for p in paths if p.is_file()]
        if not files:
            return
        if len(files) > 5:
            from app.ui.dialog_base import ask_confirm

            ok = ask_confirm(
                self,
                "Open Multiple Files?",
                f"Open {len(files)} selected files in their default apps?",
                confirm_text="Open All",
                cancel_text="Cancel",
            )
            if not ok:
                return
        for p in files:
            self.file_activated.emit(str(p))

    def _trigger_quick_preview(self) -> None:
        cur = self._current_index_row()
        p = self._path_at_row(cur)
        if p is None:
            sel = self._selected_all_paths()
            p = sel[0] if sel else self._path_at_row(0)
        if p is not None:
            self.quick_preview_requested.emit(str(p))

    def active_view(self) -> QWidget:
        return self.grid if self._view_mode == "grid" else self.table

    def current_scroll_value(self) -> int:
        return int(self.active_view().verticalScrollBar().value())

    def set_scroll_value(self, value: int) -> None:
        view = self.active_view()
        if value > 0 and view is self.grid:
            view.doItemsLayout()
        sb = view.verticalScrollBar()
        clamped = max(sb.minimum(), min(sb.maximum(), int(value)))
        sb.setValue(clamped)

    def sort_state(self) -> tuple[str, bool, bool]:
        return (self._sort_field, self._sort_desc, self._folders_first)

    def _sync_sort_combo_from_state(self) -> None:
        self._syncing_sort_combo = True
        try:
            matched = -1
            for i in range(self.sort_combo.count()):
                d = self.sort_combo.itemData(i)
                if d == (self._sort_field, self._sort_desc):
                    matched = i
                    break
            if matched >= 0:
                self.sort_combo.setCurrentIndex(matched)
        finally:
            self._syncing_sort_combo = False

    def _on_sort_combo_changed(self, _idx: int) -> None:
        if self._syncing_sort_combo:
            return
        data = self.sort_combo.currentData()
        if isinstance(data, tuple) and len(data) == 2:
            self._sort_field = str(data[0])
            self._sort_desc = bool(data[1])
        self._apply_filter_and_sort()
        self._update_sort_btn_tooltip()
        self.sort_changed.emit(self._sort_field, self._sort_desc, self._folders_first)

    def set_sort(
        self,
        field: str | None = None,
        *,
        descending: bool | None = None,
        folders_first: bool | None = None,
    ) -> None:
        changed = False
        if field is not None and field in ("name", "mtime", "ext", "size", "status"):
            if field != self._sort_field:
                self._sort_field = field
                changed = True
        if descending is not None and bool(descending) != self._sort_desc:
            self._sort_desc = bool(descending)
            changed = True
        if folders_first is not None and bool(folders_first) != self._folders_first:
            self._folders_first = bool(folders_first)
            changed = True
        self._sync_sort_combo_from_state()
        self._update_sort_btn_tooltip()
        if changed:
            self._apply_filter_and_sort()
            self.sort_changed.emit(self._sort_field, self._sort_desc, self._folders_first)

    def set_thumb_scale(self, scale: float) -> float:
        """Resize thumbnails/rows in-place without rescanning the folder."""
        s = max(0.65, min(1.9, round(float(scale), 2)))
        self._thumb_scale = s
        m = self.grid_delegate.card_metrics()
        grid_icon = max(64, int(round(120 * s)))
        self.grid.setIconSize(QSize(grid_icon, max(54, int(round(m["thumb_h"])))))
        self.grid.setGridSize(QSize(m["cell_w"] + 4, m["cell_h"] + 4))
        list_icon = max(16, int(round(24 * min(1.8, s))))
        row_h = max(20, int(round(25 * min(1.8, s))))
        self.table.setIconSize(QSize(list_icon, list_icon))
        self.table.verticalHeader().setDefaultSectionSize(row_h)
        self.grid.doItemsLayout()
        self.grid.viewport().update()
        self.table.viewport().update()
        return s

    def _selected_all_keys(self) -> list[str]:
        keys: list[str] = []
        seen: set[str] = set()
        if self._view_mode == "list":
            rows = sorted({it.row() for it in self.table.selectedItems()})
            for r in rows:
                first = self.table.item(r, 0)
                if first is not None:
                    raw = str(first.data(Qt.ItemDataRole.UserRole) or "")
                    if raw:
                        k = _norm_key(raw)
                        if k not in seen:
                            seen.add(k)
                            keys.append(k)
        else:
            for it in self.grid.selectedItems():
                raw = str(it.data(Qt.ItemDataRole.UserRole) or "")
                if raw:
                    k = _norm_key(raw)
                    if k not in seen:
                        seen.add(k)
                        keys.append(k)
        return keys

    def _restore_selected_keys(self, keys: list[str]) -> None:
        if not keys:
            return
        key_set = set(keys)
        if self._view_mode == "list":
            self.table.blockSignals(True)
            self.table.clearSelection()
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it is not None and _norm_key(str(it.data(Qt.ItemDataRole.UserRole) or "")) in key_set:
                    for col in range(self.table.columnCount()):
                        cell = self.table.item(r, col)
                        if cell is not None:
                            cell.setSelected(True)
            self.table.blockSignals(False)
        else:
            self.grid.blockSignals(True)
            self.grid.clearSelection()
            for i in range(self.grid.count()):
                it = self.grid.item(i)
                if it is not None and _norm_key(str(it.data(Qt.ItemDataRole.UserRole) or "")) in key_set:
                    it.setSelected(True)
            self.grid.blockSignals(False)

    def set_view_mode(self, mode: str) -> None:
        new_mode = "grid" if mode == "grid" else "list"
        if new_mode == self._view_mode and (self.table.rowCount() > 0 or self.grid.count() > 0):
            self.list_view_btn.setChecked(self._view_mode == "list")
            self.grid_view_btn.setChecked(self._view_mode == "grid")
            return
        sel_keys = self._selected_all_keys() if self._entries else []
        old_sb = self.active_view().verticalScrollBar()
        scroll_ratio = (old_sb.value() / old_sb.maximum()) if old_sb.maximum() > 0 else 0.0
        self._view_mode = new_mode
        self.list_view_btn.setChecked(self._view_mode == "list")
        self.grid_view_btn.setChecked(self._view_mode == "grid")
        self.view_stack.setCurrentIndex(1 if self._view_mode == "grid" else 0)
        self._populate_views()
        if sel_keys:
            self._restore_selected_keys(sel_keys)
        new_sb = self.active_view().verticalScrollBar()
        if scroll_ratio > 0.0 and new_sb.maximum() > 0:
            new_sb.setValue(int(round(scroll_ratio * new_sb.maximum())))
        self.view_mode_changed.emit(self._view_mode)

    def navigate_to(
        self,
        folder: str | Path,
        *,
        push_history: bool = True,
        restore_scroll: int | None = None,
    ) -> None:
        raw_target = Path(_strip_extended_prefix(str(folder)))
        if not raw_target.is_dir():
            # Fall back to nearest existing parent or home cleanly
            candidate = raw_target
            while not candidate.is_dir() and candidate.parent != candidate:
                candidate = candidate.parent
            raw_target = candidate if candidate.is_dir() else Path.home()

        resolved = _norm_folder(raw_target)
        if _norm_key(resolved) == _norm_key(self._current_folder) and self._current_folder and push_history:
            self._sync_tree_to(resolved)
            return

        # Save outgoing scroll position before leaving the previous folder
        if self._current_folder:
            outgoing_scroll = self.current_scroll_value()
            self._last_folder_scroll = outgoing_scroll
            if push_history and self._history_idx >= 0:
                self._history_scroll[self._history_idx] = outgoing_scroll
        else:
            self._last_folder_scroll = 0

        self._current_folder = resolved
        self._sel_anchor = -1
        self.clear_typeahead()
        if hasattr(self, "grid"):
            self.grid.stop_marquee()
            self.grid.stop_smooth_scroll()
        if hasattr(self, "table"):
            self.table.stop_smooth_scroll()
        if push_history:
            self._history = self._history[: self._history_idx + 1]
            self._history.append(resolved)
            self._history_idx = len(self._history) - 1
            for k in list(self._history_scroll.keys()):
                if k >= self._history_idx:
                    self._history_scroll.pop(k, None)

        # Cancel any running background search and clear stale filter from previous folder
        self._cancel_search()
        if self.search_edit.text():
            self.search_edit.blockSignals(True)
            self.search_edit.clear()
            self.search_edit.blockSignals(False)

        folder_label = Path(resolved).name or resolved.rstrip("\\/") or "folder"
        self.search_edit.setPlaceholderText(f"Search {folder_label}")
        # Default to "This folder" on drive roots & network/UNC/WSL paths to prevent slow crawls
        if is_drive_root(resolved) or is_network_or_unc_path(resolved, self._network_roots):
            self._search_scope = "this"
        else:
            self._search_scope = "subfolders"
        self._sync_search_scope_btn()
        self.search_edit.setToolTip(f"Search {folder_label} (Ctrl+F · Esc clears)")
        self._update_nav_buttons()
        self._rebuild_breadcrumbs(resolved)
        self.addr_stack.setCurrentIndex(0)
        # Refresh file list asynchronously so navigation never blocks the UI thread
        self.refresh(preserve_scroll=False, restore_scroll=restore_scroll)
        self._watch_current_folder(resolved)
        self._sync_tree_to(resolved)
        self.selection_changed.emit([])
        self.folder_changed.emit(resolved)

    def _watch_current_folder(self, folder: str) -> None:
        try:
            old_dirs = self._fs_watcher.directories()
            if old_dirs:
                self._fs_watcher.removePaths(old_dirs)
            if folder and os.path.isdir(folder):
                self._fs_watcher.addPath(folder)
        except OSError:
            pass

    def _on_fs_dir_changed(self, path: str) -> None:
        self._fs_changed_path = path
        self._fs_debounce.start()

    def _handle_external_fs_change(self) -> None:
        if not self._current_folder:
            return
        # Re-read folder contents without clobbering an active recursive search query
        if not self.search_edit.text().strip():
            self.refresh()
        self.external_fs_changed.emit(self._current_folder)

    def _sync_tree_to(self, path_str: str) -> None:
        """Expand ancestors and highlight `path_str` in the left folder tree.

        Handles lazy QFileSystemModel loading on Windows mapped network drives.
        """
        target_norm = _norm_folder(path_str)
        self._pending_tree_path = target_norm
        p = Path(target_norm)
        ancestors: list[Path] = []
        cur = p
        while True:
            ancestors.append(cur)
            if cur.parent == cur:
                break
            cur = cur.parent
        ancestors.reverse()

        self._syncing_tree = True
        try:
            all_loaded = True
            for anc in ancestors:
                anc_str = _norm_folder(anc)
                idx = self.dir_model.index(anc_str)
                if not idx.isValid():
                    all_loaded = False
                    break
                if self.dir_model.canFetchMore(idx):
                    self.dir_model.fetchMore(idx)
                if anc != p:
                    self.folder_tree.expand(idx)
            target_idx = self.dir_model.index(target_norm)
            if target_idx.isValid():
                self.folder_tree.setCurrentIndex(target_idx)
                self.folder_tree.scrollTo(target_idx)
                if all_loaded:
                    self._pending_tree_path = ""
        finally:
            self._syncing_tree = False

    def _on_dir_model_loaded(self, loaded_path: str) -> None:
        if not self._pending_tree_path:
            return
        loaded_key = _norm_key(loaded_path)
        pending_key = _norm_key(self._pending_tree_path)
        if pending_key == loaded_key or pending_key.startswith(loaded_key.rstrip("\\/") + os.sep):
            self._sync_tree_to(self._pending_tree_path)

    def go_back(self) -> None:
        if self._history_idx > 0:
            self._history_scroll[self._history_idx] = self.current_scroll_value()
            self._history_idx -= 1
            saved = self._history_scroll.get(self._history_idx, 0)
            self.navigate_to(self._history[self._history_idx], push_history=False, restore_scroll=saved)

    def go_forward(self) -> None:
        if self._history_idx + 1 < len(self._history):
            self._history_scroll[self._history_idx] = self.current_scroll_value()
            self._history_idx += 1
            saved = self._history_scroll.get(self._history_idx, 0)
            self.navigate_to(self._history[self._history_idx], push_history=False, restore_scroll=saved)

    def go_up(self) -> None:
        if not self._current_folder:
            return
        parent = Path(self._current_folder).parent
        if str(parent) != self._current_folder and parent.is_dir():
            self.navigate_to(parent)

    def _on_back_clicked(self) -> None:
        if self._ext_nav_state is not None:
            self.back_requested.emit()
        else:
            self.go_back()

    def _on_fwd_clicked(self) -> None:
        if self._ext_nav_state is not None:
            self.forward_requested.emit()
        else:
            self.go_forward()

    def set_nav_state(self, can_back: bool, can_forward: bool) -> None:
        """Keep Back/Forward icons synced with MainWindow's unified history."""
        self._ext_nav_state = (bool(can_back), bool(can_forward))
        self._update_nav_buttons()

    def _update_nav_buttons(self) -> None:
        if self._ext_nav_state is not None:
            can_back, can_fwd = self._ext_nav_state
        else:
            can_back = self._history_idx > 0
            can_fwd = self._history_idx + 1 < len(self._history)
        cur = self._current_folder
        can_up = bool(cur and str(Path(cur).parent) != cur)
        can_ref = bool(cur)
        en_col = self._colors["text"]
        dis_col = self._colors["browser_disabled_fg"]
        if hasattr(self, "back_btn"):
            self.back_btn.setEnabled(can_back)
            self.back_btn.setIcon(lucide_icon("arrow-left", color=en_col if can_back else dis_col, size=14))
            self.back_btn.setToolTip(
                "Back (Alt+Left)" if can_back else "Back (Alt+Left) — No previous folder"
            )
        if hasattr(self, "fwd_btn"):
            self.fwd_btn.setEnabled(can_fwd)
            self.fwd_btn.setIcon(lucide_icon("arrow-right", color=en_col if can_fwd else dis_col, size=14))
            self.fwd_btn.setToolTip(
                "Forward (Alt+Right)" if can_fwd else "Forward (Alt+Right) — No next folder"
            )
        if hasattr(self, "up_btn"):
            self.up_btn.setEnabled(can_up)
            self.up_btn.setIcon(lucide_icon("arrow-up", color=en_col if can_up else dis_col, size=14))
            self.up_btn.setToolTip(
                "Up one folder (Alt+Up)" if can_up else "Up one folder (Alt+Up) — Already at root"
            )
        if hasattr(self, "refresh_btn"):
            self.refresh_btn.setEnabled(can_ref)
            self.refresh_btn.setIcon(lucide_icon("refresh-cw", color=en_col if can_ref else dis_col, size=14))

    def _rebuild_breadcrumbs(self, path_str: str) -> None:
        p = Path(path_str)
        parts = list(p.parts)
        accum = Path(parts[0]) if parts else p
        crumbs: list[tuple[str, str]] = []
        for idx, part in enumerate(parts):
            if idx > 0:
                accum = accum / part
                btn_text = part.rstrip("\\/") or part
            else:
                root_key = os.path.normcase(os.path.normpath(part))
                btn_text = self._drive_labels.get(root_key) or part.rstrip("\\/") or part
            crumbs.append((btn_text, _norm_folder(accum)))
        self._crumb_parts = crumbs
        self._render_breadcrumbs_fit()

    def _render_breadcrumbs_fit(self) -> None:
        while self.crumb_buttons_layout.count():
            item = self.crumb_buttons_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        crumbs = self._crumb_parts
        if not crumbs:
            return
        if self._current_folder:
            self.crumb_widget.setToolTip(
                f"{self._current_folder}\nClick empty space to type or paste a path (Ctrl+L / Alt+D)"
            )
        avail = max(48, self.crumb_widget.width() - 34) if self.crumb_widget.width() > 40 else 900
        fm = self.fontMetrics()
        widths = [fm.horizontalAdvance(lbl) + 14 for lbl, _t in crumbs]
        total_w = sum(widths)
        start_idx = 0
        if total_w > avail and len(crumbs) > 1:
            ellipsis_w = 28
            used = widths[-1] + ellipsis_w
            start_idx = len(crumbs) - 1
            while start_idx > 0 and used + widths[start_idx - 1] <= avail:
                start_idx -= 1
                used += widths[start_idx]

        def _add_sep() -> None:
            sep = QLabel("›")
            sep.setStyleSheet("color: #8B8B8B; padding: 0 2px; border: none; background: transparent;")
            sep.setCursor(Qt.CursorShape.IBeamCursor)
            self.crumb_buttons_layout.addWidget(sep)

        if start_idx > 0:
            hidden = crumbs[:start_idx]
            ell_btn = QPushButton("…")
            ell_btn.setObjectName("crumbBtn")
            ell_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            ell_btn.setToolTip("Show parent folders")
            ell_btn.setFixedHeight(22)
            ell_btn.setStyleSheet("padding: 1px 4px; font-size: 9pt; background: transparent;")
            ell_btn.clicked.connect(lambda _c=False, h=hidden, b=ell_btn: self._show_hidden_crumbs_menu(h, b))
            self.crumb_buttons_layout.addWidget(ell_btn)
            _add_sep()

        for idx in range(start_idx, len(crumbs)):
            if idx > start_idx:
                _add_sep()
            btn_text, target = crumbs[idx]
            is_last = idx == len(crumbs) - 1
            rem_w = max(40, avail - (28 if start_idx > 0 else 0))
            disp_text = fm.elidedText(btn_text, Qt.TextElideMode.ElideRight, rem_w) if len(crumbs) - start_idx == 1 else btn_text
            btn = QPushButton(disp_text)
            btn.setObjectName("crumbBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            weight_css = "font-weight: 600;" if is_last else ""
            btn.setStyleSheet(f"padding: 1px 4px; font-size: 8.5pt; background: transparent; {weight_css}")
            btn.setToolTip(target)
            btn.clicked.connect(lambda checked=False, t=target: self.navigate_to(t))
            self.crumb_buttons_layout.addWidget(btn)

    def _show_hidden_crumbs_menu(self, hidden: list[tuple[str, str]], anchor: QPushButton) -> None:
        menu = QMenu(self)
        for lbl, target in reversed(hidden):
            act = menu.addAction(lucide_icon("folder", size=13), lbl)
            act.setToolTip(target)
            act.triggered.connect(lambda _c=False, t=target: self.navigate_to(t))
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _show_path_editor(self) -> None:
        self.path_edit.setText(self._current_folder)
        self.addr_stack.setCurrentIndex(1)
        self.path_edit.setFocus()
        self.path_edit.selectAll()

    def cancel_path_edit(self) -> None:
        self.addr_stack.setCurrentIndex(0)
        self.active_view().setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _commit_path_edit(self) -> None:
        raw = self.path_edit.text().strip()
        while len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            raw = raw[1:-1].strip()
        if not raw:
            self.cancel_path_edit()
            return
        try:
            valid = Path(raw).is_dir()
        except OSError:
            valid = False
        if valid:
            self.navigate_to(raw)
            self.active_view().setFocus(Qt.FocusReason.ShortcutFocusReason)
        else:
            self.status_message.emit(f"Folder not found or unreachable: {raw}")
            self.cancel_path_edit()

    def _search_generation(self) -> int:
        return self._search_gen

    def _cancel_search(self) -> None:
        self._search_timer.stop()
        self._search_spinner_timer.stop()
        self._search_gen += 1
        if self._search_cancel is not None:
            self._search_cancel.set()
            self._search_cancel = None
        self._search_pool.clear()
        self._search_active = False
        self._search_results = None
        self._search_truncated = False
        if hasattr(self, "_search_icon_action"):
            self._search_icon_action.setIcon(lucide_icon("search", size=13, color="#8B8B8B"))
        if hasattr(self, "search_cap_label"):
            self.search_cap_label.setVisible(False)

    def _on_search_text_changed(self, text: str) -> None:
        q = (text or "").strip()
        if not q:
            self._cancel_search()
            self._apply_filter_and_sort()
            return
        self._cancel_search()
        self._apply_filter_and_sort()
        if self._search_scope == "subfolders":
            self._search_timer.start()

    def _start_subfolder_search(self) -> None:
        q = self.search_edit.text().strip()
        if not q or not self._current_folder or self._search_scope != "subfolders":
            return
        self._cancel_search()
        self._search_cancel = threading.Event()
        self._search_active = True
        self._search_spinner_timer.start()
        self.status_message.emit(f"Searching for '{q}' in subfolders…")
        task = _SubfolderSearchTask(
            self._search_gen,
            self._search_generation,
            Path(self._current_folder),
            q,
            self._show_hidden_items,
            self._search_cancel,
            self._search_signals,
            max_results=self._search_max_results,
            max_scanned=self._search_max_scanned,
        )
        self._search_pool.start(task)

    def _on_search_results(self, generation: int, results: list[dict], truncated: bool) -> None:
        if generation != self._search_gen:
            return
        self._search_active = False
        self._search_spinner_timer.stop()
        self._search_icon_action.setIcon(lucide_icon("search", size=13, color="#8B8B8B"))
        self._search_truncated = bool(truncated)
        fpaths = [e["path"] for e in results if not e["is_dir"]]
        try:
            statuses = self.store.get_statuses_for_paths(fpaths)
        except Exception:
            statuses = {}
        for e in results:
            if not e["is_dir"]:
                e["status"] = statuses.get(str(e["path"]), "unlabeled")
        self._search_results = results
        self._apply_filter_and_sort()
        q = self.search_edit.text().strip()
        if truncated:
            msg = f"Showing first {len(results)} matches — refine query"
            self.search_cap_label.setText(msg)
            self.search_cap_label.setVisible(True)
            self.status_message.emit(msg)
        else:
            self.search_cap_label.setVisible(False)
            self.status_message.emit(f"Found {len(results)} item(s) for '{q}'")

    def _clear_search(self) -> None:
        self._cancel_search()
        if self.search_edit.text():
            self.search_edit.clear()
        self._apply_filter_and_sort()

    def _on_tree_clicked(self, index) -> None:
        if self._syncing_tree:
            return
        path = self.dir_model.filePath(index)
        if path and Path(path).is_dir():
            self.navigate_to(path)

    def update_file_statuses(self) -> None:
        """Fast in-place status icon refresh without rescanning the folder."""
        if not self._entries:
            return
        file_paths = [e["path"] for e in self._entries if not e["is_dir"]]
        if not file_paths:
            return
        try:
            statuses = self.store.get_statuses_for_paths(file_paths)
        except Exception:
            return
        for e in self._entries:
            if e["is_dir"]:
                continue
            p_str = str(e["path"])
            new_st = statuses.get(p_str, "unlabeled")
            e["status"] = new_st
            if p_str in self._row_by_path:
                row_idx = self._row_by_path[p_str]
                name_item = self.table.item(row_idx, 0)
                if name_item is not None:
                    name_item.setForeground(QBrush(QColor(_STATUS_NAME_COLOR.get(new_st, "#CCCCCC"))))
                st_item = self.table.item(row_idx, 4)
                if st_item is not None:
                    st_item.setIcon(status_shape_icon(new_st, size=14))
                    st_item.setToolTip(status_tooltip(new_st))
                    st_item.setData(Qt.ItemDataRole.UserRole, new_st)
            if p_str in self._grid_by_path:
                git = self._grid_by_path[p_str]
                git.setData(_ROLE_STATUS, new_st)
                rel_p = e.get("rel_parent") or ""
                sub_tip = f"  ·  {rel_p}" if rel_p else ""
                git.setToolTip(f"{e['name']}{sub_tip}  ·  {self._status_tip_for(new_st)}")
                git.setForeground(QBrush(QColor(_STATUS_COLOR.get(new_st, "#CCCCCC"))))
        self.grid.viewport().update()

    def _dir_generation(self) -> int:
        return self._dir_gen

    def _on_dir_loading_delay(self) -> None:
        if self._dir_loading:
            self._dir_showing_spinner = True
            self._show_state_view("loading", "Loading folder…", self._current_folder)

    def _on_dir_load_timeout(self) -> None:
        if not self._dir_loading:
            return
        self._dir_gen += 1
        self._dir_loading = False
        self._dir_loading_delay_timer.stop()
        self._dir_error_kind = "offline"
        self._last_error = "Timed out waiting for this folder (drive offline or unreachable)."
        self._entries = []
        self._apply_filter_and_sort()

    def _on_dir_loaded(
        self,
        generation: int,
        folder_str: str,
        raw_entries: list[dict],
        err_kind: str,
        err_msg: str,
    ) -> None:
        if generation != self._dir_gen:
            return
        self._dir_timeout_timer.stop()
        self._dir_loading_delay_timer.stop()
        self._dir_loading = False
        self._dir_showing_spinner = False
        self._dir_error_kind = err_kind or ""
        self._last_error = err_msg or ""

        file_paths = [e["path"] for e in raw_entries if not e["is_dir"]]
        try:
            statuses = self.store.get_statuses_for_paths(file_paths)
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning("Failed to load file statuses: %s", exc)
            statuses = {}
        for item in raw_entries:
            if not item["is_dir"]:
                item["status"] = statuses.get(str(item["path"]), "unlabeled")

        self._entries = raw_entries
        self._apply_filter_and_sort()
        if self._cut_paths:
            self._apply_cut_roles()
        if self._dir_pending_restore_scroll is not None:
            self.set_scroll_value(self._dir_pending_restore_scroll)
        elif self._dir_pending_preserve_scroll:
            self.set_scroll_value(self._dir_pending_saved_scroll)
        else:
            self.grid.verticalScrollBar().setValue(0)
            self.table.verticalScrollBar().setValue(0)
        self._dir_pending_restore_scroll = None
        if self._pending_rename_path:
            pend = self._pending_rename_path
            self._pending_rename_path = ""
            p_obj = Path(pend)
            if p_obj.exists():
                self._select_path_if_present(p_obj)
                self.begin_inline_rename(p_obj)

    def refresh(self, *, preserve_scroll: bool = True, restore_scroll: int | None = None) -> None:
        if not self._current_folder:
            return
        saved_scroll = self.current_scroll_value() if preserve_scroll else 0
        self.refresh_requested.emit()
        self.thumbnails.clear_pending()
        self._dir_gen += 1
        gen = self._dir_gen
        self._dir_loading = True
        self._dir_showing_spinner = False
        self._dir_error_kind = ""
        self._last_error = ""
        self._dir_pending_preserve_scroll = bool(preserve_scroll)
        self._dir_pending_saved_scroll = saved_scroll
        self._dir_pending_restore_scroll = restore_scroll
        self._dir_timeout_timer.stop()
        self._dir_loading_delay_timer.stop()

        is_net = is_network_or_unc_path(self._current_folder, self._network_roots)
        timeout_ms = self._net_load_timeout_ms if is_net else self._local_load_timeout_ms
        self._dir_timeout_timer.start(max(50, int(timeout_ms)))
        self._dir_loading_delay_timer.start(max(10, int(self._loading_delay_ms)))

        pool = self._dir_net_pool if is_net else self._dir_local_pool
        task = _DirLoadTask(
            gen,
            self._dir_generation,
            self._current_folder,
            self._show_hidden_items,
            self._dir_signals,
            custom_loader=self._custom_dir_loader,
        )
        pool.start(task)

    def _filtered_sorted_entries(self) -> list[dict]:
        query = self.search_edit.text().strip().lower()
        if query and self._search_results is not None:
            items = list(self._search_results)
        else:
            items = [e for e in self._entries if not query or query in e["name"].lower()]
        sort_key, reverse = self._sort_field, self._sort_desc

        def key_fn(e: dict):
            if sort_key == "size":
                return (e["size"], e["name"].lower())
            if sort_key == "mtime":
                return (e["mtime"], e["name"].lower())
            if sort_key == "ext":
                return (e["ext"], e["name"].lower())
            if sort_key == "status":
                return (e["status"], e["name"].lower())
            return e["name"].lower()

        if self._folders_first:
            dirs = sorted(
                [e for e in items if e["is_dir"]],
                key=(lambda e: (e["mtime"], e["name"].lower())) if sort_key == "mtime" else (lambda e: e["name"].lower()),
                reverse=reverse if sort_key in ("name", "mtime") else False,
            )
            files = sorted([e for e in items if not e["is_dir"]], key=key_fn, reverse=reverse)
            return dirs + files
        return sorted(items, key=key_fn, reverse=reverse)

    def _apply_filter_and_sort(self) -> None:
        self._populate_views()

    def _populate_views(self) -> None:
        entries = self._filtered_sorted_entries()
        self._row_by_path.clear()
        self._grid_by_path.clear()

        if len(entries) == 0:
            self.table.blockSignals(True)
            self.table.clearSelection()
            self.table.setRowCount(0)
            self.table.blockSignals(False)
            self.grid.blockSignals(True)
            self.grid.clearSelection()
            self.grid.clear()
            self.grid.blockSignals(False)
            q = self.search_edit.text().strip()
            if self._dir_loading and self._dir_showing_spinner:
                self._show_state_view("loading", "Loading folder…", self._current_folder)
            elif self._dir_error_kind == "offline":
                self._show_state_view(
                    "offline",
                    "Folder unreachable or timed out",
                    self._last_error,
                    show_retry=True,
                )
            elif self._dir_error_kind == "denied":
                self._show_state_view(
                    "denied",
                    "Access denied",
                    self._last_error or "You don't have permission to open this folder.",
                    show_retry=True,
                )
            elif self._last_error:
                self._show_state_view(
                    "error",
                    "Could not read this folder",
                    self._last_error,
                    show_retry=True,
                )
            elif q:
                self._show_state_view(
                    "no_matches",
                    f"No matches for '{q}'",
                    "Try a different keyword or expand your search scope.",
                    show_clear_search=True,
                    show_search_subfolders=(self._search_scope == "this"),
                )
            else:
                self._show_state_view("empty", "This folder is empty")
            return
        self.view_stack.setCurrentIndex(1 if self._view_mode == "grid" else 0)
        if self._view_mode == "list":
            self.table.blockSignals(True)
            self.table.clearSelection()
            self.table.setRowCount(0)
            self.table.setRowCount(len(entries))
            for row_idx, e in enumerate(entries):
                p: Path = e["path"]
                p_str = str(p)
                self._row_by_path[p_str] = row_idx

                name_item = QTableWidgetItem(e["name"])
                name_item.setData(Qt.ItemDataRole.UserRole, p_str)
                rel_p = e.get("rel_parent") or ""
                if rel_p:
                    name_item.setToolTip(f"{e['name']}  ·  {rel_p}")
                if e["is_dir"]:
                    name_item.setIcon(self.thumbnails.win_icons.folder_icon_for_path(p, size=20))
                    if is_protected_system_path(p):
                        tip_parts = [e["name"]]
                        if rel_p:
                            tip_parts.append(rel_p)
                        tip_parts.append("System / protected folder (read-only)")
                        name_item.setToolTip("  ·  ".join(tip_parts))
                else:
                    name_item.setIcon(self.thumbnails.win_icons.file_type_icon(e["ext"], size=20))
                    st_key = e["status"] or "unlabeled"
                    name_item.setForeground(QBrush(QColor(_STATUS_NAME_COLOR.get(st_key, "#CCCCCC"))))
                self.table.setItem(row_idx, 0, name_item)

                type_text = "Folder" if e["is_dir"] else (e["ext"].lstrip(".").upper() or "FILE")
                self.table.setItem(row_idx, 1, QTableWidgetItem(type_text))

                size_text = "" if e["is_dir"] else format_size(e["size"])
                sz_it = _NumericItem(size_text, e["size"])
                sz_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row_idx, 2, sz_it)

                dt = _safe_format_mtime(e["mtime"]) if e["mtime"] else ""
                self.table.setItem(row_idx, 3, _NumericItem(dt, e["mtime"]))

                status_item = QTableWidgetItem("")
                status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if not e["is_dir"]:
                    st_key = e["status"] or "unlabeled"
                    status_item.setIcon(status_shape_icon(st_key, size=14))
                    status_item.setToolTip(status_tooltip(st_key))
                    status_item.setData(Qt.ItemDataRole.UserRole, st_key)
                self.table.setItem(row_idx, 4, status_item)
            self.table.blockSignals(False)
        else:
            self.grid.blockSignals(True)
            self.grid.clearSelection()
            self.grid.clear()
            for e in entries:
                p = e["path"]
                p_str = str(p)
                st_key = e["status"] or "unlabeled"
                item = QListWidgetItem(e["name"])
                item.setData(_ROLE_PATH, p_str)
                item.setData(_ROLE_IS_DIR, bool(e["is_dir"]))
                item.setData(_ROLE_STATUS, st_key)
                item.setData(_ROLE_EXT, e.get("ext") or "")
                item.setData(_ROLE_HAS_PREVIEW, (not bool(e["is_dir"])) and self.thumbnails.has_cached_preview(p))
                item.setData(_ROLE_IS_CUT, False)
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
                rel_p = e.get("rel_parent") or ""
                sub_tip = f"  ·  {rel_p}" if rel_p else ""
                if not e["is_dir"]:
                    item.setToolTip(f"{e['name']}{sub_tip}  ·  {self._status_tip_for(st_key)}")
                else:
                    prot_tip = "  ·  System / protected folder (read-only)" if is_protected_system_path(p) else ""
                    if rel_p or prot_tip:
                        item.setToolTip(f"{e['name']}{sub_tip}{prot_tip}")
                if e["is_dir"]:
                    item.setIcon(self.thumbnails.win_icons.folder_icon_for_path(p, size=120))
                else:
                    # Instant cached thumb or Windows file icon; visible items queued lazily right below
                    item.setIcon(self.thumbnails.icon_for(p, size=120, enqueue=False))
                    item.setForeground(QBrush(QColor(_STATUS_COLOR.get(e["status"], "#CCCCCC"))))
                self.grid.addItem(item)
                self._grid_by_path[p_str] = item
            self.grid.blockSignals(False)
            self._request_visible_thumbnails()

    def _request_visible_thumbnails(self) -> None:
        """Queue background thumbnails ONLY for grid items inside (or just near) the viewport."""
        if self._view_mode != "grid" or self.grid.count() == 0:
            return
        vp = self.grid.viewport().rect().adjusted(0, -180, 0, 220)
        count = self.grid.count()
        # Start from the top-left hit index to stay fast on large folders
        start_idx = self.grid.indexAt(vp.topLeft())
        first_row = max(0, start_idx.row()) if start_idx.isValid() else 0
        # Cap per-pass scan so even 10,000-item folders remain instant
        upper = min(count, first_row + 80)
        for row in range(first_row, upper):
            it = self.grid.item(row)
            if it is None:
                continue
            r = self.grid.visualItemRect(it)
            if r.top() > vp.bottom():
                break
            if not r.intersects(vp):
                continue
            p_str = it.data(Qt.ItemDataRole.UserRole)
            if p_str:
                self.thumbnails.request_thumbnail(Path(str(p_str)), size=120)

    def _on_folder_icon_ready(self, path_str: str, icon: QIcon) -> None:
        if path_str in self._row_by_path:
            item = self.table.item(self._row_by_path[path_str], 0)
            if item is not None:
                item.setIcon(icon)
        if path_str in self._grid_by_path:
            git = self._grid_by_path[path_str]
            git.setIcon(icon)
            git.setData(_ROLE_HAS_PREVIEW, self.thumbnails.has_cached_preview(Path(path_str)))
            self.grid.viewport().update()

    def _on_thumbnail_ready(self, path_str: str, cdr_format: str, icon: QIcon) -> None:
        if cdr_format:
            try:
                rec = self.store.get_file_by_path(path_str)
                if rec and rec.get("cdr_format") != cdr_format:
                    self.store.set_cdr_format(rec["id"], cdr_format)
            except Exception:
                # Ignore late background thumbnail signal arriving after DB close
                pass
        if path_str in self._grid_by_path:
            git = self._grid_by_path[path_str]
            git.setIcon(icon)
            git.setData(_ROLE_HAS_PREVIEW, self.thumbnails.has_cached_preview(Path(path_str)))
            self.grid.viewport().update()

    def _on_list_selection_changed(self) -> None:
        paths: list[Path] = []
        seen: set[int] = set()
        for item in self.table.selectedItems():
            r = item.row()
            if r in seen:
                continue
            seen.add(r)
            first = self.table.item(r, 0)
            if first:
                p = Path(first.data(Qt.ItemDataRole.UserRole))
                if p.is_file():
                    paths.append(p)
        self.selection_changed.emit(paths)

    def _on_grid_selection_changed(self) -> None:
        paths: list[Path] = []
        for item in self.grid.selectedItems():
            p = Path(item.data(Qt.ItemDataRole.UserRole))
            if p.is_file():
                paths.append(p)
        self.selection_changed.emit(paths)

    def _on_list_double_clicked(self, item: QTableWidgetItem) -> None:
        first = self.table.item(item.row(), 0)
        if not first:
            return
        p = Path(first.data(Qt.ItemDataRole.UserRole))
        if p.is_dir():
            self.navigate_to(p)
        elif p.is_file():
            self.file_activated.emit(str(p))

    def _on_grid_double_clicked(self, item: QListWidgetItem) -> None:
        p = Path(item.data(Qt.ItemDataRole.UserRole))
        if p.is_dir():
            self.navigate_to(p)
        elif p.is_file():
            self.file_activated.emit(str(p))

    def update_file_status_badge(self, file_path: str, status: str) -> None:
        for e in self._entries:
            if str(e["path"]) == file_path:
                e["status"] = status
                break
        if file_path in self._row_by_path:
            row_idx = self._row_by_path[file_path]
            st_key = status or "unlabeled"
            name_item = self.table.item(row_idx, 0)
            if name_item is not None:
                name_item.setForeground(QBrush(QColor(_STATUS_NAME_COLOR.get(st_key, "#CCCCCC"))))
            item = self.table.item(row_idx, 4)
            if item is not None:
                item.setText("")
                item.setIcon(status_shape_icon(st_key, size=14))
                item.setToolTip(status_tooltip(st_key))
                item.setData(Qt.ItemDataRole.UserRole, st_key)
                item.setData(Qt.ItemDataRole.BackgroundRole, None)
        if file_path in self._grid_by_path:
            gitem = self._grid_by_path[file_path]
            name = Path(file_path).name
            st_key = status or "unlabeled"
            gitem.setText(name)
            gitem.setData(_ROLE_STATUS, st_key)
            gitem.setToolTip(f"{name}  ·  {self._status_tip_for(st_key)}")
            gitem.setForeground(QBrush(QColor(_STATUS_COLOR.get(st_key, "#CCCCCC"))))
            self.grid.viewport().update()

    def visible_count(self) -> int:
        return self.table.rowCount() if self._view_mode == "list" else self.grid.count()

    def selected_item_count(self) -> int:
        return len(self._selected_rows_set())

    def selected_file_paths(self) -> list[Path]:
        if self._view_mode == "list":
            paths: list[Path] = []
            seen: set[int] = set()
            for item in self.table.selectedItems():
                r = item.row()
                if r in seen:
                    continue
                seen.add(r)
                first = self.table.item(r, 0)
                if first:
                    p = Path(first.data(Qt.ItemDataRole.UserRole))
                    if p.is_file():
                        paths.append(p)
            return paths
        return [
            Path(item.data(Qt.ItemDataRole.UserRole))
            for item in self.grid.selectedItems()
            if Path(item.data(Qt.ItemDataRole.UserRole)).is_file()
        ]

    def _show_list_context_menu(self, pos) -> None:
        idx = self.table.indexAt(pos)
        if idx.isValid():
            r = idx.row()
            if r not in self._selected_rows_set():
                self._sel_anchor = r
                self._select_row_set({r}, current=r)
            self._show_context_menu(self.table.viewport().mapToGlobal(pos), on_item=True)
        else:
            self._show_context_menu(self.table.viewport().mapToGlobal(pos), on_item=False)

    def _show_grid_context_menu(self, pos) -> None:
        idx = self.grid.indexAt(pos)
        if idx.isValid():
            r = idx.row()
            if r not in self._selected_rows_set():
                self._sel_anchor = r
                self._select_row_set({r}, current=r)
            self._show_context_menu(self.grid.viewport().mapToGlobal(pos), on_item=True)
        else:
            self._show_context_menu(self.grid.viewport().mapToGlobal(pos), on_item=False)

    def _show_context_menu_for_focus(self) -> None:
        view = self.active_view()
        cur = self._current_index_row()
        if cur >= 0:
            idx = view.model().index(cur, 0)
            r = view.visualRect(idx)
            gpos = view.viewport().mapToGlobal(r.center() if not r.isEmpty() else QPoint(24, 24))
            self._show_context_menu(gpos, on_item=True)
        else:
            self._show_context_menu(view.viewport().mapToGlobal(QPoint(24, 24)), on_item=False)

    def copy_selected_to_clipboard(self, *, is_cut: bool = False) -> int:
        """Put selected paths on clipboard as paths + file URLs. Cut marks items dimmed (0.50)."""
        paths = self._selected_all_paths()
        if not paths:
            cur = self._current_index_row()
            p = self._path_at_row(cur)
            if p is not None:
                paths = [p]
        if not paths:
            self.status_message.emit("Select one or more items first.")
            return 0
        if is_cut and any(is_protected_system_path(p) for p in paths):
            self.status_message.emit("Cannot cut protected system item(s).")
            return 0
        mime = QMimeData()
        mime.setData("application/x-labelit-paths", "\n".join(str(p) for p in paths).encode("utf-8"))
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        if is_cut:
            mime.setData("application/x-labelit-cut", b"1")
            self._cut_paths = {_norm_key(str(p)) for p in paths}
            self._cut_is_active = True
            self._apply_cut_roles()
        else:
            self.clear_cut_state()
        QApplication.clipboard().setMimeData(mime)
        n = len(paths)
        if is_cut:
            self.status_message.emit(f"Cut {n} item{'s' if n != 1 else ''} — press Ctrl+V in target folder or Esc to cancel")
        else:
            self.status_message.emit(f"Copied {n} item{'s' if n != 1 else ''} to clipboard")
        return n

    def _build_item_context_menu(self, menu: QMenu) -> None:
        all_paths = self._selected_all_paths()
        if not all_paths:
            return
        file_paths = [p for p in all_paths if p.is_file()]
        single = all_paths[0] if len(all_paths) == 1 else None
        any_protected = any(is_protected_system_path(p) for p in all_paths)
        ws_name = self._active_ws_name or "Workspace 1"
        ws_keys = self._ws_member_keys()

        act_open = menu.addAction(lucide_icon("external-link", size=14), "Open\tEnter")
        act_open.triggered.connect(self._activate_current_or_selected)
        act_qp = menu.addAction(lucide_icon("eye", size=14), "Quick Preview\tSpace")
        act_qp.triggered.connect(self._trigger_quick_preview)
        menu.addSeparator()

        if file_paths:
            all_in_ws = all(_norm_key(str(p)) in ws_keys for p in file_paths)
            if all_in_ws:
                act_ws = menu.addAction(lucide_icon("minus", size=14), f"Remove from {ws_name}")
                act_ws.triggered.connect(lambda: self.workspace_remove_requested.emit(file_paths))
            else:
                act_ws = menu.addAction(lucide_icon("plus", size=14), f"Add to {ws_name}")
                act_ws.triggered.connect(lambda: self.workspace_add_requested.emit(file_paths))
            act_job = menu.addAction(lucide_icon("briefcase", size=14), f"Add {len(file_paths)} file(s) to Job / Group…")
            act_job.triggered.connect(lambda: self.add_to_job_requested.emit(file_paths))
            if len(file_paths) >= 2:
                act_link = menu.addAction(lucide_icon("link", size=14), f"Link {len(file_paths)} selected files together…")
                act_link.triggered.connect(lambda: self.link_files_requested.emit(file_paths))
            menu.addSeparator()

        act_cut = menu.addAction(lucide_icon("scissors", size=14), "Cut\tCtrl+X")
        act_cut.setEnabled(not any_protected)
        act_cut.triggered.connect(lambda: self.copy_selected_to_clipboard(is_cut=True))
        act_copy = menu.addAction(lucide_icon("copy", size=14), "Copy\tCtrl+C")
        act_copy.triggered.connect(lambda: self.copy_selected_to_clipboard(is_cut=False))
        paste_target = single if (single is not None and single.is_dir()) else Path(self._current_folder)
        act_paste = menu.addAction(lucide_icon("clipboard-paste", size=14), "Paste\tCtrl+V")
        act_paste.setEnabled(bool(paste_target and paste_target.is_dir() and not is_protected_system_path(paste_target)))
        act_paste.triggered.connect(lambda _c=False, t=paste_target: self.paste_from_clipboard(t))
        act_cp_path = menu.addAction(lucide_icon("copy", size=14), "Copy Path\tCtrl+Shift+C")
        act_cp_path.triggered.connect(self.copy_selected_paths_text)
        menu.addSeparator()

        if single is not None:
            act_rev = menu.addAction(lucide_icon("folder-open", size=14), "Reveal in Windows Explorer")
            act_rev.triggered.connect(lambda _c=False, p=single: reveal_in_windows_explorer(p))
            act_ren = menu.addAction(lucide_icon("pencil", size=14), "Rename\tF2")
            act_ren.setEnabled(not any_protected)
            act_ren.triggered.connect(lambda _c=False, p=single: self.begin_inline_rename(p))
        act_del = menu.addAction(lucide_icon("trash", size=14), "Delete (Recycle Bin)…\tDel")
        act_del.setEnabled(not any_protected)
        act_del.triggered.connect(lambda: self.delete_selected(permanent=False))
        if single is not None:
            act_prop = menu.addAction(lucide_icon("info", size=14), "Properties")
            act_prop.triggered.connect(lambda _c=False, p=single: open_windows_properties(p))

    def _build_empty_context_menu(self, menu: QMenu) -> None:
        cur = Path(self._current_folder) if self._current_folder else None
        protected = bool(cur is None or is_protected_system_path(cur))
        act_nf = menu.addAction(lucide_icon("folder-plus", size=14), "New Folder\tCtrl+Shift+N")
        act_nf.setEnabled(not protected)
        act_nf.triggered.connect(self.create_new_folder)
        act_paste = menu.addAction(lucide_icon("clipboard-paste", size=14), "Paste\tCtrl+V")
        act_paste.setEnabled(not protected)
        act_paste.triggered.connect(lambda: self.paste_from_clipboard(cur))
        menu.addSeparator()
        sort_sub = menu.addMenu("Sort by")
        self.populate_sort_menu(sort_sub)
        view_sub = menu.addMenu("View")
        act_l = view_sub.addAction("List")
        act_l.setCheckable(True)
        act_l.setChecked(self._view_mode == "list")
        act_l.triggered.connect(lambda: self.set_view_mode("list"))
        act_g = view_sub.addAction("Grid")
        act_g.setCheckable(True)
        act_g.setChecked(self._view_mode == "grid")
        act_g.triggered.connect(lambda: self.set_view_mode("grid"))
        menu.addSeparator()
        act_sa = menu.addAction("Select All\tCtrl+A")
        act_sa.triggered.connect(self.select_all_visible)
        act_ref = menu.addAction(lucide_icon("refresh-cw", size=14), "Refresh\tF5")
        act_ref.triggered.connect(self.refresh)
        if cur is not None:
            act_exp = menu.addAction(lucide_icon("folder-open", size=14), "Open in Windows Explorer")
            act_exp.triggered.connect(lambda _c=False, p=cur: reveal_in_windows_explorer(p))

    def _show_context_menu(self, global_pos, *, on_item: bool = True) -> None:
        menu = QMenu(self)
        if on_item and self._selected_all_paths():
            self._build_item_context_menu(menu)
        else:
            self._build_empty_context_menu(menu)
        menu.exec(global_pos)

    def _update_sort_btn_tooltip(self) -> None:
        sort_key, reverse = self._sort_field, self._sort_desc
        base_labels = {
            "name": "Name",
            "mtime": "Date Modified",
            "ext": "Type",
            "size": "Size",
            "status": "Workspace Status",
        }
        dir_label = "Descending" if reverse else "Ascending"
        desc = _SORT_DISPLAY_LABELS.get(
            (sort_key, bool(reverse)),
            f"Sort: {base_labels.get(sort_key, sort_key.title())} ({dir_label})",
        )
        if not self._folders_first:
            desc += " · Folders mixed"
        self.sort_btn.setToolTip(desc)
        is_default = (sort_key, bool(reverse), self._folders_first) == ("name", False, True)
        base_color = self._colors["primary"] if not is_default else self._colors["text"]
        base_pm = lucide_pixmap("arrow-up-down", color=base_color, size=13, dpr=2.0)
        if not base_pm.isNull():
            dpr = base_pm.devicePixelRatio() or 2.0
            canvas = QPixmap(int(16 * dpr), int(16 * dpr))
            canvas.fill(Qt.GlobalColor.transparent)
            canvas.setDevicePixelRatio(dpr)
            p = QPainter(canvas)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.drawPixmap(0, 1, base_pm)
            dot_col = "#3794FF" if self._colors.get("bg", "#1F1F1F").upper() != "#F4F6F9" else self._colors["primary"]
            p.setBrush(QColor(dot_col))
            p.setPen(QPen(QColor(self._colors["bg"]), 1.0))
            arrow_y = 1 if not reverse else 10
            p.drawEllipse(11, arrow_y, 4, 4)
            p.end()
            ic = QIcon()
            ic.addPixmap(canvas)
            self.sort_btn.setIcon(ic)
        else:
            self.sort_btn.setIcon(lucide_icon("arrow-up-down", color=base_color, size=14))
        self.sort_btn.setProperty("sortDirection", "desc" if reverse else "asc")
        self.sort_btn.setProperty("sortField", str(sort_key))
        self.sort_btn.setProperty("foldersFirst", bool(self._folders_first))

    def populate_sort_menu(self, menu: QMenu) -> None:
        menu.clear()
        fields = (
            ("name", "Name"),
            ("mtime", "Date Modified"),
            ("ext", "Type"),
            ("size", "Size"),
            ("status", "Workspace Status"),
        )
        for key, label in fields:
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._sort_field == key)
            act.triggered.connect(lambda _c=False, k=key: self.set_sort(field=k))
        menu.addSeparator()
        act_asc = menu.addAction("Ascending")
        act_asc.setCheckable(True)
        act_asc.setChecked(not self._sort_desc)
        act_asc.triggered.connect(lambda _c=False: self.set_sort(descending=False))
        act_desc = menu.addAction("Descending")
        act_desc.setCheckable(True)
        act_desc.setChecked(self._sort_desc)
        act_desc.triggered.connect(lambda _c=False: self.set_sort(descending=True))
        menu.addSeparator()
        act_ff = menu.addAction("Folders First")
        act_ff.setCheckable(True)
        act_ff.setChecked(self._folders_first)
        act_ff.triggered.connect(lambda checked: self.set_sort(folders_first=bool(checked)))

    def _show_sort_menu(self) -> None:
        menu = QMenu(self)
        self.populate_sort_menu(menu)
        menu.exec(self.sort_btn.mapToGlobal(self.sort_btn.rect().bottomLeft()))

    def clear_selection(self) -> None:
        self._sel_anchor = -1
        self.clear_typeahead()
        self.grid.stop_marquee()
        self.table.clearSelection()
        self.table.clearFocus()
        self.grid.clearSelection()
        self.grid.clearFocus()
        self.selection_changed.emit([])

    def is_widget_on_item_or_control(self, widget: QWidget | None) -> bool:
        if widget is None:
            return False
        for keep in (self.sort_btn, self.list_view_btn, self.grid_view_btn):
            if widget is keep or keep.isAncestorOf(widget):
                return True
        if widget is self.table.viewport() or widget is self.grid.viewport():
            return True
        return False

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if obj is getattr(self, "crumb_widget", None):
            if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._show_path_editor()
                return True
            if etype == QEvent.Type.Resize:
                self._render_breadcrumbs_fit()
        elif obj is getattr(self, "path_edit", None):
            if etype == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:
                event.accept()
                return True
            if etype == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.cancel_path_edit()
                return True
            if etype == QEvent.Type.FocusOut:
                self.addr_stack.setCurrentIndex(0)
        elif obj in (getattr(self, "table", None), getattr(self, "grid", None)):
            if etype == QEvent.Type.ShortcutOverride:
                key = event.key()
                mods = event.modifiers()
                has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
                has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
                has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                if not has_alt:
                    if key in (
                        Qt.Key.Key_Backspace,
                        Qt.Key.Key_F5,
                        Qt.Key.Key_Left,
                        Qt.Key.Key_Right,
                        Qt.Key.Key_Up,
                        Qt.Key.Key_Down,
                        Qt.Key.Key_Home,
                        Qt.Key.Key_End,
                        Qt.Key.Key_PageUp,
                        Qt.Key.Key_PageDown,
                        Qt.Key.Key_Return,
                        Qt.Key.Key_Enter,
                        Qt.Key.Key_Space,
                        Qt.Key.Key_F2,
                        Qt.Key.Key_Delete,
                        Qt.Key.Key_Menu,
                    ):
                        event.accept()
                        return True
                    if key == Qt.Key.Key_F10 and has_shift:
                        event.accept()
                        return True
                    if has_ctrl and key in (
                        Qt.Key.Key_R,
                        Qt.Key.Key_A,
                        Qt.Key.Key_F,
                        Qt.Key.Key_X,
                        Qt.Key.Key_C,
                        Qt.Key.Key_V,
                        Qt.Key.Key_Z,
                        Qt.Key.Key_N,
                    ):
                        event.accept()
                        return True
            if etype == QEvent.Type.KeyPress:
                key = event.key()
                mods = event.modifiers()
                has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
                has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
                has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                if key == Qt.Key.Key_Escape:
                    if self.clear_typeahead() or self.clear_cut_state():
                        return True
                if not has_alt:
                    if key == Qt.Key.Key_F2 and not has_ctrl:
                        self.begin_inline_rename()
                        return True
                    if key == Qt.Key.Key_Delete and not has_ctrl:
                        self.delete_selected(permanent=has_shift)
                        return True
                    if (key == Qt.Key.Key_F10 and has_shift) or (key == Qt.Key.Key_Menu and not has_ctrl):
                        self._show_context_menu_for_focus()
                        return True
                    if key == Qt.Key.Key_N and has_ctrl and has_shift:
                        self.create_new_folder()
                        return True
                    if key == Qt.Key.Key_X and has_ctrl:
                        self.copy_selected_to_clipboard(is_cut=True)
                        return True
                    if key == Qt.Key.Key_C and has_ctrl:
                        if has_shift:
                            self.copy_selected_paths_text()
                        else:
                            self.copy_selected_to_clipboard(is_cut=False)
                        return True
                    if key == Qt.Key.Key_V and has_ctrl:
                        self.paste_from_clipboard()
                        return True
                    if key == Qt.Key.Key_Z and has_ctrl:
                        if self.undo_last_action():
                            return True
                    if key == Qt.Key.Key_Backspace and not has_ctrl:
                        self.go_up()
                        return True
                    if key == Qt.Key.Key_F5 and not has_ctrl:
                        self.refresh()
                        return True
                    if key == Qt.Key.Key_R and has_ctrl:
                        self.refresh()
                        return True
                    if key == Qt.Key.Key_F and has_ctrl:
                        self.focus_search()
                        return True
                    if key == Qt.Key.Key_A and has_ctrl:
                        if has_shift:
                            self.clear_selection()
                        else:
                            self.select_all_visible()
                        return True
                    if key in (
                        Qt.Key.Key_Left,
                        Qt.Key.Key_Right,
                        Qt.Key.Key_Up,
                        Qt.Key.Key_Down,
                        Qt.Key.Key_Home,
                        Qt.Key.Key_End,
                        Qt.Key.Key_PageUp,
                        Qt.Key.Key_PageDown,
                    ):
                        return self._handle_browser_nav_key(key, mods)
                    if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not has_ctrl:
                        self._activate_current_or_selected()
                        return True
                    if key == Qt.Key.Key_Space:
                        if has_ctrl:
                            cur = self._current_index_row()
                            if cur >= 0:
                                sel = self._selected_rows_set()
                                if cur in sel:
                                    sel.remove(cur)
                                else:
                                    sel.add(cur)
                                self._sel_anchor = cur
                                self._select_row_set(sel, current=cur)
                            return True
                        if not has_shift and not self._typeahead_buf:
                            self._trigger_quick_preview()
                            return True
                        if self._typeahead_buf:
                            return self._handle_typeahead_char(" ")
                    if not has_ctrl:
                        txt = event.text()
                        if txt and self._handle_typeahead_char(txt):
                            return True
        elif obj is getattr(self, "search_edit", None):
            if etype == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:
                if self.search_edit.text() or self._search_active:
                    event.accept()
                    return True
            if etype == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                if self.search_edit.text() or self._search_active:
                    self._clear_search()
                    return True
        elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            mods = event.modifiers()
            if not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
                pos = event.position().toPoint()
                if obj is self.table.viewport() and not self.table.indexAt(pos).isValid():
                    self.clear_selection()
                elif obj is self.grid.viewport() and not self.grid.indexAt(pos).isValid():
                    self.clear_selection()
        return super().eventFilter(obj, event)

    def select_file_path(self, file_path: Path) -> None:
        """Navigate to file_path's folder (if needed) and select it in the active view."""
        if not file_path.exists():
            return
        self.navigate_to(file_path.parent)
        self.wait_for_load(2500)
        target_key = _norm_key(file_path)
        if self._view_mode == "list":
            self.table.blockSignals(True)
            self.table.clearSelection()
            for r in range(self.table.rowCount()):
                item = self.table.item(r, 0)
                if item and _norm_key(item.data(Qt.ItemDataRole.UserRole)) == target_key:
                    self.table.selectRow(r)
                    self.table.scrollToItem(item)
                    break
            self.table.blockSignals(False)
        else:
            self.grid.blockSignals(True)
            self.grid.clearSelection()
            for i in range(self.grid.count()):
                item = self.grid.item(i)
                if item and _norm_key(item.data(Qt.ItemDataRole.UserRole)) == target_key:
                    item.setSelected(True)
                    self.grid.scrollToItem(item)
                    break
            self.grid.blockSignals(False)

    def select_next_file(self) -> Path | None:
        """Advance selection to the next file item (for Keyboard-First Review Mode)."""
        sel = self.selected_file_paths()
        cur_key = _norm_key(sel[0]) if sel else None
        ordered: list[tuple[Path, object]] = []
        if self._view_mode == "list":
            for r in range(self.table.rowCount()):
                item = self.table.item(r, 0)
                raw = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
                if raw:
                    p = Path(str(raw))
                    if p.suffix or not p.is_dir():
                        ordered.append((p, (r, item)))
        else:
            for i in range(self.grid.count()):
                item = self.grid.item(i)
                raw = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
                if raw:
                    p = Path(str(raw))
                    if p.suffix or not p.is_dir():
                        ordered.append((p, (i, item)))
        if not ordered:
            return None
        next_idx = 0
        if cur_key is not None:
            for idx, (p, _ref) in enumerate(ordered):
                if _norm_key(p) == cur_key:
                    next_idx = idx + 1
                    break
        if next_idx >= len(ordered):
            return None
        target_path, (pos, item) = ordered[next_idx]
        if self._view_mode == "list":
            self.table.clearSelection()
            self.table.selectRow(pos)
            self.table.scrollToItem(item)
        else:
            self.grid.clearSelection()
            item.setSelected(True)
            self.grid.setCurrentItem(item)
            self.grid.scrollToItem(item)
        return target_path
