"""Explorer browser delegates, smooth scroller, drag views, and loader tasks."""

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
